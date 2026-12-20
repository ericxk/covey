"""Cross-platform read-only filesystem tier inspection (Linux mountinfo and macOS statfs).

Standard library only and reads no environment variables, so any layer of ``covey`` (including ``covey/state/``)
can classify a path as ``local``, ``network`` or ``memory`` without blocking on a hung network mount or touching
the disk with writes.
"""
from __future__ import annotations

from collections import deque
from collections.abc import Sequence
import ctypes
from dataclasses import dataclass
import logging
import os
import re
import stat
import sys

_LOG = logging.getLogger(__name__)

MAX_SYMLINK_DEPTH = 40
MOUNTINFO_PATH = "/proc/self/mountinfo"
_OCTAL_ESCAPE_RE = re.compile(r"\\([0-7]{3})")

MEMORY_FS = frozenset({"tmpfs", "ramfs", "devtmpfs"})
NETWORK_FS = frozenset({
    "nfs",
    "nfs4",
    "cifs",
    "smbfs",
    "smb3",
    "afs",
    "afpfs",
    "ceph",
    "lustre",
    "gpfs",
    "9p",
    "beegfs",
    "glusterfs",
    "virtiofs",
    "davfs",
    "webdav",
    "sshfs",
    "weka",
    "ocfs2",
    "gfs2",
    "ncpfs",
    "coda",
    "orangefs",
    "panfs",
    "fuse",
    "osxfuse",
    "macfuse",
})
NETWORK_FS_PREFIXES = ("nfs", "cifs", "smb", "virtio_pfs", "pfuse", "fuse.")
LOCAL_FUSE_ALLOW = frozenset({
    "fuseblk",
    "fuse.ntfs",
    "fuse.ntfs-3g",
    "fuse.exfat",
    "fuse.encfs",
    "fuse.gocryptfs",
})

# Darwin <sys/mount.h> 64-bit statfs flags and ABI layout (shared by arm64 statfs and x86_64 statfs$INODE64).
DARWIN_LIBSYSTEM = "/usr/lib/libSystem.B.dylib"
DARWIN_MNT_RDONLY = 0x00000001
DARWIN_MNT_NOEXEC = 0x00000004
DARWIN_MNT_LOCAL = 0x00001000


class DarwinStatfs(ctypes.Structure):
    """macOS 64-bit ``struct statfs`` (2168 bytes; ``f_flags`` @ 64, ``f_fstypename`` @ 72, ``f_mntonname`` @ 88)."""

    _fields_ = [
        ("f_bsize", ctypes.c_uint32),
        ("f_iosize", ctypes.c_int32),
        ("f_blocks", ctypes.c_uint64),
        ("f_bfree", ctypes.c_uint64),
        ("f_bavail", ctypes.c_uint64),
        ("f_files", ctypes.c_uint64),
        ("f_ffree", ctypes.c_uint64),
        ("f_fsid", ctypes.c_int32 * 2),
        ("f_owner", ctypes.c_uint32),
        ("f_type", ctypes.c_uint32),
        ("f_flags", ctypes.c_uint32),
        ("f_fssubtype", ctypes.c_uint32),
        ("f_fstypename", ctypes.c_char * 16),
        ("f_mntonname", ctypes.c_char * 1024),
        ("f_mntfromname", ctypes.c_char * 1024),
        ("f_flags_ext", ctypes.c_uint32),
        ("f_reserved", ctypes.c_uint32 * 7),
    ]


@dataclass(frozen=True)
class MountEntry:
    """One parsed row of Linux ``/proc/self/mountinfo``."""

    mountpoint: str
    fstype: str
    mnt_opts: frozenset[str]
    super_opts: frozenset[str]

    @property
    def options(self) -> frozenset[str]:
        """Combined mount and superblock options so per-mount flags like ``ro`` are never masked."""
        return self.mnt_opts | self.super_opts


@dataclass(frozen=True)
class FsInfo:
    """Read-only snapshot of the filesystem backing a path."""

    path: str
    mountpoint: str
    fstype: str
    tier: str
    readonly: bool
    noexec: bool
    volatile: bool
    writable: bool
    avail_bytes: int


