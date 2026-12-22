"""Who starts the 状态服务 and how (service/state_host.py, docs/state-service.md): the release a manifest runs and its lock
directory, what holds a start back (the stop mark, the damaged mark, newer tables, the exits it wrote down), a launcher
that starts it, replaces it only by a newer version and waits for every process it started; the Manager's pass, the
Bridge's look, ``covey doctor``'s row, the switch of the lock directory and the ``covey state`` entry."""
from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from support import REPO
from support.checkout import local_checkout
from support.processes import leftover_check
from support.state_service import Home

from covey.core import home as core_home
from covey.service import doctor, manager, memguard, state_host
from covey.state import client, db, fs, place, version

setUpModule, tearDownModule = leftover_check(timeout=5)


def _local_home(test: unittest.TestCase) -> Home:
    """Keep local-disk service tests off network mounts even when TMPDIR points to NFS."""
    if fs.inspect(tempfile.gettempdir()).tier != "network":
        return Home(test)
    local_dir = next(
        (cand for cand in ("/dev/shm", "/var/tmp", "/tmp") if os.path.isdir(cand) and fs.inspect(cand).tier != "network"),
        None,
    )
    if local_dir is None:
        return Home(test)
    orig_td = tempfile.TemporaryDirectory
    with mock.patch(
        "support.state_service.tempfile.TemporaryDirectory",
        side_effect=lambda *a, **kw: orig_td(*a, dir=kw.pop("dir", local_dir), **kw),
    ):
        return Home(test)

BRIDGE = Path(REPO) / "bin" / "covey_bridge.py"


def manifest(state_dir: Path, desired: str = "running", entry: Path = BRIDGE, environment: dict | None = None) -> dict:
    return {"id": "s1", "state_dir": str(state_dir), "desired_state": desired, "generation": 1,
            "command": [sys.executable, "-B", str(entry), "--profile", "p"], "environment": environment or {}}


class TargetTest(unittest.TestCase):
    def test_the_release_and_lock_directory_of_the_bridge_the_manifest_runs(self):
        found = state_host.target_of(manifest(Path("/s")), {"COVEY_LOCK_ROOT": "/locks", "PATH": "/bin", "SECRET": "x"})
        self.assertEqual(found, state_host.Target(Path("/s"), Path(REPO), sys.executable, "/locks", (("PATH", "/bin"),)))
        self.assertIsNone(state_host.target_of(manifest(Path("/s")), {}).lock_root)

    def test_none_for_a_service_not_meant_to_run_or_a_release_without_the_state_service(self):
        self.assertIsNone(state_host.target_of(manifest(Path("/s"), desired="stopped"), {}))
        self.assertIsNone(state_host.target_of(manifest(Path("/s"), entry=Path("/x/fake_bridge.py")), {}))
        with tempfile.TemporaryDirectory() as tmp:
            old = Path(tmp) / "releases" / "old"
            (old / "bin").mkdir(parents=True)
            (old / "bin" / "covey_bridge.py").write_text("", encoding="utf-8")
            self.assertEqual(state_host.release_numbers(old), {})
            self.assertIsNone(state_host.target_of(manifest(Path("/s"), entry=old / "bin" / "covey_bridge.py"), {}))
        self.assertEqual(state_host.release_numbers(Path(REPO)),
                         {"SERVICE_VERSION": version.SERVICE_VERSION, "SCHEMA_VERSION": version.SCHEMA_VERSION,
                          "CLIENT_PROTO": version.CLIENT_PROTO}, "read as text: the numbers of version.py")


