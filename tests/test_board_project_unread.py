"""工作台一期看板、网页与飞书统一未读与可见性口径测试。"""
from __future__ import annotations

import json
import os
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import UNSET_OFF, enter_context
from support.records import state_dir, write_job, write_topic
from test_project_lead import CHAT, LEAD, PID
from test_web_sync import T0, WebCase

from covey.app.panels import digest, overview, pins
from covey.app.web import web_collect
from covey.cards.board import groups as board_card_groups
from covey.core import board_read, butler as core_butler, desk_state, projects
from covey.core.history_storage import append_history
from covey.core.state import DAY, write_json
from covey.core.topic_seen import read_seen

T_DEL = "a1" * 16
T_OWN = "b2" * 16
T_LOOSE = "c3" * 16
T_EPH = "d4" * 16
HOUR = 3600.0


class BoardProjectUnreadTest(unittest.TestCase):
    def setUp(self):
        self.state = Path(state_dir(self))
        self.addCleanup(core_butler.configure_state, core_butler.configure_state(self.state))
        env = {k: v for k, v in os.environ.items() if not k.startswith(("COVEY_", "LARK_BRIDGE_"))}
        enter_context(self, mock.patch.dict(os.environ, {
            **env, **UNSET_OFF, projects.ENV: "1", "COVEY_PINNED_OVERVIEW": "1",
        }, clear=True))
        self.now = time.time()
        projects.create(self.state, {
            **projects.new_record(chat_id=CHAT, name="一期验证专项", project_id=PID),
            "threads": [T_DEL, T_OWN],
        })
        write_topic(self.state, topic_id=LEAD, chat_id=CHAT, harness_id="claude",
                    project=projects.project_field(PID, projects.LEAD))
        write_topic(self.state, topic_id=T_DEL, chat_id=CHAT, harness_id="claude", topic_number=10,
                    root_id="om_r10", project=projects.project_field(PID, projects.MEMBER),
                    origin={"kind": "main", "by": "lead"})
        desk_state.set_initial(self.state, T_DEL, desk_state=desk_state.STATE_OPEN,
                               custody=desk_state.CUSTODY_DELEGATED, custody_by="lead_open", now=self.now - 1000)
        write_topic(self.state, topic_id=T_OWN, chat_id=CHAT, harness_id="claude", topic_number=11,
                    root_id="om_r11", project=projects.project_field(PID, projects.MEMBER),
                    origin={"kind": "web"})
        desk_state.set_initial(self.state, T_OWN, desk_state=desk_state.STATE_OPEN,
                               custody=desk_state.CUSTODY_OWNER, custody_by="owner_open", now=self.now - 1000)
        write_topic(self.state, topic_id=T_LOOSE, chat_id=CHAT, harness_id="claude", topic_number=12,
                    root_id="om_r12")
        desk_state.set_initial(self.state, T_LOOSE, desk_state=desk_state.STATE_OPEN, now=self.now - 1000)
        write_topic(self.state, topic_id=T_EPH, chat_id=CHAT, harness_id="claude", topic_number=13,
                    root_id="om_r13", origin={"kind": "main", "requested_light": True})
        desk_state.set_initial(self.state, T_EPH, desk_state=desk_state.STATE_EPHEMERAL, now=self.now - 1000)
        long_ago = self.now - 30 * DAY
        write_json(self.state / pins.RECORD, {
            "schema_version": 1, "chat_id": CHAT, "since": long_ago, "keep_since": long_ago,
            "stopped_since": long_ago, "pins": [], "dismissed": {}, "results": {},
        })

    def _seen(self, mapping: dict[str, float]) -> None:
        write_json(self.state / "topic-seen.json", {**read_seen(self.state), **mapping})

    def test_delegated_child_done_never_lights_project_green_dot(self):
        # Delegated child completes and lead digests it silently (woken=True, no report=True note).
        write_job(self.state, "om_del-1", chat_id=CHAT, topic_id=T_DEL, job_id=1, status="done",
                  card_message_id="om_card1", harness_id="claude", final_text="子任务跑完",
                  timings={"backend_started": self.now - 300, "execution_finished": self.now - 200})
        write_job(self.state, f"{projects.WAKE_PREFIX}{PID}-2", chat_id=CHAT, topic_id=LEAD, job_id=2, status="done",
                  card_message_id="om_card2", harness_id="claude", final_text="已消化并继续下一步",
                  message_id=f"{projects.WAKE_PREFIX}{PID}-2",
                  timings={"backend_started": self.now - 180, "execution_finished": self.now - 120})
        self._seen({LEAD: self.now - HOUR})

        looked = pins.board_look(self.state, CHAT, self.now)
        self.assertNotIn(LEAD, looked.unseen)
        self.assertNotIn(T_DEL, looked.unseen)
        self.assertEqual(web_collect.unseen_keys(looked.unseen, projects.cells(self.state, CHAT)), set())

        reader = overview.Overview(None, None, None, {})
        reader.link = lambda state, topic, card: ""
        ov = reader.view(SimpleNamespace(state_dir=self.state), CHAT, self.now)
        self.assertEqual(ov["board"]["counts"]["result"], 0)

        dview = digest.collect(self.state, CHAT, self.now, self.now - HOUR, self.now, board=True)
        self.assertEqual([r["topic"] for r in dview["done"] if not r["seen"]], [])

    def test_four_lead_actions_light_project_unread(self):
        self._seen({LEAD: self.now - HOUR})

        # 1. Milestone report note lights lead unread with kind="report".
        projects.update(self.state, PID, lambda rec: rec.setdefault("notes", []).append({
            "id": "n1", "at": self.now - 300, "kind": "milestone", "report": True, "text": "阶段一接口全部实测通过",
        }))
        looked = pins.board_look(self.state, CHAT, self.now)
        self.assertIn(LEAD, looked.unseen)
        att = board_read.lead_attention(self.state, projects.read_record(self.state, PID), [])
        self.assertIsNotNone(att)
        self.assertEqual(att.kind, "report")

        # 2. Blocked report note supersedes earlier milestone with kind="blocked".
        projects.update(self.state, PID, lambda rec: rec["notes"].append({
            "id": "n2", "at": self.now - 200, "kind": "blocked", "report": True, "text": "缺少线上只读权限，卡住",
        }))
        att2 = board_read.lead_attention(self.state, projects.read_record(self.state, PID), [])
        self.assertEqual(att2.kind, "blocked")
        self.assertIn(LEAD, pins.board_look(self.state, CHAT, self.now).unseen)

        # 3. Direct owner-present lead reply lights lead unread with kind="reply".
        write_job(self.state, "om_lead-3", chat_id=CHAT, topic_id=LEAD, job_id=3, status="done",
                  card_message_id="om_card3", harness_id="claude", final_text="已按你的想法调整计划",
                  message_id="om_user_talk",
                  timings={"backend_started": self.now - 150, "execution_finished": self.now - 100})
        att3 = board_read.lead_attention(
            self.state, projects.read_record(self.state, PID),
            board_read.topic_job_records(self.state, LEAD, readonly=True, chat_id=CHAT),
        )
        self.assertEqual(att3.kind, "reply")
        self.assertIn(LEAD, pins.board_look(self.state, CHAT, self.now).unseen)

        # 4. Finish note lights lead unread with kind="finish".
        projects.update(self.state, PID, lambda rec: rec["notes"].append({
            "id": "n3", "at": self.now - 50, "kind": "finish", "report": True, "text": "专项全部交付，待验收",
        }))
        att4 = board_read.lead_attention(
            self.state, projects.read_record(self.state, PID),
            board_read.topic_job_records(self.state, LEAD, readonly=True, chat_id=CHAT),
        )
        self.assertEqual(att4.kind, "finish")
        self.assertIn(LEAD, pins.board_look(self.state, CHAT, self.now).unseen)

    def test_opening_project_page_never_clears_owner_driven_child_unread(self):
        # Both lead report and owner_driven child have unseen results.
        projects.update(self.state, PID, lambda rec: rec.setdefault("notes", []).append({
            "id": "n1", "at": self.now - 120, "kind": "milestone", "report": True, "text": "负责人新汇报",
        }))
        write_job(self.state, "om_own-5", chat_id=CHAT, topic_id=T_OWN, job_id=5, status="done",
                  card_message_id="om_card5", harness_id="claude", final_text="亲管子话题结论",
                  timings={"backend_started": self.now - 240, "execution_finished": self.now - 180})
        self._seen({LEAD: self.now - HOUR, T_OWN: self.now - HOUR})

        before = pins.board_look(self.state, CHAT, self.now).unseen
        self.assertEqual(set(before), {LEAD, T_OWN})

        # Owner opens project page -> mark_seen(LEAD) clears LEAD only, NEVER T_OWN.
        self.assertTrue(board_read.mark_seen(self.state, CHAT, LEAD, self.now))
        self.assertLess(read_seen(self.state).get(T_OWN, 0.0), self.now - 180)
        after = pins.board_look(self.state, CHAT, self.now).unseen
        self.assertEqual(set(after), {T_OWN})

    def test_feishu_board_overview_digest_exclude_delegated_children(self):
        # Delegated child running + ephemeral light done + owner_driven child done + loose open topic done.
        write_job(self.state, "om_del-r", chat_id=CHAT, topic_id=T_DEL, job_id=10, status="running",
                  card_message_id="om_card10", harness_id="claude",
                  timings={"backend_started": self.now - 60})
        write_job(self.state, "om_own-d", chat_id=CHAT, topic_id=T_OWN, job_id=11, status="done",
                  card_message_id="om_card11", harness_id="claude", final_text="亲管结论",
                  timings={"backend_started": self.now - 200, "execution_finished": self.now - 100})
        write_job(self.state, "om_loose-d", chat_id=CHAT, topic_id=T_LOOSE, job_id=12, status="done",
                  card_message_id="om_card12", harness_id="claude", final_text="独立结论",
                  timings={"backend_started": self.now - 220, "execution_finished": self.now - 110})
        write_job(self.state, "om_eph-d", chat_id=CHAT, topic_id=T_EPH, job_id=13, status="done",
                  card_message_id="om_card13", harness_id="claude", final_text="快问结论",
                  timings={"backend_started": self.now - 240, "execution_finished": self.now - 120})
        self._seen({T_EPH: self.now - 60})  # Read ephemeral light topic should not clutter flat routine list.

        reader = overview.Overview(None, None, None, {})
        reader.link = lambda state, topic, card: ""
        ov = reader.view(SimpleNamespace(state_dir=self.state), CHAT, self.now)
        self.assertNotIn(T_DEL, [r["topic"] for r in ov["running"]])
        self.assertNotIn(T_EPH, [r["topic"] for r in ov["board"]["result"]])
        result_ids = {r["topic"] for r in ov["board"]["result"]}
        self.assertTrue({T_OWN, T_LOOSE} <= result_ids)

        dview = digest.collect(self.state, CHAT, self.now, self.now - HOUR, self.now, board=True)
        self.assertNotIn(T_DEL, [r["topic"] for r in dview["running"]])
        self.assertNotIn(T_EPH, [r["topic"] for r in dview["done"]])
        done_ids = {r["topic"] for r in dview["done"]}
        self.assertTrue({T_OWN, T_LOOSE} <= done_ids)

        # In board card groups, delegated child is folded into project block while owner_driven stays on flat list.
        d = digest.Digest(SimpleNamespace(log=lambda _: None, access=SimpleNamespace(agent_groups=())), None, None)
        d.urls = lambda ctx, pairs: {}
        pview = d.projects_view(SimpleNamespace(state_dir=self.state), CHAT, dview)
        proj_entry = next(item for item in pview["projects"] if item["id"] == PID)
        self.assertIn(T_DEL, proj_entry["topics"])
        self.assertNotIn(T_OWN, proj_entry["topics"])
        grouped = board_card_groups({**dview, **pview})
        self.assertIn(T_OWN, [r["topic"] for r in grouped["result"]])

    def test_lead_attention_readers_blocked_digest_pins_behind_and_paused_guard(self):
        from covey.app.butler import butler as app_butler, butler_tools
        from covey.app.panels import pins
        from covey.app.web import web_collect, web_pairing
        from covey.core import butler as core_butler, memstore, topic_gist

        prev = core_butler.configure_state(self.state)
        self.addCleanup(core_butler.configure_state, prev)
        pid_b = "b2c3d4e5f6a1"
        lead_b = projects.lead_topic_id(CHAT, pid_b)
        write_json(self.state / "projects" / f"{PID}.json", {
            "id": PID, "chat_id": CHAT, "name": "推理服务", "goal": "验证", "state": projects.ACTIVE,
            "lead_topic_id": LEAD, "threads": [T_DEL],
            "notes": [{"id": "n1", "at": self.now - 50, "kind": "milestone", "report": True, "text": "里程碑完成"}],
        })
        write_json(self.state / "projects" / f"{pid_b}.json", {
            "id": pid_b, "chat_id": CHAT, "name": "训练集群", "goal": "验证", "state": projects.ACTIVE,
            "lead_topic_id": lead_b, "threads": [],
            "notes": [{"id": "n2", "at": self.now - 20, "kind": "blocked", "report": True, "text": "遇到阻塞"}],
        })
        write_topic(self.state, topic_id=lead_b, chat_id=CHAT, harness_id="claude", title="训练集群",
                    project=projects.project_field(pid_b, projects.LEAD))
        write_json(self.state / pins.RECORD, {"schema_version": 1, "chat_id": CHAT, "since": self.now - 3600,
                                              "keep_since": self.now - 3600, "stopped_since": self.now - 3600,
                                              "pins": [], "dismissed": {}, "results": {}})
        env = SimpleNamespace(state_dir=self.state, chat=lambda: CHAT, now=lambda: self.now, butler_topic=lambda: "9" * 32)
        tl = butler_tools.topics_list(env, SimpleNamespace(args={"group": "result"}, job_key=""))
        self.assertEqual((tl.get("data") or {}).get("total"), 2)
        sg = app_butler.snapshot_groups(SimpleNamespace(state_dir=self.state, butler_topic=lambda _c: "9" * 32), CHAT, self.now)
        self.assertNotIn("01-01 08:00", json.dumps(sg, ensure_ascii=False))
        dc_asked = digest.collect(self.state, CHAT, self.now, self.now - 3600, self.now, asked=True)
        self.assertIn(lead_b, [r["topic"] for r in dc_asked["done"]])

        # PinnedTopics.look() handles lead in behind without card_message_id (no KeyError).
        write_job(self.state, "k-del-run", topic_id=T_DEL, chat_id=CHAT, job_id=50, status="running",
                  card_message_id="om_run", timings={"started": self.now - 10})
        write_job(self.state, "k-lead-nocard", topic_id=LEAD, chat_id=CHAT, job_id=51, status="done",
                  timings={"execution_finished": self.now - 30})
        pt = pins.PinnedTopics(SimpleNamespace(log=lambda _: None, access=SimpleNamespace(owner_space=lambda: CHAT)), SimpleNamespace())
        pt.look(self.state, CHAT, self.now)
        self.assertTrue(any(r["topic"] == LEAD for r in pt.behind))

        # Guard-paused project keeps delegated children folded in cells() (preventing top-level unread storm),
        # while board_read.lead_handled() excludes paused/done projects so failures surface to the owner.
        projects.set_state(self.state, PID, projects.PAUSED, reason="护栏暂停")
        paused_cells = projects.cells(self.state, CHAT)
        self.assertIn(T_DEL, paused_cells)
        self.assertNotIn(T_DEL, board_read.lead_handled(paused_cells, self.state, CHAT))

        # inline_context scrubs secrets, paths, file://, ~/ and short codes while keeping decision_pack & sample.
        fake_ghp = "ghp_" + "1234567890abcdef" * 2
        fake_cli = "cli_" + "a1b2c3d4e5f67890"
        fake_sk = "sk-" + "live-999888"
        fake_jwt = "eyJ" + "hbGciOiJIUzI1NiJ9.secretpayload123"
        topic_gist.save(self.state, T_DEL, {
            "essence": "检查 file:///srv/work/demo/secret.txt [R9ATQ]",
            "goal": f"token=Bearer {fake_jwt} {fake_ghp}",
        })
        memstore.add_decision(self.state, scope="topic", owner_key=T_DEL, title=f"api_key={fake_sk}",
                              text="查看/Users/alice/.ssh/config ~/work/.env [R8W2Z]", said="owner", by="owner", now=self.now - 5)
        rec_job = {"key": "k-del-52", "job_id": 52, "topic_id": T_DEL, "chat_id": CHAT, "status": "done",
                   "final_text": f"查看/srv/work/demo/a.py password=hunter2 {fake_cli} `[R7K2M]`",
                   "timings": {"execution_finished": self.now - 2}}
        qrow = {
            "token": "q-ic-sec", "topic_id": T_DEL, "chat_id": CHAT, "job_id": 52, "job_key": "k-del-52",
            "status": "pending", "blocking": True, "display_pending": False, "question_message_id": "om_q_ic",
            "created_at": self.now,
            "triage": {"state": "escalated", "by": "lead", "at": self.now,
                       "why": f"涉及 {fake_cli} file:///Users/alice/x.sh", "context": "含 ~/secret.env"},
            "questions": [{
                "id": "q0", "kind": "decision", "header": "方案", "question": "选哪版？",
                "decision_pack": {"background": "决策背景", "cost": "低"},
                "options": [
                    {"label": "A", "sample": {"kind": "image", "name": "a.png", "caption": "样张", "note": "说明"}},
                    {"label": "B"},
                ],
            }],
        }
        made = web_collect.owner_question(self.state, CHAT, web_pairing.question(
            qrow, T_DEL, 1, project=PID, number=12, records=[rec_job], state=self.state, now=self.now))
        blob = json.dumps(made["inline_context"], ensure_ascii=False)
        for forbidden in ("/srv/work/demo", "/Users/alice", "file://", "~/work/.env", "~/secret.env",
                          fake_jwt, fake_sk, fake_ghp[:14], "hunter2",
                          fake_cli, "[R9ATQ]", "[R8W2Z]", "`[R7K2M]`"):
            self.assertNotIn(forbidden, blob)
        self.assertIn("decision_pack", made["questions"][0])
        self.assertIn("sample", made["questions"][0]["options"][0])

    def test_paused_and_done_projects_keep_delegated_cells_isolated_while_lead_handled_only_active(self):
        write_job(self.state, "k-del-iso", topic_id=T_DEL, chat_id=CHAT, job_id=61, status="done",
                  card_message_id="om_del_iso", timings={"execution_finished": self.now - 100})
        with mock.patch.dict(os.environ, {"COVEY_PROJECT_AUTOWAKE": "1"}):
            rd_active = board_read.read(self.state, CHAT, self.now)
            self.assertIn(T_DEL, rd_active.cells)
            self.assertIn(T_DEL, board_read.lead_handled(rd_active.cells, self.state, CHAT))
            self.assertNotIn(T_DEL, pins.board_results(self.state, CHAT, self.now, rd_active)[0])

            for st, reason in ((projects.PAUSED, "idle"), (projects.DONE, "done")):
                projects.set_state(self.state, PID, st, reason=reason)
                rd = board_read.read(self.state, CHAT, self.now)
                self.assertIn(T_DEL, rd.cells)
                self.assertNotIn(T_DEL, board_read.lead_handled(rd.cells, self.state, CHAT))
                self.assertNotIn(T_DEL, pins.board_results(self.state, CHAT, self.now, rd)[0])
                projects.set_state(self.state, PID, projects.ACTIVE)

    def test_blocked_lead_attention_preserves_summary_overview_and_no_halted_double_count(self):
        from types import SimpleNamespace
        from covey.app.butler import butler as app_butler
        from covey.app.panels import digest, overview
        from covey.cards import board as board_card, digest as digest_card

        # Branch A: lead already has an older done job; newer blocked note summary must win over old final_text.
        write_job(self.state, "k-lead-old", topic_id=LEAD, chat_id=CHAT, job_id=5, status="done",
                  card_message_id="om_lead_old", final_text="上一轮旧总结：一切正常",
                  timings={"execution_finished": self.now - 600})
        projects.update(self.state, PID, lambda r: r.__setitem__(
            "notes", [{"text": "卡在账号审批", "report": True, "kind": "blocked", "at": self.now - 30}]
        ))
        # Guard-paused project with an old failed job + blocked note must stay single-counted (never double-counted).
        p_halt = projects.new_record(chat_id=CHAT, name="熔断专项", project_id="b2" * 6, now=self.now - 200)
        p_halt["state"] = projects.PAUSED
        p_halt["state_reason"] = "tokens"
        p_halt["notes"] = [{"text": "额度耗尽", "report": True, "kind": "blocked", "at": self.now - 20}]
        projects.create(self.state, p_halt)
        write_topic(self.state, topic_id=p_halt["lead_topic_id"], chat_id=CHAT, harness_id="claude",
                    project=projects.project_field(p_halt["id"], projects.LEAD))
        write_job(self.state, "k-halt-fail", topic_id=p_halt["lead_topic_id"], chat_id=CHAT, job_id=6, status="failed",
                  card_message_id="om_halt_fail", timings={"execution_finished": self.now - 500})
        # Aged DONE project with legacy ISO updated_at must not raise ValueError during board_read.read().
        p_done_iso = projects.new_record(chat_id=CHAT, name="旧完结专项", project_id="d3" * 6, now=self.now - 200)
        p_done_iso["state"] = projects.DONE
        p_done_iso["updated_at"] = "2026-01-01T00:00:00Z"
        projects.create(self.state, p_done_iso)

        rd = board_read.read(self.state, CHAT, self.now)
        unseen = pins.board_results(self.state, CHAT, self.now, rd)[0]
        self.assertIn(LEAD, unseen)
        self.assertEqual(board_read.ended_line(unseen[LEAD], self.now), "卡在账号审批")

        ov = overview.Overview(SimpleNamespace(state_dir=self.state, log=lambda _m: None, owner_open_id="ou_owner"),
                               SimpleNamespace(), None, {}).view(SimpleNamespace(state_dir=self.state, profile=None), CHAT, self.now)
        ov_stopped = [row.get("topic") for row in (ov.get("board") or {}).get("stopped", [])]
        ov_result = [row.get("topic") for row in (ov.get("board") or {}).get("result", [])]
        self.assertIn(LEAD, ov_stopped)
        self.assertEqual(ov_stopped.count(p_halt["lead_topic_id"]), 1)
        self.assertNotIn(LEAD, ov_result)
        self.assertNotIn(p_halt["lead_topic_id"], ov_result)
        self.assertEqual((ov.get("board") or {}).get("counts", {}).get("stopped"), 2)
        self.assertEqual((ov.get("board") or {}).get("counts", {}).get("result"), 0)

        dc = digest.collect(self.state, CHAT, self.now, self.now - 3600, self.now, board=True, asked=True)
        dig = digest.Digest.__new__(digest.Digest)
        dig.runtime = SimpleNamespace(state_dir=self.state, log=lambda _m: None, access=SimpleNamespace(agent_groups=()))
        dc.update(dig.projects_view(SimpleNamespace(state_dir=self.state), CHAT, dc))
        found = board_card.groups(dc)
        halted = board_card.halted(dc)
        # ACTIVE blocked project surfaces in Feishu board's stopped group; PAUSED guard-halted stays in halted only.
        self.assertEqual([r["topic"] for r in found["stopped"]], [LEAD])
        self.assertEqual(len(halted), 1)
        self.assertEqual(board_card.state_counts(found, halted)["stopped"], 2)
        active_proj_row = next(p for p in dc["projects"] if p["id"] == PID)
        self.assertEqual(active_proj_row["stopped"], 1)
        dtext = digest_card.digest_text(dc)
        self.assertIn("受阻", dtext)
        self.assertNotIn("托管专项 · 做完", dtext)
        snap = app_butler.snapshot_groups(SimpleNamespace(state_dir=self.state), CHAT, self.now)
        self.assertIn("受阻", snap["result"][LEAD])
        self.assertNotIn("做完", snap["result"][LEAD])

        # ACTIVE lead job that failed with empty final_text & no blocked summary must preserve failed status & failure text.
        p_fail = projects.new_record(chat_id=CHAT, name="无摘要失败专项", project_id="f4" * 6, now=self.now - 200)
        projects.create(self.state, p_fail)
        write_topic(self.state, topic_id=p_fail["lead_topic_id"], chat_id=CHAT, harness_id="claude",
                    project=projects.project_field(p_fail["id"], projects.LEAD))
        write_job(self.state, "k-fail-nosum", topic_id=p_fail["lead_topic_id"], chat_id=CHAT, job_id=7,
                  status="failed", failure_code="timeout", status_message="连接上游超时", final_text="",
                  card_message_id="om_fail_nosum", timings={"execution_finished": self.now - 10})
        rd_fail = board_read.read(self.state, CHAT, self.now)
        unseen_fail = pins.board_results(self.state, CHAT, self.now, rd_fail)[0]
        self.assertEqual(unseen_fail[p_fail["lead_topic_id"]].get("status"), "failed")
        self.assertTrue(board_read.ended_line(unseen_fail[p_fail["lead_topic_id"]], self.now))

    def test_inline_context_multiline_pem_yaml_cjk_tokens_paths_and_memory_codes(self):
        from covey.app.web import web_pairing

        pem_body = "MIIEpAIBAAKCAQEA" + "secretline1234567890"
        pgp_body = "mQINBFPGPSECRETBLOCK987654321"
        age_body = "AGE-SECRET-KEY-1QQQQQQQQQQQQQQQQQQQ"
        fake_cli = "cli_" + "a1b2c3d4e5f67890"
        fake_ghp = "ghp_" + "1234567890abcdef" * 2
        fake_sk = "sk-" + "1234567890abcdefghij1234567890"
        fake_aws = "aws_secret_access_key=" + "AWS_RAW_SECRET_999"
        colon_path = "/srv/work/project/repo/secret.py"
        raw = (
            "排查说明：\n"
            "-----BEGIN RSA PRIVATE KEY-----\n"
            f"{pem_body}\n"
            "-----END RSA PRIVATE KEY-----\n"
            "-----BEGIN PGP PRIVATE KEY BLOCK-----\n"
            f"{pgp_body}\n"
            "-----END PGP PRIVATE KEY BLOCK-----\n"
            "-----BEGIN AGE-SECRET-KEY-----\n"
            f"{age_body}\n"
            "-----END AGE-SECRET-KEY-----\n"
            "private_key: |\n"
            "  line1_secret\n"
            "\n"
            "  line2_secret\n"
            "next: ok\n"
            "client_secret: |\n"
            "  yaml_prefixed_secret\n"
            "next2: ok\n"
            "password: |2 # note\n"
            "  yaml_indent_secret\n"
            "next3: ok\n"
            'access_token="secret part1 part2" keep_tail\n'
            '{"aws_secret_access_key": "AWS_JSON_SECRET_123", "private_key": "raw_priv_abc", "passwd": "json_pw_999"}\n'
            "Bearer tok_cn_987，请核对后续。\n"
            f"飞书应用{fake_cli}需要配置，"
            f"密钥{fake_ghp}泄露，"
            f"请检查{fake_sk}是否过期，"
            f"{fake_aws}，"
            f"详见 /Users/alice/项目/机密/方案.md 和 path:{colon_path} "
            "及 ~/work/机密/secret.env 与 https://[::1]/a/b/c ，"
            "保留标签 [ERROR] [HTTPS] [RETRY] [DRAFT] [README] [DANGER]，清理 6 位码 [R1A2B3]。"
        )
        trimmed = web_pairing._trim_paragraphs(raw, 4000, state=self.state, chat=CHAT)
        for leaked in (pem_body, pgp_body, age_body, "line1_secret", "line2_secret",
                       "yaml_prefixed_secret", "yaml_indent_secret", "[已隐藏]]",
                       "secret part1", "part2", "AWS_JSON_SECRET_123", "raw_priv_abc", "json_pw_999",
                       "tok_cn_987", fake_cli, fake_ghp, fake_sk,
                       "AWS_RAW_SECRET_999", "/Users/alice/项目", colon_path,
                       "~/work/机密", "[R1A2B3]"):
            self.assertNotIn(leaked, trimmed)
        for kept in ("next: ok", "next2: ok", "next3: ok", "keep_tail", "，请核对后续。",
                     "https://[::1]/a/b/c", "[ERROR]", "[HTTPS]", "[RETRY]", "[DRAFT]", "[README]", "[DANGER]"):
            self.assertIn(kept, trimmed)

        # R4-P1-1: Quoted or parenthesised Bearer tokens must not swallow trailing text in web_pairing or core/text.
        from covey.core import history_index, text as core_text

        for sample, hidden, tail in (
            ('curl -H "Authorization: Bearer tok123" https://api.example.com/v1/items',
             "tok123", '" https://api.example.com/v1/items'),
            ('{"Authorization": "Bearer secret_tok_123", "env": "prod", "region": "us-east-1"}',
             "secret_tok_123", '", "env": "prod", "region": "us-east-1"}'),
            ('请求头写了"Bearer tok123"，请确认是否保留接口', "tok123", '"，请确认是否保留接口'),
            ('(Authorization: Bearer tok123) 尾部保留', "tok123", ') 尾部保留'),
        ):
            for fn in (web_pairing.scrub_inline_text, core_text.redact):
                out = fn(sample)
                self.assertNotIn(hidden, out)
                self.assertIn(tail, out)

        # R4-P1-2: Unclosed PEM headers stay linear (no O(N^3) ReDoS), keep non-key blocks without swallowing later secrets,
        # and still hide PGP/AGE private keys.
        bad_pem = "-----BEGIN " + "PRIVATE KEY " * 200 + "X"
        t0 = time.monotonic()
        web_pairing.scrub_inline_text(bad_pem)
        history_index.scrub(bad_pem)
        self.assertLess(time.monotonic() - t0, 0.05)
        fake_sk = "sk" + "-abcdefghijkl1234"
        cert_and_keys = (
            "-----BEGIN CERTIFICATE-----\nCERT_OK_BODY\n-----END CERTIFICATE-----\n"
            "-----BEGIN PGP PRIVATE KEY BLOCK-----\nPGP_HI_SECRET\n-----END PGP PRIVATE KEY BLOCK-----\n"
            "-----BEGIN AGE-SECRET-KEY-----\nAGE_HI_SECRET\n-----END AGE-SECRET-KEY-----\n"
            f"-----BEGIN CERTIFICATE-----\nTRUNC_CERT_OK\n{fake_sk}\n"
            "-----BEGIN RSA PRIVATE KEY-----\nRSA_AFTER_TRUNC_SECRET"
        )
        for fn in (web_pairing.scrub_inline_text, history_index.scrub):
            out = fn(cert_and_keys)
            self.assertIn("CERT_OK_BODY", out)
            self.assertIn("TRUNC_CERT_OK", out)
            self.assertNotIn("PGP_HI_SECRET", out)
            self.assertNotIn("AGE_HI_SECRET", out)
            self.assertNotIn(fake_sk, out)
            self.assertNotIn("RSA_AFTER_TRUNC_SECRET", out)


