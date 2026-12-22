"""Tests for the Covey 2.0 task-line acceptance bench and high-load perf gate (scripts/page_e2e.py)."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from support import REPO
from support.checkout import local_checkout

_spec = importlib.util.spec_from_file_location("page_e2e_script", REPO / "scripts" / "page_e2e.py")
page_e2e = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = page_e2e
_spec.loader.exec_module(page_e2e)


class FakeCliProtocolTest(unittest.TestCase):
    """Verify the deterministic stream-json CLI fixture handles initialize, finish, AskUserQuestion, and SIGTERM."""

    def _spawn_cli(self, events_path: Path) -> subprocess.Popen:
        return subprocess.Popen(
            [sys.executable, "-B", str(local_checkout() / "scripts" / "page_e2e.py"), "_fake_cli", str(events_path)],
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

    def test_sweep_detached_runners_checks_string_start_ticks_against_pid_reuse(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            run_dir = state / "runs" / "job-str-tick"
            run_dir.mkdir(parents=True)
            victim = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(60)"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            try:
                ticks = page_e2e._proc_start_ticks(victim.pid)
                self.assertIsNotNone(ticks)
                # Real core writes start_ticks as a decimal string; a mismatched string tick must NOT kill victim.
                (run_dir / "runner.json").write_text(
                    json.dumps({"pid": victim.pid, "start_ticks": str(ticks + 99999)}),
                    encoding="utf-8",
                )
                self.assertEqual(page_e2e.sweep_detached_runners_in(state), [])
                self.assertTrue(page_e2e._pid_alive(victim.pid))

                # Matching string tick MUST terminate victim.
                (run_dir / "runner.json").write_text(
                    json.dumps({"pid": victim.pid, "start_ticks": str(ticks)}),
                    encoding="utf-8",
                )
                self.assertEqual(page_e2e.sweep_detached_runners_in(state), [victim.pid])
                victim.wait(timeout=5)
                self.assertFalse(page_e2e._pid_alive(victim.pid))
            finally:
                if victim.poll() is None:
                    with contextlib.suppress(ProcessLookupError, PermissionError):
                        os.killpg(victim.pid, signal.SIGKILL)
                    victim.wait(timeout=5)

    def test_sigkill_parent_triggers_reaper_cleanup_with_zero_orphans(self):
        base = page_e2e._local_disk_base()
        scratch = Path(tempfile.mkdtemp(prefix="covey-page-e2e-kill9-", dir=str(base)))
        os.chmod(scratch, 0o700)
        ready_file = Path(tempfile.mkdtemp(prefix="covey-kill9-info-", dir=str(base))) / "pids.json"
        script = f"""
