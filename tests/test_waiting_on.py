"""Unit and concurrency tests for unified waiting_on(), locked dispatch recheck, receipts, and terminal cleanup."""
from __future__ import annotations

import dataclasses
import json
import queue
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

try:
    from support.records import state_dir as _support_state_dir
except ModuleNotFoundError:
    try:
        from tests.support.records import state_dir as _support_state_dir
    except ImportError:
        raise

from covey.app.collab import collab_checks
from covey.app.panels import owner_ledger, schedules
from covey.app.project import dispatch_cards, project_lead, project_loop, tidy_facts
from covey.app.questions.questions import Questions, _topic_lock_for
from covey.app.turns import detached
from covey.app.turns.job_dispatch import JobDispatch
from covey.app.web.web_collect import Collector, unasked
from covey.app.web.web_ops import Ops
from covey.core import board_read, projects, scheduler as scheduler_mod, store, waiting
from covey.core.jobs import BridgeReplyJob, job_key, settle_ended_job_questions, upsert_job_record
from covey.core.locks import topic_lock
from covey.core.state import write_json
from covey.core.statuses import merge_job_record
from covey.core.store import directory_store, invalidate_directory


class WaitingOnModelTest(unittest.TestCase):
    def test_explicit_parties_and_precedence(self):
        # Idle topic: party=none, idle=True, blocks_queue=False.
        idle = waiting.waiting_on([], [])
        self.assertEqual((idle.party, idle.kind, idle.waiting_owner, idle.actionable_owner, idle.blocks_queue, idle.idle),
                         (waiting.NONE, waiting.KIND_NONE, False, False, False, True))
        # Armed revisit prevents idle even without jobs/questions.
        self.assertFalse(waiting.waiting_on([], [], has_revisit=True).idle)

        # Shown user question card -> OWNER / question.
        q_owner = {
            "token": "a" * 16, "topic_id": "t1", "chat_id": "c1", "job_key": "j1",
            "status": "pending", "question_message_id": "om_q1", "mirror_message_id": "om_m1",
            "created_at": 100.0,
        }
        res_owner = waiting.waiting_on([{"key": "j1", "status": "waiting_user"}], [q_owner])
        self.assertEqual((res_owner.party, res_owner.kind, res_owner.waiting_owner, res_owner.actionable_owner,
                          res_owner.blocks_queue, res_owner.card, res_owner.idle),
                         (waiting.OWNER, waiting.KIND_QUESTION, True, True, True, "om_m1", False))

        # Project lead triage held -> LEAD / triage (blocks ordinary queue, not waiting_owner).
        q_lead = {
            "token": "b" * 16, "topic_id": "t1", "chat_id": "c1", "job_key": "j1",
            "status": "pending", "display_pending": True, "triage": {"state": "held"},
            "created_at": 110.0,
        }
        res_lead = waiting.waiting_on([{"key": "j1", "status": "waiting_user"}], [q_lead])
        self.assertEqual((res_lead.party, res_lead.kind, res_lead.waiting_owner, res_lead.has_triage_held,
                          res_lead.blocks_queue, res_lead.idle),
                         (waiting.LEAD, waiting.KIND_TRIAGE, False, True, True, False))

        # Uncertain answer delivery -> UNCERTAIN / uncertain.
        q_unc = {
            "token": "c" * 16, "topic_id": "t1", "chat_id": "c1", "job_key": "j1",
            "status": "uncertain", "created_at": 120.0, "updated_at": 130.0,
        }
        res_unc = waiting.waiting_on([{"key": "j1", "status": "waiting_user"}], [q_unc])
        self.assertEqual((res_unc.party, res_unc.kind, res_unc.waiting_owner, res_unc.has_uncertain,
                          res_unc.blocks_queue, res_unc.idle),
                         (waiting.UNCERTAIN, waiting.KIND_UNCERTAIN, False, True, True, False))

        # Submitting in flight -> UNCERTAIN / submitting.
        q_sub = {
            "token": "d" * 16, "topic_id": "t1", "chat_id": "c1", "job_key": "j1",
            "status": "submitting", "created_at": 120.0, "answered_at": 125.0,
        }
        res_sub = waiting.waiting_on([{"key": "j1", "status": "waiting_user"}], [q_sub])
        self.assertEqual((res_sub.party, res_sub.kind, res_sub.has_in_flight, res_sub.blocks_queue),
                         (waiting.UNCERTAIN, waiting.KIND_SUBMITTING, True, True))

        # Unshown owner question (display_pending without triage.held) -> UNCERTAIN / unshown.
        q_unshown = {
            "token": "e" * 16, "topic_id": "t1", "chat_id": "c1", "job_key": "j1",
            "status": "pending", "display_pending": True, "created_at": 140.0,
        }
        res_unshown = waiting.waiting_on([{"key": "j1", "status": "waiting_user"}], [q_unshown])
        self.assertEqual((res_unshown.party, res_unshown.kind, res_unshown.waiting_owner, res_unshown.has_unshown,
                          res_unshown.blocks_queue),
                         (waiting.UNCERTAIN, waiting.KIND_UNSHOWN, False, True, True))

        # Precedence: owner > lead > uncertain > submitting > unshown.
        mixed = waiting.waiting_on(
            [{"key": "j1", "status": "waiting_user"}],
            [q_unshown, q_sub, q_unc, q_lead, q_owner],
        )
        self.assertEqual((mixed.party, mixed.kind), (waiting.OWNER, waiting.KIND_QUESTION))
        self.assertTrue(mixed.has_triage_held and mixed.has_uncertain and mixed.has_in_flight and mixed.has_unshown)

        # Top-level topic never blocks queue.
        top_res = waiting.waiting_on([{"key": "j1", "status": "waiting_user"}], [q_owner], top_level=True)
        self.assertEqual((top_res.party, top_res.blocks_queue), (waiting.OWNER, False))

    def test_launch_card_set_aside_plain_wait_and_orphaned_native_live_question(self):
        # Launch card: clickable OPEN_FORMS with message_id -> OWNER / start; without card -> NONE.
        ws_job = {"key": "j_ws", "job_id": 1, "status": "waiting_workspace", "updated_at": 50.0}
        form = {"status": "ready", "message_id": "om_launch"}
        with_form = waiting.waiting_on([ws_job], [], launch_form=form)
        self.assertEqual((with_form.party, with_form.kind, with_form.actionable_owner, with_form.card, with_form.blocks_queue),
                         (waiting.OWNER, waiting.KIND_START, True, "om_launch", False))
        no_form = waiting.waiting_on([ws_job], [], launch_form={"status": "delivery_failed", "message_id": "om_bad"})
        self.assertEqual((no_form.party, no_form.actionable_owner), (waiting.NONE, False))

        # Plain waiting_user with no question record -> OWNER / plain_wait, blocks queue.
        plain = waiting.waiting_on([{"key": "j_plain", "job_id": 2, "status": "waiting_user"}], [])
        self.assertEqual((plain.party, plain.kind, plain.waiting_owner, plain.actionable_owner, plain.blocks_queue),
                         (waiting.OWNER, waiting.KIND_PLAIN_WAIT, True, False, True))

        # set_aside only -> NONE, only_set_aside=True, does not block queue, idle=True.
        q_aside = {"token": "f" * 16, "topic_id": "t1", "job_key": "j_aside", "status": "set_aside"}
        aside = waiting.waiting_on([{"key": "j_aside", "job_id": 3, "status": "waiting_user"}], [q_aside])
        self.assertEqual((aside.party, aside.waiting_owner, aside.blocks_queue, aside.only_set_aside, aside.idle),
                         (waiting.NONE, False, False, True, True))

        # Native live question: active while owning job is RUNNING, ignored once job ended.
        q_live = {
            "token": "1" * 16, "topic_id": "t1", "chat_id": "c1", "job_key": "j_live",
            "status": "pending", "native_live_question": True, "question_message_id": "om_live", "created_at": 10.0,
        }
        alive = waiting.waiting_on([{"key": "j_live", "status": "running"}], [q_live])
        self.assertEqual((alive.party, alive.actionable_owner, alive.blocks_queue), (waiting.OWNER, True, True))
        orphan = waiting.waiting_on([{"key": "j_live", "status": "done"}], [q_live])
        self.assertEqual((orphan.party, orphan.actionable_owner, orphan.blocks_queue, orphan.idle),
                         (waiting.NONE, False, False, True))

    def test_readers_agree_on_set_aside_and_owner_ledger_unshown(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            now = 1_750_000_000.0
            key = job_key("om_sa", 7)
            job = upsert_job_record(state, key, job_id=7, topic_id="t1", chat_id="c1", status="waiting_user",
                                    message_id="om_sa", kind="chat")
            write_json(state / "questions" / ("a" * 16 + ".json"), {
                "token": "a" * 16, "topic_id": "t1", "chat_id": "c1", "job_key": key, "job_id": 7,
                "status": "set_aside", "created_at": now - 600,
            })
            invalidate_directory(state / "questions")
            # board_read, scheduler, dispatch_cards, project_lead, schedules, collab_checks, tidy_facts all agree: not waiting.
            self.assertTrue(board_read.set_aside(job, [r for _, r in directory_store(state / "questions").query()]))
            self.assertFalse(scheduler_mod.topic_waiting_for_question(state, "c1", "t1"))
            status, _ = dispatch_cards.status_of(state, {"topic_id": "t1", "starts": True}, job, now)
            self.assertEqual(status, dispatch_cards.DONE)
            row = project_lead.member_row(state, "t1")
            self.assertFalse(row["waiting"])
            self.assertFalse(row["live"])
            sched_rec = {"current": {"message": "om_sa", "fired_at": now - 10}}
            self.assertEqual(schedules.unfinished(state, sched_rec, now), "")
            self.assertEqual(schedules.run_view(state, {"state": "fired", "message": "om_sa", "fired_at": now - 10}, now)["state"],
                             "done")
            self.assertNotEqual(collab_checks.receiver_now(None, state, "c1", "t1"), collab_checks.WAITING_OWNER)
            pid = "p" * 16
            projects.create(state, {"id": pid, "chat_id": "c1", "lead_topic_id": "t_lead",
                                    "title": "测试专项", "goal": "目标", "state": projects.ACTIVE, "threads": ["t1"]})
            self.assertTrue(tidy_facts.foldable(state, pid))

            # Unshown pending owner question past GRACE is picked up by owner_ledger.unshown via waiting.classify_question.
            write_json(state / "questions" / ("b" * 16 + ".json"), {
                "token": "b" * 16, "topic_id": "t2", "chat_id": "c1", "job_key": "om_u",
                "status": "pending", "display_pending": True, "created_at": now - 600,
            })
            invalidate_directory(state / "questions")
            self.assertEqual([r["token"] for r in owner_ledger.unshown(state, "c1", now)], ["b" * 16])


class LockedRecheckAndStoreLiveTest(unittest.TestCase):
    def test_store_live_includes_open_and_set_aside_questions(self):
        pred = store.LIVE["questions"]
        for status in ("pending", "submitting", "uncertain", "set_aside"):
            self.assertTrue(pred({"status": status}), status)
        for status in ("answered", "cancelled", "superseded"):
            self.assertFalse(pred({"status": status}), status)
        self.assertTrue(pred({}))  # Missing status defaults to pending.

    def test_scheduler_requeues_deferred_job_preserving_fifo_and_runs_once_unblocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            qpath = state / "questions" / ("a" * 16 + ".json")
            qpath.parent.mkdir(parents=True)
            tdir = state / "topics" / "t1"
            tdir.mkdir(parents=True)
            (tdir / "topic.json").write_text(
                '{"topic_id":"t1","chat_id":"oc_1","harness_id":"codex","binding_revision":1}',
                encoding="utf-8",
            )
            # Start as set_aside so scheduler dequeues job B; flip to pending on first dispatch attempt.
            write_json(qpath, {"token": "a" * 16, "topic_id": "t1", "chat_id": "oc_1", "job_key": "om_0",
                               "status": "set_aside", "blocking": True})
            invalidate_directory(qpath.parent, qpath.name)

            order = []
            first_deferred = threading.Event()
            done_all = threading.Event()
            attempts = [0]

            app = SimpleNamespace(
                harness=SimpleNamespace(context=SimpleNamespace(state_dir=state), ensure_started=lambda ctx: None),
                runtime=SimpleNamespace(unregister_reply_job=lambda j: None, in_runner=False),
                controls=SimpleNamespace(acknowledge_waiting_answer=lambda *a, **kw: None),
                record_job_state=lambda *a, **kw: None,
                process_reply_job=lambda job, ctx: (order.append(job.message_id),
                                                    done_all.set() if len(order) == 2 else None),
            )
            dispatch = JobDispatch()
            dispatch.apps = {"codex": app}
            dispatch.runtime = SimpleNamespace(in_runner=False, detached=lambda: False, log=lambda _: None,
                                               unregister_reply_job=lambda j: None)
            dispatch.close_retired_jobs = lambda ctx: None
            dispatch.refuse_source = lambda a, j, c: False

            ctx_obj = SimpleNamespace(state_dir=state, topic_id="t1", chat_id="oc_1", history_path=tdir / "history.jsonl")

            def process_job(job):
                attempts[0] += 1
                if attempts[0] == 1 and job.message_id == "om_b":
                    # Simulate user clicking 撤销 right after scheduler popped B.
                    write_json(qpath, {"token": "a" * 16, "topic_id": "t1", "chat_id": "oc_1", "job_key": "om_0",
                                       "status": "pending", "blocking": True})
                    invalidate_directory(qpath.parent, qpath.name)
                result = dispatch._process_reply_job(job, SimpleNamespace(state_dir=state))
                if result is scheduler_mod.DEFERRED:
                    first_deferred.set()
                return result

            incoming = queue.Queue()
            shutdown = threading.Event()
            sched = scheduler_mod.WorkspaceScheduler(
                shutdown=shutdown, incoming=incoming, process=process_job, log=lambda _: None,
                max_workers=2, state_dir=state,
            )
            job_b = BridgeReplyJob(job_id=2, user_text="b", chat_id="oc_1", message_id="om_b",
                                   timeout=60, topic_id="t1", harness_id="codex", binding_revision=1)
            job_c = BridgeReplyJob(job_id=3, user_text="c", chat_id="oc_1", message_id="om_c",
                                   timeout=60, topic_id="t1", harness_id="codex", binding_revision=1)
            with mock.patch("covey.app.turns.job_dispatch.check_or_raise", return_value=None), \
                 mock.patch("covey.app.turns.job_dispatch.context_for_job", return_value=ctx_obj), \
                 mock.patch("covey.app.turns.detached.after_job", lambda *a, **kw: None):
                runner = threading.Thread(target=sched.run, daemon=True)
                runner.start()
                incoming.put(job_b)
                incoming.put(job_c)
                self.assertTrue(first_deferred.wait(3.0), "job B should defer after question restores to pending")
                self.assertEqual(order, [])
                # Unblock by marking question answered; B must still run before C (FIFO preserved).
                write_json(qpath, {"token": "a" * 16, "topic_id": "t1", "chat_id": "oc_1", "job_key": "om_0",
                                   "status": "answered", "blocking": True})
                invalidate_directory(qpath.parent, qpath.name)
                self.assertTrue(done_all.wait(3.0), "both B and C should finish once unblocked")
                incoming.join()
                shutdown.set()
                runner.join(3.0)
            self.assertEqual(order, ["om_b", "om_c"])

    def test_concurrent_restore_and_dispatch_are_serialized_by_topic_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            token = "a" * 16
            tdir = state / "topics" / "t1"
            tdir.mkdir(parents=True)
            (tdir / "topic.json").write_text(
                '{"topic_id":"t1","chat_id":"oc_1","harness_id":"codex","binding_revision":1}',
                encoding="utf-8",
            )
            qpath = state / "questions" / f"{token}.json"
            qpath.parent.mkdir(parents=True)
            write_json(qpath, {
                "token": token, "topic_id": "t1", "chat_id": "oc_1", "job_key": "om_prev", "job_id": 1,
                "status": "set_aside", "blocking": True, "questions": [{"id": "q1", "question": "选哪个？"}],
                "answers": {"q1": {"answers": ["不回答此题"]}},
            })
            invalidate_directory(qpath.parent, qpath.name)

            @dataclasses.dataclass
            class _Ctx:
                state_dir: Path
                topic_id: str
                chat_id: str
                history_path: Path

            ctx = _Ctx(state_dir=state, topic_id="t1", chat_id="oc_1", history_path=tdir / "history.jsonl")
            qs = Questions.__new__(Questions)
            qs.runtime = SimpleNamespace(in_runner=False, log=lambda _: None)
            qs.notes = SimpleNamespace(claim_held=lambda *a, **kw: [])
            qs.paint_question_state = lambda *a, **kw: None

            started = []
            restore_outcome = []

            def ack(record_ctx, job):
                qs.take_set_aside(record_ctx, job)
                return None

            app = SimpleNamespace(
                harness=SimpleNamespace(context=SimpleNamespace(state_dir=state), ensure_started=lambda c: None),
                runtime=SimpleNamespace(unregister_reply_job=lambda j: None, in_runner=False),
                controls=SimpleNamespace(acknowledge_waiting_answer=ack),
                record_job_state=lambda *a, **kw: None,
                process_reply_job=lambda j, c: started.append(j.message_id),
            )
            dispatch = JobDispatch()
            dispatch.apps = {"codex": app}
            dispatch.runtime = SimpleNamespace(in_runner=False, detached=lambda: False, log=lambda _: None,
                                               unregister_reply_job=lambda j: None)
            dispatch.close_retired_jobs = lambda c: None
            dispatch.refuse_source = lambda a, j, c: False
            job = BridgeReplyJob(job_id=2, user_text="next", chat_id="oc_1", message_id="om_next",
                                 timeout=60, topic_id="t1", harness_id="codex", binding_revision=1)
            barrier = threading.Barrier(2)

            def do_restore():
                barrier.wait(3)
                try:
                    restore_outcome.append(("ok", qs.restore(ctx, "oc_1", token, "ev1")))
                except ValueError as exc:
                    restore_outcome.append(("refused", str(exc)))

            def do_dispatch():
                barrier.wait(3)
                with mock.patch("covey.app.turns.job_dispatch.check_or_raise", return_value=None), \
                     mock.patch("covey.app.turns.job_dispatch.context_for_job", return_value=ctx), \
                     mock.patch("covey.app.turns.detached.after_job", lambda *a, **kw: None):
                    dispatch._process_reply_job(job, SimpleNamespace(state_dir=state))

            with mock.patch("covey.app.questions.questions.background.start", lambda *a, **kw: None):
                t1 = threading.Thread(target=do_restore)
                t2 = threading.Thread(target=do_dispatch)
                t1.start()
                t2.start()
                t1.join(5)
                t2.join(5)
            # Mutual exclusion: either restore won and dispatch deferred (started == []),
            # or dispatch took set_aside (started == ["om_next"]) and restore was refused.
            if started:
                self.assertEqual(started, ["om_next"])
                self.assertEqual(restore_outcome[0][0], "refused")
                self.assertEqual(json.loads(qpath.read_text(encoding="utf-8"))["status"], "answered")
            else:
                self.assertEqual(restore_outcome, [("ok", True)])
                self.assertEqual(json.loads(qpath.read_text(encoding="utf-8"))["status"], "pending")


class ReceiptWakeCleanupTest(unittest.TestCase):
    def test_project_loop_held_ends_writes_receipt_before_clearing_and_wake_rolls_back_on_exception(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            now = 1_750_000_000.0
            pid = "a" * 16
            key = job_key("om_m1", 11)
            upsert_job_record(state, key, job_id=11, topic_id="t_mem", chat_id="c1",
                              status="failed", auto_retry_state="cancelled", message_id="om_m1")
            projects.create(state, {
                "id": pid, "chat_id": "c1", "lead_topic_id": "t_lead", "title": "专项", "goal": "目标",
                "state": projects.ACTIVE, "threads": ["t_mem"],
                "retry_held": [{"key": key, "topic": "t_mem", "at": now - 60}],
            })
            logs = []
            loop = project_loop.ProjectLoop(
                SimpleNamespace(log=logs.append, shutdown=threading.Event()),
                SimpleNamespace(state_dir=state, shutdown=threading.Event()),
            )
            # 1. If end_receipt fails transiently, RETRY_HELD must keep the item for retry.
            with mock.patch.object(project_loop, "end_receipt", side_effect=OSError("disk busy")):
                loop.held_ends(projects.read_record(state, pid), state)
            self.assertEqual(len(projects.read_record(state, pid).get(project_loop.RETRY_HELD) or []), 1)
            # 2. Once end_receipt succeeds, receipt is on disk and RETRY_HELD is cleared.
            loop.held_ends(projects.read_record(state, pid), state)
            self.assertNotIn(project_loop.RETRY_HELD, projects.read_record(state, pid))
            receipts = project_loop.receipts(state, pid)
            self.assertTrue(any(r.get("kind") == "thread_end" and r.get("job") == key for r in receipts))

            # 3. Wake exception rolls back streak, recent, and last_at and sets backoff.
            projects.update(state, pid, lambda d: d.__setitem__(
                "wakes", {"count": 2, "streak": 1, "last_at": now - 500, "recent": [now - 500]},
            ))
            with mock.patch.object(loop, "enqueue", side_effect=RuntimeError("boom")):
                loop.wake(projects.read_record(state, pid), now)
            wakes = project_loop.wakes_of(projects.read_record(state, pid))
            self.assertEqual(wakes["count"], 3)
            self.assertEqual(wakes["streak"], 1)
            self.assertEqual(wakes["recent"], [now - 500])
            self.assertEqual(wakes["last_at"], now - 500)
            self.assertIn(pid, loop.enqueue_waits)

    def test_after_runner_emits_end_receipt_for_job_previously_counted_as_waiting_user(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            pid = "b" * 16
            projects.create(state, {"id": pid, "chat_id": "c1", "lead_topic_id": "t_lead",
                                    "title": "专项", "goal": "目标", "state": projects.ACTIVE, "threads": ["t_mem"]})
            write_json(state / "topics" / "t_mem" / "topic.json", {
                "topic_id": "t_mem", "chat_id": "c1", "project": {"id": pid, "role": projects.MEMBER},
            })
            key = job_key("om_w1", 12)
            upsert_job_record(state, key, job_id=12, topic_id="t_mem", chat_id="c1",
                              status="waiting_user", message_id="om_w1")
            job = SimpleNamespace(topic_id="t_mem", chat_id="c1", message_id="om_w1", job_id=12)
            with mock.patch.object(projects, "enabled", return_value=True):
                project_loop.after_runner(lambda _: None, state, job)
                self.assertIn(key, projects.read_record(state, pid).get("token_jobs") or [])
                self.assertEqual(project_loop.receipts(state, pid), [])
                # Later the waiting_user turn is cancelled; after_runner must still emit deterministic thread_end.
                upsert_job_record(state, key, status="cancelled", status_message="超时关闭")
                project_loop.after_runner(lambda _: None, state, job)
            receipts = project_loop.receipts(state, pid)
            self.assertEqual(len([r for r in receipts if r.get("kind") == "thread_end" and r.get("job") == key]), 1)

    def test_settle_ended_job_questions_and_delivery_repaired_clears_interrupted_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            # 1. Recoverable deferred checkpoint question on failed job is preserved; non-recoverable is cancelled.
            k_rec = job_key("om_rec", 1)
            rec_job = upsert_job_record(state, k_rec, job_id=1, topic_id="t1", chat_id="c1", status="failed")
            q_rec = state / "questions" / ("1" * 16 + ".json")
            q_rec.parent.mkdir(parents=True)
            write_json(q_rec, {"token": "1" * 16, "topic_id": "t1", "chat_id": "c1", "job_key": k_rec,
                               "status": "pending", "body_delivery_required": True, "display_pending": True})
            invalidate_directory(q_rec.parent, q_rec.name)
            self.assertEqual(settle_ended_job_questions(state, rec_job), [])
            self.assertEqual(json.loads(q_rec.read_text(encoding="utf-8"))["status"], "pending")

            # Once checkpoint_question_stopped=True, the pending question is cancelled.
            stopped_job = upsert_job_record(state, k_rec, checkpoint_question_stopped=True)
            settled = settle_ended_job_questions(state, stopped_job, reason="question_stopped")
            self.assertEqual(len(settled), 1)
            self.assertEqual(json.loads(q_rec.read_text(encoding="utf-8"))["status"], "cancelled")

            # 2. Uncertain question on continued job promotes to answered when continuation exists, else cancelled.
            k_cont = job_key("om_cont", 2)
            cont_job = upsert_job_record(state, k_cont, job_id=2, topic_id="t2", chat_id="c1",
                                         status="continued", resumed_by="om_next")
            tok_queued, tok_orphan = "2" * 16, "3" * 16
            write_json(state / "questions" / f"{tok_queued}.json", {
                "token": tok_queued, "topic_id": "t2", "chat_id": "c1", "job_key": k_cont, "status": "uncertain",
            })
            write_json(state / "questions" / f"{tok_orphan}.json", {
                "token": tok_orphan, "topic_id": "t2", "chat_id": "c1", "job_key": k_cont, "status": "uncertain",
            })
            upsert_job_record(state, "answer-" + tok_queued, job_id=3, topic_id="t2", chat_id="c1", status="done")
            invalidate_directory(state / "questions")
            settle_ended_job_questions(state, cont_job)
            self.assertEqual(json.loads((state / "questions" / f"{tok_queued}.json").read_text(encoding="utf-8"))["status"],
                             "answered")
            self.assertEqual(json.loads((state / "questions" / f"{tok_orphan}.json").read_text(encoding="utf-8"))["status"],
                             "cancelled")

        # 3. delivery_repaired moving interrupted -> done clears stale interrupted_by/interrupted_at.
        current = {"status": "interrupted", "execution_status": "done", "final_text": "ok",
                   "interrupted_by": "restart", "interrupted_at": "2026-12-01T00:00:00Z"}
        repaired = merge_job_record(current, {"status": "done", "delivery_ok": True})
        self.assertEqual(repaired["status"], "done")
        self.assertNotIn("interrupted_by", repaired)
        self.assertNotIn("interrupted_at", repaired)

    def test_finish_detached_clears_turn_end_file_even_when_post_exit_hook_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            rdir = state / "runs" / "om_end"
            (rdir / "inbox").mkdir(parents=True)
            job = BridgeReplyJob(job_id=5, user_text="x", chat_id="c1", message_id="om_end", timeout=60, topic_id="t1")
            upsert_job_record(state, "om_end", job_id=5, topic_id="t1", chat_id="c1", status="done")
            detached.end_due(state, job, lambda _: None)
            self.assertTrue(detached.end_path(state, "om_end").exists())
            logs = []
            app = SimpleNamespace(
                runtime=SimpleNamespace(log=logs.append, unregister_reply_job=lambda j: None, in_runner=False),
                controls=SimpleNamespace(take_left_relay=mock.Mock(side_effect=RuntimeError("relay err"))),
                steering=SimpleNamespace(queue_lost=lambda *a, **kw: None),
                questions=SimpleNamespace(),
            )
            gateway = SimpleNamespace(runtime=app.runtime, web_sync=None)
            ctx = SimpleNamespace(state_dir=state)
            with mock.patch.object(detached, "after_job", side_effect=RuntimeError("after err")), \
                 mock.patch.object(detached, "close_forms_sent_after_handoff", side_effect=RuntimeError("forms err")), \
                 mock.patch.object(detached, "_compact_when_idle", lambda *a, **kw: None):
                detached.finish_detached(gateway, app, job, ctx, rdir)
            self.assertFalse(detached.end_path(state, "om_end").exists())
            self.assertTrue(any("after_job" in line for line in logs))

    def test_plain_wait_aligned_across_waiting_on_board_waits_and_web_tone(self):
        state = Path(_support_state_dir(self))
        chat, topic = "oc_plain", "t_plain"
        now = 1796500000.0
        key = job_key("om_pw1", 21)
        upsert_job_record(
            state, key, job_id=21, message_id="om_pw1", chat_id=chat, topic_id=topic,
            status="waiting_user", card_message_id="om_card_pw", updated_at="2026-12-06T04:00:00Z",
        )
        job = json.loads((state / "jobs" / f"{key}.json").read_text(encoding="utf-8"))
        # waiting_on parses ISO timestamp and exposes card_message_id for plain_wait.
        w = waiting.waiting_on([job], [])
        self.assertEqual((w.party, w.kind, w.waiting_owner, w.card), (waiting.OWNER, waiting.KIND_PLAIN_WAIT, True, "om_card_pw"))
        self.assertGreater(w.since, 0.0)
        # Web Collector.tone and unasked align with waiting_on: plain_wait reads waiting, not running.
        self.assertFalse(unasked(job, []))
        self.assertEqual(Collector.tone([job], job, [], False, None), "waiting")
        # board_read.waits also counts plain_wait.
        waits = board_read.waits(state, chat, now)
        self.assertIn(topic, [item.topic for item in waits.all])
        picked = next(item for item in waits.all if item.topic == topic)
        self.assertEqual((picked.kind, picked.card), (waiting.KIND_PLAIN_WAIT, "om_card_pw"))

        # Adding an unshown question switches waiting_on, web tone, and board_read.waits away from waiting.
        tok = "a" * 16
        qpath = state / "questions" / f"{tok}.json"
        qpath.parent.mkdir(parents=True, exist_ok=True)
        write_json(qpath, {"token": tok, "topic_id": topic, "chat_id": chat, "job_key": key,
                           "status": "pending", "question_message_id": "", "created_at": now - 10})
        invalidate_directory(qpath.parent, qpath.name)
        qrow = json.loads(qpath.read_text(encoding="utf-8"))
        self.assertTrue(unasked(job, [qrow]))
        self.assertEqual(Collector.tone([job], job, [qrow], False, None), "running")
        self.assertNotIn(topic, [item.topic for item in board_read.waits(state, chat, now).all])

    def test_web_ops_asking_and_answer_with_words_ignore_unshown_question_cards(self):
        state = Path(_support_state_dir(self))
        chat, topic = "oc_ops", "t_ops"
        qdir = state / "questions"
        qdir.mkdir(parents=True, exist_ok=True)
        unshown_tok = "1" * 16
        write_json(qdir / f"{unshown_tok}.json", {
            "token": unshown_tok, "topic_id": topic, "chat_id": chat, "status": "pending",
            "display_pending": False, "question_message_id": "", "created_at": 100.0,
            "questions": [{"id": "q0", "question": "未发出的题"}],
        })
        invalidate_directory(qdir)
        self.assertFalse(Ops.asking(state, chat, topic))

        # Adding a second shown card: Ops.asking becomes True and answer_with_words submits to the single shown card
        # instead of falsely rejecting with "有几道题在等你".
        shown_tok = "2" * 16
        write_json(qdir / f"{shown_tok}.json", {
            "token": shown_tok, "topic_id": topic, "chat_id": chat, "status": "pending",
            "display_pending": False, "question_message_id": "om_shown", "created_at": 101.0,
            "questions": [{"id": "q0", "question": "已发出的题"}],
        })
        invalidate_directory(qdir)
        self.assertTrue(Ops.asking(state, chat, topic))
        submitted = []
        fake_app = SimpleNamespace(
            questions=SimpleNamespace(submit_answer=lambda ctx, cid, tok, fields, mid, **kw: submitted.append((tok, fields))),
        )
        ops = Ops.__new__(Ops)
        ops.env = SimpleNamespace(state_dir=state)
        ops.topic = lambda s, c, t: (fake_app, SimpleNamespace(topic_id=t))
        ops.web_by = lambda row: None
        ops.answer_with_words(state, chat, topic, {"op_id": "op1"}, "选 A")
        self.assertEqual(submitted, [(shown_tok, {"answer_0": "选 A"})])

    def test_topic_lock_for_unifies_lock_key_by_topic_id(self):
        state = Path(_support_state_dir(self))
        topic = "t_lock_key"
        base_ctx = SimpleNamespace(state_dir=state, topic_id=topic, history_path=state / "history.jsonl")
        topic_ctx = SimpleNamespace(state_dir=state, topic_id=topic, history_path=state / "topics" / topic / "history.jsonl")
        self.assertIs(_topic_lock_for(base_ctx).lock, topic_lock(topic_ctx).lock)
        explicit_ctx = SimpleNamespace(state_dir=state, topic_id="other_topic", history_path=state / "history.jsonl")
        self.assertIs(_topic_lock_for(explicit_ctx, topic_id=topic).lock, topic_lock(topic_ctx).lock)


if __name__ == "__main__":
    unittest.main()