class LeadWebUnreadSyncTest(WebCase):
    def test_lead_report_lights_web_unseen_and_seen_preserves_owner_child(self):
        t_del, t_own = "e1" * 16, "e2" * 16
        write_json(self.state / "projects" / f"{PID}.json", {
            "id": PID, "chat_id": CHAT, "name": "网页未读同步专项", "goal": "验证", "state": projects.ACTIVE,
            "lead_topic_id": LEAD, "threads": [t_del, t_own],
            "notes": [{"id": "n1", "at": T0 - 30, "kind": "milestone", "report": True, "text": "里程碑完成"}],
        })
        write_job(self.state, "k-lead", topic_id=LEAD, chat_id=CHAT, job_id=1, status="done", model="opus",
                  message_id="om_l1", timings={"backend_started": T0 - 7200, "execution_finished": T0 - 7000})
        append_history(self.state / "topics" / LEAD / "history.jsonl", "assistant", "阶段汇报", {"job_id": 1})
        write_topic(self.state, topic_id=t_del, chat_id=CHAT, harness_id="claude", topic_number=41,
                    project=projects.project_field(PID, projects.MEMBER), origin={"kind": "main", "by": "lead"},
                    workspace_name="ws1")
        desk_state.set_initial(self.state, t_del, desk_state=desk_state.STATE_OPEN,
                               custody=desk_state.CUSTODY_DELEGATED, custody_by="lead_open", now=T0 - 1000)
        write_topic(self.state, topic_id=t_own, chat_id=CHAT, harness_id="claude", topic_number=42,
                    project=projects.project_field(PID, projects.MEMBER), origin={"kind": "web"},
                    workspace_name="ws1")
        desk_state.set_initial(self.state, t_own, desk_state=desk_state.STATE_OPEN,
                               custody=desk_state.CUSTODY_OWNER, custody_by="owner_open", now=T0 - 1000)
        for num, tid in ((41, t_del), (42, t_own)):
            write_job(self.state, f"k-{num}", topic_id=tid, chat_id=CHAT, job_id=num, status="done", model="opus",
                      card_message_id=f"om_card{num}",
                      timings={"backend_started": T0 - 600, "execution_finished": T0 - 60})
        self.sync.push_once(T0)

        def latest(key):
            return next(item for item in reversed(self.web.items("topic")) if item["key"] == key)["data"]

        self.assertTrue(latest(LEAD)["unseen"])
        self.assertTrue(latest(t_own)["unseen"])
        self.web.op("seen", 1, "op-lead-seen", LEAD)
        self.sync.inbox_once()
        self.assertFalse(latest(LEAD)["unseen"])
        self.sync.push_once(T0 + 2)
        self.assertFalse(latest(LEAD)["unseen"])
        self.assertTrue(latest(t_own)["unseen"])


if __name__ == "__main__":
    unittest.main()
