"""Tests for the Covey 2.0 task-line acceptance bench and high-load perf gate (scripts/page_e2e.py)."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
import uuid
from pathlib import Path
from unittest import mock

from covey.core import revisits
from covey.core.jobs import job_path, read_job_record
from covey.core.state import write_json
from support import REPO
from support.checkout import local_checkout
from support.records import write_job

_spec = importlib.util.spec_from_file_location("page_e2e_script", REPO / "scripts" / "page_e2e.py")
page_e2e = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = page_e2e
_spec.loader.exec_module(page_e2e)


def _local_tmp(prefix: str = "covey-page-test-") -> tempfile.TemporaryDirectory:
    """A directory on the host's own disk, where the sandboxes under test would be: not the system's /tmp."""
    return tempfile.TemporaryDirectory(prefix=prefix, dir=str(page_e2e._local_disk_base()))


def _sleeper(*argv: str, env: dict[str, str] | None = None) -> subprocess.Popen:
    """A process of its own group that does nothing for a minute."""
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", *argv], env=env, start_new_session=True,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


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
        with _local_tmp() as tmp:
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

    def test_a_task_told_to_finish_ends_then_and_not_before(self):
        with _local_tmp() as tmp:
            events = Path(tmp) / "events.jsonl"
            proc = self._spawn_cli(events)
            try:
                self._send(proc, {
                    "type": "user",
                    "uuid": "u-told",
                    "message": {"role": "user", "content": [{"type": "text", "text": "[E2E:finish_told:outage-1] wait"}]},
                })
                while self._recv(proc).get("type") != "assistant":  # Its tool call: the task is at work.
                    pass
                time.sleep(0.4)
                self.assertFalse(events.exists())
                page_e2e.told_file(events, "outage-1").touch()
                while (row := self._recv(proc)).get("type") != "result":
                    pass
                self.assertIn("finish_told:outage-1", row["result"])
            finally:
                if proc.poll() is None:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait(timeout=5)
                for stream in (proc.stdin, proc.stdout, proc.stderr):
                    stream.close()

    def test_hold_exits_cleanly_on_sigterm(self):
        with _local_tmp() as tmp:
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
        with _local_tmp() as tmp:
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
        with _local_tmp() as tmp:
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
browser = subprocess.Popen(
    [sys.executable, "-c", "import time; time.sleep(60)"], env={{**os.environ, "HOME": str(scratch / "home")}},
    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
)
ticks = pe._proc_start_ticks(det.pid)
(state / "runs" / "j1" / "runner.json").write_text(
    json.dumps({{"pid": det.pid, "start_ticks": str(ticks)}}), encoding="utf-8",
)
Path({str(ready_file)!r}).write_text(json.dumps({{"child": child.pid, "detached": det.pid, "browser": browser.pid}}), encoding="utf-8")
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
                if not any(page_e2e._pid_alive(pid) for pid in pids.values()) and not scratch.exists():
                    break
                time.sleep(0.05)
            self.assertFalse(page_e2e._pid_alive(pids["child"]), "managed child survived SIGKILL of parent")
            self.assertFalse(page_e2e._pid_alive(pids["detached"]), "detached runner survived SIGKILL of parent")
            self.assertFalse(page_e2e._pid_alive(pids["browser"]), "a process only its environment ties here survived SIGKILL of parent")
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
            with env.as_own_environ():
                page_e2e._seed_isolated_state(env.state_dir, env.topic_id, env.workdir)
            # Model cache must have landed inside isolated xdg-cache, NEVER inside real ~/.cache/covey.
            cached_files = list((env.xdg_cache / "covey").rglob("claude.json"))
            self.assertTrue(cached_files, "expected isolated launch-models/claude.json under xdg-cache")
            after_entries = set(os.listdir(real_cache)) if (real_cache is not None and real_cache.is_dir()) else set()
            self.assertEqual(after_entries - before_entries, set(), "real ~/.cache/covey gained unexpected entries")
        finally:
            env.close()
            shutil.rmtree(scratch, ignore_errors=True)


    def test_nothing_of_the_hosts_covey_reaches_a_sandbox_process(self):
        with _local_tmp() as tmp, mock.patch.dict(os.environ, {"COVEY_LEAK": "1", "LARK_BRIDGE_LEAK": "1", "PYTHONPATH": "/kept"}):
            for env_type in (page_e2e.IsolatedEnv, page_e2e.V2Env):
                env = env_type(Path(tmp), Path(tmp), Path(tmp) / "out")
                try:
                    for got in (env.sandbox_env(), env._bridge_env()):
                        self.assertEqual([key for key in got if key.endswith("_LEAK")], [])
                        for name in ("HOME", "TMPDIR", "XDG_DATA_HOME", "XDG_CACHE_HOME"):
                            self.assertTrue(Path(got[name]).is_relative_to(tmp), name)
                    self.assertEqual(env._bridge_env()["PYTHONPATH"], f"{env.site_dir}{os.pathsep}/kept")
                    with env.as_own_environ():
                        self.assertNotIn("COVEY_LEAK", os.environ)
                    self.assertEqual(os.environ["COVEY_LEAK"], "1")
                finally:
                    env.close()

    def test_either_page_runs_beside_the_page_database_as_in_use(self):
        for env_type in (page_e2e.IsolatedEnv, page_e2e.V2Env):
            with self.subTest(target=env_type.target), _local_tmp() as tmp:
                env, calls = env_type(Path(tmp), Path(tmp), Path(tmp) / "out"), []
                steps = {name: mock.Mock(side_effect=lambda *_a, _name=name, **_k: calls.append(_name))
                         for name in ("_built_page", "_start_page_db", "_start_page", "start_bridge", "_wait_topic_synced")}
                try:
                    with mock.patch.multiple(env, **steps), mock.patch.object(page_e2e, "compiled_prefix", return_value={}):
                        env.start()
                finally:
                    env.close()
                self.assertEqual(calls, ["_built_page", "_start_page_db", "_start_page", "start_bridge", "_wait_topic_synced"])


class V2SandboxTest(unittest.TestCase):
    """``--target v2`` without the browser: its real page database, covey-hub, Bridge and task runner, driven over HTTP."""

    @classmethod
    def setUpClass(cls):
        cls.root = Path(tempfile.mkdtemp(prefix="covey-page-e2e-", dir=str(page_e2e._local_disk_base())))
        cls.addClassCleanup(shutil.rmtree, cls.root, ignore_errors=True)
        os.chmod(cls.root, 0o700)
        (cls.root / "dist-v2").mkdir()
        (cls.root / "dist-v2" / "index.html").write_text("<!doctype html><title>v2 sandbox page</title>", encoding="utf-8")
        copy = local_checkout()  # What the sandbox starts is opened there (support/checkout.py).
        for name, value in (("REPO", copy), ("__file__", str(copy / "scripts" / "page_e2e.py"))):
            patch = mock.patch.object(page_e2e, name, value)
            patch.start()
            cls.addClassCleanup(patch.stop)
        cls.env = page_e2e.V2Env(cls.root, cls.root, cls.root / "out")
        cls.addClassCleanup(cls.env.close)
        cls.env.start()

    @classmethod
    def tearDownClass(cls):
        """Not a case of its own: cases may run in any order and in processes of their own, each with its sandbox."""
        report = cls.env.close()
        if page_e2e.left_behind(report) or report["leftover_killed"]:
            raise AssertionError(f"the sandbox left something behind: {report}")

    def _op(self, kind: str, payload: dict) -> str:
        op_id = f"op_{uuid.uuid4().hex}"
        status, _, _ = page_e2e._http_json(
            self.env.base, "/api/v1/ops", method="POST",
            body={"kind": kind, "target": {"topic_id": self.env.topic_id}, "payload": payload},
            headers={**self.env.api_headers(), "origin": self.env.base, "x-covey-op-id": op_id},
        )
        self.assertEqual(status, 202)
        return op_id

    def _turn(self, job_key: str) -> dict:
        _, _, body = page_e2e._http_json(self.env.base, f"/api/v1/topics/{self.env.topic_id}/turns", headers=self.env.api_headers())
        return next((row for row in body["items"] if row.get("job_key") == job_key), {})

    def _wait_turn(self, job_key: str, status: str) -> dict:
        return page_e2e._wait_condition(lambda: (row := self._turn(job_key)).get("status") == status and row,
                                        timeout_s=45.0, interval_s=0.1, label=f"{job_key} {status}")

    def _hold(self) -> tuple[str, str, int]:
        """A long task running on the page: its job key, number and CLI pid."""
        mark = len(self.env.read_events())
        job_key = "web-" + self._op("say", {"text": "[E2E:hold:120] 长任务"})
        cli = page_e2e._wait_cli_event(self.env, mark, "cli_running")
        return job_key, str(self._wait_turn(job_key, "running")["job_id"]), int(cli["pid"])

    def _assert_stopped(self, job_key: str, cli_pid: int) -> None:
        self._wait_turn(job_key, "cancelled")
        page_e2e._wait_condition(lambda: not page_e2e._pid_alive(cli_pid), timeout_s=15.0, label="the task's CLI gone")

    def test_everything_is_served_from_inside_the_sandbox(self):
        self.assertTrue((self.env.page_dir / "state" / "covey.sqlite").is_file())
        self.assertTrue(self.env.page_dir.is_relative_to(self.env.local_home_root))
        self.assertFalse((page_e2e._real_passwd_home() / ".local/state/covey/page" / self.env.bot_id).exists())
        self.assertNotIn("COVEY_WEB_CONFIG", self.env._bridge_env())
        with contextlib.closing(urllib.request.build_opener(urllib.request.ProxyHandler({})).open(self.env.base + "/", timeout=10)) as resp:
            self.assertIn(b"v2 sandbox page", resp.read())

    @contextlib.contextmanager
    def _no_bridge(self):
        self.env.stop_bridge()
        try:
            yield
        finally:
            self.env.start_bridge()  # The other cases need one.

    def _done(self) -> tuple[str, int]:
        """A turn that is over: its job key and number."""
        job_key = "web-" + self._op("say", {"text": "[E2E:finish:20:earlier] 先做的"})
        return job_key, int(self._wait_turn(job_key, "done")["job_id"])

    def _waiting_in_the_topic(self, asked: tuple[str, int], failed: tuple[str, int]) -> tuple[Path, str]:
        """What a stop of the topic puts away, in turns with the numbers of ``asked`` and ``failed`` (``_done``), in their place: a
        question that waits for the owner, a failed turn whose retry is due and a 到点回来看 to come. The question's file and the failed
        turn's key."""
        state, topic, chat, token = self.env.state_dir, self.env.topic_id, self.env.chat_id, "e2estop" + uuid.uuid4().hex[:9]
        with self.env.as_own_environ():
            for job_key, _ in (asked, failed):
                job_path(state, job_key).unlink()  # An end is not written over (core/jobs.py merge_job_record).
            write_job(state, f"asked-{token}", job_id=asked[1], topic_id=topic, chat_id=chat, status="waiting_user", backend="claude",
                      message_id=f"asked-{token}")
            question = state / "questions" / f"{token}.json"
            write_json(question, {
                "token": token, "chat_id": chat, "topic_id": topic, "status": "pending", "created_at": time.time(),
                "job_id": asked[1], "job_key": f"asked-{token}",
                "questions": [{"id": "q1", "header": "库", "question": "用哪个库？", "options": [{"label": "A", "description": ""}]}]})
            write_job(state, f"failed-{token}", job_id=failed[1], topic_id=topic, chat_id=chat, status="failed", backend="claude",
                      message_id=f"failed-{token}", user_text="[E2E:finish:20:again] 重试", auto_retry_state="pending",
                      auto_retry_at=time.time(), auto_retry_attempt=1, auto_retry_kind="rate_limited")
        self._arm_revisit()
        return question, f"failed-{token}"

    def _arm_revisit(self) -> None:
        topic, chat = self.env.topic_id, self.env.chat_id
        with self.env.as_own_environ():
            revisits.change(self.env.state_dir, topic, lambda record: revisits.armed(
                topic, chat, {"minutes": 60, "look": "看看"}, by="k", round_=1, now=time.time()))

    def _revisit_waits(self) -> bool:
        with self.env.as_own_environ():
            return revisits.read(self.env.state_dir, self.env.topic_id).get("state") == revisits.PENDING

    def test_stop_given_while_no_bridge_runs_ends_the_task_and_the_next_bridge_does_the_rest(self):
        asked, failed = self._done(), self._done()
        job_key, number, cli_pid = self._hold()
        with self._no_bridge():
            question, failed_key = self._waiting_in_the_topic(asked, failed)
            op_id = self._op("stop", {"target_job_id": number})
            self._assert_stopped(job_key, cli_pid)  # The task and the page of it, with no Bridge at all.
            self.assertEqual(self.env.op_record(op_id)["state"], "accepted")
            self.assertEqual(json.loads(question.read_text(encoding="utf-8"))["status"], "pending")
            jobs = set(os.listdir(self.env.state_dir / "jobs"))
            again = self._op("stop", {"target_job_id": number})  # Of a task that has ended: nothing more to tell its runner.
        for each in (op_id, again):
            self.env.wait_op_done(each, timeout_s=20.0)
        # The retry and the 到点回来看 the new Bridge may have put away by itself first, as the topic has a later turn, stopped.
        self.assertTrue(self.env.op_message(op_id).startswith(f"#{number} 已经停下；等你的题已收起"), self.env.op_message(op_id))
        put_away = json.loads(question.read_text(encoding="utf-8"))
        self.assertEqual((put_away["status"], put_away["cancel_reason"]), ("cancelled", "web_stop"))
        with self.env.as_own_environ():
            self.assertEqual(read_job_record(job_path(self.env.state_dir, failed_key))["auto_retry_state"], "cancelled")
        self.assertFalse(self._revisit_waits())
        self.assertEqual(self._turn(job_key)["status"], "cancelled")
        self.assertEqual(set(os.listdir(self.env.state_dir / "jobs")), jobs)  # Nothing went on by itself.

    def test_a_stop_taken_after_the_next_turn_began_leaves_that_turn_alone(self):
        """The Bridge that comes back starts what was queued behind the stopped task, and may take the stop only then."""
        job_key, number, cli_pid = self._hold()
        mark = len(self.env.read_events())
        behind = "web-" + self._op("say", {"text": "[E2E:hold:120] 排在后面的", "delivery": "queue"})
        self._wait_turn(behind, "queued")
        with self._no_bridge():
            first = self._op("stop", {"target_job_id": number})
            self._assert_stopped(job_key, cli_pid)
        later = page_e2e._wait_cli_event(self.env, mark, "cli_running")
        after = str(self._wait_turn(behind, "running")["job_id"])
        self.env.wait_op_done(first, timeout_s=20.0)
        self.assertTrue(self.env.op_message(first).startswith(f"#{number} 已经停下"), self.env.op_message(first))
        self._arm_revisit()  # The later turn's.
        late = self._op("stop", {"target_job_id": number})
        self.env.wait_op_done(late, timeout_s=20.0)
        self.assertEqual(self.env.op_message(late), f"#{number} 已经停下")
        self.assertTrue(self._revisit_waits())
        self.assertTrue(page_e2e._pid_alive(int(later["pid"])))
        self.assertEqual(self._turn(behind)["status"], "running")
        self._op("stop", {"target_job_id": after})
        self._assert_stopped(behind, int(later["pid"]))
        page_e2e._wait_condition(lambda: not self._revisit_waits(), timeout_s=15.0, label="the later turn's own stop puts it away")

    def test_a_hub_handing_over_with_no_bridge_running_first_sees_its_stop_to_the_task(self):
        job_key, number, cli_pid = self._hold()
        with self._no_bridge():
            self._op("stop", {"target_job_id": number})
            first = self.env.drain_hub()
            try:
                self.env.start_hub()
                self.assertEqual(first.wait(timeout=15.0), 0)
            finally:
                self.env.guard.stop_group(first)
            self._assert_stopped(job_key, cli_pid)

    def test_a_queued_message_taken_back_while_no_bridge_runs_waits_for_the_next(self):
        job_key, number, cli_pid = self._hold()
        queued = "web-" + self._op("say", {"text": "[E2E:finish:220:queued] 排队的", "delivery": "queue"})
        behind = str(self._wait_turn(queued, "queued")["job_id"])
        with self._no_bridge():
            op_id = self._op("stop", {"job_id": behind})
            time.sleep(1.0)
            self.assertEqual(self.env.op_record(op_id)["state"], "accepted")
            self.assertTrue(page_e2e._pid_alive(cli_pid))  # And the running one goes on.
        self.env.wait_op_done(op_id, timeout_s=20.0)
        self._wait_turn(queued, "cancelled")
        self._op("stop", {"target_job_id": number})
        self._assert_stopped(job_key, cli_pid)

    def test_stop_outlives_the_hub_that_took_it(self):
        job_key, number, cli_pid = self._hold()
        self._op("stop", {"target_job_id": number})
        first = self.env.drain_hub()
        try:
            self.env.start_hub()
            self.assertEqual(first.wait(timeout=15.0), 0)
        finally:
            self.env.guard.stop_group(first)
        self.assertNotEqual(self.env.hub_proc.pid, first.pid)
        self._assert_stopped(job_key, cli_pid)


