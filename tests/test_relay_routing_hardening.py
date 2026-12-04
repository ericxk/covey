"""Regression tests for multi-hop lossless relay, butler routing visibility, triage pass-through/visibility,
woken-turn stall surfacing, external-topic watch wake-ups, and open-checklist stall guards."""
from __future__ import annotations

import json
import os
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from support import enter_context, make_job
from support.records import write_job, write_topic
from test_project_lead import CHAT, LEAD, NOW, PID, Case, ToolsCase
from test_project_triage import CHOICE, Held

from covey.app.butler import butler as butler_session
from covey.app.butler import butler_asks, butler_handoff, butler_projects, butler_search, butler_tools, butler_topics, relay_targets
from covey.app.butler.butler_env import ButlerEnv
from covey.app.project import project_lead, project_loop, projects as projects_app, triage as triage_flow
from covey.core import (board_read, butler, butler_opened, butler_requests,
                        projects, revisits as revisit_records, topic_first, triage, turn_source)
from covey.core.attachments import ATTACHMENTS_HEADER, ListedAttachment, attachment_dicts, attachments_from_dicts
from covey.core.deliveries import delivery_path, save_delivery
from covey.core.jobs import job_key
from covey.core.state import read_object, write_json
from covey.core.topics import remember_topic_message

THREAD = "b" * 32
EXT_TOPIC = "e" * 32
OTHER_PID = "998877665544"
OTHER_LEAD = projects.lead_topic_id(CHAT, OTHER_PID)


