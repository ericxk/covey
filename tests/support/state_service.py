"""A state directory and a lock directory of a test's own for the 状态服务 (covey/state), and the ending of the services a
test starts there: each runs in a session of its own and is ended with its whole process group."""
from __future__ import annotations

import contextlib
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from support.checkout import local_checkout

from covey.state import client, fs, place

ENTRY = "bin/covey_state.py"  # In local_checkout().


def end_group(pid: int, child: subprocess.Popen | None = None) -> None:
    """End the process group of ``pid`` (a service is the leader of its own session): SIGTERM, then SIGKILL after 5 s."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        with contextlib.suppress(ProcessLookupError):
            os.killpg(pid, sig)
        if child is not None:
            with contextlib.suppress(subprocess.TimeoutExpired):
                child.wait(5)
                return
        elif gone(pid, 5):
            return


def gone(pid: int, wait: float) -> bool:
    """Whether ``pid`` ends (or is a zombie, left to its parent's reaper) within ``wait`` seconds."""
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        try:
            state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
        except (OSError, IndexError):
            return True
        if state in {"Z", "X"}:
            return True
        time.sleep(0.02)
    return False


class Home:
    """A state directory and a lock directory of a test's own, and the services it starts there."""

    def __init__(self, test: unittest.TestCase):
        tmp = tempfile.TemporaryDirectory()
        test.addCleanup(tmp.cleanup)
        self.test = test
        self.root = Path(tmp.name)
        self.state = self.root / "state"
        self.state.mkdir()
        # Short, as a real lock directory is (/dev/shm/lark-bridge-locks-<uid>): a socket's address takes 108 bytes at most,
        # and a test's temporary directory can be most of them.
        locks = tempfile.TemporaryDirectory(prefix="covey-state-", dir="/dev/shm" if os.path.isdir("/dev/shm") else None)
        test.addCleanup(locks.cleanup)
        self.locks = Path(locks.name)
        self.key = place.service_key(self.state)
        self.folder = place.folder(self.state)
        self.socket = place.socket_path(str(self.locks), self.key)
        test.addCleanup(self.end_known)

    def serve(self) -> subprocess.Popen:
        """``covey_state.py serve`` as its launcher runs it: a session of its own, its output in state.log."""
        self.folder.mkdir(mode=0o700, exist_ok=True)
        with open(self.folder / place.LOG, "ab") as log:
            child = subprocess.Popen([sys.executable, "-B", str(local_checkout() / ENTRY), "serve", "--state-dir", str(self.state),
                                      "--lock-root", str(self.locks)], stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                     start_new_session=True)
        self.test.addCleanup(end_group, child.pid, child)
        return child

    def ping(self, pid: int | None = None, wait: float = 60) -> dict:
        """The service's ping once it answers (by ``pid``, when given). Under a loaded test run a service
        has taken over 10 s to import and answer."""
        deadline = time.monotonic() + wait
        while True:
            try:
                answer = client.ping(self.socket)
                if pid is None or answer["pid"] == pid:
                    return answer
            except (client.Unreachable, client.Refused):
                pass
            if time.monotonic() >= deadline:
                self.test.fail(f"no service answered within {wait}s; its log:\n{self.log()}")
            time.sleep(0.05)

    def log(self) -> str:
        try:
            return (self.folder / place.LOG).read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            return "(none)"

    def exits(self) -> list[dict]:
        return (place.load(place.exit_path(str(self.locks), self.key)) or {}).get("exits", [])

    def end_known(self) -> None:
        """End the service service.json names, when one runs: one a test started through ``covey state start``."""
        with contextlib.suppress(OSError, ValueError):
            pid = (place.load(self.folder / place.SERVICE) or {}).get("pid")
            if isinstance(pid, int) and not gone(pid, 0):
                end_group(pid)


def local_temp_root() -> str | None:
    """A local-disk directory for a test's state when the temporary directory is on a network mount (the service keeps
    its database on local disk only); None when the temporary directory already is local."""
    if fs.inspect(tempfile.gettempdir()).tier != "network":
        return None
    for candidate in ("/dev/shm", "/var/tmp", "/tmp"):
        if os.path.isdir(candidate) and fs.inspect(candidate).tier != "network":
            return candidate
    return None


def local_home(test: unittest.TestCase) -> Home:
    """A Home whose state directory is on local disk (``local_temp_root``)."""
    local_dir = local_temp_root()
    if local_dir is None:
        return Home(test)
    made = tempfile.TemporaryDirectory
    with mock.patch("support.state_service.tempfile.TemporaryDirectory",
                    side_effect=lambda *a, **kw: made(*a, dir=kw.pop("dir", local_dir), **kw)):
        return Home(test)
