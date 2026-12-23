"""Host-local directory resolver for logs, rebuildable caches, temp files and network-backed state databases.

Builds on ``covey.state.fs`` and ``covey.core.private_home`` with zero feature-switch environment variables:
strips sandboxed ``HOME`` values, ignores task-shell ``XDG_*`` overrides, skips network/readonly/memory mounts
(falling back to ``/var/tmp`` before ``/tmp``), and supports both pure read-only queries (default ``probe_write=False``,
also exposed via ``python3 -m covey.core.local_paths``) and write-side validation (``probe_write=True`` with
``O_NOFOLLOW`` + owner/0700 checks plus an ``O_CREAT | O_EXCL`` probe write). Standard library only.
"""
from __future__ import annotations

import argparse
from collections.abc import Iterable, Mapping, Sequence
import contextlib
from dataclasses import dataclass
import hashlib
import logging
import os
from pathlib import Path
import pwd
import shutil
import stat
import sys
import threading
import time

from covey.core import env as cenv
from covey.core import private_home
from covey.state import fs, place

_LOG = logging.getLogger(__name__)

MIN_FALLBACK_BYTES = 1 << 30  # 1 GiB preferred floor for /var/tmp fallback.
WARN_TMPFS_FALLBACK = "local_fallback_tmpfs"
# Keep plugin TMPDIR short enough for AF_UNIX sockets (e.g. Chromium's
# ``/org.chromium.Chromium.XXXXXX/SingletonSocket``, +45..46 bytes) under Linux's 108-byte and macOS's 104-byte limits.
PLUGIN_TMP_MAX_BYTES = 58
_TASK_XDG_LEAVES = frozenset({"cache", "tmp", "state"})
_DIR_OPEN_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


@dataclass(frozen=True)
class LocalRoots:
    """Resolved host-local roots for Covey state, logs and caches."""

    state_root: Path
    db_root: Path
    logs_root: Path
    cache_root: Path
    warnings: tuple[str, ...]
    state_fs: fs.FsInfo
    logs_fs: fs.FsInfo
    cache_fs: fs.FsInfo


@dataclass(frozen=True)
class _Candidate:
    path: Path
    allow_unsticky_parent: bool = False
    min_bytes: int = 0
    allow_memory: bool = False
    warning: str = ""


def safe_resolve_path(path: Path | str, mountinfo: str | os.PathLike[str] | None = None) -> str:
    """Normalize ``path`` without issuing metadata syscalls onto a hung network mount."""
    expanded = os.path.expanduser(os.fspath(path))
    if mountinfo is not None:
        return fs.safe_resolve(expanded, fs.read_mountinfo(mountinfo))
    if sys.platform.startswith("linux"):
        return fs.safe_resolve(expanded, fs.read_mountinfo(fs.MOUNTINFO_PATH))
    return str(Path(expanded).resolve())


def service_key(state_dir: Path | str, mountinfo: str | os.PathLike[str] | None = None) -> str:
    """Stable 24-hex identifier for a state directory, hash-compatible with ``core/process.py`` and ``state/place.py``.

    On Linux, resolves symlinks via ``fs.safe_resolve`` so a hung hard-NFS mount cannot block key derivation while
    remaining byte-identical to ``Path.resolve()`` for local paths and canonical network paths.
    """
    return hashlib.sha256(safe_resolve_path(state_dir, mountinfo=mountinfo).encode()).hexdigest()[:24]  # taste: ignore[TASTE017]


def data_key(data_home: Path | str, mountinfo: str | os.PathLike[str] | None = None) -> str:
    """Stable 16-hex identifier for a data home so sibling deployments never collide on local disk."""
    return hashlib.sha256(safe_resolve_path(data_home, mountinfo=mountinfo).encode()).hexdigest()[:16]


def _safe_name(value: str, label: str) -> str:
    if not value or "/" in value or "\\" in value or "\0" in value or value in {".", ".."} or Path(value).name != value:
        raise ValueError(f"{label} must be a single directory name: {value!r}")
    return value