class MultiHopRelayHardeningTest(ToolsCase):
    def setUp(self):
        super().setUp()
        self.at = time.time() - 60
        enter_context(self, mock.patch.dict(os.environ, {topic_first.SWITCH: "1"}))

    def lead_turn(self, message_id, *, key="lead-job", prompt="原始指令", user_text="原始指令", **fields):
        write_job(self.state, key, message_id=message_id, topic_id=LEAD, chat_id=CHAT, job_id=10,
                  user_text=user_text, prompt_text=prompt, created_at=self.at, **fields)

    def test_quoted_parts_preserves_attached_materials_across_lead_steer(self):
        owner = butler_handoff.Asked(
            message_id="om_top",
            said=(("请按这段改", self.at),),
            full=("请按这段改\n\n回复上下文：\n- parent_id: `om_ref`\n- 被回复消息：必须保留全部字段",),
        )
        steered = butler_projects.lead_prompt("迁移账单", "按用户要求改字段", owner)
        self.assertIn(butler_handoff.MATERIAL_HEAD, steered)
        words, full = butler_handoff.quoted_parts(steered)
        self.assertEqual(words, "请按这段改")
        self.assertIn("被回复消息：必须保留全部字段", full)
        self.assertEqual(butler_handoff.quoted_words(steered), "请按这段改")

        self.lead_turn("om_owner_lead", prompt="先看架构", user_text="先看架构")
        remember_topic_message(self.state, LEAD, CHAT, "om_owner_lead")
        save_delivery(delivery_path(self.state, LEAD, "main-steer-1"),
                      {"status": "sent", "text": steered, "topic_id": LEAD, "chat_id": CHAT, "job_id": 10,
                       "job_key": "lead-job", "mid": "main-steer-1", "saved_at": self.at + 10})
        heard = butler_topics.lead_heard(self.state, "lead-job")
        self.assertIn("请按这段改", heard.words)
        self.assertIn("被回复消息：必须保留全部字段", heard.model_words)

    def test_lead_prompt_keeps_quoted_context_when_owner_sent_attachment_only(self):
        owner = butler_handoff.Asked(
            message_id="om_img_only",
            said=(("", self.at),),
            full=("回复上下文：\n- 被回复消息：这是需要核对的账单",),
        )
        prompt = butler_projects.lead_prompt("迁移账单", "核对截图", owner)
        self.assertIn("被回复消息：这是需要核对的账单", prompt)

    def test_wake_up_turn_carries_mid_wake_steer_and_falls_back_to_latest_directive(self):
        butler_projects.relayed(
            self.state, PID,
            butler_handoff.Asked(message_id="om_dir1", said=(("保留旧接口兼容", self.at - 30),),
                                 full=("保留旧接口兼容",)),
            "main-r1", steer=False,
        )
        self.lead_turn(f"lead-{PID}-2", prompt="[Bridge 唤醒] 收件箱有新回执", user_text="[Bridge 唤醒]",
                       turn_source=turn_source.stamp(turn_source.WAKE))
        fallback = butler_topics.lead_heard(self.state, "lead-job")
        self.assertEqual(fallback.words, "保留旧接口兼容")

        save_delivery(delivery_path(self.state, LEAD, "om_mid_steer"),
                      {"status": "sent", "text": "改一下：还要补单测", "topic_id": LEAD, "chat_id": CHAT, "job_id": 10,
                       "job_key": "lead-job", "mid": "om_mid_steer", "saved_at": self.at + 15})
        steered = butler_topics.lead_heard(self.state, "lead-job")
        self.assertEqual(steered.words, "改一下：还要补单测")

    def test_wake_up_dispatch_carries_saved_relayed_attachments_by_default(self):
        media = self.state / "topics" / butler.butler_topic_id(CHAT) / "incoming_media"
        media.mkdir(parents=True)
        shot = media / "om_dir1-1.png"
        shot.write_bytes(b"\x89PNG fake")
        saved = [ListedAttachment("image", "shot.png", str(shot))]
        butler_projects.relayed(
            self.state, PID,
            butler_handoff.Asked(message_id="om_dir1", said=(("看这张图修", self.at - 20),), full=("看这张图修",)),
            "main-r1", steer=False, items=saved,
        )
        self.lead_turn(f"lead-{PID}-2", prompt="[Bridge 唤醒] 收件箱有新回执", user_text="[Bridge 唤醒]",
                       turn_source=turn_source.stamp(turn_source.WAKE))
        answer = self.tool("project_topic_start", request_id="wake-img-1", title="照图修复", prompt="按截图修界面",
                           workspace="project", why="复现界面问题")
        self.assertTrue(answer["ok"], answer)
        job = self.job("wake-img-1")
        self.assertIn(str(shot), job.prompt_text)
        self.assertIn("负责人转给你的附件：图片 1 张", job.prompt_text)

    def test_receipt_clipping_and_member_row_preserve_paths_and_artifacts(self):
        long_path = "/mnt/data/very/long/" + "nested/" * 15 + "report-final.md"
        full_tail = f"（全文 {long_path}）"
        item = project_lead.add_receipt(self.state, PID, "thread_end", "总结内容" * 400 + full_tail, thread=THREAD)
        self.assertLessEqual(len(item["text"]), project_lead.RECEIPT_CHARS)
        self.assertTrue(item["text"].endswith(full_tail))
        self.assertIn("…（全文 ", item["text"])

        cp_path = self.state / "cp-art.json"
        write_json(cp_path, {"phase": "完成" + "细" * 200, "artifacts": [long_path]})
        write_topic(self.state, topic_id=THREAD, chat_id=CHAT, harness_id="claude", topic_number=41,
                    origin={"title": "长产物"}, project=projects.project_field(PID, projects.MEMBER))
        projects.add_member(self.state, PID, THREAD)
        write_job(self.state, f"j-{THREAD}", topic_id=THREAD, chat_id=CHAT, job_id=41, message_id=f"m-{THREAD}",
                  status="done", checkpoint_path=str(cp_path))
        row = project_lead.member_row(self.state, THREAD)
        self.assertEqual(row["artifacts"], [long_path])
        self.assertGreater(len(row["said"]), 120)

    def test_attachment_dict_roundtrip_and_start_origin_spill_keep_path_and_files(self):
        item = ListedAttachment("image", "ui.png", "/tmp/a.png")
        dicts = attachment_dicts([item])
        self.assertEqual(json.loads(json.dumps(dicts)), dicts)
        self.assertEqual(attachments_from_dicts(dicts), [item])

        req_file = self.state / "projects" / PID / "origin-request.md"
        req_file.parent.mkdir(parents=True, exist_ok=True)
        req_file.write_text("超长原话" * 500, encoding="utf-8")
        record = {**self.reload(), "origin": {"kind": "direct", "text": "开头摘要", "request_file": str(req_file),
                                              "attachments": dicts}}
        started = projects_app.Projects.started(self.state, record)
        self.assertIn("图片 1 张", started)
        self.assertTrue(started.endswith(f"（原话全文见 {req_file}）"))

    def test_butler_asks_keeps_long_answer_continuation_and_mid_run_supplements_with_files(self):
        topic = "c" * 32
        media = self.state / "topics" / topic / "incoming_media"
        media.mkdir(parents=True)
        img = media / "sup-1.png"
        img.write_bytes(b"\x89PNG fake")
        long_answer = "用户补充回答：\n" + "需求细节" * 80
        key = "answer-q99"
        write_job(self.state, key, topic_id=topic, chat_id=CHAT, job_id=77, message_id=key,
                  user_text=long_answer, prompt_text="Bridge wrapper\n" + long_answer, created_at=self.at)
        save_delivery(delivery_path(self.state, topic, "om_sup_99"),
                      {"status": "sent", "text": f"再补一张截图\n\n{ATTACHMENTS_HEADER}\n- 图片 1: `{img}`",
                       "topic_id": topic, "chat_id": CHAT, "job_id": 77, "job_key": key,
                       "mid": "om_sup_99", "saved_at": self.at + 5})
        rec = read_object(self.state / "jobs" / f"{key}.json")
        whole = butler_asks.whole_words(rec, "短开头", self.state)
        self.assertIn("需求细节", whole)
        self.assertIn("再补一张截图", whole)
        carried = butler_asks.carried(self.state, rec, CHAT)
        self.assertEqual([c.path for c in carried], [str(img.resolve())])


