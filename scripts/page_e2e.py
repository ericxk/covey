#!/usr/bin/env python3
"""Covey 2.0 task-line acceptance bench and high-load performance regression gate.

    <playwright-python> -B scripts/page_e2e.py e2e --target old --build /absolute/covey-web --out /absolute/out [--runs 3]
    <playwright-python> -B scripts/page_e2e.py e2e --target v2 --build /absolute/web --out /absolute/out [--runs 3]
    python3 -B scripts/page_e2e.py perf --out /absolute/out [--records 18700] [--enforce-gates]
    <playwright-python> -B scripts/page_e2e.py all --build /absolute/covey-web --out /absolute/out
    python3 -B scripts/page_e2e.py compare --before base.json --after after.json [--json]
    python3 -B scripts/page_e2e.py cleanup [--scratch-dir /var/tmp]

For ``e2e`` / ``all``, use the Playwright-equipped Python returned by
``covey.core.browser_env.playwright_python()`` so Chromium matches the installed revision.

``--target`` picks the page: ``old`` is the self-hosted web server's (``--build`` holds its built
``dist-selfhost``), ``v2`` is Covey 2.0's, served by ``covey_hub`` from the page database (``--build``
holds ``dist-v2``, made by ``npm run build:v2`` in ``web/``). Both go through the same trials, so their
reports compare; ``v2`` adds the hub handing over and the notice shown while the Bridge is gone.

Runs completely isolated real processes (the target's web side, Bridge in local web-only core mode,
detached task runners with a deterministic stream-json CLI fixture, local-mode state services, and an
ephemeral headless Chromium browser) on a host-local non-tmpfs directory (default ``/var/tmp``) so
``covey.core.local_paths`` never falls back to the real ``$HOME`` or ``~/.cache/covey``. Every spawned
process group and any detached runner recorded under the scratch state directory is terminated on exit
and guarded by a pipe-EOF reaper plus startup orphan sweep so even ``SIGKILL`` leaves zero orphans.
"""
from __future__ import annotations

import argparse
import collections
from collections.abc import Iterable
import contextlib
import dataclasses
import datetime as dt
import http.server
import json
import os
import pwd
import random
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))
if str(REPO / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO / "scripts"))

import bridge_timing as bt  # noqa: E402

UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36"
)
FAKE_MODEL = "claude-fable-5"
# What the sandbox's processes run on: as the service does, not the environment that has Playwright this script needs itself.
PYTHON = getattr(sys, "_base_executable", None) or sys.executable
SETTLED_AFTER_S = 8.0
SHOWN_WITHIN_S = 90.0  # A slow stop, receipt or answer is a sample and shows in the percentiles; past this it never came.
TAG_RE = re.compile(r"\\?\[E2E:(?P<kind>[a-z_]+)(?::(?P<arg>[^\]\\]+))?\\?\]")

# Redline thresholds aligned with Covey 2.0 blueprint performance & E2E targets.
PERF_GATES = {
    "write_hook_busy4_p99_us": 100.0,        # < 0.1 ms (100 us) on write thread under 4 busy threads
    "incremental_reconcile_busy4_max_ms": 500.0,  # < 0.5 s (500 ms) under 4 busy threads
    "full_chunk_busy2_max_ms": 1000.0,       # single 200-row chunk stays bounded under load
}
E2E_TARGETS = {
    "stop_p50_ms": 2500.0,
    "stop_p90_ms": 5000.0,
    "say_enqueue_p50_ms": 1000.0,
    "say_enqueue_p90_ms": 3000.0,
    "say_accept_p50_ms": 300.0,
    "say_accept_p90_ms": 1000.0,
    "answer_accept_p50_ms": 300.0,
    "answer_converged_p50_ms": 2000.0,
    "finish_display_p50_ms": 1000.0,
    "finish_display_p90_ms": 3000.0,
}
OFFLINE_STOP_TARGETS = {"offline_stop_p50_ms": 2500.0, "offline_stop_p90_ms": 5000.0}  # v2 alone: no Bridge runs at the click.


def free_port() -> int:
    """Reserve an unused loopback TCP port on 127.0.0.1."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def summarize(values, unit: str = "ms") -> dict | None:
    """Return ``{n, p50, p90, p99, max, unit}`` for numeric samples, or None when empty."""
    got = bt.percentiles(values)
    if got is None:
        return None
    return {**got, "unit": unit}


MANIFEST_NAME = "e2e-manifest.json"
HOST_SETTINGS = ("COVEY_", "LARK_BRIDGE_", "LARK_CLAUDE_")  # Variables of the host's own Covey: a sandbox gets none of them.
COMPILE_WITHIN_S = 300.0
SCRATCH_PREFIXES = ("covey-page-e2e-", "covey-page-perf-", "covey-page-home-")


def host_snapshot() -> dict:
    """Capture host load average and current git HEAD commit for baseline reproducibility."""
    load1, load5, load15 = os.getloadavg()
    commit = ""
    try:
        done = subprocess.run(
            ["git", "-C", str(REPO), "rev-parse", "--short=9", "HEAD"],
            capture_output=True, text=True, timeout=5, check=False,
        )
        if done.returncode == 0:
            commit = done.stdout.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        commit = f"unknown:{type(exc).__name__}"
    return {
        "commit": commit,
        "timestamp": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "loadavg": [round(load1, 2), round(load5, 2), round(load15, 2)],
        "python": sys.version.split()[0],
    }


def _is_local_disk(path: Path) -> bool:
    """Whether ``path`` lives on a host-local writable non-tmpfs, non-noexec filesystem."""
    from covey.state import fs

    info = fs.inspect(path)
    return info.tier == "local" and info.writable and not info.readonly and not info.noexec


def compiled_prefix(scratch: Path, guard: ProcessGuard) -> dict[str, str]:
    """The environment that gives the sandbox's processes compiled code, as a deployed release has it in place
    (scripts/precompile_release.py). They run with -B: from a bare checkout each one would compile all it imports again,
    and that would be timed as Covey's own work."""
    if (REPO / "covey" / "app" / "__pycache__" / f"unified.{sys.implementation.cache_tag}.pyc").is_file():
        return {}
    env = {"PYTHONPYCACHEPREFIX": str(scratch / "pycache")}
    parts = [REPO / "bin", REPO / "scripts", *(path for path in (REPO / "covey").iterdir() if path.name != "app"),
             *(REPO / "covey" / "app").iterdir()]
    jobs = [guard.spawn(f"compile-{i}", [PYTHON, "-m", "compileall", "-q", *map(str, parts[i::4])], env={**os.environ, **env})
            for i in range(4)]
    try:
        for job in jobs:
            job.wait(timeout=COMPILE_WITHIN_S)  # A file that does not compile fails where it is imported.
    finally:
        for job in jobs:
            guard.stop_group(job)
    return env


def _local_disk_base(preferred: Path | None = None) -> Path:
    """Pick a host-local non-tmpfs directory (preferring ``/var/tmp``) so ``local_paths`` never falls back to real HOME."""
    candidates: list[Path] = []
    if preferred is not None:
        candidates.append(preferred)
    candidates.extend([Path("/var/tmp"), Path(tempfile.gettempdir())])
    for cand in candidates:
        if cand.is_dir() and _is_local_disk(cand):
            return cand
    return preferred if preferred is not None else Path(tempfile.gettempdir())


def _real_passwd_home() -> Path | None:
    try:
        pw_dir = pwd.getpwuid(os.getuid()).pw_dir
    except (KeyError, OSError):
        return None
    return Path(pw_dir).resolve() if pw_dir else None


@contextlib.contextmanager
def _scoped_environ(updates: dict[str, str | None]):
    """Temporarily apply ``updates`` (None removes the key) to ``os.environ`` and restore every touched key on exit."""
    saved = {key: os.environ.get(key) for key in updates}
    for key, value in updates.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
    try:
        yield
    finally:
        for key, prev in saved.items():
            if prev is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = prev


def _isolated_home_dirs(home_root: Path) -> dict[str, Path]:
    """Create owner-only isolated HOME and XDG directories under ``home_root``."""
    dirs = {
        "home": home_root / "home",
        "xdg_state": home_root / "xdg-state",
        "xdg_cache": home_root / "xdg-cache",
        "xdg_config": home_root / "xdg-config",
        "xdg_data": home_root / "xdg-data",
    }
    for folder in dirs.values():
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(folder, 0o700)
    return dirs


def _assert_isolated_local_roots(env_map: dict[str, str], expected_root: Path) -> None:
    """Verify ``covey.core.local_paths`` resolves cache/state roots inside ``expected_root`` and off real ``$HOME``."""
    from covey.core import local_paths

    roots = local_paths.resolve_local_roots(environ=env_map, probe_write=False)
    expected = expected_root.resolve()
    real_home = _real_passwd_home()
    for label, resolved in (("cache_root", roots.cache_root), ("state_root", roots.state_root)):
        res = resolved.resolve()
        if not res.is_relative_to(expected):
            raise RuntimeError(f"isolation guard failed: {label}={res} escaped {expected}")
        if real_home is not None and res.is_relative_to(real_home):
            raise RuntimeError(f"isolation guard failed: {label}={res} points inside real home {real_home}")


def process_rss_mb(pid: int) -> float | None:
    """Read Linux ``/proc/<pid>/status`` VmRSS in MiB; None when unavailable."""
    try:
        for line in Path(f"/proc/{pid}/status").read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("VmRSS:"):
                return round(int(line.split()[1]) / 1024.0, 2)
    except (OSError, ValueError, IndexError):
        return None
    return None


def _pid_alive(pid: int) -> bool:
    if pid <= 1:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        stat_txt = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        rparen = stat_txt.rfind(")")
        if rparen != -1 and stat_txt[rparen + 2:rparen + 3] == "Z":
            return False
    except OSError:
        pass
    return True


def _proc_start_ticks(pid: int) -> int | None:
    try:
        stat_txt = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        rparen = stat_txt.rfind(")")
        if rparen == -1:
            return None
        fields = stat_txt[rparen + 2:].split()
        return int(fields[19]) if len(fields) > 19 else None
    except (OSError, ValueError):
        return None


def _parse_ticks(value) -> int | None:
    """Parse a procfs ``start_ticks`` value stored as either an ``int`` or a decimal ``str``."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        text = value.strip()
        if text.isdigit():
            return int(text)
    return None


def _ticks_match(pid: int, expected_ticks) -> bool:
    """Return True when ``pid`` still matches ``expected_ticks`` (or no tick expectation was recorded)."""
    expected = _parse_ticks(expected_ticks)
    if expected is None:
        return True
    actual = _proc_start_ticks(pid)
    return actual is not None and actual == expected


def processes_naming(roots: Iterable[Path]) -> list[dict]:
    """Live processes, other than this one, whose command line or environment names one of ``roots``, links resolved or not."""
    marks = {os.fsencode(str(path)) for root in roots for path in (root, root.resolve())}
    found = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit() or int(entry.name) == os.getpid():
            continue
        try:
            argv = (entry / "cmdline").read_bytes()
            environ = (entry / "environ").read_bytes()
        except OSError:  # Gone meanwhile, or another account's.
            continue
        if any(mark in argv or mark in environ for mark in marks) and _pid_alive(int(entry.name)):
            found.append({"pid": int(entry.name),
                          "argv": textwrap.shorten(argv.replace(b"\0", b" ").decode("utf-8", "replace"), 300, placeholder="…")})
    return found


def kill_processes_naming(roots: Iterable[Path]) -> list[int]:
    """SIGKILL what still names a sandbox's directories once its groups were told to stop: its browser, which the browser
    driver starts in a group of its own that no manifest lists. Returns the pids."""
    roots, killed = list(roots), []
    for _ in range(5):  # A process may start another while it is being killed.
        named = processes_naming(roots)
        for row in named:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(row["pid"], signal.SIGKILL)
                killed.append(row["pid"])
        if not named:
            break
        time.sleep(0.1)
    return sorted(set(killed))


def audit_leftovers(roots: Iterable[Path], port: int, timeout_s: float = 5.0) -> dict:
    """What a sandbox left behind once its cleanup is over: processes that still name one of ``roots``, and whether ``port``
    still takes connections. A process told to stop gets ``timeout_s`` to be gone."""
    roots = list(roots)
    deadline = time.monotonic() + timeout_s
    left = processes_naming(roots)
    while left and time.monotonic() < deadline:
        time.sleep(0.2)
        left = processes_naming(roots)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(1.0)
        listening = sock.connect_ex(("127.0.0.1", port)) == 0
    return {"leftover_processes": left, "port_still_listening": listening}


def left_behind(cleanup: dict) -> int:
    """How many processes and ports a sandbox's cleanup report (``IsolatedEnv.close``) says outlived it."""
    return len(cleanup["survivors"]) + len(cleanup["leftover_processes"]) + int(cleanup["port_still_listening"])


def _terminate_group_pid(pid: int, expected_ticks=None, grace_s: float = 3.0) -> bool:
    """Safely terminate process group ``pid`` if alive and verified by ``expected_ticks``."""
    if not isinstance(pid, int) or pid <= 1 or not _pid_alive(pid):
        return False
    if not _ticks_match(pid, expected_ticks):
        return False
    for sig in (signal.SIGTERM,):
        try:
            os.killpg(pid, sig)
        except ProcessLookupError:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(pid, sig)
        except PermissionError:
            return False
    deadline = time.monotonic() + grace_s
    while time.monotonic() < deadline and _pid_alive(pid):
        time.sleep(0.05)
    if _pid_alive(pid) and _ticks_match(pid, expected_ticks):
        try:
            os.killpg(pid, signal.SIGKILL)
        except ProcessLookupError:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(pid, signal.SIGKILL)
        except PermissionError:
            pass
    return True


def sweep_detached_runners_in(state_dir: Path | None) -> list[int]:
    """Terminate any detached task runner recorded under ``<state>/runs/*/runner.json`` with tick verification."""
    if state_dir is None:
        return []
    runs_dir = state_dir / "runs"
    if not runs_dir.is_dir():
        return []
    swept: list[int] = []
    for runner_file in runs_dir.glob("*/runner.json"):
        try:
            info = json.loads(runner_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(info, dict):
            continue
        pid = info.get("pid")
        if _terminate_group_pid(pid, info.get("start_ticks"), grace_s=3.0):
            swept.append(pid)
    return swept


def sweep_manifest(manifest_path: Path, remove_scratch: bool = True) -> dict:
    """Terminate all process groups and detached runners recorded in ``manifest_path`` and remove scratch dirs."""
    try:
        info = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"manifest": str(manifest_path), "groups_swept": [], "detached_swept": [], "named_killed": [], "removed": False}
    if not isinstance(info, dict):
        return {"manifest": str(manifest_path), "groups_swept": [], "detached_swept": [], "named_killed": [], "removed": False}
    groups_swept: list[int] = []
    for grp in reversed(info.get("groups") or []):
        if not isinstance(grp, dict):
            continue
        pgid = grp.get("pgid")
        if _terminate_group_pid(pgid, grp.get("start_ticks"), grace_s=2.5):
            groups_swept.append(pgid)
    raw_state = info.get("state_dir")
    state_dir = Path(raw_state) if isinstance(raw_state, str) and raw_state else None
    detached_swept = sweep_detached_runners_in(state_dir)
    if state_dir is not None:
        time.sleep(0.25)
        for pid in sweep_detached_runners_in(state_dir):
            if pid not in detached_swept:
                detached_swept.append(pid)
    own_dirs = [Path(item) for item in (info.get("scratch"), *(info.get("extra_dirs") or [])) if isinstance(item, str) and item]
    named_killed = kill_processes_naming(own_dirs)
    with contextlib.suppress(OSError):
        manifest_path.unlink()
    removed = False
    if remove_scratch and not info.get("keep_scratch"):
        for extra in info.get("extra_dirs") or []:
            if isinstance(extra, str) and extra:
                shutil.rmtree(extra, ignore_errors=True)
        raw_scratch = info.get("scratch")
        if isinstance(raw_scratch, str) and raw_scratch and Path(raw_scratch).is_dir():
            shutil.rmtree(raw_scratch, ignore_errors=True)
            removed = True
    return {
        "manifest": str(manifest_path),
        "groups_swept": groups_swept,
        "detached_swept": detached_swept,
        "named_killed": named_killed,
        "removed": removed,
    }


