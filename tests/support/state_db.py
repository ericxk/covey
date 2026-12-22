"""A state directory of a test's own running in ``mode="db"`` against a real 状态服务 process, and workers in processes of
their own that reach the same database (the cross-process cases: locks, restarts, a second Bridge)."""
from __future__ import annotations

import atexit
import builtins
import fnmatch
import glob
import json
import os
from pathlib import Path
import pathlib
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

from support import REPO
from support.routed_scan import READERS
from support.state_service import Home, local_home

from covey.core import file_cache, local_paths, state_adapter, state_router, topics
from covey.state import place

PACKAGE = str(REPO / "covey") + os.sep
# The modules that may touch the files of a DB-mode state directory: the routing layer itself (its identity mirrors) and
# the service, the import and its check, which read a file-mode tree on purpose.
DISK_OWNERS = tuple(str(REPO / name) for name in ("covey/core/state_router.py", "covey/core/state_adapter.py", "covey/state/",
                                                  "covey/service/state_import.py", "covey/service/state_verify.py"))
# Covey's reads of a path the database keeps that are not of its rows, and why: the static scan's (RoutedFileTest).
DISK_READERS = {(f"covey/{rel}", function): why for (rel, function), why in READERS.items()}
WRITES = frozenset({"write_text", "write_bytes", "unlink", "touch", "chmod", "rename", "replace", "os.unlink", "os.remove",
                    "os.replace", "os.rename", "os.chmod", "os.utime", "shutil.copy", "shutil.copy2", "shutil.copyfile",
                    "shutil.copytree", "shutil.move", "shutil.rmtree"})  # open and os.open: by their mode and flags.
WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
# What is patched, and which positional arguments are paths (0: the first, a Path method's own; 1: a move's target).
PATH_CALLS = {**dict.fromkeys(("exists", "is_file", "is_dir", "read_text", "read_bytes", "write_text", "write_bytes",
                               "unlink", "stat", "lstat", "open", "iterdir", "glob", "rglob", "touch", "chmod"), (0,)),
              "rename": (0, 1), "replace": (0, 1)}
OS_CALLS = {**dict.fromkeys(("open", "stat", "lstat", "scandir", "listdir", "unlink", "remove", "chmod", "utime"), (0,)),
            "replace": (0, 1), "rename": (0, 1)}
MODULE_CALLS = {
    "os.path": (os.path, dict.fromkeys(("exists", "lexists", "isfile", "isdir", "getmtime", "getsize"), (0,))),
    "glob": (glob, {"glob": (0,), "iglob": (0,)}),
    "shutil": (shutil, {"copy": (0, 1), "copy2": (0, 1), "copyfile": (0, 1), "copytree": (0, 1), "move": (0, 1),
                        "rmtree": (0,)}),
}
# The standard library's code that works on paths, by the file its functions' code names (os, posixpath and genericpath
# are frozen: "<frozen os>"). A call made in it is put down to the first frame above it.
STDLIB_FS = tuple({function.__code__.co_filename for function in (os.makedirs, os.path.exists, os.path.join,
                                                                  shutil.copy2, glob.glob, fnmatch.filter,
                                                                  tempfile.mkstemp, pathlib.Path.exists)})
# The standard-library functions whose calls inside are their caller's reads of that path, also when Covey bound them
# before the patch (``from os.path import exists``). Others are let be: a resolve's lstat, a folder made for a write, a
# walk of a whole tree (a backup, the cleanup), which passes the database's folders without reading a row.
VIA_CHECKED = frozenset({"exists", "lexists", "isfile", "isdir", "getmtime", "getsize", "glob", "iglob", "copy", "copy2",
                         "copyfile", "move"})