class ButlerVisibilityAndTriageTest(Held):
    def setUp(self):
        super().setUp()
        self.env = ButlerEnv(SimpleNamespace(log=self.logs.append, shutdown=mock.Mock(),
                                             access=SimpleNamespace(owner_chat=lambda: CHAT)),
                             SimpleNamespace(harnesses={}, default="claude", target=lambda *a: None),
                             None, None, state_dir=self.state, profile="unit")
        self.addCleanup(butler_search._checkpoints.clear)

    def test_topics_search_finds_lead_turns_and_butler_topic_read_reads_them(self):
        write_job(self.state, "lead-turn-1", topic_id=LEAD, chat_id=CHAT, job_id=88, message_id="om_l1",
                  status="done", user_text="核对网关方案", final_text="已确认 GatewayToken123456 方案")
        # Butler's own slot 0 turn is still excluded from topics_search.
        write_job(self.state, "main-turn-1", topic_id=butler.butler_topic_id(CHAT), chat_id=CHAT, job_id=89,
                  message_id="om_b1", status="done", user_text="GatewayToken123456", final_text="管家自身")
        req = butler_requests.Request("s1", "topics_search", {"clues": ["GatewayToken123456"]}, "main-turn-1", 0.0)
        res = butler_search.topics_search(self.env, req)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["data"]["total"], 1)
        self.assertIn(f"专项「迁移账单」负责人（{PID}）", res["text"])
        self.assertEqual(res["data"]["best"]["topic"], PID)

        # Butler can topic_read by pid or lead_topic_id; write resolve(allow_lead=False) still refuses lead.
        for ref in (PID, LEAD):
            read_req = butler_requests.Request("r1", "topic_read", {"topic": ref}, "main-turn-1", 0.0)
            out = butler_tools.topic_read(self.env, read_req)
            self.assertTrue(out["ok"], out)
            self.assertIn("已确认 GatewayToken123456 方案", out["text"])
            self.assertIn(f"专项「迁移账单」负责人（{PID}）", out["text"])
        with self.assertRaises(ValueError):
            butler_tools.resolve(self.env, CHAT, LEAD)

    def test_external_auth_and_blocked_questions_bypass_triage_immediately(self):
        self.assertEqual(triage.DEADLINE, 60)
        for text in ("需要飞书重新授权，请扫码继续？", "OAuth token 过期需要登录", "提示权限被拒 230027，怎么继续？"):
            with self.subTest(text=text):
                self.write(questions=[{**CHOICE[0], "question": text}])
                self.assertEqual(self.route(), triage_flow.OWNER)
                self.assertNotIn("triage", self.saved())
        self.write(questions=[{**CHOICE[0], "kind": "blocked"}])
        self.assertEqual(self.route(), triage_flow.OWNER)
        self.assertNotIn("triage", self.saved())

    def test_held_triage_question_is_visible_to_butler_and_answerable(self):
        self.write()
        self.assertEqual(self.route(), triage_flow.LEAD)
        # Default board_read/pending_questions keeps held hidden from card-reconcile, include_held=True exposes it.
        self.assertEqual(board_read.topic_questions(self.state, CHAT), {})
        shown = board_read.topic_questions(self.state, CHAT, include_held=True)
        self.assertIn(THREAD, shown)

        # topics_list and topic_read surface the held triage state.
        list_req = butler_requests.Request("l1", "topics_list", {"group": "waiting"}, "main-1", 0.0)
        listed = butler_tools.topics_list(self.env, list_req)
        self.assertTrue(listed["ok"], listed)
        self.assertIn("分流中：", listed["text"])

        read_req = butler_requests.Request("r2", "topic_read", {"topic": "T41"}, "main-1", 0.0)
        read_res = butler_tools.topic_read(self.env, read_req)
        self.assertTrue(read_res["ok"], read_res)
        self.assertIn("等待负责人分流", read_res["text"])
        self.assertEqual(read_res["data"]["pending_questions"], 1)

    def test_snapshot_project_rows_allows_more_projects_and_longer_goal(self):
        self.assertGreaterEqual(butler_session.PROJECT_ROWS, 50)
        long_goal = "第一行目标说明这里超过四十个字符用来验证不会被粗暴截断\n第二行补充验收条件也要一并保留在快照里"
        projects.update(self.state, PID, lambda r: r.update(goal=long_goal))
        rows = butler_session.project_rows(self.state, CHAT, now=NOW)
        self.assertIn("第二行补充验收条件", rows[PID])