def sweep_stale_orphans(search_roots: Iterable[Path] | None = None) -> list[dict]:
    """Scan local scratch roots for leftover manifests whose owner died abruptly (e.g. ``SIGKILL``) and clean them."""
    candidates: list[Path] = [Path("/var/tmp"), Path(tempfile.gettempdir()), Path("/dev/shm")]
    if search_roots is not None:
        candidates.extend(Path(p) for p in search_roots if p is not None)
    seen: set[str] = set()
    swept: list[dict] = []
    for root in candidates:
        if not root.is_dir():
            continue
        key = str(root.resolve())
        if key in seen:
            continue
        seen.add(key)
        try:
            entries = list(root.iterdir())
        except OSError:
            continue
        for entry in entries:
            if not entry.is_dir() or not entry.name.startswith(SCRATCH_PREFIXES):
                continue
            manifest = entry / MANIFEST_NAME
            if not manifest.is_file():
                continue
            try:
                info = json.loads(manifest.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(info, dict):
                continue
            owner_pid = info.get("owner_pid")
            owner_ticks = info.get("owner_start_ticks")
            owner_alive = (
                isinstance(owner_pid, int)
                and owner_pid > 1
                and _pid_alive(owner_pid)
                and _ticks_match(owner_pid, owner_ticks)
            )
            if owner_alive:
                continue
            swept.append(sweep_manifest(manifest, remove_scratch=True))
    return swept


def run_reaper(manifest_path: str) -> int:
    """Block on stdin pipe from parent; if parent vanishes without sending ``OK`` (e.g. ``SIGKILL``), sweep orphans."""
    data = b""
    try:
        data = sys.stdin.buffer.read()
    except OSError:
        pass
    if data.strip() == b"OK":
        return 0
    path = Path(manifest_path)
    if path.is_file():
        sweep_manifest(path, remove_scratch=True)
    return 0


@dataclasses.dataclass
class ManagedGroup:
    label: str
    proc: subprocess.Popen
    pgid: int
    start_ticks: int | None = None


class ProcessGuard:
    """Track every spawned process group and detached task runner, guaranteeing clean teardown even after ``SIGKILL``."""

    def __init__(self, state_dir: Path | None = None, *, manifest_path: Path | None = None,
                 scratch_dir: Path | None = None, keep_scratch: bool = False) -> None:
        self.state_dir = state_dir
        self.manifest_path = manifest_path
        self.scratch_dir = scratch_dir
        self.keep_scratch = keep_scratch
        self._groups: list[ManagedGroup] = []
        self._extra_dirs: list[str] = []
        self._lock = threading.Lock()
        self._reaper_proc: subprocess.Popen | None = None
        self._reaper_wfd: int | None = None

    def add_cleanup_dir(self, path: Path) -> None:
        with self._lock:
            item = str(path)
            if item not in self._extra_dirs:
                self._extra_dirs.append(item)
            self._write_manifest_locked()

    def _write_manifest_locked(self) -> None:
        if self.manifest_path is None:
            return
        payload = {
            "owner_pid": os.getpid(),
            "owner_start_ticks": _proc_start_ticks(os.getpid()),
            "state_dir": str(self.state_dir) if self.state_dir is not None else "",
            "scratch": str(self.scratch_dir) if self.scratch_dir is not None else "",
            "keep_scratch": self.keep_scratch,
            "extra_dirs": list(self._extra_dirs),
            "groups": [
                {"label": g.label, "pgid": g.pgid, "start_ticks": g.start_ticks}
                for g in self._groups
            ],
        }
        tmp = self.manifest_path.with_suffix(".tmp")
        with contextlib.suppress(OSError):
            self.manifest_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.manifest_path)

    def start_reaper(self) -> None:
        """Launch a zero-CPU pipe-EOF watchdog that sweeps all tracked children if this process is killed with SIGKILL."""
        if self.manifest_path is None or self._reaper_proc is not None:
            return
        with self._lock:
            self._write_manifest_locked()
        r_fd, w_fd = os.pipe()
        try:
            proc = subprocess.Popen(
                [PYTHON, "-B", str(Path(__file__).resolve()), "_reaper", str(self.manifest_path)],
                stdin=r_fd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                close_fds=True,
            )
        except Exception:
            os.close(r_fd)
            os.close(w_fd)
            raise
        os.close(r_fd)
        self._reaper_proc = proc
        self._reaper_wfd = w_fd

    def _stop_reaper(self) -> None:
        wfd, self._reaper_wfd = self._reaper_wfd, None
        proc, self._reaper_proc = self._reaper_proc, None
        if wfd is not None:
            with contextlib.suppress(OSError):
                os.write(wfd, b"OK\n")
            with contextlib.suppress(OSError):
                os.close(wfd)
        if proc is not None:
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=5.0)
            if proc.poll() is None:
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(proc.pid, signal.SIGKILL)
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=2.0)

    def spawn(self, label: str, argv: list[str], *, cwd: Path | None = None,
              env: dict[str, str] | None = None, log_path: Path | None = None) -> subprocess.Popen:
        stdout_handle = open(log_path, "ab") if log_path is not None else subprocess.DEVNULL
        try:
            proc = subprocess.Popen(
                argv,
                cwd=str(cwd) if cwd is not None else None,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=stdout_handle,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                close_fds=True,
            )
        finally:
            if log_path is not None:
                stdout_handle.close()
        pgid = proc.pid
        ticks = _proc_start_ticks(pgid)
        with self._lock:
            self._groups.append(ManagedGroup(label=label, proc=proc, pgid=pgid, start_ticks=ticks))
            self._write_manifest_locked()
        return proc

    def stop_group(self, proc: subprocess.Popen, grace_s: float = 8.0) -> None:
        pgid = proc.pid
        if proc.poll() is None:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(pgid, signal.SIGTERM)
            deadline = time.monotonic() + grace_s
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    break
                time.sleep(0.05)
        if proc.poll() is None:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(pgid, signal.SIGKILL)
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=3.0)
        # Signal the process group one final time in case a grandchild outlived the leader.
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(pgid, signal.SIGKILL)
        with self._lock:
            self._groups = [g for g in self._groups if g.pgid != pgid]
            self._write_manifest_locked()

    def sweep_detached_runners(self, state_dir: Path | None = None) -> list[int]:
        """Terminate any detached task runner recorded under ``<state>/runs/*/runner.json``."""
        return sweep_detached_runners_in(state_dir or self.state_dir)

    def cleanup(self) -> dict:
        """Stop all registered process groups and detached runners; report any stubborn survivors."""
        with self._lock:
            groups = list(reversed(self._groups))
            self._groups.clear()
        for item in groups:
            self.stop_group(item.proc)
        swept = self.sweep_detached_runners()
        if self.manifest_path is not None:
            with contextlib.suppress(OSError):
                self.manifest_path.unlink()
        self._stop_reaper()
        survivors = [item.pgid for item in groups if _pid_alive(item.pgid)]
        return {"groups_stopped": len(groups), "detached_swept": swept, "survivors": survivors}


def told_file(events_file: Path, marker: str) -> Path:
    """The file whose appearance ends the task sent as ``[E2E:finish_told:<marker>]``."""
    return events_file.with_name(f"told-{marker}")


def _append_event(events_file: Path | None, payload: dict) -> None:
    if events_file is None:
        return
    line = json.dumps(payload, ensure_ascii=False) + "\n"
    with open(events_file, "a", encoding="utf-8") as handle:
        handle.write(line)
        handle.flush()


def _extract_user_text(row: dict) -> str:
    content = (row.get("message") or {}).get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [str(part.get("text") or "") for part in content if isinstance(part, dict) and part.get("type") == "text"]
        return "\n".join(parts)
    return ""


def run_fake_cli(events_path: str = "", extra_argv: list[str] | None = None) -> int:
    """Deterministic Claude stream-json CLI fixture driven by ``[E2E:<kind>[:arg]]`` tags in prompts."""
    events_file = Path(events_path) if events_path else None
    stop_requested = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop_requested.set())
    signal.signal(signal.SIGINT, lambda *_: stop_requested.set())

    # Match real Claude CLI session semantics: keep --resume's session id, or mint a fresh UUID for a new session.
    session_id = ""
    extra = list(extra_argv or ())
    for idx, tok in enumerate(extra):
        if tok == "--resume" and idx + 1 < len(extra) and extra[idx + 1]:
            session_id = extra[idx + 1]
            break
        if tok.startswith("--resume="):
            session_id = tok.split("=", 1)[1]
            break
    if not session_id:
        session_id = str(uuid.uuid4())

    def emit(obj: dict) -> None:
        print(json.dumps(obj, ensure_ascii=False), flush=True)

    def finish_turn(turn_idx: int, text: str, tag: str) -> None:
        emit({
            "type": "assistant",
            "session_id": session_id,
            "uuid": f"asst-{turn_idx}",
            "message": {"id": f"asst-{turn_idx}", "content": [{"type": "text", "text": text}]},
        })
        _append_event(events_file, {
            "event": "cli_result",
            "tag": tag,
            "turn": turn_idx,
            "mono": time.monotonic(),
            "wall": time.time(),
            "pid": os.getpid(),
        })
        emit({
            "type": "result",
            "session_id": session_id,
            "uuid": f"res-{turn_idx}",
            "subtype": "success",
            "is_error": False,
            "result": text,
            "terminal_reason": "completed",
        })
        emit({"type": "system", "subtype": "session_state_changed", "session_id": session_id, "state": "idle"})

    turn = 0
    pending_ask_tag = "ask"
    question_payload = {
        "questions": [
            {
                "question": "本次验收基线采用哪套架构路线？",
                "header": "架构路线",
                "multiSelect": False,
                "options": [
                    {"label": "标准路线（推荐）", "description": "走标准路径；不选它会导致多跑一轮额外复核并增加等待代价"},
                    {"label": "严格路线", "description": "多跑一轮交叉复核，整体耗时和成本会增加"},
                ],
            }
        ]
    }
    for raw_line in sys.stdin:
        if stop_requested.is_set():
            return 143
        raw_line = raw_line.strip()
        if not raw_line:
            continue
        row = json.loads(raw_line)
        rtype = row.get("type")
        if rtype == "control_request":
            emit({
                "type": "control_response",
                "response": {
                    "subtype": "success",
                    "request_id": row["request_id"],
                    "response": {
                        "claude_code_version": "2.1.300",
                        "models": [{
                            "value": FAKE_MODEL,
                            "displayName": "Claude Fable 5",
                            "supportsEffort": True,
                            "supportedEffortLevels": ["low", "medium", "high", "xhigh"],
                        }],
                    },
                },
            })
            continue
        if rtype == "control_response":
            inner = (row.get("response") or {}).get("response") or {}
            if inner.get("behavior") == "deny":
                emit({
                    "type": "user",
                    "session_id": session_id,
                    "message": {"content": [{"type": "tool_result", "tool_use_id": "ask-e2e-1", "is_error": True,
                                             "content": str(inner.get("message") or "denied")}]},
                })
                finish_turn(turn, f"问题卡被退回：{inner.get('message') or 'denied'}", "ask_denied")
                continue
            _append_event(events_file, {
                "event": "question_answered",
                "tag": pending_ask_tag,
                "mono": time.monotonic(),
                "wall": time.time(),
                "pid": os.getpid(),
            })
            emit({
                "type": "user",
                "session_id": session_id,
                "message": {"content": [{"type": "tool_result", "tool_use_id": "ask-e2e-1", "content": "answered"}]},
            })
            finish_turn(turn, f"已按你的选择完成验收处理（{pending_ask_tag}）。", pending_ask_tag)
            continue
        if rtype != "user":
            continue
        turn += 1
        text = _extract_user_text(row)
        matches = list(TAG_RE.finditer(text))
        match = matches[-1] if matches else None
        kind = match["kind"] if match else "finish"
        arg = (match["arg"] or "").strip("\\") if match else ""
        if turn == 1:
            emit({"type": "system", "subtype": "init", "session_id": session_id, "model": FAKE_MODEL})
        emit({**row, "session_id": session_id, "isReplay": True})
        emit({"type": "system", "subtype": "session_state_changed", "session_id": session_id, "state": "running"})

        if kind == "hold":
            emit({
                "type": "assistant",
                "session_id": session_id,
                "uuid": f"step-{turn}",
                "message": {
                    "id": f"step-{turn}",
                    "content": [{"type": "tool_use", "id": f"tool-{turn}", "name": "Bash", "input": {"command": "e2e-hold"}}],
                },
            })
            _append_event(events_file, {
                "event": "cli_running",
                "tag": arg or "hold",
                "turn": turn,
                "mono": time.monotonic(),
                "wall": time.time(),
                "pid": os.getpid(),
            })
            hold_num = arg.split(":", 1)[0]
            deadline = time.monotonic() + (float(hold_num) if hold_num.replace(".", "", 1).isdigit() else 60.0)
            while not stop_requested.is_set() and time.monotonic() < deadline:
                time.sleep(0.05)
            return 143 if stop_requested.is_set() else 0

        if kind == "ask":
            pending_ask_tag = f"ask:{arg or turn}"
            emit({
                "type": "assistant",
                "session_id": session_id,
                "uuid": f"pre-ask-{turn}",
                "message": {
                    "id": f"pre-ask-{turn}",
                    "content": [{"type": "text", "text": "已完成初步分析，默认建议走标准档，请确认下方选项。"}],
                },
            })
            emit({
                "type": "assistant",
                "session_id": session_id,
                "uuid": f"ask-msg-{turn}",
                "message": {
                    "id": f"ask-msg-{turn}",
                    "content": [{"type": "tool_use", "id": "ask-e2e-1", "name": "AskUserQuestion", "input": question_payload}],
                },
            })
            emit({
                "type": "control_request",
                "request_id": f"req-ask-{turn}",
                "request": {
                    "subtype": "can_use_tool",
                    "tool_name": "AskUserQuestion",
                    "tool_use_id": "ask-e2e-1",
                    "input": question_payload,
                },
            })
            _append_event(events_file, {
                "event": "question_asked",
                "tag": pending_ask_tag,
                "turn": turn,
                "mono": time.monotonic(),
                "wall": time.time(),
                "pid": os.getpid(),
            })
            continue

        # finish_told ends once ``told_file`` is there; finish after the milliseconds its argument begins with.
        told = told_file(events_file, arg) if kind == "finish_told" else None
        delay_part = arg.split(":", 1)[0]
        delay_ms = float(delay_part) if delay_part.replace(".", "", 1).isdigit() else 150.0 if told is None else 120_000.0
        emit({
            "type": "assistant",
            "session_id": session_id,
            "uuid": f"work-{turn}",
            "message": {
                "id": f"work-{turn}",
                "content": [{"type": "tool_use", "id": f"tool-{turn}", "name": "Bash", "input": {"command": "e2e-work"}}],
            },
        })
        deadline = time.monotonic() + delay_ms / 1000.0
        while not stop_requested.is_set() and time.monotonic() < deadline and not (told is not None and told.exists()):
            time.sleep(0.02)
        if stop_requested.is_set():
            return 143
        emit({
            "type": "user",
            "session_id": session_id,
            "message": {"content": [{"type": "tool_result", "tool_use_id": f"tool-{turn}", "content": "ok"}]},
        })
        finish_turn(turn, f"基线任务已完成（{kind}:{arg or 'default'}）。", f"{kind}:{arg}")
    return 0


def _log_tail(path: Path, skip: int = 0, chars: int = 2000) -> str:
    """The end of what ``path`` says after its first ``skip`` characters, with ``…`` in front when that is not all of it."""
    said = path.read_text(encoding="utf-8", errors="replace")[skip:] if path.is_file() else ""
    return said if len(said) <= chars else "…" + said[-chars:]