def unescape_mountinfo(raw: str) -> str:
    """Decode all Linux mountinfo octal escapes (such as ``\\040``, ``\\011``, ``\\012``, ``\\134``) in one pass."""
    return _OCTAL_ESCAPE_RE.sub(lambda match: chr(int(match.group(1), 8)), raw)


def parse_mountinfo(text: str) -> tuple[MountEntry, ...]:
    """Parse ``/proc/self/mountinfo`` text into ordered ``MountEntry`` rows."""
    entries: list[MountEntry] = []
    for line in text.splitlines():
        left, sep, right = line.partition(" - ")
        if not sep:
            continue
        left_fields = left.split()
        right_fields = right.split()
        if len(left_fields) < 6 or not right_fields:
            continue
        mountpoint = unescape_mountinfo(left_fields[4]).rstrip("/") or "/"
        mnt_opts = frozenset(opt for opt in left_fields[5].split(",") if opt)
        fstype = unescape_mountinfo(right_fields[0]).lower()
        super_opts = frozenset(opt for opt in (right_fields[2].split(",") if len(right_fields) >= 3 else ()) if opt)
        entries.append(MountEntry(mountpoint=mountpoint, fstype=fstype, mnt_opts=mnt_opts, super_opts=super_opts))
    return tuple(entries)


def read_mountinfo(path: str | os.PathLike[str] = MOUNTINFO_PATH) -> tuple[MountEntry, ...]:
    """Read and parse ``path`` (``/proc/self/mountinfo`` by default); returns ``()`` on error."""
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return parse_mountinfo(handle.read())
    except OSError as exc:
        _LOG.warning("could not read mountinfo %s: %s", path, exc)
        return ()


def classify_tier(fstype: str, mnt_local: bool | None = None) -> str:
    """Classify a normalized filesystem name as ``memory``, ``network`` or ``local``."""
    kind = (fstype or "").strip().lower()
    if kind in MEMORY_FS:
        return "memory"
    if kind in LOCAL_FUSE_ALLOW:
        return "network" if mnt_local is False else "local"
    if kind in NETWORK_FS or kind.startswith(NETWORK_FS_PREFIXES) or "fuse" in kind:
        return "network"
    if mnt_local is False:
        return "network"
    return "local"


def match_mount(path: str, mounts: Sequence[MountEntry]) -> MountEntry | None:
    """Longest-prefix mount matching ``path``; later entries win on identical mountpoints (overmounts)."""
    target = os.path.normpath(path)
    best: MountEntry | None = None
    best_len = -1
    for entry in mounts:
        point = entry.mountpoint
        matched = point == "/" or target == point or target.startswith(point + "/")
        if matched and len(point) >= best_len:
            best = entry
            best_len = len(point)
    return best


def _append_lexical(base: str, parts: Sequence[str]) -> str:
    """Lexically join remaining path components onto ``base`` without any filesystem syscall."""
    current = base
    for part in parts:
        if not part or part == ".":
            continue
        if part == "..":
            current = os.path.dirname(current) if current != "/" else "/"
        else:
            current = f"/{part}" if current == "/" else f"{current}/{part}"
    return current


def safe_resolve(path: str | os.PathLike[str], mounts: Sequence[MountEntry]) -> str:
    """Resolve symlinks component-by-component, stopping before any syscall on a network mount.

    Expands symlinks inside local or memory mounts (up to ``MAX_SYMLINK_DEPTH`` steps to guard against loops)
    and stops immediately once any step reaches a network mount so a hung hard-NFS mount cannot block resolution.
    """
    raw = os.fspath(path)
    if not raw:
        raw = os.getcwd()
    elif not os.path.isabs(raw):
        raw = os.path.join(os.getcwd(), raw)

    current = "/"
    pending: deque[str] = deque(part for part in raw.split("/") if part and part != ".")
    links_followed = 0
    missing_depth = 0

    root_entry = match_mount("/", mounts)
    if root_entry is not None and classify_tier(root_entry.fstype) == "network":
        return _append_lexical("/", pending)

    while pending:
        part = pending.popleft()
        if part == "..":
            if current != "/":
                current = os.path.dirname(current)
            if missing_depth > 0:
                missing_depth -= 1
            continue

        candidate = f"/{part}" if current == "/" else f"{current}/{part}"
        entry = match_mount(candidate, mounts)
        if entry is not None and classify_tier(entry.fstype) == "network":
            return _append_lexical(candidate, pending)

        if missing_depth > 0:
            current = candidate
            missing_depth += 1
            continue

        try:
            st = os.lstat(candidate)
        except OSError:
            current = candidate
            missing_depth = 1
            continue

        if stat.S_ISLNK(st.st_mode):
            links_followed += 1
            if links_followed > MAX_SYMLINK_DEPTH:
                return _append_lexical(candidate, pending)
            try:
                target = os.readlink(candidate)
            except OSError:
                current = candidate
                continue
            if os.path.isabs(target):
                current = "/"
            target_parts = [piece for piece in target.split("/") if piece and piece != "."]
            pending.extendleft(reversed(target_parts))
            continue

        current = candidate

    return current