def is_polluted_xdg(raw: str | None, environ: Mapping[str, str] | None = None) -> bool:
    """Whether an ``XDG_*_HOME`` value is unusable or injected by an ephemeral sandbox / task-run shell."""
    if not raw or not str(raw).strip():
        return True
    text = str(raw).strip()
    if "\0" in text or not os.path.isabs(text):
        return True
    if private_home.is_sandbox_home(text):
        return True
    norm_text = os.path.normpath(text)
    task_dir = cenv.get("COVEY_TASK_DIR", "", environ).strip()
    if task_dir and os.path.isabs(task_dir):
        norm_task = os.path.normpath(task_dir)
        if norm_text == norm_task or norm_text.startswith(norm_task.rstrip("/") + "/"):
            return True
    parts = Path(norm_text).parts
    for idx in range(len(parts) - 2):
        if parts[idx] == "runs" and parts[idx + 1] and parts[idx + 2] in _TASK_XDG_LEAVES:
            return True
    return False


def _passwd_home() -> Path | None:
    try:
        pw_dir = pwd.getpwuid(os.getuid()).pw_dir
    except (KeyError, OSError):
        return None
    return Path(pw_dir) if pw_dir else None


def real_home(
    environ: Mapping[str, str] | None = None,
    mountinfo: str | os.PathLike[str] | None = None,
) -> Path | None:
    """User's persistent local writable home directory, or ``None`` when neither ``$HOME`` nor ``pw_dir`` qualifies.

    First strips local or network sandbox ``HOME`` values via ``private_home.real_home``, then checks filesystem
    tier and falls back to ``pwd.getpwuid(uid).pw_dir`` when ``$HOME`` lives on a network, memory or read-only
    mount. Returns ``None`` when both candidates are unavailable so callers never mistakenly write to network storage.
    """
    env = os.environ if environ is None else environ
    raw_home = env.get("HOME", "")
    candidates: list[Path] = []
    try:
        candidates.append(private_home.real_home(raw_home))
    except RuntimeError:
        pass
    pw_home = _passwd_home()
    if pw_home is not None and pw_home not in candidates:
        candidates.append(pw_home)

    for candidate in candidates:
        info = fs.inspect(candidate, mountinfo=mountinfo)
        if info.tier == "local" and info.writable and not info.readonly:
            return Path(info.path)
    return None


def _check_parent_safety(parent: Path, allow_unsticky_parent: bool) -> bool:
    """Check whether ``parent`` is shared-writable and reject unsafe unsticky parents unless allowed."""
    euid = os.geteuid()
    st = os.stat(parent)
    if not stat.S_ISDIR(st.st_mode):
        raise NotADirectoryError(str(parent))
    shared_writable = bool(st.st_mode & 0o022)
    if not allow_unsticky_parent:
        if st.st_uid not in (0, euid):
            raise ValueError(f"unsafe parent owner for {parent}")
        if shared_writable and not (st.st_mode & stat.S_ISVTX):
            raise ValueError(f"unsafe world/group-writable parent without sticky bit: {parent}")
    return shared_writable or st.st_uid != euid


def _probe_dir_write(dir_fd: int) -> None:
    """Verify real writability inside an already-validated ``dir_fd`` with ``O_CREAT | O_EXCL | O_NOFOLLOW``."""
    name = f".covey-probe-{os.getpid()}-{threading.get_ident()}-{os.urandom(4).hex()}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
    probe_fd = os.open(name, flags, 0o600, dir_fd=dir_fd)
    try:
        try:
            os.write(probe_fd, b"ok")
        finally:
            closing, probe_fd = probe_fd, -1
            os.close(closing)
    finally:
        with contextlib.suppress(OSError):
            os.unlink(name, dir_fd=dir_fd)


