"""A state directory of a test's own running in ``mode="db"`` against a real 状态服务 process, and workers in processes of
their own that reach the same database (the cross-process cases: locks, restarts, a second Bridge)."""
from __future__ import annotations

import builtins
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

from support import REPO
from support.state_service import Home, local_home

from covey.core import file_cache, state_adapter, state_codecs, state_router, topics
from covey.state import place

PACKAGE = str(REPO / "covey") + os.sep
# The modules that may touch the files of a DB-mode state directory: the routing layer itself (its identity mirrors) and
# the service, the import and its check, which read a file-mode tree on purpose.
DISK_OWNERS = tuple(str(REPO / name) for name in ("covey/core/state_router.py", "covey/core/state_adapter.py", "covey/state/",
                                                  "covey/service/state_import.py", "covey/service/state_verify.py"))
# Covey's reads of a folder the database keeps that are not of its rows, and why.
DISK_READERS = {
    ("covey/core/migrate.py", "_desk_topics"): "older releases' front-desk registry: files without .json, never imported",
}
# The identity files keep a read-only mirror on disk in DB mode (state_adapter._sync_identity_mirror): reading it is fine.
MIRRORS = frozenset(state_codecs.IDENTITY_MIRROR_FILES.values())
WRITES = frozenset({"write_text", "write_bytes", "unlink", "touch", "chmod", "rename", "replace", "os.unlink", "os.remove",
                    "os.replace", "os.rename", "os.chmod", "os.utime"})
PATH_CALLS = ("exists", "is_file", "is_dir", "read_text", "read_bytes", "write_text", "write_bytes", "unlink", "stat", "lstat",
              "open", "iterdir", "glob", "rglob", "touch", "chmod", "rename", "replace")
OS_CALLS = ("open", "stat", "lstat", "scandir", "listdir", "unlink", "remove", "replace", "rename", "chmod", "utime")


class DiskGuard:
    """While a DB-mode test runs, each filesystem call Covey's own code makes on a path the database keeps (state_router
    routes it) is noted as ``file:line call name``: such a call reads a file that is not there, or writes one nobody reads.
    The routing layer and the import are let be (DISK_OWNERS); a test's own calls are not Covey's, nor the standard
    library's on Covey's behalf (a resolve's stat)."""

    def __init__(self, test: unittest.TestCase):
        self.found: set[str] = set()
        self.local = threading.local()
        patches = [mock.patch.object(Path, name, self.wrap(getattr(Path, name), name)) for name in PATH_CALLS]
        patches += [mock.patch.object(os, name, self.wrap(getattr(os, name), f"os.{name}")) for name in OS_CALLS]
        patches.append(mock.patch.object(builtins, "open", self.wrap(builtins.open, "open")))
        for patcher in patches:
            patcher.start()
            test.addCleanup(patcher.stop)
        test.addCleanup(self.verify, test)

    def verify(self, test: unittest.TestCase) -> None:
        if os.environ.get("DISK_GUARD_DUMP"):
            with open(os.environ["DISK_GUARD_DUMP"], "a", encoding="utf-8") as out:
                out.writelines(f"{test.id()} {line}\n" for line in sorted(self.found))
        test.assertEqual(sorted(self.found), [], "Covey's code touched DB rows as files")

    def wrap(self, real, name):
        def guarded(target, *args, **kwargs):
            self.check(name, target)
            return real(target, *args, **kwargs)

        return guarded

    def check(self, name: str, target) -> None:
        if getattr(self.local, "busy", False) or not isinstance(target, (str, os.PathLike)):
            return
        frame = sys._getframe(2)  # Who made the call: Covey's code itself, not the standard library on its behalf (a resolve).
        if (not frame.f_code.co_filename.startswith(PACKAGE) or frame.f_code.co_filename.startswith(DISK_OWNERS)
                or frame.f_code.co_name == "ensure_private_dir"):  # A folder made for a write is no record.
            return
        where = os.path.relpath(frame.f_code.co_filename, REPO)
        if (where, frame.f_code.co_name) in DISK_READERS:
            return
        self.local.busy = True
        try:
            path = Path(os.fsdecode(target))
            if path.name in MIRRORS and name not in WRITES:
                return
            if state_router.route_path(path) is not None or state_router.route_directory(path) is not None:
                self.found.add(f"{where}:{frame.f_lineno} {frame.f_code.co_name} {name} {path.name}")
        finally:
            self.local.busy = False


def db_home(test: unittest.TestCase) -> Home:
    """A Home whose state directory says ``mode="db"`` with its service answering; COVEY_LOCK_ROOT is the Home's, and so
    is the host-local cache (a backup's database copy goes there). Covey's code touching a path the database keeps as a
    file fails the test (DiskGuard)."""
    home = local_home(test)
    patcher = mock.patch.dict(os.environ, {"COVEY_LOCK_ROOT": str(home.locks), "XDG_CACHE_HOME": str(home.root / "cache")})
    patcher.start()
    test.addCleanup(patcher.stop)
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


def start_worker(home: Home, code: str, *args: str) -> subprocess.Popen:
    """``code`` run by a Python of its own (``sys.argv[1:]`` = ``args``), on this checkout, with the Home's lock directory:
    another process of the same deployment, as a task runner or a second Bridge is."""
    env = {**os.environ, "COVEY_LOCK_ROOT": str(home.locks), "PYTHONPATH": os.pathsep.join([str(REPO), str(REPO / "tests")])}
    out = tempfile.TemporaryFile()
    child = subprocess.Popen([sys.executable, "-B", "-c", code, *args], stdin=subprocess.DEVNULL, stdout=out,
                             stderr=subprocess.STDOUT, env=env, cwd=str(REPO), start_new_session=True)
    child.output = out  # type: ignore[attr-defined]
    return child


def finish_worker(child: subprocess.Popen, timeout: float = 60) -> str:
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
    return text