class HoldTest(unittest.TestCase):
    def setUp(self):
        self.home = _local_home(self)
        self.home.folder.mkdir(mode=0o700)
        self.target = state_host.Target(self.home.state, local_checkout(), sys.executable, str(self.home.locks), ())

    def exits(self, *items: tuple[int, float]) -> None:
        place.save(place.exit_path(str(self.home.locks), self.home.key),
                   {"exits": [{"code": code, "at": at, "why": f"exit {code}"} for code, at in items]})

    def test_the_marks_and_newer_tables_hold_it(self):
        self.assertEqual(state_host.hold(self.target, 1000.0), ("", 0))
        place.save(self.home.folder / place.META, {"schema_version": version.SCHEMA_VERSION + 1})
        self.assertIn("newer than", state_host.hold(self.target, 1000.0)[0])
        place.save(self.home.folder / place.META, {"schema_version": version.SCHEMA_VERSION})
        place.save(self.home.folder / place.CORRUPT, {"error": "malformed"})
        self.assertIn("damaged", state_host.hold(self.target, 1000.0)[0])
        place.save(self.home.folder / place.STOPPED, {"at": 1})
        self.assertIn("covey state stop", state_host.hold(self.target, 1000.0)[0])

    def test_a_lost_lock_is_taken_again_at_once_until_three_within_thirty_seconds(self):
        self.exits((75, 990.0), (75, 995.0))
        self.assertEqual(state_host.hold(self.target, 1000.0), ("", 0))
        self.exits((75, 960.0), (75, 980.0), (75, 995.0))
        self.assertEqual(state_host.hold(self.target, 1000.0), ("", 0), "three, but over more than thirty seconds")
        self.exits((75, 980.0), (75, 990.0), (75, 995.0))
        why, until = state_host.hold(self.target, 995.5)
        self.assertIn("lost 3 times", why)
        self.assertEqual(until, 995.0 + state_host.BACKOFF[0])
        self.assertEqual(state_host.hold(self.target, 995.0 + state_host.BACKOFF[0]), ("", 0), "expired backoff lifts")
        self.assertEqual(state_host.hold(self.target, 1000.0), ("", 0), "past backoff lifts well before RECENT")
        self.exits(*[(75, 980.0 + number) for number in range(8)])
        self.assertEqual(state_host.hold(self.target, 1000.0)[1], 987.0 + state_host.BACKOFF[-1])
        self.assertEqual(state_host.hold(self.target, 987.0 + state_host.BACKOFF[-1]), ("", 0))

    def test_a_full_disk_waits_and_other_failures_back_off_by_their_streak(self):
        self.exits((76, 990.0), (73, 995.0))
        self.assertEqual(state_host.hold(self.target, 1000.0)[1], 995.0 + state_host.FULL_WAIT)
        self.assertEqual(state_host.hold(self.target, 995.0 + state_host.FULL_WAIT), ("", 0), "full-disk wait expires")
        self.assertEqual(state_host.hold(self.target, 995.0 + state_host.FULL_WAIT + 5), ("", 0))
        self.exits((1, 990.0), (1, 995.0))
        why, until = state_host.hold(self.target, 996.0)
        self.assertIn("exited 1 2 times", why)
        self.assertEqual(until, 995.0 + state_host.BACKOFF[1])
        self.assertEqual(state_host.hold(self.target, 995.0 + state_host.BACKOFF[1]), ("", 0))
        self.assertEqual(state_host.hold(self.target, 1000.0), ("", 0))
        self.assertEqual(state_host.hold(self.target, 996.0, include_exits=False), ("", 0), "hard-only ignores exits")
        self.exits((1, 1000.0 - state_host.RECENT - 1))
        self.assertEqual(state_host.hold(self.target, 1000.0), ("", 0), "an old exit says nothing of now")

    def test_fenced_exit_78_uses_independent_long_backoff_ladder(self):
        self.assertEqual(state_host.FENCED_BACKOFF, (60, 120, 240, 300))
        for count, expected_wait in ((1, 60), (2, 120), (3, 240), (4, 300), (6, 300)):
            self.exits(*[(db.FENCED, 900.0 + idx) for idx in range(count)])
            last_at = 900.0 + count - 1
            why, until = state_host.hold(self.target, last_at + 1.0)
            self.assertIn(f"fenced {count} times", why)
            self.assertEqual(until, last_at + expected_wait)
            self.assertEqual(state_host.hold(self.target, last_at + expected_wait), ("", 0))
        # Fenced streak is strictly isolated from preceding LOST or ordinary exits.
        self.exits((db.LOST, 980.0), (1, 985.0), (db.FENCED, 990.0))
        why, until = state_host.hold(self.target, 991.0)
        self.assertIn("fenced 1 times", why)
        self.assertEqual(until, 990.0 + 60)
        # Realistic spaced chain (t=0, 60, 180, 420, 720) exceeds RECENT=600 yet stays within FENCED_RECENT=1800.
        self.exits((db.FENCED, 0.0), (db.FENCED, 60.0), (db.FENCED, 180.0), (db.FENCED, 420.0), (db.FENCED, 720.0))
        why5, until5 = state_host.hold(self.target, 721.0)
        self.assertIn("fenced 5 times", why5)
        self.assertEqual(until5, 720.0 + 300)