def ensure_private_dir(
    path: Path | str,
    allow_unsticky_parent: bool = False,
    probe_write: bool = True,
) -> Path:
    """Create (if missing) and validate an owner-only ``0700`` non-symlink directory, with optional probe write.

    Walks from the nearest existing safe ancestor step-by-step using ``os.mkdir(..., 0o700)`` and ``O_NOFOLLOW``
    validation at every level so intermediate ancestors under shared parents (such as ``/var/tmp`` or ``/tmp``)
    are never created with ``0o755`` under ``umask 0022``.
    """
    target = Path(path)
    if not target.is_absolute() or ".." in target.parts or len(target.parts) < 2:
        raise ValueError(f"private directory must be an absolute normalized path: {target}")

    ancestor = target.parent if target.exists() or target.is_symlink() else target
    while not ancestor.exists() and ancestor.parent != ancestor:
        ancestor = ancestor.parent
    shared_parent = _check_parent_safety(ancestor, allow_unsticky_parent)
    rel_parts = target.relative_to(ancestor).parts
    if not rel_parts:
        raise ValueError(f"private directory must not be root: {target}")

    euid = os.geteuid()
    step = ancestor
    for idx, part in enumerate(rel_parts):
        step = step / part
        step_shared = shared_parent if idx == 0 else False
        with contextlib.suppress(FileExistsError):
            os.mkdir(step, 0o700)
        dir_fd = os.open(step, _DIR_OPEN_FLAGS)
        try:
            st = os.fstat(dir_fd)
            if not stat.S_ISDIR(st.st_mode) or st.st_uid != euid:
                raise ValueError(f"{step} must be a directory owned by uid {euid}")
            mode = stat.S_IMODE(st.st_mode)
            if mode != 0o700:
                if step_shared or (idx == 0 and allow_unsticky_parent and shared_parent):
                    raise ValueError(f"{step} must have mode 0700 under shared parent (got {oct(mode)})")
                os.fchmod(dir_fd, 0o700)
                if stat.S_IMODE(os.fstat(dir_fd).st_mode) != 0o700:
                    raise ValueError(f"could not tighten {step} to mode 0700")
            if probe_write and idx == len(rel_parts) - 1:
                _probe_dir_write(dir_fd)
        finally:
            with contextlib.suppress(OSError):
                os.close(dir_fd)
    return target


def prepare_local_dir(path: Path | str, probe_write: bool = False) -> Path:
    """Create and verify a host-local ``0700`` directory step-by-step without ``0o755`` parent poisoning."""
    target = Path(path)
    if not target.is_absolute():
        target = target.resolve()
    return ensure_private_dir(target, allow_unsticky_parent=True, probe_write=probe_write)


def prepare_plugin_tmp_dir(path: Path | str, probe_write: bool = False) -> Path:
    """Create and verify a plugin short ``TMPDIR`` (``0700``, owner match and ``O_NOFOLLOW`` on parent bucket and leaf)."""
    target = Path(os.path.abspath(os.fspath(path)))
    parent = target.parent
    if parent != target and (parent.name.startswith("covey-t-u") or parent.name == "t"):
        allow_unsticky = parent.parent not in (Path("/var/tmp"), Path("/private/var/tmp"))
        ensure_private_dir(parent, allow_unsticky_parent=allow_unsticky, probe_write=False)
    return ensure_private_dir(target, allow_unsticky_parent=True, probe_write=probe_write)


def _darwin_user_cache_dir() -> Path | None:
    try:
        value = os.confstr("CS_DARWIN_USER_CACHE_DIR")
    except (AttributeError, OSError, ValueError):
        return None
    if not value or not os.path.isabs(value):
        return None
    return Path(value) / "covey"


def _linux_candidates(kind: str, env: Mapping[str, str], home: Path | None, uid: int) -> list[_Candidate]:
    xdg_key = "XDG_STATE_HOME" if kind == "state" else "XDG_CACHE_HOME"
    home_sub = Path(".local") / "state" / "covey" if kind == "state" else Path(".cache") / "covey"
    var_tmp = Path(f"/var/tmp/covey-{kind}-u{uid}")
    plain_tmp = Path(f"/tmp/covey-{kind}-u{uid}")
    items: list[_Candidate] = []
    raw_xdg = env.get(xdg_key)
    if not is_polluted_xdg(raw_xdg, env):
        items.append(_Candidate(Path(str(raw_xdg).strip()) / "covey"))
    if home is not None:
        items.append(_Candidate(home / home_sub))
    items.extend([
        _Candidate(var_tmp, min_bytes=MIN_FALLBACK_BYTES),
        _Candidate(plain_tmp, allow_unsticky_parent=True),
        _Candidate(var_tmp, min_bytes=0),
        _Candidate(plain_tmp, allow_unsticky_parent=True, allow_memory=True, warning=WARN_TMPFS_FALLBACK),
    ])
    return items


