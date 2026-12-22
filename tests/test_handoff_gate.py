"""跨角色检查点权限一致、提示词与记忆受众边界及轮后硬检回归测试。

覆盖 14 天排查识别出的 5 类静默吞单场景：
- 问题卡答复轮（answer）写 collab_ask 必须正常发起协作；
- 负责人派活（lead）、管家转交（relay）、叫醒轮（bridge_wake）、代理作答（answer_for）、自动重试（retry）
  在 covey checkpoint set 入口当场退码 2 拒写，在 after_job 消费阶段必发可见提醒；
- 提示词按轮次实际能力动态拼装，非直发轮隐藏三字段并明写红线；
- 专项记忆支持可选受众过滤（all/lead/topic），兼容旧数据；
- 轮后 Layer-1 结构化硬检退回一次，Layer-2 仅核对磁盘结构化记录做统计观察不退回。
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import test_butler_asks as butler_asks_tests
import test_collab_flow as collab_flow_tests
from support import UNSET_OFF, make_context, make_job
from support.processes import leftover_check
from support.records import write_topic
from support.state_db import db_home, file_home
from support.world import UnifiedCase

from covey.app import prompts
from covey.app.access import Access
from covey.app.butler import butler_asks, butler_knowledge
from covey.app.collab import collab_flow
from covey.app.memory import memory_picks, memory_turn
from covey.app.project import member_asks, project_context, project_lead, project_tools
from covey.app.turns import question_bounce
from covey.core import (butler, butler_opened, checkpoint_cli, memory, memory_gate, memory_search,
                        memstore, owner_identity, projects, spaces, topic_first, turn_source)
from covey.core.butler_requests import Request
from covey.core.harness import RunCallbacks, RunResult
from covey.core.jobs import checkpoint_file, find_job_record, job_key, upsert_job_record
from covey.core.result import ExecutionOutcome, VerifiedRootReply
from covey.core.run_dir import HANDOFF
from covey.core.state import read_object, write_json
from covey.core.topics import load_topic, topic_file

CROSS_ROLE_FIELDS = ("collab_ask", "ask_lead", "ask_butler")
setUpModule, tearDownModule = leftover_check(timeout=5)


def _owner_source(mid: str = "om_turn1") -> dict:
    return turn_source.make(turn_source.OWNER, asserted_by=turn_source.PARTY_OWNER, origin={"message_id": mid})


def _answer_source(token: str = "q9") -> dict:
    return turn_source.make(turn_source.ANSWER, asserted_by=turn_source.PARTY_OWNER, origin={"question": token})


def _wake_source() -> dict:
    return turn_source.make(turn_source.BRIDGE_WAKE, asserted_by=turn_source.PARTY_BRIDGE)


def _reply_source() -> dict:
    return turn_source.make(turn_source.REPLY, asserted_by=turn_source.PARTY_BRIDGE)


class CollabFlowAnswerAndNoticeTest(collab_flow_tests.Case):
    """collab_flow._after_runner 统一走 direct()：answer 轮放行、非直发轮显式提醒不吞单。"""

    def test_owner_question_card_answer_turn_starts_collab_ask(self):
        helper, integrator = self.topic("om_h"), self.topic("om_i")
        questions = self.state / "questions"
        questions.mkdir(parents=True, exist_ok=True)
        write_json(questions / "q9.json", {
            "token": "q9", "topic_id": integrator, "chat_id": "chat",
            "status": "answered", "answer_event": "evt-card",
        })
        root = self.root_turn(
            integrator,
            [{"to": self.label(helper), "question": "接口兼容怎么定？"}],
            key="answer-q9",
            text="用户补充回答：\n选 A\n顺便问一下那边怎么定的",
            turn_source=_answer_source("q9"),
        )
        self.end(root)
        record = self.record()
        self.assertEqual(len(record["asks"]), 1)
        self.assertEqual(record["root"]["message_id"], "answer-q9")
        self.assertEqual(len(self.queued()), 1)

    def test_non_direct_turns_emit_visible_notice_and_never_start_collab(self):
        helper, integrator = self.topic("om_h"), self.topic("om_i")
        asks = [{"to": self.label(helper), "question": "请协助核对"}]
        cases = (
            ("lead-p1-1", {"turn_source": turn_source.stamp(turn_source.LEAD)}),
            ("main-relay-1", {"turn_source": turn_source.stamp(turn_source.RELAY)}),
            ("revisit-wake-1", {"turn_source": _wake_source()}),
            ("answer-qfor", {"turn_source": turn_source.stamp(turn_source.ANSWER_FOR)}),
            ("om_retry_1", {"auto_retry": 1, "retry_of": "om_prev", "turn_source": _owner_source("om_retry_1")}),
        )
        for idx, (key, fields) in enumerate(cases, 70):
            with self.subTest(key=key):
                before = len(self.said())
                self.end(self.root_turn(integrator, asks, key=key, job_id=idx, **fields))
                after = self.said()[before:]
                self.assertTrue(any("⚠️" in text and "没有发起协作" in text and "协作咨询" in text for text in after), after)
        self.assertEqual(collab_flow.records.records(self.state), [])
        self.assertEqual(self.queued(), [])
        # Guard: failed / unauthorized / proxy turns never emit a collab notice.
        before_guard = len(self.said())
        self.end(self.root_turn(integrator, asks, key="lead-fail", job_id=80, status="failed",
                                turn_source=turn_source.stamp(turn_source.LEAD)))
        self.end(self.root_turn(integrator, asks, key="lead-unauth", job_id=81, verified_reply_authorized=False,
                                turn_source=turn_source.stamp(turn_source.LEAD)))
        data = load_topic(self.state, integrator)
        write_json(topic_file(self.state, integrator), {**data, "proxy": {"contact": "c1"}})
        self.end(self.root_turn(integrator, asks, key="lead-proxy", job_id=82,
                                turn_source=turn_source.stamp(turn_source.LEAD)))
        self.assertEqual(self.said()[before_guard:], [])


class CheckpointCliCrossRoleGateTest(unittest.TestCase):
    """covey checkpoint set 入口前置校验跨角色字段权限：非直发轮返回退码 2 且不动盘，null 清空始终放行。"""

    TOPIC = "a" * 32
    CHAT = "oc_owner"
    PID = "p1234567890a"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / "state"
        self.state.mkdir()
        self.enterContext(mock.patch.dict(os.environ, {
            turn_source.SWITCH: "1", projects.ENV: "1", butler.ENV: "1",
        }))
        projects.create(self.state, projects.new_record(chat_id=self.CHAT, name="测试专项", project_id=self.PID))
        write_json(topic_file(self.state, self.TOPIC), {
            "topic_id": self.TOPIC, "chat_id": self.CHAT, "workdir": str(self.root),
            "project": projects.project_field(self.PID, projects.MEMBER),
        })
        projects.add_member(self.state, self.PID, self.TOPIC)

    def _run_set(self, key: str, patch: dict, *, job_fields: dict | None = None, existing: dict | None = None,
                 topic_id: str | None = None, chat_id: str | None = None, argv: list[str] | None = None,
                 owner: str = ""):
        tid = topic_id or self.TOPIC
        cid = chat_id or self.CHAT
        task_dir = self.state / "runs" / key
        task_dir.mkdir(parents=True, exist_ok=True)
        fields = {"job_id": 11, "topic_id": tid, "chat_id": cid, "message_id": key,
                  "checkpoint_path": "", **(job_fields or {})}
        handoff = {"schema_version": 1, "job": {"fields": fields, "extras": {}}}
        if argv is not None:
            handoff["argv"] = list(argv)
        if owner:
            handoff["owner"] = owner
        write_json(task_dir / HANDOFF, handoff)
        path = checkpoint_file(self.state, job_key(key, 11))
        write_json(path, existing or {"phase": "初始", "requires_user": False})
        before = path.read_bytes()
        out, err = io.StringIO(), io.StringIO()
        env = {"COVEY_TASK_DIR": str(task_dir), "COVEY_STATE": str(self.state), "COVEY_TOPIC": tid}
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = checkpoint_cli.main(["set", json.dumps(patch, ensure_ascii=False)])
        return code, out.getvalue(), err.getvalue(), path, before

    def test_non_direct_turns_refuse_all_three_fields_with_exit_2_and_leave_disk_untouched(self):
        disallowed_turns = (
            ("lead-p1-1", {"turn_source": turn_source.stamp(turn_source.LEAD)}),
            ("main-r1", {"turn_source": turn_source.stamp(turn_source.RELAY)}),
            ("revisit-1", {"turn_source": _wake_source()}),
            ("answer-for1", {"turn_source": turn_source.stamp(turn_source.ANSWER_FOR)}),
            ("om_retry1", {"auto_retry": 1, "turn_source": _owner_source("om_retry1")}),
        )
        payloads = (
            ("collab_ask", {"collab_ask": [{"to": "T2", "question": "查一下"}]}),
            ("ask_lead", {"ask_lead": {"ask": "另开话题复审", "why": "换模型"}}),
            ("ask_butler", {"ask_butler": {"ask": "转另一专项咨询", "why": "跨专项"}}),
        )
        for key, job_fields in disallowed_turns:
            for field_name, patch in payloads:
                with self.subTest(key=key, field=field_name):
                    code, out, err, path, before = self._run_set(f"{key}-{field_name}", patch, job_fields=job_fields)
                    self.assertEqual(code, checkpoint_cli.BAD)
                    self.assertEqual(out, "")
                    self.assertIn(field_name, err)
                    self.assertEqual(path.read_bytes(), before)
        # Guard: clearing with null is always allowed even on a non-direct turn.
        existing = {
            "phase": "收尾", "requires_user": False,
            "collab_ask": [{"to": "T2", "question": "旧"}],
            "ask_lead": {"ask": "旧"}, "ask_butler": {"ask": "旧"},
        }
        code, _, err, path, _ = self._run_set(
            "lead-clear1",
            {"collab_ask": None, "ask_lead": None, "ask_butler": None},
            job_fields={"turn_source": turn_source.stamp(turn_source.LEAD)},
            existing=existing,
        )
        self.assertEqual(code, 0, err)
        saved = read_object(path)
        for name in CROSS_ROLE_FIELDS:
            self.assertNotIn(name, saved)

    def test_collab_reply_allows_collab_ask_but_refuses_ask_lead_and_ask_butler(self):
        reply_fields = {"turn_source": _reply_source()}
        code, _, err, _, _ = self._run_set("collab-reply-ok", {"collab_ask": [{"to": "T2", "question": "补问"}]},
                                           job_fields=reply_fields)
        self.assertEqual(code, 0, err)
        for field_name, patch in (
            ("ask_lead", {"ask_lead": {"ask": "交给负责人", "why": "补齐"}}),
            ("ask_butler", {"ask_butler": {"ask": "交给管家", "why": "跨专项"}}),
        ):
            with self.subTest(field=field_name):
                code, _, err, path, before = self._run_set(f"collab-reply-{field_name}", patch, job_fields=reply_fields)
                self.assertEqual(code, checkpoint_cli.BAD)
                self.assertIn(field_name, err)
                self.assertEqual(path.read_bytes(), before)

    def test_direct_owner_and_answer_turns_allow_writes_and_inactive_project_refuses_ask_lead(self):
        owner_fields = {"turn_source": _owner_source("om_direct1")}
        answer_fields = {"turn_source": _answer_source("q1")}
        for key, fields in (("om_direct1", owner_fields), ("answer-q1", answer_fields)):
            code, _, err, path, _ = self._run_set(key, {
                "collab_ask": [{"to": "T2", "question": "核对"}],
                "ask_lead": {"ask": "另开话题", "why": "复审"},
                "ask_butler": {"ask": "转管家", "why": "跨专项"},
            }, job_fields=fields)
            self.assertEqual(code, 0, err)
            saved = read_object(path)
            self.assertTrue(saved.get("collab_ask") and saved.get("ask_lead") and saved.get("ask_butler"))

        projects.update(self.state, self.PID, lambda d: d.update(state=projects.PAUSED))
        code, _, err, path, before = self._run_set("om_paused1", {"ask_lead": {"ask": "交给负责人", "why": "测试"}},
                                                   job_fields=owner_fields)
        self.assertEqual(code, checkpoint_cli.BAD)
        self.assertIn("活跃专项", err)
        self.assertEqual(path.read_bytes(), before)

    def test_multi_space_cli_matches_app_access_and_topic_ok(self):
        owner, alt_owner = "ou_main_owner_1", "ou_alt_owner_2"
        primary_dm = "oc_primary_dm"
        alt_dm = "oc_alt_dm"
        personal_group = "oc_personal_grp"
        ext_dm = "ch_dingtalk_owner"
        team_group = "oc_team_grp"
        stale_alt_dm = "oc_stale_alt_dm"

        config = {
            "spaces": {
                "owner_accounts": [alt_owner],
                "personal_groups": [personal_group],
            },
        }
        config_path = self.root / "harnesses.json"
        write_json(config_path, config)
        write_json(self.state / owner_identity.OWNER_CHAT_FILE, {"owner": owner, "chat_id": primary_dm})
        write_json(self.state / "owner-chats.json", {"owner": owner, "chats": {alt_owner: alt_dm}})
        write_json(self.state / owner_identity.FILE_NAME, owner_identity.OwnerIdentity(
            owner_id=owner,
            primary_space=primary_dm,
            channel_actors=(("feishu", (owner,)), ("dingtalk", ("dt_owner",))),
            channel_chats=(("feishu", primary_dm), ("dingtalk", ext_dm)),
        ).to_dict())
        spaces.save_space(self.state, team_group, spaces.TEAM, title="团队群")

        runtime = SimpleNamespace(
            state_dir=self.state, owner_open_id=owner, feishu_enabled=True, plugins=None,
            log=lambda *_args, **_kw: None,
        )
        access = Access(runtime)
        access.spaces = spaces.parse(config)[0]
        access.channel_enabled = lambda ch: ch in ("feishu", "web", "dingtalk")

        argv = ["--harness-config", str(config_path), "--state-dir", str(self.state)]
        matrix = (
            ("primary_dm", primary_dm, True, True),
            ("alt_dm", alt_dm, True, True),
            ("ext_dm", ext_dm, True, True),
            ("personal_group", personal_group, True, False),
            ("team_group", team_group, False, False),
        )
        for idx, (label, chat, expect_ask, expect_collab) in enumerate(matrix, 1):
            pid = f"p5555555550{idx}"
            tid = f"{idx:02x}" * 16
            projects.create(self.state, projects.new_record(chat_id=chat, name=f"空间{label}", project_id=pid))
            write_json(topic_file(self.state, tid), {
                "topic_id": tid, "chat_id": chat, "workdir": str(self.root),
                "project": projects.project_field(pid, projects.MEMBER),
            })
            projects.add_member(self.state, pid, tid)
            app_topic_ok = butler_asks.topic_ok(self.state, tid, chat, access)
            app_private_ok = app_topic_ok and access.agent_chat(chat, group=False)
            self.assertEqual(app_topic_ok, expect_ask, label)
            self.assertEqual(app_private_ok, expect_collab, label)

            owner_fields = {"turn_source": _owner_source(f"om_sp_{idx}")}
            for fname, patch, expected in (
                ("ask_butler", {"ask_butler": {"ask": "转管家", "why": label}}, app_topic_ok),
                ("ask_lead", {"ask_lead": {"ask": "交负责人", "why": label}}, app_topic_ok),
                ("collab_ask", {"collab_ask": [{"to": "T2", "question": label}]}, app_private_ok),
            ):
                with self.subTest(space=label, field=fname):
                    code, _, err, _, _ = self._run_set(
                        f"om_{label}_{fname}", patch, job_fields=owner_fields,
                        topic_id=tid, chat_id=chat, argv=argv, owner=owner,
                    )
                    self.assertEqual(code == 0, expected, f"space={label} field={fname} code={code} err={err}")

        # Stale owner-chats.json belonging to a different owner is refused by both access and CLI.
        write_json(self.state / "owner-chats.json", {
            "owner": "ou_other_owner_9", "chats": {alt_owner: stale_alt_dm},
        })
        access.files.pop("owner-chats.json", None)
        stale_tid = "99" * 16
        write_json(topic_file(self.state, stale_tid), {
            "topic_id": stale_tid, "chat_id": stale_alt_dm, "workdir": str(self.root),
        })
        self.assertFalse(butler_asks.topic_ok(self.state, stale_tid, stale_alt_dm, access))
        code, _, _, _, _ = self._run_set(
            "om_stale_alt", {"ask_butler": {"ask": "转管家", "why": "stale"}},
            job_fields={"turn_source": _owner_source("om_stale_alt")},
            topic_id=stale_tid, chat_id=stale_alt_dm, argv=argv, owner=owner,
        )
        self.assertEqual(code, checkpoint_cli.BAD)


class AfterJobVisibleNoticeTest(butler_asks_tests.Case):
    """after_job 消费阶段拒收/跳过 ask_lead 与 ask_butler 时必发可见提醒，且不重复提醒、不锁死后续直发轮。"""

    PID = "p9988776655a"

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ, {turn_source.SWITCH: "1", projects.ENV: "1", butler.ENV: "1"}))
        projects.create(self.state, projects.new_record(chat_id=butler_asks_tests.CHAT, name="通知测试专项",
                                                        project_id=self.PID))
        write_json(topic_file(self.state, butler_asks_tests.TOPIC), {
            **read_object(topic_file(self.state, butler_asks_tests.TOPIC)),
            "project": projects.project_field(self.PID, projects.MEMBER),
        })
        projects.add_member(self.state, self.PID, butler_asks_tests.TOPIC)

    def _lead_turn(self, key: str, ask: dict, **fields):
        cp = self.state / f"{key}.cp.json"
        cp.write_text(json.dumps({butler_asks.LEAD_FIELD: ask}, ensure_ascii=False))
        upsert_job_record(
            self.state, key, status="done", verified_reply_authorized=True, job_id=90,
            topic_id=butler_asks_tests.TOPIC, chat_id=butler_asks_tests.CHAT, message_id=key,
            sender_id=butler_asks_tests.OWNER, user_text="请负责人安排", checkpoint_path=str(cp), **fields,
        )
        return SimpleNamespace(message_id=key, job_id=90, topic_id=butler_asks_tests.TOPIC,
                               chat_id=butler_asks_tests.CHAT)

    def test_non_direct_ask_lead_and_paused_project_emit_visible_notice(self):
        ask = {"ask": "另开只读话题复审", "why": "换模型", "back": True}
        for key, source in (
            ("lead-p1-9", turn_source.stamp(turn_source.LEAD)),
            ("main-relay-9", turn_source.stamp(turn_source.RELAY)),
            ("revisit-wake-9", _wake_source()),
        ):
            with self.subTest(key=key):
                self.send_message.reset_mock()
                job = self._lead_turn(key, ask, turn_source=source)
                self.assertTrue(member_asks.collect(self.gateway, job, self.ctx))
                self.assertEqual(self.send_message.call_count, 1)
                text = self.send_message.call_args.args[2]
                self.assertIn("⚠️", text)
                self.assertIn("交给本专项负责人", text)
                self.assertIn("没有自动发出", text)
                rec = read_object(butler_asks.lead_record_path(self.state, key))
                self.assertEqual(rec["state"], "not_owner")

        # Non-dedup: a subsequent direct owner turn with the same words is NOT blocked by the failed notice record.
        self.send_message.reset_mock()
        direct_job = self._lead_turn("om_direct_ok", ask, turn_source=_owner_source("om_direct_ok"))
        self.assertTrue(member_asks.collect(self.gateway, direct_job, self.ctx))

        # Paused project: direct owner turn writing ask_lead emits visible project-inactive notice.
        projects.update(self.state, self.PID, lambda d: d.update(state=projects.PAUSED))
        self.send_message.reset_mock()
        paused_job = self._lead_turn("om_paused_lead", {"ask": "请负责人安排核验", "why": "同专项"},
                                     turn_source=_owner_source("om_paused_lead"))
        self.assertFalse(member_asks.collect(self.gateway, paused_job, self.ctx))
        self.assertEqual(self.send_message.call_count, 1)
        self.assertIn("专项已暂停", self.send_message.call_args.args[2])

    def test_redirected_ask_butler_on_non_direct_turn_emits_single_notice(self):
        cp = self.state / "lead_redir.cp.json"
        cp.write_text(json.dumps({
            butler_asks.FIELD: {"ask": "请另一专项负责人评估接口", "why": "跨专项", "back": True},
        }, ensure_ascii=False))
        upsert_job_record(
            self.state, "lead-redir-1", status="done", verified_reply_authorized=True, job_id=95,
            topic_id=butler_asks_tests.TOPIC, chat_id=butler_asks_tests.CHAT, message_id="lead-redir-1",
            sender_id=butler_asks_tests.OWNER, user_text="请评估", checkpoint_path=str(cp),
            turn_source=turn_source.stamp(turn_source.LEAD),
        )
        job = SimpleNamespace(message_id="lead-redir-1", job_id=95, topic_id=butler_asks_tests.TOPIC,
                              chat_id=butler_asks_tests.CHAT)
        self.send_message.reset_mock()
        self.assertFalse(member_asks.collect(self.gateway, job, self.ctx))
        self.assertEqual(self.send_message.call_count, 0)
        butler_asks.collect(self.gateway, job, self.ctx)
        self.assertEqual(self.send_message.call_count, 1)
        self.assertIn("⚠️", self.send_message.call_args.args[2])
        self.assertIn("转交管家", self.send_message.call_args.args[2])

    def test_tell_ignored_logs_unreadable_topic_instead_of_silent_return(self):
        broken_topic = "bb" * 16
        bad_path = topic_file(self.state, broken_topic)
        bad_path.parent.mkdir(parents=True, exist_ok=True)
        bad_path.write_text("{not-valid-json", encoding="utf-8")
        logs: list[str] = []
        self.gateway.runtime.log = logs.append
        self.send_message.reset_mock()
        rec = {"job_id": 99, "key": "lead-broken-1", "topic_id": broken_topic,
               "chat_id": butler_asks_tests.CHAT, "message_id": "lead-broken-1"}
        job = SimpleNamespace(message_id="lead-broken-1", job_id=99, topic_id=broken_topic,
                              chat_id=butler_asks_tests.CHAT)
        butler_asks.tell_ignored(
            self.gateway, job, self.ctx, rec,
            target=butler_asks.TARGET_BUTLER, reason="not_owner", line="⚠️ 未转交",
        )
        self.assertEqual(self.send_message.call_count, 0)
        self.assertTrue(any("ignored ask topic unreadable" in line for line in logs), logs)


class DynamicPromptBoundaryTest(UnifiedCase):
    """提示词按轮次实际能力拼装：非直发轮隐藏三字段并明写红线；直发轮改写为写入后再说明已登记。"""

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ, {
            turn_source.SWITCH: "1", projects.ENV: "1", butler.ENV: "1", topic_first.SWITCH: "1",
        }))
        self.app.runtime.access.agent_chat = lambda chat, group=None: chat == "oc_owner_dm"
        self.runs = self.app.apps["claude"].runs
        self.pid = "p2234567890b"
        projects.create(self.ctx.state_dir, projects.new_record(chat_id="oc_owner_dm", name="测试专项", project_id=self.pid))
        self.member = "cd" * 16
        self.independent = "ef" * 16
        self.member_ctx = make_context(self.root, topic_id=self.member,
                                       history_path=self.ctx.state_dir / "topics" / self.member / "history.jsonl")
        self.ind_ctx = make_context(self.root, topic_id=self.independent,
                                    history_path=self.ctx.state_dir / "topics" / self.independent / "history.jsonl")
        write_topic(self.member_ctx, {"binding_revision": 1, "chat_id": "oc_owner_dm",
                                      "project": projects.project_field(self.pid, projects.MEMBER)})
        write_topic(self.ind_ctx, {"binding_revision": 1, "chat_id": "oc_owner_dm"})
        projects.add_member(self.ctx.state_dir, self.pid, self.member)

    def _prompt_pair(self, ctx, job):
        system = self.runs.bridge_rules(ctx, job, system=True)
        note = self.runs._checkpoint_note(ctx, job)
        return system, note

    def test_non_direct_turns_hide_all_three_fields_and_state_redline(self):
        cp_path = str(self.ctx.state_dir / "checkpoints" / "non-direct.json")
        for label, mid, src in (
            ("lead", "lead-p1-1", turn_source.stamp(turn_source.LEAD)),
            ("relay", "main-r1", turn_source.stamp(turn_source.RELAY)),
            ("bridge_wake", "revisit-1", _wake_source()),
        ):
            job = make_job(job_id=2, message_id=mid, topic_id=self.member, chat_id="oc_owner_dm",
                           result_backend="claude", user_text="继续推进", checkpoint_path=cp_path, turn_source=src)
            for tf in ("1", "0"):
                with self.subTest(kind=label, topic_first=tf), mock.patch.dict(os.environ, {topic_first.SWITCH: tf}):
                    system, note = self._prompt_pair(self.member_ctx, job)
                    combined = system + "\n" + note
                    for hidden in CROSS_ROLE_FIELDS:
                        self.assertNotIn(hidden, combined)
                    self.assertIn("没有开放跨角色发送通道", combined)
                    self.assertIn("不要在正文里说已经", combined)

    def test_direct_member_and_independent_turns_match_actual_channels_and_post_write_wording(self):
        cp_path = str(self.ctx.state_dir / "checkpoints" / "direct.json")
        member_job = make_job(job_id=3, message_id="om_direct_m", topic_id=self.member, chat_id="oc_owner_dm",
                              sender_id="owner", result_backend="claude", user_text="帮忙看看",
                              checkpoint_path=cp_path, turn_source=_owner_source("om_direct_m"))
        system, note = self._prompt_pair(self.member_ctx, member_job)
        for name in CROSS_ROLE_FIELDS:
            self.assertIn(name, system)
            self.assertIn(name, note)
        self.assertIn("写入检查点后再说明已登记，由 Bridge 轮后发出", system)
        self.assertIn("只有成功写入本轮检查点后，才在回复里说明已登记", note)
        self.assertIn("本轮结束后由 Bridge 发出", note)

        ind_job = make_job(job_id=4, message_id="om_direct_i", topic_id=self.independent, chat_id="oc_owner_dm",
                           sender_id="owner", result_backend="claude", user_text="帮忙看看",
                           checkpoint_path=cp_path, turn_source=_owner_source("om_direct_i"))
        ind_sys, ind_note = self._prompt_pair(self.ind_ctx, ind_job)
        self.assertNotIn("ask_lead", ind_sys + "\n" + ind_note)
        self.assertIn("collab_ask", ind_sys)
        self.assertIn("ask_butler", ind_sys)

    def test_collab_reply_hides_ask_lead_and_ask_butler(self):
        cp_path = str(self.ctx.state_dir / "checkpoints" / "reply.json")
        reply_job = make_job(job_id=5, message_id="collab-c1-reply-1", topic_id=self.member, chat_id="oc_owner_dm",
                             result_backend="claude", user_text="协助方答复", checkpoint_path=cp_path,
                             turn_source=_reply_source())
        system, note = self._prompt_pair(self.member_ctx, reply_job)
        combined = system + "\n" + note
        self.assertNotIn("ask_lead", combined)
        self.assertNotIn("ask_butler", combined)
        self.assertIn("协作答复续接轮", system)

    def test_lead_and_butler_rules_require_tool_success_before_claiming_sent(self):
        self.assertTrue(any("只有对应工具调用返回成功后" in line for line in project_lead.TOOL_RULES))
        self.assertTrue(any("只有对应工具调用返回成功后" in line for line in prompts.BUTLER_RULES))


class ProjectRuleAudienceTest(unittest.TestCase):
    """专项规矩可选受众过滤（all/lead/topic），兼容旧数据、不新增环境变量开关。"""

    PID = "a1b2c3d4e5f6"
    CHAT = "oc_owner_dm"
    T1 = "a1" * 32
    LEAD = projects.lead_topic_id(CHAT, PID)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        patcher = mock.patch.dict(os.environ, {name: value for name, value in os.environ.items()
                                               if not name.startswith(("COVEY_", "LARK_BRIDGE_"))} | UNSET_OFF
                                  | {memory.ENV: "1", projects.ENV: "1", projects.MEMORY_ENV: "1"}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        memory_turn._plans.clear()
        old_state = butler._state
        butler.configure_state(self.state)
        self.addCleanup(butler.configure_state, old_state)
        projects.create(self.state, projects.new_record(chat_id=self.CHAT, name="受众测试专项", project_id=self.PID,
                                                        now=time.time()))
        write_topic(self.state, topic_id=self.T1, topic_number=7, chat_id=self.CHAT, title="子话题7",
                    project=projects.project_field(self.PID, projects.MEMBER))
        projects.add_member(self.state, self.PID, self.T1)
        write_topic(self.state, topic_id=self.LEAD, chat_id=self.CHAT, title="负责人",
                    project=projects.project_field(self.PID, projects.LEAD))

    def test_lead_only_and_topic_only_rules_filter_across_pack_turns_search_and_picks(self):
        legacy = memstore.add(self.state, kind="rule", scope="project", owner_key=self.PID,
                              text="所有改动提交前必须跑单测", said="summary", by="lead")
        lead_only = memstore.add(self.state, kind="rule", scope="project", owner_key=self.PID,
                                 text="本专项有空闲并发位时优先留给核心主线调度", said="summary", by="lead",
                                 audience="lead")
        topic_only = memstore.add(self.state, kind="rule", scope="project", owner_key=self.PID,
                                  text="子话题交付报告里必须附短提交号", said="summary", by="lead",
                                  audience="topic")
        lead_note = memstore.add(self.state, kind="note", scope="project", owner_key=self.PID,
                                 text="负责人内部并发调度配额参考表", said="summary", by="lead",
                                 audience="lead")
        self.assertEqual((legacy.audience, lead_only.audience, topic_only.audience), ("", "lead", "topic"))

        # Member topic rules_of & block see legacy ("") and topic_only, NOT lead_only.
        carried, _ = memory_turn.rules_of(self.state, topic=self.T1, project=self.PID, owner=True, lead=False)
        carried_refs = {entry.ref for entry in carried}
        self.assertIn(legacy.ref, carried_refs)
        self.assertIn(topic_only.ref, carried_refs)
        self.assertNotIn(lead_only.ref, carried_refs)

        # Project lead store_memory sees legacy ("") and lead_only, NOT topic_only.
        record = projects.read_record(self.state, self.PID)
        lines, _, _ = project_lead.store_memory(self.state, record)
        pack_text = "\n".join(lines)
        self.assertIn("所有改动提交前必须跑单测", pack_text)
        self.assertIn("优先留给核心主线调度", pack_text)
        self.assertNotIn("子话题交付报告里必须附短提交号", pack_text)

        # Search / show / list for member topic hide lead_only rule & lead_note; lead sees them.
        member_hits = memory_search.search(self.state, "核心主线调度", topic_id=self.T1, owner=True)
        self.assertNotIn(lead_only.ref, {row["ref"] for row in member_hits})
        self.assertIsNone(memory_search.show(self.state, lead_only.code, topic_id=self.T1, owner=True))
        self.assertNotIn(lead_only.ref, {row["ref"] for row in memory_search.listing(self.state, self.T1, owner=True)})

        lead_hits = memory_search.search(self.state, "核心主线调度", topic_id=self.LEAD, owner=True)
        self.assertIn(lead_only.ref, {row["ref"] for row in lead_hits})
        self.assertIsNotNone(memory_search.show(self.state, lead_only.code, topic_id=self.LEAD, owner=True))

        # memory_picks refuses handing a lead-only note to a member topic.
        taken, refused = memory_picks.check(self.state, [lead_note.code], project=self.PID)
        self.assertEqual(taken, [])
        self.assertTrue(any("负责人专用" in line for line in refused))

    def test_project_remember_and_revise_support_audience_and_reject_invalid_values(self):
        upsert_job_record(self.state, "lead-job-1", job_id=1, topic_id=self.LEAD, chat_id=self.CHAT,
                          message_id="lead-job-1", status="running")
        env = SimpleNamespace(state_dir=self.state, chat=lambda: self.CHAT)
        res = project_tools.project_remember(env, Request("r1", "project_remember", {
            "kind": "rule", "text": "同一条修复线多轮复审复用原复审话题", "audience": "lead",
        }, "lead-job-1", 0.0))
        self.assertTrue(res["ok"])
        entry = memstore.find(self.state, res["data"]["ref"])
        self.assertEqual(entry.audience, "lead")

        # Update audience-only back to all ("") and supersede preserving audience.
        rev = project_tools.project_memory_revise(env, Request("r2", "project_memory_revise", {
            "op": "update", "id": entry.code, "audience": "all",
        }, "lead-job-1", 0.0))
        self.assertTrue(rev["ok"])
        self.assertEqual(memstore.find(self.state, entry.ref).audience, "")

        rev2 = project_tools.project_memory_revise(env, Request("r3", "project_memory_revise", {
            "op": "update", "id": entry.code, "audience": "lead",
        }, "lead-job-1", 0.0))
        self.assertTrue(rev2["ok"])
        self.assertEqual(memstore.find(self.state, entry.ref).audience, "lead")

        sup = project_tools.project_memory_revise(env, Request("r4", "project_memory_revise", {
            "op": "supersede", "id": entry.code, "text": "同一条修复线多轮复审直接往原复审话题追话",
        }, "lead-job-1", 0.0))
        self.assertTrue(sup["ok"])
        new_entry = memstore.find(self.state, f"project:{self.PID}:{sup['data']['id']}")
        self.assertEqual(new_entry.audience, "lead")

        with self.assertRaises(ValueError):
            project_tools.project_remember(env, Request("r5", "project_remember", {
                "kind": "rule", "text": "测试无效受众", "audience": "everyone",
            }, "lead-job-1", 0.0))

    def test_supersede_preserves_audience_across_butler_and_memory_gate(self):
        lead_rule = memstore.add(self.state, kind="rule", scope="project", owner_key=self.PID,
                                 text="本专项有空闲并发位时必须保留一条主线推进", said="summary",
                                 by="lead", audience="lead")
        env = SimpleNamespace(state_dir=self.state, chat=lambda: self.CHAT)

        # 1) Butler memory_revise(action="supersede") preserves audience="lead".
        res = butler_knowledge.memory_revise(env, {
            "key": lead_rule.code, "action": "supersede",
            "text": "本专项有空闲并发位时至少保留两条主线推进", "why": "提高并发",
        })
        self.assertTrue(res["ok"], res)
        new_entry = memstore.find(self.state, res["data"]["ref"])
        self.assertEqual(new_entry.audience, "lead")
        carried, _ = memory_turn.rules_of(self.state, topic=self.T1, project=self.PID, owner=True, lead=False)
        self.assertNotIn(new_entry.ref, {e.ref for e in carried})
        lead_lines, _, _ = project_lead.store_memory(self.state, projects.read_record(self.state, self.PID))
        self.assertIn("至少保留两条主线推进", "\n".join(lead_lines))

        # 2) core/memory_gate.revise(action="supersede") preserves audience="lead".
        gated = memory_gate.revise(
            self.state, new_entry.ref, "supersede", proof=None, by="butler", source="butler",
            text="本专项有空闲并发位时固定保留主线槽位不挤停", why="统一表述",
        )
        self.assertEqual(gated.entry.audience, "lead")
        carried2, _ = memory_turn.rules_of(self.state, topic=self.T1, project=self.PID, owner=True, lead=False)
        self.assertNotIn(gated.entry.ref, {e.ref for e in carried2})

    def test_lead_butler_knowledge_memory_search_hides_topic_only_entries(self):
        shared = memstore.add(self.state, kind="rule", scope="project", owner_key=self.PID,
                              text="上线核验基准检查清单全员遵守", said="summary", by="lead")
        lead_only = memstore.add(self.state, kind="rule", scope="project", owner_key=self.PID,
                                 text="上线核验并发调度检查清单仅负责人读", said="summary", by="lead",
                                 audience="lead")
        topic_only = memstore.add(self.state, kind="rule", scope="project", owner_key=self.PID,
                                  text="上线核验交付附短号检查清单仅子话题读", said="summary", by="lead",
                                  audience="topic")
        env = SimpleNamespace(state_dir=self.state, chat=lambda: self.CHAT)

        # Non-empty query branch: lead sees shared + lead_only, never topic_only.
        q_res = butler_knowledge.memory_search(env, {"query": "上线核验 检查清单"}, lead=self.PID)
        self.assertTrue(q_res["ok"], q_res)
        q_refs = {item["ref"] for item in q_res["data"]["items"]}
        self.assertIn(shared.ref, q_refs)
        self.assertIn(lead_only.ref, q_refs)
        self.assertNotIn(topic_only.ref, q_refs)

        # Empty query branch: lead sees shared + lead_only, never topic_only.
        e_res = butler_knowledge.memory_search(env, {"query": ""}, lead=self.PID)
        self.assertTrue(e_res["ok"], e_res)
        e_refs = {item["ref"] for item in e_res["data"]["items"]}
        self.assertIn(shared.ref, e_refs)
        self.assertIn(lead_only.ref, e_refs)
        self.assertNotIn(topic_only.ref, e_refs)

        # Butler (lead="") still sees all entries including topic_only.
        b_res = butler_knowledge.memory_search(env, {"query": "", "project": self.PID}, lead="")
        b_refs = {item["ref"] for item in b_res["data"]["items"]}
        self.assertIn(topic_only.ref, b_refs)

    def test_legacy_covey_memory_off_project_view_filters_audience(self):
        memstore.add(self.state, kind="rule", scope="project", owner_key=self.PID,
                     text="全员可见构建前跑门禁", said="summary", by="lead")
        memstore.add(self.state, kind="rule", scope="project", owner_key=self.PID,
                     text="负责人专用并发排班原则", said="summary", by="lead", audience="lead")
        memstore.add(self.state, kind="rule", scope="project", owner_key=self.PID,
                     text="子话题专用汇报附短提交号", said="summary", by="lead", audience="topic")
        ctx = SimpleNamespace(state_dir=self.state, topic_id=self.T1)
        job = SimpleNamespace(topic_id=self.T1, job_id=1, chat_id=self.CHAT)
        with mock.patch.dict(os.environ, {memory.ENV: "0"}):
            view = project_context.memory_view(ctx, job)
            member_texts = [item["text"] for item in view["kept"]]
            self.assertIn("全员可见构建前跑门禁", member_texts)
            self.assertIn("子话题专用汇报附短提交号", member_texts)
            self.assertNotIn("负责人专用并发排班原则", member_texts)

            rendered = project_context.block(ctx, job, resumed=False)
            self.assertIn("全员可见构建前跑门禁", rendered)
            self.assertIn("子话题专用汇报附短提交号", rendered)
            self.assertNotIn("负责人专用并发排班原则", rendered)

            record = projects.read_record(self.state, self.PID)
            pack = project_lead.state_pack(self.state, record, "lead-legacy-1", full=True, receipts=[])
            self.assertIn("全员可见构建前跑门禁", pack)
            self.assertIn("负责人专用并发排班原则", pack)
            self.assertNotIn("子话题专用汇报附短提交号", pack)

    def test_project_memory_revise_audience_only_uses_revise_refusal_for_owner_entries(self):
        upsert_job_record(self.state, "lead-job-own", job_id=2, topic_id=self.LEAD, chat_id=self.CHAT,
                          message_id="lead-job-own", status="running")
        owner_rule = memstore.add(self.state, kind="rule", scope="project", owner_key=self.PID,
                                  text="用户亲口定的本专项永远不关闭", said="owner", by="owner")
        env = SimpleNamespace(state_dir=self.state, chat=lambda: self.CHAT)
        with mock.patch.object(project_tools, "revise_refusal", wraps=project_tools.revise_refusal) as spy:
            with self.assertRaisesRegex(ValueError, "用户定的规矩"):
                project_tools.project_memory_revise(env, Request("r-own", "project_memory_revise", {
                    "op": "update", "id": owner_rule.code, "audience": "lead",
                }, "lead-job-own", 0.0))
            self.assertEqual(spy.call_count, 1)
            self.assertEqual(spy.call_args.args[0], "update")

    def test_audience_filtering_and_supersede_consistent_in_file_and_db_modes(self):
        for mode_name, make_home in (("file", file_home), ("db", db_home)):
            with self.subTest(mode=mode_name):
                home = make_home(self)
                memory_turn._plans.clear()
                pid = "b1c2d3e4f5a6"
                chat = "oc_mode_dm"
                t1 = "b1" * 32
                lead_tid = projects.lead_topic_id(chat, pid)
                projects.create(home.state, projects.new_record(
                    chat_id=chat, name=f"模式专项-{mode_name}", project_id=pid, now=time.time(),
                ))
                write_topic(home.state, topic_id=t1, topic_number=3, chat_id=chat, title="成员话题",
                            project=projects.project_field(pid, projects.MEMBER))
                projects.add_member(home.state, pid, t1)
                write_topic(home.state, topic_id=lead_tid, chat_id=chat, title="负责人",
                            project=projects.project_field(pid, projects.LEAD))

                shared = memstore.add(home.state, kind="rule", scope="project", owner_key=pid,
                                      text="模式核验公共构建规矩", said="summary", by="lead")
                lead_only = memstore.add(home.state, kind="rule", scope="project", owner_key=pid,
                                         text="模式核验负责人并发排班规矩", said="summary", by="lead",
                                         audience="lead")
                topic_only = memstore.add(home.state, kind="rule", scope="project", owner_key=pid,
                                          text="模式核验子话题输出短号规矩", said="summary", by="lead",
                                          audience="topic")

                carried, _ = memory_turn.rules_of(home.state, topic=t1, project=pid, owner=True, lead=False)
                carried_refs = {e.ref for e in carried}
                self.assertIn(shared.ref, carried_refs)
                self.assertIn(topic_only.ref, carried_refs)
                self.assertNotIn(lead_only.ref, carried_refs)

                env = SimpleNamespace(state_dir=home.state, chat=lambda: chat)
                lead_hits = butler_knowledge.memory_search(env, {"query": "模式核验"}, lead=pid)
                hit_refs = {item["ref"] for item in lead_hits["data"]["items"]}
                self.assertIn(lead_only.ref, hit_refs)
                self.assertNotIn(topic_only.ref, hit_refs)

                sup = butler_knowledge.memory_revise(env, {
                    "key": lead_only.code, "action": "supersede",
                    "text": "模式核验负责人并发排班新规矩", "why": "迭代",
                })
                self.assertTrue(sup["ok"], sup)
                after = memstore.find(home.state, sup["data"]["ref"])
                self.assertEqual(after.audience, "lead")
                carried_after, _ = memory_turn.rules_of(home.state, topic=t1, project=pid, owner=True, lead=False)
                self.assertNotIn(after.ref, {e.ref for e in carried_after})
                memory_turn._plans.clear()


class HandoffBounceAndObserveTest(UnifiedCase):
    """轮后 Layer-1 结构化硬检退回与 Layer-2 磁盘记录观察器（绝不读 tool_trace，观察期不退回）。"""

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ, {
            turn_source.SWITCH: "1", projects.ENV: "1", butler.ENV: "1",
        }))
        self.app.runtime.access.agent_chat = lambda chat, group=None: chat == "oc_owner_dm"
        self.runs = self.app.apps["claude"].runs
        self.pid = "p3234567890c"
        projects.create(self.ctx.state_dir, projects.new_record(chat_id="oc_owner_dm", name="核验专项", project_id=self.pid))
        self.topic_id = "12" * 16
        self.lead_id = projects.lead_topic_id("oc_owner_dm", self.pid)
        self.butler_id = butler.butler_topic_id("oc_owner_dm")
        self.tctx = make_context(self.root, topic_id=self.topic_id,
                                 history_path=self.ctx.state_dir / "topics" / self.topic_id / "history.jsonl")
        self.lctx = make_context(self.root, topic_id=self.lead_id,
                                 history_path=self.ctx.state_dir / "topics" / self.lead_id / "history.jsonl")
        self.bctx = make_context(self.root, topic_id=self.butler_id,
                                 history_path=self.ctx.state_dir / "topics" / self.butler_id / "history.jsonl")
        write_topic(self.tctx, {"binding_revision": 1, "chat_id": "oc_owner_dm",
                                "project": projects.project_field(self.pid, projects.MEMBER)})
        write_topic(self.lctx, {"binding_revision": 1, "chat_id": "oc_owner_dm",
                                "project": projects.project_field(self.pid, projects.LEAD)})
        write_topic(self.bctx, {"binding_revision": 1, "chat_id": "oc_owner_dm", "main_thread": True})
        projects.add_member(self.ctx.state_dir, self.pid, self.topic_id)

    def _result(self, text: str) -> RunResult:
        run_id = "00000000-0000-4000-8000-000000000001"
        sid = "11111111-2222-4333-8444-555555555555"
        reply = VerifiedRootReply(backend="claude", run_id=run_id, session_id=sid,
                                  boundary=("u1",), message_ids=("a1",), text=text)
        outcome = ExecutionOutcome(status="completed", identity_confirmed=True, cleanup_confirmed=True,
                                   protection_confirmed=True, resume_allowed=True, reply_fingerprint=reply.fingerprint)
        return RunResult(text=text, session_id=sid, is_error=False, public_reply=reply, outcome=outcome)

    def test_layer1_bounces_non_direct_checkpoint_cross_role_field_and_skips_direct_answer_turn(self):
        from covey.app.turns import handoff_bounce

        cp_bad = self.ctx.state_dir / "checkpoints" / "lead-bad-1.json"
        write_json(cp_bad, {"phase": "收尾", "ask_butler": {"ask": "转另一专项", "why": "跨专项"}})
        bad_job = make_job(job_id=20, message_id="lead-bad-1", topic_id=self.topic_id, chat_id="oc_owner_dm",
                           checkpoint_path=str(cp_bad), turn_source=turn_source.stamp(turn_source.LEAD))
        bounce = handoff_bounce.due(self.runs, self.tctx, bad_job, self._result("已向另一专项发起咨询"))
        self.assertIsNotNone(bounce)
        self.assertEqual(bounce.fields, ("ask_butler",))
        self.assertIn('"ask_butler":null', bounce.prompt())
        self.assertIn("已发起咨询", bounce.prompt())

        # Once bounced, _already_bounced prevents a second bounce in the same turn.
        bad_job.handoff_bounce = {"reasons": list(bounce.reasons), "how": "replaced"}
        self.assertIsNone(handoff_bounce.due(self.runs, self.tctx, bad_job, self._result("再次检查")))
        self.assertTrue(question_bounce._already_bounced(self.tctx, bad_job, lambda _: None))

        # Direct answer turn with valid collab_ask / ask_lead / ask_butler does NOT bounce.
        cp_ok = self.ctx.state_dir / "checkpoints" / "answer-q10.json"
        write_json(cp_ok, {"phase": "收尾", "collab_ask": [{"to": "T2", "question": "查"}],
                           "ask_lead": {"ask": "另开话题", "why": "复审"}})
        ok_job = make_job(job_id=21, message_id="answer-q10", topic_id=self.topic_id, chat_id="oc_owner_dm",
                          sender_id="owner", checkpoint_path=str(cp_ok), turn_source=_answer_source("q10"))
        self.assertIsNone(handoff_bounce.due(self.runs, self.tctx, ok_job, self._result("已登记咨询，由 Bridge 轮后发出")))

    def test_layer2_observe_only_checks_disk_records_for_all_three_roles_and_never_bounces(self):
        from covey.app.turns import handoff_bounce

        # 1) Topic unbacked strong claim -> recorded on job & disk, no bounce.
        cp_empty = self.ctx.state_dir / "checkpoints" / "lead-obs-1.json"
        write_json(cp_empty, {"phase": "收尾"})
        upsert_job_record(self.ctx.state_dir, "lead-obs-1", job_id=31, topic_id=self.topic_id, chat_id="oc_owner_dm",
                          message_id="lead-obs-1", status="running")
        t_job = make_job(job_id=31, message_id="lead-obs-1", topic_id=self.topic_id, chat_id="oc_owner_dm",
                         checkpoint_path=str(cp_empty), turn_source=turn_source.stamp(turn_source.LEAD))
        obs = handoff_bounce.observe_unbacked(self.runs, self.tctx, t_job,
                                              self._result("我已向另一专项发起跨专项只读咨询，待对方返回后继续。"))
        self.assertIsNotNone(obs)
        self.assertEqual((obs["role"], obs["claimed"], obs["backed"]), ("topic", True, False))
        self.assertEqual(t_job.handoff_claim_observe["role"], "topic")
        self.assertEqual(find_job_record(self.ctx.state_dir, "lead-obs-1")["handoff_claim_observe"]["role"], "topic")
        self.assertFalse(t_job.handoff_bounce)

        # Normal member hand-back / negated / past statements -> 0 false positives.
        for benign in (
            "完整排查报告和待定项已交回专项负责人汇总。",
            "本轮未向管家转交，也没有发起跨专项咨询。",
            "上一轮已转给管家处理，这一轮只核对本地日志。",
        ):
            with self.subTest(benign=benign):
                self.assertIsNone(handoff_bounce.observe_unbacked(self.runs, self.tctx, t_job, self._result(benign)))

        # 2) Lead role: unbacked -> observed; backed by projects/<pid>.json["acted"] -> silent (even with no tool_trace).
        upsert_job_record(self.ctx.state_dir, "om_lead_1", job_id=32, topic_id=self.lead_id, chat_id="oc_owner_dm",
                          message_id="om_lead_1", status="running")
        l_job = make_job(job_id=32, message_id="om_lead_1", topic_id=self.lead_id, chat_id="oc_owner_dm",
                         sender_id="owner", turn_source=_owner_source("om_lead_1"))
        l_obs = handoff_bounce.observe_unbacked(self.runs, self.lctx, l_job, self._result("我已转交管家处理此事。"))
        self.assertIsNotNone(l_obs)
        self.assertEqual(l_obs["role"], "lead")

        projects.update(self.ctx.state_dir, self.pid, lambda d: d.setdefault("acted", []).append({
            "job": "om_lead_1", "whats": ["ask_butler"], "at": time.time(),
        }))
        self.assertIsNone(handoff_bounce.observe_unbacked(self.runs, self.lctx, l_job, self._result("我已转交管家处理此事。")))

        # 3) Butler role: unbacked -> observed; backed by butler_opened disk record -> silent.
        upsert_job_record(self.ctx.state_dir, "om_butler_1", job_id=33, topic_id=self.butler_id, chat_id="oc_owner_dm",
                          message_id="om_butler_1", status="running")
        b_job = make_job(job_id=33, message_id="om_butler_1", topic_id=self.butler_id, chat_id="oc_owner_dm",
                         sender_id="owner", turn_source=_owner_source("om_butler_1"))
        b_obs = handoff_bounce.observe_unbacked(self.runs, self.bctx, b_job, self._result("已转给网关专项负责人处理。"))
        self.assertIsNotNone(b_obs)
        self.assertEqual(b_obs["role"], "butler")

        butler_opened.save(
            butler_opened.record_path(self.ctx.state_dir, SimpleNamespace(id="req-1")),
            {"job_key": "om_butler_1", "answer": {"ok": True, "text": "已转给负责人", "data": {}}},
        )
        self.assertIsNone(handoff_bounce.observe_unbacked(self.runs, self.bctx, b_job, self._result("已转给网关专项负责人处理。")))

    def test_layer1_runs_rerun_end_to_end_clears_checkpoint_and_replaces_reply(self):
        from covey.core import handoff_gate

        cp_bad = self.ctx.state_dir / "checkpoints" / "lead-e2e-1.json"
        write_json(cp_bad, {"phase": "收尾", "ask_butler": {"ask": "转另一专项", "why": "跨专项"}})
        job = make_job(job_id=40, message_id="lead-e2e-1", topic_id=self.topic_id, chat_id="oc_owner_dm",
                       user_text="继续推进", checkpoint_path=str(cp_bad),
                       turn_source=turn_source.stamp(turn_source.LEAD))
        job.cancel_event = threading.Event()
        job.bridge_run_id = str(uuid.uuid4())
        calls = []

        def fake_backend(request):
            calls.append(request)
            if len(calls) == 1:
                return self._result("我已转交管家处理此事。")
            write_json(cp_bad, {"phase": "收尾"})
            return self._result("排查结论与下一步建议已写进正文和 next_step，待负责人统筹安排。")

        with mock.patch.object(self.runs.harness.backend, "run", side_effect=fake_backend), \
                mock.patch.object(self.runs, "_leave_checkpoint_question"), \
                mock.patch.object(self.runs, "_bridge_note") as note:
            result = self.runs._run(self.tctx, job, "11111111-2222-4333-8444-555555555555", None, RunCallbacks(),
                                    job.user_text, "规则", ())
        self.assertEqual(len(calls), 2)
        self.assertTrue(calls[1].prompt.startswith("[Bridge 退回回复]"))
        self.assertIn('"ask_butler":null', calls[1].prompt)
        self.assertEqual(result.text, "排查结论与下一步建议已写进正文和 next_step，待负责人统筹安排。")
        self.assertEqual(job.handoff_bounce, {"reasons": [handoff_gate.NOT_DIRECT], "how": question_bounce.REPLACED})
        self.assertEqual(find_job_record(self.ctx.state_dir, "lead-e2e-1")[handoff_gate.BOUNCE_FIELD], job.handoff_bounce)
        self.assertEqual(job.handoff_claim_observe, {})
        note.assert_called_once()
