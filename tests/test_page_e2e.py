"""Tests for the Covey 2.0 task-line acceptance bench and high-load perf gate (scripts/page_e2e.py)."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from support import REPO

_spec = importlib.util.spec_from_file_location("page_e2e_script", REPO / "scripts" / "page_e2e.py")
page_e2e = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = page_e2e
_spec.loader.exec_module(page_e2e)


class FakeCliProtocolTest(unittest.TestCase):
    """Verify the deterministic stream-json CLI fixture handles initialize, finish, AskUserQuestion, and SIGTERM."""

    def _spawn_cli(self, events_path: Path) -> subprocess.Popen:
        return subprocess.Popen(
            [sys.executable, "-B", str(REPO / "scripts" / "page_e2e.py"), "_fake_cli", str(events_path)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )

    def _send(self, proc: subprocess.Popen, obj: dict) -> None:
        assert proc.stdin is not None
        proc.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
        proc.stdin.flush()

    def _recv(self, proc: subprocess.Popen) -> dict:
        assert proc.stdout is not None
        line = proc.stdout.readline()
        self.assertTrue(line, "unexpected EOF from fake CLI")
        return json.loads(line)

    def test_initialize_finish_and_ask_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            events = Path(tmp) / "events.jsonl"
            proc = self._spawn_cli(events)
            try:
                self._send(proc, {"type": "control_request", "request_id": "init-1", "request": {"subtype": "initialize"}})
                init_resp = self._recv(proc)
                self.assertEqual(init_resp["type"], "control_response")
                self.assertEqual(init_resp["response"]["request_id"], "init-1")
                self.assertEqual(init_resp["response"]["subtype"], "success")

                # Finish scenario
                self._send(proc, {
                    "type": "user",
                    "uuid": "u-1",
                    "message": {"role": "user", "content": [{"type": "text", "text": "[E2E:finish:20] smoke"}]},
                })
                rows = []
                while True:
                    row = self._recv(proc)
                    rows.append(row)
                    if row.get("type") == "system" and row.get("state") == "idle":
                        break
                self.assertTrue(any(r.get("type") == "result" and r.get("subtype") == "success" for r in rows))

                # AskUserQuestion scenario
                self._send(proc, {
                    "type": "user",
                    "uuid": "u-2",
                    "message": {"role": "user", "content": [{"type": "text", "text": "[E2E:ask:1] question"}]},
                })
                ask_req = None
                while ask_req is None:
                    row = self._recv(proc)
                    if row.get("type") == "control_request" and row["request"].get("tool_name") == "AskUserQuestion":
                        ask_req = row
                self._send(proc, {
                    "type": "control_response",
                    "response": {
                        "subtype": "success",
                        "request_id": ask_req["request_id"],
                        "response": {"behavior": "allow", "updatedInput": {"answers": {"q": "标准档（推荐）"}}},
                    },
                })
                done_rows = []
                while True:
                    row = self._recv(proc)
                    done_rows.append(row)
                    if row.get("type") == "system" and row.get("state") == "idle":
                        break
                self.assertTrue(any(r.get("type") == "result" and "已按你的选择" in r.get("result", "") for r in done_rows))
                assert proc.stdin is not None
                proc.stdin.close()
                proc.wait(timeout=5)
                logged = [json.loads(line) for line in events.read_text(encoding="utf-8").splitlines() if line.strip()]
                kinds = [e["event"] for e in logged]
                self.assertIn("cli_result", kinds)
                self.assertIn("question_asked", kinds)
                self.assertIn("question_answered", kinds)
            finally:
                if proc.poll() is None:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait(timeout=5)
                for stream in (proc.stdin, proc.stdout, proc.stderr):
                    if stream is not None:
                        stream.close()

    def test_hold_exits_cleanly_on_sigterm(self):
        with tempfile.TemporaryDirectory() as tmp:
            events = Path(tmp) / "events.jsonl"
            proc = self._spawn_cli(events)
            try:
                self._send(proc, {
                    "type": "user",
                    "uuid": "u-hold",
                    "message": {"role": "user", "content": [{"type": "text", "text": "[E2E:hold:30] hold"}]},
                })
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline and not events.is_file():
                    time.sleep(0.02)
                self.assertTrue(events.is_file())
                os.killpg(proc.pid, signal.SIGTERM)
                rc = proc.wait(timeout=5)
                self.assertIn(rc, (143, -signal.SIGTERM))
            finally:
                if proc.poll() is None:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait(timeout=5)
                for stream in (proc.stdin, proc.stdout, proc.stderr):
                    if stream is not None:
                        stream.close()


class ProcessGuardTest(unittest.TestCase):
    """Verify process-group teardown kills children, grandchildren, and detached runner records cleanly."""

    def test_cleanup_stops_process_groups_and_sweeps_detached_runners(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            run_dir = state / "runs" / "job-1"
            run_dir.mkdir(parents=True)
            guard = page_e2e.ProcessGuard(state_dir=state)

            # 1. Spawn a managed group that itself spawns a sleeping grandchild.
            child_pid_file = root / "grandchild.pid"
            leader = guard.spawn(
                "group-test",
                [
                    sys.executable, "-c",
                    f"import pathlib, subprocess, sys, time; "
                    f"p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
                    f"pathlib.Path({str(child_pid_file)!r}).write_text(str(p.pid)); "
                    f"time.sleep(60)",
                ],
            )
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and not child_pid_file.is_file():
                time.sleep(0.02)
            grandchild_pid = int(child_pid_file.read_text(encoding="utf-8").strip())

            # 2. Spawn an independent detached runner recorded in runs/job-1/runner.json.
            detached = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(60)"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            ticks = page_e2e._proc_start_ticks(detached.pid)
            (run_dir / "runner.json").write_text(
                json.dumps({"pid": detached.pid, **({"start_ticks": ticks} if ticks is not None else {})}),
                encoding="utf-8",
            )
            try:
                report = guard.cleanup()
                detached.wait(timeout=5)
                self.assertEqual(report["groups_stopped"], 1)
                self.assertEqual(report["detached_swept"], [detached.pid])
                self.assertEqual(report["survivors"], [])
                self.assertFalse(page_e2e._pid_alive(leader.pid))
                self.assertFalse(page_e2e._pid_alive(grandchild_pid))
                self.assertFalse(page_e2e._pid_alive(detached.pid))
            finally:
                for pid in (leader.pid, grandchild_pid, detached.pid):
                    with contextlib.suppress(ProcessLookupError, PermissionError):
                        os.kill(pid, signal.SIGKILL)


class GatesAndPerfSmokeTest(unittest.TestCase):
    """Verify redline gate evaluation, CLI compare, and tiny real-process perf smoke with zero leftovers."""

    def test_evaluate_gates_passes_and_catches_regressions(self):
        passing = {
            "perf": {
                "state_reconcile": {
                    "write_hook_busy4_us": {"p99": 15.0},
                    "incremental_busy4": {"total_ms": {"max": 180.0}},
                    "full_reconcile": {"chunked_200_02s_busy2": {"chunk_ms": {"max": 420.0}}},
                }
            }
        }
        res_ok = page_e2e.evaluate_gates(passing)
        self.assertTrue(res_ok["passed"])
        self.assertEqual(len(res_ok["checks"]), 3)

        regressed = {
            "perf": {
                "state_reconcile": {
                    "write_hook_busy4_us": {"p99": 150.0},
                    "incremental_busy4": {"total_ms": {"max": 620.0}},
                }
            }
        }
        res_bad = page_e2e.evaluate_gates(regressed)
        self.assertFalse(res_bad["passed"])
        self.assertTrue(all(not c["passed"] for c in res_bad["checks"]))

    def test_small_scale_real_perf_bench_and_compare_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            out1 = Path(tmp) / "run1"
            out2 = Path(tmp) / "run2"
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = page_e2e.main([
                    "perf",
                    "--out", str(out1),
                    "--scratch-dir", tmp,
                    "--records", "60",
                    "--questions", "12",
                    "--rounds", "2",
                    "--skip-full",
                ])
            self.assertEqual(rc, 0)
            rep1 = json.loads((out1 / "baseline.json").read_text(encoding="utf-8"))
            self.assertIn("web_push", rep1["perf"])
            self.assertIn("state_reconcile", rep1["perf"])
            self.assertEqual(rep1["perf"]["web_push"]["records"], 60)
            self.assertGreater(rep1["perf"]["state_reconcile"]["incremental_idle"]["total_ms"]["n"], 0)
            # Duplicate as second report to verify compare subcommand end-to-end.
            out2.mkdir()
            (out2 / "baseline.json").write_text(json.dumps(rep1), encoding="utf-8")
            cmp_buf = io.StringIO()
            with contextlib.redirect_stdout(cmp_buf):
                rc2 = page_e2e.main(["compare", "--before", str(out1 / "baseline.json"), "--after", str(out2 / "baseline.json")])
            self.assertEqual(rc2, 0)
            self.assertIn("Comparison: run1/baseline.json -> run2/baseline.json", cmp_buf.getvalue())


if __name__ == "__main__":
    unittest.main()