def _darwin_candidates(kind: str, home: Path | None, uid: int) -> list[_Candidate]:
    items: list[_Candidate] = []
    if home is not None:
        if kind == "state":
            items.append(_Candidate(home / "Library" / "Application Support" / "Covey"))
        elif kind == "logs":
            items.append(_Candidate(home / "Library" / "Logs" / "Covey"))
        else:
            items.append(_Candidate(home / "Library" / "Caches" / "Covey"))
    if kind == "cache":
        user_cache = _darwin_user_cache_dir()
        if user_cache is not None:
            items.append(_Candidate(user_cache))
    var_tmp = Path(f"/private/var/tmp/covey-{kind}-u{uid}")
    plain_tmp = Path(f"/tmp/covey-{kind}-u{uid}")
    items.extend([
        _Candidate(var_tmp, min_bytes=MIN_FALLBACK_BYTES),
        _Candidate(var_tmp, min_bytes=0),
        _Candidate(plain_tmp, allow_unsticky_parent=True, allow_memory=True, warning=WARN_TMPFS_FALLBACK),
    ])
    return items


def _select_candidate(
    candidates: list[_Candidate],
    mountinfo: str | os.PathLike[str] | None,
    probe_write: bool,
    require_exec: bool,
) -> tuple[Path, fs.FsInfo, str]:
    errors: list[str] = []
    for candidate in candidates:
        info = fs.inspect(candidate.path, mountinfo=mountinfo)
        if info.readonly or not info.writable:
            errors.append(f"{candidate.path}: readonly/unwritable")
            continue
        if require_exec and info.noexec:
            errors.append(f"{candidate.path}: noexec")
            continue
        if info.tier == "network":
            errors.append(f"{candidate.path}: network({info.fstype})")
            continue
        if info.tier == "memory" and not candidate.allow_memory:
            errors.append(f"{candidate.path}: memory({info.fstype})")
            continue
        if candidate.min_bytes > 0 and 0 <= info.avail_bytes < candidate.min_bytes:
            errors.append(f"{candidate.path}: low-space({info.avail_bytes})")
            continue
        if probe_write:
            try:
                ensure_private_dir(
                    candidate.path,
                    allow_unsticky_parent=candidate.allow_unsticky_parent,
                    probe_write=True,
                )
            except (OSError, ValueError) as exc:
                _LOG.warning("local candidate %s failed validation: %s", candidate.path, exc)
                errors.append(f"{candidate.path}: {exc}")
                continue
        warning = candidate.warning if info.tier == "memory" else ""
        return candidate.path, info, warning
    raise OSError("no writable local directory available: " + "; ".join(errors))


def resolve_local_roots(
    environ: Mapping[str, str] | None = None,
    mountinfo: str | os.PathLike[str] | None = None,
    platform: str | None = None,
    probe_write: bool = False,
    require_exec: bool = False,
) -> LocalRoots:
    """Resolve host-local state, database, log and cache roots for Linux or macOS.

    Defaults to ``probe_write=False`` (pure read-only selection without creating directories or probe files);
    writers that need verified 0700 directories on disk should pass ``probe_write=True``.
    """
    env = os.environ if environ is None else environ
    plat = sys.platform if platform is None else platform
    uid = os.getuid()
    home = real_home(env, mountinfo=mountinfo)
    warnings: list[str] = []

    if plat == "darwin":
        state_root, state_fs, warn_s = _select_candidate(
            _darwin_candidates("state", home, uid), mountinfo, probe_write, False
        )
        logs_root, logs_fs, warn_l = _select_candidate(
            _darwin_candidates("logs", home, uid), mountinfo, probe_write, False
        )
        cache_root, cache_fs, warn_c = _select_candidate(
            _darwin_candidates("cache", home, uid), mountinfo, probe_write, require_exec
        )
        db_root = state_root / "state"
        for item in (warn_s, warn_l, warn_c):
            if item and item not in warnings:
                warnings.append(item)
    else:
        state_root, state_fs, warn_s = _select_candidate(
            _linux_candidates("state", env, home, uid), mountinfo, probe_write, False
        )
        cache_root, cache_fs, warn_c = _select_candidate(
            _linux_candidates("cache", env, home, uid), mountinfo, probe_write, require_exec
        )
        db_root = state_root / "state"
        logs_root = state_root / "logs"
        logs_fs = state_fs
        for item in (warn_s, warn_c):
            if item and item not in warnings:
                warnings.append(item)

    return LocalRoots(
        state_root=state_root,
        db_root=db_root,
        logs_root=logs_root,
        cache_root=cache_root,
        warnings=tuple(warnings),
        state_fs=state_fs,
        logs_fs=logs_fs,
        cache_fs=cache_fs,
    )


