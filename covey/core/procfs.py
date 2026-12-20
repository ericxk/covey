"""A process's /proc/<pid>/stat, whether it waits in a read of a terminal, this boot's id and the file system a path is on,
read one way for every reader in the package. Standard library only. The boot watchdog (service/boot.py), the memory watchdog (service/memguard.py) and an extension's runtime supervisor
(an extension's supervisor) keep their own readers: each of them runs without the rest of the package."""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import subprocess

from covey.state import fs


@dataclass(frozen=True)
class Stat:
    """What the Bridge reads of /proc/<pid>/stat: the command name (comm, between the first "(" and the last
    ")") and fields 3 to 6, 22 and 24 of proc(5)."""
    name: str
    state: str
    ppid: int
    pgrp: int
    session: int
    start_ticks: int
    rss_pages: int


def stat(pid) -> Stat | None:
    """``pid``'s stat; None when the process has gone or its stat cannot be read, decoded or parsed."""
    try:
        raw = (Path("/proc") / str(pid) / "stat").read_text()
        fields = raw[raw.rindex(")") + 1:].split()
        return Stat(raw[raw.index("(") + 1:raw.rindex(")")], fields[0], int(fields[1]), int(fields[2]),
                    int(fields[3]), int(fields[19]), int(fields[21]))
    except (OSError, ValueError, IndexError):
        return None


def proc_info(pid) -> tuple[str, int, str] | None:
    """(state letter, process group, start marker) of ``pid``, or None when there is none.

    Matches core/device_shim.py (which runs standalone on remote devices and cannot import covey).
    """
    info = stat(pid)
    if info is not None:
        return info.state, info.pgrp, str(info.start_ticks)
    if os.path.isdir("/proc/self"):
        return None  # Linux: the process is gone.
    try:
        out = subprocess.run(["ps", "-o", "state=,pgid=,lstart=", "-p", str(pid)], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, timeout=5).stdout.decode("utf-8", "replace").split(None, 2)
        return out[0], int(out[1]), out[2].strip()
    except (OSError, subprocess.SubprocessError, IndexError, ValueError):
        return None


def process_alive(pid, start=None) -> bool:
    """Whether ``pid`` runs (a zombie does not count) and, given ``start``, is still the process that began then."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    info = proc_info(pid)
    return bool(info) and info[0][:1] not in "ZX" and (start is None or info[2] == str(start))


# The number of read(2) in /proc/<pid>/syscall, by machine: x86_64's own table, and the generic one arm64 uses.
READ_SYSCALL = {"x86_64": 0, "amd64": 0, "aarch64": 63, "arm64": 63}


def terminal_read(pid, number) -> tuple[str, int] | None:
    """``(terminal, read count)`` while ``pid`` sits in a read(2) (syscall ``number``, ``READ_SYSCALL``) of a terminal
    (``/dev/pts/*`` or ``/dev/tty*``), the count being the reads it has finished (``syscr`` of /proc/<pid>/io): the same
    pair a while later means it has waited all along. None for any other process, one that is running, gone or not
    readable (another user's)."""
    base = Path("/proc") / str(pid)
    try:
        fields = (base / "syscall").read_text().split()
        if len(fields) < 2 or fields[0] != str(number):
            return None
        terminal = os.readlink(base / "fd" / str(int(fields[1], 16)))
        if not terminal.startswith(("/dev/pts/", "/dev/tty")):
            return None
        counts = dict(line.split(":", 1) for line in (base / "io").read_text().splitlines() if ":" in line)
        return terminal, int(counts["syscr"])
    except (OSError, ValueError, KeyError):
        return None


def boot_id() -> str:
    """This boot's id. Raises OSError when it cannot be read."""
    return Path("/proc/sys/kernel/random/boot_id").read_text().strip()


# File system types on another machine: delegated to covey.state.fs so all core callers share one source of truth.
# The device-side program keeps its own stdlib-only copy (core/device_shim.py NETWORK_FS), checked in tests/test_fs.py.
NETWORK_FS = fs.NETWORK_FS


def filesystem(path, mountinfo="/proc/self/mountinfo"):
    """The type of the file system ``path`` is on (the longest mount point over it in ``mountinfo``); None when unknown."""
    try:
        with open(mountinfo, encoding="utf-8", errors="replace") as file:
            mounts = fs.parse_mountinfo(file.read())
    except OSError:
        return None
    if not mounts:
        return None
    resolved = fs.safe_resolve(path, mounts)
    entry = fs.match_mount(resolved, mounts)
    return entry.fstype if entry is not None else None


def network(kind) -> bool:
    """Whether the file system type ``kind`` (``filesystem``'s) is on another machine."""
    if not kind:
        return False
    return fs.classify_tier(kind) == "network"