class KeeperTest(unittest.TestCase):
    def setUp(self):
        self.home = _local_home(self)
        self.said = []
        self.target = state_host.Target(self.home.state, local_checkout(), sys.executable, str(self.home.locks),
                                        (("PATH", os.environ.get("PATH", "")),))
        environment = mock.patch.dict(os.environ, {"COVEY_LOCK_ROOT": str(self.home.locks)})
        environment.start()
        self.addCleanup(environment.stop)
        self.keepers = []
        self.addCleanup(self.drain)

    def keeper(self, own_version: int = version.SERVICE_VERSION) -> state_host.Keeper:
        made = state_host.Keeper(self.said.append, own_version)
        self.keepers.append(made)
        return made

    def settle(self, keeper: state_host.Keeper, wait: float = 40) -> None:
        keeper.work.join(wait)
        self.assertFalse(keeper.work.is_alive())

    def drain(self) -> None:
        """Drain what answers and wait for the launchers' threads: their reapers end with the processes."""
        state_host.drain(self.home.state, str(self.home.locks), wait=10)
        for keeper in self.keepers:
            if keeper.work is not None:
                keeper.work.join(40)

    def test_a_launcher_starts_it_and_replaces_it_only_by_a_newer_version_than_its_own(self):
        keeper = self.keeper()
        self.assertEqual(keeper.tend(self.target), "starting")
        self.settle(keeper)
        first = self.home.ping()
        self.assertEqual(keeper.tend(self.target), "running")
        newer = {local_checkout(): {"SERVICE_VERSION": version.SERVICE_VERSION + 1, "SCHEMA_VERSION": version.SCHEMA_VERSION,
                              "CLIENT_PROTO": version.CLIENT_PROTO}}
        with mock.patch.dict(state_host.NUMBERS, newer):
            self.assertEqual(self.keeper().tend(self.target), "running",
                             "an old Bridge that reads a newer release's manifest leaves the replacement to the new one")
            replacing = self.keeper(version.SERVICE_VERSION + 1)
            self.assertEqual(replacing.tend(self.target), "replacing")
            self.settle(replacing)
        second = self.home.ping()
        self.assertNotEqual(second["pid"], first["pid"])
        self.assertEqual((second["epoch"], second["generation"]), (2, first["generation"]))
        self.assertTrue(any("replaced by" in line for line in self.said), self.said)

    def test_it_is_not_started_past_a_hold_nor_in_a_lock_directory_not_its_launchers(self):
        self.home.folder.mkdir(mode=0o700)
        place.save(self.home.folder / place.STOPPED, {"at": 1})
        keeper = self.keeper()
        self.assertEqual(keeper.tend(self.target), "starting")
        self.settle(keeper)
        self.assertIn("covey state stop", self.said[-1])
        self.assertEqual(keeper.tend(self.target), "waiting")
        os.unlink(self.home.folder / place.STOPPED)
        with mock.patch.dict(os.environ, {"COVEY_LOCK_ROOT": str(self.home.root / "other")}):
            other = self.keeper()
            other.tend(self.target)
            self.settle(other)
        self.assertIn("is not this process's", self.said[-1])
        self.assertFalse(self.home.socket.exists())

    def test_no_second_one_while_the_one_it_started_has_not_answered_yet(self):
        keeper = self.keeper()
        child = mock.Mock(pid=4242, returncode=None)
        keeper.child, keeper.started = child, time.monotonic()
        self.assertEqual(keeper.tend(self.target), "starting")
        self.assertIsNone(keeper.work, "nothing set going")
        keeper.started -= state_host.SLOW_START + 1
        keeper.tend(self.target)
        self.assertIn("pid=4242 runs and has not answered", self.said[-1])
        # Even if child.returncode flipped before reap() acquired self.lock, tend() waits for reap() to clear child.
        child.returncode = 1
        self.assertEqual(keeper.tend(self.target), "starting")
        self.assertIsNone(keeper.work)
        keeper.child, keeper.retry_at = None, time.monotonic() + 60
        self.assertEqual(keeper.tend(self.target), "waiting")

    def test_every_process_it_started_is_waited_for_and_an_early_end_backs_off(self):
        keeper = self.keeper()
        for code, failures in ((0, 0), (db.LOST, 0), (1, 1), (1, 2)):
            child = mock.Mock(pid=4242, wait=mock.Mock(return_value=code))
            keeper.child = child
            keeper.reap(child, time.monotonic())
            child.wait.assert_called_once_with()
            self.assertIsNone(keeper.child)
            self.assertEqual(keeper.failures, failures, code)
        self.assertGreater(keeper.retry_at, time.monotonic() + state_host.BACKOFF[1] - 1)
        steady = mock.Mock(pid=1, wait=mock.Mock(return_value=1))
        keeper.child = steady
        keeper.reap(steady, time.monotonic() - state_host.STEADY)
        self.assertEqual(keeper.failures, 1, "one that ran steadily starts the backoff over")
        # An older child exiting after a replacement must not clear the new child or pollute failures/retry_at.
        current = mock.Mock(pid=99, returncode=None)
        keeper.child, keeper.failures, keeper.retry_at = current, 0, 0.0
        stale = mock.Mock(pid=88, wait=mock.Mock(return_value=1))
        keeper.reap(stale, time.monotonic())
        stale.wait.assert_called_once_with()
        self.assertIs(keeper.child, current)
        self.assertEqual((keeper.failures, keeper.retry_at), (0, 0.0))

    def test_keeper_starts_once_backoff_expires_and_handover_ignores_stale_exits_but_respects_hard_blocks(self):
        self.home.folder.mkdir(mode=0o700)
        place.save(place.exit_path(str(self.home.locks), self.home.key),
                   {"exits": [{"code": 1, "at": time.time() - 10.0, "why": "transient"}]})
        keeper = self.keeper()
        self.assertEqual(keeper.tend(self.target), "starting")
        self.settle(keeper)
        first = self.home.ping()
        # Write both an older exit and a fresh exit=73 (as if manually restarted after disk cleared): handover still works.
        place.save(place.exit_path(str(self.home.locks), self.home.key),
                   {"exits": [{"code": 1, "at": time.time() - 180.0, "why": "old"},
                              {"code": 73, "at": time.time() - 5.0, "why": "cleared"}]})
        newer = {local_checkout(): {"SERVICE_VERSION": version.SERVICE_VERSION + 1, "SCHEMA_VERSION": version.SCHEMA_VERSION,
                              "CLIENT_PROTO": version.CLIENT_PROTO}}
        with mock.patch.dict(state_host.NUMBERS, newer):
            # Hard blocks (stopped / corrupt / newer schema) must prevent draining the running service.
            for setup, expected in (
                (lambda: place.save(self.home.folder / place.STOPPED, {"at": 1}), "covey state stop"),
                (lambda: place.save(self.home.folder / place.CORRUPT, {"error": "bad"}), "damaged"),
                (lambda: place.save(self.home.folder / place.META, {"schema_version": version.SCHEMA_VERSION + 1}),
                 "newer than"),
            ):
                setup()
                blocked = self.keeper(version.SERVICE_VERSION + 1)
                self.assertEqual(blocked.tend(self.target), "replacing")
                self.settle(blocked)
                self.assertIn(expected, self.said[-1])
                self.assertEqual(self.home.ping()["pid"], first["pid"], "running service was not drained")
                for mark in (place.STOPPED, place.CORRUPT):
                    with contextlib.suppress(FileNotFoundError):
                        os.unlink(self.home.folder / mark)
                place.save(self.home.folder / place.META, {"schema_version": version.SCHEMA_VERSION})
            # With hard blocks cleared, handover succeeds despite the recent exits in exit.json.
            replacing = self.keeper(version.SERVICE_VERSION + 1)
            self.assertEqual(replacing.tend(self.target), "replacing")
            self.settle(replacing)
        second = self.home.ping()
        self.assertNotEqual(second["pid"], first["pid"])
        self.assertEqual(second["epoch"], first["epoch"] + 1)

    def test_fenced_78_backoff_is_independent_and_not_reset_by_steady_uptime(self):
        keeper = self.keeper()
        for expected_streak, expected_wait in ((1, 60), (2, 120), (3, 240), (4, 300), (5, 300)):
            child = mock.Mock(pid=7000 + expected_streak, wait=mock.Mock(return_value=db.FENCED))
            keeper.child = child
            # Even after running longer than STEADY, exit 78 MUST NOT reset fenced_streak to 1s.
            keeper.reap(child, time.monotonic() - state_host.STEADY - 10.0)
            self.assertEqual(keeper.fenced_streak, expected_streak)
            self.assertEqual(keeper.failures, 0, "exit 78 must not mix with ordinary failures")
            self.assertGreaterEqual(keeper.retry_at, time.monotonic() + expected_wait - 1.0)
        # Clean exit 0 resets fenced_streak.
        clean = mock.Mock(pid=8000, wait=mock.Mock(return_value=0))
        keeper.child = clean
        keeper.reap(clean, time.monotonic())
        self.assertEqual(keeper.fenced_streak, 0)

    def test_tend_does_not_replace_warming_service(self):
        keeper = self.keeper(version.SERVICE_VERSION + 1)
        warming = {"pid": 99, "service_version": version.SERVICE_VERSION, "busy": False, "warm": False}
        newer = {local_checkout(): {"SERVICE_VERSION": version.SERVICE_VERSION + 1, "SCHEMA_VERSION": version.SCHEMA_VERSION,
                              "CLIENT_PROTO": version.CLIENT_PROTO}}
        with mock.patch.object(client, "ping", return_value=warming), mock.patch.dict(state_host.NUMBERS, newer):
            self.assertEqual(keeper.tend(self.target), "running", "must not replace while warm=False")


