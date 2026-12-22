"""Local runtime locks protect cloud records without locking their filesystem."""
import ast
import contextlib
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import select
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from support import REPO
from covey.app.project import custody
from covey.core import locks, logs, session_state
from covey.state import place


# How long a fresh interpreter may take to import from the checkout and finish. Only a wait until: on NFS an
# open of a source file can stick in the kernel in steps of about 10 s, which no CPU margin predicts (6 loops of
# 4 children at load ~440, 2026-11-05: 20 of 1,022 rounds over 20 s, the longest 32 s; 47 s in a build). Four
# tests wait this long, so a hang shared by every child ends at test_map's MODULE_TIMEOUT, as one module error.
CHILD_DEADLINE = 240

# A shell script's heredocs: (its word, its text).
HEREDOC = re.compile(r"(?ms)<<-?[ \t]*['\"]?(\w+)['\"]?[^\n]*\n(.*?)^\1\b")


CHILD = """
import fcntl, sys
from pathlib import Path
from covey.core.file_lock import file_lock
try:
    with file_lock(Path(sys.argv[1]), operation=fcntl.LOCK_EX | fcntl.LOCK_NB):
        print("held", flush=True)
        input()
except BlockingIOError:
    print("busy", flush=True)
"""


class LockFolderTest(unittest.TestCase):
    """The folders of lock files without COVEY_LOCK_ROOT, under the usual umask."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.state = Path(temporary.name).resolve() / "state"
        self.state.mkdir()
        for patch in (mock.patch.object(place, "PRIVATE", temporary.name + "/covey-state-{uid}"),
                      mock.patch.dict(os.environ)):
            patch.start()
            self.addCleanup(patch.stop)
        for name in ("COVEY_LOCK_ROOT", "LARK_BRIDGE_LOCK_ROOT"):
            os.environ.pop(name, None)
        self.addCleanup(os.umask, os.umask(0o022))
        self.host = place.lock_dir(None)

    def mode(self, path):
        return stat.S_IMODE(path.stat().st_mode)

    def test_the_service_starts_in_a_lock_directory_a_lock_made_first(self):
        found = mock.patch.object(locks.state_router, "find_db_state_root", return_value=(self.state, "jobs/task-1.json"))
        db_mode = mock.patch.object(custody.state_adapter, "is_db_mode", return_value=True)
        cases = {
            "host_lock": (contextlib.nullcontext(), lambda: locks.host_lock(self.state, "repos.json")),
            "record": (found, lambda: locks.resource_lock("record", self.state / "jobs" / "task-1.json")),
            "custody": (db_mode, lambda: custody.switch_lock(self.state, "f6" * 16)),
        }
        for name, (patch, lock) in cases.items():
            with self.subTest(name), patch:
                with lock():
                    self.assertTrue(list(self.host.rglob("*.lock")), "the lock file is in the lock directory")
                    self.assertEqual(place.private(self.host), self.host)  # What the service asks as it starts.
                    self.assertEqual({self.mode(each) for each in self.host.rglob("*") if each.is_dir()}, {0o700})
            shutil.rmtree(self.host)

    def test_a_lock_directory_already_there_keeps_its_mode(self):
        self.host.mkdir()
        with locks.host_lock(self.state, "repos.json"):
            pass
        self.assertEqual(self.mode(self.host), 0o755)
        with self.assertRaisesRegex(ValueError, "mode 0700"):
            place.private(self.host)

    def test_lock_folders_are_not_made_through_a_link(self):
        elsewhere = self.state.parent / "elsewhere"
        for linked in (self.host, self.host / "state-x.locks"):
            with self.subTest(linked.name):
                elsewhere.mkdir()
                linked.parent.mkdir(exist_ok=True)
                linked.symlink_to(elsewhere)
                with self.assertRaises(NotADirectoryError):  # An OSError, as its callers take a lock that cannot be made.
                    locks.make_lock_folder(self.host / "state-x.locks" / "deeper" / ".locks")
                self.assertEqual(list(elsewhere.iterdir()), [])
                linked.unlink()
                elsewhere.rmdir()

    def test_only_the_lock_directory_and_what_is_in_it_is_made(self):
        made, mkdir = [], os.mkdir
        with mock.patch.object(os, "mkdir", side_effect=lambda path, *args: (made.append(Path(path)), mkdir(path, *args))):
            locks.make_lock_folder(self.host / "state-x.locks" / ".locks")
        self.assertEqual(set(made), {self.host, self.host / "state-x.locks", self.host / "state-x.locks" / ".locks"})

    def test_a_files_lock_folder_is_made_as_before(self):
        record = self.state / "questions" / "q.json"
        with locks.shared_file_lock(record):
            pass
        self.assertEqual((self.mode(record.parent), self.mode(record.parent / ".locks")), (0o755, 0o700))
        self.assertFalse(self.host.exists())


class RuntimeLockTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        self.cloud = self.home / "cloud"
        self.cloud.mkdir()
        self.runtime = self.home / "runtime"
        patch = mock.patch.dict(os.environ, {"COVEY_LOCK_ROOT": str(self.runtime)})
        patch.start()
        self.addCleanup(patch.stop)

    def child(self, path, code=CHILD):
        child = subprocess.Popen([sys.executable, "-B", "-c", code, str(path)], cwd=REPO,
                                 env=os.environ.copy(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True)
        def stop():
            if child.poll() is None:
                child.kill()
            child.communicate(timeout=10)
        self.addCleanup(stop)
        return child

    def line(self, child):
        ready, _, _ = select.select([child.stdout], [], [], CHILD_DEADLINE)
        self.assertTrue(ready, "child did not report lock acquisition")
        line = child.stdout.readline().strip()
        if not line:
            self.fail(child.communicate(timeout=10)[1])
        return line

    def mapped(self, path):
        return self.runtime / (hashlib.sha256(os.fsencode(path.resolve())).hexdigest() + ".lock")

    def local_only(self, calls):
        """A stand-in for fcntl.flock that fails the test when a descriptor it locks is not a file in COVEY_LOCK_ROOT."""
        flock = fcntl.flock
        def lock(fd, operation):
            number = fd if isinstance(fd, int) else fd.fileno()
            opened = os.fstat(number)
            identities = {(p.stat().st_dev, p.stat().st_ino) for p in self.runtime.glob("*.lock")}
            self.assertIn((opened.st_dev, opened.st_ino), identities, "flock reached cloud")
            calls.append(operation)
            return flock(fd, operation)
        return lock

    def test_shared_lock_uses_runtime_file_and_never_unlinks_it(self):
        record = self.cloud / "record.json"
        lock = locks.shared_file_lock(record)
        target = self.mapped(lock.path)
        with lock:
            self.assertTrue(target.is_file())
            self.assertFalse(lock.path.exists())
            self.assertFalse(locks.remove_unused_lock(record))
        inode = target.stat().st_ino
        locks.remove_unused_lock(record)
        self.assertEqual(target.stat().st_ino, inode)
        self.assertIsNone(lock.fd)
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.runtime.stat().st_mode & 0o777, 0o700)

    def test_canonical_aliases_share_reentrant_lock(self):
        alias = self.home / "alias"
        alias.symlink_to(self.cloud, target_is_directory=True)
        first = locks.shared_file_lock(self.cloud / "r")
        second = locks.shared_file_lock(alias / "r")
        self.assertIs(first, second)
        with first, second:
            self.assertEqual(first.depth, 2)

    def test_crossprocess_contention_release_and_sigkill(self):
        from covey.core.file_lock import file_lock
        path = self.cloud / "shared.lock"
        with file_lock(path):
            contender = self.child(path)
            self.assertEqual(self.line(contender), "busy")
            self.assertEqual(contender.wait(timeout=10), 0)
        holder = self.child(path)
        self.assertEqual(self.line(holder), "held")
        with self.assertRaises(BlockingIOError):
            with file_lock(path, operation=fcntl.LOCK_EX | fcntl.LOCK_NB):
                self.fail("second holder")
        holder.send_signal(signal.SIGKILL)
        self.assertEqual(holder.wait(timeout=10), -signal.SIGKILL)
        with file_lock(path, operation=fcntl.LOCK_EX | fcntl.LOCK_NB):
            pass
        holder = self.child(path)
        self.assertEqual(self.line(holder), "held")
        holder.communicate("\n", timeout=10)
        self.assertEqual(holder.returncode, 0)
        with file_lock(path, operation=fcntl.LOCK_EX | fcntl.LOCK_NB):
            pass

    def test_two_data_homes_do_not_wait_for_each_other(self):
        """The lock of the same file name in two data homes (the deploy's web-node-modules/lock) is two files in the one
        COVEY_LOCK_ROOT, named after the whole path."""
        from covey.core.file_lock import file_lock
        mine, other = (self.cloud / home / "web-node-modules" / "lock" for home in ("data-a", "data-b"))
        for path in (mine, other):
            path.parent.mkdir(parents=True)
        with file_lock(mine), file_lock(other, operation=fcntl.LOCK_EX | fcntl.LOCK_NB):
            self.assertEqual({path.name for path in self.runtime.iterdir()}, {self.mapped(mine).name, self.mapped(other).name})
            contender = self.child(mine)
            self.assertEqual(self.line(contender), "busy")
            self.assertEqual(contender.wait(timeout=10), 0)
        self.assertEqual([*mine.parent.iterdir(), *other.parent.iterdir()], [])

    def test_multiple_processes_serialize_durable_updates(self):
        record = self.cloud / "count"
        record.write_text("0")
        code = """
import sys
from pathlib import Path
from covey.core.locks import shared_file_lock
record = Path(sys.argv[1])
for _ in range(20):
    with shared_file_lock(record):
        record.write_text(str(int(record.read_text()) + 1))
"""
        children = [self.child(record, code) for _ in range(4)]
        for child in children:
            _, error = child.communicate(timeout=CHILD_DEADLINE)
            self.assertEqual(child.returncode, 0, error)
        self.assertEqual(record.read_text(), "80")
        self.assertEqual(list(self.cloud.iterdir()), [record])
        self.assertEqual(len(list(self.runtime.iterdir())), 1)

    def test_all_lock_sites_avoid_flock_on_cloud_files(self):
        # An extension's own lock sites (MASO's session lease) are its tests' (test_ext_locks.py there).
        from covey.core.saved_results import _locked_results
        from covey.core.session_guard import _locked_guard
        from covey.feishu.web_service import locked
        from covey.service.manager import config_lock
        calls = []
        with mock.patch.object(fcntl, "flock", self.local_only(calls)):
            with locks.shared_file_lock(self.cloud / "job"):
                pass
            with session_state._locked_session_state(self.cloud / "session"):
                pass
            with _locked_guard(self.cloud / "guards" / "id"):
                pass
            ctx = SimpleNamespace(state_dir=self.cloud)
            with _locked_results(ctx, "job", create=True):
                pass
            with _locked_results(ctx, "job"):
                pass
            with config_lock(self.cloud / "manager"):
                pass
            with locked(self.cloud, wait=0):
                pass
            log = self.cloud / "bridge.log"
            log.write_text("durable log\n")
            self.assertTrue(logs.rotate_live(log, max_bytes=1))
            self.assertEqual(log.with_name("bridge.log.1").read_text(), "durable log\n")
        self.assertGreaterEqual(len(calls), 10)
        self.assertFalse(list(self.cloud.rglob("*.lock")))

    def test_repo_command_and_state_lock_sites_avoid_flock_on_cloud_files(self):
        """``covey repo use`` (a topic's worktree and the read worktrees, the task's repos.json), the home switch, a
        device's reap and the history index locked their files in place: on a cloud disk whose flock fails (ENOSYS) every
        ``covey repo use --write`` failed though the services had COVEY_LOCK_ROOT (T1128)."""
        from covey.core import device_reap, history_index, home_switch, repomap, topic_repos
        calls = []
        task = self.cloud / "runs" / "task"
        with mock.patch.object(fcntl, "flock", self.local_only(calls)):
            with repomap._tree_locked(self.cloud / "worktrees" / "T7-abcdef12" / ".core.lock", "建不了"):
                pass
            with repomap._tree_locked(self.cloud / "worktrees" / "_read" / "core" / ".lock", "建不了"):
                pass
            topic_repos.add_request(task, {"name": "core", "mode": "write"})
            topic_repos.add_edit(task, {"op": "add", "path": "/absolute/repo"})
            with home_switch.locked(self.cloud):
                pass
            with device_reap._locked(self.cloud, "box"):
                pass
            with history_index._build_lock(self.cloud):
                pass
        self.assertGreaterEqual(len(calls), 7)
        self.assertFalse(list(self.cloud.rglob("*.lock")))
        self.assertEqual(([row["name"] for row in topic_repos.requests(task)], len(topic_repos.edits(task))), (["core"], 1))

    def test_a_task_runners_run_lock_is_held_and_looked_at_in_the_runtime_directory(self):
        """runs/<key>/runner.lock (core/run_dir.py): the runner holds it, and the Bridge's look (run_lock_held) and a second
        runner of the job see it held, all in COVEY_LOCK_ROOT, nothing on the cloud disk; a SIGKILL lets go of it. No test
        held a runner's lock with COVEY_LOCK_ROOT set though every task runner takes it (T1136's audit)."""
        from covey.core import run_dir
        runner = """
