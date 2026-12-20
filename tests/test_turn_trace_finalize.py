"""Regression tests for runner-level trace finalization and historical trace closure on read."""
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app.web import web_turns
from covey.core.harness import HarnessCapabilities, JobCancelled, RunResult
from covey.core.jobs import find_job_record, job_key
from covey.core.trace import task_trace
from covey.core.trace_store import load_trace, save_trace
from covey.core.updates import CoalescedUpdates
from support.final_delivery import FinalDeliveryHarness, make_reply_job


class CardlessTraceFinalizeTest(unittest.TestCase):
    """Cardless turns (lead, quick butler, web-only, silent wake-ups) must close and persist tool traces."""

    def _run_cardless(self, root: Path, *, mode: str = "done", web_only: bool = False):
        harness = FinalDeliveryHarness(root, card_update_ok=True, overflow=False)
        harness.app.harness.backend = SimpleNamespace(capabilities=lambda _ctx: HarnessCapabilities())
        if web_only:
            harness.app.runtime.access = SimpleNamespace(feishu_deliverable=lambda _chat: False)
        job = make_reply_job("chat", root=root, with_progress=False)

        def generate_reply(_ctx, running_job, _sid, _progress):
            now = time.time()
            running_job.tool_trace.accept("tool", {
                "id": "step-open",
                "name": "bash",
                "status": "running",
                "started_at": now - 5,
                "detail": "echo hi",
            })
            running_job.trace_card_updates = CoalescedUpdates(lambda _msg: None)
            running_job.trace_card_updates.submit("trace", lambda: None, urgent=False)
            if mode == "cancelled":
                running_job.cancel_event.set()
                raise JobCancelled("任务已停止")
            if mode == "failed":
                raise RuntimeError("boom")
            return RunResult("完成了", None)

        harness.app.runs.generate_reply_for_worker = generate_reply
        harness.run(job)
        return harness, job

    def test_cardless_turns_close_and_persist_trace_without_task_card(self):
        for mode, web_only, expect_stopped in (
            ("done", False, False),
            ("done", True, False),
            ("cancelled", False, True),
            ("failed", False, False),
        ):
            with self.subTest(mode=mode, web_only=web_only), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                harness, job = self._run_cardless(root, mode=mode, web_only=web_only)
                key = job_key(job.message_id, job.job_id)
                record = find_job_record(harness.ctx.state_dir, key)
                self.assertIsNotNone(record)
                self.assertEqual(record.get("tool_step_count"), 1)
                snapshot = load_trace(harness.ctx.state_dir, record)
                self.assertIsInstance(snapshot, dict)
                self.assertIsNotNone(snapshot.get("ended_at"), "ended_at must be stamped on cardless turn")
                self.assertEqual(snapshot["steps"]["step-open"]["status"], "unconfirmed")
                self.assertEqual(bool(snapshot.get("stopped")), expect_stopped)
                self.assertFalse(job.trace_card_updates.thread.is_alive())

    def test_unexpected_worker_exception_closes_and_persists_trace(self):
        from covey.app.app import BridgeApp
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            harness = FinalDeliveryHarness(root, card_update_ok=True, overflow=False)
            job = make_reply_job("chat", root=root, with_progress=False)
            job.tool_trace = task_trace()
            job.tool_trace.accept("tool", {
                "id": "step-crash",
                "name": "bash",
                "status": "running",
                "started_at": time.time() - 3,
                "detail": "python crash.py",
            })
            job.trace_card_updates = CoalescedUpdates(lambda _msg: None)
            job.trace_card_updates.submit("trace", lambda: None, urgent=False)

            bridge_app = BridgeApp.__new__(BridgeApp)
            bridge_app.harness = SimpleNamespace(
                spec=harness.app.harness.spec,
                voice=SimpleNamespace(key=lambda tag, mid: f"{tag}-{mid}"),
            )
            bridge_app.runtime = SimpleNamespace(
                log=harness.app.runtime.log,
                unregister_reply_job=lambda _job: None,
            )
            bridge_app.messenger = SimpleNamespace(reply=lambda *_a, **_kw: True)
            bridge_app.cards = harness.app.cards
            bridge_app.sessions = harness.app.sessions
            bridge_app.runs = harness.app.runs
            bridge_app.artifacts = harness.app.artifacts
            bridge_app.questions = harness.app.questions
            bridge_app.steering = SimpleNamespace(
                close_task_controls=lambda *_a, **_kw: None,
                settle_held_at_end=lambda *_a, **_kw: None,
            )
            from covey.core.jobs import record_bridge_job_state
            bridge_app.controls = SimpleNamespace(settle_relay=lambda *_a, **_kw: None)
            bridge_app.record_job_state = lambda c, j, st, msg="", **f: record_bridge_job_state(
                state_dir=c.state_dir, backend="claude", job=j, status=st, status_message=msg,
                workspace_name=c.workspace_name, workdir=c.workdir, history_path=c.history_path,
                session_path=c.session_path, sessions_dir=c.sessions_dir, **f,
            )

            with mock.patch("covey.app.app.process_bridge_reply_job", side_effect=RuntimeError("unexpected crash")):
                bridge_app.process_reply_job(job, harness.ctx)

            key = job_key(job.message_id, job.job_id)
            record = find_job_record(harness.ctx.state_dir, key)
            self.assertIsNotNone(record)
            self.assertEqual(record["status"], "failed")
            snapshot = load_trace(harness.ctx.state_dir, record)
            self.assertIsInstance(snapshot, dict)
            self.assertIsNotNone(snapshot.get("ended_at"))
            self.assertEqual(snapshot["steps"]["step-crash"]["status"], "unconfirmed")
            self.assertFalse(job.trace_card_updates.thread.is_alive())


