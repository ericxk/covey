"""双态托管自动切换、负责人硬拦截、交回摘要唤醒与默认分流底线测试。"""
from __future__ import annotations

import os
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support.records import write_job, write_topic
from test_project_lead import CHAT, LEAD, PID
from test_web_sync import Ctx, T0, WebCase

from covey.app.panels import owner_ledger
from covey.app.project import custody, project_lead, project_loop, project_tools
from covey.app.project import triage as triage_flow
from covey.core import butler_requests, desk_state, projects, topic_gist, triage, turn_source
from covey.core.state import write_json
from covey.core.store import update_question

T_DEL = "a1" * 16
T_OWN = "b2" * 16
T_NEW = "c3" * 16


class CustodyAndAutoTriageTest(WebCase):
    def setUp(self):
        super().setUp()
        proj = projects.new_record(chat_id=CHAT, name="托管与分流专项", project_id=PID)
        proj["threads"] = [T_DEL, T_OWN]
        write_json(projects.record_path(self.state, PID), proj)
        write_topic(self.state, topic_id=LEAD, chat_id=CHAT, harness_id="claude",
                    project=projects.project_field(PID, projects.LEAD))
        write_topic(self.state, topic_id=T_DEL, chat_id=CHAT, harness_id="claude", topic_number=101,
                    root_id="om_r101", workspace_name="ws1",
                    project=projects.project_field(PID, projects.MEMBER),
                    origin={"kind": "main", "by": "lead"})
        desk_state.set_initial(self.state, T_DEL, desk_state=desk_state.STATE_OPEN,
                               custody=desk_state.CUSTODY_DELEGATED, custody_by="lead_open", now=T0 - 500)
        write_topic(self.state, topic_id=T_OWN, chat_id=CHAT, harness_id="claude", topic_number=102,
                    root_id="om_r102", workspace_name="ws1",
                    project=projects.project_field(PID, projects.MEMBER),
                    origin={"kind": "web"})
        desk_state.set_initial(self.state, T_OWN, desk_state=desk_state.STATE_OPEN,
                               custody=desk_state.CUSTODY_OWNER, custody_by="owner_open", now=T0 - 500)
        write_job(self.state, "k-lead", topic_id=LEAD, chat_id=CHAT, job_id=1, status="running", model="opus")
        self.env.chat = lambda: CHAT
        self.app.runtime = self.runtime
        self.runtime.jobs.supplement_target = lambda *args: None
        orig_target = self.env.topics.target
        self.env.topics.target = lambda s, tid, c: (
            (self.app, Ctx(topic_id=tid, state_dir=s), {}) if tid in (T_DEL, T_OWN, T_NEW) else orig_target(s, tid, c)
        )

    def _write_held_question(self, token: str, topic_id: str, *, job_id: int = 10, job_key: str = "k-10") -> Path:
        path = self.state / "questions" / f"{token}.json"
        write_json(path, {
            "token": token,
            "chat_id": CHAT,
            "topic_id": topic_id,
            "job_id": job_id,
            "job_key": job_key,
            "status": "pending",
            "blocking": True,
            "display_pending": True,
            "created_at": T0,
            "questions": [{
                "id": "q0",
                "question": "先跑单测还是先跑 lint？",
                "options": [{"label": "单测"}, {"label": "lint"}],
            }],
            "triage": {"state": triage.HELD, "at": T0, "deadline": T0 + triage.DEADLINE, "project": PID},
        })
        return path

    def test_custody_defaults_by_creator(self):
        self.assertEqual(desk_state.effective_custody(self.state, T_DEL), desk_state.CUSTODY_DELEGATED)
        self.assertEqual(desk_state.effective_custody(self.state, T_OWN), desk_state.CUSTODY_OWNER)
        # Historical topic without desk-state entry: origin.kind=='main' without message_id -> delegated; web -> owner_driven.
        t_hist = "d4" * 16
        projects.add_member(self.state, PID, t_hist)
        write_topic(self.state, topic_id=t_hist, chat_id=CHAT, harness_id="claude", topic_number=103,
                    project=projects.project_field(PID, projects.MEMBER), origin={"kind": "main"})
        self.assertEqual(desk_state.effective_custody(self.state, t_hist), desk_state.CUSTODY_DELEGATED)

        # Moving an independent topic into a managed project defaults to owner_driven.
        write_topic(self.state, topic_id=T_NEW, chat_id=CHAT, harness_id="claude", topic_number=104)
        self.web.op("topic_move", 1, "op-mv-in", T_NEW, project_key=PID)
        self.sync.inbox_once()
        self.assertEqual(self.web.acks[-1]["state"], "done")
        self.assertEqual(desk_state.effective_custody(self.state, T_NEW), desk_state.CUSTODY_OWNER)

    def test_owner_engage_auto_switches_and_releases_held_questions(self):
        self._write_held_question("tokweb1", T_DEL)
        write_job(self.state, "k-10", topic_id=T_DEL, chat_id=CHAT, job_id=10, status="waiting_user", model="opus")
        with mock.patch.object(triage_flow, "owner_spoke") as spoke:
            switched = custody.on_owner_engage(self.state, T_DEL, CHAT, "owner_spoke", env=self.env, now=T0)
        self.assertTrue(switched)
        spoke.assert_called_once_with(self.env, T_DEL, CHAT)
        self.assertEqual(desk_state.effective_custody(self.state, T_DEL), desk_state.CUSTODY_OWNER)
        # Passive takeover receipt written and excluded from rousing().
        items = project_lead.inbox_items(self.state, PID)
        passive = [it for it in items if it.get("kind") == custody.RECEIPT_TAKEN_OVER]
        self.assertEqual(len(passive), 1)
        self.assertTrue(passive[0].get("passive"))
        proj_rec = projects.read_record(self.state, PID)
        self.assertEqual(project_loop.rousing(self.state, proj_rec, passive), [])

        # Web Ops.say on a delegated member flips custody BEFORE checking answer_with_words.
        desk_state.set_custody(self.state, T_DEL, desk_state.CUSTODY_DELEGATED, by="lead_open", now=T0 + 5)
        with mock.patch.object(self.sync.ops, "asking", return_value=True), \
             mock.patch.object(self.sync.ops, "answer_with_words", return_value="已回答"), \
             mock.patch.object(triage_flow, "owner_spoke") as spoke_say:
            self.web.op("say", 1, "op-say-del", T_DEL, text="我来接着改")
            self.sync.inbox_once()
        self.assertEqual(self.web.acks[-1]["state"], "done")
        self.assertEqual(desk_state.effective_custody(self.state, T_DEL), desk_state.CUSTODY_OWNER)
        spoke_say.assert_called_once()

    def test_structured_answer_and_readonly_never_switch_custody(self):
        write_job(self.state, "k-11", topic_id=T_DEL, chat_id=CHAT, job_id=11, status="waiting_user", model="opus")
        write_json(self.state / "questions" / "tokans1.json", {
            "token": "tokans1", "chat_id": CHAT, "topic_id": T_DEL, "job_id": 11, "job_key": "k-11",
            "status": "pending", "blocking": True, "display_pending": False,
            "question_message_id": "om_q11", "created_at": T0,
            "questions": [{"id": "q0", "question": "确认发布吗？", "options": [{"label": "确认"}, {"label": "取消"}]}],
        })
        # Inline structured answer from project page, seen, dismiss, topic_rename must NEVER switch custody.
        self.web.op("answer", 1, "op-ans-inl", T_DEL,
                    token="tokans1", answers={"q0": "确认"}, from_project_inline=True)
        self.web.op("seen", 2, "op-seen-del", T_DEL)
        self.web.op("topic_rename", 3, "op-ren-del", T_DEL, title="托管子任务")
        self.sync.inbox_once()
        self.assertEqual(desk_state.effective_custody(self.state, T_DEL), desk_state.CUSTODY_DELEGATED)

    def test_race_owner_spoke_vs_lead_answering(self):
        self._write_held_question("tokrace1", T_DEL)
        barrier = threading.Barrier(2)
        results = {}

        def owner_side():
            barrier.wait(timeout=5)
            results["owner"] = custody.on_owner_engage(self.state, T_DEL, CHAT, "owner_spoke", env=self.env, now=T0)

        def lead_side():
            barrier.wait(timeout=5)
            try:
                app, ctx, _ = self.env.topics.target(self.state, T_DEL, CHAT)
                triage_flow.answer(
                    self.env,
                    app,
                    ctx,
                    CHAT,
                    projects.read_record(self.state, PID),
                    {"q0": "单测"},
                    "lead-race-1",
                )
                results["lead"] = "answered"
            except ValueError as exc:
                results["lead"] = str(exc)

        t1 = threading.Thread(target=owner_side)
        t2 = threading.Thread(target=lead_side)
        t1.start()
        t2.start()
        t1.join(timeout=5)
        t2.join(timeout=5)
        self.assertFalse(t1.is_alive())
        self.assertFalse(t2.is_alive())
        self.assertEqual(desk_state.effective_custody(self.state, T_DEL), desk_state.CUSTODY_OWNER)
        # Subsequent question on T_DEL routes directly to OWNER.
        write_json(self.state / "questions" / "tokrace2.json", {
            "token": "tokrace2", "chat_id": CHAT, "topic_id": T_DEL, "job_id": 12, "job_key": "k-12",
            "status": "pending", "blocking": True, "display_pending": True, "created_at": T0 + 10,
            "questions": [{"id": "q0", "question": "继续吗？", "options": [{"label": "是"}, {"label": "否"}]}],
        })
        router = triage_flow.Triage(runtime=self.runtime, cards=mock.Mock())
        ctx = SimpleNamespace(state_dir=self.state)
        self.assertEqual(router.route(ctx, None, {"token": "tokrace2", "topic_id": T_DEL, "chat_id": CHAT}), triage_flow.OWNER)

    def test_owner_driven_blocks_all_lead_interference(self):
        def req(tool: str, args: dict):
            return butler_requests.Request("req-1", tool, args, "k-lead", T0)

        # 1. project_topic_send (even with owner_in=True), project_answer, project_topic_stop are hard-refused.
        r_send = project_tools.project_topic_send(self.env, req("project_topic_send", {
            "thread": T_OWN, "text": "继续跑", "owner_in": True,
        }))
        self.assertIn("亲自跟进", r_send["text"])
        r_ans = project_tools.project_answer(self.env, req("project_answer", {
            "thread": T_OWN, "answers": {"q0": "A"},
        }))
        self.assertIn("亲自跟进", r_ans["text"])
        r_stop = project_tools.project_topic_stop(self.env, req("project_topic_stop", {"thread": T_OWN}))
        self.assertIn("亲自跟进", r_stop["text"])
        # 2. project_topic_fork is refused while owner_driven member has a running job.
        write_job(self.state, "k-own-run", topic_id=T_OWN, chat_id=CHAT, job_id=20, status="running", model="opus")
        r_fork = project_tools.project_topic_fork(self.env, req("project_topic_fork", {
            "thread": T_OWN, "prompt": "分支试一下",
        }))
        self.assertIn("亲自跟进", r_fork["text"])
        # 3. thread_end for owner_driven writes a passive receipt that never wakes the lead.
        project_loop.end_receipt(
            self.state, PID, T_OWN, "k-own-21",
            {"job_id": 21, "status": "done", "final_text": "用户亲管结论"}, "",
        )
        end_items = [it for it in project_lead.inbox_items(self.state, PID) if it.get("thread") == T_OWN]
        self.assertTrue(end_items)
        self.assertTrue(all(it.get("passive") is True for it in end_items))
        proj_rec = projects.read_record(self.state, PID)
        self.assertEqual(project_loop.rousing(self.state, proj_rec, end_items), [])
        # 4. live_members still counts running owner_driven member so project_finish won't close prematurely.
        self.assertIn("T102", project_lead.live_members(self.state, proj_rec))

    def test_handback_to_lead_with_summary_and_guards(self):
        # Guard 1: pending non-holdable (high-risk) question blocks handback.
        write_json(self.state / "questions" / "tokhigh1.json", {
            "token": "tokhigh1", "chat_id": CHAT, "topic_id": T_OWN, "job_id": 30, "job_key": "k-30",
            "status": "pending", "blocking": True, "display_pending": False,
            "question_message_id": "om_q30", "created_at": T0,
            "questions": [{"id": "q0", "kind": "deploy", "question": "部署线上吗？",
                           "options": [{"label": "是"}, {"label": "否"}]}],
        })
        with self.assertRaisesRegex(ValueError, "必须你本人拍板"):
            custody.handback_to_lead(self.state, T_OWN, CHAT, note="你接着推", env=self.env, now=T0)
        update_question(self.state / "questions" / "tokhigh1.json", lambda row: {**row, "status": "cancelled"})

        # Guard 2: guard-paused project blocks handback; idle-paused project allows handback & reopens.
        projects.set_state(self.state, PID, projects.PAUSED, reason="budget")
        with self.assertRaisesRegex(ValueError, "专项当前已暂停"):
            custody.handback_to_lead(self.state, T_OWN, CHAT, env=self.env, now=T0)

        projects.set_state(self.state, PID, projects.PAUSED, reason=projects.IDLE)
        topic_gist.save(self.state, T_OWN, {"essence": "重构缓存层", "goal": "降低读盘延迟"}, now=T0)
        cp_file = self.state / "cp-own.json"
        write_json(cp_file, {"phase": "已验证", "artifacts": ["/abs/dir/bench.md"]})
        write_job(self.state, "k-own-31", topic_id=T_OWN, chat_id=CHAT, job_id=31, status="done", model="opus",
                  final_text="实测吞吐提升 2 倍", checkpoint_path=str(cp_file),
                  source=turn_source.OWNER,
                  timings={"backend_started": T0 - 120, "execution_finished": T0 - 20})

        rec, summary = custody.handback_to_lead(self.state, T_OWN, CHAT, note="剩下压测交给你", env=self.env, now=T0)
        self.assertEqual(rec["state"], projects.ACTIVE)
        self.assertEqual(desk_state.effective_custody(self.state, T_OWN), desk_state.CUSTODY_DELEGATED)
        self.assertIn("剩下压测交给你", summary)
        self.assertIn("重构缓存层", summary)
        self.assertIn("bench.md", summary)
        self.assertNotIn("/abs/dir/bench.md", summary)
        handback_items = [it for it in project_lead.inbox_items(self.state, PID) if it.get("kind") == custody.RECEIPT_HANDBACK]
        self.assertEqual(len(handback_items), 1)
        self.assertEqual(len(project_loop.rousing(self.state, rec, handback_items)), 1)

    def test_triage_default_on_and_hard_gates(self):
        # Zero COVEY_PROJECT_TRIAGE env var needed: enabled whenever COVEY_PROJECTS=1.
        self.assertNotIn("COVEY_PROJECT_TRIAGE", os.environ)
        self.assertTrue(triage.enabled())
        self.assertEqual(triage.DEADLINE, 120)

        def qrec(q: dict) -> dict:
            return {"status": "pending", "blocking": True, "questions": [q]}

        # Low-risk single-choice is holdable.
        self.assertTrue(triage_flow.holdable(qrec({
            "id": "q0", "question": "先查哪个日志目录？", "options": [{"label": "A"}, {"label": "B"}],
        })))
        # Gate 1: deploy / approval / grants_approval metadata with neutral wording.
        self.assertFalse(triage_flow.holdable(qrec({
            "id": "q0", "kind": "deploy", "question": "走哪一步？", "options": [{"label": "A"}, {"label": "B"}],
        })))
        self.assertFalse(triage_flow.holdable(qrec({
            "id": "q0", "grants_approval": True, "question": "走哪一步？", "options": [{"label": "A"}, {"label": "B"}],
        })))
        # Gate 2: ui_samples option sample.
        self.assertFalse(triage_flow.holdable(qrec({
            "id": "q0", "question": "选哪张视觉样张？",
            "options": [{"label": "A", "sample": {"kind": "image", "path": "a.png"}}, {"label": "B"}],
        })))
        # Gate 3: free-text question.
        self.assertFalse(triage_flow.holdable(qrec({"id": "q0", "question": "请补充具体说明", "options": []})))
        # Gate 4: multiple=True.
        self.assertFalse(triage_flow.holdable(qrec({
            "id": "q0", "multiple": True, "question": "多选模块", "options": [{"label": "A"}, {"label": "B"}],
        })))
        # Gate 5: unattended_gate_hits (git push / 合入主干 / covey device).
        self.assertFalse(triage_flow.holdable(qrec({
            "id": "q0", "question": "是否执行 git push 推到远端？", "options": [{"label": "是"}, {"label": "否"}],
        })))

        # Healthy busy lead stays available for triage; guard-paused or repeated failures reject.
        proj_rec = projects.read_record(self.state, PID)
        write_job(self.state, "k-lead-busy", topic_id=LEAD, chat_id=CHAT, job_id=50, status="running", model="opus")
        self.assertTrue(project_loop.lead_available(self.state, proj_rec))
        proj_rec_failed = {**proj_rec, "wakes": {"failed": 2}}
        self.assertFalse(project_loop.lead_available(self.state, proj_rec_failed))

        # owner_ledger.ours() reclaims ESCALATED questions once reshow tries are exhausted.
        esc_still_trying = {
            "status": "pending", "display_pending": True, "body_delivery_required": True,
            "body_delivery_confirmed": True,
            "triage": {"state": triage.ESCALATED, "reshows": triage_flow.RESHOW_TRIES - 1},
        }
        esc_exhausted = {
            "status": "pending", "display_pending": True, "body_delivery_required": True,
            "body_delivery_confirmed": True,
            "triage": {"state": triage.ESCALATED, "reshows": triage_flow.RESHOW_TRIES},
        }
        self.assertEqual(owner_ledger.ours(self.state, esc_still_trying), "triage")
        self.assertEqual(owner_ledger.ours(self.state, esc_exhausted), "")


if __name__ == "__main__":
    unittest.main()