class ManagerTest(unittest.TestCase):
    def test_a_pass_looks_after_each_running_service_with_its_own_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "services").mkdir()
            (root / "services" / "s1.json").write_text(json.dumps(manifest(root / "state", environment={
                "COVEY_LOCK_ROOT": "/locks/a"})), encoding="utf-8")
            (root / "services" / "s2.json").write_text(json.dumps({**manifest(root / "other", desired="stopped"),
                                                                    "id": "s2"}), encoding="utf-8")
            looked = []
            with mock.patch.object(manager, "say"), \
                    mock.patch.object(state_host.Keeper, "tend", lambda keeper, target: looked.append(target)):
                runner = manager.Manager(root, base_delay=0, max_delay=0)
                runner.ensure_state()
                runner.ensure_state()  # Within CHECK seconds: no second look.
            self.assertEqual(
                [(target.state_dir, target.lock_root, target.page) for target in looked],
                [
                    (root / "state", "/locks/a", False),
                    (place.page_state_dir(root / "state"), "/locks/a", True),
                ],
            )
            self.assertEqual(list(runner.state_keepers), ["s1", "s1:page"])

    def test_a_failing_pass_is_said_once_and_the_manager_goes_on(self):
        with tempfile.TemporaryDirectory() as tmp:
            said = []
            with mock.patch.object(manager, "say", said.append), \
                    mock.patch.object(manager.Manager, "_state_pass", side_effect=OSError("stalled")):
                runner = manager.Manager(Path(tmp), base_delay=0, max_delay=0)
                runner.ensure_state()
                runner.ensure_state()
            self.assertEqual(said, ["state service: pass failed: OSError: stalled"])

    def test_one_broken_service_manifest_does_not_skip_other_services_in_state_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "services").mkdir()
            bad = {**manifest(root / "s1", environment={"COVEY_LOCK_ROOT": "/" + "x" * 80}), "id": "a_long"}
            good = {**manifest(root / "s2", environment={"COVEY_LOCK_ROOT": "/dev/shm/ok"}), "id": "b_ok"}
            (root / "services" / "01_a.json").write_text(json.dumps(bad), encoding="utf-8")
            (root / "services" / "02_b.json").write_text(json.dumps(good), encoding="utf-8")
            said, ok_targets = [], []

            def tend(keeper, target):
                _ = target.socket  # Triggers ValueError on a_long's >100 byte socket path.
                ok_targets.append(target.state_dir)
                return "running"

            with mock.patch.object(manager, "say", said.append), mock.patch.object(state_host.Keeper, "tend", tend):
                runner = manager.Manager(root, base_delay=0, max_delay=0)
                runner.ensure_state()
                runner.state_checked = -state_host.CHECK
                runner.ensure_state()  # Same error on 01_a is throttled; 02_b is looked at again.
            self.assertEqual(
                ok_targets,
                [root / "s2", place.page_state_dir(root / "s2"), root / "s2", place.page_state_dir(root / "s2")],
            )
            self.assertEqual(len(said), 1, said)
            self.assertIn("01_a", said[0])
            self.assertIn("ValueError", said[0])


