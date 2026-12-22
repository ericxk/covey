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
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pwd
import socket
import stat
import sys
import threading
import time

from covey.state import fs

FOLDER = "state"
DATABASE = "covey.sqlite"
LOG = "state.log"
MODE = "mode.json"
META = "meta.json"
SERVICE = "service.json"
STOPPED = "stopped.json"
CORRUPT = "corrupt.json"
REPLICA = "replica"
EPOCHS = "epochs"
CLEAN_LOCAL = "clean_local.json"
SHIP_STATE = "ship_state.json"
ORPHANED = "orphaned"
PRIVATE = "/tmp/covey-state-{uid}"
SOCKET_MAX = 100  # sun_path is 108 bytes on Linux and 104 on macOS.
MIN_FALLBACK_BYTES = 1 << 30
_DIR_OPEN_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def clip(text: str, limit: int) -> str:
    """``text`` cut to ``limit`` characters with an ellipsis that says it was."""
    return text if len(text) <= limit else text[:limit] + "…"


def service_key(state_dir, mountinfo: str | os.PathLike[str] | None = None) -> str:
    """The key of a state directory: what core/process.py ``service_key`` gives (the Manager names a service's manifest
    by it), made here because this package imports nothing of core."""
    expanded = os.path.expanduser(os.fspath(state_dir))
    if mountinfo is not None:
        normalized = fs.safe_resolve(expanded, fs.read_mountinfo(mountinfo))
    elif sys.platform.startswith("linux"):
        normalized = fs.safe_resolve(expanded, fs.read_mountinfo(fs.MOUNTINFO_PATH))
    else:
        normalized = str(Path(expanded).resolve())
    return hashlib.sha256(normalized.encode()).hexdigest()[:24]  # taste: ignore[TASTE017]


def folder(state_dir) -> Path:
    return Path(state_dir) / FOLDER


def replica_dir(state_dir) -> Path:
    """Network-tier replica root under ``<state>/state/replica``."""
    return folder(state_dir) / REPLICA


def epochs_dir(state_dir) -> Path:
    """Immutable per-epoch replica directory under ``<state>/state/replica/epochs``."""
    return replica_dir(state_dir) / EPOCHS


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


def heal_path(lock_root: str | None, key: str) -> Path:
    """Self-heal attempt counter kept in the local lock directory, outside the local DB folder."""
    return lock_dir(lock_root) / f"state-{key}.heal.json"


def private(directory: Path) -> Path:
    """``directory``, made (0700, its parent must be there) when missing, and checked: a directory of this user with mode
    0700, not a link. ValueError otherwise: another user could put a socket of theirs in our place."""
    with contextlib.suppress(FileExistsError):
        os.mkdir(directory, 0o700)
    info = os.lstat(directory)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError(f"{directory} must be a directory of this user with mode 0700")
    return directory


def ensure_private_dir(path: Path, allow_unsticky_parent: bool = False) -> Path:
    """Create (including missing parents) and validate an owner-only 0700 non-symlink directory using O_NOFOLLOW."""
    target = Path(path)
    if not target.is_absolute() or ".." in target.parts or len(target.parts) < 2:
        raise ValueError(f"private directory must be an absolute normalized path: {target}")
    parent = target.parent
    if not parent.exists():
        ensure_private_dir(parent, allow_unsticky_parent=allow_unsticky_parent)
    euid = os.geteuid()
    parent_lst = os.lstat(parent)
    if stat.S_ISLNK(parent_lst.st_mode) and parent_lst.st_uid != 0:
        raise ValueError(f"unsafe symlink parent: {parent}")
    parent_st = os.stat(parent)
    shared_writable = bool(parent_st.st_mode & 0o022)
    shared_parent = shared_writable or parent_st.st_uid != euid
    allow_here = allow_unsticky_parent and parent == Path("/tmp")
    if not allow_here:
        if parent_st.st_uid not in (0, euid):
            raise ValueError(f"unsafe parent owner for {parent}")
        if shared_writable and not (parent_st.st_mode & stat.S_ISVTX):
            raise ValueError(f"unsafe shared parent without sticky bit: {parent}")
    with contextlib.suppress(FileExistsError):
        os.mkdir(target, 0o700)
    dir_fd = os.open(target, _DIR_OPEN_FLAGS)
    try:
        info = os.fstat(dir_fd)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != euid:
            raise ValueError(f"{target} must be a directory owned by uid {euid}")
        mode = stat.S_IMODE(info.st_mode)
        if mode != 0o700:
            if shared_parent or allow_here:
                raise ValueError(f"{target} must have mode 0700 under shared parent (got {oct(mode)})")
            os.fchmod(dir_fd, 0o700)
            if stat.S_IMODE(os.fstat(dir_fd).st_mode) != 0o700:
                raise ValueError(f"could not tighten {target} to mode 0700")
    finally:
        os.close(dir_fd)
    return target