def _http_json(base: str, path: str, *, method: str = "GET", body: dict | None = None,
               headers: dict[str, str] | None = None, timeout: float = 20.0) -> tuple[int, dict, dict]:
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    req_headers = {"user-agent": UA, **(headers or {})}
    if data is not None:
        req_headers.setdefault("content-type", "application/json")
    req = urllib.request.Request(base + path, data=data, headers=req_headers, method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as resp:
        raw = resp.read(4 << 20).decode("utf-8", errors="replace")
        hdrs = {k.lower(): v for k, v in resp.headers.items()}
        parsed = json.loads(raw) if raw.strip() else {}
        return resp.status, hdrs, parsed if isinstance(parsed, dict) else {"data": parsed}


def _cookie_of(resp, name: str) -> str:
    for key, value in resp.headers.items():
        if key.lower() == "set-cookie" and value.startswith(name + "="):
            return value.split(";", 1)[0]
    raise RuntimeError(f"missing cookie {name} in selfhost auth response")


def selfhost_login(base: str, api_key: str) -> tuple[str, str]:
    """Authenticate an isolated browser session against the local self-hosted web workbench."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req1 = urllib.request.Request(
        base + "/api/auth/login-requests",
        method="POST",
        headers={"user-agent": UA, "x-covey-csrf": "1"},
    )
    with opener.open(req1, timeout=20) as resp1:
        login_req = json.loads(resp1.read().decode("utf-8"))
        waiting_cookie = _cookie_of(resp1, "covey_login")
    _http_json(
        base,
        "/openapi/sync/upsert",
        method="POST",
        headers={"authorization": f"Bearer {api_key}"},
        body={
            "items": [{
                "type": "login",
                "key": login_req["id"],
                "rev": "e2e-approved",
                "data": {"decision": "approved", "decided_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())},
            }]
        },
    )
    req2 = urllib.request.Request(
        base + f"/api/auth/login-requests/{login_req['id']}",
        method="GET",
        headers={"user-agent": UA, "cookie": waiting_cookie},
    )
    with opener.open(req2, timeout=20) as resp2:
        name, _, val = _cookie_of(resp2, "covey_session").partition("=")
    return name, val


def _seed_isolated_state(state_dir: Path, topic_id: str, workdir: Path) -> str:
    """Initialize local web-only owner identity, cached Claude catalog, and one seeded topic."""
    from covey.core import local_paths, owner_identity
    from covey.core.history_storage import append_history
    from covey.core.state import write_json, write_private_text

    ident = owner_identity.ensure_local_identity(state_dir)
    chat_id = ident.primary_space
    now = time.time()
    catalog_doc = {
        "updated_at": now,
        "models": {
            FAKE_MODEL: {
                "display_name": "Claude Fable 5",
                "levels": ["low", "medium", "high", "xhigh"],
                "default": "high",
            }
        },
    }
    for path in (
        state_dir / "launch-models" / "claude.json",
        local_paths.state_cache_file(state_dir, "launch-models", "claude.json", for_write=True),
    ):
        write_private_text(path, json.dumps(catalog_doc, ensure_ascii=False))
    write_json(state_dir / "launch-defaults.json", {"model_choice": f"claude:{FAKE_MODEL}", "effort": "high"})
    topic_dir = state_dir / "topics" / topic_id
    topic_dir.mkdir(parents=True, exist_ok=True)
    write_json(topic_dir / "topic.json", {
        "schema_version": 1,
        "topic_id": topic_id,
        "chat_id": chat_id,
        "harness_id": "claude",
        "binding_revision": 1,
        "model": FAKE_MODEL,
        "effort": "high",
        "topic_number": 1,
        "workdir": str(workdir),
        "workspace_name": "e2e-work",
        "origin": {"title": "Covey 2.0 验收基线话题"},
        "created_at": now - 60,
        "updated_at": now - 60,
    })
    append_history(topic_dir / "history.jsonl", "user", "初始化验收基线话题", {"message_id": "e2e-seed-1"})
    append_history(topic_dir / "history.jsonl", "assistant", "验收基线话题已就绪。", {"message_id": "e2e-seed-2", "job_id": 1})
    write_json(state_dir / "jobs" / "e2e-seed-1.json", {
        "schema_version": 1,
        "revision": 1,
        "key": "e2e-seed-1",
        "message_id": "e2e-seed-1",
        "job_id": 1,
        "topic_id": topic_id,
        "chat_id": chat_id,
        "harness_id": "claude",
        "model": FAKE_MODEL,
        "status": "done",
        "execution_status": "done",
        "delivery_ok": True,
        "user_text": "初始化验收基线话题",
        "final_text": "验收基线话题已就绪。",
        "created_at": dt.datetime.fromtimestamp(now - 60, dt.timezone.utc).isoformat(timespec="seconds"),
        "updated_at": dt.datetime.fromtimestamp(now - 55, dt.timezone.utc).isoformat(timespec="seconds"),
        "started_at": now - 60,
        "finished_at": now - 55,
    })
    return chat_id


# The page database's directory comes from the account's home (covey/state/place.py reads no environment variable), so HOME
# alone does not keep it out of the real one: this sitecustomize, on PYTHONPATH, gives every Python child of the sandbox
# (Bridge, task runners, covey-hub, the state service) the sandbox's home as the account's.
ACCOUNT_HOME_SITE = """import os, pwd
_getpwuid = pwd.getpwuid
def getpwuid(uid):
    entry = _getpwuid(uid)
    return pwd.struct_passwd((*entry[:5], {home!r}, entry[6])) if uid == os.getuid() else entry
pwd.getpwuid = getpwuid
"""


class IsolatedEnv:
    """Manage one isolated self-hosted web workbench + page-database state service + local web-only Bridge + process guard.
    The Manager keeps that state service for every Bridge whichever page is used, and a task runner waits up to a second for
    it as it ends (``page_copy.stop``): without one, every task here would end that much later than it does in use."""

    target = "old"

    def __init__(self, build_dir: Path, scratch: Path, out_dir: Path, *, keep_scratch: bool = False) -> None:
        from covey.state import place

        self.build_dir = build_dir
        self.scratch = scratch
        self.out_dir = out_dir
        self.state_dir = scratch / "state"
        self.workdir = scratch / "work"
        self.lock_root = scratch / "lock"
        self._extra_cleanup: list[Path] = []
        if _is_local_disk(scratch):
            self.local_home_root = scratch
        else:
            # Ensure HOME and XDG roots live on a host-local non-tmpfs disk so local_paths never falls back to real HOME.
            self.local_home_root = Path(tempfile.mkdtemp(prefix="covey-page-home-", dir=str(_local_disk_base())))
            os.chmod(self.local_home_root, 0o700)
            self._extra_cleanup.append(self.local_home_root)
        if len(str(self.lock_root)) > 55:
            short_base = _local_disk_base()
            short_lock = Path(tempfile.mkdtemp(prefix="cvl-", dir=str(short_base)))
            os.chmod(short_lock, 0o700)
            self.lock_root = short_lock
            self._extra_cleanup.append(short_lock)
        self.data_home = scratch / "data"
        self.tmp_dir = scratch / "tmp"
        self.home_dir = self.local_home_root / "home"
        self.xdg_state = self.local_home_root / "xdg-state"
        self.xdg_cache = self.local_home_root / "xdg-cache"
        self.xdg_config = self.local_home_root / "xdg-config"
        self.home_vars = {
            "HOME": str(self.home_dir),
            "XDG_STATE_HOME": str(self.xdg_state),
            "XDG_CACHE_HOME": str(self.xdg_cache),
            "XDG_CONFIG_HOME": str(self.xdg_config),
            "XDG_DATA_HOME": str(self.local_home_root / "xdg-data"),
            "TMPDIR": str(self.tmp_dir),
        }
        self.bot_id = place.service_key(self.state_dir)
        self.page_dir = self.home_dir / ".local" / "state" / "covey" / "page" / self.bot_id
        self.page_socket = place.socket_path(str(self.lock_root), place.service_key(self.page_dir))
        self.site_dir = scratch / "site"
        self.claude_cfg = self.local_home_root / "claude_cfg"
        self.events_file = scratch / "fake-cli-events.jsonl"
        self.bridge_log = scratch / "bridge.log"
        self.server_log = scratch / "selfhost.log"
        self.state_log = scratch / "page-state.log"
        self.guard = ProcessGuard(
            state_dir=self.state_dir,
            manifest_path=scratch / MANIFEST_NAME,
            scratch_dir=scratch,
            keep_scratch=keep_scratch,
        )
        for extra in self._extra_cleanup:
            self.guard.add_cleanup_dir(extra)
        self.port = free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.api_key = "e2e-fake-key-" + os.urandom(12).hex()
        self.key_file = scratch / "web-openapi.key"
        self.web_cfg = scratch / "web.json"
        self.harness_cfg = scratch / "harnesses.json"
        self.topic_id = "e2e0" + "a" * 28
        self.cookie: tuple[str, str] = ("", "")
        self.server_proc: subprocess.Popen | None = None
        self.bridge_proc: subprocess.Popen | None = None
        self.chat_id = ""
        self.log_files = [self.bridge_log, self.server_log, self.state_log, self.events_file]
        self.compiled: dict[str, str] = {}

    def _built_page(self) -> Path:
        """What serves this target's page, out of ``build_dir``."""
        for cand in (
            self.build_dir / "dist-selfhost" / "server" / "selfhost" / "main.js",
            self.build_dir / "server" / "selfhost" / "main.js",
        ):
            if cand.is_file():
                return cand
        raise SystemExit(f"找不到自托管构建入口 main.js：{self.build_dir}")

    def sandbox_env(self) -> dict[str, str]:
        """The environment every process of the sandbox starts from, the browser too (it finds its own files through what
        ``_launch_browser`` adds): this account's, with its home and temporary files in here and no setting of the host's Covey."""
        return {**{key: value for key, value in os.environ.items() if not key.startswith(HOST_SETTINGS)}, **self.home_vars}

    def _bridge_env(self) -> dict[str, str]:
        env = self.sandbox_env()
        env.update({
            "PYTHONPATH": os.pathsep.join(filter(None, (str(self.site_dir), env.get("PYTHONPATH")))),
            "CLAUDE_CONFIG_DIR": str(self.claude_cfg),
            "COVEY_DATA_HOME": str(self.data_home),
            "COVEY_LOCK_ROOT": str(self.lock_root),
            "COVEY_WEB_CONFIG": str(self.web_cfg),
            "COVEY_EXTENSIONS": "",
            "COVEY_BUTLER": "0",
            "COVEY_PROJECTS": "0",
            "COVEY_MEMORY": "0",
            "COVEY_KNOWLEDGE": "0",
            "NO_PROXY": "127.0.0.1,localhost",
            "no_proxy": "127.0.0.1,localhost",
            "PYTHONUNBUFFERED": "1",
            **self.compiled,
        })
        return env

    def start(self) -> None:
        self._built_page()  # A missing build is said before anything starts.
        _isolated_home_dirs(self.local_home_root)
        for folder in (self.state_dir, self.workdir, self.lock_root, self.data_home, self.tmp_dir,
                       self.claude_cfg, self.site_dir, self.scratch / "db", self.scratch / "tls"):
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)
            os.chmod(folder, 0o700)
        (self.site_dir / "sitecustomize.py").write_text(ACCOUNT_HOME_SITE.format(home=str(self.home_dir)), encoding="utf-8")
        _assert_isolated_local_roots(self._bridge_env(), self.local_home_root)
        self.guard.start_reaper()
        self.compiled = compiled_prefix(self.scratch, self.guard)
        fake_cmd = shlex.join([PYTHON, "-B", str(Path(__file__).resolve()), "_fake_cli", str(self.events_file)])
        self.harness_cfg.write_text(json.dumps({
            "enabled_harnesses": ["claude"],
            "harnesses": {
                "claude": {
                    "args": ["--claude-cmd", fake_cmd, "--model", FAKE_MODEL, "--effort", "high"],
                }
            },
        }, ensure_ascii=False), encoding="utf-8")
        with self.as_own_environ():
            self.chat_id = _seed_isolated_state(self.state_dir, self.topic_id, self.workdir)
        self._start_page_db()
        self._start_page()
        self.start_bridge()
        self._wait_topic_synced(timeout_s=45.0)
        real_home = _real_passwd_home()
        if real_home is not None and (real_home / ".local" / "state" / "covey" / "page" / self.bot_id).exists():
            raise RuntimeError("isolation guard failed: the page database reached the account's real home")

    def as_own_environ(self):
        """This process itself in the sandbox's home, data and lock directories for the time of a ``with``."""
        return _scoped_environ({
            **{key: None for key in os.environ if key.startswith(HOST_SETTINGS)},
            **self.home_vars,
            "COVEY_DATA_HOME": str(self.data_home),
            "COVEY_LOCK_ROOT": str(self.lock_root),
            "COVEY_EXTENSIONS": "",
        })

    def _start_page_db(self) -> None:
        """The page database's state service, with the arguments ``covey/service/state_host.py`` starts it with."""
        from covey.state import client as state_client

        self.page_dir.mkdir(parents=True, mode=0o700)
        proc = self.guard.spawn(
            "page-state",
            [PYTHON, "-B", str(REPO / "bin" / "covey_state.py"), "serve",
             "--state-dir", str(self.page_dir), "--lock-root", str(self.lock_root)],
            env=self._bridge_env(), log_path=self.state_log,
        )

        def _warm() -> bool:
            if proc.poll() is not None:
                raise RuntimeError(f"page state service exited early rc={proc.returncode}:\n{_log_tail(self.state_log)}")
            try:
                return bool(state_client.ping(self.page_socket).get("warm"))
            except (state_client.Unreachable, state_client.Refused):
                return False

        _wait_condition(_warm, timeout_s=30.0, interval_s=0.05, label="page state service warm")

    def _start_page(self) -> None:
        """Start the processes that serve this target's page and sign the bench in to them."""
        self.key_file.write_text(self.api_key + "\n", encoding="utf-8")
        self.key_file.chmod(0o600)
        self.web_cfg.write_text(json.dumps({
            "base_url": self.base + "/openapi",
            "key_file": str(self.key_file),
            "push_seconds": 1.0,
            "poll_seconds": 0.5,
            "page_url": self.base + "/",
        }, ensure_ascii=False), encoding="utf-8")
        self.web_cfg.chmod(0o600)
        main_js = self._built_page()
        dist_dir = main_js.parents[2]
        server_env = {
            **self.sandbox_env(),
            "COVEY_WEB_HOST": "127.0.0.1",
            "COVEY_WEB_PORT": str(self.port),
            "COVEY_WEB_PARENT_PID": str(os.getpid()),
            "COVEY_WEB_DB_DIR": str(self.scratch / "db"),
            "COVEY_WEB_KEY_FILE": str(self.key_file),
            "COVEY_WEB_STATIC_DIR": str(dist_dir / "client"),
            "COVEY_WEB_TLS_DIR": str(self.scratch / "tls"),
            "DATABASE_URL": "",
            "NODE_ENV": "production",
        }
        self.server_proc = self.guard.spawn(
            "selfhost-web",
            ["node", str(main_js)],
            cwd=dist_dir.parent,
            env=server_env,
            log_path=self.server_log,
        )
        self._wait_healthz(timeout_s=240.0)
        self.cookie = selfhost_login(self.base, self.api_key)

    def _wait_healthz(self, timeout_s: float) -> None:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if self.server_proc is not None and self.server_proc.poll() is not None:
                raise RuntimeError(f"selfhost exited early rc={self.server_proc.returncode}:\n{_log_tail(self.server_log)}")
            try:
                status, _, body = _http_json(self.base, "/healthz", timeout=3.0)
                if status == 200 and body.get("ok") is True:
                    return
            except (OSError, urllib.error.URLError, ValueError):
                time.sleep(0.2)
        raise RuntimeError(f"selfhost /healthz timed out after {timeout_s}s:\n{_log_tail(self.server_log)}")

    def start_bridge(self) -> float:
        """Start (or restart) the real Bridge process and return monotonic time when startup completed."""
        marker_pos = self.bridge_log.stat().st_size if self.bridge_log.is_file() else 0
        argv = [
            PYTHON, "-B", str(REPO / "bin" / "covey_bridge.py"),
            "--harness", "unified",
            "--state-dir", str(self.state_dir),
            "--workdir", str(self.workdir),
            "--harness-config", str(self.harness_cfg),
            "--profile", "",
        ]
        self.bridge_proc = self.guard.spawn(
            "bridge",
            argv,
            cwd=REPO,
            env=self._bridge_env(),
            log_path=self.bridge_log,
        )
        deadline = time.monotonic() + 45.0
        while time.monotonic() < deadline:
            if self.bridge_proc.poll() is not None:
                raise RuntimeError(f"bridge exited early rc={self.bridge_proc.returncode}:\n{_log_tail(self.bridge_log, marker_pos)}")
            if self.bridge_log.is_file():
                chunk = self.bridge_log.read_text(encoding="utf-8", errors="replace")[marker_pos:]
                if "channels_enabled=" in chunk and "state_dir=" in chunk:
                    return time.monotonic()
            time.sleep(0.1)
        raise RuntimeError(f"bridge startup timed out:\n{_log_tail(self.bridge_log, marker_pos)}")

    def stop_bridge(self) -> float:
        """Gracefully stop the running Bridge (SIGTERM -> exit) and return monotonic time when exited."""
        if self.bridge_proc is not None:
            self.guard.stop_group(self.bridge_proc, grace_s=15.0)
            self.bridge_proc = None
        return time.monotonic()

    def api_headers(self) -> dict[str, str]:
        return {"cookie": f"{self.cookie[0]}={self.cookie[1]}", "x-covey-csrf": "1"}

    def _topic_served(self) -> bool:
        """Whether this target's page API already serves the seeded topic."""
        _, _, body = _http_json(self.base, "/api/snapshot", headers=self.api_headers(), timeout=5.0)
        topics = (body.get("data") or body).get("topics") or []
        return any(isinstance(t, dict) and t.get("key") == self.topic_id for t in topics)

    def _wait_topic_synced(self, timeout_s: float) -> None:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            try:
                if self._topic_served():
                    return
            except (OSError, urllib.error.URLError, ValueError):
                pass
            time.sleep(0.25)
        raise RuntimeError(f"seeded topic {self.topic_id} not synced within {timeout_s}s:\n{_log_tail(self.bridge_log)}")

    def read_events(self) -> list[dict]:
        if not self.events_file.is_file():
            return []
        rows = []
        for line in self.events_file.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
        return rows

    def op_record(self, op_id: str) -> dict:
        """The operation as its page's own server records it, so both targets are asked at the same place: not on the page."""
        _, _, body = _http_json(self.base, f"/api/outbox/{op_id}", headers=self.api_headers(), timeout=5.0)
        return body.get("data") if isinstance(body.get("data"), dict) else body

    def op_message(self, op_id: str) -> str:
        """What the page is told of the operation once it is settled."""
        return str(self.op_record(op_id).get("message") or "")

    def wait_op_done(self, op_id: str, timeout_s: float = SHOWN_WITHIN_S) -> float:
        def _settled():
            try:
                row = self.op_record(op_id)
            except (OSError, urllib.error.URLError, ValueError):
                return None
            return row if row.get("state") in ("done", "failed", "expired", "uncertain") else None
        row = _wait_condition(_settled, timeout_s=timeout_s, interval_s=0.04, label=f"operation {op_id} settled")
        if row["state"] != "done":
            raise RuntimeError(f"operation {op_id} ended {row['state']}: {row}")
        return time.monotonic()

    def copy_logs(self) -> list[str]:
        """Persist raw Bridge, page-server, runner, and fake-CLI logs into ``out_dir/logs`` before scratch cleanup."""
        logs_dir = self.out_dir / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        saved: list[str] = []
        for src in self.log_files:
            if src.is_file():
                dst = logs_dir / src.name
                shutil.copy2(src, dst)
                saved.append(str(dst))
        runs_dir = self.state_dir / "runs"
        if runs_dir.is_dir():
            for idx, rlog in enumerate(sorted(runs_dir.glob("*/runner.log")), 1):
                dst = logs_dir / f"runner-{idx}-{rlog.parent.name}.log"
                shutil.copy2(rlog, dst)
                saved.append(str(dst))
        return saved

    def close(self) -> dict:
        roots = (self.scratch, self.lock_root, self.local_home_root)
        report = self.guard.cleanup()
        report.update(audit_leftovers(roots, self.port))
        report["leftover_killed"] = kill_processes_naming(roots)
        for extra in self._extra_cleanup:
            shutil.rmtree(extra, ignore_errors=True)
        self._extra_cleanup.clear()
        return report