class WatchTest(unittest.TestCase):
    def test_only_a_bridge_under_a_manager_with_a_releases_manifest_looks_after_it(self):
        stopping, said = threading.Event(), []
        with tempfile.TemporaryDirectory() as tmp:
            root, state = Path(tmp) / "root", Path(tmp) / "state"
            self.assertIsNone(state_host.watch(state, stopping, said.append, {}))
            with mock.patch("covey.core.paths.service_root", return_value=root):
                self.assertIsNone(state_host.watch(state, stopping, said.append, {"COVEY_MANAGED": "1"}), "no manifest")
                (root / "services").mkdir(parents=True)
                path = root / "services" / f"{place.service_key(state)}.json"
                path.write_text(json.dumps(manifest(state, entry=Path("/tests/fake_bridge.py"))), encoding="utf-8")
                self.assertIsNone(state_host.watch(state, stopping, said.append, {"COVEY_MANAGED": "1"}), "a test's command")
                path.write_text(json.dumps(manifest(state)), encoding="utf-8")
                looked = []
                both = threading.Event()

                def record_tend(keeper, target):
                    looked.append((target.state_dir, target.page))
                    if len(looked) >= 2:
                        both.set()

                with mock.patch.object(state_host.Keeper, "tend", record_tend):
                    thread = state_host.watch(state, stopping, said.append, {"COVEY_MANAGED": "1"})
                    self.assertTrue(both.wait(5))
                    stopping.set()
                    thread.join(5)
                self.assertFalse(thread.is_alive())
                self.assertEqual(looked[:2], [(state, False), (place.page_state_dir(state), True)])