class DiskGuard:
    """While a DB-mode test (or a worker of it) runs, each filesystem call Covey's own code makes on a path the database
    keeps (state_router routes it) is noted as ``file:line function call name``: such a call reads a file that is not
    there, or writes one nobody reads. The call is Covey's when the first frame above the standard library's path code is
    Covey's (os.path.exists's stat, shutil's open and glob's scandir are their caller's); both ends of a rename, replace,
    copy or move are looked at. The routing layer and the import are let be (DISK_OWNERS), so is a function DISK_READERS
    names; an identity file's disk mirror is the routing layer's alone."""

    def __init__(self, test: unittest.TestCase | None = None):
        self.found: dict[tuple, str] = {}
        self.local = threading.local()
        self.patchers = [mock.patch.object(Path, name, self.wrap(getattr(Path, name), name, at))
                         for name, at in PATH_CALLS.items()]
        self.patchers += [mock.patch.object(os, name, self.wrap(getattr(os, name), f"os.{name}", at))
                          for name, at in OS_CALLS.items()]
        self.patchers += [mock.patch.object(module, name, self.wrap(getattr(module, name), f"{prefix}.{name}", at))
                          for prefix, (module, calls) in MODULE_CALLS.items() for name, at in calls.items()]
        self.patchers.append(mock.patch.object(builtins, "open", self.wrap(builtins.open, "open", (0,))))
        for patcher in self.patchers:
            patcher.start()
        if test is not None:
            for patcher in self.patchers:
                test.addCleanup(patcher.stop)
            test.addCleanup(self.verify, test)

    def stop(self) -> list[str]:
        """Take the patches off (a guard made without a test); what was noted."""
        for patcher in reversed(self.patchers):
            patcher.stop()
        return sorted(self.found.values())

    def verify(self, test: unittest.TestCase) -> None:
        lines = sorted(self.found.values())
        if os.environ.get("DISK_GUARD_DUMP"):
            with open(os.environ["DISK_GUARD_DUMP"], "a", encoding="utf-8") as out:
                out.writelines(f"{test.id()} {line}\n" for line in lines)
        test.assertEqual(lines, [], "Covey's code touched DB rows as files")

    def wrap(self, real, name, at):
        def guarded(*args, **kwargs):
            if not getattr(self.local, "busy", False):
                write = name in WRITES or _writes(name, args, kwargs)
                for path in [args[i] for i in at if i < len(args)] + [kwargs[key] for key in ("target", "dst") if key in kwargs]:
                    self.check(name, path, write)
            return real(*args, **kwargs)

        return guarded

    def check(self, name: str, target, write: bool) -> None:
        if not isinstance(target, (str, bytes, os.PathLike)):
            return
        frame, via = sys._getframe(2), None  # 0 check, 1 guarded, 2 whoever called the patched function.
        while frame is not None and frame.f_code.co_filename.startswith(STDLIB_FS):
            via, frame = frame.f_code.co_name, frame.f_back
        # A frame above that is not Covey's: the test's own call, or one an outer patched call (its ``guarded``) checks.
        if (frame is None or (via is not None and via not in VIA_CHECKED)
                or not frame.f_code.co_filename.startswith(PACKAGE) or frame.f_code.co_filename.startswith(DISK_OWNERS)
                or frame.f_code.co_name == "ensure_private_dir"):  # A folder made for a write is no record.
            return
        # co_qualname: READERS names a method with its class (Cls.name).
        where, function = os.path.relpath(frame.f_code.co_filename, REPO), frame.f_code.co_qualname
        if (where, function) in DISK_READERS:
            return
        self.local.busy = True
        try:
            path = Path(os.fsdecode(target))
            if state_router.route_path(path) is not None or state_router.route_directory(path) is not None:
                shown = name if via is None else f"{name} (via {via})"
                self.found.setdefault((where, frame.f_lineno, function, path.name),
                                      f"{where}:{frame.f_lineno} {function} {shown} {path.name}")
        finally:
            self.local.busy = False


def _writes(name: str, args, kwargs) -> bool:
    """Whether an open may write: builtins.open's and Path.open's mode, os.open's flags."""
    if name == "open":
        mode = args[1] if len(args) > 1 else kwargs.get("mode", "r")
        return isinstance(mode, str) and any(flag in mode for flag in "wax+")
    if name == "os.open":
        flags = args[1] if len(args) > 1 else kwargs.get("flags", 0)
        return isinstance(flags, int) and bool(flags & WRITE_FLAGS)
    return False


def guard_this_process(report: str) -> None:
    """A worker's DiskGuard (start_worker runs this first): what Covey's code of the process touched is written to
    ``report`` as it exits, for finish_worker to fail the test on."""
    guard = DiskGuard()

    def write_report():
        Path(report).write_text("".join(f"{line}\n" for line in guard.stop()), encoding="utf-8")

    atexit.register(write_report)