class WokenStallAndExternalWatchTest(Case):
    def setUp(self):
        super().setUp()
        enter_context(self, mock.patch.dict(os.environ, {projects.AUTOWAKE_ENV: "1", topic_first.SWITCH: "1"}))
        self.thread(THREAD, "压测修复", 41)
        projects.update_card(self.state, PID, card_id="card-p1", message_id="om_project_card")

    def test_woken_member_abnormal_stop_surfaces_to_top_level_quoting_project_card(self):
        lead_key = projects.wake_id(PID, 2)
        write_job(self.state, lead_key, topic_id=LEAD, chat_id=CHAT, job_id=20, message_id=lead_key,
                  status="done", turn_source=turn_source.stamp(turn_source.WAKE))
        token = "a" * 16
        write_json(butler_opened.folder(self.state) / f"{token}.json",
                   {"request": "r-w2", "job_key": lead_key, "chat_id": CHAT, "topic_id": THREAD,
                    "kind": "topic_start", "at": NOW})
        member_job = make_job(job_id=41, chat_id=CHAT, message_id="main-" + token, topic_id=THREAD)
        # Normal completion stays with the lead (no top-level noise).
        self.assertIsNone(relay_targets.awaited_target(self.state, member_job, outcome="done"))
        # Abnormal stop surfaces immediately quoting the project's card.
        target = relay_targets.awaited_target(self.state, member_job, outcome="stopped")
        self.assertIsNotNone(target)
        self.assertEqual((target["chat_id"], target["reply_to"], target["topic_id"]),
                         (CHAT, "om_project_card", THREAD))

    def test_external_topic_completion_wakes_watching_project_once(self):
        # Another project owns external topic T99, which project PID references in an open checklist item.
        projects.create(self.state, projects.new_record(chat_id=CHAT, name="推理部署", goal="压测", project_id=OTHER_PID, now=NOW))
        write_topic(self.state, topic_id=OTHER_LEAD, chat_id=CHAT, harness_id="claude",
                    project=projects.project_field(OTHER_PID, projects.LEAD))
        write_topic(self.state, topic_id=EXT_TOPIC, chat_id=CHAT, harness_id="claude", topic_number=99,
                    origin={"title": "边车压测"}, project=projects.project_field(OTHER_PID, projects.MEMBER))
        projects.add_member(self.state, OTHER_PID, EXT_TOPIC)

        # Watching project PID has open non-owner checklist item referencing T99.
        projects.update(self.state, PID, lambda r: r.update(checklist={
            "items": [{"id": "c6", "criterion": "单机边车首验与拐点压测", "title": "边车压测",
                       "state": "open", "waiting_on": "", "gap": "等待 T99 跑完 c=24 拐点并归零"}],
            "closed": {}, "next": 7, "at": NOW, "job": "lead-1",
        }))
        ext_key = job_key("revisit-ext-1", 9001)
        write_job(self.state, ext_key, topic_id=EXT_TOPIC, chat_id=CHAT, job_id=9001, message_id="revisit-ext-1",
                  status="done", final_text="c=24 拐点压测已完成并双向归零")
        ext_job = make_job(job_id=9001, chat_id=CHAT, message_id="revisit-ext-1", topic_id=EXT_TOPIC)

        project_loop.after_runner(self.logs.append, self.state, ext_job)
        inbox_items = project_loop.unread(self.state, PID)
        self.assertEqual([item["kind"] for item in inbox_items], ["external_end"])
        self.assertIn("T99", inbox_items[0]["text"])
        self.assertIn("#9001", inbox_items[0]["text"])
        self.assertIn("c=24 拐点压测已完成", inbox_items[0]["text"])

        # Re-running after_runner is idempotent (no duplicate external_end receipt).
        project_loop.after_runner(self.logs.append, self.state, ext_job)
        self.assertEqual(len(project_loop.unread(self.state, PID)), 1)

    def test_open_non_owner_checklist_prevents_silent_rest_and_triggers_stall_guard(self):
        projects.update(self.state, PID, lambda r: r.update(checklist={
            "items": [{"id": "c6", "criterion": "单机边车首验", "title": "边车首验",
                       "state": "open", "waiting_on": "", "gap": "等外部压测完成"}],
            "closed": {}, "next": 7, "at": NOW, "job": "lead-1",
        }))
        record = self.reload()
        self.assertFalse(project_loop.resting(self.state, record, []))

        # Armed member revisit pauses stall guard (the project is actively waiting on a timer).
        revisit_records.change(self.state, THREAD, lambda _: revisit_records.armed(
            THREAD, CHAT, {"minutes": 30, "look": "看压测"}, by="k1", round_=1, now=NOW))
        self.assertTrue(project_loop.resting(self.state, record, []))
        revisit_records.change(self.state, THREAD, lambda _: None)

        # Waiting on owner does NOT stall.
        projects.update(self.state, PID, lambda r: r.update(checklist={
            "items": [{"id": "c6", "criterion": "单机边车首验", "title": "边车首验",
                       "state": "open", "waiting_on": "owner", "gap": "请用户拍板参数"}],
            "closed": {}, "next": 7, "at": NOW, "job": "lead-1",
        }))
        self.assertTrue(project_loop.resting(self.state, self.reload(), []))

        # Back to non-owner open item: after stall_seconds(), ProjectLoop.stall writes a stalled receipt naming c6.
        projects.update(self.state, PID, lambda r: r.update(checklist={
            "items": [{"id": "c6", "criterion": "单机边车首验", "title": "边车首验",
                       "state": "open", "waiting_on": "", "gap": "等外部压测"}],
            "closed": {}, "next": 7, "at": NOW, "job": "lead-1",
        }))
        runtime = SimpleNamespace(log=self.logs.append)
        loop = project_loop.ProjectLoop(runtime, SimpleNamespace(state_dir=self.state, runtime=runtime, topics=mock.Mock()))
        late = NOW + projects.stall_seconds() + 60
        loop.stall(self.reload(), self.state, late, LEAD, [])
        unread = project_loop.unread(self.state, PID)
        self.assertEqual([item["kind"] for item in unread], ["stalled"])
        self.assertIn("c6（边车首验）", unread[0]["text"])


if __name__ == "__main__":
    unittest.main()