import sys
from pathlib import Path
from covey.core import run_dir
print(run_dir.hold_run_lock(Path(sys.argv[1]), wait=0), flush=True)
input()
"""
        directory = self.cloud / "runs" / "m7"
        directory.mkdir(parents=True)
        self.addCleanup(run_dir.release_run_lock, directory)
        calls = []
        holder = self.child(directory, runner)
        self.assertEqual(self.line(holder), "True")
        with mock.patch.object(fcntl, "flock", self.local_only(calls)):
            self.assertTrue(run_dir.run_lock_held(directory))
            self.assertTrue(run_dir.runner_here(directory, patient=False))  # No runner.json or wake.json: the lock says.
            self.assertIs(run_dir.hold_run_lock(directory, wait=0), False)
        holder.send_signal(signal.SIGKILL)
        self.assertEqual(holder.wait(timeout=10), -signal.SIGKILL)
        with mock.patch.object(fcntl, "flock", self.local_only(calls)):
            self.assertFalse(run_dir.run_lock_held(directory))
            self.assertIs(run_dir.hold_run_lock(directory, wait=0), True)
        run_dir.release_run_lock(directory)
        self.assertGreaterEqual(len(calls), 4)
        self.assertEqual(list(directory.iterdir()), [])
        self.assertTrue(self.mapped(directory / run_dir.RUN_LOCK).is_file())

    def test_repo_command_without_a_lock_root_says_what_to_set(self):
        """Without COVEY_LOCK_ROOT the repo command locks the file in place, as before; where flock fails it says so in
        words (not a traceback), and not as something the next turn's sandbox would fix."""
        from covey.core import repomap
        lock = self.cloud / "worktrees" / ".core.lock"
        lock.parent.mkdir(parents=True)
        with mock.patch.dict(os.environ):
            del os.environ["COVEY_LOCK_ROOT"]
            with repomap._tree_locked(lock, "建不了"):
                self.assertTrue(lock.is_file())
            with mock.patch("fcntl.flock", side_effect=OSError(errno.ENOSYS, "Function not implemented")):
                with self.assertRaises(repomap.RepoError) as raised:
                    with repomap._tree_locked(lock, "建不了 worktree 目录 x"):
                        pass
        self.assertIn("COVEY_LOCK_ROOT", str(raised.exception))
        self.assertFalse(raised.exception.later)
        # Only what a sandbox refuses is one for the next turn (Neon's review of 20c1da1c): not an I/O error.
        with mock.patch.dict(os.environ):
            del os.environ["COVEY_LOCK_ROOT"]
            for number, later in ((errno.EACCES, True), (errno.EROFS, True), (errno.EIO, False)):
                with mock.patch("fcntl.flock", side_effect=OSError(number, os.strerror(number))), \
                        self.assertRaises(repomap.RepoError) as raised:
                    with repomap._tree_locked(lock, "建不了"):
                        pass
                self.assertEqual(raised.exception.later, later, number)
        # The task's repos.json the same way (Neon's review of 20c1da1c): its lock is beside it, under topic_repos.
        from covey.core import topic_repos
        task = self.cloud / "runs" / "task"
        task.mkdir(parents=True)
        with mock.patch.dict(os.environ):
            del os.environ["COVEY_LOCK_ROOT"]
            with mock.patch("fcntl.flock", side_effect=OSError(errno.ENOSYS, "Function not implemented")):
                with self.assertRaisesRegex(repomap.RepoError, "repos.json.*COVEY_LOCK_ROOT"):
                    repomap._noted(topic_repos.add_request, task, {"name": "core"})
                with self.assertRaisesRegex(repomap.RepoError, "COVEY_LOCK_ROOT"):
                    repomap._noted(topic_repos.add_edit, task, {"op": "add", "path": "/absolute/repo"})
            with mock.patch("fcntl.flock", side_effect=OSError(errno.EIO, "I/O error")), self.assertRaises(OSError):
                repomap._noted(topic_repos.add_request, task, {"name": "core"})  # Not a lock it lacks: as it is.
        self.assertFalse(self.runtime.exists())

    def test_a_lock_directory_refused_here_is_said_in_words_not_a_traceback(self):
        """In Codex's sandbox (a user namespace) the parents of COVEY_LOCK_ROOT show as nobody's, file_lock refuses them
        (ValueError), and covey repo and the history index ended in a traceback (T1136's audit): words now, not one for a
        later turn; any other ValueError of a command without COVEY_LOCK_ROOT stays as it is."""
        from covey.core import history_index, repomap, topic_repos
        shared = self.home / "shared"
        shared.mkdir()
        shared.chmod(0o777)  # As unsafe an ancestor as one whose owner cannot be told.
        self.addCleanup(shared.chmod, 0o700)
        task = self.cloud / "runs" / "task"
        task.mkdir(parents=True)
        with mock.patch.dict(os.environ, {"COVEY_LOCK_ROOT": str(shared / "locks")}):
            with self.assertRaises(repomap.RepoError) as raised:
                with repomap._tree_locked(self.cloud / "worktrees" / ".core.lock", "建不了"):
                    pass
            self.assertIn("COVEY_LOCK_ROOT", str(raised.exception))
            self.assertFalse(raised.exception.later)
            with self.assertRaisesRegex(repomap.RepoError, "repos.json.*COVEY_LOCK_ROOT"):
                repomap._noted(topic_repos.add_request, task, {"name": "core"})
            with self.assertRaisesRegex(history_index.Busy, "COVEY_LOCK_ROOT"):
                with history_index._build_lock(self.cloud):
                    pass
        with mock.patch.dict(os.environ), self.assertRaisesRegex(ValueError, "other"):
            del os.environ["COVEY_LOCK_ROOT"]
            repomap._noted(mock.Mock(side_effect=ValueError("other")), task, {"name": "core"})
        self.assertFalse((shared / "locks").exists())

    def test_the_history_index_says_it_has_no_locks_not_that_another_builds(self):
        from covey.core import history_index
        with mock.patch.dict(os.environ):
            del os.environ["COVEY_LOCK_ROOT"]
            with mock.patch("fcntl.flock", side_effect=OSError(errno.ENOSYS, "Function not implemented")), \
                    self.assertRaisesRegex(history_index.Busy, "COVEY_LOCK_ROOT"):
                with history_index._build_lock(self.cloud):
                    pass
            with mock.patch("fcntl.flock", side_effect=BlockingIOError(errno.EAGAIN, "busy")), \
                    self.assertRaisesRegex(history_index.Busy, "正在建"):
                with history_index._build_lock(self.cloud):
                    pass

    def test_the_agy_budget_hook_counts_under_a_runtime_lock(self):
        """agy's tool-budget hook flocked its count in the agy home under the state directory: on a cloud disk without
        flock it failed and passed every call, the budget gone (Neon's review of 20c1da1c). With COVEY_LOCK_ROOT the
        home names the count's lock there and the hook locks that; without, the count itself, as before."""
        from covey.app import prompts
        from covey.backends.agy import budget_hook, home as agy_home
        budget = {"calls": 2, "text": prompts.BUDGET_TEXT.replace("{calls}", "2")}
        (self.cloud / "home" / ".gemini").mkdir(parents=True)
        call = {"toolCall": {"name": "run_command"}, "conversationId": "c"}
        with agy_home.PrivateHome(self.cloud / "state", self.cloud / "home", None, {}, budget=budget) as home:
            state = home / agy_home.BUDGET_STATE
            self.assertTrue(str(json.loads(state.read_text())["lock"]).startswith(str(self.runtime)))
            with mock.patch.object(fcntl, "flock", self.local_only([])):
                calls = [budget_hook.decide(state, call) for _ in range(3)]
        self.assertEqual([answer.get("decision") for answer in calls], ["ask", "ask", "deny"])
        with mock.patch.dict(os.environ):
            del os.environ["COVEY_LOCK_ROOT"]
            with agy_home.PrivateHome(self.cloud / "state2", self.cloud / "home", None, {}, budget=budget) as home:
                state = home / agy_home.BUDGET_STATE
                self.assertNotIn("lock", json.loads(state.read_text()))
                calls = [budget_hook.decide(state, call) for _ in range(3)]
        self.assertEqual([answer.get("decision") for answer in calls], ["ask", "ask", "deny"])

    def flocks(self, name, tree):
        """(``fcntl.flock`` calls in functions that open no descriptor with core/file_lock.py: {(name, function)}, what that
        look cannot follow: {(name, words)}) of one parsed file."""
        found, unchecked, in_functions = set(), set(), set()
        for function in ast.walk(tree):
            if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            opened = any(isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", ""))
                         in ("open_lock", "file_lock") for node in ast.walk(function))
            for node in ast.walk(function):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "flock"
                        and getattr(node.func.value, "id", "") == "fcntl"):
                    in_functions.add(node)
                    if not opened:
                        found.add((name, function.name))
        # What the walk above cannot see (T1136's audit): a flock outside any function, one imported by name or
        # under another name, and fcntl's other locks (lockf, F_SETLK, F_OFD_SETLK), which this check would miss.
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "fcntl":
                unchecked.add((name, "from fcntl import " + ", ".join(alias.name for alias in node.names)))
            elif isinstance(node, ast.Import):
                unchecked |= {(name, "import fcntl as " + alias.asname) for alias in node.names
                              if alias.name == "fcntl" and alias.asname}
            elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "flock"
                    and getattr(node.func.value, "id", "") == "fcntl" and node not in in_functions):
                unchecked.add((name, f"fcntl.flock outside a function, line {node.lineno}"))
            elif (isinstance(node, ast.Attribute) and getattr(node.value, "id", "") == "fcntl"
                    and (node.attr == "lockf" or node.attr.startswith(("F_SETLK", "F_OFD_SETLK")))):
                unchecked.add((name, f"fcntl.{node.attr}, line {node.lineno}"))
        return found, unchecked

    def check_flocks(self, sources, known):
        """Each ``fcntl.flock`` of ``sources`` ((name, source) pairs) locks a descriptor of core/file_lock.py or is in
        ``known`` ({(name, function): why not}), which names nothing that is gone."""
        found, unchecked = set(), set()
        for name, source in sources:
            here = self.flocks(name, ast.parse(source))
            found |= here[0]
            unchecked |= here[1]
        self.assertEqual(unchecked, set(), "a lock this check cannot follow: flock a descriptor of core/file_lock.py")
        self.assertEqual(found - set(known), set(), "flock on a file opened in place: use core/file_lock.py")
        self.assertEqual(set(known) - found - {("covey/core/file_lock.py", "file_lock"), ("covey/core/locks.py", "__exit__")},
                         set(), "listed here but gone: take it out")

    def test_every_flock_locks_a_file_from_file_lock(self):
        """Each ``fcntl.flock`` in the package locks a descriptor core/file_lock.py opened (``open_lock``, ``file_lock``),
        so COVEY_LOCK_ROOT moves it off a cloud disk; the few that do not are listed here with why. A new lock site that
        opens its file itself fails this, as covey repo's did (T1128)."""
        self.check_flocks([(path.relative_to(REPO).as_posix(), path.read_text(encoding="utf-8"))
                           for path in sorted((Path(REPO) / "covey").rglob("*.py"))], {
            ("covey/core/locks.py", "__exit__"): "unlocks the descriptor _open_locked took",
            ("covey/core/locks.py", "remove_unused_lock"): "returns before it without COVEY_LOCK_ROOT",
            ("covey/core/file_lock.py", "file_lock"): "the lock itself",
            ("covey/core/node_agent.py", "take_lock"): "a device's daemon, its home on the device's own disk",
            ("covey/core/node_agent.py", "running"): "the same lock, only looked at",
            ("covey/service/manager.py", "deploy_lock"): "shared with scripts/deploy_bridge.sh, which locks it in place",
            ("covey/service/browser_host.py", "take_profile"): "the browser profile's lock, shared with an extension's "
                                                              "one-shot browser commands, which lock it in place",
            ("covey/service/browser_host.py", "locked"): "the browser service's single instance, the same file for one "
                                                        "started by the Manager and one started by hand",
            ("covey/backends/agy/budget_hook.py", "decide"): "agy's hook, the standard library only: it locks the "
                                                            "file in COVEY_LOCK_ROOT home.py names (runtime_path)",
            ("covey/backends/agy/account_homes.py", "prepare"): "an agy account directory",
            ("covey/state/place.py", "instance_lock"): "the 状态服务's single instance where there is no abstract socket "
                                                      "(macOS): a file in this machine's lock directory, never a cloud disk",
        })

    def test_every_flock_of_the_scripts_locks_a_file_from_file_lock(self):
        """The same for what runs beside the package: scripts/, bin/ and web/deploy/, the Python inside their shell scripts
        too, where the deploy locked a file of the data home itself and stopped on a shared disk without flock."""
        sources = []
        for folder in ("scripts", "bin", "web/deploy"):
            for path in sorted((Path(REPO) / folder).rglob("*")):
                name = path.relative_to(REPO).as_posix()
                if path.suffix == ".py" and "tests" not in path.parts and "node_modules" not in path.parts:
                    sources.append((name, path.read_text(encoding="utf-8")))
                elif path.suffix == ".sh":
                    text = path.read_text(encoding="utf-8")
                    programs = HEREDOC.findall(text)
                    self.assertEqual(text.count("fcntl.flock("), sum(code.count("fcntl.flock(") for _, code in programs),
                                     f"{name}: Python this check does not find")
                    sources += [(name, code) for _, code in programs if "fcntl" in code]
                    shell = HEREDOC.sub("", text)
                    self.assertNotRegex(shell, r"(?m)^[^#\n]*\bflock\s", f"{name}: flock(1) locks a file in place")
        self.assertIn("scripts/deploy_bridge.sh", dict(sources))
        [publish] = (path.relative_to(REPO).as_posix() for path in (Path(REPO) / "web" / "deploy").glob("*/deploy.py"))
        self.check_flocks(sources, {
            ("scripts/deploy_bridge.sh", "deploy_lock"): "<service root>/deploy.lock, never waited for: older releases, "
                                                         "service/manager.py and installers lock this very file",
            ("scripts/land.py", "queue_lock"): "the clone's own queue: the land.py of every worktree, older ones too, has "
                                               "to lock the same file",
            ("scripts/land.py", "drive"): "the same queue's one driver",
            ("scripts/land.py", "driver_alive"): "the same lock, only looked at",
            ("scripts/land.py", "install_shared_web_deps"): "the same queue's folder, shared by the same worktrees",
            ("scripts/test_host.py", "slot"): "a test slot, always in /dev/shm",
            (publish, "run_lock"): "one publish per --out-dir, never waited for in the call: older "
                                                         "copies of the script lock this very file",
        })

    def test_the_check_of_flocks_sees_one_in_a_shell_script_s_python(self):
        """What let the deploy's lock through: a flock on a file the function opened itself, inside a heredoc."""
        script = ("#!/bin/bash\npython3 -I - <<'PY'\nimport fcntl, os\ndef build(data):\n"
                  "    fd = os.open(data / 'lock', os.O_RDWR | os.O_CREAT)\n    fcntl.flock(fd, fcntl.LOCK_EX)\nPY\n")
        [(_, code)] = HEREDOC.findall(script)
        self.assertEqual(self.flocks("x.sh", ast.parse(code)), ({("x.sh", "build")}, set()))
        with self.assertRaisesRegex(AssertionError, "use core/file_lock.py"):
            self.check_flocks([("x.sh", code)], {})

    def test_default_uses_original_flock_and_propagates_enosys(self):
        path = self.cloud / "original.lock"
        probe = """
import fcntl, sys
with open(sys.argv[1], "r+") as handle:
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        print("held", flush=True)
    except BlockingIOError:
        print("busy", flush=True)
"""
        with mock.patch.dict(os.environ):
            del os.environ["COVEY_LOCK_ROOT"]
            with locks.SharedFileLock(path) as lock:
                self.assertEqual(os.fstat(lock.fd).st_ino, path.stat().st_ino)
                child = self.child(path, probe)
                self.assertEqual(self.line(child), "busy")
                child.wait(timeout=10)
            with mock.patch("fcntl.flock", side_effect=OSError(errno.ENOSYS, "unsupported")):
                with self.assertRaises(OSError) as raised:
                    with locks.SharedFileLock(path):
                        pass
            self.assertEqual(raised.exception.errno, errno.ENOSYS)
        self.assertFalse(self.runtime.exists())

    def test_saved_results_lock_recreated_after_runtime_directory_loss(self):
        from covey.core.saved_results import _locked_results
        ctx = SimpleNamespace(state_dir=self.cloud)
        with self.assertRaises(FileNotFoundError):
            with _locked_results(ctx, "job"):
                pass
        self.assertFalse((self.cloud / "verified-results").exists())
        with _locked_results(ctx, "job", create=True):
            pass
        # Simulate a reboot only after every holder has exited.
        for path in self.runtime.iterdir():
            path.unlink()
        self.runtime.rmdir()
        with _locked_results(ctx, "job"):
            self.assertTrue(self.runtime.is_dir())

    def test_rejects_symlink_or_nonprivate_root_and_files(self):
        from covey.core.file_lock import file_lock
        path = self.cloud / "unsafe.lock"
        self.runtime.mkdir(mode=0o700)
        target = self.mapped(path)
        other = self.home / "other"
        other.write_text("keep")
        for kind in ("symlink", "hardlink", "directory", "fifo", "mode"):
            with self.subTest(kind=kind):
                if kind == "symlink":
                    target.symlink_to(other)
                elif kind == "hardlink":
                    os.link(other, target)
                elif kind == "directory":
                    target.mkdir()
                elif kind == "fifo":
                    os.mkfifo(target, 0o600)
                else:
                    target.touch()
                    target.chmod(0o644)  # Not touch(mode=): a 077 umask would leave it private.
                try:
                    with self.assertRaises((ValueError, OSError)):
                        with file_lock(path):
                            pass
                finally:
                    target.rmdir() if kind == "directory" else target.unlink()
        self.assertEqual(other.read_text(), "keep")
        self.runtime.chmod(0o755)
        with self.assertRaises((ValueError, OSError)):
            with file_lock(path):
                pass
        self.runtime.rmdir()
        self.runtime.symlink_to(self.cloud, target_is_directory=True)
        with self.assertRaises((ValueError, OSError)):
            with file_lock(path):
                pass

    def test_rejects_empty_relative_and_symlink_ancestor_roots(self):
        from covey.core.file_lock import file_lock
        alias = self.home / "alias"
        alias.symlink_to(self.cloud, target_is_directory=True)
        for value in ("", "relative", str(alias / "runtime")):
            with self.subTest(value=value), mock.patch.dict(os.environ, {"COVEY_LOCK_ROOT": value}):
                with self.assertRaises((ValueError, OSError)):
                    with file_lock(self.cloud / "lock"):
                        pass

    def test_rejects_foreign_owned_runtime_root_and_file(self):
        from covey.core.file_lock import file_lock
        path = self.cloud / "owner.lock"
        with file_lock(path):
            pass
        for target in (self.runtime, self.mapped(path)):
            identity = target.stat().st_ino
            fstat = os.fstat
            def foreign_owner(fd):
                info = fstat(fd)
                if info.st_ino == identity:
                    fields = list(info)
                    fields[4] = os.geteuid() + 1
                    return os.stat_result(fields)
                return info
            with self.subTest(target=target), mock.patch("os.fstat", side_effect=foreign_owner):
                with self.assertRaises(ValueError):
                    with file_lock(path):
                        pass

    def test_runtime_descriptors_close_on_success_and_failure(self):
        from covey.core.file_lock import file_lock
        for _ in range(30):
            with file_lock(self.cloud / "fd") as fd:
                self.assertFalse(os.get_inheritable(fd))
            with self.assertRaises(OSError):
                os.fstat(fd)
        opened = []
        real_open = os.open
        def track(*args, **kwargs):
            fd = real_open(*args, **kwargs)
            opened.append(fd)
            return fd
        with mock.patch("os.open", side_effect=track), \
                mock.patch("fcntl.flock", side_effect=OSError(errno.ENOSYS, "unsupported")):
            with self.assertRaises(OSError):
                with file_lock(self.cloud / "failure"):
                    pass
        for fd in opened:
            with self.assertRaises(OSError):
                os.fstat(fd)