def state_db_dir(
    state_dir: Path | str,
    roots: LocalRoots | None = None,
    mountinfo: str | os.PathLike[str] | None = None,
    probe_write: bool = False,
) -> Path:
    """SQLite state database directory: in-place ``<state>/state`` on local disks, local ``db_root/<key>`` on network disks."""
    info = fs.inspect(state_dir, mountinfo=mountinfo)
    if info.tier == "local":
        return Path(state_dir) / place.FOLDER
    resolved = roots or resolve_local_roots(mountinfo=mountinfo, probe_write=probe_write)
    return resolved.db_root / service_key(state_dir, mountinfo=mountinfo)


def bridge_logs_dir(
    state_dir: Path | str,
    roots: LocalRoots | None = None,
    probe_write: bool = False,
    environ: Mapping[str, str] | None = None,
) -> Path:
    """Host-local log directory for a Bridge instance."""
    resolved = roots or resolve_local_roots(environ=environ, probe_write=probe_write)
    return resolved.logs_root / service_key(state_dir)


def bridge_log(
    state_dir: Path | str,
    roots: LocalRoots | None = None,
    probe_write: bool = False,
    environ: Mapping[str, str] | None = None,
) -> Path:
    """Host-local path for ``bridge.log``."""
    return bridge_logs_dir(state_dir, roots, probe_write=probe_write, environ=environ) / "bridge.log"


def state_log(
    state_dir: Path | str,
    roots: LocalRoots | None = None,
    probe_write: bool = False,
    environ: Mapping[str, str] | None = None,
) -> Path:
    """Host-local path for ``state.log``."""
    return bridge_logs_dir(state_dir, roots, probe_write=probe_write, environ=environ) / place.LOG


def service_logs_dir(
    data_home: Path | str,
    roots: LocalRoots | None = None,
    probe_write: bool = False,
    environ: Mapping[str, str] | None = None,
) -> Path:
    """Host-local log directory for Manager, boot watchdog and memory watchdog."""
    resolved = roots or resolve_local_roots(environ=environ, probe_write=probe_write)
    return resolved.logs_root / f"service-{data_key(data_home)}"


def manager_log(
    data_home: Path | str,
    roots: LocalRoots | None = None,
    probe_write: bool = False,
    environ: Mapping[str, str] | None = None,
) -> Path:
    """Host-local path for ``manager.log``."""
    return service_logs_dir(data_home, roots, probe_write=probe_write, environ=environ) / "manager.log"


def plugin_logs_root(
    data_home: Path | str,
    roots: LocalRoots | None = None,
    probe_write: bool = False,
) -> Path:
    """Host-local parent log directory for v1 plugins belonging to ``data_home``."""
    resolved = roots or resolve_local_roots(probe_write=probe_write)
    return resolved.logs_root / f"plugins-{data_key(data_home)}"


def plugin_log_file(
    data_home: Path | str,
    plugin_id: str,
    roots: LocalRoots | None = None,
    probe_write: bool = False,
) -> Path:
    """Host-local primary log file ``<plugin_id>.log`` for a single v1 plugin."""
    return plugin_logs_root(data_home, roots, probe_write=probe_write) / f"{_safe_name(plugin_id, 'plugin_id')}.log"


def plugin_log_dir(
    data_home: Path | str,
    plugin_id: str,
    roots: LocalRoots | None = None,
    probe_write: bool = False,
) -> Path:
    """Host-local auxiliary log directory for a single v1 plugin."""
    return plugin_logs_root(data_home, roots, probe_write=probe_write) / _safe_name(plugin_id, "plugin_id")


def plugin_cache_dir(
    data_home: Path | str,
    plugin_id: str,
    roots: LocalRoots | None = None,
    probe_write: bool = False,
) -> Path:
    """Host-local rebuildable cache directory for a single v1 plugin."""
    resolved = roots or resolve_local_roots(probe_write=probe_write)
    return resolved.cache_root / f"plugins-{data_key(data_home)}" / _safe_name(plugin_id, "plugin_id")


