"""Per-``data_home`` ``covey-hub`` process supervisor, single-instance lock, hot handover and CLI entry.

Runs one ``covey-hub`` process per ``<data_home>`` (keyed by ``local_paths.data_key(data_home)``) with
``python3 -B`` (preserving real ``HOME`` so optional user-installed ``cryptography`` stays importable)
and ``start_new_session=True``. Coordinates ``0600`` flock + ctrl UDS drain handover and automatic
transition port staggering (18660/18453) while legacy self-hosted web is configured.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import dataclasses
import fcntl
import inspect
import json
import logging
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Mapping
from pathlib import Path

from covey.core import browser_client, env as cenv, extensions, file_lock, local_paths, paths, private_home
from covey.core.process import open_log_fd
from covey.core.state import read_json
from covey.hub import auth, auth_store, config as hub_config, server as hub_server, version as hub_version
from covey.service import web_selfhost
from covey.state import fs

CHECK = 5.0
PING_TIMEOUT = 1.5
HANDOVER_WAIT = 15.0
DRAIN_TIMEOUT = 2.5
BACKOFF = (1, 2, 5, 10, 30)
STEADY_SECONDS = 300.0
HASH_UNAVAILABLE_REPLACE_SECONDS = 30.0
SOCKET_PATH_MAX = 100
ENTRY = Path("bin") / "covey_hub.py"
RELEASE = Path(__file__).resolve().parents[2]
KEEP_SYSTEM_ENV = frozenset({"PATH", "HOME", "USER", "LANG", "LC_ALL", "TZ", "NO_PROXY", "no_proxy"})


class Unreachable(OSError):
    """Raised when ``hub-<data_key>-ctrl.sock`` does not answer."""


@dataclasses.dataclass(frozen=True)
class HubTarget:
    """Desired single-``data_home`` Hub runtime specification derived from Manager service manifests."""

    data_home: Path
    data_key: str
    release: Path
    python: str
    lock_root: str | None
    cfg: hub_config.HubConfig
    env: tuple[tuple[str, str], ...]

    @property
    def ctrl_socket(self) -> Path:
        return ctrl_socket_path(self.data_home, self.lock_root, environ=dict(self.env) if self.env else None)


def resolve_hub_config(
    environ: Mapping[str, str] | None = None,
    stagger_override: bool | None = None,
) -> hub_config.HubConfig:
    """Load validated hub config, staggering default ports to 18660/18453 while legacy self-host is enabled."""
    stagger = web_selfhost.enabled(environ) if stagger_override is None else bool(stagger_override)
    return hub_config.load_config(
        environ,
        default_port=hub_config.TRANSITION_PORT if stagger else hub_config.DEFAULT_PORT,
        default_public_port=hub_config.TRANSITION_PUBLIC_PORT if stagger else hub_config.DEFAULT_PUBLIC_PORT,
    )


def lock_dir_for(
    data_home: Path | str,
    lock_root: Path | str | None = None,
    environ: Mapping[str, str] | None = None,
) -> Path:
    """Host-local 0700 directory holding ``hub-<data_key>.lock`` and ``0600`` ctrl/tunnel UDS files."""
    resolved_root = lock_root if lock_root else cenv.get(file_lock.LOCK_ROOT_ENV, None, environ)
    if resolved_root:
        target = Path(resolved_root).expanduser().resolve()
        allow_unsticky = target.parent == Path("/tmp")
        return local_paths.ensure_private_dir(target, allow_unsticky_parent=allow_unsticky, probe_write=False)

    dkey = local_paths.data_key(data_home)
    try:
        roots = local_paths.resolve_local_roots(environ=environ, probe_write=False)
        candidate = roots.state_root
        probe_sock = candidate / f"hub-{dkey}-tunnel.sock"
        if len(os.fsencode(str(probe_sock))) < SOCKET_PATH_MAX:
            allow_unsticky = candidate.parent == Path("/tmp")
            return local_paths.ensure_private_dir(candidate, allow_unsticky_parent=allow_unsticky, probe_write=False)
    except (OSError, ValueError):
        pass
    fallback = Path(f"/tmp/covey-hub-{os.getuid()}")
    return local_paths.ensure_private_dir(fallback, allow_unsticky_parent=True, probe_write=False)


def lock_path(
    data_home: Path | str,
    lock_root: Path | str | None = None,
    environ: Mapping[str, str] | None = None,
) -> Path:
    """Single-instance flock path ``<lock_root>/hub-<data_key>.lock``."""
    return lock_dir_for(data_home, lock_root, environ=environ) / f"hub-{local_paths.data_key(data_home)}.lock"


def ctrl_socket_path(
    data_home: Path | str,
    lock_root: Path | str | None = None,
    environ: Mapping[str, str] | None = None,
) -> Path:
    """0600 control UDS path ``<lock_root>/hub-<data_key>-ctrl.sock``."""
    return lock_dir_for(data_home, lock_root, environ=environ) / f"hub-{local_paths.data_key(data_home)}-ctrl.sock"


def tunnel_socket_path(
    data_home: Path | str,
    lock_root: Path | str | None = None,
    environ: Mapping[str, str] | None = None,
) -> Path:
    """0600 tunnel UDS path ``<lock_root>/hub-<data_key>-tunnel.sock``."""
    return lock_dir_for(data_home, lock_root, environ=environ) / f"hub-{local_paths.data_key(data_home)}-tunnel.sock"


def log_file(data_home: Path | str, environ: Mapping[str, str] | None = None) -> Path:
    """Host-local log path ``<logs_root>/service-<data_key>/hub.log`` (fallback inside ``<data_home>/hub/``)."""
    try:
        return local_paths.service_logs_dir(data_home, probe_write=False, environ=environ) / "hub.log"
    except OSError:
        return hub_config.hub_dir(data_home) / "hub.log"


def ctrl_call(sock_path: Path, request: dict, timeout: float = 3.0) -> dict:
    """Send one JSON command line to ``hub-<data_key>-ctrl.sock`` and parse its JSON reply."""
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(timeout)
        with browser_client.short(sock_path) as addr:
            sock.connect(addr)
        sock.sendall((json.dumps(request, ensure_ascii=False) + "\n").encode("utf-8"))
        with sock.makefile("r", encoding="utf-8") as reader:
            line = reader.readline()
    except OSError as exc:
        raise Unreachable(f"{type(exc).__name__}: {exc}") from None
    finally:
        sock.close()
    if not line:
        raise Unreachable("control socket closed without reply")
    try:
        ans = json.loads(line)
    except ValueError as exc:
        raise Unreachable(f"invalid control JSON: {exc}") from None
    return ans if isinstance(ans, dict) else {}


def ping(
    data_home: Path | str,
    lock_root: Path | str | None = None,
    timeout: float = PING_TIMEOUT,
    environ: Mapping[str, str] | None = None,
) -> dict:
    """Ping the running ``covey-hub`` for ``data_home`` over its 0600 control UDS."""
    return ctrl_call(ctrl_socket_path(data_home, lock_root, environ=environ), {"cmd": "ping"}, timeout=timeout)


def request_drain(
    data_home: Path | str,
    lock_root: Path | str | None = None,
    grace_seconds: int = 30,
    drain_timeout: float = DRAIN_TIMEOUT,
    reason: str = "upgrade",
    timeout: float = 5.0,
    environ: Mapping[str, str] | None = None,
) -> dict:
    """Ask the running ``covey-hub`` over 0600 ctrl UDS to broadcast restart, drop ports and drain."""
    return ctrl_call(
        ctrl_socket_path(data_home, lock_root, environ=environ),
        {"cmd": "drain", "grace_seconds": int(grace_seconds), "drain_timeout": float(drain_timeout), "reason": reason},
        timeout=timeout,
    )


class InstanceLock:
    """Held ``0600`` single-instance ``covey-hub`` flock backed by ``covey.core.file_lock``."""

    def __init__(self, path: Path, fd: int, stack: contextlib.ExitStack):
        self.path = path
        self.fd = fd
        self._stack = stack
        self._closed = False

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._stack.close()

    def __enter__(self) -> InstanceLock:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()


def _try_enter_hub_lock(target: Path) -> InstanceLock | None:
    stack = contextlib.ExitStack()
    try:
        fd = stack.enter_context(file_lock.file_lock(target, operation=fcntl.LOCK_EX | fcntl.LOCK_NB))
    except BlockingIOError:
        stack.close()
        return None
    except BaseException:
        stack.close()
        raise
    os.fchmod(fd, 0o600)
    return InstanceLock(path=target, fd=fd, stack=stack)


def acquire_instance_lock(
    data_home: Path | str,
    lock_root: Path | str | None = None,
    handover_wait: float = HANDOVER_WAIT,
    environ: Mapping[str, str] | None = None,
) -> InstanceLock | None:
    """Acquire ``0600`` single-instance ``flock`` via ``core/file_lock.py`` on ``hub-<data_key>.lock``.

    Returns an ``InstanceLock`` on success, or ``None`` when another healthy Hub already owns
    the lock (caller must exit 0 without backoff). During an active hot-handover drain, waits up to
    ``handover_wait`` seconds for the departing Hub to release the lock.
    """
    target = lock_path(data_home, lock_root, environ=environ)
    held = _try_enter_hub_lock(target)
    if held is not None:
        return held

    # Contended: distinguish a healthy duplicate spawn (exit 0 immediately) from an active drain handover.
    try:
        status = ping(data_home, lock_root=lock_root, timeout=1.0, environ=environ)
        if not status.get("draining"):
            return None
    except Unreachable:
        pass

    deadline = time.monotonic() + max(0.0, float(handover_wait))
    while time.monotonic() < deadline:
        held = _try_enter_hub_lock(target)
        if held is not None:
            return held
        time.sleep(0.05)

    return None


def _log_line(message: str) -> None:
    with contextlib.suppress(OSError, ValueError):
        print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} covey-hub: {message}", file=sys.stderr, flush=True)


def _load_tunnel_hook(
    data_home: Path,
    environ: Mapping[str, str] | None = None,
) -> tuple[auth.TunnelVerifier | None, tuple[str, ...]]:
    """Read optional Ed25519 keyring and ``extra_origins`` from the ``hub_tunnel`` extension hook if enabled."""
    try:
        hook_mod = extensions.hook("hub_tunnel")
    except (extensions.ExtensionError, KeyError) as exc:
        _log_line(f"hub_tunnel hook unavailable: {exc}")
        return None, ()
    if hook_mod is None:
        return None, ()
    provider = getattr(hook_mod, "verifier_config", None)
    if not callable(provider):
        return None, ()
    try:
        sig = inspect.signature(provider)
        params = [
            p
            for p in sig.parameters.values()
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        ]
        has_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in sig.parameters.values())
        if has_varargs or len(params) >= 2:
            raw = provider(data_home, environ)
        else:
            raw = provider(data_home)
    except Exception as exc:  # noqa: BLE001 - optional extension hook must never crash core hub
        _log_line(f"hub_tunnel hook verifier_config failed: {type(exc).__name__}: {exc}")
        return None, ()
    if not isinstance(raw, Mapping):
        return None, ()

    raw_origins = raw.get("extra_origins")
    extra_origins = (
        tuple(str(item).strip() for item in raw_origins if isinstance(item, str) and str(item).strip())
        if isinstance(raw_origins, (list, tuple, set, frozenset))
        else ()
    )
    raw_owner = raw.get("owner_uid")
    raw_machine = raw.get("machine_id")
    if (raw_owner is not None and not isinstance(raw_owner, str)) or (
        raw_machine is not None and not isinstance(raw_machine, str)
    ):
        _log_line("hub_tunnel hook returned non-string owner_uid or machine_id; ignoring verifier")
        return None, extra_origins
    owner_uid = (raw_owner or "").strip()
    machine_id = (raw_machine or "").strip()
    raw_keys = raw.get("public_keys")
    public_keys: dict[str, bytes | str] = {}
    if isinstance(raw_keys, Mapping):
        for kid, key_val in raw_keys.items():
            if isinstance(kid, str) and kid.strip() and isinstance(key_val, (bytes, str)) and key_val:
                public_keys[kid.strip()] = key_val
    verifier = (
        auth.TunnelVerifier(owner_uid=owner_uid, public_keys=public_keys, machine_id=machine_id)
        if (owner_uid and public_keys)
        else None
    )
    return verifier, extra_origins


async def serve_async(
    data_home: Path | str,
    lock_root: Path | str | None = None,
    environ: Mapping[str, str] | None = None,
    static_dir: Path | str | None = None,
    handover_wait: float = HANDOVER_WAIT,
) -> int:
    """Acquire the per-``data_home`` lock and run ``HubServer`` until drained or signaled."""
    # What covey.hub's modules log, in _log_line's form: a stop sent to its task runner, say, not warnings alone.
    logging.basicConfig(level=logging.INFO, format="%(asctime)s covey-hub: %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    env = os.environ if environ is None else environ
    resolved_home = Path(data_home).expanduser().resolve()
    resolved_lock = lock_root or cenv.get(file_lock.LOCK_ROOT_ENV, None, env) or None
    instance_lock = acquire_instance_lock(
        resolved_home,
        lock_root=resolved_lock,
        handover_wait=handover_wait,
        environ=env,
    )
    if instance_lock is None:
        _log_line(f"another hub already holds lock for data_home={resolved_home}; exiting 0")
        return 0

    cfg = resolve_hub_config(env)
    ctrl_sock = ctrl_socket_path(resolved_home, resolved_lock, environ=env)
    tunnel_sock = tunnel_socket_path(resolved_home, resolved_lock, environ=env)
    default_assets = RELEASE / "web" / "dist-v2"
    assets = Path(static_dir) if static_dir is not None else (default_assets if default_assets.is_dir() else None)
    tunnel_verifier, extra_origins = _load_tunnel_hook(resolved_home, env)

    srv = hub_server.HubServer(
        data_home=resolved_home,
        cfg=cfg,
        ctrl_sock_path=ctrl_sock,
        tunnel_sock_path=tunnel_sock,
        static_dir=assets,
        tunnel_verifier=tunnel_verifier,
        extra_origins=extra_origins,
    )
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, lambda s=sig: srv.trigger_drain(reason=f"signal {s.name}"))

    try:
        await srv.start()
        lock_str = str(resolved_lock) if resolved_lock else None
        srv.state_bridges.discover_manifests(lock_root=lock_str)
        srv.state_bridges.start_discovery(lock_root=lock_str)
        _log_line(
            f"serving pid={os.getpid()} data_key={srv.data_key} port={srv.bound_port} "
            f"code_hash={srv.status_snapshot()['code_hash']}"
        )
        await srv.stopped.wait()
        return 0
    finally:
        if not srv.stopped.is_set():
            await srv.stop(reason="exit")
        with contextlib.suppress(OSError):
            instance_lock.close()
        _log_line(f"stopped pid={os.getpid()} data_key={srv.data_key}")


# Manager & Bridge fallback watcher -----------------------------------------------------------


def bridge_release(command: object) -> Path:
    """Resolve the release folder from a service manifest command when it contains ``bin/covey_hub.py``."""
    for arg in command if isinstance(command, list) else ():
        path = Path(str(arg))
        if path.name == "covey_bridge.py" and path.parent.name == "bin":
            release = path.parent.parent
            if (release / ENTRY).is_file():
                return release
    return RELEASE


def build_child_env(environ: Mapping[str, str], data_home: Path) -> dict[str, str]:
    """Build child environment keeping clean local XDG dirs, explicit isolated ``HOME``, proxy and hub deploy vars.

    Restores ``local_paths.real_home(environ)`` when ``HOME`` is unset, inside a CLI sandbox
    (``agy-home-*``/``agy-scratch-*``/``agy-account-*``), missing on disk, or backed by a network/read-only
    mount so user-installed ``cryptography`` and host-local state remain available in production while
    isolated writable directories keep their own ``HOME`` and ``XDG_*`` roots.
    """
    kept: dict[str, str] = {}
    for name, value in environ.items():
        if name in ("XDG_STATE_HOME", "XDG_CACHE_HOME"):
            if not local_paths.is_polluted_xdg(value, environ):
                kept[name] = str(value)
        elif (
            name in KEEP_SYSTEM_ENV
            or name.upper().endswith("_PROXY")
            or name.startswith("COVEY_HUB_")
            or name.startswith("LARK_BRIDGE_HUB_")
            or name in (
                "COVEY_DATA_HOME",
                "LARK_BRIDGE_DATA_HOME",
                "COVEY_WEB_SELFHOST_DIR",
                "LARK_BRIDGE_WEB_SELFHOST_DIR",
                "COVEY_LOCK_ROOT",
                "LARK_BRIDGE_LOCK_ROOT",
                "COVEY_SERVICE_ROOT",
                "COVEY_EXTENSIONS",
                "COVEY_EXTENSION_PATH",
            )
        ):
            kept[name] = str(value)
    kept["COVEY_DATA_HOME"] = str(data_home)
    kept["PYTHONDONTWRITEBYTECODE"] = "1"
    raw_home = str(environ.get("HOME") or "").strip()
    restore_home = private_home.is_sandbox_home(raw_home)
    if not restore_home:
        candidate = Path(raw_home)
        if not candidate.is_dir():
            restore_home = True
        else:
            info = fs.inspect(candidate)
            restore_home = info.tier == "network" or info.readonly or not info.writable
    if restore_home:
        real = local_paths.real_home(environ)
        if real is not None:
            kept["HOME"] = str(real)
    return kept


def wanted(
    root: Path,
    environ: Mapping[str, str],
    service_environment,
    lock_root: str | None = None,
) -> list[HubTarget]:
    """Compute at most one ``HubTarget`` per ``<data_home>`` aggregating stagger and newest release across all bots."""
    root_path = Path(root)
    services_dir = root_path / "services"
    if not services_dir.is_dir():
        return []
    grouped: dict[str, list[tuple[Path, Path, str, str | None, Mapping[str, str]]]] = {}
    for path in sorted(services_dir.glob("*.json")):
        manifest = read_json(path, None)
        if not isinstance(manifest, dict) or manifest.get("desired_state") != "running":
            continue
        command = manifest.get("command")
        if not isinstance(command, list) or not command:
            continue
        # Only supervise a Hub for manifests that actually run bin/covey_bridge.py (mirrors state_host.target_of).
        if not any(Path(str(arg)).parts[-2:] == ("bin", "covey_bridge.py") for arg in command):
            continue
        env = service_environment(environ, manifest.get("environment") or {})
        configured = paths.configured_data_home(env)
        if configured is not None:
            data_home = configured
        elif root_path.name == "bridge-services":
            data_home = root_path.expanduser().resolve().parent
        else:
            data_home = paths.data_home().expanduser().resolve()
        dkey = local_paths.data_key(data_home)
        release = bridge_release(command)
        resolved_lock = lock_root or cenv.get(file_lock.LOCK_ROOT_ENV, None, env) or None
        grouped.setdefault(dkey, []).append((data_home, release, str(command[0]), resolved_lock, env))

    targets: list[HubTarget] = []
    for dkey, rows in grouped.items():
        # Pick the newest Hub release across all bots sharing this data_home so older bots never downgrade newer ones.
        chosen = max(rows, key=lambda item: (hub_version.release_spec(item[1])[0], str(item[1])))
        data_home, release, python_bin, resolved_lock, chosen_env = chosen
        stagger_any = any(web_selfhost.enabled(item[4]) for item in rows)
        cfg = resolve_hub_config(chosen_env, stagger_override=stagger_any)
        child_env = build_child_env(chosen_env, data_home)
        if stagger_any and not web_selfhost.enabled(child_env):
            for item in rows:
                if web_selfhost.enabled(item[4]):
                    resolved_dir = str(cenv.get(web_selfhost.DIR_ENV, "", item[4]) or "").strip()
                    if resolved_dir:
                        child_env[web_selfhost.DIR_ENV] = resolved_dir
                    break
        targets.append(
            HubTarget(
                data_home=data_home,
                data_key=dkey,
                release=release,
                python=python_bin,
                lock_root=resolved_lock,
                cfg=cfg,
                env=tuple(sorted(child_env.items())),
            )
        )
    return targets


def launch(target: HubTarget) -> subprocess.Popen:
    """Spawn ``bin/covey_hub.py serve`` with ``python3 -B`` (no ``-s``/``-I``) and ``start_new_session=True``."""
    child_env = dict(target.env)
    log_env = child_env if ("XDG_STATE_HOME" in child_env or "XDG_CACHE_HOME" in child_env) else None
    log_path = log_file(target.data_home, environ=log_env)
    argv = [
        target.python,
        "-B",
        str(target.release / ENTRY),
        "serve",
        str(target.data_home),
        target.lock_root or "",
    ]
    with open_log_fd(log_path) as fd:
        return subprocess.Popen(
            argv,
            env=child_env,
            stdin=subprocess.DEVNULL,
            stdout=fd,
            stderr=fd,
            start_new_session=True,
            cwd="/",
        )


class HubKeeper:
    """Supervise one ``data_home``'s single ``covey-hub`` instance with hot handover and exit-0 race tolerance."""

    def __init__(self, log):
        self.log = log
        self._lock = threading.Lock()
        self._work: threading.Thread | None = None
        self.child: subprocess.Popen | None = None
        self.started: float = 0.0
        self.failures: int = 0
        self.retry_at: float = 0.0
        self._said: str = ""
        self._spec_cache: dict[Path, tuple[tuple[int, int, int], int, tuple[str, ...]]] = {}
        self._hash_cache: dict[Path, tuple[tuple[tuple[str, int, int, int], ...], str]] = {}

    def _say(self, text: str) -> None:
        with self._lock:
            if text == self._said:
                return
            self._said = text
        self.log(f"hub: {text}")

    def _wanted_spec(self, release: Path) -> tuple[int, str | None]:
        """Return ``(wanted_version, wanted_hash)`` cached by file metadata; returns ``None`` hash on transient build OSError."""
        rel = Path(release)
        ver_file = rel / "covey" / "hub" / "version.py"
        try:
            vst = os.stat(ver_file)
            ver_sig = (vst.st_ino, vst.st_mtime_ns, vst.st_size)
        except OSError:
            return (0, None)

        cached_spec = self._spec_cache.get(rel)
        if cached_spec is not None and cached_spec[0] == ver_sig:
            wanted_version, target_sources = cached_spec[1], cached_spec[2]
        else:
            wanted_version, parsed_sources = hub_version.release_spec(rel)
            target_sources = parsed_sources or hub_version.SOURCES
            self._spec_cache[rel] = (ver_sig, wanted_version, target_sources)

        meta: list[tuple[str, int, int, int]] = [("__version__", vst.st_ino, vst.st_mtime_ns, vst.st_size)]
        root = rel / "covey"
        try:
            for name in target_sources:
                st = os.stat(root / name)
                meta.append((name, st.st_ino, st.st_mtime_ns, st.st_size))
            dist_dir = rel / "web" / "dist-v2"
            if dist_dir.is_dir():
                for asset in sorted(dist_dir.rglob("*")):
                    if asset.is_file() and not asset.is_symlink():
                        st = os.stat(asset)
                        rel_asset = asset.relative_to(dist_dir).as_posix()
                        meta.append((f"dist:{rel_asset}", st.st_ino, st.st_mtime_ns, st.st_size))
        except OSError as exc:
            self._say(f"release {rel.name} files unreadable during scan ({exc}); deferring hash check")
            return (wanted_version, None)

        sig_tuple = tuple(meta)
        cached_hash = self._hash_cache.get(rel)
        if cached_hash is not None and cached_hash[0] == sig_tuple:
            return (wanted_version, cached_hash[1])

        try:
            computed = hub_version.code_hash(rel, sources=target_sources)
        except OSError as exc:
            self._say(f"release {rel.name} files changing during hash ({exc}); deferring hash check")
            return (wanted_version, None)
        self._hash_cache[rel] = (sig_tuple, computed)
        return (wanted_version, computed)

    def tend(self, target: HubTarget) -> str:
        """Inspect ``target`` and start or hot-handover when missing or running older code."""
        if self._work is not None and self._work.is_alive():
            return "busy"
        target_env = dict(target.env) if target.env else None
        try:
            answer = ping(target.data_home, lock_root=target.lock_root, timeout=PING_TIMEOUT, environ=target_env)
        except Unreachable:
            answer = None

        if answer is not None:
            if answer.get("draining"):
                return "draining"
            wanted_version, wanted_hash = self._wanted_spec(target.release)
            raw_ver = answer.get("version")
            running_version = raw_ver if type(raw_ver) is int else 0
            # Never downgrade a newer HUB_VERSION running instance (protects gray-scale rollouts).
            if running_version > wanted_version:
                return "running"
            running_hash = str(answer.get("code_hash") or "")
            hash_state = str(answer.get("code_hash_state") or "")
            raw_uptime = answer.get("uptime")
            running_uptime = (
                float(raw_uptime)
                if isinstance(raw_uptime, (int, float)) and not isinstance(raw_uptime, bool)
                else 0.0
            )
            running_port = int(answer.get("port") or 0)
            hash_changed = wanted_hash is not None and bool(running_hash) and running_hash != wanted_hash
            hash_stuck_failed = (
                wanted_hash is not None
                and not running_hash
                and hash_state == "failed"
                and running_uptime >= HASH_UNAVAILABLE_REPLACE_SECONDS
            )
            if (
                wanted_version > running_version
                or hash_changed
                or hash_stuck_failed
                or (target.cfg.port > 0 and running_port and running_port != target.cfg.port)
            ):
                self._run_async(self._replace, target, answer, wanted_hash or "")
                return "replacing"
            return "running"

        with self._lock:
            child, retry_at = self.child, self.retry_at
        if child is not None:
            return "starting"
        if time.monotonic() < retry_at:
            return "waiting"
        self._run_async(self._start, target)
        return "starting"

    def _run_async(self, work, *args) -> None:
        def guarded() -> None:
            try:
                work(*args)
            except Exception as exc:  # noqa: BLE001 - report and retry next pass
                self._say(f"{work.__name__} failed: {type(exc).__name__}: {exc}")

        self._work = threading.Thread(target=guarded, daemon=True, name="hub-keeper")
        self._work.start()

    def _start(self, target: HubTarget) -> None:
        child = launch(target)
        now = time.monotonic()
        with self._lock:
            self.child = child
            self.started = now
        self._say(f"started pid={child.pid} data_key={target.data_key} port={target.cfg.port} release={target.release.name}")
        threading.Thread(target=self._reap, args=(child, now), daemon=True, name="hub-reaper").start()

    def _replace(self, target: HubTarget, answer: dict, wanted_hash: str = "") -> None:
        next_hash = wanted_hash or "unknown"
        self._say(f"pid={answer.get('pid')} handover {answer.get('code_hash')} -> {next_hash}")
        target_env = dict(target.env) if target.env else None
        try:
            request_drain(target.data_home, lock_root=target.lock_root, reason="upgrade", environ=target_env)
        except Unreachable as exc:
            self._say(f"drain skipped ({exc}); launching successor")
        self._start(target)

    def _reap(self, child: subprocess.Popen, started: float) -> None:
        code = child.wait()
        ran = time.monotonic() - started
        with self._lock:
            if self.child is not child:
                return
            self.child = None
            if ran >= STEADY_SECONDS:
                self.failures = 0
            if code == 0:
                # Normal drain or single-instance flock race loser: never count as failure or backoff.
                return
            self.failures += 1
            wait = BACKOFF[min(self.failures, len(BACKOFF)) - 1]
            self.retry_at = time.monotonic() + wait
        self._say(f"pid={child.pid} exited rc={code} after {ran:.0f}s; retrying in {wait}s")


