"""The fixture of tests/test_real_entries.py (support/real_bridge.py) itself: what it starts ends with its test, however far
the start got, and nothing is written in the account's own home."""
from __future__ import annotations

import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import local_tempdir, lock_tempdir
from support.processes import leftover_check, wait_gone
from support.real_bridge import RealBridge

from covey.app.unified import UnifiedBridgeApp
from covey.core import desk_state, local_paths, sidebar_store, store
from covey.feishu import transport
from covey.state import fs

setUpModule, tearDownModule = leftover_check(timeout=5)


def told():
    """What of this process hears of a write, and its environment."""
    return [list(sidebar_store._listeners), list(desk_state._listeners), list(store._listeners), dict(os.environ)]


def outcome(body):
    """What went wrong in ``body(case)``, run as a test with its cleanups."""
    class Inner(unittest.TestCase):
        def runTest(self):
            body(self)

    result = unittest.TestResult()
    Inner().run(result)
    return [why for _, why in result.errors + result.failures]


class RealBridgeTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.pids, self.before = Path(folder.name), told()

    def left_running(self, name, command):
        """A program started from this process, not the leader of a group; ``name``: the file that has its pid."""
        subprocess.Popen(["sh", "-c", f'echo $$ > "$0.new"; mv "$0.new" "$0"; {command}', str(self.pids / name)])

    def assert_ended(self, *names):
        for name in names:
            self.assertTrue(wait_gone(self.pids / name, timeout=5), name)
        self.assertEqual(told(), self.before)

    def test_a_start_that_fails_half_way_ends_what_it_had_started(self):
        def fail(app, ctx):
            self.left_running("child", "exec sleep 300")
            raise RuntimeError("no target")

        with mock.patch.object(UnifiedBridgeApp, "init_target", fail):
            wrong = outcome(RealBridge)
        self.assertEqual([why.strip().rpartition("\n")[2] for why in wrong], ["RuntimeError: no target"])
        self.assert_ended("child")

    def test_it_ends_in_order_with_every_process_it_started(self):
        real, alive = transport.configure_receipts, []

        def configure(directory):
            alive.append(bridges[0].scheduler.is_alive() if bridges else None)
            return real(directory)

        def body(case):
            bridges.append(bridge := RealBridge(case))
            # Where Covey keeps its caches and logs: not in the account's own home.
            case.assertEqual(local_paths.real_home(), bridge.home)
            case.assertTrue(local_paths.state_cache_file(bridge.state, "launch-models", "claude.json").is_relative_to(bridge.home))
            bridge.say("在吗", "om_hello")
            bridge.wait(lambda: bridge.jobs(message_id="om_hello", status="done"), "the answer")
            self.left_running("child", "exec sleep 300")
            self.left_running("parent", 'setsid sh -c \'echo $$ > "$0.new"; mv "$0.new" "$0"; exec sleep 300\' '
                              + f'"{self.pids / "orphan"}" &')
            bridge.wait((self.pids / "orphan").exists, "the process whose parent is gone")
            bridge.rules({"hang": True})
            bridge.say("一直跑", "om_long")
            bridge.wait(lambda: bridge.turns("一直跑"), "the long turn")
            running.extend(job for job in bridge.runtime.jobs.by_id.values() if job.message_id == "om_long")

        bridges, running = [], []
        with mock.patch.object(transport, "configure_receipts", configure):
            self.assertEqual(outcome(body), [])
        self.assertEqual(alive, [None, False])  # Set at the start, set back once the scheduler has ended.
        self.assertEqual([job.cancel_event.is_set() for job in running], [True])
        self.assert_ended("child", "orphan")

    def test_what_the_page_asked_before_the_end_is_finished_first(self):
        def body(case):
            homes.append(str((bridge := RealBridge(case)).home))
            bridge.app.web_sync.op_lanes.put("slow", lambda: (time.sleep(3), done_in.append(os.environ["HOME"])))

        homes, done_in = [], []
        self.assertEqual(outcome(body), [])
        self.assertEqual(done_in, homes)  # Not in the account's own, which the environment is set back to at the end.


class LocalTempdirTest(unittest.TestCase):
    def test_memory_network_and_unsticky_ancestors_are_passed_over(self):
        from covey.core import file_lock

        parent = "/var/tmp" if Path("/var/tmp").is_dir() else None
        with tempfile.TemporaryDirectory(dir=parent) as base:
            safe_exec = Path(base) / "safe-exec"
            safe_exec.mkdir(mode=0o700)
            unsticky = Path(base) / "unsticky"
            unsticky.mkdir()
            os.chmod(unsticky, 0o777)
            under_unsticky = unsticky / "exec"
            under_unsticky.mkdir(mode=0o700)

            exec_str, unsticky_str = str(safe_exec), str(under_unsticky)
            disks = {exec_str: ("network", False), unsticky_str: ("local", False), "/on/tmpfs": ("memory", True)}

            def inspect(place):
                tier, noexec = disks.get(str(place), ("local", False))
                return SimpleNamespace(tier=tier, noexec=noexec, writable=True)

            with mock.patch.dict(os.environ, {"BRIDGE_TEST_EXEC_TMPDIR": exec_str}), \
                    mock.patch.object(tempfile, "gettempdir", return_value="/on/tmpfs"), \
                    mock.patch.object(fs, "inspect", inspect), \
                    mock.patch.object(tempfile, "TemporaryDirectory") as made:
                local_tempdir()
                made.assert_called_once_with(dir="/var/tmp")
                disks[exec_str] = ("local", False)
                local_tempdir()
                made.assert_called_with(dir=exec_str)
                disks.update({exec_str: ("network", False), "/var/tmp": ("local", True)})
                with self.assertRaisesRegex(RuntimeError, "BRIDGE_TEST_EXEC_TMPDIR"):
                    local_tempdir()

            # A directory under an unsticky world-writable ancestor (like /tmp mode 0777) is skipped,
            # even when the leaf directory itself is 0700 and on a local executable disk.
            disks["/var/tmp"] = ("local", False)
            with mock.patch.dict(os.environ, {"BRIDGE_TEST_EXEC_TMPDIR": unsticky_str}), \
                    mock.patch.object(tempfile, "gettempdir", return_value=unsticky_str), \
                    mock.patch.object(fs, "inspect", inspect), \
                    mock.patch.object(tempfile, "TemporaryDirectory") as made:
                local_tempdir()
                made.assert_called_once_with(dir="/var/tmp")
                os.chmod(unsticky, 0o1777)
                local_tempdir()
                made.assert_called_with(dir=unsticky_str)

            # lock_tempdir() returns a directory whose ancestors always pass file_lock.open_root().
            os.chmod(unsticky, 0o777)
            with mock.patch.dict(os.environ, {"BRIDGE_TEST_EXEC_TMPDIR": unsticky_str}), \
                    mock.patch.object(tempfile, "gettempdir", return_value=unsticky_str):
                with lock_tempdir() as lock_base:
                    locks = Path(lock_base) / "locks"
                    locks.mkdir(mode=0o700)
                    with mock.patch.dict(os.environ, {file_lock.LOCK_ROOT_ENV: str(locks)}):
                        os.close(file_lock.open_root())


if __name__ == "__main__":
    unittest.main()