def _short_tmp_candidates(plat: str, uid: int) -> list[_Candidate]:
    if plat == "darwin":
        var_tmp = Path(f"/private/var/tmp/covey-t-u{uid}")
        plain_tmp = Path(f"/tmp/covey-t-u{uid}")
        return [
            _Candidate(var_tmp, min_bytes=MIN_FALLBACK_BYTES),
            _Candidate(var_tmp, min_bytes=0),
            _Candidate(plain_tmp, allow_unsticky_parent=True, allow_memory=True, warning=WARN_TMPFS_FALLBACK),
        ]
    var_tmp = Path(f"/var/tmp/covey-t-u{uid}")
    plain_tmp = Path(f"/tmp/covey-t-u{uid}")
    return [
        _Candidate(var_tmp, min_bytes=MIN_FALLBACK_BYTES),
        _Candidate(plain_tmp, allow_unsticky_parent=True),
        _Candidate(var_tmp, min_bytes=0),
        _Candidate(plain_tmp, allow_unsticky_parent=True, allow_memory=True, warning=WARN_TMPFS_FALLBACK),
    ]


def plugin_tmp_dir(
    data_home: Path | str,
    plugin_id: str,
    roots: LocalRoots | None = None,
    probe_write: bool = False,
    environ: Mapping[str, str] | None = None,
    mountinfo: str | os.PathLike[str] | None = None,
    platform: str | None = None,
) -> Path:
    """Short host-local temporary directory for a single v1 plugin, sized for ``AF_UNIX`` sockets.

    Uses ``<cache_root>/t/<8-hex>`` isolated by ``(data_home, plugin_id)`` when its encoded byte length stays within
    ``PLUGIN_TMP_MAX_BYTES`` (58 bytes); otherwise falls back safely to ``/var/tmp/covey-t-u<uid>/<8-hex>`` (or
    ``/tmp/covey-t-u<uid>/<8-hex>``) while preserving ``0700``, owner and ``O_NOFOLLOW`` checks.
    """
    safe_id = _safe_name(plugin_id, "plugin_id")
    tag = hashlib.sha256(f"{safe_resolve_path(data_home, mountinfo=mountinfo)}\0{safe_id}".encode("utf-8")).hexdigest()[:8]
    plat = sys.platform if platform is None else platform
    resolved = roots or resolve_local_roots(environ=environ, mountinfo=mountinfo, platform=plat, probe_write=probe_write)
    primary = resolved.cache_root / "t" / tag
    if len(os.fsencode(str(primary))) <= PLUGIN_TMP_MAX_BYTES:
        return primary
    base, _, _ = _select_candidate(
        _short_tmp_candidates(plat, os.getuid()),
        mountinfo,
        probe_write=probe_write,
        require_exec=False,
    )
    return base / tag


def core_cache_dir(
    data_home: Path | str,
    name: str,
    roots: LocalRoots | None = None,
    probe_write: bool = False,
    environ: Mapping[str, str] | None = None,
) -> Path:
    """Host-local rebuildable cache directory for a core subsystem (such as ``turn-index`` or ``launch-models``)."""
    resolved = roots or resolve_local_roots(environ=environ, probe_write=probe_write)
    return resolved.cache_root / f"core-{data_key(data_home)}" / _safe_name(name, "cache name")


def browser_runtime_root(
    data_home: Path | str,
    roots: LocalRoots | None = None,
    probe_write: bool = False,
) -> Path:
    """Short host-local runtime directory shared by the persistent browser service and browser skill CLI."""
    resolved = roots or resolve_local_roots(probe_write=probe_write)
    return resolved.cache_root / f"browser-{data_key(data_home)}"


def _explicit_tmpdir(
    environ: Mapping[str, str] | None = None,
    mountinfo: str | os.PathLike[str] | None = None,
) -> Path | None:
    override = cenv.get("COVEY_TMPDIR", "", environ).strip()
    if not override or "\0" in override:
        return None
    try:
        return Path(safe_resolve_path(override, mountinfo=mountinfo))
    except (OSError, RuntimeError) as exc:
        _LOG.warning("ignoring unresolvable COVEY_TMPDIR %r: %s", override, exc)
        return None


