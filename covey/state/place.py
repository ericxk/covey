"""Where a state service's files are (docs/state-service.md) and its single-instance lock.

On the state directory's disk, under ``<state>/state/``: the database, its log, ``mode.json`` (whether the records are the
files' or the database's: the one source of that, a service and every client go by it), ``meta.json`` (the tables' version,
for a launcher to look at before it starts older code), ``service.json`` (where the running service listens, for a person's
``covey state status``), the stop mark ``covey state stop`` leaves and ``corrupt.json``, which a service that found its
database damaged leaves and no launcher starts past.

On this machine's disk, in the lock directory the caller passes (COVEY_LOCK_ROOT's value: this package reads no
environment) or, without one, in a directory of this user under /tmp (``PRIVATE``): the socket, the exits a service wrote
down as it left (``exit_path``; a service lives in a session of its own, so whoever started it is often not its parent to
see its exit code) and the damaged mark when the state directory's disk took no write. Never on the network disk, and
never reached through /proc/self/fd: a path longer than a socket address takes is refused (``SOCKET_MAX``).

The single instance (``instance_lock``): on Linux an abstract socket, gone with the process; elsewhere (macOS, which has
none) a ``flock`` on a file in the local directory. Standard library only."""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import socket
import stat
import sys
import threading
import time

FOLDER = "state"
DATABASE = "covey.sqlite"
LOG = "state.log"
MODE = "mode.json"
META = "meta.json"
SERVICE = "service.json"
STOPPED = "stopped.json"
CORRUPT = "corrupt.json"
PRIVATE = "/tmp/covey-state-{uid}"
SOCKET_MAX = 100  # sun_path is 108 bytes on Linux and 104 on macOS.


def clip(text: str, limit: int) -> str:
    """``text`` cut to ``limit`` characters with an ellipsis that says it was."""
    return text if len(text) <= limit else text[:limit] + "…"


def service_key(state_dir) -> str:
    """The key of a state directory: what core/process.py ``service_key`` gives (the Manager names a service's manifest
    by it), made here because this package imports nothing of core."""
    return hashlib.sha256(str(Path(state_dir).expanduser().resolve()).encode()).hexdigest()[:24]  # taste: ignore[TASTE017]


def folder(state_dir) -> Path:
    return Path(state_dir) / FOLDER


def lock_dir(lock_root: str | None) -> Path:
    """The local directory of the socket and the exit record: the lock directory, else this user's under /tmp."""
    return Path(lock_root) if lock_root else Path(PRIVATE.format(uid=os.getuid()))


def socket_path(lock_root: str | None, key: str) -> Path:
    """The service's socket; ValueError when the path is longer than a socket address takes."""
    path = lock_dir(lock_root) / f"state-{key}.sock"
    if len(os.fsencode(str(path))) > SOCKET_MAX:
        raise ValueError(f"the state service's socket path is over {SOCKET_MAX} bytes: {path}; use a shorter lock directory")
    return path


def exit_path(lock_root: str | None, key: str) -> Path:
    return lock_dir(lock_root) / f"state-{key}.exit.json"


def corrupt_fallback(lock_root: str | None, key: str) -> Path:
    """The damaged mark, when ``<state>/state/corrupt.json`` could not be written."""
    return lock_dir(lock_root) / f"state-{key}.corrupt"


def private(directory: Path) -> Path:
    """``directory``, made (0700, its parent must be there) when missing, and checked: a directory of this user with mode
    0700, not a link. ValueError otherwise: another user could put a socket of theirs in our place."""
    with contextlib.suppress(FileExistsError):
        os.mkdir(directory, 0o700)
    info = os.lstat(directory)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError(f"{directory} must be a directory of this user with mode 0700")
    return directory


def load(path: Path) -> dict | None:
    """The JSON object at ``path``; None when there is no file. ValueError when it is not one."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    if not isinstance(data, dict):
        raise ValueError(f"{path} is not a JSON object")
    return data


def save(path: Path, data: dict) -> None:
    """Write ``data`` to ``path`` whole: a temporary file beside it, flushed to the disk, then renamed over it (0600)."""
    path = Path(path)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_CLOEXEC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(data, out, ensure_ascii=False, indent=2, sort_keys=True)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


def marks(state_dir, lock_root: str | None) -> dict:
    """What lies about a service that does not answer: ``stopped`` (the stop mark), ``corrupt`` (the damaged mark, in
    either place) and ``exits`` (the non-zero exits it wrote down, oldest first); a file that cannot be read is
    ``{"unreadable": why}``."""
    key = service_key(state_dir)

    def read(path: Path) -> dict | None:
        try:
            return load(path)
        except (OSError, ValueError) as exc:
            return {"unreadable": f"{type(exc).__name__}: {exc}"}

    exits = read(exit_path(lock_root, key)) or {}
    return {"stopped": read(folder(state_dir) / STOPPED),
            "corrupt": read(folder(state_dir) / CORRUPT) or read(corrupt_fallback(lock_root, key)),
            "exits": exits.get("exits") if isinstance(exits.get("exits"), list) else []}


def instance_lock(key: str, directory: Path, wait: float):
    """The single-instance lock of the state service of ``key`` (an object to ``close``), tried until ``wait`` seconds
    have passed; None when another service keeps it. On Linux the abstract socket ``lark-bridge-<uid>-statedb-<key>``
    (core/process.py's naming), released by the kernel when the process goes; elsewhere a ``flock`` on
    ``state-<key>.instance`` in ``directory``, this machine's own disk."""
    deadline = time.monotonic() + wait
    while True:
        if sys.platform.startswith("linux"):
            held = socket.socket(socket.AF_UNIX)
            try:
                held.bind(f"\0lark-bridge-{os.getuid()}-statedb-{key}")
                return held
            except OSError:
                held.close()
        else:
            held = open(directory / f"state-{key}.instance", "ab")  # noqa: SIM115 - kept open as the lock
            try:
                fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return held
            except BlockingIOError:
                held.close()
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.05)