class V2Env(IsolatedEnv):
    """The same Bridge, task runners, CLI and page database behind Covey 2.0's page: ``covey-hub`` and the built
    ``web/v2``. The legacy web sync is not configured, so nothing but the page database reaches the page."""

    target = "v2"

    def __init__(self, build_dir: Path, scratch: Path, out_dir: Path, *, keep_scratch: bool = False) -> None:
        super().__init__(build_dir, scratch, out_dir, keep_scratch=keep_scratch)
        self.base = f"http://localhost:{self.port}"  # The host of the hub's own pairing links.
        self.hub_log = scratch / "hub.log"
        self.hub_proc: subprocess.Popen | None = None
        self.log_files = [self.bridge_log, self.hub_log, self.state_log, self.events_file]

    def _built_page(self) -> Path:
        for cand in (self.build_dir / "dist-v2", self.build_dir):
            if (cand / "index.html").is_file():
                return cand
        raise SystemExit(f"找不到 v2 网页构建 dist-v2/index.html：{self.build_dir}")

    def _bridge_env(self) -> dict[str, str]:
        env = super()._bridge_env()
        del env["COVEY_WEB_CONFIG"]
        return env

    def _start_page(self) -> None:
        services = self.data_home / "bridge-services" / "services"  # Where the hub finds its bots, as the Manager writes them.
        services.mkdir(parents=True, mode=0o700)
        (services / f"{self.bot_id}.json").write_text(json.dumps({
            "id": self.bot_id,
            "desired_state": "running",
            "state_dir": str(self.state_dir),
            "environment": {"COVEY_DATA_HOME": str(self.data_home), "COVEY_LOCK_ROOT": str(self.lock_root)},
        }), encoding="utf-8")
        self.start_hub()
        self.cookie = self._pair()

    def start_hub(self) -> float:
        """Start (or start the successor of) the real ``covey-hub`` and return monotonic time when it serves the bot."""
        from covey.service import hub_host

        env = {**self._bridge_env(), "COVEY_HUB_PORT": str(self.port)}
        proc = self.guard.spawn(
            "hub",
            [PYTHON, "-B", str(Path(__file__).resolve()), "_hub",
             str(self.data_home), str(self.lock_root), str(self._built_page())],
            env=env, log_path=self.hub_log,
        )

        def _serving() -> bool:
            if proc.poll() is not None:
                raise RuntimeError(f"covey-hub exited early rc={proc.returncode}:\n{_log_tail(self.hub_log)}")
            try:
                status = hub_host.ping(self.data_home, lock_root=self.lock_root)
            except hub_host.Unreachable:
                return False
            return status.get("pid") == proc.pid and self.bot_id in (status.get("bots") or ())

        _wait_condition(_serving, timeout_s=60.0, interval_s=0.03, label="covey-hub serving")
        self.hub_proc = proc
        return time.monotonic()

    def drain_hub(self) -> subprocess.Popen:
        """Ask the running hub to hand over, as ``HubKeeper`` does before it starts the successor; returns the old process."""
        from covey.service import hub_host

        old, self.hub_proc = self.hub_proc, None
        hub_host.request_drain(self.data_home, lock_root=self.lock_root, reason="upgrade")
        return old

    def pair_token(self) -> str:
        from covey.service import hub_host

        answer = hub_host.ctrl_call(hub_host.ctrl_socket_path(self.data_home, self.lock_root), {"cmd": "issue_pair"})
        return str(answer["token"])

    def _pair(self) -> tuple[str, str]:
        """A second paired device for the bench's own API reads; the browser pairs through the page itself."""
        _, headers, _ = _http_json(self.base, "/api/v1/auth/pair", method="POST", body={"token": self.pair_token()},
                                   headers={"x-covey-csrf": "1", "origin": self.base})
        name, _, value = headers["set-cookie"].split(";", 1)[0].partition("=")
        return name, value

    def op_record(self, op_id: str) -> dict:
        from covey.state import client as state_client

        found = state_client.request(self.page_socket, "table.get",
                                     {"table": "workflows", "key": {"kind": "page_op", "wf_id": op_id}})
        return found["row"] if found["found"] else {}

    def op_message(self, op_id: str) -> str:
        return str(json.loads(self.op_record(op_id)["payload_json"]).get("message") or "")

    def _topic_served(self) -> bool:
        status, _, _ = _http_json(self.base, f"/api/v1/topics/{self.topic_id}", headers=self.api_headers(), timeout=5.0)
        return status == 200


def run_hub(data_home: str, lock_root: str, static_dir: str) -> int:
    """``bin/covey_hub.py serve`` with the page taken from ``static_dir``: a checkout has no built ``web/dist-v2``."""
    import asyncio

    from covey.service import hub_host

    return asyncio.run(hub_host.serve_async(Path(data_home), lock_root=lock_root, static_dir=Path(static_dir)))


# -- Headless Chromium E2E helpers (isolated ephemeral context, never touches shared login profile) ---------

PILL_TEXT_JS = """() => {
  const pills = [...document.querySelectorAll('.cv .main .hd .pill')].filter((el) => !el.closest('.kp-off'));
  return pills.length ? (pills[0].textContent || '').trim() : '';
}"""

FEED_TEXT_JS = """() => {
  const feeds = [...document.querySelectorAll('.cv .main .feed')].filter((el) => !el.closest('.kp-off'));
  return feeds.length ? (feeds[0].innerText || '') : (document.body ? document.body.innerText : '');
}"""


# "In view" to the browser includes lying under the composer docked at the bottom, where a click does not reach it.
UNCOVER_JS = """(el) => {
  const box = el.getBoundingClientRect();
  const top = document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2);
  if (!top || !el.contains(top)) el.scrollIntoView({ block: 'center' });
}"""


def _wait_condition(predicate, timeout_s: float, interval_s: float = 0.03, label: str = "condition"):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        result = predicate()
        if result:
            return result
        time.sleep(interval_s)
    raise TimeoutError(f"timed out after {timeout_s:.1f}s waiting for {label}")


def _focus_and_fill_composer(page, text: str) -> None:
    """Fill the desktop topic composer whether it is currently in lite textarea or TipTap ProseMirror mode."""
    send_btn = page.locator('[data-testid="composer-send-btn"]').first
    for _ in range(4):
        target = page.locator(".cv .d-comp-dock textarea, .cv .d-comp-dock .ProseMirror").first
        target.wait_for(state="visible", timeout=15000)
        target.click()
        page.wait_for_timeout(50)
        # Re-query after click because focusing the lite textarea can hydrate TipTap ProseMirror asynchronously.
        target = page.locator(".cv .d-comp-dock .ProseMirror, .cv .d-comp-dock textarea").first
        target.wait_for(state="visible", timeout=15000)
        tag = target.evaluate("(el) => el.tagName.toLowerCase()")
        if tag == "textarea":
            target.fill(text)
        else:
            target.click()
            page.keyboard.press("Control+A")
            page.keyboard.press("Backspace")
            page.keyboard.insert_text(text)
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline:
            if send_btn.is_visible() and not send_btn.is_disabled():
                return
            page.wait_for_timeout(40)


def _is_op_post(response, path: str, expected_kind: str) -> bool:
    req = response.request
    if req.method != "POST" or urllib.parse.urlsplit(req.url).path != path:
        return False
    try:
        parsed = json.loads(req.post_data or "")
    except ValueError:
        return False
    return isinstance(parsed, dict) and parsed.get("kind") == expected_kind


def _click_and_expect_op(page, locator, expected_kind: str, path: str, timeout_ms: int = 60000,
                         at_click=None) -> tuple[float, dict]:
    """Click ``locator`` and capture when the browser's real ``POST <path>`` was answered, with its op_id. ``at_click`` runs
    as the timer starts, for what has to happen a set time after the click."""
    locator.wait_for(state="visible", timeout=timeout_ms)
    # Wait up to 3s for React to flip disabled=false after filling input or selecting an option.
    deadline = time.monotonic() + 3.0
    while locator.is_disabled() and time.monotonic() < deadline:
        page.wait_for_timeout(20)
    # Position pointer over the enabled button before starting the timer so actionability/scroll waits are excluded.
    locator.evaluate(UNCOVER_JS)
    locator.hover(timeout=timeout_ms)
    t_resp_box = [0.0]

    def _match(resp) -> bool:
        if _is_op_post(resp, path, expected_kind):
            if t_resp_box[0] == 0.0:
                t_resp_box[0] = time.monotonic()
            return True
        return False

    t_click = time.monotonic()
    if at_click is not None:
        at_click()
    with page.expect_response(_match, timeout=timeout_ms) as info:
        locator.click()
    resp = info.value
    t_resp = t_resp_box[0] or time.monotonic()
    # The self-hosted page names the operation in the body, v2 in a header.
    op_id = resp.request.headers.get("x-covey-op-id") or json.loads(resp.request.post_data)["op_id"]
    return t_click, {"mono": t_resp, "status": resp.status, "op_id": op_id, "kind": expected_kind}


def _poll_page(page, read, timeout_s: float, label: str) -> float:
    """Ask the page every 30 ms until ``read()`` is true; returns when it was."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if read():
            return time.monotonic()
        page.wait_for_timeout(30)
    raise TimeoutError(f"timed out after {timeout_s:.1f}s waiting for {label}")


def _wait_cli_event(env: IsolatedEnv, after_count: int, event_name: str, timeout_s: float = 120.0) -> dict:
    """Until the task's CLI says ``event_name``. No metric waits here, and one stalled read of a network disk holds a task
    runner's start for a minute."""
    def _check():
        return next((row for row in env.read_events()[after_count:] if row.get("event") == event_name), None)
    return _wait_condition(_check, timeout_s=timeout_s, interval_s=0.03, label=f"cli event {event_name}")


class ExitWatch:
    """When each of ``pids`` was gone, noted by a thread of its own: what the page is waited for meanwhile does not count in."""

    def __init__(self, *pids: int) -> None:
        self._gone: dict[int, float] = {}
        for pid in pids:
            threading.Thread(target=self._watch, args=(pid,), name=f"e2e-exit-{pid}", daemon=True).start()

    def _watch(self, pid: int) -> None:
        while _pid_alive(pid):
            time.sleep(0.01)
        self._gone[pid] = time.monotonic()

    def gone_at(self, pid: int, timeout_s: float = 30.0) -> float:
        _wait_condition(lambda: pid in self._gone, timeout_s=timeout_s, label=f"process {pid} gone")
        return self._gone[pid]


def _launch_browser(pw, browser_path: str = "", launch_env: dict[str, str] | None = None):
    from covey.core import browser_env

    browser_env.apply()
    exe = browser_path or os.environ.get(browser_env.EXECUTABLE) or ""
    kwargs: dict = {"executable_path": exe} if exe else {}
    if launch_env is not None:
        merged = dict(launch_env)
        for key in ("PLAYWRIGHT_BROWSERS_PATH", browser_env.EXECUTABLE, "LD_LIBRARY_PATH"):
            if key in os.environ:
                merged[key] = os.environ[key]
        kwargs["env"] = merged
    return pw.chromium.launch(**kwargs)


class OldPage:
    """The self-hosted page in the browser: how a trial drives it and what it reads off it."""

    ops_path = "/api/outbox"
    accepted_status = 201
    turns_path = "/api/topics/{}/turns"
    stops_without_bridge = False  # Whether its server hands a stop to the task runner itself (core/task_stop.py).

    def __init__(self, env: IsolatedEnv, page) -> None:
        self.env, self.page = env, page

    def open(self) -> None:
        name, value = self.env.cookie
        self.page.context.add_cookies([{"name": name, "value": value, "url": self.env.base}])
        self.page.context.add_init_script("try { localStorage.setItem('covey.theme', 'dark'); } catch (e) {}")
        self.page.goto(f"{self.env.base}/topics/{self.env.topic_id}", wait_until="networkidle", timeout=30000)
        self._wait_feed("验收基线话题已就绪", timeout_s=20.0)

    def _op(self, locator, kind: str, at_click=None) -> tuple[float, dict]:
        t_click, resp = _click_and_expect_op(self.page, locator, kind, self.ops_path, at_click=at_click)
        if resp["status"] != self.accepted_status:
            raise RuntimeError(f"{self.ops_path} answered {kind} with HTTP {resp['status']}, not {self.accepted_status}")
        return t_click, resp

    def say(self, text: str) -> tuple[float, dict]:
        _focus_and_fill_composer(self.page, text)
        return self._op(self.page.locator('[data-testid="composer-send-btn"]').first, "say")

    def stop(self, at_click=None) -> tuple[float, dict]:
        return self._op(self.page.locator('[data-testid="composer-stop-btn"]').first, "stop", at_click)

    def answer_first_option(self) -> tuple[float, dict]:
        opt = self.page.locator(".qc button.opt").first
        opt.wait_for(state="visible", timeout=25000)
        opt.click()
        return self._op(self.page.locator('[data-testid="question-submit-btn"]').first, "answer")

    @staticmethod
    def as_typed(got: str) -> str:
        """What the task got, as the owner typed it: this page's rich-text composer may send ``[`` as the Markdown ``\\[``."""
        return re.sub(r"\\([\[\]])", r"\1", got)

    def wait_queued(self, op_id: str) -> str:
        """What the page says of an operation no Bridge has taken yet: this one has no line for it."""
        return ""

    def _pill(self) -> str:
        return self.page.evaluate(PILL_TEXT_JS)

    def _wait_feed(self, needle: str, timeout_s: float) -> float:
        script = f"() => ({FEED_TEXT_JS})().includes({json.dumps(needle)})"
        return _poll_page(self.page, lambda: self.page.evaluate(script), timeout_s, f"feed text {needle!r}")

    def wait_running(self, job_key: str) -> None:
        _poll_page(self.page, lambda: "在做" in self._pill(), 20.0, "pill 在做")
        self.page.locator('[data-testid="composer-stop-btn"]').first.wait_for(state="visible", timeout=15000)

    def wait_stopped(self, job_key: str) -> float:
        def _stopped() -> bool:
            txt = self._pill()
            return ("已停" in txt or "停止" in txt or "取消" in txt) and "正在停" not in txt and "在做" not in txt
        return _poll_page(self.page, _stopped, SHOWN_WITHIN_S, "pill 已停")

    def wait_finished(self, needle: str, timeout_s: float = SHOWN_WITHIN_S) -> float:
        script = f"() => ({FEED_TEXT_JS})().includes({json.dumps(needle)})"
        return _poll_page(self.page, lambda: self.page.evaluate(script) and "在做" not in self._pill(), timeout_s,
                          f"finished turn with {needle!r}")

    def wait_said(self, job_key: str, text: str) -> None:
        self._wait_feed(text, timeout_s=20.0)

    def wait_question_closed(self) -> float:
        return _poll_page(self.page, lambda: self.page.locator(".qc button.opt").count() == 0, 10.0, "question card closed")


V2_CARD_JS = """(key) => {
  const card = document.querySelector(`[data-turn-card="${key}"]`);
  const text = card ? card.innerText : '';
  const stop = document.querySelector('[data-composer-stop], [data-composer-strip-stop]');
  return {status: card ? card.dataset.turnStatus || card.dataset.turnCategory : '', text,
          stop: Boolean(stop), stoppable: Boolean(stop) && !stop.disabled};
}"""