class ReportTest(unittest.TestCase):
    def setUp(self):
        self.home = _local_home(self)
        self.environment = {"COVEY_LOCK_ROOT": str(self.home.locks)}

    def test_down_with_its_marks_and_last_exits(self):
        self.home.folder.mkdir(mode=0o700)
        place.save(self.home.folder / place.STOPPED, {"at": 1})
        place.save(place.exit_path(str(self.home.locks), self.home.key),
                   {"exits": [{"code": 1, "at": number} for number in range(5)]})
        row = state_host.report(self.home.state, self.environment)
        self.assertEqual((row["status"], row["socket"], row["stopped"], row["exits_total"], len(row["exits"])),
                         ("down", str(self.home.socket), {"at": 1}, 5, 3))

    def test_up_and_behind_the_release(self):
        answer = {"pid": 7, "service_version": 1, "epoch": 3, "generation": "g", "mode": "file", "uptime": 1.0,
                  "busy": False}
        with mock.patch.object(client, "ping", return_value=answer), \
                mock.patch.dict(state_host.NUMBERS, {Path("/r"): {"SERVICE_VERSION": 2}}):
            row = state_host.report(self.home.state, self.environment, Path("/r"))
        self.assertEqual((row["status"], row["pid"], row["behind"]), ("up", 7, 2))

    def test_doctors_row_never_fails_the_report(self):
        found = doctor.state_row(manifest(self.home.state, environment=self.environment))
        self.assertEqual((found["status"], found["socket"]), ("down", str(self.home.socket)))
        self.assertIsNone(doctor.state_row(manifest(self.home.state, entry=Path("/tests/fake_bridge.py"))))
        with mock.patch.object(state_host, "report", side_effect=ValueError("too long")):
            self.assertEqual(doctor.state_row(manifest(self.home.state)),
                             {"status": "error", "error": "ValueError: too long"})