class HistoricalUnclosedTraceReadTest(unittest.TestCase):
    """Reading historical unclosed traces via web_turns must close residual running steps and subtasks."""

    def _write_open_trace(self, state: Path, key: str, started_at: float) -> None:
        trace = task_trace()
        trace.started_at = started_at
        trace.accept("tool", {
            "id": "s1",
            "name": "read",
            "status": "done",
            "started_at": started_at + 1,
            "ended_at": started_at + 2,
            "detail": "/repo/a.py",
        })
        trace.accept("tool", {
            "id": "s2",
            "name": "bash",
            "status": "running",
            "started_at": started_at + 3,
            "detail": "pytest -q",
        })
        trace.accept("agent_state", {
            "id": "sub1",
            "name": "检查子任务",
            "description": "检查子任务",
            "status": "running",
            "started_at": started_at + 4,
        })
        save_trace(state, key, trace.snapshot())

    def test_ended_and_waiting_records_close_residual_running_steps_on_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            started = 1_760_000_000.0
            self._write_open_trace(state, "lead-open-1", started)
            for status in ("done", "failed", "cancelled", "interrupted", "waiting_user"):
                with self.subTest(status=status):
                    record = {"key": "lead-open-1", "status": status, "elapsed_seconds": 42}
                    out = web_turns.extras(state, record, running=False, now=started + 100)
                    steps = out.get("steps") or []
                    self.assertTrue(steps)
                    self.assertFalse(
                        any(step.get("status") == "running" for step in steps),
                        f"ended status={status} still returned running step: {steps}",
                    )
                    sub = next(step for step in steps if step["id"] == "agent-sub1")
                    self.assertEqual(sub["status"], "done")
                    self.assertIsNotNone(sub["ended_at"])

    def test_active_running_record_keeps_running_steps(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            started = 1_760_000_000.0
            self._write_open_trace(state, "lead-live-1", started)
            record = {"key": "lead-live-1", "status": "running"}
            out = web_turns.extras(state, record, running=True, now=started + 20)
            steps = out.get("steps") or []
            by_id = {step["id"]: step for step in steps}
            self.assertEqual(by_id["s2"]["status"], "running")
            self.assertEqual(by_id["agent-sub1"]["status"], "running")


if __name__ == "__main__":
    unittest.main()