import importlib.util, json, os, subprocess, sys, time
from pathlib import Path
spec = importlib.util.spec_from_file_location("pe", {str(local_checkout() / "scripts" / "page_e2e.py")!r})
pe = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = pe
spec.loader.exec_module(pe)
scratch = Path({str(scratch)!r})
state = scratch / "state"
(state / "runs" / "j1").mkdir(parents=True, exist_ok=True)
guard = pe.ProcessGuard(state_dir=state, manifest_path=scratch / pe.MANIFEST_NAME, scratch_dir=scratch)
guard.start_reaper()
child = guard.spawn("fake-node", [sys.executable, "-c", "import time; time.sleep(60)"])
det = subprocess.Popen(
    [sys.executable, "-c", "import time; time.sleep(60)"],
    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
)
ticks = pe._proc_start_ticks(det.pid)
(state / "runs" / "j1" / "runner.json").write_text(
    json.dumps({{"pid": det.pid, "start_ticks": str(ticks)}}), encoding="utf-8",
)
Path({str(ready_file)!r}).write_text(json.dumps({{"child": child.pid, "detached": det.pid}}), encoding="utf-8")
time.sleep(60)
"""
        parent = subprocess.Popen(
            [sys.executable, "-B", "-c", script],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        pids: dict = {}
        try:
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline and not ready_file.is_file():
                time.sleep(0.05)
            self.assertTrue(ready_file.is_file(), "test parent did not report spawned pids")
            pids = json.loads(ready_file.read_text(encoding="utf-8"))
            self.assertTrue(page_e2e._pid_alive(pids["child"]))
            self.assertTrue(page_e2e._pid_alive(pids["detached"]))

            # Hard-kill parent with SIGKILL so finally blocks cannot run; pipe-EOF reaper must clean everything.
            os.kill(parent.pid, signal.SIGKILL)
            parent.wait(timeout=5)
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                if (not page_e2e._pid_alive(pids["child"])
                        and not page_e2e._pid_alive(pids["detached"])
                        and not scratch.exists()):
                    break
                time.sleep(0.05)
            self.assertFalse(page_e2e._pid_alive(pids["child"]), "managed child survived SIGKILL of parent")
            self.assertFalse(page_e2e._pid_alive(pids["detached"]), "detached runner survived SIGKILL of parent")
            self.assertFalse(scratch.exists(), "scratch dir survived SIGKILL of parent")
        finally:
            if parent.poll() is None:
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(parent.pid, signal.SIGKILL)
                parent.wait(timeout=5)
            for pid in pids.values():
                if isinstance(pid, int):
                    with contextlib.suppress(ProcessLookupError, PermissionError):
                        os.killpg(pid, signal.SIGKILL)
            shutil.rmtree(scratch, ignore_errors=True)
            shutil.rmtree(ready_file.parent, ignore_errors=True)

    def test_cleanup_cli_sweeps_stale_manifest_from_dead_owner(self):
        base = Path(tempfile.mkdtemp(prefix="covey-sweep-root-", dir=str(page_e2e._local_disk_base())))
        scratch = base / "covey-page-e2e-stale1"
        state = scratch / "state"
        (state / "runs" / "r1").mkdir(parents=True)
        orphan = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            ticks = page_e2e._proc_start_ticks(orphan.pid)
            (scratch / page_e2e.MANIFEST_NAME).write_text(
                json.dumps({
                    "owner_pid": 99999999,
                    "owner_start_ticks": 1,
                    "state_dir": str(state),
                    "scratch": str(scratch),
                    "keep_scratch": False,
                    "extra_dirs": [],
                    "groups": [{"label": "orphan", "pgid": orphan.pid, "start_ticks": ticks}],
                }),
                encoding="utf-8",
            )
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = page_e2e.main(["cleanup", "--scratch-dir", str(base)])
            self.assertEqual(rc, 0)
            orphan.wait(timeout=5)
            self.assertFalse(page_e2e._pid_alive(orphan.pid))
            self.assertFalse(scratch.exists())
        finally:
            if orphan.poll() is None:
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(orphan.pid, signal.SIGKILL)
                orphan.wait(timeout=5)
            shutil.rmtree(base, ignore_errors=True)


class IsolationGuardTest(unittest.TestCase):
    """Verify HOME and XDG cache isolation holds even when scratch is requested on tmpfs (/dev/shm)."""

    def test_seed_and_local_roots_never_touch_real_home_cache(self):
        real_home = page_e2e._real_passwd_home()
        real_cache = (real_home / ".cache" / "covey") if real_home is not None else None
        before_entries = set(os.listdir(real_cache)) if (real_cache is not None and real_cache.is_dir()) else set()

        shm_base = Path("/dev/shm") if Path("/dev/shm").is_dir() else Path(tempfile.gettempdir())
        scratch = Path(tempfile.mkdtemp(prefix="covey-page-iso-", dir=str(shm_base)))
        os.chmod(scratch, 0o700)
        out = scratch / "out"
        env = page_e2e.IsolatedEnv(scratch, scratch, out)
        try:
            page_e2e._isolated_home_dirs(env.local_home_root)
            for folder in (env.state_dir, env.workdir, env.lock_root, env.data_home, env.claude_cfg):
                folder.mkdir(parents=True, exist_ok=True, mode=0o700)
            bridge_env = env._bridge_env()
            page_e2e._assert_isolated_local_roots(bridge_env, env.local_home_root)
            seed_updates = {
                "HOME": str(env.home_dir),
                "XDG_STATE_HOME": str(env.xdg_state),
                "XDG_CACHE_HOME": str(env.xdg_cache),
                "XDG_CONFIG_HOME": str(env.xdg_config),
                "COVEY_DATA_HOME": str(env.data_home),
                "COVEY_LOCK_ROOT": str(env.lock_root),
                "COVEY_EXTENSIONS": "",
            }
            with page_e2e._scoped_environ(seed_updates):
                page_e2e._seed_isolated_state(env.state_dir, env.topic_id, env.workdir)
            # Model cache must have landed inside isolated xdg-cache, NEVER inside real ~/.cache/covey.
            cached_files = list((env.xdg_cache / "covey").rglob("claude.json"))
            self.assertTrue(cached_files, "expected isolated launch-models/claude.json under xdg-cache")
            after_entries = set(os.listdir(real_cache)) if (real_cache is not None and real_cache.is_dir()) else set()
            self.assertEqual(after_entries - before_entries, set(), "real ~/.cache/covey gained unexpected entries")
        finally:
            env.close()
            shutil.rmtree(scratch, ignore_errors=True)


class GatesAndPerfSmokeTest(unittest.TestCase):
    """Verify redline gate evaluation, CLI compare, and tiny real-process perf smoke with zero leftovers."""

    def test_evaluate_gates_passes_and_catches_regressions(self):
        passing = {
            "e2e": {
                "target": "old",
                "stop": {"display_ms": {"p50": 3200.0, "p90": 4500.0}},
                "say": {"accept_ms": {"p50": 80.0, "p90": 110.0}},
            },
            "perf": {
                "state_reconcile": {
                    "write_hook_busy4_us": {"p99": 15.0},
                    "incremental_busy4": {"total_ms": {"max": 180.0}},
                    "full_reconcile": {"chunked_200_02s_busy2": {"chunk_ms": {"max": 420.0}}},
                }
            },
        }
        res_ok = page_e2e.evaluate_gates(passing)
        self.assertTrue(res_ok["passed"])
        self.assertEqual(len(res_ok["checks"]), 3)
        self.assertEqual(len(res_ok["e2e_targets"]), 4)
        self.assertFalse(res_ok["e2e_targets_enforced"])

        v2_missed = {**passing, "e2e": {**passing["e2e"], "target": "v2"}}
        res_v2 = page_e2e.evaluate_gates(v2_missed)
        self.assertFalse(res_v2["passed"])
        self.assertTrue(res_v2["e2e_targets_enforced"])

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
