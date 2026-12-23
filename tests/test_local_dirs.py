"""tests/support/local_dirs.py: the tests' logs, local databases and caches are in a directory of their own, and a test that
writes into the account's real ones fails."""
from __future__ import annotations

import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from support import TESTS, local_dirs

from covey.core import local_paths

ASK = """
import {first}
from covey.core import local_paths
roots = local_paths.resolve_local_roots()
print(roots.logs_root, roots.cache_root, sep="\\n")
"""
MODULE = """
import unittest
{first}
from covey.core import local_paths


class Made(unittest.TestCase):
    def test_reads(self):
        local_paths.resolve_local_roots()

    def test_writes_a_cache(self):
        (local_paths.resolve_local_roots().cache_root / __name__).mkdir(parents=True)

    def test_writes_logs(self):
        (local_paths.resolve_local_roots().logs_root / __name__).mkdir(parents=True)
"""
FOLDERS = """
import unittest
from covey.core import local_paths


class Made(unittest.TestCase):
    def made(self, root, *parts):
        getattr(local_paths.resolve_local_roots(), root).joinpath(*parts, __name__).mkdir(parents=True)

    def test_cache(self):
        self.made("cache_root")

    def test_deploy_tmp(self):
        self.made("cache_root", "deploy-tmp")

    def test_logs(self):
        self.made("logs_root")

    def test_tmp(self):
        self.made("cache_root", "tmp")
"""


def asked(first, **env):
    """The logs and cache roots a new Python process finds, which imports ``first`` before it asks."""
    done = subprocess.run([sys.executable, "-B", "-c", ASK.format(first=first)], cwd=TESTS, capture_output=True, text=True,
                          env={**os.environ, "PYTHONPATH": str(TESTS.parent), **env}, check=True)
    return [Path(line) for line in done.stdout.split()]


