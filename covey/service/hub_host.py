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
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Mapping
from pathlib import Path

from covey.core import browser_client, file_lock, local_paths, paths
from covey.core.process import open_log_fd
from covey.core.state import read_json
from covey.hub import auth_store, config as hub_config, server as hub_server, version as hub_version
from covey.service import state_host, web_selfhost

CHECK = 5.0
PING_TIMEOUT = 1.5
HANDOVER_WAIT = 15.0
DRAIN_TIMEOUT = 2.5
BACKOFF = (1, 2, 5, 10, 30)
STEADY_SECONDS = 300.0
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
        return ctrl_socket_path(self.data_home, self.lock_root)


def resolve_hub_config(environ: Mapping[str, str] | None = None) -> hub_config.HubConfig:
    """Load validated hub config, staggering default ports to 18660/18453 while legacy self-host is enabled."""
    stagger = web_selfhost.enabled(environ)
    return hub_config.load_config(
        environ,
        default_port=hub_config.TRANSITION_PORT if stagger else hub_config.DEFAULT_PORT,
        default_public_port=hub_config.TRANSITION_PUBLIC_PORT if stagger else hub_config.DEFAULT_PUBLIC_PORT,
    )


def lock_dir_for(data_home: Path | str, lock_root: Path | str | None = None) -> Path:
    """Host-local 0700 directory holding ``hub-<data_key>.lock`` and ``0600`` ctrl/tunnel UDS files."""
    if lock_root:
        target = Path(lock_root).expanduser().resolve()
        return local_paths.ensure_private_dir(target, allow_unsticky_parent=True, probe_write=False)

    dkey = local_paths.data_key(data_home)
    try:
        roots = local_paths.resolve_local_roots(probe_write=False)
        candidate = roots.state_root
        probe_sock = candidate / f"hub-{dkey}-tunnel.sock"
        if len(os.fsencode(str(probe_sock))) < SOCKET_PATH_MAX:
            return local_paths.ensure_private_dir(candidate, allow_unsticky_parent=True, probe_write=False)
    except (OSError, ValueError):
        pass
    fallback = Path(f"/tmp/covey-hub-{os.getuid()}")
    return local_paths.ensure_private_dir(fallback, allow_unsticky_parent=True, probe_write=False)


def lock_path(data_home: Path | str, lock_root: Path | str | None = None) -> Path:
    """Single-instance flock path ``<lock_root>/hub-<data_key>.lock``."""
    return lock_dir_for(data_home, lock_root) / f"hub-{local_paths.data_key(data_home)}.lock"


def ctrl_socket_path(data_home: Path | str, lock_root: Path | str | None = None) -> Path:
    """0600 control UDS path ``<lock_root>/hub-<data_key>-ctrl.sock``."""
    return lock_dir_for(data_home, lock_root) / f"hub-{local_paths.data_key(data_home)}-ctrl.sock"


def tunnel_socket_path(data_home: Path | str, lock_root: Path | str | None = None) -> Path:
    """0600 tunnel UDS path ``<lock_root>/hub-<data_key>-tunnel.sock``."""
    return lock_dir_for(data_home, lock_root) / f"hub-{local_paths.data_key(data_home)}-tunnel.sock"


def log_file(data_home: Path | str) -> Path:
    """Host-local log path ``<logs_root>/service-<data_key>/hub.log`` (fallback inside ``<data_home>/hub/``)."""
    try:
        return local_paths.service_logs_dir(data_home, probe_write=False) / "hub.log"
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


def ping(data_home: Path | str, lock_root: Path | str | None = None, timeout: float = PING_TIMEOUT) -> dict:
    """Ping the running ``covey-hub`` for ``data_home`` over its 0600 control UDS."""
    return ctrl_call(ctrl_socket_path(data_home, lock_root), {"cmd": "ping"}, timeout=timeout)


def request_drain(
    data_home: Path | str,
    lock_root: Path | str | None = None,
    grace_seconds: int = 30,
    drain_timeout: float = DRAIN_TIMEOUT,
    reason: str = "upgrade",
    timeout: float = 5.0,
) -> dict:
    """Ask the running ``covey-hub`` over 0600 ctrl UDS to broadcast restart, drop ports and drain."""
    return ctrl_call(
        ctrl_socket_path(data_home, lock_root),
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
) -> InstanceLock | None:
    """Acquire ``0600`` single-instance ``flock`` via ``core/file_lock.py`` on ``hub-<data_key>.lock``.

    Returns an ``InstanceLock`` on success, or ``None`` when another healthy Hub already owns
    the lock (caller must exit 0 without backoff). During an active hot-handover drain, waits up to
    ``handover_wait`` seconds for the departing Hub to release the lock.
    """
    target = lock_path(data_home, lock_root)
    held = _try_enter_hub_lock(target)
    if held is not None:
        return held

    # Contended: distinguish a healthy duplicate spawn (exit 0 immediately) from an active drain handover.
    try:
        status = ping(data_home, lock_root=lock_root, timeout=1.0)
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