def db_home(test: unittest.TestCase) -> Home:
    """A Home whose state directory says ``mode="db"`` with its service answering; COVEY_LOCK_ROOT is the Home's, and so
    is the host-local cache (a backup's database copy goes there). Covey's code touching a path the database keeps as a
    file fails the test (DiskGuard)."""
    home = local_home(test)
    patcher = mock.patch.dict(os.environ, {"COVEY_LOCK_ROOT": str(home.locks), "XDG_CACHE_HOME": str(home.root / "cache")})
    patcher.start()
    test.addCleanup(patcher.stop)

    # local_paths passes over an XDG_CACHE_HOME on a tmpfs or a network disk (a test's often is) for this host's real
    # cache: a state's cache folders are the Home's here, so a backup's database copy never lands in ~/.cache.
    def host_cache(_state, name, *_args, probe_write=False, **_options):
        if probe_write:
            (home.root / "cache" / name).mkdir(parents=True, exist_ok=True)
        return home.root / "cache" / name
    cache = mock.patch.object(local_paths, "state_cache_dir", host_cache)
    cache.start()
    test.addCleanup(cache.stop)
    for reset in (file_cache.reset, state_adapter.reset_mode_cache, state_adapter.close_clients,
                  topics.clear_topic_number_index):
        test.addCleanup(reset)
    proc = home.serve()
    home.ping(pid=proc.pid)
    mode_file = place.folder(home.state) / place.MODE
    mode_file.write_text(json.dumps({"mode": "db"}), encoding="utf-8")
    state_adapter.reset_mode_cache()
    DiskGuard(test)
    return home


def file_home(test: unittest.TestCase) -> Home:
    """A Home left in the default ``mode="file"``, with the same lock directory setting as ``db_home``."""
    home = local_home(test)
    patcher = mock.patch.dict(os.environ, {"COVEY_LOCK_ROOT": str(home.locks)})
    patcher.start()
    test.addCleanup(patcher.stop)
    for reset in (file_cache.reset, state_adapter.reset_mode_cache, topics.clear_topic_number_index):
        test.addCleanup(reset)
    state_adapter.reset_mode_cache()
    return home


def disk_files(state: Path) -> list[str]:
    """Every file under ``state`` but the service's own folder, relative: what a DB-mode run left on disk."""
    own = place.folder(state)
    return sorted(str(path.relative_to(state)) for path in state.rglob("*")
                  if path.is_file() and own not in path.parents)


# How long a worker may take. A worker imports Covey from this checkout with no compiled files (-B): on a network disk
# under a loaded test run that alone has taken over a minute (its stacks then were in importlib's reads).
WORKER_SECONDS = 150


def start_worker(home: Home, code: str, *args: str) -> subprocess.Popen:
    """``code`` run by a Python of its own (``sys.argv[1:]`` = ``args``), on this checkout, with the Home's lock directory:
    another process of the same deployment, as a task runner or a second Bridge is. Its Covey code is under a DiskGuard
    of its own (guard_this_process), read by finish_worker."""
    env = {**os.environ, "COVEY_LOCK_ROOT": str(home.locks), "PYTHONPATH": os.pathsep.join([str(REPO), str(REPO / "tests")])}
    out = tempfile.TemporaryFile()
    report = Path(tempfile.mkdtemp(dir=home.root)) / "disk-guard.txt"
    # Importing tests/support drops COVEY_* from the environment (support/__init__.py): the worker keeps what it was given.
    # One still running near WORKER_SECONDS prints where each of its threads is, for finish_worker's failure.
    guard = (f"import faulthandler, os; faulthandler.dump_traceback_later({WORKER_SECONDS - 10}); _given = dict(os.environ); "
             "import support.state_db as _disk_guard; os.environ.clear(); "
             f"os.environ.update(_given); _disk_guard.guard_this_process({str(report)!r})\n")
    child = subprocess.Popen([sys.executable, "-B", "-c", guard + code, *args], stdin=subprocess.DEVNULL, stdout=out,
                             stderr=subprocess.STDOUT, env=env, cwd=str(REPO), start_new_session=True)
    child.output = out  # type: ignore[attr-defined]
    child.disk_report = report  # type: ignore[attr-defined]
    return child


def finish_worker(child: subprocess.Popen, timeout: float = WORKER_SECONDS) -> str:
    """The worker's output once it exits 0; the test fails with that output otherwise."""
    try:
        code = child.wait(timeout)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait(5)
        code = None
    child.output.seek(0)  # type: ignore[attr-defined]
    text = child.output.read().decode("utf-8", "replace")  # type: ignore[attr-defined]
    child.output.close()  # type: ignore[attr-defined]
    if code != 0:
        raise AssertionError(f"worker exited {code}:\n{text}")
    report = child.disk_report  # type: ignore[attr-defined]
    touched = report.read_text(encoding="utf-8") if report.exists() else ""  # None: it left without its exit hooks.
    if touched:
        raise AssertionError(f"the worker's Covey code touched DB rows as files:\n{touched}")
    return text
