"""Host-local directory resolver for logs, rebuildable caches, temp files and network-backed state databases.

Builds on ``covey.state.fs`` and ``covey.core.private_home`` with zero feature-switch environment variables:
strips sandboxed ``HOME`` values, ignores task-shell ``XDG_*`` overrides, skips network/readonly/memory mounts
(falling back to ``/var/tmp`` before ``/tmp``), and validates chosen local candidates with ``O_NOFOLLOW`` +
owner/0700 checks plus an ``O_CREAT | O_EXCL`` probe write. Standard library only.
"""
from __future__ import annotations

from collections.abc import Mapping
import contextlib
from dataclasses import dataclass
import hashlib
import logging
import os
from pathlib import Path
import pwd
import stat
import sys
import threading

from covey.core import env as cenv
from covey.core import private_home
from covey.state import fs, place

_LOG = logging.getLogger(__name__)

MIN_FALLBACK_BYTES = 1 << 30  # 1 GiB preferred floor for /var/tmp fallback.
WARN_TMPFS_FALLBACK = "local_fallback_tmpfs"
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


def service_key(state_dir: Path | str) -> str:
    """Stable 24-hex identifier for a state directory, matching ``covey.state.place.service_key``."""
    return place.service_key(state_dir)


def data_key(data_home: Path | str) -> str:
    """Stable 16-hex identifier for a data home so sibling deployments never collide on local disk."""
    return hashlib.sha256(str(Path(data_home).expanduser().resolve()).encode()).hexdigest()[:16]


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
    """User's persistent local home directory.

    First strips local or network sandbox ``HOME`` values via ``private_home.real_home``, then checks filesystem
    tier and falls back to ``pwd.getpwuid(uid).pw_dir`` when ``$HOME`` lives on a network or read-only mount.
    """
    env = os.environ if environ is None else environ
    raw_home = env.get("HOME", "")
    candidate: Path | None = None
    try:
        candidate = private_home.real_home(raw_home)
    except RuntimeError:
        candidate = _passwd_home()

    if candidate is not None:
        info = fs.inspect(candidate, mountinfo=mountinfo)
        if info.tier == "local" and info.writable and not info.readonly:
            return Path(info.path)

    pw_home = _passwd_home()
    if pw_home is not None and (candidate is None or pw_home != candidate):
        pw_info = fs.inspect(pw_home, mountinfo=mountinfo)
        if pw_info.tier == "local" and pw_info.writable and not pw_info.readonly:
            return Path(pw_info.path)
        return pw_home
    return candidate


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

    For shared temporary parents without a sticky bit (such as ``/tmp`` on some Linux containers), pass
    ``allow_unsticky_parent=True``: the target itself is still opened with ``O_NOFOLLOW`` and required to be an
    existing or newly created ``0700`` directory owned by the effective uid.
    """
    target = Path(path)
    if not target.is_absolute() or ".." in target.parts or len(target.parts) < 2:
        raise ValueError(f"private directory must be an absolute normalized path: {target}")

    parent = target.parent
    if not parent.exists():
        # Verify the nearest existing ancestor before creating missing home subdirectories.
        ancestor = parent
        while not ancestor.exists() and ancestor.parent != ancestor:
            ancestor = ancestor.parent
        _check_parent_safety(ancestor, allow_unsticky_parent)
        parent.mkdir(parents=True, exist_ok=True, mode=0o700)

    shared_parent = _check_parent_safety(parent, allow_unsticky_parent)
    with contextlib.suppress(FileExistsError):
        os.mkdir(target, 0o700)

    dir_fd = os.open(target, _DIR_OPEN_FLAGS)
    try:
        st = os.fstat(dir_fd)
        euid = os.geteuid()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != euid:
            raise ValueError(f"{target} must be a directory owned by uid {euid}")
        mode = stat.S_IMODE(st.st_mode)
        if mode != 0o700:
            if shared_parent or allow_unsticky_parent:
                raise ValueError(f"{target} must have mode 0700 under shared parent (got {oct(mode)})")
            os.fchmod(dir_fd, 0o700)
            if stat.S_IMODE(os.fstat(dir_fd).st_mode) != 0o700:
                raise ValueError(f"could not tighten {target} to mode 0700")
        if probe_write:
            _probe_dir_write(dir_fd)
    finally:
        os.close(dir_fd)
    return target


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
    probe_write: bool = True,
    require_exec: bool = False,
) -> LocalRoots:
    """Resolve host-local state, database, log and cache roots for Linux or macOS."""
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
) -> Path:
    """SQLite state database directory: in-place ``<state>/state`` on local disks, local ``db_root/<key>`` on network disks."""
    info = fs.inspect(state_dir, mountinfo=mountinfo)
    if info.tier == "local":
        return Path(state_dir) / place.FOLDER
    resolved = roots or resolve_local_roots(mountinfo=mountinfo)
    return resolved.db_root / service_key(state_dir)


def bridge_logs_dir(state_dir: Path | str, roots: LocalRoots | None = None) -> Path:
    """Host-local log directory for a Bridge instance."""
    resolved = roots or resolve_local_roots()
    return resolved.logs_root / service_key(state_dir)


def bridge_log(state_dir: Path | str, roots: LocalRoots | None = None) -> Path:
    """Host-local path for ``bridge.log``."""
    return bridge_logs_dir(state_dir, roots) / "bridge.log"


def state_log(state_dir: Path | str, roots: LocalRoots | None = None) -> Path:
    """Host-local path for ``state.log``."""
    return bridge_logs_dir(state_dir, roots) / place.LOG


def service_logs_dir(data_home: Path | str, roots: LocalRoots | None = None) -> Path:
    """Host-local log directory for Manager, boot watchdog and memory watchdog."""
    resolved = roots or resolve_local_roots()
    return resolved.logs_root / f"service-{data_key(data_home)}"


def plugin_logs_root(data_home: Path | str, roots: LocalRoots | None = None) -> Path:
    """Host-local parent log directory for v1 plugins belonging to ``data_home``."""
    resolved = roots or resolve_local_roots()
    return resolved.logs_root / f"plugins-{data_key(data_home)}"


def plugin_log_dir(data_home: Path | str, plugin_id: str, roots: LocalRoots | None = None) -> Path:
    """Host-local auxiliary log directory for a single v1 plugin."""
    return plugin_logs_root(data_home, roots) / _safe_name(plugin_id, "plugin_id")


def plugin_cache_dir(data_home: Path | str, plugin_id: str, roots: LocalRoots | None = None) -> Path:
    """Host-local rebuildable cache directory for a single v1 plugin."""
    resolved = roots or resolve_local_roots()
    return resolved.cache_root / f"plugins-{data_key(data_home)}" / _safe_name(plugin_id, "plugin_id")


def core_cache_dir(data_home: Path | str, name: str, roots: LocalRoots | None = None) -> Path:
    """Host-local rebuildable cache directory for a core subsystem (such as ``turn-index`` or ``launch-models``)."""
    resolved = roots or resolve_local_roots()
    return resolved.cache_root / f"core-{data_key(data_home)}" / _safe_name(name, "cache name")


def browser_runtime_root(data_home: Path | str, roots: LocalRoots | None = None) -> Path:
    """Short host-local runtime directory shared by the persistent browser service and browser skill CLI."""
    resolved = roots or resolve_local_roots()
    return resolved.cache_root / f"browser-{data_key(data_home)}"


def _explicit_tmpdir(environ: Mapping[str, str] | None = None) -> Path | None:
    override = cenv.get("COVEY_TMPDIR", "", environ).strip()
    if not override or "\0" in override:
        return None
    try:
        return Path(override).expanduser().resolve()
    except RuntimeError:
        return None


def runtime_tmp(
    state_dir: Path | str,
    environ: Mapping[str, str] | None = None,
    roots: LocalRoots | None = None,
) -> Path:
    """Runtime ``TMPDIR``: explicit ``COVEY_TMPDIR`` when configured, else host-local ``<cache_root>/tmp/<key>``."""
    override = _explicit_tmpdir(environ)
    if override is not None:
        return override
    resolved = roots or resolve_local_roots(environ=environ)
    return resolved.cache_root / "tmp" / service_key(state_dir)


def deploy_tmp(
    data_home: Path | str,
    stamp: str = "",
    environ: Mapping[str, str] | None = None,
    roots: LocalRoots | None = None,
) -> Path:
    """Deployment ``TMPDIR`` on an executable host-local disk (honors explicit ``COVEY_TMPDIR``)."""
    override = _explicit_tmpdir(environ)
    if override is not None:
        return override / _safe_name(stamp, "stamp") if stamp else override
    if roots is not None and not roots.cache_fs.noexec:
        base = roots.cache_root / "deploy-tmp" / data_key(data_home)
    else:
        resolved = resolve_local_roots(environ=environ, require_exec=True)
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