class StopTimingTest(unittest.TestCase):
    """What a stop trial writes down, with real processes and a page that is slow to say so."""

    def setUp(self):
        self.procs: list[subprocess.Popen] = []
        self.addCleanup(self._kill)
        self.ui, self.env = mock.Mock(), mock.Mock()
        self.trials = page_e2e.Trials(self.env, self.ui, 0.0)
        for name in ("shot", "hold", "_runner_pid"):
            patch = mock.patch.object(self.trials, name)
            patch.start()
            self.addCleanup(patch.stop)

    def _kill(self) -> None:
        for proc in self.procs:
            proc.kill()
            proc.wait()

    def _run_task(self) -> None:
        """The CLI and task runner of the next trial, in place of the last one's."""
        self._kill()
        self.procs = [_sleeper(), _sleeper()]
        self.trials.hold.return_value = ("web-op1", self.procs[0].pid)
        self.trials._runner_pid.return_value = self.procs[1].pid

    def _slow_page(self) -> None:
        def _click(at_click=None):
            clicked = time.monotonic()
            self._kill()
            return clicked, {"mono": time.monotonic(), "op_id": "op1"}

        def _late(*_args, **_kwargs) -> float:
            time.sleep(0.8)
            return time.monotonic()

        self.ui.stop.side_effect = _click
        self.ui.wait_stopped.side_effect = _late

    def test_exits_are_timed_apart_from_what_the_page_shows(self):
        for step, prefix in ((self.trials.stop, "stop."), (self.trials.stop_settled, "stop.settled_")):
            with self.subTest(step=prefix):
                self._run_task()
                self._slow_page()
                step(1)
                got = {name: self.trials.samples[prefix + name] for name in ("display", "runner_exit", "runner_process_exit")}
                self.assertGreaterEqual(got["display"][0], 800.0)
                self.assertLess(got["runner_exit"][0], 600.0)
                self.assertLess(got["runner_process_exit"][0], 600.0)

    def test_a_click_that_fails_calls_off_the_switch_it_began(self):
        def _click(at_click):
            at_click()
            raise RuntimeError("the page refused")

        self._run_task()
        self.ui.stop.side_effect = _click
        self.env.bridge_proc.pid = self.procs[1].pid
        with self.assertRaisesRegex(RuntimeError, "the page refused"):
            self.trials.stop_then_switch(3)  # The longest delay after the click.
        time.sleep(0.3)
        self.assertIsNone(self.procs[1].poll(), "the Bridge of the next trial got this one's signal")