def ensure_dir_synced(directory: Path) -> None:
    """Create ``directory`` (0700) along with missing parents and fsync each parent directory entry."""
    target = Path(directory)
    if target.is_dir():
        return
    parent = target.parent
    if parent != target and not parent.is_dir():
        ensure_dir_synced(parent)
    target.mkdir(mode=0o700, exist_ok=True)
    if parent != target:
        fsync_dir(parent)


def _select_local_root(
    candidates: list[tuple[Path, int, bool]],
    mountinfo: str | os.PathLike[str] | None,
) -> Path:
    """Pick the first writable non-network candidate root using pure stdlib fs inspection (zero env reads)."""
    errors: list[str] = []
    for path, min_bytes, allow_memory in candidates:
        info = fs.inspect(path, mountinfo=mountinfo)
        if info.readonly or not info.writable:
            errors.append(f"{path}: readonly/unwritable")
            continue
        if info.tier == "network":
            errors.append(f"{path}: network({info.fstype})")
            continue
        if info.tier == "memory" and not allow_memory:
            errors.append(f"{path}: memory({info.fstype})")
            continue
        if min_bytes > 0 and 0 <= info.avail_bytes < min_bytes:
            errors.append(f"{path}: low-space({info.avail_bytes})")
            continue
        return path
    raise OSError("no writable local directory available: " + "; ".join(errors))


def _local_state_root(
    mountinfo: str | os.PathLike[str] | None = None,
    platform: str | None = None,
) -> Path:
    """Pick the host-local state root using pure stdlib ``pwd.getpwuid`` and ``fs.inspect`` (zero env reads)."""
    plat = sys.platform if platform is None else platform
    uid = os.getuid()
    pw_home: Path | None = None
    try:
        raw_dir = pwd.getpwuid(uid).pw_dir
        if raw_dir:
            pw_home = Path(raw_dir)
    except (KeyError, OSError):
        pw_home = None

    if plat == "darwin":
        state_candidates: list[tuple[Path, int, bool]] = []
        if pw_home is not None:
            state_candidates.append((pw_home / "Library" / "Application Support" / "Covey", 0, False))
        var_state = Path(f"/private/var/tmp/covey-state-u{uid}")
        tmp_state = Path(f"/tmp/covey-state-u{uid}")
        state_candidates.extend([(var_state, MIN_FALLBACK_BYTES, False), (var_state, 0, False), (tmp_state, 0, True)])
        return _select_local_root(state_candidates, mountinfo)

    candidates: list[tuple[Path, int, bool]] = []
    if pw_home is not None:
        candidates.append((pw_home / ".local" / "state" / "covey", 0, False))
    var_tmp = Path(f"/var/tmp/covey-state-u{uid}")
    plain_tmp = Path(f"/tmp/covey-state-u{uid}")
    candidates.extend([
        (var_tmp, MIN_FALLBACK_BYTES, False),
        (plain_tmp, 0, False),
        (var_tmp, 0, False),
        (plain_tmp, 0, True),
    ])
    return _select_local_root(candidates, mountinfo)