def watch(
    data_home: Path | str,
    stopping: threading.Event,
    log,
    lock_root: str | None = None,
    environ: Mapping[str, str] | None = None,
    managed: bool | None = None,
) -> threading.Thread | None:
    """Bridge-side fallback watcher keeping ``covey-hub`` alive when an older Manager has not restarted."""
    env = os.environ if environ is None else environ
    is_managed = (cenv.get("COVEY_MANAGED", "", env) == "1") if managed is None else bool(managed)
    if not is_managed:
        return None
    resolved_home = Path(data_home).expanduser().resolve()
    resolved_lock = lock_root or cenv.get(file_lock.LOCK_ROOT_ENV, None, env) or None
    target = HubTarget(
        data_home=resolved_home,
        data_key=local_paths.data_key(resolved_home),
        release=RELEASE,
        python=sys.executable,
        lock_root=resolved_lock,
        cfg=resolve_hub_config(env),
        env=tuple(sorted(build_child_env(env, resolved_home).items())),
    )
    keeper = HubKeeper(log)

    def loop() -> None:
        while not stopping.is_set():
            try:
                keeper.tend(target)
            except Exception as exc:  # noqa: BLE001 - keep watcher loop alive
                log(f"hub watch error: {type(exc).__name__}: {exc}")
            stopping.wait(CHECK)

    thread = threading.Thread(target=loop, daemon=True, name="hub-watch")
    thread.start()
    return thread