class LeftoverAuditTest(unittest.TestCase):
    def test_finds_a_process_of_the_sandbox_and_a_listening_port(self):
        with _local_tmp() as tmp, socket.socket() as server:
            server.bind(("127.0.0.1", 0))
            server.listen()
            port = server.getsockname()[1]
            child = _sleeper(tmp)
            try:
                found = page_e2e.audit_leftovers([Path(tmp)], port, timeout_s=0.0)
            finally:
                child.kill()
                child.wait()
            self.assertEqual(([row["pid"] for row in found["leftover_processes"]], found["port_still_listening"]), ([child.pid], True))
            server.close()
            found = page_e2e.audit_leftovers([Path(tmp)], port, timeout_s=2.0)
            self.assertEqual(found, {"leftover_processes": [], "port_still_listening": False})

    def test_a_sandbox_named_through_a_link_is_searched_for_by_both_names(self):
        with _local_tmp() as tmp:
            real, link = Path(tmp) / "real", Path(tmp) / "link"
            real.mkdir()
            link.symlink_to(real)
            child = _sleeper(env={**os.environ, "HOME": str(real / "home")})
            try:
                found = page_e2e.audit_leftovers([link], page_e2e.free_port(), timeout_s=0.0)
                self.assertEqual([row["pid"] for row in found["leftover_processes"]], [child.pid])
                self.assertEqual(page_e2e.kill_processes_naming([link]), [child.pid])
                child.wait(timeout=5)
            finally:
                child.kill()
                child.wait()

    def test_a_checkout_without_compiled_code_is_compiled_in_the_sandbox_only(self):
        with _local_tmp() as tmp:
            repo, scratch = Path(tmp) / "repo", Path(tmp) / "scratch"
            for name in ("bin/a.py", "scripts/b.py", "covey/core/c.py", "covey/app/unified.py"):
                (repo / name).parent.mkdir(parents=True, exist_ok=True)
                (repo / name).write_text("X = 1\n", encoding="utf-8")
            guard = page_e2e.ProcessGuard()
            with mock.patch.object(page_e2e, "REPO", repo):
                env = page_e2e.compiled_prefix(scratch, guard)
                self.assertEqual(guard._groups, [])
                self.assertEqual(env, {"PYTHONPYCACHEPREFIX": str(scratch / "pycache")})
                self.assertEqual(sorted(path.name.split(".")[0] for path in scratch.rglob("*.pyc")), ["a", "b", "c", "unified"])
                self.assertEqual(list(repo.rglob("*.pyc")), [])
                in_place = repo / "covey" / "app" / "__pycache__" / f"unified.{sys.implementation.cache_tag}.pyc"
                in_place.parent.mkdir()
                in_place.touch()
                self.assertEqual(page_e2e.compiled_prefix(scratch, guard), {}, "a release's own compiled code is used as it is")

    def test_words_are_compared_as_each_page_sends_them(self):
        self.assertEqual(page_e2e.OldPage.as_typed(r"\[E2E:finish\] a\b"), r"[E2E:finish] a\b")
        self.assertEqual(page_e2e.V2Page.as_typed(r"\[E2E\]"), r"\[E2E\]")

    def test_a_missing_v2_build_is_said_before_anything_starts(self):
        with _local_tmp("covey-page-e2e-") as tmp:
            env = page_e2e.V2Env(Path(tmp), Path(tmp), Path(tmp) / "out")
            try:
                with self.assertRaisesRegex(SystemExit, "dist-v2/index.html"):
                    env.start()
                self.assertEqual((env.guard._groups, env.guard._reaper_proc, env.state_dir.exists()), ([], None, False))
            finally:
                env.close()