def _nearest_existing(path: str, mountpoint: str = "") -> tuple[str | None, bool]:
    """Return ``(existing_path, is_exact_target)`` bounded inside ``mountpoint`` when given."""
    current = os.path.normpath(path)
    exact = True
    while True:
        if mountpoint and mountpoint != "/" and current != mountpoint and not current.startswith(mountpoint + "/"):
            return None, False
        try:
            st = os.stat(current)
            if not exact and not stat.S_ISDIR(st.st_mode):
                return None, False
            return current, exact
        except OSError:
            pass
        parent = os.path.dirname(current)
        if parent == current:
            return None, False
        current = parent
        exact = False


def _probe_readonly_access(path: str, mountpoint: str, readonly: bool) -> tuple[bool, int]:
    """Pure read-only writability and available-bytes probe using ``os.access`` and ``os.statvfs``."""
    existing, exact = _nearest_existing(path, mountpoint)
    if existing is None:
        return False, -1

    writable = False
    if not readonly:
        try:
            st = os.stat(existing)
            mode = os.W_OK if (exact and not stat.S_ISDIR(st.st_mode)) else (os.W_OK | os.X_OK)
            writable = os.access(existing, mode)
        except OSError:
            writable = False

    avail_bytes = -1
    try:
        vfs = os.statvfs(existing)
        block = vfs.f_frsize or vfs.f_bsize
        avail_bytes = int(vfs.f_bavail) * int(block)
    except OSError:
        avail_bytes = -1

    return writable, avail_bytes


def _load_darwin_statfs():
    """Load macOS 64-bit ``statfs`` from ``libSystem.B.dylib``, preferring ``statfs$INODE64`` on Intel Macs."""
    lib = ctypes.CDLL(DARWIN_LIBSYSTEM)
    func = getattr(lib, "statfs$INODE64", None)
    if func is None:
        func = lib.statfs
    func.argtypes = [ctypes.c_char_p, ctypes.POINTER(DarwinStatfs)]
    func.restype = ctypes.c_int
    return func


def _inspect_statvfs_fallback(resolved: str) -> FsInfo:
    existing, _ = _nearest_existing(resolved)
    readonly = False
    noexec = False
    avail_bytes = -1
    if existing is not None:
        try:
            vfs = os.statvfs(existing)
            block = vfs.f_frsize or vfs.f_bsize
            avail_bytes = int(vfs.f_bavail) * int(block)
            flags = getattr(vfs, "f_flag", 0)
            st_rdonly = getattr(os, "ST_RDONLY", 0)
            st_noexec = getattr(os, "ST_NOEXEC", 0)
            readonly = bool(st_rdonly and (flags & st_rdonly))
            noexec = bool(st_noexec and (flags & st_noexec))
        except OSError:
            pass
    writable, probed_avail = _probe_readonly_access(resolved, "", readonly)
    if avail_bytes < 0:
        avail_bytes = probed_avail
    return FsInfo(
        path=resolved,
        mountpoint="",
        fstype="",
        tier="local",
        readonly=readonly,
        noexec=noexec,
        volatile=False,
        writable=writable,
        avail_bytes=avail_bytes,
    )