def pair_url(host: str, port: int, token: str) -> str:
    """Format one-time pairing URL normalizing loopback bind hosts to ``localhost`` so cookies align."""
    pair_host = "localhost" if host in ("127.0.0.1", "::1", "localhost") else hub_config.url_host(host)
    return f"http://{pair_host}:{port}/pair?token={token}"


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for ``bin/covey_hub.py`` (``serve``, ``status``, ``stop``, ``drain``, ``pair``)."""
    parser = argparse.ArgumentParser(
        prog="covey_hub.py",
        description="Per-data_home local Covey Hub runtime (serve | status | stop | drain | pair).",
    )
    parser.add_argument("command", choices=("serve", "status", "stop", "drain", "pair"))
    parser.add_argument("data_home", nargs="?", default="", help="Covey data home (defaults to COVEY_DATA_HOME)")
    parser.add_argument("lock_root", nargs="?", default="", help="Optional host-local lock directory")
    args = parser.parse_args(argv)

    data_home = Path(args.data_home).expanduser().resolve() if args.data_home else paths.data_home().resolve()
    lock_root = args.lock_root or cenv.get(file_lock.LOCK_ROOT_ENV, None) or None

    if args.command == "serve":
        return asyncio.run(serve_async(data_home, lock_root=lock_root))

    if args.command == "pair":
        cfg = resolve_hub_config()
        try:
            ans = ctrl_call(ctrl_socket_path(data_home, lock_root), {"cmd": "issue_pair"}, timeout=2.0)
            if ans.get("ok") and ans.get("token"):
                token = str(ans["token"])
                pair_path = str(ans.get("path") or (hub_config.hub_dir(data_home) / hub_config.PAIR_LOGIN_FILE))
                bound_port = int(ans.get("port") or 0) or cfg.port
                url = pair_url(cfg.host, bound_port, token)
                print(json.dumps({"ok": True, "url": url, "token": token, "path": pair_path}, ensure_ascii=False))
                return 0
        except Unreachable:
            pass
        store = auth_store.AuthStore(data_home)
        token, pair_path = store.issue_pair_token()
        url = pair_url(cfg.host, cfg.port, token)
        print(json.dumps({"ok": True, "url": url, "token": token, "path": str(pair_path)}, ensure_ascii=False))
        return 0

    try:
        if args.command == "status":
            ans = ctrl_call(ctrl_socket_path(data_home, lock_root), {"cmd": "status"}, timeout=3.0)
        else:
            ans = request_drain(data_home, lock_root=lock_root, reason=args.command)
    except Unreachable as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(ans, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