class V2Page(OldPage):
    """Covey 2.0's page in the browser, signed in through the hub's own pairing page and fed by its WebSocket."""

    ops_path = "/api/v1/ops"
    accepted_status = 202
    turns_path = "/api/v1/topics/{}/turns"
    stops_without_bridge = True

    def __init__(self, env: V2Env, page) -> None:
        super().__init__(env, page)
        self.opened = 0.0
        self.sockets = 0
        self.frames: collections.Counter = collections.Counter()
        self.pushed: set[tuple[str, str]] = set()  # (job key, status) of every turn change the WebSocket brought.
        page.on("websocket", self._listen)

    def _listen(self, ws) -> None:
        self.sockets += 1
        ws.on("framereceived", self._frame)

    def _frame(self, payload) -> None:
        frame = json.loads(payload)
        self.frames[str(frame.get("t"))] += 1
        if frame.get("t") == "delta" and frame.get("entity") == "turn" and isinstance(frame.get("patch"), dict):
            self.pushed.add((str(frame.get("id")), str(frame["patch"].get("status"))))

    def open(self) -> None:
        self.page.goto(f"{self.env.base}/pair?token={self.env.pair_token()}", timeout=30000)
        self.page.locator("#pair-btn").click()
        self.page.locator('[data-v2-root="true"]').first.wait_for(state="visible", timeout=30000)
        self.page.goto(f"{self.env.base}/topics/{self.env.topic_id}", timeout=30000)
        self._wait_feed("验收基线话题已就绪", timeout_s=20.0)
        _poll_page(self.page, lambda: self.frames["hello_ok"] > 0, 15.0, "WebSocket hello_ok")
        self.opened = time.monotonic()

    def _wait_feed(self, needle: str, timeout_s: float) -> float:
        feed = self.page.locator(f'[data-topic-page="{self.env.topic_id}"]').first
        return _poll_page(self.page, lambda: feed.count() and needle in feed.inner_text(), timeout_s, f"page text {needle!r}")

    def fill(self, text: str) -> None:
        self.page.locator(f'[data-topic-input="{self.env.topic_id}"]').fill(text)

    @property
    def send_btn(self):
        return self.page.locator(f'[data-topic-send="{self.env.topic_id}"]').first

    def say(self, text: str) -> tuple[float, dict]:
        self.fill(text)
        return self._op(self.send_btn, "say")

    def stop(self, at_click=None) -> tuple[float, dict]:
        return self._op(self.page.locator('[data-composer-stop="true"]').first, "stop", at_click)

    def answer_first_option(self) -> tuple[float, dict]:
        card = self.page.locator('[data-question-card][data-question-status="open"]').first
        card.locator("[data-question-option]").first.click(timeout=25000)
        return self._op(card.locator("[data-question-submit]").first, "answer")

    @staticmethod
    def as_typed(got: str) -> str:
        return got

    def wait_queued(self, op_id: str) -> str:
        """Until the page's own receipt line shows the operation as taken and waiting; what that line says."""
        line = self.page.locator(f'[data-page-op-id="{op_id}"][data-page-op-state="accepted"]').first
        line.wait_for(state="visible", timeout=10000)
        return " ".join(line.inner_text().split())

    def _card(self, job_key: str) -> dict:
        return self.page.evaluate(V2_CARD_JS, job_key)

    def wait_running(self, job_key: str) -> None:
        def _running() -> bool:
            card = self._card(job_key)
            return card["status"] == "running" and card["stoppable"]
        _poll_page(self.page, _running, 20.0, f"{job_key} running with its stop button")

    def wait_stopped(self, job_key: str) -> float:
        def _stopped() -> bool:
            card = self._card(job_key)
            return card["status"] == "cancelled" and "已停" in card["text"] and not card["stop"]
        return _poll_page(self.page, _stopped, SHOWN_WITHIN_S, f"{job_key} 已停")

    def wait_finished(self, needle: str, timeout_s: float = SHOWN_WITHIN_S) -> float:
        done = self.page.locator('[data-turn-status="done"]', has_text=needle)
        return _poll_page(self.page, lambda: done.count() and not self._card("")["stop"], timeout_s,
                          f"finished turn with {needle!r}")

    def wait_said(self, job_key: str, text: str) -> None:
        _poll_page(self.page, lambda: text in self._card(job_key)["text"], 20.0, f"{job_key} shows the words sent")

    def wait_question_closed(self) -> float:
        return _poll_page(self.page, lambda: self.page.locator('[data-question-status="open"]').count() == 0, 10.0,
                          "question card closed")


SWITCH_AFTER_CLICK_S = (0.03, 0.06, 0.1)  # When a Bridge switch begins after the click on Stop, one after another.


class Trials:
    """The trials every target goes through, each timed the same way on either page."""

    def __init__(self, env: IsolatedEnv, ui: OldPage, gap_s: float) -> None:
        self.env, self.ui, self.gap_s = env, ui, gap_s
        self.samples: dict[str, list[float]] = collections.defaultdict(list)
        self.restarts: list[dict] = []
        self.switches: list[dict] = []
        self.shots: list[str] = []

    def shot(self, name: str) -> None:
        """A picture of the page as it is, taken once per name and never inside a timed stretch."""
        path = self.env.out_dir / "screenshots" / f"{self.env.target}-{name}.png"
        if str(path) not in self.shots:
            path.parent.mkdir(parents=True, exist_ok=True)
            self.ui.page.screenshot(path=str(path))
            self.shots.append(str(path))

    def add(self, name: str, since: float, until: float) -> float:
        ms = round(max(0.0, (until - since) * 1000.0), 2)
        self.samples[name].append(ms)
        return ms

    def job_file(self, op_id: str) -> Path:
        return self.env.state_dir / "jobs" / f"web-{op_id}.json"

    def job_names(self) -> set[str]:
        return {path.name for path in (self.env.state_dir / "jobs").glob("*.json")}

    def hold(self, words: str, seconds: int = 60) -> tuple[str, int]:
        """A long task sent from the page and shown running there: its job key and its CLI's pid."""
        mark = len(self.env.read_events())
        _, resp = self.ui.say(f"[E2E:hold:{seconds}] {words}")
        self.env.wait_op_done(resp["op_id"])
        cli = _wait_cli_event(self.env, mark, "cli_running")
        job_key = f"web-{resp['op_id']}"
        self.ui.wait_running(job_key)
        return job_key, int(cli["pid"])

    def _runner_pid(self, job_key: str) -> int:
        from covey.core import run_dir

        return int(run_dir.runner_info(run_dir.run_dir(self.env.state_dir, job_key))["pid"])

    def say_and_finish(self, i: int) -> None:
        mark = len(self.env.read_events())
        marker = f"say-{i}-{int(time.time() * 1000) % 100000}"
        text = f"[E2E:finish:220:{marker}] 发话与跑完基线 {marker}"
        t_send, resp = self.ui.say(text)
        accept = self.add("say.accept", t_send, resp["mono"])
        self.env.wait_op_done(resp["op_id"])
        # The job record on disk is what makes a message queued, not the receipt alone.
        job_file = self.job_file(resp["op_id"])
        _wait_condition(job_file.is_file, timeout_s=10.0, interval_s=0.02, label=f"job file {job_file.name}")
        enqueue = self.add("say.enqueue", t_send, time.monotonic())
        self.samples["say.accept_to_enqueue"].append(round(max(0.0, enqueue - accept), 2))
        cli = _wait_cli_event(self.env, mark, "cli_result")
        t_shown = self.ui.wait_finished(f"基线任务已完成（finish:220:{marker}）")
        self.add("finish.display", cli["mono"], t_shown)
        self.ui.wait_said(f"web-{resp['op_id']}", text)
        got = self.ui.as_typed(json.loads(job_file.read_text(encoding="utf-8"))["user_text"])
        if got != text:
            raise RuntimeError(f"the task got other words than the page sent: {got!r}")
        self.shot("say-finished")

    def _timed_stop(self, prefix: str, job_key: str, cli_pid: int) -> None:
        """Click Stop: when the page says 已停, and when the task's CLI and its runner were gone, each from the click on its own."""
        runner_pid = self._runner_pid(job_key)
        exits = ExitWatch(cli_pid, runner_pid)
        t_click, resp = self.ui.stop()
        self.add(prefix + "accept", t_click, resp["mono"])
        self.add(prefix + "display", t_click, self.ui.wait_stopped(job_key))
        self.add(prefix + "runner_exit", t_click, exits.gone_at(cli_pid))
        self.add(prefix + "runner_process_exit", t_click, exits.gone_at(runner_pid))
        self.env.wait_op_done(resp["op_id"])

    def stop(self, i: int) -> None:
        """Stopped as soon as the page shows it running, while its task runner may still be loading what a click needs."""
        job_key, cli_pid = self.hold(f"停止基线第 {i} 轮")
        self.shot("running")
        self._timed_stop("stop.", job_key, cli_pid)
        self.shot("stopped")

    def stop_settled(self, i: int) -> None:
        """Stopped after the task has run a while, its task runner done loading (``PARTS_DELAY`` and the load itself)."""
        job_key, cli_pid = self.hold(f"跑稳后停止第 {i} 轮")
        self.ui.page.wait_for_timeout(SETTLED_AFTER_S * 1000)
        self._timed_stop("stop.settled_", job_key, cli_pid)

    def answer(self, i: int) -> None:
        mark = len(self.env.read_events())
        marker = f"ask-{i}-{int(time.time() * 1000) % 100000}"
        _, said = self.ui.say(f"[E2E:ask:{marker}] 问题卡答题基线第 {i} 轮")
        self.env.wait_op_done(said["op_id"])
        _wait_cli_event(self.env, mark, "question_asked")
        mark = len(self.env.read_events())
        t_submit, resp = self.ui.answer_first_option()
        self.add("answer.accept", t_submit, resp["mono"])
        self.env.wait_op_done(resp["op_id"])
        self.add("answer.cli_received", t_submit, _wait_cli_event(self.env, mark, "question_answered")["mono"])
        # Converged when the continuation's answer is on the page and the open options are gone, whichever comes last.
        self.ui.wait_finished(f"已按你的选择完成验收处理（ask:{marker}）")
        self.add("answer.converged", t_submit, self.ui.wait_question_closed())

    def stop_while_down(self, i: int) -> None:
        """Task running -> Bridge gone -> Stop clicked meanwhile -> new Bridge: it has to stop and the page has to say so, before
        the new Bridge is there when the page's own server tells the task runner, and the new one has to finish the operation."""
        job_key, cli_pid = self.hold(f"换版点停第 {i} 轮")
        over = threading.Event()
        reads = {"ok": 0, "err": 0}
        latencies = self.samples["restart.read_latency"]

        def _read_meanwhile() -> None:
            while not over.is_set():
                began = time.monotonic()
                try:
                    _http_json(self.env.base, self.ui.turns_path.format(self.env.topic_id),
                               headers=self.env.api_headers(), timeout=3.0)
                    reads["ok"] += 1
                    latencies.append(round((time.monotonic() - began) * 1000.0, 2))
                except (OSError, urllib.error.URLError, ValueError):
                    reads["err"] += 1
                over.wait(0.2)

        reader = threading.Thread(target=_read_meanwhile, name="e2e-restart-probe", daemon=True)
        reader.start()
        try:
            t_down = time.monotonic()
            self.env.stop_bridge()
            time.sleep(self.gap_s)
            t_click, resp = self.ui.stop()
            if self.ui.stops_without_bridge:
                t_shown = self.ui.wait_stopped(job_key)
                self.add("restart.stopped_while_down", t_click, t_shown)
                _wait_condition(lambda: not _pid_alive(cli_pid), timeout_s=15.0, interval_s=0.05, label="task stopped with no Bridge")
            alive = _pid_alive(cli_pid)
            state_while_down, shown_while_down = self.env.op_record(resp["op_id"])["state"], self.ui.wait_queued(resp["op_id"])
            jobs = self.job_names()
            t_up = self.env.start_bridge()
            t_done = self.env.wait_op_done(resp["op_id"], timeout_s=45.0)
            if not self.ui.stops_without_bridge:
                t_shown = self.ui.wait_stopped(job_key)
                self.samples["restart.up_to_stopped"].append(round((t_shown - t_up) * 1000.0, 2))
            _wait_condition(lambda: not _pid_alive(cli_pid), timeout_s=15.0, interval_s=0.05, label="runner stopped after restart")
            if self.job_names() != jobs:
                raise RuntimeError(f"a stopped task went on by itself: {sorted(self.job_names() - jobs)}")
        finally:
            over.set()
            reader.join(timeout=5.0)
        self.restarts.append({
            "trial": i,
            "bridge_downtime_ms": self.add("restart.bridge_downtime", t_down, t_up),
            "op_accept_during_outage_ms": self.add("restart.op_accept", t_click, resp["mono"]),
            "op_state_during_outage": state_while_down,
            "op_shown_during_outage": shown_while_down,
            "op_converged_after_restart_ms": self.add("restart.op_converged", t_click, max(t_shown, t_done)),
            "op_message": self.env.op_message(resp["op_id"]),
            "runner_alive_during_outage": alive,
            "read_probes_ok": reads["ok"],
            "read_probes_err": reads["err"],
        })

    def finish_while_down(self, i: int) -> None:
        """A task that ends while no Bridge runs, told to only once the Bridge is gone: how long until the page says so."""
        mark = len(self.env.read_events())
        marker = f"outage-fin-{i}-{int(time.time() * 1000) % 100000}"
        _, resp = self.ui.say(f"[E2E:finish_told:{marker}] 换版中跑完 {marker}")
        self.env.wait_op_done(resp["op_id"])
        self.ui.wait_running(f"web-{resp['op_id']}")
        self.env.stop_bridge()
        told_file(self.env.events_file, marker).touch()
        cli = _wait_cli_event(self.env, mark, "cli_result", timeout_s=20.0)
        needle = f"基线任务已完成（finish_told:{marker}）"
        t_shown = None
        with contextlib.suppress(TimeoutError):
            t_shown = self.ui.wait_finished(needle, timeout_s=max(0.1, self.gap_s))
        self.env.start_bridge()
        self.restarts[-1].update(
            page_stale_while_bridge_down=t_shown is None,
            finish_blackout_ms=self.add("restart.finish_blackout", cli["mono"],
                                        t_shown or self.ui.wait_finished(needle, timeout_s=45.0)),
        )

    def stop_then_switch(self, i: int) -> None:
        """Stop clicked and, within 100 ms, the Bridge told to go: whichever Bridge does it, the stop must not be lost."""
        job_key, cli_pid = self.hold(f"点停后立即换版第 {i} 轮")
        delay = SWITCH_AFTER_CLICK_S[(i - 1) % len(SWITCH_AFTER_CLICK_S)]
        told: list[float] = []

        def _switch() -> None:
            os.killpg(self.env.bridge_proc.pid, signal.SIGTERM)
            told.append(time.monotonic())

        timer = threading.Timer(delay, _switch)
        try:
            t_click, resp = self.ui.stop(at_click=timer.start)
        except BaseException:
            timer.cancel()  # A Bridge started for what comes next must not get this trial's signal.
            raise
        timer.join()
        # Told once, as a real switch does: a second SIGTERM on top of the first can hang the Bridge's shutdown.
        _wait_condition(lambda: self.env.bridge_proc.poll() is not None, timeout_s=15.0, label="the Bridge told to go")
        self.env.stop_bridge()
        state_at_exit, alive_at_exit = self.env.op_record(resp["op_id"])["state"], _pid_alive(cli_pid)
        self.env.start_bridge()
        self.env.wait_op_done(resp["op_id"], timeout_s=45.0)
        t_shown = self.ui.wait_stopped(job_key)
        _wait_condition(lambda: not _pid_alive(cli_pid), timeout_s=15.0, interval_s=0.05, label="runner stopped after switch")
        self.switches.append({
            "trial": i,
            "sigterm_after_click_ms": round((told[0] - t_click) * 1000.0, 2),
            "accepted_after_click_ms": round((resp["mono"] - t_click) * 1000.0, 2),
            "op_state_when_bridge_gone": state_at_exit,
            "cli_alive_when_bridge_gone": alive_at_exit,
            "converged_ms": self.add("restart.switch_converged", t_click, t_shown),
        })

    def bucket(self, prefix: str, *names: str) -> dict:
        """``{<name>_ms: percentiles}`` of the samples ``<prefix>.<name>``, with the samples themselves."""
        return {
            **{f"{name}_ms": summarize(self.samples[f"{prefix}.{name}"]) for name in names},
            "samples_ms": {name: self.samples[f"{prefix}.{name}"] for name in names},
        }