def _inspect_darwin(path: str | os.PathLike[str], probe_network: bool = False) -> FsInfo:
    resolved = os.path.realpath(os.fspath(path))
    existing, _ = _nearest_existing(resolved)
    if existing is None:
        return _inspect_statvfs_fallback(resolved)

    try:
        statfs_fn = _load_darwin_statfs()
        buf = DarwinStatfs()
        rc = statfs_fn(os.fsencode(existing), ctypes.byref(buf))
    except (OSError, AttributeError, TypeError, ValueError) as exc:
        _LOG.warning("macOS statfs failed for %s: %s", existing, exc)
        return _inspect_statvfs_fallback(resolved)

    if rc != 0:
        _LOG.warning("macOS statfs returned %d for %s", rc, existing)
        return _inspect_statvfs_fallback(resolved)

    fstype = buf.f_fstypename.decode("utf-8", "replace").split("\0", 1)[0].lower()
    mountpoint = buf.f_mntonname.decode("utf-8", "replace").split("\0", 1)[0].rstrip("/") or "/"
    flags = int(buf.f_flags)
    readonly = bool(flags & DARWIN_MNT_RDONLY)
    noexec = bool(flags & DARWIN_MNT_NOEXEC)
    mnt_local = bool(flags & DARWIN_MNT_LOCAL)
    tier = classify_tier(fstype, mnt_local=mnt_local)
    avail_bytes = int(buf.f_bavail) * int(buf.f_bsize)

    if tier == "network" and not probe_network:
        writable = not readonly
    else:
        writable, probed_avail = _probe_readonly_access(resolved, mountpoint, readonly)
        if avail_bytes < 0:
            avail_bytes = probed_avail

    return FsInfo(
        path=resolved,
        mountpoint=mountpoint,
        fstype=fstype,
        tier=tier,
        readonly=readonly,
        noexec=noexec,
        volatile=False,
        writable=writable,
        avail_bytes=avail_bytes,
    )


def _inspect_linux(
    path: str | os.PathLike[str],
    mountinfo: str | os.PathLike[str] = MOUNTINFO_PATH,
    probe_network: bool = False,
) -> FsInfo:
    mounts = read_mountinfo(mountinfo)
    if not mounts:
        return _inspect_statvfs_fallback(os.path.abspath(os.fspath(path)))

    resolved = safe_resolve(path, mounts)
    entry = match_mount(resolved, mounts)
    if entry is None:
        return _inspect_statvfs_fallback(resolved)

    opts = entry.options
    readonly = "ro" in opts
    noexec = "noexec" in opts
    volatile = "volatile" in opts
    tier = classify_tier(entry.fstype)

    if tier == "network" and not probe_network:
        writable, avail_bytes = (not readonly), -1
    else:
        writable, avail_bytes = _probe_readonly_access(resolved, entry.mountpoint, readonly)

    return FsInfo(
        path=resolved,
        mountpoint=entry.mountpoint,
        fstype=entry.fstype,
        tier=tier,
        readonly=readonly,
        noexec=noexec,
        volatile=volatile,
        writable=writable,
        avail_bytes=avail_bytes,
    )


def inspect(
    path: str | os.PathLike[str],
    mountinfo: str | os.PathLike[str] | None = None,
    probe_network: bool = False,
) -> FsInfo:
    """Return read-only ``FsInfo`` for ``path`` without writing to disk or reading environment variables."""
    if mountinfo is not None:
        return _inspect_linux(path, mountinfo, probe_network)
    if sys.platform == "darwin":
        return _inspect_darwin(path, probe_network)
    if sys.platform.startswith("linux"):
        return _inspect_linux(path, MOUNTINFO_PATH, probe_network)
    return _inspect_statvfs_fallback(os.path.abspath(os.fspath(path)))


def is_network(path: str | os.PathLike[str], mountinfo: str | os.PathLike[str] | None = None) -> bool:
    """Whether ``path`` lives on a network filesystem."""
    return inspect(path, mountinfo).tier == "network"


def is_local(path: str | os.PathLike[str], mountinfo: str | os.PathLike[str] | None = None) -> bool:
    """Whether ``path`` lives on a local (non-network, non-memory) filesystem."""
    return inspect(path, mountinfo).tier == "local"