class GatesAndPerfSmokeTest(unittest.TestCase):
    """Verify redline gate evaluation, CLI compare, and tiny real-process perf smoke with zero leftovers."""

    @staticmethod
    def _e2e(**samples: list[float]) -> dict:
        """The buckets the gates read, 80 ms everywhere but where ``samples`` (``stop_display=[...]``) says otherwise."""
        read = {"stop": ("display",), "say": ("enqueue", "accept"), "answer": ("accept", "converged"), "finish": ("display",),
                "restart": ("stopped_while_down",)}
        return {"target": "old", **{
            name: {f"{metric}_ms": page_e2e.summarize(samples.get(f"{name}_{metric}", [80.0] * 20)) for metric in metrics}
            for name, metrics in read.items()
        }}

    def test_evaluate_gates_passes_and_catches_regressions(self):
        passing = {
            "e2e": self._e2e(stop_display=[3200.0] * 20),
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
        self.assertEqual([c["name"] for c in res_ok["e2e_targets"] if not c["passed"]], ["stop_p50_ms"])
        self.assertFalse(res_ok["e2e_targets_enforced"])

        v2_missed = {**passing, "e2e": {**passing["e2e"], "target": "v2"}}
        res_v2 = page_e2e.evaluate_gates(v2_missed)
        self.assertFalse(res_v2["passed"])
        self.assertTrue(res_v2["e2e_targets_enforced"])

        for left, passed in (([], True), ([{"pid": 7, "argv": "covey_runner"}], False)):
            cleanup = {"survivors": [], "leftover_processes": left, "port_still_listening": False}
            res_left = page_e2e.evaluate_gates({**passing, "e2e": {**passing["e2e"], "cleanup": cleanup}})
            self.assertEqual(res_left["passed"], passed)

        for failure, passed in (("", True), ("TimeoutError: 已停", False)):
            res_failure = page_e2e.evaluate_gates({**passing, "e2e": {**passing["e2e"], "failure": failure}})
            self.assertEqual(res_failure["passed"], passed)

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

    def test_a_target_without_samples_is_missed(self):
        e2e = {**self._e2e(finish_display=[]), "target": "v2"}
        gates = page_e2e.evaluate_gates({"e2e": e2e})
        self.assertFalse(gates["passed"])
        self.assertEqual([(c["name"], c["actual"]) for c in gates["e2e_targets"] if not c["passed"]],
                         [("finish_display_p50_ms", None), ("finish_display_p90_ms", None)])
        host = {"commit": "abc", "loadavg": [0.0]}
        self.assertIn("no samples", page_e2e._format_summary_text({"host": host, "e2e": e2e, "gates": gates}))

    def test_a_stop_with_no_bridge_is_held_to_the_same_limits_on_the_page_that_can_do_it(self):
        slow = self._e2e(restart_stopped_while_down=[2600.0] * 20)
        missed = [c["name"] for c in page_e2e.evaluate_gates({"e2e": {**slow, "target": "v2"}})["e2e_targets"] if not c["passed"]]
        self.assertEqual(missed, ["offline_stop_p50_ms"])
        self.assertNotIn("offline_stop_p50_ms", [c["name"] for c in page_e2e.evaluate_gates({"e2e": slow})["e2e_targets"]])

    def test_the_slowest_of_a_few_samples_is_held_to_the_p90_limit(self):
        for slow_ones, samples in (([], [80.0, 90.0, 2900.0]), (["say_enqueue_p90_ms"], [80.0, 90.0, 3100.0]), ([], [80.0] * 19 + [3100.0])):
            gates = page_e2e.evaluate_gates({"e2e": self._e2e(say_enqueue=samples)})
            self.assertEqual([c["name"] for c in gates["e2e_targets"] if not c["passed"]], slow_ones, samples)

    def test_what_a_run_leaves_behind_fails_it_without_enforced_gates(self):
        clean = {"survivors": [], "leftover_processes": [], "port_still_listening": False}
        before = [signal.getsignal(number) for number in (signal.SIGTERM, signal.SIGINT)]
        for changed, code in (({}, 0), ({"leftover_processes": [{"pid": 7, "argv": "covey_runner"}]}, 1),
                              ({"port_still_listening": True}, 1), ({"survivors": [7]}, 1)):
            with self.subTest(changed=changed), _local_tmp() as tmp, contextlib.redirect_stdout(io.StringIO()):
                result = {**self._e2e(), "failure": "", "cleanup": {**clean, **changed}}
                with mock.patch.object(page_e2e, "run_e2e", return_value=result):
                    self.assertEqual(page_e2e.main(["e2e", "--build", tmp, "--out", tmp]), code)
        self.assertEqual([signal.getsignal(number) for number in (signal.SIGTERM, signal.SIGINT)], before)

    def test_small_scale_real_perf_bench_and_compare_cli(self):
        with _local_tmp() as tmp:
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