async def serve_async(
    data_home: Path | str,
    lock_root: Path | str | None = None,
    environ: Mapping[str, str] | None = None,
    static_dir: Path | str | None = None,
    handover_wait: float = HANDOVER_WAIT,
) -> int:
    """Acquire the per-``data_home`` lock and run ``HubServer`` until drained or signaled."""
    resolved_home = Path(data_home).expanduser().resolve()
    instance_lock = acquire_instance_lock(resolved_home, lock_root=lock_root, handover_wait=handover_wait)
    if instance_lock is None:
        _log_line(f"another hub already holds lock for data_home={resolved_home}; exiting 0")
        return 0

    cfg = resolve_hub_config(environ)
    ctrl_sock = ctrl_socket_path(resolved_home, lock_root)
    tunnel_sock = tunnel_socket_path(resolved_home, lock_root)
    default_assets = RELEASE / "web" / "dist-v2"
    assets = Path(static_dir) if static_dir is not None else (default_assets if default_assets.is_dir() else None)

    srv = hub_server.HubServer(
        data_home=resolved_home,
        cfg=cfg,
        ctrl_sock_path=ctrl_sock,
        tunnel_sock_path=tunnel_sock,
        static_dir=assets,
    )
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, lambda s=sig: srv.trigger_drain(reason=f"signal {s.name}"))

    try:
        await srv.start()
        srv.state_bridges.discover_manifests(lock_root=str(lock_root) if lock_root else None)
        _log_line(
            f"serving pid={os.getpid()} data_key={srv.data_key} port={srv.bound_port} "
            f"code_hash={hub_version.code_hash()}"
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
    """Build child environment keeping real ``HOME`` (for user site-packages), proxy and hub deploy vars."""
    kept: dict[str, str] = {}
    for name, value in environ.items():
        if (
            name in KEEP_SYSTEM_ENV
            or name.upper().endswith("_PROXY")
            or name.startswith("COVEY_HUB_")
            or name.startswith("LARK_BRIDGE_HUB_")
            or name in ("COVEY_DATA_HOME", "LARK_BRIDGE_DATA_HOME", "COVEY_WEB_SELFHOST_DIR", "LARK_BRIDGE_WEB_SELFHOST_DIR",
                        "COVEY_LOCK_ROOT", "LARK_BRIDGE_LOCK_ROOT")
        ):
            kept[name] = str(value)
    kept["COVEY_DATA_HOME"] = str(data_home)
    kept["PYTHONDONTWRITEBYTECODE"] = "1"
    # Preserve a persistent local HOME when missing or sandboxed so user-installed cryptography remains importable.
    real = local_paths.real_home(environ)
    if real is not None and not kept.get("HOME"):
        kept["HOME"] = str(real)
    return kept


def wanted(
    root: Path,
    environ: Mapping[str, str],
    service_environment,
    lock_root: str | None = None,
) -> list[HubTarget]:
    """Compute at most one ``HubTarget`` per ``<data_home>`` across all running manifests in ``root``."""
    services_dir = Path(root) / "services"
    if not services_dir.is_dir():
        return []
    targets: dict[str, HubTarget] = {}
    for path in sorted(services_dir.glob("*.json")):
        manifest = read_json(path, None)
        if not isinstance(manifest, dict) or manifest.get("desired_state") != "running":
            continue
        command = manifest.get("command")
        if not isinstance(command, list) or not command:
            continue
        env = service_environment(environ, manifest.get("environment") or {})
        data_home = (paths.configured_data_home(env) or paths.data_home()).expanduser().resolve()
        dkey = local_paths.data_key(data_home)
        if dkey in targets:
            continue
        release = bridge_release(command)
        state_target = state_host.target_of(manifest, env)
        resolved_lock = lock_root or (state_target.lock_root if state_target is not None else None)
        cfg = resolve_hub_config(env)
        child_env = build_child_env(env, data_home)
        targets[dkey] = HubTarget(
            data_home=data_home,
            data_key=dkey,
            release=release,
            python=str(command[0]),
            lock_root=resolved_lock,
            cfg=cfg,
            env=tuple(sorted(child_env.items())),
        )
    return list(targets.values())


def launch(target: HubTarget) -> subprocess.Popen:
    """Spawn ``bin/covey_hub.py serve`` with ``python3 -B`` (no ``-s``/``-I``) and ``start_new_session=True``."""
    log_path = log_file(target.data_home)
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
            env=dict(target.env),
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

    def _say(self, text: str) -> None:
        with self._lock:
            if text == self._said:
                return
            self._said = text
        self.log(f"hub: {text}")

    def tend(self, target: HubTarget) -> str:
        """Inspect ``target`` and start or hot-handover when missing or running older code."""
        if self._work is not None and self._work.is_alive():
            return "busy"
        try:
            answer = ping(target.data_home, lock_root=target.lock_root, timeout=PING_TIMEOUT)
        except Unreachable:
            answer = None

        if answer is not None:
            if answer.get("draining"):
                return "draining"
            wanted_hash = hub_version.code_hash(target.release)
            running_hash = str(answer.get("code_hash") or "")
            running_port = int(answer.get("port") or 0)
            if (running_hash and running_hash != wanted_hash) or (
                target.cfg.port > 0 and running_port and running_port != target.cfg.port
            ):
                self._run_async(self._replace, target, answer)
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

    def _replace(self, target: HubTarget, answer: dict) -> None:
        self._say(
            f"pid={answer.get('pid')} handover {answer.get('code_hash')} -> {hub_version.code_hash(target.release)}"
        )
        try:
            request_drain(target.data_home, lock_root=target.lock_root, reason="upgrade")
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
    managed: bool = True,
) -> threading.Thread | None:
    """Bridge-side fallback watcher keeping ``covey-hub`` alive when an older Manager has not restarted."""
    if not managed:
        return None
    env = os.environ if environ is None else environ
    resolved_home = Path(data_home).expanduser().resolve()
    target = HubTarget(
        data_home=resolved_home,
        data_key=local_paths.data_key(resolved_home),
        release=RELEASE,
        python=sys.executable,
        lock_root=lock_root,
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
    lock_root = args.lock_root or None

    if args.command == "serve":
        return asyncio.run(serve_async(data_home, lock_root=lock_root))

    if args.command == "pair":
        store = auth_store.AuthStore(data_home)
        token, pair_path = store.issue_pair_token()
        cfg = resolve_hub_config()
        url = f"http://{cfg.host}:{cfg.port}/pair?token={token}"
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