def runtime_tmp(
    state_dir: Path | str,
    environ: Mapping[str, str] | None = None,
    roots: LocalRoots | None = None,
    probe_write: bool = False,
) -> Path:
    """Runtime ``TMPDIR``: explicit ``COVEY_TMPDIR`` when configured, else host-local ``<cache_root>/tmp/<key>``."""
    override = _explicit_tmpdir(environ)
    if override is not None:
        return override
    resolved = roots or resolve_local_roots(environ=environ, probe_write=probe_write)
    return resolved.cache_root / "tmp" / service_key(state_dir)


def deploy_tmp(
    data_home: Path | str,
    stamp: str = "",
    environ: Mapping[str, str] | None = None,
    roots: LocalRoots | None = None,
    probe_write: bool = False,
) -> Path:
    """Deployment ``TMPDIR`` on an executable host-local disk (honors explicit ``COVEY_TMPDIR``)."""
    override = _explicit_tmpdir(environ)
    if override is not None:
        return override / _safe_name(stamp, "stamp") if stamp else override
    if roots is not None and not roots.cache_fs.noexec:
        base = roots.cache_root / "deploy-tmp" / data_key(data_home)
    else:
        resolved = resolve_local_roots(environ=environ, probe_write=probe_write, require_exec=True)
        base = resolved.cache_root / "deploy-tmp" / data_key(data_home)
    return base / _safe_name(stamp, "stamp") if stamp else base


def resolve_existing_log(new_path: Path | str, legacy_path: Path | str) -> Path:
    """Prefer ``new_path`` when it exists, fall back read-only to ``legacy_path`` during upgrades, else ``new_path``."""
    primary = Path(new_path)
    if primary.exists():
        return primary
    legacy = Path(legacy_path)
    if legacy.exists():
        return legacy
    return primary


def data_home_for_service_root(root: Path | str) -> Path:
    """Derive the data home for a Manager service root (``<data>/bridge-services`` -> ``<data>``, else ``root``)."""
    path = Path(root)
    return path.parent if path.name == "bridge-services" else path


@contextlib.contextmanager
def prepared_deploy_tmpdir(
    data_home: Path | str,
    stamp: str = "",
    fallback: Path | str | None = None,
    environ: Mapping[str, str] | None = None,
    cleanup_fallback: bool = False,
):
    """Prepare an executable host-local deployment ``TMPDIR`` with ``0700`` validation, safe fallback and exit cleanup."""
    env = os.environ if environ is None else environ
    explicit = _explicit_tmpdir(env) is not None
    fallback_path = Path(fallback) if fallback is not None else Path(data_home) / "tmp"
    managed_key = ""
    if not explicit:
        with contextlib.suppress(OSError, ValueError):
            managed_key = data_key(data_home)

    chosen = fallback_path
    created_here = False
    try:
        candidate = deploy_tmp(data_home, stamp=stamp, environ=env, probe_write=False)
        existed = candidate.exists()
        prepare_local_dir(candidate, probe_write=False)
        chosen = candidate
        created_here = not existed
    except (OSError, ValueError) as exc:
        _LOG.warning("host-local deploy TMPDIR unavailable, falling back to %s: %s", fallback_path, exc)
        fb_existed = fallback_path.exists()
        fallback_path.mkdir(parents=True, exist_ok=True, mode=0o700)
        chosen = fallback_path
        created_here = not fb_existed
    try:
        yield chosen
    finally:
        if created_here and (chosen != fallback_path or cleanup_fallback):
            shutil.rmtree(chosen, ignore_errors=True)
            if (
                not explicit
                and chosen != fallback_path
                and managed_key
                and chosen.parent.name == managed_key
                and chosen.parent.parent.name == "deploy-tmp"
            ):
                with contextlib.suppress(OSError):
                    chosen.parent.rmdir()


def state_cache_dir(
    state_dir: Path | str,
    name: str,
    roots: LocalRoots | None = None,
    probe_write: bool = False,
    environ: Mapping[str, str] | None = None,
) -> Path:
    """Host-local rebuildable cache directory scoped to one ``state_dir`` so sibling instances never collide."""
    return core_cache_dir(state_dir, name, roots=roots, probe_write=probe_write, environ=environ)