class V2Trials(Trials):
    """What only Covey 2.0's page goes through: its hub handing over, and the notice of a Bridge long gone."""

    def __init__(self, env: V2Env, ui: V2Page, gap_s: float) -> None:
        super().__init__(env, ui, gap_s)
        self.handovers: list[dict] = []
        self.outage: dict = {}

    def _wait_reconnected(self, sockets: int, hellos: int) -> float:
        return _poll_page(self.ui.page, lambda: self.ui.sockets > sockets and self.ui.frames["hello_ok"] > hellos,
                          45.0, "the page's WebSocket on the new hub")

    def stop_then_handover(self, i: int) -> None:
        """Stop answered with 202 and the hub replaced right away: the stop goes on and the page hears of it."""
        job_key, cli_pid = self.hold(f"点停后 Hub 热交接第 {i} 轮")
        sockets, hellos = self.ui.sockets, self.ui.frames["hello_ok"]
        t_click, resp = self.ui.stop()
        t_drain = time.monotonic()
        old = self.env.drain_hub()
        t_up = self.env.start_hub()
        t_live = self._wait_reconnected(sockets, hellos)
        self.env.wait_op_done(resp["op_id"])
        t_shown = self.ui.wait_stopped(job_key)
        _wait_condition(lambda: not _pid_alive(cli_pid), timeout_s=15.0, interval_s=0.05, label="runner stopped over handover")
        old.wait(timeout=10.0)
        self.env.guard.stop_group(old)
        self.handovers.append({
            "trial": i,
            "hub_downtime_ms": self.add("hub.downtime", t_drain, t_up),
            "page_reconnected_ms": self.add("hub.page_reconnected", t_drain, t_live),
            "stop_converged_ms": self.add("hub.stop_converged", t_click, t_shown),
        })

    def say_between_hubs(self, i: int) -> None:
        """A message sent while neither hub listens: the page must say it did not get through and send that same operation again."""
        marker = f"gap-{i}-{int(time.time() * 1000) % 100000}"
        text = f"[E2E:finish:220:{marker}] 交接空档发话 {marker}"
        page = self.ui.page
        sockets, hellos = self.ui.sockets, self.ui.frames["hello_ok"]
        jobs = len(list((self.env.state_dir / "jobs").glob("web-*.json")))
        self.ui.fill(text)
        old = self.env.drain_hub()
        old.wait(timeout=10.0)
        self.env.guard.stop_group(old)
        with page.expect_event("requestfailed", lambda req: urllib.parse.urlsplit(req.url).path == self.ui.ops_path,
                               timeout=15000) as failed:
            self.ui.send_btn.click()
        op_id = failed.value.headers["x-covey-op-id"]
        page.locator('[data-failed-op-bar="true"]').first.wait_for(state="visible", timeout=10000)
        self.shot("hub-gap-not-sent")
        self.env.start_hub()
        self._wait_reconnected(sockets, hellos)
        t_retry, resp = self.ui._op(page.locator(f'[data-retry-same-op="{op_id}"]').first, "say")
        if resp["op_id"] != op_id:
            raise RuntimeError(f"retried as another operation: {resp['op_id']} instead of {op_id}")
        self.env.wait_op_done(op_id)
        t_shown = self.ui.wait_finished(f"基线任务已完成（finish:220:{marker}）")
        jobs_made = len(list((self.env.state_dir / "jobs").glob("web-*.json"))) - jobs
        if jobs_made != 1:
            raise RuntimeError(f"one message sent again made {jobs_made} tasks")
        self.handovers[-1].update(
            gap_say_same_op_retried=True,
            gap_say_jobs_made=jobs_made,
            gap_say_draft_left=page.locator(f'[data-topic-input="{self.env.topic_id}"]').input_value() == text,
            gap_say_retry_to_finished_ms=self.add("hub.gap_say_finished", t_retry, t_shown),
        )
        self.ui.fill("")

    def no_false_offline(self, open_for_s: float = 45.0) -> None:
        """A page left open past its 30 s offline limit under a healthy Bridge must not call that Bridge offline. The trials it
        was open for count: only heartbeats keep the notice away, whatever else the page is sent."""
        page = self.ui.page
        page.wait_for_timeout(max(0.0, open_for_s - (time.monotonic() - self.ui.opened)) * 1000.0)
        if page.locator("[data-bridge-banner]").count():
            raise RuntimeError("the page calls a healthy Bridge offline: "
                               + " ".join(page.locator("[data-bridge-banner]").first.inner_text().split()))
        self.shot("healthy-no-banner")

    def stop_in_long_outage(self) -> None:
        """A Bridge gone for over 30 s: the page says so, the stop ends the task all the same, and the operation is done once a
        Bridge is back."""
        job_key, cli_pid = self.hold("主进程离线点停", seconds=180)
        page = self.ui.page
        t_down = time.monotonic()
        self.env.stop_bridge()
        banner = page.locator('[data-bridge-banner="offline"]').first
        banner.wait_for(state="visible", timeout=70000)
        t_banner = time.monotonic()
        t_click, resp = self.ui.stop()
        t_shown = self.ui.wait_stopped(job_key)
        _wait_condition(lambda: not _pid_alive(cli_pid), timeout_s=15.0, interval_s=0.05, label="task stopped with no Bridge")
        line, words = self.ui.wait_queued(resp["op_id"]), " ".join(banner.inner_text().split())
        self.shot("offline-stopped")
        t_up = self.env.start_bridge()
        t_done = self.env.wait_op_done(resp["op_id"], timeout_s=45.0)
        banner.wait_for(state="hidden", timeout=30000)
        self.shot("offline-recovered")
        self.outage = {
            "banner_after_ms": round((t_banner - t_down) * 1000.0, 2),
            "banner_text": words,
            "op_line_while_down": line,
            "op_accept_ms": round((resp["mono"] - t_click) * 1000.0, 2),
            "stopped_while_down_ms": round((t_shown - t_click) * 1000.0, 2),
            "bridge_up_to_op_done_ms": round((t_done - t_up) * 1000.0, 2),
            "op_message": self.env.op_message(resp["op_id"]),
        }


TARGETS = {"old": (IsolatedEnv, OldPage, Trials), "v2": (V2Env, V2Page, V2Trials)}


def run_e2e(build_dir: Path, out_dir: Path, *, target: str = "old", runs: int = 3, restart_runs: int = 2,
            restart_gap_s: float = 1.0, browser_path: str = "", scratch_base: Path | None = None,
            keep_scratch: bool = False) -> dict:
    """Run the real-process + headless Chromium trials of all task-line metrics on ``target``'s page."""
    from playwright.sync_api import sync_playwright

    out_dir.mkdir(parents=True, exist_ok=True)
    base_tmp = _local_disk_base(scratch_base)
    sweep_stale_orphans([base_tmp])
    scratch = Path(tempfile.mkdtemp(prefix="covey-page-e2e-", dir=str(base_tmp)))
    os.chmod(scratch, 0o700)
    env_type, page_type, trials_type = TARGETS[target]
    env = env_type(build_dir, scratch, out_dir, keep_scratch=keep_scratch)
    console_errors: list[str] = []
    saved_logs: list[str] = []
    result: dict = {}
    failure = ""
    restart_runs = max(1, restart_runs)

    try:
        env.start()
        with (
            _scoped_environ({"TMPDIR": str(env.tmp_dir)}),  # Where the browser driver puts the browser's profile.
            sync_playwright() as pw,
            contextlib.closing(_launch_browser(pw, browser_path, launch_env=env.sandbox_env())) as chromium,
            contextlib.closing(chromium.new_context(
                locale="zh-CN", timezone_id="Asia/Shanghai", viewport={"width": 1440, "height": 900},
            )) as context,
        ):
            page = context.new_page()
            page.on("pageerror", lambda err: console_errors.append(f"pageerror: {err}"))
            ui = page_type(env, page)
            trials = trials_type(env, ui, max(0.0, restart_gap_s))
            try:
                ui.open()
                for step in (trials.say_and_finish, trials.stop, trials.stop_settled, trials.answer):
                    for i in range(1, runs + 1):
                        step(i)
                if target == "v2":
                    trials.no_false_offline()
                for i in range(1, restart_runs + 1):
                    trials.stop_while_down(i)
                    trials.finish_while_down(i)
                    trials.stop_then_switch(i)
                    if target == "v2":
                        trials.stop_then_handover(i)
                        trials.say_between_hubs(i)
                if target == "v2":
                    trials.stop_in_long_outage()
            except Exception as exc:  # noqa: BLE001 - reported as the run's failure, with what was measured before it
                traceback.print_exc()
                failure = f"{type(exc).__name__}: {textwrap.shorten(str(exc), 500, placeholder='…')}"
                with contextlib.suppress(Exception):
                    trials.shot("failure")

        saved_logs = env.copy_logs()
        # Parse Bridge logs through scripts/bridge_timing.py so log-level web_op/web_sync metrics are included.
        timing_paths = [p for p in (env.bridge_log,) if p.is_file()]
        parsed_rows = sorted(bt.read(timing_paths), key=lambda row: row[0])
        parsed_web = sorted(bt.read_web(timing_paths), key=lambda row: row[0])
        samples = trials.samples
        result = {
            "target": target,
            "runs": runs,
            "restart_runs": restart_runs,
            "restart_gap_s": restart_gap_s,
            "failure": failure,
            "console_errors": console_errors,
            "saved_logs": saved_logs,
            "screenshots": trials.shots,
            "stop": trials.bucket("stop", "accept", "display", "runner_exit", "runner_process_exit",
                                  "settled_accept", "settled_display", "settled_runner_exit", "settled_runner_process_exit"),
            "say": trials.bucket("say", "accept", "enqueue", "accept_to_enqueue"),
            "answer": trials.bucket("answer", "accept", "cli_received", "converged"),
            "finish": trials.bucket("finish", "display"),
            "restart": {
                "bridge_downtime_ms": summarize(samples["restart.bridge_downtime"]),
                "op_accept_during_outage_ms": summarize(samples["restart.op_accept"]),
                "op_converged_after_restart_ms": summarize(samples["restart.op_converged"]),
                "bridge_up_to_stopped_ms": summarize(samples["restart.up_to_stopped"]),
                "stopped_while_down_ms": summarize(samples["restart.stopped_while_down"]),
                "finish_blackout_ms": summarize(samples["restart.finish_blackout"]),
                "switch_converged_ms": summarize(samples["restart.switch_converged"]),
                "read_latency_ms": summarize(samples["restart.read_latency"]),
                "read_probes_ok": sum(row["read_probes_ok"] for row in trials.restarts),
                "read_probes_err": sum(row["read_probes_err"] for row in trials.restarts),
                "trials": trials.restarts,
                "switch_trials": trials.switches,
            },
            "bridge_timing": bt.summarize_json(parsed_rows, parsed_web),
        }
        if target == "v2":
            result["hub"] = {
                **trials.bucket("hub", "downtime", "page_reconnected", "stop_converged", "gap_say_finished"),
                "trials": trials.handovers,
            }
            result["long_outage"] = trials.outage
            result["websocket"] = {
                "connections": ui.sockets,
                "frames": dict(ui.frames),
                "turns_pushed_cancelled": sum(status == "cancelled" for _, status in ui.pushed),
                "turns_pushed_done": sum(status == "done" for _, status in ui.pushed),
            }
        return result
    finally:
        cleanup_report = env.close()
        result["cleanup"] = cleanup_report
        if not saved_logs:
            with contextlib.suppress(OSError):
                env.copy_logs()
        if not keep_scratch:
            shutil.rmtree(scratch, ignore_errors=True)
        if left_behind(cleanup_report):
            sys.stderr.write(f"error: left over after cleanup: {cleanup_report}\n")


# -- High-load 18,700-record web push & page-DB reconcile performance regression gate -----------------------

class BusyThreads:
    """Spin N pure-Python threads to induce realistic GIL contention inside the same interpreter."""

    def __init__(self, count: int) -> None:
        self.count = count
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    def __enter__(self):
        self._stop.clear()

        def _spin():
            acc = 0
            while not self._stop.is_set():
                acc = (acc * 31 + 7) % 1000003

        self._threads = [threading.Thread(target=_spin, name=f"e2e-busy-{i}", daemon=True) for i in range(self.count)]
        for thread in self._threads:
            thread.start()
        return self

    def __exit__(self, *_exc):
        self._stop.set()
        for thread in self._threads:
            thread.join(timeout=5.0)
        self._threads.clear()