def default_local_dirs(
    state_dir: Path | str,
    mountinfo: str | os.PathLike[str] | None = None,
    platform: str | None = None,
) -> tuple[Path, Path]:
    """Pure stdlib, zero-env fallback ``(local_db_dir, log_dir)`` shared by ``state/cli.py`` and ``state/server.py``.

    On local disks both resolve in-place to ``<state>/state``. On network disks both resolve onto a host-local
    persistent disk using ``pwd.getpwuid`` and ``fs.inspect`` (never reading environment variables).
    """
    state_folder = folder(state_dir)
    info = fs.inspect(state_dir, mountinfo=mountinfo)
    if info.tier != "network":
        return state_folder, state_folder

    plat = sys.platform if platform is None else platform
    uid = os.getuid()
    key = service_key(state_dir, mountinfo=mountinfo)
    state_root = _local_state_root(mountinfo=mountinfo, platform=plat)
    if plat == "darwin":
        pw_home: Path | None = None
        try:
            raw_dir = pwd.getpwuid(uid).pw_dir
            if raw_dir:
                pw_home = Path(raw_dir)
        except (KeyError, OSError):
            pw_home = None
        log_candidates: list[tuple[Path, int, bool]] = []
        if pw_home is not None:
            log_candidates.append((pw_home / "Library" / "Logs" / "Covey", 0, False))
        var_log = Path(f"/private/var/tmp/covey-logs-u{uid}")
        tmp_log = Path(f"/tmp/covey-logs-u{uid}")
        log_candidates.extend([(var_log, MIN_FALLBACK_BYTES, False), (var_log, 0, False), (tmp_log, 0, True)])
        logs_root = _select_local_root(log_candidates, mountinfo)
        return state_root / "state" / key, logs_root / key

    return state_root / "state" / key, state_root / "logs" / key


def page_state_dir(
    state_dir: Path | str,
    mountinfo: str | os.PathLike[str] | None = None,
    platform: str | None = None,
) -> Path:
    """Host-local page database directory: ``<local_state_root>/page/<service_key(state_dir)>`` (zero env/NFS reads)."""
    key = service_key(state_dir, mountinfo=mountinfo)
    return _local_state_root(mountinfo=mountinfo, platform=platform) / "page" / key


def page_socket_path(
    state_dir: Path | str,
    lock_root: str | None = None,
    mountinfo: str | os.PathLike[str] | None = None,
    platform: str | None = None,
) -> Path:
    """Unix socket path for ``state_dir``'s host-local page database instance."""
    page_dir = page_state_dir(state_dir, mountinfo=mountinfo, platform=platform)
    return socket_path(lock_root, service_key(page_dir, mountinfo=mountinfo))


def fsync_dir(directory: Path) -> None:
    """Best-effort fsync of a directory entry table, propagating storage/IO errors while ignoring unsupported FS."""
    try:
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    except OSError as exc:
        if exc.errno in (errno.EINVAL, errno.EBADF, errno.EPERM, errno.EACCES, errno.ENOSYS):
            return
        raise
    try:
        os.fsync(fd)
    except OSError as exc:
        if exc.errno not in (errno.EINVAL, errno.EBADF, errno.EROFS, errno.ENOSYS):
            raise
    finally:
        os.close(fd)


def save_atomic_bytes(path: Path, raw: bytes, mode: int = 0o600) -> None:
    """Write ``raw`` to ``path`` atomically via temporary sibling, fsync and os.replace."""
    target = Path(path)
    temporary = target.with_name(f".{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_CLOEXEC, mode)
    try:
        try:
            view = memoryview(raw)
            written = 0
            while written < len(view):
                written += os.write(fd, view[written:])
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(temporary, target)
        fsync_dir(target.parent)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


def parse_flip_hold(raw) -> dict | None:
    """Normalize ``mode.json['flip_hold']``: ``False``/``None`` mean unheld; a dict or ``True`` means held."""
    if raw is None or raw is False:
        return None
    if raw is True:
        return {"legacy": True}
    if isinstance(raw, dict):
        return raw if raw else None
    return None


def flip_hold_active(mode_doc: dict | None, now: float | None = None) -> bool:
    """Whether ``mode_doc`` currently holds an unexpired ``flip_hold`` lease."""
    if not isinstance(mode_doc, dict):
        return False
    hold = parse_flip_hold(mode_doc.get("flip_hold"))
    if hold is None:
        return False
    expires_at = hold.get("expires_at")
    if isinstance(expires_at, (int, float)) and not isinstance(expires_at, bool):
        check_now = time.time() if now is None else now
        if check_now >= float(expires_at):
            return False
    return True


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
        fsync_dir(path.parent)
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