def state_cache_file(
    state_dir: Path | str,
    name: str,
    filename: str,
    for_write: bool = False,
    legacy_path: Path | str | None = None,
    roots: LocalRoots | None = None,
    probe_write: bool = False,
    environ: Mapping[str, str] | None = None,
) -> Path:
    """Host-local cache file for ``state_dir``; writers always use local disk, readers fall back read-only to legacy."""
    primary = state_cache_dir(state_dir, name, roots=roots, probe_write=probe_write, environ=environ) / _safe_name(
        filename, "cache filename"
    )
    if for_write:
        return primary
    legacy = Path(legacy_path) if legacy_path is not None else Path(state_dir) / name / filename
    return resolve_existing_log(primary, legacy)


def dedup_existing_paths(candidates: Iterable[Path | str]) -> list[Path]:
    """Return existing paths in order, deduplicated by ``(st_dev, st_ino)`` so compat symlinks are never double-counted."""
    seen: set[tuple[int, int]] = set()
    unique: list[Path] = []
    for raw in candidates:
        path = Path(raw)
        try:
            st = path.stat()
        except OSError:
            continue
        identity = (st.st_dev, st.st_ino)
        if identity in seen:
            continue
        seen.add(identity)
        unique.append(path)
    return unique


def ensure_bridge_log_symlink(state_dir: Path | str, local_log: Path | str) -> bool:
    """Best-effort compat symlink ``<state>/bridge.log -> <local_log>`` for older deploy scripts; never blocks startup."""
    legacy = Path(state_dir) / "bridge.log"
    target = Path(local_log)
    if legacy == target:
        return True
    try:
        if legacy.exists() and target.exists():
            with contextlib.suppress(OSError):
                if os.path.samefile(legacy, target) and not legacy.is_symlink():
                    return True
        if legacy.is_symlink():
            if os.readlink(legacy) == str(target):
                return True
            legacy.unlink()
        elif legacy.is_dir():
            _LOG.warning("refusing to replace directory at %s with compat bridge.log symlink", legacy)
            return False
        elif legacy.exists():
            backup = Path(state_dir) / "bridge.log.pre-m1"
            if backup.exists() or backup.is_symlink():
                stamp = int(time.time())
                backup = Path(state_dir) / f"bridge.log.pre-m1.{stamp}"
                seq = 1
                while backup.exists() or backup.is_symlink():
                    backup = Path(state_dir) / f"bridge.log.pre-m1.{stamp}-{seq}"
                    seq += 1
            os.replace(legacy, backup)
        os.symlink(str(target), legacy)
        return True
    except OSError as exc:
        _LOG.debug("could not maintain compat bridge.log symlink %s -> %s: %s", legacy, target, exc)
        return False


def main(argv: Sequence[str] | None = None) -> int:
    """Read-only CLI entrypoint for shell scripts and standalone skill CLIs."""
    parser = argparse.ArgumentParser(
        prog="python3 -m covey.core.local_paths",
        description="Read-only host-local path resolver (never creates directories or writes probe files).",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("bridge-log", help="Host-local path for bridge.log").add_argument("state_dir")
    sub.add_parser("state-log", help="Host-local path for state.log").add_argument("state_dir")
    sub.add_parser("manager-log", help="Host-local path for manager.log").add_argument("data_home")
    deploy_parser = sub.add_parser("deploy-tmp", help="Host-local executable deployment TMPDIR")
    deploy_parser.add_argument("data_home")
    deploy_parser.add_argument("stamp", nargs="?", default="")
    sub.add_parser("browser-runtime", help="Shared host-local browser runtime root").add_argument("data_home")

    args = parser.parse_args(argv)
    try:
        if args.command == "bridge-log":
            result = bridge_log(args.state_dir, probe_write=False)
        elif args.command == "state-log":
            result = state_log(args.state_dir, probe_write=False)
        elif args.command == "manager-log":
            result = manager_log(args.data_home, probe_write=False)
        elif args.command == "deploy-tmp":
            result = deploy_tmp(args.data_home, args.stamp, probe_write=False)
        else:
            result = browser_runtime_root(args.data_home, probe_write=False)
    except ValueError as exc:
        print(f"local_paths: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"local_paths: {exc}", file=sys.stderr)
        return 1
    print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
