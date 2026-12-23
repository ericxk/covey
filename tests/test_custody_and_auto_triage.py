"""双态托管自动切换、负责人硬拦截、交回摘要唤醒与默认分流底线测试。"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support.records import write_job, write_topic
from test_project_lead import CHAT, LEAD, PID
from test_web_sync import Ctx, T0, WebCase

from covey.app import runner_ipc
from covey.app.panels import owner_ledger
from covey.app.project import custody, project_lead, project_loop, project_tools
from covey.app.project import triage as triage_flow
from covey.core import butler_requests, desk_state, projects, run_dir, topic_gist, triage, turn_source
from covey.app.questions.native_questions import NativeQuestions
from covey.app.runtime import job_stage
from covey.core.jobs import find_job_record, saved_job
from covey.core.state import write_json
from covey.core.steer import SteerRefused, SteerUncertain
from covey.core.store import update_question
from covey.state import client

T_DEL = "a1" * 16
T_OWN = "b2" * 16
T_NEW = "c3" * 16
REPO = Path(__file__).resolve().parents[1]
# Another process (a task runner taking its card's 停止) holding a topic's handback/takeover lock until its stdin closes.
HOLD_SWITCH_LOCK = ("import sys\nfrom covey.core.file_lock import file_lock\n"
                    "with file_lock(sys.argv[1]):\n    print('held', flush=True)\n    sys.stdin.read()\n")
# A task runner taking its card's 停止 (a takeover) when told to, then showing the live question the Bridge asks it to.
RUNNER_STOPS = ("import sys, time\nfrom pathlib import Path\nfrom covey.app.project import custody\nfrom covey.core import run_dir\n"
                "state, runs, topic, chat = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], sys.argv[4]\n"
                "print('ready', flush=True)\nsys.stdin.readline()\nprint('stopping', flush=True)\n"
                "custody.on_owner_engage(state, topic, chat, 'owner_spoke')\nprint('stopped', flush=True)\n"
                "deadline = time.monotonic() + 30\nwhile time.monotonic() < deadline:\n"
                "    asked = [each for each in run_dir.take(runs / run_dir.INBOX) if each.get('kind') == 'show_question']\n"
                "    if asked:\n        run_dir.ack(runs, asked[0]['id'], True)\n        print('shown', flush=True)\n        break\n"
                "    time.sleep(0.05)\n")
# Takes one topic's handback/takeover lock through two names of one state directory (argv 1 and 2), one inside the other.
LOCK_TWICE = ("import sys\nfrom pathlib import Path\nfrom covey.app.project import custody\n"
              "with custody.switch_lock(Path(sys.argv[1]), sys.argv[3]):\n"
              "    with custody.switch_lock(Path(sys.argv[2]), sys.argv[3]):\n        print('in', flush=True)\n")


def running_job(key: str, job_id: int):
    """``T_DEL`` 的第 ``job_id`` 轮（记录键 ``key``）在任务进程里跑着时的任务对象。"""
    return saved_job({"job_id": job_id, "key": key, "message_id": key, "topic_id": T_DEL, "chat_id": CHAT,
                      "status": "running", "model": "opus"}, CHAT, T_DEL, key)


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
        with mock.patch.object(triage_flow, "owner_took", return_value=[]) as took:
            switched = custody.on_owner_engage(self.state, T_DEL, CHAT, "owner_spoke", env=self.env, now=T0)
        self.assertTrue(switched)
        took.assert_called_once_with(self.env, T_DEL, CHAT)
        self.assertEqual(desk_state.effective_custody(self.state, T_DEL), desk_state.CUSTODY_OWNER)
        # Passive takeover receipt written and excluded from rousing().
        items = project_lead.inbox_items(self.state, PID)
        passive = [it for it in items if it.get("kind") == custody.RECEIPT_TAKEN_OVER]
        self.assertEqual(len(passive), 1)
        self.assertTrue(passive[0].get("passive"))
        proj_rec = projects.read_record(self.state, PID)
        self.assertEqual(project_loop.rousing(self.state, proj_rec, passive), [])

        # Web Ops.say on a delegated member flips custody after answering a visible card (clean up the mocked held file).
        (self.state / "questions" / "tokweb1.json").unlink()
        desk_state.set_custody(self.state, T_DEL, desk_state.CUSTODY_DELEGATED, by="lead_open", now=T0 + 5)
        with mock.patch.object(self.sync.ops, "asking", return_value=True), \
             mock.patch.object(self.sync.ops, "answer_with_words", return_value="已回答"), \
             mock.patch.object(triage_flow, "owner_took", return_value=[]) as took_say:
            self.web.op("say", 1, "op-say-del", T_DEL, text="我来接着改")
            self.sync.inbox_once()
        self.assertEqual(self.web.acks[-1]["state"], "done")
        self.assertEqual(desk_state.effective_custody(self.state, T_DEL), desk_state.CUSTODY_OWNER)
        took_say.assert_called_once()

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

    def test_web_switch_keeps_delegated_custody(self):
        """网页只换模型、Harness、思考预算或仓库（含停止本轮并换配置）不算用户接手：托管子话题仍归负责人，和飞书换配置卡一致。"""
        payloads = (
            {"model": "claude:sonnet"},
            {"model": "claude:opus", "budget": "high"},
            {"repos": [{"name": "covey", "mode": "write"}]},
            {"model": "codex:gpt", "force": True},
        )
        with mock.patch("covey.app.web.web_switch.switch", return_value="已换配置") as made, \
             mock.patch.object(triage_flow, "owner_spoke") as spoke:
            for seq, payload in enumerate(payloads, 1):
                self.web.op("switch", seq, f"op-sw-{seq}", T_DEL, **payload)
            self.sync.inbox_once()
        self.assertEqual([ack["state"] for ack in self.web.acks[-len(payloads):]], ["done"] * len(payloads))
        self.assertEqual(made.call_count, len(payloads))
        spoke.assert_not_called()
        self.assertEqual(desk_state.effective_custody(self.state, T_DEL), desk_state.CUSTODY_DELEGATED)
        receipts = [it for it in project_lead.inbox_items(self.state, PID) if it.get("kind") == custody.RECEIPT_TAKEN_OVER]
        self.assertEqual(receipts, [])

    def test_no_config_switch_path_takes_custody(self):
        """换配置的各个入口（网页、飞书换配置卡、专项卡、批量换配置、换配置后接着做）都不碰托管态：只有发话、停止、重试和显式接管才切。"""
        import inspect

        from covey.app import binding, binding_switch
        from covey.app.butler import batch_switch
        from covey.app.launch import harness_switch, switch_handoff
        from covey.app.project import lead_harness
        from covey.app.web import web_ops, web_switch

        # Behaviour is checked by test_web_switch_keeps_delegated_custody and, through the real 停止本轮并切换 with its stop
        # handled as a task runner handles it, test_role_rows' test_force_on_a_member_its_lead_runs_leaves_it_with_the_lead.
        for module in (binding, binding_switch, batch_switch, harness_switch, switch_handoff, lead_harness, web_switch):
            source = inspect.getsource(module)
            self.assertNotIn("on_owner_engage", source, module.__name__)
            self.assertNotIn("set_custody", source, module.__name__)
        self.assertNotIn("_engage_member", inspect.getsource(web_ops.Ops.switch))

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

    def _handback_wakes(self) -> list:
        """负责人下一次被叫醒时会读到的交回回执（照专项循环的读法：没读过、没了结的，再过 ``rousing``）。"""
        pending = project_loop.unread(self.state, PID)
        return [it for it in project_loop.rousing(self.state, projects.read_record(self.state, PID), pending)
                if it.get("kind") == custody.RECEIPT_HANDBACK]

    def _pending_question(self, token: str, topic_id: str, job_id: int) -> Path:
        """一张还在等用户、没交给负责人的低风险单选题（交回时会被转给负责人）。"""
        write_job(self.state, f"k-{job_id}", topic_id=topic_id, chat_id=CHAT, job_id=job_id, status="waiting_user", model="opus")
        path = self.state / "questions" / f"{token}.json"
        write_json(path, {
            "token": token, "chat_id": CHAT, "topic_id": topic_id, "job_id": job_id, "job_key": f"k-{job_id}",
            "status": "pending", "blocking": True, "body_delivery_required": True, "display_pending": False,
            "question_message_id": f"om_q{job_id}", "created_at": T0,
            "questions": [{"id": "q0", "question": "选 A 还是 B？", "options": [{"label": "A"}, {"label": "B"}]}],
        })
        return path

    def _take_back_after_handback(self, kind: str, **payload) -> None:
        custody.handback_to_lead(self.state, T_OWN, CHAT, note="模型换好了，接着改", env=self.env, now=T0)
        self.assertEqual(len(self._handback_wakes()), 1)
        with mock.patch.object(triage_flow, "owner_spoke"):
            self.web.op(kind, 1, f"op-back-{kind}", T_OWN, **payload)
            self.sync.inbox_once()
        self.assertEqual(self.web.acks[-1]["state"], "done", self.web.acks[-1])
        self.assertEqual(desk_state.effective_custody(self.state, T_OWN), desk_state.CUSTODY_OWNER)
        self.assertEqual(self._handback_wakes(), [])
        receipts = [it for it in project_lead.inbox_items(self.state, PID) if it.get("kind") == custody.RECEIPT_HANDBACK]
        self.assertEqual(len(receipts), 1)
        self.assertTrue(receipts[0].get(project_lead.RECEIPT_DONE), receipts[0])

    def test_takeover_right_after_handback_settles_its_receipt(self):
        """交回后负责人还没读就点「我来接管」：那条交回回执就此了结，不再叫醒负责人。"""
        self._take_back_after_handback("topic_custody", custody=desk_state.CUSTODY_OWNER)

    def test_words_right_after_handback_settle_its_receipt(self):
        """交回后负责人还没读，用户在话题里直接发话（自动转回亲管）：同样了结交回回执。"""
        self._take_back_after_handback("say", text="我接着做")

    def test_takeover_racing_a_handback_waits_for_it(self):
        """交回刚写完托管态、还没把问题卡转给负责人时用户接管：接管等这次交回做完再切，最后是亲管、问题卡回到用户手上、交回回执了结。"""
        qpath = self._pending_question("tok-race-hb", T_OWN, 40)
        real_update = custody.update_question
        took_over = threading.Event()
        racer = threading.Thread(target=lambda: custody.on_owner_engage(
            self.state, T_OWN, CHAT, "owner_takeover", env=self.env) and took_over.set())

        def rehold(path, change, *args, **kwargs):
            # The handback has published ``delegated`` and is about to hold the card for the lead: the owner takes over
            # now. Without one lock for the two the takeover runs through here and the card is held under him after it.
            if not racer.ident:
                racer.start()
                took_over.wait(timeout=1)
            return real_update(path, change, *args, **kwargs)

        with mock.patch.object(custody, "update_question", side_effect=rehold), \
             mock.patch.object(triage_flow, "show", return_value=True):
            custody.handback_to_lead(self.state, T_OWN, CHAT, env=self.env, now=T0)
            racer.join(timeout=5)
        self.assertFalse(racer.is_alive())
        self.assertTrue(took_over.is_set())
        self.assertEqual(desk_state.effective_custody(self.state, T_OWN), desk_state.CUSTODY_OWNER)
        row = json.loads(qpath.read_text(encoding="utf-8"))
        self.assertFalse(triage.held(row), row.get("triage"))
        self.assertEqual(self._handback_wakes(), [])

    def test_a_task_runner_taking_over_holds_off_a_handback(self):
        """接管也会在任务进程里发生（任务卡的「停止」转给跑它的任务进程处理）：那边拿着这个话题的交回接管锁时，Bridge 这边的交回等它放开再做。"""
        lock = self.state / "topics" / T_OWN / ".locks" / "custody.lock"
        lock.parent.mkdir(parents=True, exist_ok=True)
        holder = subprocess.Popen([sys.executable, "-B", "-c", HOLD_SWITCH_LOCK, str(lock)], cwd=REPO,
                                  env={**os.environ, "PYTHONPATH": str(REPO)}, stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(holder.stdout.readline().strip(), "held")
            handed = threading.Event()
            waiter = threading.Thread(target=lambda: custody.handback_to_lead(
                self.state, T_OWN, CHAT, env=self.env, now=T0) and handed.set())
            waiter.start()
            self.assertFalse(handed.wait(timeout=1), "交回没等任务进程放开这个话题的锁")
            self.assertEqual(desk_state.effective_custody(self.state, T_OWN), desk_state.CUSTODY_OWNER)
        finally:
            holder.stdin.close()
            holder.wait(timeout=5)
            holder.stdout.close()
        waiter.join(timeout=10)
        self.assertTrue(handed.is_set())
        self.assertEqual(desk_state.effective_custody(self.state, T_OWN), desk_state.CUSTODY_DELEGATED)

    def test_handback_racing_a_takeover_waits_for_it(self):
        """反过来，接管正在把问题卡还给用户时用户又点了交回：交回等接管做完再做，最后是负责人托管、问题卡交给负责人、叫醒负责人一次。"""
        qpath = self._pending_question("tok-race-to", T_DEL, 41)
        real_took = triage_flow.owner_took
        handed = []
        racer = threading.Thread(target=lambda: handed.append(
            custody.handback_to_lead(self.state, T_DEL, CHAT, env=self.env, now=T0 + 1)))

        def took(*args):
            # The takeover has published ``owner_driven`` and is about to give the held cards to the owner.
            if not racer.ident:
                racer.start()
                racer.join(timeout=1)
            return real_took(*args)

        with mock.patch.object(triage_flow, "owner_took", side_effect=took), \
             mock.patch.object(triage_flow, "show", return_value=True):
            self.assertTrue(custody.on_owner_engage(self.state, T_DEL, CHAT, "owner_takeover", env=self.env, now=T0))
            racer.join(timeout=5)
        self.assertFalse(racer.is_alive())
        self.assertEqual(len(handed), 1)
        self.assertEqual(desk_state.effective_custody(self.state, T_DEL), desk_state.CUSTODY_DELEGATED)
        row = json.loads(qpath.read_text(encoding="utf-8"))
        self.assertTrue(triage.held(row), row.get("triage"))
        self.assertEqual(len(self._handback_wakes()), 1)

    def _live_question(self, token: str, topic_id: str, job_key: str, job_id: int) -> Path:
        """一张负责人手上（分流中）的实时问题卡：这一轮还在任务进程里跑，等它的回答。"""
        write_job(self.state, job_key, topic_id=topic_id, chat_id=CHAT, job_id=job_id, status="running", model="opus")
        path = self._write_held_question(token, topic_id, job_id=job_id, job_key=job_key)
        update_question(path, lambda row: {**row, "native_live_question": True})
        return path

    def test_a_task_runner_stopping_while_a_takeover_hands_its_live_card_on_both_go_through(self):
        """「我来接管」把负责人手上的实时问题卡还给用户，要请跑这一轮的任务进程发卡（等它回话）；那个任务进程这时可能正好在处理
        同一话题任务卡的「停止」，也要接管（要这把交回接管锁）。接管放了锁才请它发卡：两边都不用等对方，卡按时发出去。"""
        self._live_question("tokliverun1", T_DEL, "k-live-60", 60)
        runs = run_dir.run_dir(self.state, "k-live-60")
        for folder in (run_dir.INBOX, run_dir.ACKS):
            (runs / folder).mkdir(parents=True, exist_ok=True)
        runtime = SimpleNamespace(in_runner=False, log=lambda _m: None,
                                  jobs=SimpleNamespace(find=lambda *_a, **_k: None, live_job=lambda *_a: None))
        page = SimpleNamespace(questions=SimpleNamespace(runtime=runtime))
        env = SimpleNamespace(state_dir=self.state, runtime=runtime,
                              topics=SimpleNamespace(target=lambda s, t, c: (page, Ctx(topic_id=t, state_dir=s), {})))
        with subprocess.Popen([sys.executable, "-B", "-c", RUNNER_STOPS, str(self.state), str(runs), T_DEL, CHAT], cwd=REPO,
                              env={**os.environ, "PYTHONPATH": str(REPO)}, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              text=True) as runner:
            try:
                self.assertEqual(runner.stdout.readline().strip(), "ready")
                real_show = runner_ipc.show_in_runner

                def show_in_runner(rt, state, record):
                    runner.stdin.write("go\n")
                    runner.stdin.flush()
                    self.assertEqual(runner.stdout.readline().strip(), "stopping")
                    time.sleep(0.3)  # Its stop has reached the lock: it waits there if the takeover still holds it.
                    with mock.patch.object(runner_ipc, "runner_for", return_value=runs):
                        return real_show(rt, state, record)

                with mock.patch.object(runner_ipc, "SHOW_TIMEOUT", 5.0), \
                        mock.patch.object(runner_ipc, "show_in_runner", side_effect=show_in_runner) as asked:
                    started = time.monotonic()
                    self.assertTrue(custody.on_owner_engage(self.state, T_DEL, CHAT, "owner_takeover", env=env))
                    took = time.monotonic() - started
                asked.assert_called_once()
                self.assertEqual([runner.stdout.readline().strip() for _ in range(2)], ["stopped", "shown"])
            finally:
                if runner.poll() is None:
                    runner.kill()
        self.assertLess(took, 5.0, "接管拿着锁等任务进程发卡，任务进程在等这把锁")
        self.assertIsNot(find_job_record(self.state, "k-live-60").get("question_delivery_ok"), False)
        self.assertEqual(desk_state.effective_custody(self.state, T_DEL), desk_state.CUSTODY_OWNER)

    def test_a_takeover_sends_the_released_cards_after_letting_go_of_its_lock(self):
        """接管在锁里只改记录（托管态、把问题卡转给用户、了结回执），发卡在放锁之后：发卡时别的线程和进程都能拿到这把锁。"""
        self._write_held_question("tokheldsend1", T_DEL)
        write_job(self.state, "k-10", topic_id=T_DEL, chat_id=CHAT, job_id=10, status="waiting_user", model="opus")
        free = []

        def show(env, record):
            probe = threading.Event()

            def take():
                with custody.switch_lock(self.state, T_DEL):
                    probe.set()

            other = threading.Thread(target=take, daemon=True)
            other.start()
            free.append(probe.wait(timeout=2))
            self.assertEqual(triage.state(json.loads((self.state / "questions" / "tokheldsend1.json").read_text(
                encoding="utf-8"))), triage.ESCALATED)
            return True

        with mock.patch.object(triage_flow, "show", side_effect=show):
            self.assertTrue(custody.on_owner_engage(self.state, T_DEL, CHAT, "owner_takeover", env=self.env, now=T0))
        self.assertEqual(free, [True])

    def test_a_card_held_again_before_it_went_out_is_not_sent(self):
        """接管放锁后、发卡前又被交回（问题卡又转给了负责人）：这张卡不再发给用户。"""
        qpath = self._write_held_question("tokheldagain", T_DEL)
        write_job(self.state, "k-10", topic_id=T_DEL, chat_id=CHAT, job_id=10, status="waiting_user", model="opus")
        real_took = triage_flow.owner_took

        def took(*args):
            moved = real_took(*args)
            update_question(qpath, lambda row: {**row, "triage": {**row["triage"], "state": triage.HELD}})
            return moved

        with mock.patch.object(triage_flow, "owner_took", side_effect=took), \
                mock.patch.object(triage_flow, "show", return_value=True) as show:
            custody.on_owner_engage(self.state, T_DEL, CHAT, "owner_takeover", env=self.env, now=T0)
        show.assert_not_called()

    def test_one_lock_through_a_linked_state_dir(self):
        """状态目录经软链接又进一次（同一线程、同一话题）：认得是同一把锁，接着往下走，不会自己等自己。"""
        linked = Path(tempfile.mkdtemp(dir=self.state.parent)) / "state-link"
        linked.symlink_to(self.state, target_is_directory=True)
        done = subprocess.run([sys.executable, "-B", "-c", LOCK_TWICE, str(self.state), str(linked), T_DEL], cwd=REPO,
                              env={**os.environ, "PYTHONPATH": str(REPO)}, capture_output=True, text=True, timeout=30)
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "in"), done.stderr)

    def test_no_lock_folder_in_the_topic_with_runtime_locks(self):
        """设了本机锁目录（COVEY_LOCK_ROOT）时锁文件都在那里，话题目录下不建 ``.locks``。"""
        root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(root, ignore_errors=True))
        with mock.patch.dict(os.environ, {"COVEY_LOCK_ROOT": str(root / "locks")}):
            with custody.switch_lock(self.state, T_DEL):
                pass
        self.assertFalse((self.state / "topics" / T_DEL / ".locks").exists())
        self.assertTrue(list((root / "locks").glob("*.lock")))

    def test_no_lock_folder_in_the_topic_in_db_mode_without_runtime_locks(self):
        """库模式没设本机锁目录：话题只是库里的行，锁文件放状态服务的本机锁目录，不在状态目录里建话题目录和 ``.locks``。"""
        host = Path(tempfile.mkdtemp(dir=self.state.parent)) / "host-locks"
        with mock.patch.object(custody, "runtime_locks_enabled", return_value=False), \
                mock.patch.object(custody.state_adapter, "is_db_mode", return_value=True), \
                mock.patch.object(custody.state_adapter, "host_lock_dir", return_value=host):
            with custody.switch_lock(self.state, "f6" * 16):
                pass
        self.assertFalse((self.state / "topics" / ("f6" * 16)).exists())
        self.assertEqual(len(list(host.glob("custody-*.lock"))), 1)

    def test_records_the_state_service_refuses_switch_nothing(self):
        """库模式下状态服务拒绝或不应答：接管不抛错（它的调用方都不接），只说没切成。"""
        for failure in (client.Refused("conflict", "revision mismatch", {}), client.Unreachable("down")):
            with self.subTest(failure=type(failure).__name__), \
                    mock.patch.object(custody.projects, "managed_place", side_effect=failure):
                engaged = custody.on_owner_engage(self.state, T_DEL, CHAT, "owner_takeover", env=self.env, now=T0)
                self.assertFalse(engaged)
        with mock.patch.object(custody.desk_state, "set_custody", side_effect=client.Refused("conflict", "x", {})):
            self.assertFalse(custody.on_owner_engage(self.state, T_DEL, CHAT, "owner_takeover", env=self.env, now=T0))
        self.assertEqual(desk_state.effective_custody(self.state, T_DEL), desk_state.CUSTODY_DELEGATED)

    def test_a_lock_that_cannot_be_made_switches_nothing(self):
        """话题目录写不进、锁建不了：接管不抛错，只说没切成；不是带负责人专项子话题的，交回先拒绝，不去建锁。"""
        with mock.patch.object(custody, "file_lock", side_effect=PermissionError(13, "Permission denied")):
            self.assertFalse(custody.on_owner_engage(self.state, T_DEL, CHAT, "owner_takeover", env=self.env, now=T0))
        self.assertEqual(desk_state.effective_custody(self.state, T_DEL), desk_state.CUSTODY_DELEGATED)
        loose = "e5" * 16
        write_topic(self.state, topic_id=loose, chat_id=CHAT, harness_id="claude", topic_number=105)
        with self.assertRaisesRegex(ValueError, "只有带负责人专项下的子话题"):
            custody.handback_to_lead(self.state, loose, CHAT, env=self.env, now=T0)
        self.assertFalse((self.state / "topics" / loose / ".locks").exists())

    def test_handing_back_again_with_no_new_note_changes_nothing(self):
        """已经交回负责人托管、又没带新附言，再交回一次：不再写交回回执、不再叫醒负责人，网页说本来就交回了。"""
        custody.handback_to_lead(self.state, T_OWN, CHAT, note="交给你", env=self.env, now=T0)
        _, summary = custody.handback_to_lead(self.state, T_OWN, CHAT, env=self.env, now=T0 + 1)
        self.assertEqual(summary, "")
        self.web.op("topic_custody", 1, "op-hb-again", T_OWN, custody=desk_state.CUSTODY_DELEGATED)
        self.sync.inbox_once()
        self.assertEqual(self.web.acks[-1]["state"], "done", self.web.acks[-1])
        self.assertIn("本来就", self.web.acks[-1]["message"])
        receipts = [it for it in project_lead.inbox_items(self.state, PID) if it.get("kind") == custody.RECEIPT_HANDBACK]
        self.assertEqual(len(receipts), 1)
        self.assertEqual(len(self._handback_wakes()), 1)

    def _owner_stopped(self, topic_id: str, job_id: int, by: str, at: float) -> None:
        """话题的第 ``job_id`` 轮在 ``at`` 被 ``by``（任务卡、网页、对管家说停……）停下。"""
        write_job(self.state, f"k-stop-{job_id}", topic_id=topic_id, chat_id=CHAT, job_id=job_id, status="cancelled",
                  model="opus", cancel_requested_by=by, timings={"backend_started": at - 30},
                  cancel_requested_at=time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(at)))

    def _lead_held(self, topic_id: str) -> str:
        """负责人醒来的一轮（用户不在场）给 ``topic_id`` 派活时，因用户停过它而拦下的理由；'' 是不拦。"""
        request = butler_requests.Request("req-held", "project_topic_send", {"thread": topic_id}, "k-lead", T0)
        return project_tools.owner_held(self.env, request, projects.read_record(self.state, PID), topic_id, CHAT)[0]

    def test_a_lead_may_send_again_once_the_owner_handed_back_what_he_stopped(self):
        """用户亲手停了子话题的任务，负责人从此不往里派活；用户后来又亲手交回负责人托管（晚于那次停止）：负责人能接着派活。
        交回之后用户又亲手停了（任务卡、网页、对管家说停），照旧拦着。"""
        self._owner_stopped(T_OWN, 50, "card", T0 - 100)
        self.assertIn("T102", self._lead_held(T_OWN))
        custody.handback_to_lead(self.state, T_OWN, CHAT, env=self.env, now=T0)
        self.assertEqual(self._lead_held(T_OWN), "")
        for job_id, by in ((51, "card"), (52, "web"), (53, "word")):
            self._owner_stopped(T_OWN, job_id, by, T0 + job_id)
            self.assertIn("T102", self._lead_held(T_OWN), by)

    def test_a_handback_with_words_to_a_topic_still_with_the_lead_counts_from_now(self):
        """话题还挂在负责人名下（比如上次停任务时接管没切成），用户停了它的任务、又带附言交回：交回时间按这次算，负责人能接着派活。"""
        self._owner_stopped(T_DEL, 54, "card", T0 - 100)
        self.assertIn("T101", self._lead_held(T_DEL))
        custody.handback_to_lead(self.state, T_DEL, CHAT, note="接着交给你", env=self.env, now=T0)
        self.assertAlmostEqual(desk_state.read_entry(self.state, T_DEL).custody_at, T0, places=2)
        self.assertEqual(self._lead_held(T_DEL), "")

    def test_a_card_held_again_while_it_was_going_out_leaves_its_task_as_it_was(self):
        """接管放锁后正在发卡时用户又交回（问题卡回到负责人手上）、卡没发出去：任务照旧等着回答，不记成问题卡没送到、不打成失败
        （延迟发的检查点问题卡和任务进程里的实时问题卡都一样）。"""
        later = self._write_held_question("tokheldcp71", T_DEL, job_id=71, job_key="k-71")
        update_question(later, lambda row: {**row, "body_delivery_required": True})  # Sent after its turn's reply.
        write_job(self.state, "k-71", topic_id=T_DEL, chat_id=CHAT, job_id=71, status="waiting_user", model="opus",
                  execution_status="waiting_user", checkpoint_question_deferred=True, question_delivery_ok=True)
        live = self._live_question("tokheldlv72", T_DEL, "k-72", 72)
        write_job(self.state, "k-72", topic_id=T_DEL, chat_id=CHAT, job_id=72, status="running", model="opus",
                  question_delivery_ok=True)
        handed = []

        def show(env, record):
            if not handed:
                handed.append(custody.handback_to_lead(self.state, T_DEL, CHAT, note="还是交给你", env=self.env, now=T0 + 1))
            return False

        with mock.patch.object(triage_flow, "show", side_effect=show):
            custody.on_owner_engage(self.state, T_DEL, CHAT, "owner_takeover", env=self.env, now=T0)
        self.assertEqual(len(handed), 1)
        for path, key, status in ((later, "k-71", "waiting_user"), (live, "k-72", "running")):
            job = find_job_record(self.state, key)
            self.assertEqual((job["status"], job.get("question_delivery_ok")), (status, True), key)
            self.assertTrue(triage.held(json.loads(path.read_text(encoding="utf-8"))), key)

    def test_a_shown_card_held_again_is_not_repainted_for_the_owner(self):
        """问题卡发过（有消息和卡片），接管放锁后、重画前又被交回：不重画给用户，也不标成已展示。"""
        qpath = self._write_held_question("tokheldrp73", T_DEL, job_id=73, job_key="k-73")
        update_question(qpath, lambda row: {**row, "question_message_id": "om_q73", "card_id": "card_q73"})
        before = json.loads(qpath.read_text(encoding="utf-8"))
        seen = {**before, "triage": {**before["triage"], "state": triage.ESCALATED}}  # What the takeover handed on.
        painted = []
        display = SimpleNamespace(commit_display=mock.Mock(), paint_task_card=mock.Mock(), paint_mirror=mock.Mock(),
                                  mirror=mock.Mock())
        page = SimpleNamespace(questions=SimpleNamespace(display=display, paint_standalone_question=lambda ctx, rec: painted.append(rec)))
        env = SimpleNamespace(state_dir=self.state, runtime=SimpleNamespace(log=lambda _m: None),
                              topics=SimpleNamespace(target=lambda s, t, c: (page, Ctx(topic_id=t, state_dir=s), {})))
        self.assertFalse(triage_flow.show(env, seen))
        self.assertEqual(painted, [])
        display.commit_display.assert_not_called()
        self.assertTrue(json.loads(qpath.read_text(encoding="utf-8"))["display_pending"])

    def test_a_task_runner_shows_no_live_card_held_for_the_lead(self):
        """任务进程收到发实时问题卡的请求时，这张卡已经又交回负责人手上：不发给用户、不标成已展示，也不说发出去了。"""
        qpath = self._live_question("tokheldlv74", T_DEL, "k-74", 74)
        record = json.loads(qpath.read_text(encoding="utf-8"))
        proof = {"version": 1, "backend": "claude", "run_id": "run-74", "generation": 1, "session_id": "sid-74",
                 "request_id": "req-74", "request_session_id": "sid-74", "message_id": "k-74", "call_id": "c-74",
                 "questions_sha256": hashlib.sha256(json.dumps(record["questions"], ensure_ascii=False,
                                                               sort_keys=True).encode()).hexdigest()}
        update_question(qpath, lambda row: {**row, "request_id": "req-74", "backend_session_id": "sid-74",
                                            "live_question_proof": proof})
        job = running_job("k-74", 74)
        job.bridge_run_id = "run-74"
        job.backend_control = SimpleNamespace(control_lock=threading.Lock(), native_blocking_questions=True,
                                              verify_question_request=lambda given: given == proof)
        published = []
        runtime = SimpleNamespace(in_runner=True, log=lambda _m: None, access=SimpleNamespace(is_owner=lambda _u: True),
                                  jobs=SimpleNamespace(by_id={74: job}, live_job=lambda *_a: job))
        display = SimpleNamespace(commit_display=mock.Mock(), paint_task_card=mock.Mock(), mirror=mock.Mock(),
                                  shown_on_page=mock.Mock(return_value=True))
        questions = SimpleNamespace(runtime=runtime, display=display,
                                    publish_question_card=lambda ctx, rec, visible=None: published.append(rec) or True)
        native = NativeQuestions(SimpleNamespace(spec=SimpleNamespace(name="claude")), runtime=runtime,
                                 cards=SimpleNamespace(), questions=questions)
        questions.retry_live_questions = native.retry_live
        ctx = Ctx(topic_id=T_DEL, state_dir=self.state)
        with mock.patch("covey.app.questions.native_questions.topic_feishu_deliverable", return_value=True):
            shown = triage_flow.show_here(questions, ctx, job, json.loads(qpath.read_text(encoding="utf-8")), lambda: "")
        self.assertFalse(shown)
        self.assertEqual(published, [])
        display.commit_display.assert_not_called()
        display.mirror.assert_not_called()
        self.assertTrue(json.loads(qpath.read_text(encoding="utf-8"))["display_pending"])

    def test_triage_default_on_and_hard_gates(self):
        # Zero COVEY_PROJECT_TRIAGE env var needed: enabled whenever COVEY_PROJECTS=1.
        self.assertNotIn("COVEY_PROJECT_TRIAGE", os.environ)
        self.assertTrue(triage.enabled())
        self.assertEqual(triage.DEADLINE, 120)

        def qrec(q: dict) -> dict:
            return {"status": "pending", "blocking": True, "body_delivery_required": True, "questions": [q]}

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

    def test_non_owner_stop_action_and_non_live_native_question_regression(self):
        from covey.app.clicks import task_controls
        from covey.app.questions import native_questions
        from covey.core.jobs import JOB_STOP_ACTION_KIND

        tc = object.__new__(task_controls.TaskControls)
        live_job = SimpleNamespace(chat_id=CHAT, topic_id=T_DEL, detached_run_dir=None)
        tc.runtime = SimpleNamespace(
            in_runner=False,
            access=SimpleNamespace(is_owner=lambda u: u == "ou_owner"),
            jobs=SimpleNamespace(find=lambda jid, mid="": live_job if int(jid) == 1 else None),
            log=lambda _: None,
        )
        tc.cancel_reply_job_from_card = lambda *a, **kw: True
        ctx = SimpleNamespace(state_dir=self.state, topic_id=T_DEL)
        for by_val in ("lead", "guard", "project", "recall", "recalled"):
            tc.stop_action(ctx, {"chat_id": CHAT, "message_id": "m1", "operator_id": "ou_owner", "event_id": f"e-{by_val}",
                                 "action_value": {"kind": JOB_STOP_ACTION_KIND, "job_id": "1", "message_id": "m1", "by": by_val}})
        # Stale/ended job stop click must NOT switch custody either.
        tc.stop_action(ctx, {"chat_id": CHAT, "message_id": "m1", "operator_id": "ou_owner", "event_id": "e-stale",
                             "action_value": {"kind": JOB_STOP_ACTION_KIND, "job_id": "999", "message_id": "m1", "by": "card"}})
        self.assertEqual(desk_state.effective_custody(self.state, T_DEL), desk_state.CUSTODY_DELEGATED)
        tc.stop_action(ctx, {"chat_id": CHAT, "message_id": "m2", "operator_id": "ou_owner", "event_id": "e-card",
                             "action_value": {"kind": JOB_STOP_ACTION_KIND, "job_id": "1", "message_id": "m1", "by": "card"}})
        self.assertEqual(desk_state.effective_custody(self.state, T_DEL), desk_state.CUSTODY_OWNER)

        # Non-live native blocking question is never held into triage, and stranded() catches display_pending escalations.
        esc_rec = {"token": "q-nl", "topic_id": T_DEL, "chat_id": CHAT, "job_id": 1, "job_key": "m1:1",
                   "status": "pending", "blocking": True, "display_pending": True,
                   "questions": [{"id": "q0", "question": "配色？", "options": [{"label": "蓝"}, {"label": "绿"}]}],
                   "triage": {"state": triage.ESCALATED, "at": T0, "by": "timeout", "project": PID}}
        self.assertTrue(triage_flow.stranded(esc_rec))
        nq = object.__new__(native_questions.NativeQuestions)
        held_calls, pub_calls = [], []
        nq.hold = lambda *a, **kw: held_calls.append(True)
        nq.runtime = SimpleNamespace(access=SimpleNamespace(feishu_deliverable=lambda c: True))
        nq.cards = SimpleNamespace(close_streaming_reply=lambda *a: None, set_task_element=lambda *a: False)
        nq.questions = SimpleNamespace(
            triage=SimpleNamespace(route=lambda *a: triage_flow.LEAD),
            publish_question_card=lambda *a, **kw: (pub_calls.append(True), True)[1],
            display=SimpleNamespace(shown_on_page=lambda *a: True),
        )
        cp = self.state / "cp-nl.json"
        write_json(cp, {})
        job = SimpleNamespace(checkpoint_path=str(cp), chat_id=CHAT, topic_id=T_DEL, progress=None)
        nq.show(ctx, job, None, self.state / "q-nl.json", {**esc_rec, "triage": {}}, False, False)
        self.assertFalse(held_calls)
        self.assertTrue(pub_calls)

    def test_a_say_whose_file_cannot_be_had_leaves_the_topic_with_its_lead(self):
        """用户在负责人管着的话题里发一张取不到的图：这句话没发出去，话题、扣着的问题卡、交回回执都照旧，不能话没说成却被永久接管。"""
        gone = [{"id": "d" * 32, "name": "过期.png", "mime": "image/png", "size": 3}]
        custody.handback_to_lead(self.state, T_OWN, CHAT, note="接着改", env=self.env, now=T0)
        self.assertEqual(len(self._handback_wakes()), 1)
        held = self._write_held_question("tokgone1", T_DEL)
        before = held.read_text(encoding="utf-8")
        with mock.patch.object(triage_flow, "owner_took", return_value=[]) as took, mock.patch.object(triage_flow, "owner_spoke"):
            self.web.op("say", 1, "op-gone-held", T_DEL, text="看这张", files=gone)
            self.web.op("say", 2, "op-gone-back", T_OWN, text="看这张", files=gone)
            self.sync.inbox_once()
        self.assertEqual({(ack["state"], ack["message"]) for ack in self.web.acks}, {("failed", "附件 过期.png 取不到：已过期或没传完")})
        took.assert_not_called()
        for topic in (T_DEL, T_OWN):
            self.assertEqual(desk_state.effective_custody(self.state, topic), desk_state.CUSTODY_DELEGATED)
        self.assertEqual(held.read_text(encoding="utf-8"), before)
        self.assertEqual(len(self._handback_wakes()), 1)
        self.assertEqual([it for it in project_lead.inbox_items(self.state, PID) if it.get("kind") == custody.RECEIPT_TAKEN_OVER], [])

    def test_a_turn_that_ends_while_the_file_comes_is_taken_over_only_with_a_turn_of_the_owners(self):
        """取附件时目标那一轮结束了：话能另开一轮才转给用户；另开也被拒（模型用不了），就什么都不改、照实说没发出。"""
        picture = [{"id": "c" * 32, "name": "图.png", "mime": "image/png", "size": 3}]
        self.web.uploads["c" * 32] = ({"name": "图.png", "mime": "image/png", "size": 3, "done": True}, [b"png"])
        fetch, refusal = self.sync.ops.fetch, ["这个模型现在不能用"]
        job = running_job("k-run", 12)
        job.execution_started = True

        def ends(method, path, body=None):
            job.answer_finalized = True
            self.jobs[T_DEL] = []
            return fetch(method, path, body)
        self.sync.ops.fetch = ends
        self.app.steering.steer_stage = job_stage
        self.app.submission.precheck = lambda *args, **kwargs: refusal[0]
        for op_id, state, message, whose in (
                ("op-refused", "failed", "这个模型现在不能用", desk_state.CUSTODY_DELEGATED),
                ("op-new-turn", "done", "上一轮已结束，已为你开启新一轮", desk_state.CUSTODY_OWNER)):
            with self.subTest(op_id), mock.patch.object(triage_flow, "owner_spoke"):
                job.answer_finalized = False
                self.jobs[T_DEL] = [job]
                self.web.op("say", len(self.web.outbox) + 1, op_id, T_DEL, text="看图", files=picture, target_job_id="12")
                self.sync.inbox_once()
                self.assertEqual((self.web.acks[-1]["state"], self.web.acks[-1]["message"]), (state, message))
                self.assertEqual(desk_state.effective_custody(self.state, T_DEL), whose)
            refusal[0] = ""
        self.assertEqual(self.app.steered, [])
        self.assertEqual([each[1] for each in self.app.queued], ["web-op-new-turn"])

    def _said_to_lead(self) -> list:
        return [it for it in project_lead.inbox_items(self.state, PID) if it.get("kind") in ("owner_said", custody.RECEIPT_TAKEN_OVER)]

    def _say_while_running(self, op_id: str, deliver, **fields) -> dict:
        """用户往 ``T_DEL`` 正在跑的一轮里说一句，那一轮这样收它（``deliver``）；页面收到的回执。"""
        job = running_job("k-run", 12)
        job.execution_started = True
        self.jobs[T_DEL] = [job]
        self.app.steering.steer_stage = job_stage
        self.app.steering.deliver_steer = lambda where, live, *args, **kwargs: deliver(live)
        self.app.steering.watch_steer = lambda *args: None
        with mock.patch.object(triage_flow, "owner_spoke"):
            self.web.op("say", len(self.web.outbox) + 1, op_id, T_DEL, text="接着改", **fields)
            self.sync.inbox_once()
        return self.web.acks[-1]

    def test_words_the_turn_and_then_the_queue_refuse_leave_the_topic_with_its_lead(self):
        """补充被那一轮拒收，改成另开一轮又被拒（模型用不了，或正好排不上）：页面说没发出去，话题就还是负责人的，负责人也没收到“用户说了”。"""
        def refuses(live):
            live.answer_finalized = True
            raise SteerRefused("当前任务已结束")
        for op_id, stand_in, why in (
                ("op-no-model", ("precheck", lambda *args, **kwargs: "这个模型现在不能用"), "这个模型现在不能用"),
                ("op-no-queue", ("enqueue_chat_job", lambda *args, **kwargs: None), "话题现在排不上这一轮，话已记进历史但没有开始")):
            for target in ({}, {"target_job_id": "12"}):
                with self.subTest(op_id, **target), mock.patch.object(self.app.submission, *stand_in):
                    ack = self._say_while_running(op_id + str(len(target)), refuses, **target)
                    self.assertEqual((ack["state"], ack["message"]), ("failed", why))
                    self.assertEqual(desk_state.effective_custody(self.state, T_DEL), desk_state.CUSTODY_DELEGATED)
                    self.assertEqual(self._said_to_lead(), [])

    def test_the_topic_becomes_the_owners_once_after_his_words_went(self):
        """话进了那一轮、可能进了、或另开了一轮，话题才转给用户，只转一次；先接管、再告诉负责人他说了什么。"""
        def unsure(live):
            raise SteerUncertain("暂未确认送达")

        def refuses(live):
            raise SteerRefused("当前任务已结束")
        for op_id, deliver in (("op-in", lambda live: {"status": "sent"}), ("op-unsure", unsure), ("op-queued", refuses)):
            with self.subTest(op_id):
                desk_state.set_custody(self.state, T_DEL, desk_state.CUSTODY_DELEGATED, by="lead_open")
                steps, real = [], custody.on_owner_engage

                def engage(*args, steps=steps, real=real, **kwargs):
                    steps.append("engaged")
                    return real(*args, **kwargs)

                def went(live, steps=steps, deliver=deliver):
                    steps.append("sent " + desk_state.effective_custody(self.state, T_DEL))
                    return deliver(live)
                with mock.patch.object(custody, "on_owner_engage", engage):
                    self.assertEqual(self._say_while_running(op_id, went)["state"], "done")
                self.assertEqual(steps, ["sent " + desk_state.CUSTODY_DELEGATED, "engaged"])
                self.assertEqual(desk_state.effective_custody(self.state, T_DEL), desk_state.CUSTODY_OWNER)
                self.assertEqual([it["kind"] for it in self._said_to_lead()][-2:], [custody.RECEIPT_TAKEN_OVER, "owner_said"])

    def test_words_that_went_are_never_said_to_have_failed_for_what_follows(self):
        """话已经送进去了，接着转给用户时磁盘出错：只记日志。说成“没发出”，用户会再发一遍，同一句话进两次。"""
        with mock.patch.object(custody, "on_owner_engage", side_effect=OSError("disk")):
            ack = self._say_while_running("op-went", lambda live: {"status": "sent"})
        self.assertEqual((ack["state"], ack["message"]), ("done", "已作为补充交给在做的任务 #12"))
        self.assertTrue(any("web say sent, its project not told op=op-went: OSError" in line for line in self.logs), self.logs)

    def test_a_held_question_its_lead_answers_while_the_file_comes(self):
        """用户带图说话时负责人手上扣着一张卡，取图那几秒里负责人答完了：不再提前接管，照平常一句话走，发得出去才转给用户。"""
        picture = [{"id": "e" * 32, "name": "图.png", "mime": "image/png", "size": 3}]
        self.web.uploads["e" * 32] = ({"name": "图.png", "mime": "image/png", "size": 3, "done": True}, [b"png"])
        fetch, meanwhile = self.sync.ops.fetch, []
        self.sync.ops.fetch = lambda method, path, body=None: (meanwhile[0](), fetch(method, path, body))[1]

        def answered(path):
            write_json(path, {**json.loads(path.read_text(encoding="utf-8")), "status": "answered"})

        def answering(path):
            row = json.loads(path.read_text(encoding="utf-8"))
            write_json(path, {**row, "triage": {**row["triage"], "answering": time.time()}})
        lead_answers = "负责人正在提交这个问题的回答，这条消息未发送；请稍候查看结果后再继续"
        for op_id, does, refusal, state, message, whose in (
                ("op-held-refused", answered, "这个模型现在不能用", "failed", "这个模型现在不能用", desk_state.CUSTODY_DELEGATED),
                ("op-held-answering", answering, "", "failed", lead_answers, desk_state.CUSTODY_DELEGATED),
                ("op-held-went", answered, "", "done", None, desk_state.CUSTODY_OWNER)):
            with self.subTest(op_id), mock.patch.object(self.app.submission, "precheck", lambda *args, refusal=refusal, **kwargs: refusal), \
                    mock.patch.object(triage_flow, "owner_spoke"), mock.patch.object(triage_flow, "show", return_value=True):
                held = self._write_held_question("tok" + op_id.replace("-", ""), T_DEL)
                meanwhile[:] = [lambda does=does, held=held: does(held)]
                self.web.op("say", len(self.web.outbox) + 1, op_id, T_DEL, text="看图", files=picture)
                self.sync.inbox_once()
                ack = self.web.acks[-1]
                self.assertEqual(ack["state"], state, ack)
                if message:
                    self.assertEqual(ack["message"], message)
                self.assertEqual(desk_state.effective_custody(self.state, T_DEL), whose)
                self.assertEqual(self._said_to_lead() == [], state == "failed")
                answered(held)
        self.assertEqual([each[1] for each in self.app.queued], ["web-op-held-went"])

    def test_web_say_with_hidden_held_question_holds_note_instead_of_blind_answering(self):
        tok = "q-held-blind-reg"
        qpath = self.state / "questions" / f"{tok}.json"
        write_json(qpath, {
            "token": tok, "topic_id": T_DEL, "chat_id": CHAT, "job_id": 11, "job_key": "k-del-11",
            "status": "pending", "blocking": True, "display_pending": True,
            "questions": [{"id": "q0", "question": "选 A 还是 B？", "options": [{"label": "A"}, {"label": "B"}]}],
            "triage": {"state": triage.HELD, "at": T0 - 10, "deadline": T0 + 110, "project": PID, "receipt": False},
        })
        held_notes, blind_calls = [], []
        self.app.questions.hold_note = lambda where, chat, text, mid, rows, attachments="", spoken=(): held_notes.append(text)

        def fake_show(env, rec):
            cur = json.loads(qpath.read_text(encoding="utf-8"))
            cur["display_pending"] = False
            cur["question_message_id"] = "om_q_shown"
            write_json(qpath, cur)
            return True

        with mock.patch.object(triage_flow, "show", fake_show), \
                mock.patch.object(self.sync.ops, "answer_with_words", side_effect=lambda *a, **kw: blind_calls.append(a)):
            self.web.op("say", 1, "op-blind", T_DEL, text="进展怎么样了？")
            self.sync.inbox_once()
        self.assertEqual(self.web.acks[-1]["state"], "done")
        self.assertEqual(blind_calls, [])
        self.assertEqual(held_notes, ["进展怎么样了？"])
        self.assertEqual(desk_state.effective_custody(self.state, T_DEL), desk_state.CUSTODY_OWNER)

    def test_triage_hard_gate_bypasses_handback_quiet_revisit_and_escalate_limits(self):
        from covey.app.panels import revisits as revisits_panel
        from covey.core import revisits, topic_seen

        # All 7 adversarial hard-gate bypass payloads must return holdable=False.
        def _holdable(extra: dict) -> bool:
            return bool(triage_flow.holdable({
                "status": "pending", "blocking": True, "body_delivery_required": True, "kind": "decision", **extra,
            }))

        for payload in (
            {"questions": [{"id": "q0", "question": "格式？", "options": [{"label": "A"}, {"label": "B"}],
                            "decision_pack": {"background": "需输入密钥和登录验证码"}}]},
            {"questions": [{"id": "q0", "question": "方式？", "options": [{"label": "A"}, {"label": "B"}],
                            "decision_pack": {"background": "自动执行 git push 合入主干"}}]},
            {"questions": [{"id": "q0", "question": "配色", "options": [{"label": "蓝"}, {"label": "绿"}]}],
             "extra_questions": [{"id": "q1", "question": "确认部署上线？", "options": [{"label": "是"}, {"label": "否"}]}]},
            {"deploy": True, "questions": [{"id": "q0", "question": "配色", "options": [{"label": "蓝"}, {"label": "绿"}]}]},
            {"questions": [{"id": "q0", "question": "选", "multiSelect": True, "options": [{"label": "A"}, {"label": "B"}]}]},
            {"questions": [{"id": "q0", "question": "选", "allow_other": True, "options": [{"label": "A"}, {"label": "B"}]}]},
            {"questions": [{"id": "q0", "question": "选", "options": [{"label": ""}, {"label": "B"}]}]},
        ):
            self.assertFalse(_holdable(payload), payload)

        # handback re-holds shown low-risk choice and blocks display_pending high-risk question.
        q_low = self.state / "questions" / "q-low-hb.json"
        write_json(q_low, {"token": "q-low-hb", "topic_id": T_OWN, "chat_id": CHAT, "job_id": 21, "job_key": "k-own-21",
                           "status": "pending", "blocking": True, "body_delivery_required": True,
                           "display_pending": False, "question_message_id": "om_l1",
                           "questions": [{"id": "q0", "question": "选蓝或绿？", "options": [{"label": "蓝"}, {"label": "绿"}]}]})
        custody.handback_to_lead(self.state, T_OWN, CHAT, note="你来答", env=self.env, now=T0)
        self.assertEqual(len(triage_flow.held_questions(self.state, {T_OWN})), 1)
        desk_state.set_custody(self.state, T_OWN, desk_state.CUSTODY_OWNER, by="owner_takeover", now=T0 + 1)
        q_low.unlink()
        write_json(self.state / "questions" / "q-hi-hb.json",
                   {"token": "q-hi-hb", "topic_id": T_OWN, "chat_id": CHAT, "job_id": 22, "job_key": "k-own-22",
                    "status": "pending", "blocking": True, "display_pending": True,
                    "questions": [{"id": "q0", "kind": "deploy", "question": "部署？", "options": [{"label": "是"}, {"label": "否"}]}]})
        with self.assertRaises(ValueError):
            custody.handback_to_lead(self.state, T_OWN, CHAT, env=self.env, now=T0 + 2)

        # lead_available fails closed on limit_wait exception and rejects waiting_user.
        proj_rec = projects.read_record(self.state, PID)
        with mock.patch("covey.app.project.project_loop.limit_wait", side_effect=RuntimeError("boom")):
            self.assertFalse(project_loop.lead_available(self.state, proj_rec, now=T0))
        write_job(self.state, "k-lead-wu", topic_id=LEAD, chat_id=CHAT, job_id=61, status="waiting_user", model="opus")
        self.assertFalse(project_loop.lead_available(self.state, proj_rec, now=T0))

        # Quiet unchanged revisit neither reopens a manually closed topic nor swallows mark_unseen.
        t_q1, t_q2 = "f1" * 16, "f2" * 16
        for tid in (t_q1, t_q2):
            write_topic(self.state, topic_id=tid, chat_id=CHAT, harness_id="claude")
            write_job(self.state, f"k-{tid[:4]}-1", topic_id=tid, chat_id=CHAT, job_id=1, status="done",
                      timings={"execution_finished": T0 - 300})
        topic_seen.record_reads(self.state, {t_q1: T0 - 200}, now=T0 - 200)
        desk_state.mark_unseen(self.state, t_q1, seen_now=T0 - 200, now=T0 - 100)
        desk_state.set_desk(self.state, t_q2, desk_state.STATE_CLOSED, now=T0 - 100)
        for tid, mid in ((t_q1, "revisit-m1"), (t_q2, "revisit-m2")):
            revisits.change(self.state, tid, lambda _, t=tid, m=mid: {
                "topic_id": t, "chat_id": CHAT, "state": revisits.PENDING, "message": m,
                "round": 1, "set_at": T0 - 250, "due_at": T0 - 20, "minutes": 10, "look": "看下",
            })
            cp = self.state / f"cp-{mid}.json"
            write_json(cp, {"revisit": {"minutes": 10, "look": "继续"}, "unchanged": True})
            rec = write_job(self.state, mid, topic_id=tid, chat_id=CHAT, job_id=2, message_id=mid, status="done",
                            checkpoint_path=str(cp), timings={"execution_finished": T0 - 10},
                            source={"kind": turn_source.BRIDGE_WAKE})
            revisits_panel.settle(lambda _: None, self.state, rec, now=T0)
        self.assertTrue(desk_state.is_manual_unseen(t_q1, topic_seen.read_seen(self.state), desk_state.read_entry(self.state, t_q1)))
        self.assertEqual(desk_state.read_entry(self.state, t_q2).desk_state, desk_state.STATE_CLOSED)

        # project_escalate preserves extended 200/500/160/200 caps.
        q_esc = self.state / "questions" / "q-esc-cap.json"
        write_json(q_esc, {"token": "q-esc-cap", "topic_id": T_DEL, "chat_id": CHAT, "job_id": 12, "job_key": "k-del-12",
                           "status": "pending", "blocking": True, "display_pending": True,
                           "questions": [{"id": "q0", "question": "选？", "options": [{"label": "A"}, {"label": "B"}]}],
                           "triage": {"state": triage.HELD, "at": T0, "deadline": T0 + 120, "project": PID, "receipt": False}})
        req_esc = SimpleNamespace(job_key="lead:1", args={"thread": T_DEL, "why": "理" * 180, "context": "背" * 400,
                                                          "recommend": "推" * 140, "if_not": "代" * 180})
        with mock.patch.object(project_tools, "lead", return_value=(PID, proj_rec)), \
                mock.patch.object(project_tools, "held_topic", return_value=(SimpleNamespace(), SimpleNamespace(topic_id=T_DEL), CHAT)), \
                mock.patch.object(triage_flow, "show", return_value=True):
            project_tools.project_escalate(self.env, req_esc)
        tr_saved = json.loads(q_esc.read_text(encoding="utf-8"))["triage"]
        self.assertEqual(
            {k: len(str(tr_saved.get(k) or "")) for k in ("why", "context", "recommend", "if_not")},
            {"why": 180, "context": 400, "recommend": 140, "if_not": 180},
        )
        from covey.cards import question_cards
        notes_blob = json.dumps(question_cards.lead_notes(json.loads(q_esc.read_text(encoding="utf-8"))), ensure_ascii=False)
        self.assertIn("背" * 350, notes_blob)
        self.assertIn("推" * 130, notes_blob)
        self.assertIn("代" * 170, notes_blob)

    def test_questions_check_not_pending_and_butler_qa_rollback(self):
        import time
        from covey.app.answers import AnswerBy
        from covey.app.butler import butler_tools
        from covey.app.questions.questions import Questions

        q_inst = Questions.__new__(Questions)
        q_inst.answering = set()
        q_inst.runtime = SimpleNamespace(jobs=SimpleNamespace(live_job=lambda *_a: None))
        ctx = SimpleNamespace(topic_id=T_DEL, chat_id=CHAT, state_dir=self.state)
        held_rec = {
            "token": "tok-cnp", "topic_id": T_DEL, "chat_id": CHAT, "status": "pending",
            "blocking": True, "display_pending": False, "question_message_id": "om_cnp",
            "questions": [{"id": "0", "question": "A或B", "options": [{"label": "A"}, {"label": "B"}]}],
            "triage": {"state": triage.HELD, "project": PID, "at": T0, "deadline": T0 + 120, "answering": time.time()},
        }
        with self.assertRaises(ValueError):
            q_inst._check_not_pending(ctx, CHAT, held_rec, "tok-cnp")
        q_inst._check_not_pending(ctx, CHAT, held_rec, "tok-cnp", by=AnswerBy(party=turn_source.PARTY_LEAD, channel="tool"))

        from covey.app.answers import AnswerIncomplete

        qpath = self.state / "questions" / "tok-qa-rb.json"
        write_json(qpath, {
            **held_rec, "token": "tok-qa-rb", "display_pending": True, "body_delivery_required": True,
            "triage": {"state": triage.HELD, "project": PID, "at": T0, "deadline": T0 + 120},
        })
        write_job(self.state, "om_qa_owner:1", topic_id=LEAD, chat_id=CHAT, job_id=1, status="running",
                  message_id="om_qa_owner", user_text="帮我选A")
        submit_mock = mock.Mock(side_effect=[AnswerIncomplete("选项不完整"), RuntimeError("submit boom")])
        fake_app = SimpleNamespace(questions=SimpleNamespace(
            pending_questions=lambda _ctx, _chat, include_held=False: [json.loads(qpath.read_text(encoding="utf-8"))],
            submit_answer=submit_mock,
        ))
        env_qa = SimpleNamespace(
            state_dir=self.state, chat=lambda: CHAT,
            topics=SimpleNamespace(target=lambda _s, _t, _c: (fake_app, ctx, {})),
        )
        with mock.patch("covey.app.butler.butler_tools.butler_topics.lead_of", return_value=(PID, {})):
            resp = butler_tools.question_answer(
                env_qa,
                SimpleNamespace(id="qa-1", args={"topic": T_DEL, "token": "tok-qa-rb", "answers": {"0": "A"}},
                                job_key="om_qa_owner:1"),
            )
            self.assertFalse(resp["ok"])
            self.assertEqual(submit_mock.call_count, 1)
            restored = json.loads(qpath.read_text(encoding="utf-8"))
            self.assertTrue(restored.get("display_pending"))
            self.assertTrue(triage.held(restored))
            with self.assertRaises(RuntimeError):
                butler_tools.question_answer(
                    env_qa,
                    SimpleNamespace(id="qa-2", args={"topic": T_DEL, "token": "tok-qa-rb", "answers": {"0": "A"}},
                                    job_key="om_qa_owner:1"),
                )
        self.assertEqual(submit_mock.call_count, 2)
        restored2 = json.loads(qpath.read_text(encoding="utf-8"))
        self.assertTrue(restored2.get("display_pending"))
        self.assertTrue(triage.held(restored2))
        # Rollback I/O failure must not mask the original AnswerIncomplete error.
        submit_rb_err = mock.Mock(side_effect=AnswerIncomplete("缺选项"))
        fake_app_rb = SimpleNamespace(questions=SimpleNamespace(
            pending_questions=lambda _ctx, _chat, include_held=False: [json.loads(qpath.read_text(encoding="utf-8"))],
            submit_answer=submit_rb_err,
        ))
        env_rb = SimpleNamespace(
            state_dir=self.state, chat=lambda: CHAT,
            topics=SimpleNamespace(target=lambda _s, _t, _c: (fake_app_rb, ctx, {})),
        )
        orig_uq = update_question
        calls_uq = {"n": 0}

        def fail_second_uq(p, fn, *a, **kw):
            calls_uq["n"] += 1
            if calls_uq["n"] >= 2:
                raise OSError("rollback write failed")
            return orig_uq(p, fn, *a, **kw)

        with mock.patch("covey.app.butler.butler_tools.butler_topics.lead_of", return_value=(PID, {})), \
                mock.patch("covey.core.store.update_question", fail_second_uq):
            resp_rb = butler_tools.question_answer(
                env_rb,
                SimpleNamespace(id="qa-3", args={"topic": T_DEL, "token": "tok-qa-rb", "answers": {"0": "A"}},
                                job_key="om_qa_owner:1"),
            )
        self.assertFalse(resp_rb["ok"])
        self.assertIn("缺选项", resp_rb["text"])
        self.assertEqual(submit_rb_err.call_count, 1)

    def test_web_ops_say_undelivered_and_answering_refusal(self):
        import time
        write_json(self.state / "questions" / "tok-sf.json", {
            "token": "tok-sf", "topic_id": T_DEL, "chat_id": CHAT, "job_id": 81, "job_key": "k-sf",
            "status": "pending", "blocking": True, "display_pending": True, "created_at": T0,
            "questions": [{"id": "0", "question": "选A或B", "options": [{"label": "A"}, {"label": "B"}]}],
            "triage": {"state": triage.HELD, "project": PID, "at": T0, "deadline": T0 + 120},
        })
        with mock.patch.object(triage_flow, "show", return_value=False):
            self.web.op("say", 1, "op-sf-1", T_DEL, text="第一句")
            self.sync.inbox_once()
            self.assertEqual(self.web.acks[-1]["state"], "failed")
            self.web.op("say", 2, "op-sf-2", T_DEL, text="第二句")
            self.sync.inbox_once()
            self.assertEqual(self.web.acks[-1]["state"], "failed")

        (self.state / "questions" / "tok-sf.json").unlink()
        desk_state.set_custody(self.state, T_DEL, desk_state.CUSTODY_DELEGATED, by="lead_open", now=T0 + 5)
        write_json(self.state / "questions" / "tok-ans.json", {
            "token": "tok-ans", "topic_id": T_DEL, "chat_id": CHAT, "job_id": 82, "job_key": "k-ans",
            "status": "pending", "blocking": True, "display_pending": True, "created_at": T0,
            "questions": [{"id": "0", "question": "选A或B", "options": [{"label": "A"}, {"label": "B"}]}],
            "triage": {"state": triage.HELD, "project": PID, "at": T0, "deadline": T0 + 120, "answering": time.time()},
        })
        self.web.op("say", 3, "op-ans-1", T_DEL, text="我要接手")
        self.sync.inbox_once()
        self.assertEqual(self.web.acks[-1]["state"], "failed")
        self.assertEqual(desk_state.effective_custody(self.state, T_DEL), desk_state.CUSTODY_DELEGATED)

    def test_promote_group_migration_handback_rollback_hard_gates_and_passive_movable(self):
        from covey.app.project import projects as app_projects
        from covey.core import night_auto_advance

        gid, new_pid, t_grp = "g1" * 6, "p2" * 6, "c9" * 16
        projects.create(self.state, projects.new_record(chat_id=CHAT, name="日常组", project_id=gid, now=T0 - 100,
                                                        mode=projects.MODE_GROUP))
        write_topic(self.state, topic_id=t_grp, chat_id=CHAT, harness_id="claude",
                    project=projects.project_field(gid, projects.MEMBER))
        projects.add_member(self.state, gid, t_grp)
        new_rec, _ = projects.create(self.state, projects.new_record(
            chat_id=CHAT, name="升格专项", project_id=new_pid, now=T0, mode=projects.MODE_PROJECT,
            origin={"topics": [t_grp], "by": "owner"},
        ))
        mgr = app_projects.Projects(SimpleNamespace(state_dir=self.state, runtime=SimpleNamespace(log=lambda _m: None)))
        self.assertTrue(mgr.step_members(new_rec))
        self.assertIn(t_grp, projects.read_record(self.state, new_pid).get("threads") or [])
        self.assertNotIn(t_grp, projects.read_record(self.state, gid).get("threads") or [])

        # Realistic production non-live native question (omits native_live_question) and night-auto override card
        # (body_delivery_required=False) are both refused by holdable() and handback_to_lead().
        q_nl = self.state / "questions" / "tok-hb-nl.json"
        q_nl_rec = {
            "token": "tok-hb-nl", "topic_id": T_OWN, "chat_id": CHAT, "status": "pending",
            "blocking": True, "display_pending": False, "question_message_id": "om_hbnl",
            "created_at": T0,
            "questions": [{"header": "选", "question": "配色", "options": [{"label": "蓝"}, {"label": "绿"}]}],
        }
        write_json(q_nl, q_nl_rec)
        self.assertFalse(triage_flow.holdable(q_nl_rec))
        self.assertFalse(triage_flow.holdable({**q_nl_rec, "body_delivery_required": False}))
        with self.assertRaises(ValueError):
            custody.handback_to_lead(self.state, T_OWN, CHAT, env=self.env, now=T0)

        t_rb = "c8" * 16
        write_topic(self.state, topic_id=t_rb, chat_id=CHAT, harness_id="claude",
                    project=projects.project_field(PID, projects.MEMBER), origin={"kind": "web"})
        projects.add_member(self.state, PID, t_rb)
        desk_state.set_custody(self.state, t_rb, desk_state.CUSTODY_OWNER, by="owner_takeover", now=T0 - 60)
        desk_state.mark_unseen(self.state, t_rb, T0 - 100, now=T0 - 50)
        q_rb = self.state / "questions" / "tok-hb-rb.json"
        write_json(q_rb, {
            "token": "tok-hb-rb", "topic_id": t_rb, "chat_id": CHAT, "status": "pending",
            "blocking": True, "body_delivery_required": True, "display_pending": False,
            "question_message_id": "om_hbrb", "created_at": T0,
            "questions": [{"header": "选", "question": "A或B", "options": [{"label": "A"}, {"label": "B"}]}],
        })
        with mock.patch("covey.app.project.custody.project_lead.add_receipt", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                custody.handback_to_lead(self.state, t_rb, CHAT, env=self.env, now=T0)
        self.assertNotEqual(triage.state(json.loads(q_rb.read_text(encoding="utf-8"))), triage.HELD)
        self.assertIsNotNone(desk_state.read_entry(self.state, t_rb).unseen_mark)

        # Remaining hard-gate payloads & night_auto_advance (all with night_auto=True, kind="other" to hit real branches).
        for bad_q in (
            {"questions": [{"header": "选", "question": "选一项", "options": [{"label": ["部署上线"]}, {"label": "取消"}]}]},
            {"questions": [{"header": "选", "question": "选一项", "options": [{"label": "A"}, {"label": "B", "description": ["删除数据"]}]}]},
            {"deploy": "prod", "questions": [{"header": "选", "question": "选一项", "options": [{"label": "A"}, {"label": "B"}]}]},
            {"questions": [{"header": "选", "question": "选一项", "grants_approval": "true", "options": [{"label": "A"}, {"label": "B"}]}]},
            {"questions": [{"header": "选", "question": "选一项", "decision_pack": {"cost": "约半天" * 100 + "，随后部署上线"}, "options": [{"label": "A"}, {"label": "B"}]}]},
            {"questions": [{"header": "确认", "question": "继续吗", "options": [{"label": "确认继续（推荐）"}]}]},
            {"questions": [{"header": "选", "question": "选一项", "kind": ["deploy"], "options": [{"label": "A"}, {"label": "B"}]}]},
            {"questions": [{"header": "确认", "question": "是否合入\n主干？", "options": [{"label": "是"}, {"label": "否"}]}]},
        ):
            self.assertFalse(triage_flow.holdable({
                "status": "pending", "blocking": True, "body_delivery_required": True, **bad_q,
            }), bad_q)
        base_auto = {"night_auto": True, "kind": "other", "header": "选", "question": "选一项",
                     "options": [{"label": "A（推荐）"}, {"label": "B"}]}
        self.assertEqual(night_auto_advance.question_refusal({**base_auto, "multi_select": True}), "多选题要用户本人选")
        self.assertEqual(night_auto_advance.question_refusal({**base_auto, "secret": True}), "要密钥")
        self.assertEqual(night_auto_advance.question_refusal({**base_auto, "allow_other": True}), "带自由输入的题要用户本人填")
        self.assertEqual(
            night_auto_advance.question_refusal({**base_auto, "options": [{"label": "继续（推荐）"}]}),
            "单选项或选项格式不支持自动推进",
        )
        self.assertEqual(
            night_auto_advance.refusal({"deploy": "prod", "questions": [base_auto]}),
            "是授权题",
        )
        self.assertEqual(
            night_auto_advance.refusal({
                "questions": [base_auto],
                "extra_questions": [{"question": "是否部署到生产环境？", "options": [{"label": "是"}, {"label": "否"}]}],
            }),
            "附加题涉及需用户本人确认的操作",
        )

        # Passive receipts do not make project movable or prevent resting, and lead_free fails closed.
        write_job(self.state, "k-lead", topic_id=LEAD, chat_id=CHAT, job_id=1, status="done", model="opus")
        proj_rec = projects.read_record(self.state, PID)
        passive = [{"id": "r1", "kind": "custody_taken_over", "passive": True, "at": T0}]
        self.assertFalse(project_loop.movable(self.state, proj_rec, passive))
        self.assertTrue(project_loop.resting(self.state, proj_rec, passive))
        with mock.patch("covey.app.project.project_loop.limit_wait", side_effect=RuntimeError("boom")):
            self.assertFalse(project_loop.lead_free(self.state, proj_rec, now=T0))

    def test_stop_task_runner_ipc_card_routing_e2e(self):
        from covey.app import access as app_access, runner_ipc
        from covey.app.clicks import card_routing, task_controls
        from covey.app.project import project_clicks

        owner_rt = SimpleNamespace(
            state_dir=self.state, owner_open_id="ou_owner", owner_chat_id=CHAT,
            in_runner=True, log=lambda _m: None,
        )
        acc = app_access.Access(owner_rt, SimpleNamespace(allow_team_spaces=False, personal_groups=frozenset()))
        owner_rt.access = acc
        cancelled = []
        live_job = SimpleNamespace(job_id=77, message_id="om_job77", chat_id=CHAT, topic_id=T_DEL)
        owner_rt.jobs = SimpleNamespace(
            find=lambda jid, mid="": live_job if int(jid) == 77 else None,
            by_id={77: live_job},
        )

        tc = object.__new__(task_controls.TaskControls)
        tc.runtime = owner_rt
        tc.cancel_reply_job_from_card = lambda _ctx, action, _chat, _eid, **_kw: (cancelled.append(action.get("by")), True)[1]

        runner_app = SimpleNamespace(
            handle_card_action_event=lambda ev, c, item=None: tc.stop_action(c, ev),
        )
        router = object.__new__(card_routing.CardRouting)
        router.runtime = owner_rt
        router.extension_features = ()
        router.EARLY = ()
        router.PANELS = ()
        router.topics = SimpleNamespace(
            refuse_retired=lambda _c, _e, _t: False,
            route_or_refuse=lambda c, _e: (runner_app, dataclasses.replace(c, topic_id=T_DEL)),
        )
        router.job_route = lambda app, target, _ev, _raw: (app, target)
        router.count_others = lambda *_a: None

        inbox_root = self.state / "runner-test"
        (inbox_root / runner_ipc.INBOX).mkdir(parents=True, exist_ok=True)
        host = SimpleNamespace(
            runtime=SimpleNamespace(access=SimpleNamespace(owner_id=lambda: "ou_owner"), in_runner=False, jobs=owner_rt.jobs, log=lambda _m: None, stops_sent=set()),
            cancel_reply_job_from_card=mock.Mock(side_effect=AssertionError("must forward to runner")),
        )
        ctx = Ctx(topic_id=T_DEL, state_dir=self.state)
        for by_val in ("project", "lead", "guard", "recall", "recalled", "collab"):
            with mock.patch.object(runner_ipc, "runner_for", return_value=inbox_root):
                project_clicks.stop_task(host, ctx, T_DEL, CHAT, live_job, f"ev-{by_val}", by=by_val)
            items = list(runner_ipc.take(inbox_root / runner_ipc.INBOX))
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["event"]["operator_id"], "ou_owner")
            outcome = router._handle_card_action_event(items[0]["event"], ctx)
            self.assertEqual(outcome, "handled", f"by={by_val} refused with {outcome}")
        self.assertEqual(len(cancelled), 6)
        self.assertEqual(cancelled[:4], ["project", "lead", "guard", "recall"])
        self.assertEqual(desk_state.effective_custody(self.state, T_DEL), desk_state.CUSTODY_DELEGATED)

    def test_handback_reheld_feishu_card_reescalate_repaints_in_place_and_idle_rollback(self):
        tok = "a1b2c3d4e5f60708"
        qpath = self.state / "questions" / f"{tok}.json"
        write_json(qpath, {
            "token": tok, "topic_id": T_OWN, "chat_id": CHAT, "job_id": 31, "job_key": "k-own-31",
            "status": "pending", "blocking": True, "body_delivery_required": True, "body_delivery_confirmed": True,
            "display_pending": False, "question_message_id": "om_q_pub", "card_id": "card_q_pub",
            "mirror_message_id": "om_m_pub", "mirror_card_id": "card_m_pub", "mirror_state": "sent",
            "created_at": T0,
            "questions": [{"id": "q0", "question": "选方案A还是B？", "options": [{"label": "A"}, {"label": "B"}]}],
        })
        custody.handback_to_lead(self.state, T_OWN, CHAT, env=self.env, now=T0)
        held_rec = json.loads(qpath.read_text(encoding="utf-8"))
        self.assertTrue(triage.held(held_rec))
        self.assertTrue(held_rec["display_pending"])
        self.assertEqual(held_rec.get("mirror_state"), "sent")

        painted_standalone, painted_mirror, painted_task = [], [], []
        self.app.questions.paint_standalone_question = lambda _c, rec: painted_standalone.append(rec["token"])
        self.app.questions.deliver_checkpoint_questions = mock.Mock(
            side_effect=AssertionError("must repaint existing card via PUT instead of republishing"),
        )

        def _paint_task_and_settle(_c, rec):
            painted_task.append(rec["token"])
            # R4-P1-6: Simulate concurrent answer during paint_task_card; paint_mirror must re-read latest under lock.
            update_question(qpath, lambda r: {**r, "status": "submitting"})
            update_question(qpath, lambda r: {**r, "status": "answered"})

        self.app.questions.display = SimpleNamespace(
            commit_display=lambda _c, p, shown: update_question(p, lambda r: {**r, "display_pending": not shown}),
            paint_task_card=_paint_task_and_settle,
            paint_mirror=lambda _c, rec: painted_mirror.append((rec["token"], rec.get("status"))),
            mirror=mock.Mock(side_effect=AssertionError("must repaint existing mirror via PUT")),
        )
        ok = triage_flow.escalate(self.env, held_rec, "请用户拍板", by="lead")
        self.assertTrue(ok)
        self.assertEqual(painted_standalone, [tok])
        self.assertEqual(painted_mirror, [(tok, "answered")])
        self.assertEqual(painted_task, [tok])
        after_rec = json.loads(qpath.read_text(encoding="utf-8"))
        self.assertFalse(after_rec.get("display_pending"))
        self.assertEqual(triage.state(after_rec), triage.ESCALATED)

        # Rollback of PAUSED/IDLE project restores idle and idle_reopened_at verbatim.
        qpath.unlink()
        desk_state.set_custody(self.state, T_OWN, desk_state.CUSTODY_OWNER, by="owner_takeover", now=T0 + 1)
        projects.update(self.state, PID, lambda r: r.update({
            "state": projects.PAUSED, "state_reason": projects.IDLE,
            "idle": {"at": T0 - 500, "count": 2}, "idle_reopened_at": T0 - 900,
        }))
        with mock.patch("covey.app.project.custody.project_lead.add_receipt", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                custody.handback_to_lead(self.state, T_OWN, CHAT, env=self.env, now=T0 + 2)
        rb_proj = projects.read_record(self.state, PID)
        self.assertEqual(rb_proj.get("state"), projects.PAUSED)
        self.assertEqual(rb_proj.get("state_reason"), projects.IDLE)
        self.assertEqual(rb_proj.get("idle"), {"at": T0 - 500, "count": 2})
        self.assertEqual(rb_proj.get("idle_reopened_at"), T0 - 900)

    def test_set_aside_delegate_refusal_group_toctou_and_revisit_scope(self):
        import time
        from covey.app.questions.questions import Questions
        from covey.core import ask_kinds, revisits

        tok = "1122334455667788"
        qpath = self.state / "questions" / f"{tok}.json"
        ctx = Ctx(topic_id=T_DEL, state_dir=self.state)
        q_inst = object.__new__(Questions)
        q_inst.runtime = SimpleNamespace(log=lambda _m: None)
        q_inst.checkpoints = SimpleNamespace(result_delivered=lambda _c, _r: True)
        base_q = {
            "token": tok, "topic_id": T_DEL, "chat_id": CHAT, "job_id": 44, "job_key": "k-44",
            "status": "pending", "blocking": True, "display_pending": False, "question_message_id": "om_sa",
            "questions": [{"id": "0", "question": "选A或B", "options": [{"label": "A"}, {"label": "B"}]}],
        }
        write_json(qpath, {**base_q, "triage": {"state": triage.HELD, "project": PID, "at": T0, "answering": time.time()}})
        with self.assertRaises(ValueError):
            q_inst.set_aside(ctx, CHAT, tok, "ev-sa-1")
        write_json(qpath, {**base_q, "triage": {"state": triage.HELD, "project": PID, "at": T0}})
        with self.assertRaises(ValueError):
            q_inst.set_aside(ctx, CHAT, tok, "ev-sa-2")
        self.assertEqual(json.loads(qpath.read_text(encoding="utf-8"))["status"], "pending")

        # Atomic remove_member_if_group rejects concurrent upgrade to MODE_PROJECT and cleans joined for MODE_GROUP.
        gid = "g7" * 6
        t_mem = "f1" * 16
        projects.create(self.state, projects.new_record(chat_id=CHAT, name="并发分组", project_id=gid, mode=projects.MODE_GROUP))
        projects.add_member(self.state, gid, t_mem, now=T0)
        projects.update(self.state, gid, lambda r: r.__setitem__("mode", projects.MODE_PROJECT))
        self.assertFalse(projects.remove_member_if_group(self.state, gid, t_mem))
        self.assertIn(t_mem, projects.read_record(self.state, gid)["threads"])
        projects.update(self.state, gid, lambda r: r.__setitem__("mode", projects.MODE_GROUP))
        self.assertTrue(projects.remove_member_if_group(self.state, gid, t_mem))
        after_grp = projects.read_record(self.state, gid)
        self.assertNotIn(t_mem, after_grp.get("threads") or [])
        self.assertNotIn(t_mem, after_grp.get("joined") or {})

        # delegate_refusal scans unclipped decision_pack, CJK newlines, zero-width chars, and CJK/ASCII newlines.
        for bad_item in (
            {"question": "选一项", "decision_pack": {"cost": "约半天" * 100 + "，随后部署上线"},
             "options": [{"label": "A"}, {"label": "B"}]},
            {"question": "部\n署\n上\n线", "options": [{"label": "A"}, {"label": "B"}]},
            {"question": "部\u200b署上\u200b线", "options": [{"label": "A"}, {"label": "B"}]},
            {"question": "是否合入\nmain？", "options": [{"label": "A"}, {"label": "B"}]},
        ):
            self.assertTrue(ask_kinds.delegate_refusal([bad_item]), bad_item)
        # Mixed CJK/ASCII newline evasion ("是否推送\norigin？") is also caught by triage & night auto-advance gates.
        push_q = {"night_auto": True, "kind": "other", "header": "确认", "question": "是否推送\norigin？",
                  "options": [{"label": "是（推荐）"}, {"label": "否"}]}
        self.assertFalse(triage_flow.holdable({
            "status": "pending", "blocking": True, "body_delivery_required": True, "questions": [push_q],
        }))
        from covey.core import night_auto_advance
        self.assertEqual(night_auto_advance.question_refusal(push_q), "涉及需用户本人确认的操作")

        # R4-P1-5: occupy[6] bounded quantifier prevents Chinese/ASCII ReDoS in ask_kinds & question_dedup without mutating words_in.
        from covey.app.questions import question_dedup

        self.assertEqual(ask_kinds.words_in("花 10000000000000000 元"), [("spend", "10000000000000000 元")])
        self.assertEqual(ask_kinds.classify("申请 8 张 H100"), "occupy")
        t0 = time.monotonic()
        self.assertEqual(ask_kinds.classify("一" * 4000), "")
        self.assertEqual(question_dedup.category("9" * 4000 + "X"), "other")
        self.assertLess(time.monotonic() - t0, 0.05)

        # has_armed_revisit ignores owner_driven member topics and detects delegated member topics.
        proj_rec = projects.read_record(self.state, PID)
        write_json(revisits.path(self.state, T_OWN), {
            "topic_id": T_OWN, "chat_id": CHAT, "state": revisits.PENDING, "due_at": T0 + 300, "look": "看结果",
        })
        self.assertFalse(project_loop.has_armed_revisit(self.state, proj_rec))
        write_json(revisits.path(self.state, T_DEL), {
            "topic_id": T_DEL, "chat_id": CHAT, "state": revisits.PENDING, "due_at": T0 + 300, "look": "看结果",
        })
        self.assertTrue(project_loop.has_armed_revisit(self.state, proj_rec))

    def test_forwarded_stop_custody_takeover_across_unadopted_card_auto_advance_and_stop_ended(self):
        from covey.app import access as app_access
        from covey.app.clicks import card_routing, task_controls
        from covey.app.project import topic_stop

        def _reset_delegated():
            desk_state.set_initial(self.state, T_DEL, desk_state=desk_state.STATE_OPEN,
                                   custody=desk_state.CUSTODY_DELEGATED, custody_by="lead_open", now=T0)
            self.assertEqual(desk_state.effective_custody(self.state, T_DEL), desk_state.CUSTODY_DELEGATED)

        bridge_rt = SimpleNamespace(
            state_dir=self.state, owner_open_id="ou_owner", owner_chat_id=CHAT,
            in_runner=False, log=lambda _m: None, stops_sent=set(),
            stop_watches={}, stop_watches_lock=threading.Lock(),
            jobs=SimpleNamespace(open_in_topic=lambda *a, **k: [], find=lambda *a, **k: None),
        )
        bridge_rt.access = app_access.Access(bridge_rt, SimpleNamespace(allow_team_spaces=False, personal_groups=frozenset()))
        ctx = Ctx(topic_id=T_DEL, state_dir=self.state)

        router = object.__new__(card_routing.CardRouting)
        router.runtime = bridge_rt
        router.butler_env = self.env
        router.extension_features = ()
        router.EARLY = ()
        router.PANELS = ()
        router.topics = SimpleNamespace(
            refuse_retired=lambda _c, _e, _t: False,
            route_or_refuse=lambda c, _e: (self.app, dataclasses.replace(c, topic_id=T_DEL)),
        )
        router.job_route = lambda app, target, _ev, _raw: (app, target)
        router.count_others = lambda *_a: None

        stop_event = {
            "operator_id": "ou_owner", "chat_id": CHAT, "message_id": "om_card_91", "event_id": "ev-unadopted",
            "action_value": {"kind": "bridge_job_stop", "job_id": "91", "message_id": "om_job91"},
        }

        from covey.core.topics import remember_topic_message
        remember_topic_message(self.state, T_DEL, CHAT, "om_card_91")

        # 1a. Forwarded stop to unadopted live runner (stops_topic returns False, outcome == 'forwarded') still takes over custody.
        _reset_delegated()
        callbacks: list = []
        with mock.patch.object(card_routing, "after_ack", side_effect=callbacks.append), \
                mock.patch.object(topic_stop, "stops_topic", return_value=False), \
                mock.patch.object(runner_ipc, "forward_card_action", return_value=True):
            self.assertEqual(router._handle_card_action_event(stop_event, ctx), "forwarded")
        self.assertEqual(len(callbacks), 1)
        callbacks[0]()
        self.assertEqual(desk_state.effective_custody(self.state, T_DEL), desk_state.CUSTODY_OWNER)

        # 1b. If topic_stop.clear raises inside after_ack, try/finally still executes custody.on_owner_engage.
        _reset_delegated()
        callbacks.clear()
        with mock.patch.object(card_routing, "after_ack", side_effect=callbacks.append), \
                mock.patch.object(topic_stop, "stops_topic", return_value=True), \
                mock.patch.object(topic_stop, "clear", side_effect=RuntimeError("clear boom")), \
                mock.patch.object(runner_ipc, "forward_card_action", return_value=True):
            self.assertEqual(router._handle_card_action_event(stop_event, ctx), "forwarded")
            self.assertEqual(len(callbacks), 1)
            with self.assertRaises(RuntimeError):
                callbacks[0]()
        self.assertEqual(desk_state.effective_custody(self.state, T_DEL), desk_state.CUSTODY_OWNER)

        # 2. Night auto-advance stop/override (both card by="" and web by="web") forwarded to runner takes over custody.
        tc = object.__new__(task_controls.TaskControls)
        tc.runtime = bridge_rt
        for by_val in ("", "web"):
            with self.subTest(auto_by=by_val):
                _reset_delegated()
                with mock.patch.object(runner_ipc, "forward_card_action", return_value=True):
                    self.assertTrue(tc.stop_auto_continuation(
                        ctx, CHAT, {"token": "tok123", "continuation_job_id": 92}, f"ev-auto-{by_val}", "ou_owner", by=by_val,
                    ))
                self.assertEqual(desk_state.effective_custody(self.state, T_DEL), desk_state.CUSTODY_OWNER)

        # 3. covey-hub direct stop while Bridge was down + later queued turn already running -> Ops.stop_ended early return
        # still switches custody to owner_driven.
        _reset_delegated()
        write_job(self.state, "k-stopped-10", topic_id=T_DEL, chat_id=CHAT, job_id=10,
                  status="cancelled", cancel_requested_by="web", model="opus")
        write_job(self.state, "k-later-11", topic_id=T_DEL, chat_id=CHAT, job_id=11,
                  status="running", model="opus")
        row = {"op_id": "op-hub-10", "topic_key": T_DEL}
        receipt = self.sync.ops.stop_ended(self.app, ctx, CHAT, row, 10, [], lambda _j: "running")
        self.assertEqual(receipt, "#10 已经停下")
        self.assertEqual(desk_state.effective_custody(self.state, T_DEL), desk_state.CUSTODY_OWNER)


if __name__ == "__main__":
    unittest.main()
