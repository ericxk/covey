"""Explicit host-local lock files; durable paths never move. See docs/runtime-locks.md."""
from contextlib import contextmanager
import fcntl
import hashlib
import logging
import os
from pathlib import Path
import stat

import covey.core.env as cenv

LOG = logging.getLogger(__name__)
LOCK_ROOT_ENV = "COVEY_LOCK_ROOT"
DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def runtime_locks_enabled():
    """An explicitly empty setting is invalid, not permission to use cloud locks."""
    return cenv.has(LOCK_ROOT_ENV)


def _private(info, *, directory=False):
    kind, mode = (stat.S_ISDIR, 0o700) if directory else (stat.S_ISREG, 0o600)
    if (not kind(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != mode or (not directory and info.st_nlink != 1)):
        raise ValueError("runtime locks require owner-private directories (0700) and regular files (0600)")


def _open_root(create: bool = True):
    root = Path(cenv.get(LOCK_ROOT_ENV))
    if not root.is_absolute() or ".." in root.parts or len(root.parts) < 2:
        raise ValueError("COVEY_LOCK_ROOT must be an absolute private runtime directory")
    fd = os.open(root.anchor, DIRECTORY_FLAGS)
    try:
        for index, part in enumerate(root.parts[1:], 1):
            # Writable ancestors could allow another user to replace the lock directory.
            # Sticky shared parents such as /dev/shm protect entries owned by this user.
            parent = os.fstat(fd)
            if (parent.st_uid not in {0, os.geteuid()}
                    or (parent.st_mode & 0o022 and not parent.st_mode & stat.S_ISVTX)):
                raise ValueError("unsafe runtime lock directory ancestor")
            if create and index == len(root.parts) - 1:
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            child = os.open(part, DIRECTORY_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        _private(os.fstat(fd), directory=True)
        return fd
    except BaseException:
        os.close(fd)
        raise


def open_root():
    """A descriptor of COVEY_LOCK_ROOT, checked and made as every lock file in it is (owner-private, 0700, no
    writable ancestor): for what else lives there, the 本机实时通道's socket (core/live_channel.py). The caller closes it;
    ValueError when the setting or the directory is not fit."""
    return _open_root()


def open_lock(path, *, create=True):
    """Open a lock descriptor, without acquiring it. The caller must close it.

    Runtime files are always created, including after reboot. ``create=False``
    still requires the durable parent directory to exist, and never creates it.
    """
    path = Path(path)
    if not runtime_locks_enabled():
        return os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC | (os.O_CREAT if create else 0), 0o600)
    if not create and not stat.S_ISDIR(path.parent.stat().st_mode):
        raise NotADirectoryError(str(path.parent))
    name = _runtime_name(path)
    root = _open_root()
    try:
        flags = os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
        try:
            fd = os.open(name, flags | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=root)
        except FileExistsError:
            fd = os.open(name, flags, dir_fd=root)
        try:
            _private(os.fstat(fd))
            return fd
        except BaseException:
            os.close(fd)
            raise
    finally:
        os.close(root)


def _runtime_name(path) -> str:
    return hashlib.sha256(os.fsencode(Path(path).resolve())).hexdigest() + ".lock"


def runtime_path(path):
    """The lock file of ``path`` in COVEY_LOCK_ROOT, made now as ``open_lock`` makes it; None without runtime locks. For
    a process that imports nothing of the package (backends/agy/budget_hook.py): it opens and locks that file itself."""
    if not runtime_locks_enabled():
        return None
    os.close(open_lock(path))
    return Path(cenv.get(LOCK_ROOT_ENV)) / _runtime_name(path)


@contextmanager
def file_lock(path, *, operation=fcntl.LOCK_EX, create=True, source=None):
    """Hold flock for this scope. ``source`` preserves locking a data fd by default."""
    borrowed = source is not None and not runtime_locks_enabled()
    fd = source.fileno() if borrowed else open_lock(path, create=create)
    try:
        fcntl.flock(fd, operation)
        try:
            yield fd
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        if not borrowed:
            os.close(fd)


def _is_stale_empty_lock(info: os.stat_result, cutoff: float) -> bool:
    return (
        stat.S_ISREG(info.st_mode)
        and info.st_uid == os.geteuid()
        and stat.S_IMODE(info.st_mode) == 0o600
        and info.st_nlink == 1
        and info.st_size == 0
        and max(info.st_mtime, info.st_ctime) < cutoff
    )


def stale_runtime_locks(cutoff: float) -> list[Path]:
    """Read-only listing of 0-byte private ``.lock`` files under ``COVEY_LOCK_ROOT`` untouched since ``cutoff``."""
    if not runtime_locks_enabled():
        return []
    root_path = Path(cenv.get(LOCK_ROOT_ENV))
    try:
        root_fd = _open_root(create=False)
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        LOG.warning("skipping stale runtime lock scan (%s): %s", root_path, exc)
        return []
    found: list[Path] = []
    try:
        for name in sorted(os.listdir(root_fd)):
            if not name.endswith(".lock"):
                continue
            try:
                info = os.stat(name, dir_fd=root_fd, follow_symlinks=False)
            except OSError:
                continue
            if _is_stale_empty_lock(info, cutoff):
                found.append(root_path / name)
    except OSError as exc:
        LOG.warning("failed listing runtime lock directory (%s): %s", root_path, exc)
    finally:
        os.close(root_fd)
    return found


def remove_stale_runtime_lock(name: str, cutoff: float) -> bool:
    """Safely unlink one stale 0-byte ``.lock`` file inside validated ``COVEY_LOCK_ROOT`` when unheld."""
    if not runtime_locks_enabled() or not name.endswith(".lock") or "/" in name or name in (".", ".."):
        return False
    try:
        root_fd = _open_root(create=False)
    except FileNotFoundError:
        return False
    except (OSError, ValueError) as exc:
        LOG.warning("skipping stale runtime lock removal for %s: %s", name, exc)
        return False
    try:
        try:
            pre = os.stat(name, dir_fd=root_fd, follow_symlinks=False)
        except OSError:
            return False
        if not _is_stale_empty_lock(pre, cutoff):
            return False
        try:
            fd = os.open(name, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=root_fd)
        except OSError:
            return False
        try:
            opened = os.fstat(fd)
            if not _is_stale_empty_lock(opened, cutoff):
                return False
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return False
            try:
                current = os.stat(name, dir_fd=root_fd, follow_symlinks=False)
                if ((current.st_dev, current.st_ino) != (opened.st_dev, opened.st_ino)
                        or not _is_stale_empty_lock(current, cutoff)):
                    return False
                os.unlink(name, dir_fd=root_fd)
                return True
            except OSError:
                return False
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)
    finally:
        os.close(root_fd)