class _NullSyncHandler(http.server.BaseHTTPRequestHandler):
    """In-process loopback receiver for WebSync ``/openapi/sync/upsert`` during isolated high-load push benches."""

    def do_POST(self):
        length = int(self.headers.get("content-length") or 0)
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except ValueError:
            body = {}
        items = body.get("items") if isinstance(body, dict) else []
        count = len(items) if isinstance(items, list) else 0
        reply = json.dumps({"ok": True, "upserted": count, "contract": 115}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    def do_GET(self):
        reply = json.dumps({"ok": True, "items": []}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    def log_message(self, format, *args):
        return


def _bench_web_push(scratch: Path, *, records: int, questions: int, rounds: int = 10) -> dict:
    """Measure real ``WebSync.push_hot`` and ``WebSync.pass_once`` slice latencies at production scale."""
    from covey.app.web.web_sync import WebSync
    from covey.core import http_upstream, web_sync
    from covey.core import store as st
    from covey.core.state import write_json

    state = scratch / "web_push_state"
    (state / "jobs").mkdir(parents=True, exist_ok=True, mode=0o700)
    (state / "questions").mkdir(parents=True, exist_ok=True, mode=0o700)
    (state / "topics").mkdir(parents=True, exist_ok=True, mode=0o700)
    chat = "oc_perf_owner"
    now = time.time()
    rnd = random.Random(7)
    active = min(30, max(1, records // 600))
    recent = min(90, max(2, records // 200))
    topic_count = max(10, min(3000, records // 6))

    def _iso(ts: float) -> str:
        return dt.datetime.fromtimestamp(ts, dt.timezone.utc).isoformat(timespec="seconds")

    jobs_store = st.directory_store(state / "jobs")
    q_store = st.directory_store(state / "questions")
    # Seed in-memory directory stores directly to match 18.7k production index size, plus real topic files for hot topics.
    with jobs_store.lock:
        jobs_store._records.clear()
        jobs_store.fields.clear()
        jobs_store.index.clear()
        for bucket in jobs_store.active.values():
            bucket.clear()
        for i in range(records):
            age = 0.0 if i < active else rnd.uniform(1.0, 890.0) if i < active + recent else 1000.0 + i * 30.0
            tid = f"perf{i % topic_count:028x}"
            status = "running" if i < active else "done"
            rec = {
                "key": f"om_{i:032x}",
                "message_id": f"om_{i:032x}",
                "job_id": i + 1,
                "topic_id": tid,
                "chat_id": chat,
                "harness_id": "claude",
                "model": FAKE_MODEL,
                "status": status,
                "execution_status": "" if status == "running" else "done",
                "delivery_ok": status == "done",
                "revision": rnd.randrange(5, 80),
                "created_at": _iso(now - age - 10),
                "updated_at": _iso(now - age),
                "started_at": now - age - 10,
                **({"finished_at": now - age} if status == "done" else {}),
                "user_text": "问" * 240,
                "final_text": "答" * 480 if status == "done" else "",
            }
            jobs_store._put(rec["key"] + ".json", rec, rec["revision"], None)
        jobs_store.known = True
        jobs_store.following = True

    with q_store.lock:
        q_store._records.clear()
        q_store.fields.clear()
        q_store.index.clear()
        for bucket in q_store.active.values():
            bucket.clear()
        for i in range(questions):
            tid = f"perf{i % topic_count:028x}"
            pending = i < min(8, max(1, questions // 300))
            rec = {
                "token": f"tokperf{i:06d}",
                "chat_id": chat,
                "topic_id": tid,
                "job_id": i + 1,
                "status": "pending" if pending else "answered",
                "blocking": True,
                "display_pending": False,
                "revision": rnd.randrange(2, 16),
                "created_at": now - (30 if pending else 1000 + i * 20),
                "questions": [{
                    "id": "q1",
                    "header": "选项",
                    "question": "压测问题卡？",
                    "options": [{"label": "A（推荐）", "description": "默认"}, {"label": "B", "description": "备选"}],
                }],
            }
            q_store._put(rec["token"] + ".json", rec, rec["revision"], None)
        q_store.known = True
        q_store.following = True

    # Create real topic.json files for active + recent topics so Collector reads real metadata on tmpfs.
    for i in range(min(topic_count, active + recent)):
        tid = f"perf{i:028x}"
        write_json(state / "topics" / tid / "topic.json", {
            "schema_version": 1,
            "topic_id": tid,
            "chat_id": chat,
            "harness_id": "claude",
            "model": FAKE_MODEL,
            "topic_number": i + 1,
            "origin": {"title": f"压测话题 #{i + 1}"},
            "created_at": now - 3600,
            "updated_at": now - 10,
        })

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _NullSyncHandler)
    port = server.server_address[1]
    srv_thread = threading.Thread(target=server.serve_forever, name="e2e-null-sync", daemon=True)
    srv_thread.start()
    home_root = scratch if _is_local_disk(scratch) else Path(tempfile.mkdtemp(prefix="covey-page-home-", dir=str(_local_disk_base())))
    if home_root != scratch:
        os.chmod(home_root, 0o700)
    home_dirs = _isolated_home_dirs(home_root)
    data_dir = scratch / "perf_data"
    lock_dir = scratch / "perf_lock"
    data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    key_path = scratch / "perf-key"
    key_path.write_text("perf-key\n", encoding="utf-8")
    key_path.chmod(0o600)
    cfg_path = scratch / "perf-web.json"
    write_json(cfg_path, {"base_url": f"http://127.0.0.1:{port}/openapi", "key_file": str(key_path)})
    scoped_env = {
        "HOME": str(home_dirs["home"]),
        "XDG_STATE_HOME": str(home_dirs["xdg_state"]),
        "XDG_CACHE_HOME": str(home_dirs["xdg_cache"]),
        "XDG_CONFIG_HOME": str(home_dirs["xdg_config"]),
        web_sync.CONFIG_ENV: str(cfg_path),
        "COVEY_DATA_HOME": str(data_dir),
        "COVEY_LOCK_ROOT": str(lock_dir),
        "COVEY_EXTENSIONS": "",
    }
    _assert_isolated_local_roots({**os.environ, **scoped_env}, home_root)
    try:
        with _scoped_environ(scoped_env):
            runtime = SimpleNamespace(
                log=lambda *args, **kwargs: None,
                shutdown=threading.Event(),
                owner_open_id="ou_perf_owner",
                access=SimpleNamespace(
                    owner_chat=lambda: chat,
                    owner_space=lambda: chat,
                    is_owner=lambda user: user == "ou_perf_owner",
                    web_groups=lambda: {},
                ),
                jobs=SimpleNamespace(topic_jobs=lambda topic, c: []),
            )
            harnesses = {"claude": SimpleNamespace(spec=SimpleNamespace(title="Claude Code"))}
            env = SimpleNamespace(state_dir=state, runtime=runtime, topics=SimpleNamespace(target=lambda *_: None, harnesses=harnesses))
            sync = WebSync(runtime, env)
            sync.client.opener = http_upstream.opener(direct=True)
            # Warm once so cold cache initialization is separated from steady-state push latency.
            sync.push_hot(now)
            sync.pass_once(now)

            def _measure_hot(n: int) -> list[float]:
                out: list[float] = []
                for k in range(n):
                    t0 = time.perf_counter()
                    sync.push_hot(now + 2 + k)
                    out.append(round((time.perf_counter() - t0) * 1000.0, 3))
                return out

            def _measure_pass(n: int) -> list[float]:
                out: list[float] = []
                for k in range(n):
                    t0 = time.perf_counter()
                    sync.pass_once(now + 100 + k)
                    out.append(round((time.perf_counter() - t0) * 1000.0, 3))
                return out

            hot_idle = _measure_hot(rounds)
            pass_idle = _measure_pass(min(rounds, 8))
            with BusyThreads(4):
                hot_busy4 = _measure_hot(max(4, rounds // 2))
                pass_busy4 = _measure_pass(min(6, max(3, rounds // 2)))
            return {
                "records": records,
                "questions": questions,
                "push_hot_idle_ms": summarize(hot_idle),
                "push_hot_busy4_ms": summarize(hot_busy4),
                "pass_slice_idle_ms": summarize(pass_idle),
                "pass_slice_busy4_ms": summarize(pass_busy4),
            }
    finally:
        server.shutdown()
        server.server_close()
        if home_root != scratch:
            shutil.rmtree(home_root, ignore_errors=True)
        # Drop our synthetic stores from the process-global cache so nothing leaks into later tests.
        with st._guard:
            st._stores.pop(str((state / "jobs").absolute()), None)
            st._stores.pop(str((state / "questions").absolute()), None)


def _bench_state_reconcile(scratch: Path, *, records: int, questions: int, run_full: bool = True,
                           keep_scratch: bool = False) -> dict:
    """Measure local-mode state service write-hook, incremental reconcile, and chunked full reconcile under load."""
    from covey.core import store as st
    from covey.core.statuses import NOT_ENDED
    from covey.state import client as state_client
    from covey.state import place

    base = scratch / "state_bench"
    for sub in ("lock", "log", "page", "page/state", "files", "files/jobs"):
        (base / sub).mkdir(parents=True, exist_ok=True, mode=0o700)
    home_root = scratch if _is_local_disk(scratch) else Path(tempfile.mkdtemp(prefix="covey-page-home-", dir=str(_local_disk_base())))
    if home_root != scratch:
        os.chmod(home_root, 0o700)
    home_dirs = _isolated_home_dirs(home_root)
    guard = ProcessGuard(
        manifest_path=scratch / MANIFEST_NAME,
        scratch_dir=scratch,
        keep_scratch=keep_scratch,
    )
    if home_root != scratch:
        guard.add_cleanup_dir(home_root)
    lock_dir = base / "lock"
    extra_lock_dir: Path | None = None
    if len(str(lock_dir)) > 55:
        extra_lock_dir = Path(tempfile.mkdtemp(prefix="cvl-", dir=str(_local_disk_base())))
        os.chmod(extra_lock_dir, 0o700)
        lock_dir = extra_lock_dir
        guard.add_cleanup_dir(extra_lock_dir)
    svc_env = {
        **os.environ,
        "HOME": str(home_dirs["home"]),
        "XDG_STATE_HOME": str(home_dirs["xdg_state"]),
        "XDG_CACHE_HOME": str(home_dirs["xdg_cache"]),
        "XDG_CONFIG_HOME": str(home_dirs["xdg_config"]),
        "COVEY_LOCK_ROOT": str(lock_dir),
    }
    _assert_isolated_local_roots(svc_env, home_root)
    guard.start_reaper()
    sock = place.socket_path(str(lock_dir), place.service_key(base / "page"))
    svc_log = base / "state_svc.log"
    svc = guard.spawn(
        "state-service",
        [
            PYTHON, "-B", str(REPO / "bin" / "covey_state.py"),
            "serve",
            "--state-dir", str(base / "page"),
            "--lock-root", str(lock_dir),
            "--log-dir", str(base / "log"),
        ],
        cwd=REPO,
        env=svc_env,
        log_path=svc_log,
    )
    cli = None
    try:
        for _ in range(400):
            if svc.poll() is not None:
                tail = svc_log.read_text(encoding="utf-8", errors="replace")[-1500:]
                raise RuntimeError(f"covey_state exited early rc={svc.returncode}:\n{tail}")
            try:
                if state_client.ping(sock).get("warm"):
                    break
            except (OSError, RuntimeError, ValueError):
                pass
            time.sleep(0.05)
        else:
            raise RuntimeError("covey_state did not become warm within 20s")

        active = min(30, max(1, records // 600))
        recent = min(90, max(2, records // 200))
        rnd = random.Random(3)
        now = time.time()

        def _stamp(ts: float) -> str:
            return dt.datetime.fromtimestamp(ts, dt.timezone.utc).isoformat(timespec="seconds")

        show_keys = ("status", "execution_status", "model", "job_id", "topic_id", "user_text",
                     "status_message", "started_at", "finished_at")

        def _turn_row(key: str, rec: dict) -> dict:
            return {
                "job_key": key,
                "job_id": rec["job_id"],
                "topic_id": rec["topic_id"],
                "legacy_chat_id": "",
                "status": rec["status"],
                "execution_status": rec["execution_status"],
                "final_text": rec["final_text"] if rec["status"] != "running" else "",
                "payload_json": json.dumps({"src": rec["revision"], **{k: rec.get(k) for k in show_keys}}, ensure_ascii=False),
            }

        mem = st.JsonDirectoryStore(base / "files" / "jobs")
        for i in range(records):
            age = 0.0 if i < active else rnd.uniform(1.0, 890.0) if i < active + recent else 1000.0 + i * 30.0
            rec = {
                "key": f"om_{i:032x}",
                "job_id": i + 1,
                "topic_id": f"t{i % max(10, min(3000, records // 6))}",
                "chat_id": "oc_owner",
                "status": "running" if i < active else "done",
                "execution_status": "" if i < active else "done",
                "model": FAKE_MODEL,
                "revision": rnd.randrange(20, 200),
                "updated_at": _stamp(now - age),
                "user_text": "问" * 330,
                "final_text": "答" * 770,
            }
            name = rec["key"] + ".json"
            mem._records[name] = rec
            mem.fields[name] = st._fields_of(rec)
            mem._update_active(name, rec)
        mem.known = True
        all_names = list(mem.fields)
        cli = state_client.Client(sock, "page_e2e_bench")

        def _upsert_batch(names: list[str]) -> None:
            cli.call("tx.batch", {
                "ops": [{
                    "op": "upsert",
                    "args": {"table": "turns", "row": _turn_row(n[:-5], mem._records[n]), "append_change": False},
                } for n in names]
            }, timeout=30)

        t_seed = time.perf_counter()
        for off in range(0, records, 100):
            _upsert_batch(all_names[off:off + 100])
        seed_turns_s = round(time.perf_counter() - t_seed, 3)

        # Seed questions too so DB footprint & question incremental checks match production volume.
        t_q = time.perf_counter()
        q_ops = []
        for i in range(questions):
            token = f"tokb{i:08d}"
            q_ops.append({
                "op": "upsert",
                "args": {
                    "table": "questions",
                    "row": {
                        "token": token,
                        "topic_id": f"t{i % max(10, min(3000, records // 6))}",
                        "job_id": i + 1,
                        "status": "pending" if i < 6 else "answered",
                        "created_at": now - (60 if i < 6 else 3600 + i * 10),
                        "payload_json": json.dumps({"src": 5, "page_status": "open" if i < 6 else "answered", "title": "压测问题"}, ensure_ascii=False),
                    },
                    "append_change": False,
                },
            })
            if len(q_ops) >= 200 or i == questions - 1:
                cli.call("tx.batch", {"ops": q_ops}, timeout=30)
                q_ops.clear()
        seed_questions_s = round(time.perf_counter() - t_q, 3)

        # Part A: zero-disk-I/O write-thread enqueue hook latency (idle & 4 busy threads)
        want: dict = {}
        hook_lock = threading.Lock()
        bell = threading.Event()
        stop_drain = threading.Event()
        owner_chat = "oc_owner"

        def _note_hook(folder: Path, name: str, data: bytes, rec: dict | None) -> None:
            if folder.name not in ("jobs", "questions"):
                return
            if rec is not None and rec.get("chat_id") != owner_chat:
                return
            with hook_lock:
                want[(folder.name, name)] = (rec, data)
            if not bell.is_set():
                bell.set()

        def _drain_loop() -> None:
            while not stop_drain.is_set():
                bell.wait(0.05)
                bell.clear()
                with hook_lock:
                    got = dict(want)
                    want.clear()
                for (_f, _n), (rec, _d) in got.items():
                    if rec is not None:
                        json.dumps({k: rec.get(k) for k in show_keys}, ensure_ascii=False)

        drainer = threading.Thread(target=_drain_loop, name="e2e-hook-drain", daemon=True)
        drainer.start()
        try:
            def _run_hook(iters: int) -> list[float]:
                folder = Path("/s/jobs")
                samples: list[float] = []
                for idx in range(iters):
                    nm = all_names[idx % records]
                    rec = mem._records[nm]
                    t0 = time.perf_counter()
                    _note_hook(folder, nm, b"", rec)
                    samples.append((time.perf_counter() - t0) * 1e6)
                    if idx % 50 == 0:
                        time.sleep(0.001)
                return samples

            hook_idle_us = _run_hook(min(10000, max(1000, records)))
            with BusyThreads(4):
                hook_busy4_us = _run_hook(min(4000, max(600, records // 3)))
        finally:
            stop_drain.set()
            bell.set()
            drainer.join(timeout=5.0)

        # Part B: incremental reconcile (active + recent 15m turns + 5 stale patched + pending questions check)
        def _incremental_once() -> tuple[float, float, int, int]:
            edge = _stamp(time.time() - 900)
            t0 = time.perf_counter()
            with mem.lock:
                names = set(mem.active.get("not_ended", ()))
                if not names:
                    names = {n for n, f in mem.fields.items() if f.get("status") in NOT_ENDED}
                names |= {n for n, f in list(mem.fields.items()) if (f.get("updated_at") or edge) >= edge}
            scan_ms = (time.perf_counter() - t0) * 1000.0
            ordered = sorted(names)
            have: dict[str, int] = {}
            for off in range(0, len(ordered), 200):
                got = cli.call("table.list", {
                    "table": "turns",
                    "where": {"job_key": {"in": [n[:-5] for n in ordered[off:off + 200]]}},
                    "columns": "full",
                    "limit": 200,
                }, timeout=30)
                for item in got["rows"]:
                    have[item["job_key"]] = json.loads(item["payload_json"])["src"]
            late = [n for n in ordered if have.get(n[:-5]) != mem._records[n]["revision"]]
            if late:
                _upsert_batch(late)
            # Also check open questions in page DB (anti-stuck reverse lookup).
            cli.call("table.list", {
                "table": "questions",
                "where": {"status": "pending"},
                "columns": "full",
                "limit": 200,
            }, timeout=30)
            return (time.perf_counter() - t0) * 1000.0, scan_ms, len(ordered), len(late)

        def _measure_inc(trials: int) -> dict:
            sample_pool = all_names[:min(len(all_names), active + recent)]
            for nm in rnd.sample(sample_pool, min(5, len(sample_pool))):
                mem._records[nm] = {**mem._records[nm], "revision": mem._records[nm]["revision"] + 1}
            rows = [_incremental_once() for _ in range(trials)]
            return {
                "total_ms": summarize([r[0] for r in rows]),
                "scan_mem_p50_ms": (summarize([r[1] for r in rows]) or {}).get("p50"),
                "candidates": rows[0][2],
                "first_patched": rows[0][3],
            }

        inc_idle = _measure_inc(10)
        with BusyThreads(2):
            inc_busy2 = _measure_inc(8)
        with BusyThreads(4):
            inc_busy4 = _measure_inc(8)

        # Part C: startup chunked full reconcile vs burst, plus sibling worker latency impact
        def _full_scan(chunk_size: int, rest_s: float) -> dict:
            last, matched, t0 = "", 0, time.perf_counter()
            chunks_ms: list[float] = []
            while True:
                c0 = time.perf_counter()
                got = cli.call("table.list", {
                    "table": "turns",
                    "where": {"job_key": {"gt": last}},
                    "columns": "full",
                    "limit": chunk_size,
                }, timeout=60)["rows"]
                for item in got:
                    if json.loads(item["payload_json"])["src"] == mem._records[item["job_key"] + ".json"]["revision"]:
                        matched += 1
                chunks_ms.append((time.perf_counter() - c0) * 1000.0)
                if not got:
                    break
                last = got[-1]["job_key"]
                if rest_s > 0:
                    time.sleep(rest_s)
            return {
                "total_s": round(time.perf_counter() - t0, 3),
                "matched": matched,
                "chunk_ms": summarize(chunks_ms),
            }

        def _with_sibling(fn=None) -> tuple[object, dict | None]:
            latencies: list[float] = []
            stop_sib = threading.Event()

            def _worker():
                while not stop_sib.is_set():
                    w0 = time.perf_counter()
                    acc = 0
                    for _ in range(120000):
                        acc = (acc * 31 + 7) % 1000003
                    latencies.append((time.perf_counter() - w0) * 1000.0)
                    time.sleep(0.005)

            th = threading.Thread(target=_worker, name="e2e-sibling", daemon=True)
            th.start()
            try:
                out = fn() if fn is not None else time.sleep(2.5)
            finally:
                stop_sib.set()
                th.join(timeout=5.0)
            return out, summarize(latencies)

        full_out: dict = {}
        if run_full:
            _, sib_alone = _with_sibling()
            burst_res, sib_burst = _with_sibling(lambda: _full_scan(500, 0.0))
            chunk_res, sib_chunk = _with_sibling(lambda: _full_scan(200, 0.2))
            with BusyThreads(2):
                chunk_busy2 = _full_scan(200, 0.2)
            full_out = {
                "sibling_alone_ms": sib_alone,
                "sibling_burst_ms": sib_burst,
                "sibling_chunked_ms": sib_chunk,
                "burst_500_0s": burst_res,
                "chunked_200_02s": chunk_res,
                "chunked_200_02s_busy2": chunk_busy2,
            }

        status_info = state_client.request(sock, "status", {})
        return {
            "records": records,
            "questions": questions,
            "seed_turns_s": seed_turns_s,
            "seed_questions_s": seed_questions_s,
            "db_mb": round(float(status_info.get("db_bytes", 0)) / 1e6, 2),
            "service_rss_mb": process_rss_mb(svc.pid),
            "write_hook_idle_us": summarize(hook_idle_us, unit="us"),
            "write_hook_busy4_us": summarize(hook_busy4_us, unit="us"),
            "incremental_idle": inc_idle,
            "incremental_busy2": inc_busy2,
            "incremental_busy4": inc_busy4,
            "full_reconcile": full_out,
        }
    finally:
        if cli is not None:
            cli.close()
        guard.cleanup()
        if extra_lock_dir is not None:
            shutil.rmtree(extra_lock_dir, ignore_errors=True)
        if home_root != scratch:
            shutil.rmtree(home_root, ignore_errors=True)


def evaluate_gates(report: dict) -> dict:
    """Evaluate Blueprint performance redlines and E2E blueprint targets on a ``page_e2e.py`` report."""
    checks: list[dict] = []
    perf = report.get("perf") if isinstance(report.get("perf"), dict) else {}
    sr = perf.get("state_reconcile") if isinstance(perf.get("state_reconcile"), dict) else {}
    if sr:
        hook_busy4 = sr.get("write_hook_busy4_us") or {}
        if "p99" in hook_busy4:
            val = float(hook_busy4["p99"])
            limit = PERF_GATES["write_hook_busy4_p99_us"]
            checks.append({"name": "write_hook_busy4_p99_us", "actual": val, "limit": limit, "unit": "us", "passed": val < limit})
        inc_busy4 = (sr.get("incremental_busy4") or {}).get("total_ms") or {}
        if "max" in inc_busy4:
            val = float(inc_busy4["max"])
            limit = PERF_GATES["incremental_reconcile_busy4_max_ms"]
            checks.append({"name": "incremental_reconcile_busy4_max_ms", "actual": val, "limit": limit, "unit": "ms", "passed": val < limit})
        full_b2 = ((sr.get("full_reconcile") or {}).get("chunked_200_02s_busy2") or {}).get("chunk_ms") or {}
        if "max" in full_b2:
            val = float(full_b2["max"])
            limit = PERF_GATES["full_chunk_busy2_max_ms"]
            checks.append({"name": "full_chunk_busy2_max_ms", "actual": val, "limit": limit, "unit": "ms", "passed": val < limit})

    e2e_checks: list[dict] = []
    e2e = report.get("e2e") if isinstance(report.get("e2e"), dict) else {}
    if e2e:
        e2e_specs = (
            ("stop_p50_ms", (e2e.get("stop") or {}).get("display_ms"), "p50"),
            ("stop_p90_ms", (e2e.get("stop") or {}).get("display_ms"), "p90"),
            ("say_enqueue_p50_ms", (e2e.get("say") or {}).get("enqueue_ms"), "p50"),
            ("say_enqueue_p90_ms", (e2e.get("say") or {}).get("enqueue_ms"), "p90"),
            ("say_accept_p50_ms", (e2e.get("say") or {}).get("accept_ms"), "p50"),
            ("say_accept_p90_ms", (e2e.get("say") or {}).get("accept_ms"), "p90"),
            ("answer_accept_p50_ms", (e2e.get("answer") or {}).get("accept_ms"), "p50"),
            ("answer_converged_p50_ms", (e2e.get("answer") or {}).get("converged_ms"), "p50"),
            ("finish_display_p50_ms", (e2e.get("finish") or {}).get("display_ms"), "p50"),
            ("finish_display_p90_ms", (e2e.get("finish") or {}).get("display_ms"), "p90"),
        )
        targets = E2E_TARGETS
        if e2e.get("target") == "v2":
            offline = (e2e.get("restart") or {}).get("stopped_while_down_ms")
            e2e_specs += (("offline_stop_p50_ms", offline, "p50"), ("offline_stop_p90_ms", offline, "p90"))
            targets = {**E2E_TARGETS, **OFFLINE_STOP_TARGETS}
        for name, bucket, stat in e2e_specs:
            # A target nothing was measured for is missed. Below ten samples no rank is a p90 (of three it would be the
            # middle one), so the slowest is held to that limit.
            val = None if bucket is None else float(bucket["max" if stat == "p90" and bucket["n"] < 10 else stat])
            limit = targets[name]
            e2e_checks.append({"name": name, "actual": val, "limit": limit, "unit": "ms", "passed": val is not None and val <= limit})
        if "failure" in e2e:
            checks.append({"name": "trials_completed", "actual": float(bool(e2e["failure"])), "limit": 1.0, "unit": "failed",
                           "passed": not e2e["failure"]})
        if "cleanup" in e2e:
            left = left_behind(e2e["cleanup"])
            checks.append({"name": "sandbox_leftovers", "actual": float(left), "limit": 1.0, "unit": "left", "passed": left == 0})
    enforced = checks + (e2e_checks if e2e.get("target") == "v2" else [])
    return {
        "passed": all(c["passed"] for c in enforced),
        "checks": checks,
        "e2e_targets": e2e_checks,
        "e2e_targets_enforced": e2e.get("target") == "v2",
    }


def run_perf(out_dir: Path, *, records: int = 18700, questions: int = 3034, rounds: int = 10,
             run_full: bool = True, scratch_base: Path | None = None, keep_scratch: bool = False) -> dict:
    """Run both high-load old web push and local-mode page-DB reconcile benchmarks on an isolated local disk."""
    out_dir.mkdir(parents=True, exist_ok=True)
    base_tmp = _local_disk_base(scratch_base)
    sweep_stale_orphans([base_tmp])
    scratch = Path(tempfile.mkdtemp(prefix="covey-page-perf-", dir=str(base_tmp)))
    os.chmod(scratch, 0o700)
    try:
        web_push = _bench_web_push(scratch, records=records, questions=questions, rounds=rounds)
        state_reconcile = _bench_state_reconcile(
            scratch, records=records, questions=questions, run_full=run_full, keep_scratch=keep_scratch,
        )
        return {
            "web_push": web_push,
            "state_reconcile": state_reconcile,
        }
    finally:
        if not keep_scratch:
            shutil.rmtree(scratch, ignore_errors=True)


def _format_summary_text(report: dict) -> str:
    lines = [
        f"Covey 2.0 Page Acceptance Report (commit={report['host']['commit']}, load1={report['host']['loadavg'][0]})",
    ]
    e2e = report.get("e2e")
    if isinstance(e2e, dict):
        rows = []
        for label, metric in (
            ("stop.accept_ms", (e2e.get("stop") or {}).get("accept_ms")),
            ("stop.display_ms", (e2e.get("stop") or {}).get("display_ms")),
            ("stop.runner_process_exit_ms", (e2e.get("stop") or {}).get("runner_process_exit_ms")),
            ("stop.settled_display_ms", (e2e.get("stop") or {}).get("settled_display_ms")),
            ("stop.settled_runner_process_exit_ms", (e2e.get("stop") or {}).get("settled_runner_process_exit_ms")),
            ("say.accept_ms", (e2e.get("say") or {}).get("accept_ms")),
            ("say.enqueue_ms", (e2e.get("say") or {}).get("enqueue_ms")),
            ("answer.accept_ms", (e2e.get("answer") or {}).get("accept_ms")),
            ("answer.converged_ms", (e2e.get("answer") or {}).get("converged_ms")),
            ("finish.display_ms", (e2e.get("finish") or {}).get("display_ms")),
            ("restart.downtime_ms", (e2e.get("restart") or {}).get("bridge_downtime_ms")),
            ("restart.op_converged_ms", (e2e.get("restart") or {}).get("op_converged_after_restart_ms")),
            ("restart.stopped_while_down_ms", (e2e.get("restart") or {}).get("stopped_while_down_ms")),
            ("restart.finish_blackout_ms", (e2e.get("restart") or {}).get("finish_blackout_ms")),
            ("restart.switch_converged_ms", (e2e.get("restart") or {}).get("switch_converged_ms")),
            ("hub.downtime_ms", (e2e.get("hub") or {}).get("downtime_ms")),
            ("hub.page_reconnected_ms", (e2e.get("hub") or {}).get("page_reconnected_ms")),
            ("hub.stop_converged_ms", (e2e.get("hub") or {}).get("stop_converged_ms")),
        ):
            if isinstance(metric, dict):
                rows.append((label, metric["n"], f"{metric['p50']:.1f}", f"{metric['p90']:.1f}", f"{metric['max']:.1f}"))
        if rows:
            lines += ["", f"E2E Baseline (target={e2e.get('target', 'old')}, ms)",
                      bt.table(rows, ("metric", "n", "p50", "p90", "max"))]
    perf = report.get("perf")
    if isinstance(perf, dict):
        wp = perf.get("web_push") or {}
        sr = perf.get("state_reconcile") or {}
        rows = []
        for label, metric in (
            ("web_push.hot_idle", wp.get("push_hot_idle_ms")),
            ("web_push.hot_busy4", wp.get("push_hot_busy4_ms")),
            ("web_push.pass_idle", wp.get("pass_slice_idle_ms")),
            ("web_push.pass_busy4", wp.get("pass_slice_busy4_ms")),
            ("state.write_hook_idle", sr.get("write_hook_idle_us")),
            ("state.write_hook_busy4", sr.get("write_hook_busy4_us")),
            ("state.inc_reconcile_idle", (sr.get("incremental_idle") or {}).get("total_ms")),
            ("state.inc_reconcile_busy2", (sr.get("incremental_busy2") or {}).get("total_ms")),
            ("state.inc_reconcile_busy4", (sr.get("incremental_busy4") or {}).get("total_ms")),
        ):
            if isinstance(metric, dict):
                rows.append((label, metric["unit"], metric["n"], f"{metric['p50']:.2f}", f"{metric['p90']:.2f}", f"{metric['max']:.2f}"))
        if rows:
            lines += ["", "High-Load Performance & Reconcile Gate",
                      bt.table(rows, ("metric", "unit", "n", "p50", "p90", "max"))]
    gates = report.get("gates")
    if isinstance(gates, dict) and gates.get("checks"):
        gate_rows = [
            (c["name"], f"{c['actual']:.2f} {c['unit']}", f"< {c['limit']:.2f} {c['unit']}", "PASS" if c["passed"] else "FAIL")
            for c in gates["checks"]
        ]
        lines += ["", "Perf Redline Gates", bt.table(gate_rows, ("gate", "actual", "limit", "status"))]
    if isinstance(gates, dict) and gates.get("e2e_targets"):
        mode_note = "enforced" if gates.get("e2e_targets_enforced") else "advisory on target=old"
        t_rows = [
            (c["name"], "no samples" if c["actual"] is None else f"{c['actual']:.2f} {c['unit']}",
             f"<= {c['limit']:.2f} {c['unit']}", "PASS" if c["passed"] else "MISS")
            for c in gates["e2e_targets"]
        ]
        lines += ["", f"E2E Blueprint Targets ({mode_note})", bt.table(t_rows, ("target", "actual", "limit", "status"))]
    return "\n".join(lines)


@contextlib.contextmanager
def _exit_on_signals():
    """SIGTERM and SIGINT leave through every ``finally`` for the time of a ``with``; the handlers of before come back after."""
    def _handle(signum, _frame):
        raise SystemExit(128 + signum)
    before = {number: signal.signal(number, _handle) for number in (signal.SIGTERM, signal.SIGINT)}
    try:
        yield
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


def main(argv=None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    if args_list and args_list[0] == "_fake_cli":
        return run_fake_cli(args_list[1] if len(args_list) > 1 else "", args_list[2:])
    if args_list and args_list[0] == "_reaper":
        return run_reaper(args_list[1] if len(args_list) > 1 else "")
    if args_list and args_list[0] == "_hub":
        return run_hub(*args_list[1:4])

    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)

    def _add_common(p):
        p.add_argument("--out", type=Path, required=True, help="output directory for JSON report and collected logs")
        p.add_argument("--scratch-dir", type=Path, default=None, help="override local temp base dir (default: /var/tmp)")
        p.add_argument("--keep-scratch", action="store_true", help="preserve scratch directory for debugging")
        p.add_argument("--enforce-gates", action="store_true",
                       help="exit 1 if any enforced redline gate fails (a run that stopped or left something behind always does)")

    p_e2e = sub.add_parser("e2e", help="run real-process + headless Chromium 5-metric E2E baseline (use browser_env.playwright_python())")
    _add_common(p_e2e)
    p_e2e.add_argument("--build", type=Path, required=True, help="web build directory (dist-selfhost for old, dist-v2 for v2)")
    p_e2e.add_argument("--target", choices=("old", "v2"), default="old",
                       help="page under test: the self-hosted one (old) or Covey 2.0's behind covey-hub (v2)")
    p_e2e.add_argument("--runs", type=int, default=3, help="trials per core metric (stop/say/answer/finish)")
    p_e2e.add_argument("--restart-runs", type=int, default=2, help="restart/upgrade blackout trials")
    p_e2e.add_argument("--restart-gap", type=float, default=1.0, help="seconds Bridge stays down before restart")
    p_e2e.add_argument("--browser", default="", help="optional explicit Chromium/headless_shell executable")

    p_perf = sub.add_parser("perf", help="run 18,700-record high-load web push & page-DB reconcile benchmark")
    _add_common(p_perf)
    p_perf.add_argument("--records", type=int, default=18700, help="simulated job/turn record count (default 18700)")
    p_perf.add_argument("--questions", type=int, default=3034, help="simulated question record count (default 3034)")
    p_perf.add_argument("--rounds", type=int, default=10, help="measurement rounds per web push scenario")
    p_perf.add_argument("--skip-full", action="store_true", help="skip chunked full reconcile (faster smoke run)")

    p_all = sub.add_parser("all", help="run both E2E 5-metric baseline and high-load perf regression gate")
    _add_common(p_all)
    p_all.add_argument("--build", type=Path, required=True, help="web build directory (dist-selfhost for old, dist-v2 for v2)")
    p_all.add_argument("--target", choices=("old", "v2"), default="old",
                       help="page under test: the self-hosted one (old) or Covey 2.0's behind covey-hub (v2)")
    p_all.add_argument("--runs", type=int, default=3, help="trials per core metric")
    p_all.add_argument("--restart-runs", type=int, default=2, help="restart/upgrade blackout trials")
    p_all.add_argument("--restart-gap", type=float, default=1.0, help="seconds Bridge stays down before restart")
    p_all.add_argument("--browser", default="", help="optional explicit Chromium/headless_shell executable")
    p_all.add_argument("--records", type=int, default=18700, help="simulated job/turn record count")
    p_all.add_argument("--questions", type=int, default=3034, help="simulated question record count")
    p_all.add_argument("--rounds", type=int, default=10, help="measurement rounds per web push scenario")
    p_all.add_argument("--skip-full", action="store_true", help="skip chunked full reconcile")

    p_cmp = sub.add_parser("compare", help="compare two page_e2e.py JSON reports side by side")
    p_cmp.add_argument("--before", type=Path, required=True, help="baseline JSON report")
    p_cmp.add_argument("--after", type=Path, required=True, help="candidate JSON report")
    p_cmp.add_argument("--json", action="store_true", help="emit comparison as JSON")

    p_clean = sub.add_parser("cleanup", help="sweep any stale orphan processes and scratch dirs left by SIGKILL")
    p_clean.add_argument("--scratch-dir", type=Path, default=None, help="additional scratch root to scan")

    args = parser.parse_args(args_list)
    with _exit_on_signals():
        return _run_command(args, parser)


def _run_command(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    if args.cmd == "cleanup":
        extra = [args.scratch_dir.expanduser().resolve()] if args.scratch_dir else None
        swept = sweep_stale_orphans(extra)
        print(json.dumps({"swept": swept}, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "compare":
        before = bt.load_json_report(args.before, parser)
        after = bt.load_json_report(args.after, parser)
        b_label = f"{args.before.parent.name}/{args.before.name}" if args.before.name == args.after.name else args.before.name
        a_label = f"{args.after.parent.name}/{args.after.name}" if args.before.name == args.after.name else args.after.name
        diff = bt.compare_reports(before, after, before_label=b_label, after_label=a_label)
        print(json.dumps(diff, ensure_ascii=False, indent=2) if args.json else bt.format_comparison(diff))
        if diff.get("unit_mismatches"):
            print(f"error: {diff['unit_mismatches']} metric(s) have incompatible units", file=sys.stderr)
            return 2
        return 0

    report: dict = {"schema_version": 1, "host": host_snapshot()}
    if args.cmd in ("e2e", "all"):
        report["e2e"] = run_e2e(
            args.build.expanduser().resolve(),
            args.out.expanduser().resolve(),
            target=args.target,
            runs=args.runs,
            restart_runs=args.restart_runs,
            restart_gap_s=args.restart_gap,
            browser_path=args.browser,
            scratch_base=args.scratch_dir.expanduser().resolve() if args.scratch_dir else None,
            keep_scratch=args.keep_scratch,
        )
    if args.cmd in ("perf", "all"):
        report["perf"] = run_perf(
            args.out.expanduser().resolve(),
            records=args.records,
            questions=args.questions,
            rounds=args.rounds,
            run_full=not args.skip_full,
            scratch_base=args.scratch_dir.expanduser().resolve() if args.scratch_dir else None,
            keep_scratch=args.keep_scratch,
        )
    report["gates"] = evaluate_gates(report)
    out_dir = args.out.expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    report_path = out_dir / "baseline.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    summary_text = _format_summary_text(report)
    (out_dir / "summary.txt").write_text(summary_text + "\n", encoding="utf-8")
    print(summary_text)
    print(f"\nReport written to: {report_path}")
    if report.get("e2e", {}).get("failure"):
        print(f"error: the trials stopped at: {report['e2e']['failure']}", file=sys.stderr)
        return 1
    if "e2e" in report and left_behind(report["e2e"]["cleanup"]):  # Said on stderr by run_e2e.
        return 1
    if args.enforce_gates and not report["gates"]["passed"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