@unittest.skipUnless(local_dirs.real, "only where Covey reads XDG_STATE_HOME")
class LocalDirsTest(unittest.TestCase):
    def setUp(self):
        self.own = Path(os.environ["XDG_STATE_HOME"]).parent

    def target(self):
        """A directory in the real place that is not there and, the guard working, never will be."""
        return Path(local_dirs.real[0]) / f"covey-guard-test-{os.getpid()}"

    def test_logs_databases_and_caches_are_in_this_processs_own_directory(self):
        roots = local_paths.resolve_local_roots()
        for path in (roots.logs_root, roots.db_root, roots.cache_root):
            self.assertTrue(path.is_relative_to(self.own), path)
            self.assertFalse(f"{path}/".startswith(local_dirs.real), path)

    def test_a_process_a_test_starts_writes_there_too(self):
        for path in asked("os"):
            self.assertTrue(path.is_relative_to(self.own), path)

    def test_a_test_process_started_by_one_has_its_own_beside_it_and_removes_it(self):
        logs, cache = asked("support")
        self.assertTrue(logs.is_relative_to(self.own.parent) and cache.is_relative_to(self.own.parent), (logs, cache))
        self.assertFalse(logs.is_relative_to(self.own), logs)
        self.assertFalse(logs.parents[2].exists(), "left behind when it ended")
        self.assertTrue(self.own.parent.is_dir(), "the starter's own stays")

    def test_a_temporary_directory_covey_would_pass_over_is_not_taken(self):
        with tempfile.TemporaryDirectory() as temp:
            task = Path(temp) / "runs" / "one" / "tmp"  # A task's own directory: core/local_paths.py is_polluted_xdg.
            task.mkdir(parents=True)
            for path in asked("support", TMPDIR=str(task), XDG_STATE_HOME="", XDG_CACHE_HOME=""):
                self.assertFalse(path.is_relative_to(task), path)
                self.assertFalse(f"{path}/".startswith(local_dirs.real), path)

    def test_a_temporary_directory_in_the_real_place_is_replaced_for_the_process_and_those_it_starts(self):
        """A Covey topic's shell has its TMPDIR in ``~/.cache/covey/tmp``: a test run there by hand makes temporary files too."""
        with tempfile.TemporaryDirectory(dir=self.own.parent.parent) as home:
            temp = Path(home) / ".cache" / "covey" / "tmp" / "topic"
            temp.mkdir(parents=True)
            made = "import subprocess, sys, tempfile; print(tempfile.mkdtemp())"
            done = subprocess.run([sys.executable, "-B", "-c", (
                f"import support\nfrom support import local_dirs\nprint(local_dirs.real[1], flush=True)\n{made}\n"
                f"subprocess.run([sys.executable, '-c', {made!r}], check=True)\n")], cwd=TESTS, capture_output=True, text=True,
                env={**os.environ, "PYTHONPATH": str(TESTS.parent), "HOME": home, "TMPDIR": str(temp), "XDG_STATE_HOME": "",
                     "XDG_CACHE_HOME": ""})
            self.assertEqual(done.returncode, 0, done.stderr)
            real, *places = done.stdout.split()
            self.assertTrue(str(temp).startswith(real), "the temporary directory given was not in the real place")
            for place in places:
                self.assertIn(f"/{local_dirs.PREFIX}", place)
                self.assertFalse(Path(place).exists(), "left behind when it ended")
            self.assertEqual((len(places), list(temp.iterdir())), (2, []))

    def test_a_write_into_the_real_place_raises_and_makes_nothing(self):
        for write in (self.target().mkdir, self.target().touch, lambda: self.target().write_text("x")):
            with self.assertRaises(local_dirs.RealDirectoryWritten):
                write()
        self.assertFalse(self.target().exists())
        with self.assertRaisesRegex(local_dirs.RealDirectoryWritten, self.target().name):
            local_dirs.check()  # Also told at the end of the test, once.
        local_dirs.check()

    def test_one_swallowed_or_made_by_a_thread_fails_the_test_it_was_in(self):
        target = self.target()

        def swallowed():
            try:
                target.mkdir()
            except Exception:
                pass

        class Writes(unittest.TestCase):
            def test_here(self):
                swallowed()

            def test_in_a_thread(self):
                thread = threading.Thread(target=swallowed)
                thread.start()
                thread.join()

            def test_reading_is_fine(self):
                with self.assertRaises(FileNotFoundError):  # The system's answer: the open was let through.
                    open(target).close()

        result = unittest.TestResult()
        unittest.defaultTestLoader.loadTestsFromTestCase(Writes).run(result)
        self.assertEqual(sorted(test._testMethodName for test, _ in result.failures), ["test_here", "test_in_a_thread"])
        self.assertEqual((result.testsRun, result.errors), (3, []))

    def failures(self, name, first):
        """The tests that fail in a test module of the core that imports ``first``, and what they say."""
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp).resolve() / f"{name}.py"
            path.write_text(MODULE.format(first=first))
            (path.parent / "test_made_up_between.py").write_text("from support import REPO\n")
            spec = importlib.util.spec_from_file_location(name, path)
            module = importlib.util.module_from_spec(spec)
            with mock.patch.dict(sys.modules, {name: module}), mock.patch.object(local_dirs, "TESTS", path.parent), \
                    mock.patch.object(sys, "path", [str(path.parent), *sys.path]):
                spec.loader.exec_module(module)
                result = unittest.TestResult()
                unittest.defaultTestLoader.loadTestsFromModule(module).run(result)
        self.assertEqual((result.testsRun, result.errors), (3, []))
        return {test._testMethodName: text for test, text in result.failures}

    def test_a_module_that_writes_without_importing_support_is_named(self):
        failed = self.failures("test_made_up_alone", "def later():\n    import support")
        self.assertEqual(sorted(failed), ["test_writes_a_cache", "test_writes_logs"])
        for text in failed.values():
            self.assertIn("test_made_up_alone makes Covey write logs or caches and does not import support", text)
        text = '"""\nfrom test_not_there import thing\n"""'  # Reads like an import of a module that is not there.
        self.assertEqual(sorted(self.failures("test_made_up_text", text)), ["test_writes_a_cache", "test_writes_logs"])
        for number, first in enumerate(("from support import REPO", "import support", "from support.world import wait_for",
                                          "from test_made_up_between import REPO")):
            self.assertEqual(self.failures(f"test_made_up_{number}", first), {}, first)

    def test_discover_names_each_module_for_its_own_folders(self):
        """One process for all modules: what the first one made, ``tmp`` and ``deploy-tmp`` among it, hides nothing of the next."""
        with tempfile.TemporaryDirectory() as temp:
            for name in ("test_made_up_a", "test_made_up_b"):
                (Path(temp) / f"{name}.py").write_text(FOLDERS)
            done = subprocess.run([sys.executable, "-B", "-c", (
                "import pathlib, sys, unittest\nfrom support import local_dirs\n"
                "local_dirs.TESTS = pathlib.Path(sys.argv[1]).resolve()\n"
                "unittest.main(module=None, argv=['unittest', 'discover', '-s', sys.argv[1]])\n"), temp],
                cwd=TESTS, capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(TESTS.parent)})
        self.assertEqual(sorted(re.findall(r"^FAIL: (\w+) \((\w+)", done.stderr, re.MULTILINE)), sorted(
            (f"test_{kind}", name) for name in ("test_made_up_a", "test_made_up_b")
            for kind in ("cache", "deploy_tmp", "logs", "tmp")), done.stderr)
        self.assertIn("Ran 8 tests", done.stderr)

    def test_one_after_the_last_test_ends_the_process_with_an_error(self):
        done = subprocess.run([sys.executable, "-B", "-c", (
            "import support, pathlib\nfrom support import local_dirs\n"
            "try:\n    (pathlib.Path(local_dirs.real[0]) / 'covey-guard-test-late').mkdir()\nexcept AssertionError:\n    pass\n")],
            cwd=TESTS, capture_output=True, text=True)
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertIn("covey-guard-test-late", done.stderr)

    def test_the_directory_a_killed_run_left_goes_a_day_later(self):
        base = self.own.parent.parent
        killed, running = (Path(tempfile.mkdtemp(prefix=local_dirs.PREFIX, dir=base)) for _ in range(2))
        self.addCleanup(shutil.rmtree, killed, ignore_errors=True)
        self.addCleanup(shutil.rmtree, running, ignore_errors=True)
        (killed / "x").mkdir()
        long_ago = time.time() - local_dirs.KEPT_SECONDS - 60
        os.utime(killed, (long_ago, long_ago))
        asked("support", XDG_STATE_HOME="", XDG_CACHE_HOME="")
        self.assertEqual((killed.exists(), running.exists()), (False, True))

    def test_the_page_databases_are_left_to_their_own_tests(self):
        page = Path(local_dirs.real[0]) / "page"
        local_dirs.watch("os.mkdir", (str(page), 0o700, -1))
        local_dirs.watch("os.mkdir", (str(page / "0123456789abcdef01234567"), 0o700, -1))
        self.assertEqual(local_dirs.found, [])


if __name__ == "__main__":
    unittest.main()