class LockRootSwitchTest(unittest.TestCase):
    def test_the_switch_drains_the_state_service_after_its_bridge_without_the_stop_mark(self):
        import argparse
        import importlib.util
        spec = importlib.util.spec_from_file_location("lock_root_switch_for_state", Path(REPO) / "scripts" / "lock_root_switch.py")
        switch = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(switch)
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            args = argparse.Namespace(root=home / "root", state_dir=home / "state", off=False, to=home / "locks",
                                      dry_run=False, backup_wait_minutes=1)
            log = switch.Log(home / "log")
            runner = switch.Switch(args, log)
            for gone, step in ((True, "state-service-drained"), (False, "state-service-still-answers")):
                with mock.patch.object(runner, "current", return_value="/locks/old"), \
                        mock.patch.object(state_host, "drain", return_value=gone) as drain, \
                        contextlib.redirect_stdout(io.StringIO()):
                    runner.stop_state_service()
                drain.assert_called_once_with(runner.state, "/locks/old")
                self.assertEqual(log.result["steps"][-1]["step"], step)


class EntryTest(unittest.TestCase):
    def test_covey_state_runs_from_the_shim_and_the_entry(self):
        self.assertIn('state) shift; exec "{python}" -B "{bin}/covey_state.py" "$@" ;;', core_home.SHIM_TEXT)
        self.assertIn("covey_state.py", memguard.GROUP_PROTECTED_CMD_PATTERNS, "the watchdog leaves it alone")
        home = _local_home(self)
        done = subprocess.run([sys.executable, "-B", str(local_checkout() / "bin" / "covey_state.py"), "status", "--state-dir",
                               str(home.state), "--lock-root", str(home.locks), "--json"], capture_output=True, text=True,
                              timeout=60, cwd="/")
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertEqual(json.loads(done.stdout)["socket"], str(home.socket))

    def test_a_shim_without_the_state_branch_is_written_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            release_bin = Path(tmp) / "data" / "releases" / "rel1" / "bin"
            release_bin.mkdir(parents=True)
            (release_bin / "covey_repo.py").write_text("", encoding="utf-8")
            shim = core_home.ensure_shim(Path(tmp) / "data", tool_bin=release_bin, force=True)
            text = shim.read_text(encoding="utf-8")
            shim.write_text("".join(line for line in text.splitlines(keepends=True) if "covey_state.py" not in line),
                            encoding="utf-8")
            core_home.ensure_shim(Path(tmp) / "data", tool_bin=release_bin, force=False)
            self.assertIn("covey_state.py", shim.read_text(encoding="utf-8"))

    def test_launch_survives_log_open_and_close_quota_errors(self):
        import errno
        from covey.core import process as core_process, storage_watch

        storage_watch.reset()
        self.addCleanup(storage_watch.reset)
        home = _local_home(self)
        target = state_host.Target(home.state, local_checkout(), sys.executable, str(home.locks), ())
        fake_proc = mock.Mock(pid=54321)

        with mock.patch.object(core_process.os, "open", side_effect=OSError(errno.EDQUOT, "Disk quota exceeded")), \
                mock.patch.object(state_host.subprocess, "Popen", return_value=fake_proc) as popen:
            self.assertIs(state_host.launch(target), fake_proc)
        self.assertEqual((popen.call_args.kwargs["stdout"], popen.call_args.kwargs["stderr"]),
                         (subprocess.DEVNULL, subprocess.DEVNULL))
        self.assertEqual(storage_watch.snapshot()["full"]["error"], "Disk quota exceeded")

        storage_watch.reset()
        real_close = os.close
        closed = []

        def failing_close(fd):
            closed.append(fd)
            real_close(fd)
            raise OSError(errno.EDQUOT, "Disk quota exceeded")

        with mock.patch.object(core_process.os, "close", side_effect=failing_close), \
                mock.patch.object(state_host.subprocess, "Popen", return_value=fake_proc) as popen:
            self.assertIs(state_host.launch(target), fake_proc)
        self.assertIn(popen.call_args.kwargs["stdout"], closed)
        self.assertEqual(storage_watch.snapshot()["full"]["error"], "Disk quota exceeded")

    def test_launch_passes_local_and_log_dirs_with_probe_write_false(self):
        from covey.core import local_paths

        home = _local_home(self)
        target = state_host.Target(home.state, local_checkout(), sys.executable, str(home.locks), ())
        fake_proc = mock.Mock(pid=65432)
        with mock.patch.object(local_paths, "state_log", wraps=local_paths.state_log) as spy_log, \
                mock.patch.object(local_paths, "state_db_dir", wraps=local_paths.state_db_dir) as spy_db, \
                mock.patch.object(state_host.subprocess, "Popen", return_value=fake_proc) as popen:
            self.assertIs(state_host.launch(target), fake_proc)
        spy_log.assert_called_once_with(target.state_dir, probe_write=False)
        spy_db.assert_called_once_with(target.state_dir, probe_write=False)
        cmd = popen.call_args.args[0]
        self.assertIn("--local-dir", cmd)
        self.assertIn("--log-dir", cmd)
        # For v1 releases, --local-dir / --log-dir are omitted for backward compatibility.
        old_numbers = {local_checkout(): {"SERVICE_VERSION": 1, "SCHEMA_VERSION": 1, "CLIENT_PROTO": 1}}
        with mock.patch.dict(state_host.NUMBERS, old_numbers), \
                mock.patch.object(state_host.subprocess, "Popen", return_value=fake_proc) as popen_v1:
            self.assertIs(state_host.launch(target), fake_proc)
        cmd_v1 = popen_v1.call_args.args[0]
        self.assertNotIn("--local-dir", cmd_v1)
        self.assertNotIn("--log-dir", cmd_v1)

    def test_page_target_creates_0700_dir_and_launches_local_page_service(self):
        import stat as stat_mod

        home = _local_home(self)
        m = manifest(home.state, entry=local_checkout() / "bin" / "covey_bridge.py")
        env = {"COVEY_LOCK_ROOT": str(home.locks), "PATH": os.environ.get("PATH", "")}

        # Pre-v7 releases do not get a page DB target.
        v6 = {local_checkout(): {"SERVICE_VERSION": 6, "SCHEMA_VERSION": 3, "CLIENT_PROTO": 2}}
        with mock.patch.dict(state_host.NUMBERS, v6):
            self.assertIsNone(state_host.page_target_of(m, env))
            self.assertEqual(len(state_host.targets_of(m, env)), 1)

        # v7+ releases get both main and local page DB targets; launch creates 0700 page_state_dir and starts local DB.
        custom_page_dir = home.root / "local_page_root" / "page" / home.key
        self.assertFalse(custom_page_dir.exists())
        with mock.patch.object(place, "page_state_dir", return_value=custom_page_dir):
            targets = state_host.targets_of(m, env)
            self.assertEqual(len(targets), 2)
            page_target = targets[1]
            self.assertTrue(page_target.page)
            self.assertEqual(page_target.state_dir, custom_page_dir)
            self.assertEqual(page_target.socket, place.page_socket_path(home.state, str(home.locks)))

            # Verify launch argv omits --local-dir and creates 0700 directory before Popen.
            fake_proc = mock.Mock(pid=77777)
            with mock.patch.object(state_host.subprocess, "Popen", return_value=fake_proc) as popen:
                self.assertIs(state_host.launch(page_target), fake_proc)
            self.assertEqual(stat_mod.S_IMODE(os.lstat(custom_page_dir).st_mode), 0o700)
            self.assertEqual(stat_mod.S_IMODE(os.lstat(place.folder(custom_page_dir)).st_mode), 0o700)
            cmd = popen.call_args.args[0]
            self.assertIn("--state-dir", cmd)
            self.assertIn(str(custom_page_dir), cmd)
            self.assertNotIn("--local-dir", cmd)

            # Real Keeper starts the local page DB process from scratch after deleting custom_page_dir.
            import shutil
            shutil.rmtree(custom_page_dir)
            said = []
            keeper = state_host.Keeper(said.append, label="page state service")
            with mock.patch.dict(os.environ, {"COVEY_LOCK_ROOT": str(home.locks)}):
                self.assertEqual(keeper.tend(page_target), "starting")
                keeper.work.join(30)
                self.assertFalse(keeper.work.is_alive())
            self.addCleanup(state_host.drain, custom_page_dir, str(home.locks), 10)
            deadline = time.monotonic() + 15.0
            pong = None
            while time.monotonic() < deadline:
                try:
                    pong = client.ping(page_target.socket, timeout=1.0)
                    if pong.get("warm"):
                        break
                except (client.Unreachable, client.Refused):
                    pass
                time.sleep(0.05)
            self.assertIsNotNone(pong, said)
            self.assertFalse(pong["tiered"])
            self.assertEqual(pong["service_version"], version.SERVICE_VERSION)
            self.assertEqual(stat_mod.S_IMODE(os.lstat(custom_page_dir).st_mode), 0o700)


if __name__ == "__main__":
    unittest.main()
