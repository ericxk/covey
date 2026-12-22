#!/usr/bin/env python3
"""Covey 2.0 task-line acceptance bench and high-load performance regression gate.

    <playwright-python> -B scripts/page_e2e.py e2e --build /absolute/covey-web --out /absolute/out [--runs 3]
    python3 -B scripts/page_e2e.py perf --out /absolute/out [--records 18700] [--enforce-gates]
    <playwright-python> -B scripts/page_e2e.py all --build /absolute/covey-web --out /absolute/out
    python3 -B scripts/page_e2e.py compare --before base.json --after after.json [--json]
    python3 -B scripts/page_e2e.py cleanup [--scratch-dir /var/tmp]

For ``e2e`` / ``all``, use the Playwright-equipped Python returned by
``covey.core.browser_env.playwright_python()`` so Chromium matches the installed revision.

Runs completely isolated real processes (self-hosted web server, Bridge in local web-only core mode,
detached task runners with a deterministic stream-json CLI fixture, local-mode state service, and an
ephemeral headless Chromium browser) on a host-local non-tmpfs directory (default ``/var/tmp``) so
``covey.core.local_paths`` never falls back to the real ``$HOME`` or ``~/.cache/covey``. Every spawned
process group and any detached runner recorded under the scratch state directory is terminated on exit
and guarded by a pipe-EOF reaper plus startup orphan sweep so even ``SIGKILL`` leaves zero orphans.
"""
from __future__ import annotations

import argparse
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
import threading
import time
import urllib.error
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
    "say_accept_p50_ms": 300.0,
    "say_accept_p90_ms": 1000.0,
    "answer_accept_p50_ms": 300.0,
    "answer_converged_p50_ms": 2000.0,
    "finish_display_p50_ms": 1000.0,
    "finish_display_p90_ms": 3000.0,
}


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
def _scoped_environ(updates: dict[str, str]):
    """Temporarily apply ``updates`` to ``os.environ`` and restore every touched key on exit."""
    saved = {key: os.environ.get(key) for key in updates}
    os.environ.update(updates)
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
        return {"manifest": str(manifest_path), "groups_swept": [], "detached_swept": [], "removed": False}
    if not isinstance(info, dict):
        return {"manifest": str(manifest_path), "groups_swept": [], "detached_swept": [], "removed": False}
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
                [sys.executable, "-B", str(Path(__file__).resolve()), "_reaper", str(self.manifest_path)],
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

        delay_part = arg.split(":", 1)[0]
        delay_ms = float(delay_part) if delay_part.replace(".", "", 1).isdigit() else 150.0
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
        while not stop_requested.is_set() and time.monotonic() < deadline:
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


class IsolatedEnv:
    """Manage one isolated self-hosted web workbench + local web-only Bridge + process guard."""

    def __init__(self, build_dir: Path, scratch: Path, out_dir: Path, *, keep_scratch: bool = False) -> None:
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
        self.home_dir = self.local_home_root / "home"
        self.xdg_state = self.local_home_root / "xdg-state"
        self.xdg_cache = self.local_home_root / "xdg-cache"
        self.xdg_config = self.local_home_root / "xdg-config"
        self.claude_cfg = self.local_home_root / "claude_cfg"
        self.events_file = scratch / "fake-cli-events.jsonl"
        self.bridge_log = scratch / "bridge.log"
        self.server_log = scratch / "selfhost.log"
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

    def _main_js(self) -> Path:
        for cand in (
            self.build_dir / "dist-selfhost" / "server" / "selfhost" / "main.js",
            self.build_dir / "server" / "selfhost" / "main.js",
        ):
            if cand.is_file():
                return cand
        raise SystemExit(f"找不到自托管构建入口 main.js：{self.build_dir}")

    def _bridge_env(self) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith(("COVEY_", "LARK_BRIDGE_", "LARK_CLAUDE_"))}
        env.update({
            "HOME": str(self.home_dir),
            "XDG_STATE_HOME": str(self.xdg_state),
            "XDG_CACHE_HOME": str(self.xdg_cache),
            "XDG_CONFIG_HOME": str(self.xdg_config),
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
        })
        return env

    def browser_env(self) -> dict[str, str]:
        """Environment for headless Chromium: keep Playwright browser paths while isolating HOME/XDG off real home."""
        env = dict(os.environ)
        env.update({
            "HOME": str(self.home_dir),
            "XDG_STATE_HOME": str(self.xdg_state),
            "XDG_CACHE_HOME": str(self.xdg_cache),
            "XDG_CONFIG_HOME": str(self.xdg_config),
        })
        return env

    def start(self) -> None:
        _isolated_home_dirs(self.local_home_root)
        for folder in (self.state_dir, self.workdir, self.lock_root, self.data_home,
                       self.claude_cfg, self.scratch / "db", self.scratch / "tls"):
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)
            os.chmod(folder, 0o700)
        bridge_env = self._bridge_env()
        _assert_isolated_local_roots(bridge_env, self.local_home_root)
        self.guard.start_reaper()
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
        fake_cmd = shlex.join([sys.executable, "-B", str(Path(__file__).resolve()), "_fake_cli", str(self.events_file)])
        self.harness_cfg.write_text(json.dumps({
            "enabled_harnesses": ["claude"],
            "harnesses": {
                "claude": {
                    "args": ["--claude-cmd", fake_cmd, "--model", FAKE_MODEL, "--effort", "high"],
                }
            },
        }, ensure_ascii=False), encoding="utf-8")
        # Isolate HOME, XDG_* and COVEY_* in the current process while seeding local identity and cached catalogs.
        seed_updates = {
            "HOME": str(self.home_dir),
            "XDG_STATE_HOME": str(self.xdg_state),
            "XDG_CACHE_HOME": str(self.xdg_cache),
            "XDG_CONFIG_HOME": str(self.xdg_config),
            "COVEY_DATA_HOME": str(self.data_home),
            "COVEY_LOCK_ROOT": str(self.lock_root),
            "COVEY_EXTENSIONS": "",
        }
        with _scoped_environ(seed_updates):
            self.chat_id = _seed_isolated_state(self.state_dir, self.topic_id, self.workdir)

        main_js = self._main_js()
        dist_dir = main_js.parents[2]
        server_env = {
            **os.environ,
            "HOME": str(self.home_dir),
            "XDG_STATE_HOME": str(self.xdg_state),
            "XDG_CACHE_HOME": str(self.xdg_cache),
            "XDG_CONFIG_HOME": str(self.xdg_config),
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
        self.start_bridge()
        self._wait_topic_synced(timeout_s=45.0)

    def _wait_healthz(self, timeout_s: float) -> None:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if self.server_proc is not None and self.server_proc.poll() is not None:
                tail = self.server_log.read_text(encoding="utf-8", errors="replace")[-2000:]
                raise RuntimeError(f"selfhost exited early rc={self.server_proc.returncode}:\n{tail}")
            try:
                status, _, body = _http_json(self.base, "/healthz", timeout=3.0)
                if status == 200 and body.get("ok") is True:
                    return
            except (OSError, urllib.error.URLError, ValueError):
                time.sleep(0.2)
        tail = self.server_log.read_text(encoding="utf-8", errors="replace")[-2000:] if self.server_log.exists() else ""
        raise RuntimeError(f"selfhost /healthz timed out after {timeout_s}s:\n{tail}")

    def start_bridge(self) -> float:
        """Start (or restart) the real Bridge process and return monotonic time when startup completed."""
        marker_pos = self.bridge_log.stat().st_size if self.bridge_log.is_file() else 0
        argv = [
            sys.executable, "-B", str(REPO / "bin" / "covey_bridge.py"),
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
                tail = self.bridge_log.read_text(encoding="utf-8", errors="replace")[marker_pos:][-2000:]
                raise RuntimeError(f"bridge exited early rc={self.bridge_proc.returncode}:\n{tail}")
            if self.bridge_log.is_file():
                chunk = self.bridge_log.read_text(encoding="utf-8", errors="replace")[marker_pos:]
                if "channels_enabled=" in chunk and "state_dir=" in chunk:
                    return time.monotonic()
            time.sleep(0.1)
        tail = self.bridge_log.read_text(encoding="utf-8", errors="replace")[marker_pos:][-2000:]
        raise RuntimeError(f"bridge startup timed out:\n{tail}")

    def stop_bridge(self) -> float:
        """Gracefully stop the running Bridge (SIGTERM -> exit) and return monotonic time when exited."""
        if self.bridge_proc is not None:
            self.guard.stop_group(self.bridge_proc, grace_s=15.0)
            self.bridge_proc = None
        return time.monotonic()

    def api_headers(self) -> dict[str, str]:
        return {"cookie": f"{self.cookie[0]}={self.cookie[1]}", "x-covey-csrf": "1"}

    def _wait_topic_synced(self, timeout_s: float) -> None:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            try:
                status, _, body = _http_json(self.base, "/api/snapshot", headers=self.api_headers(), timeout=5.0)
                if status == 200:
                    topics = (body.get("data") or body).get("topics") or []
                    if any(isinstance(t, dict) and t.get("key") == self.topic_id for t in topics):
                        return
            except (OSError, urllib.error.URLError, ValueError):
                pass
            time.sleep(0.25)
        tail = self.bridge_log.read_text(encoding="utf-8", errors="replace")[-2000:] if self.bridge_log.exists() else ""
        raise RuntimeError(f"seeded topic {self.topic_id} not synced within {timeout_s}s:\n{tail}")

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

    def get_outbox(self, op_id: str) -> dict:
        _, _, body = _http_json(self.base, f"/api/outbox/{op_id}", headers=self.api_headers(), timeout=5.0)
        return body.get("data") if isinstance(body.get("data"), dict) else body

    def copy_logs(self) -> list[str]:
        """Persist raw Bridge, selfhost, runner, and fake-CLI logs into ``out_dir/logs`` before scratch cleanup."""
        logs_dir = self.out_dir / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        saved: list[str] = []
        for src in (self.bridge_log, self.server_log, self.events_file):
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
        report = self.guard.cleanup()
        for extra in self._extra_cleanup:
            shutil.rmtree(extra, ignore_errors=True)
        self._extra_cleanup.clear()
        return report


# -- Headless Chromium E2E helpers (isolated ephemeral context, never touches shared login profile) ---------

PILL_TEXT_JS = """() => {
  const pills = [...document.querySelectorAll('.cv .main .hd .pill')].filter((el) => !el.closest('.kp-off'));
  return pills.length ? (pills[0].textContent || '').trim() : '';
}"""

FEED_TEXT_JS = """() => {
  const feeds = [...document.querySelectorAll('.cv .main .feed')].filter((el) => !el.closest('.kp-off'));
  return feeds.length ? (feeds[0].innerText || '') : (document.body ? document.body.innerText : '');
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


def _is_outbox_post(response, expected_kind: str = "") -> bool:
    req = response.request
    if req.method != "POST" or not response.url.rstrip("/").endswith("/api/outbox"):
        return False
    if not expected_kind:
        return True
    post_data = req.post_data or ""
    if not post_data:
        return False
    try:
        parsed = json.loads(post_data)
    except ValueError:
        return False
    return isinstance(parsed, dict) and parsed.get("kind") == expected_kind


def _click_and_expect_outbox(page, locator, expected_kind: str, timeout_ms: int = 15000) -> tuple[float, dict]:
    """Click ``locator`` and capture the browser's real ``POST /api/outbox`` acceptance time and op_id."""
    locator.wait_for(state="visible", timeout=timeout_ms)
    # Wait up to 3s for React to flip disabled=false after filling input or selecting an option.
    deadline = time.monotonic() + 3.0
    while locator.is_disabled() and time.monotonic() < deadline:
        page.wait_for_timeout(20)
    # Position pointer over the enabled button before starting the timer so actionability/scroll waits are excluded.
    locator.scroll_into_view_if_needed(timeout=5000)
    locator.hover(timeout=5000)
    t_resp_box = [0.0]

    def _match(resp) -> bool:
        if _is_outbox_post(resp, expected_kind):
            if t_resp_box[0] == 0.0:
                t_resp_box[0] = time.monotonic()
            return True
        return False

    t_click = time.monotonic()
    with page.expect_response(_match, timeout=timeout_ms) as info:
        locator.click()
    resp = info.value
    t_resp = t_resp_box[0] or time.monotonic()
    post_data = resp.request.post_data or "{}"
    try:
        req_body = json.loads(post_data)
    except ValueError:
        req_body = {}
    op_id = str(req_body.get("op_id") or "") if isinstance(req_body, dict) else ""
    if not op_id:
        try:
            resp_body = resp.json()
            if isinstance(resp_body, dict):
                inner = resp_body.get("data") if isinstance(resp_body.get("data"), dict) else resp_body
                op_id = str(inner.get("op_id") or "")
        except Exception as exc:  # noqa: BLE001 - fall back to empty op_id if non-JSON
            sys.stderr.write(f"outbox response json decode note: {type(exc).__name__}\n")
    return t_click, {"mono": t_resp, "status": resp.status, "op_id": op_id, "kind": expected_kind}


def _wait_pill(page, predicate, timeout_s: float, label: str) -> tuple[str, float]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        txt = page.evaluate(PILL_TEXT_JS)
        if predicate(txt):
            return txt, time.monotonic()
        page.wait_for_timeout(30)
    last = page.evaluate(PILL_TEXT_JS)
    raise TimeoutError(f"timed out after {timeout_s:.1f}s waiting for pill {label} (last={last!r})")


def _wait_feed_contains(page, needle: str, timeout_s: float, *, not_running: bool = False) -> float:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        has_text = page.evaluate(f"() => ({FEED_TEXT_JS})().includes({json.dumps(needle)})")
        if has_text:
            if not not_running:
                return time.monotonic()
            pill = page.evaluate(PILL_TEXT_JS)
            if "在做" not in pill:
                return time.monotonic()
        page.wait_for_timeout(30)
    raise TimeoutError(f"timed out after {timeout_s:.1f}s waiting for feed text {needle!r}")


def _wait_outbox_done(env: IsolatedEnv, op_id: str, timeout_s: float = 30.0) -> tuple[dict, float]:
    def _check():
        try:
            row = env.get_outbox(op_id)
        except (OSError, urllib.error.URLError, ValueError):
            return None
        state = str(row.get("state") or "")
        if state in ("done", "failed"):
            return row, time.monotonic()
        return None
    row, done_at = _wait_condition(_check, timeout_s=timeout_s, interval_s=0.04, label=f"outbox {op_id} settled")
    if row.get("state") != "done":
        raise RuntimeError(f"outbox {op_id} failed: {row}")
    return row, done_at


def _wait_cli_event(env: IsolatedEnv, after_count: int, event_name: str, timeout_s: float = 30.0) -> tuple[dict, int]:
    def _check():
        events = env.read_events()
        for idx in range(after_count, len(events)):
            if events[idx].get("event") == event_name:
                return events[idx], idx + 1
        return None
    return _wait_condition(_check, timeout_s=timeout_s, interval_s=0.03, label=f"cli event {event_name}")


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


def run_e2e_old(build_dir: Path, out_dir: Path, *, runs: int = 3, restart_runs: int = 2,
                restart_gap_s: float = 1.0, browser_path: str = "", scratch_base: Path | None = None,
                keep_scratch: bool = False) -> dict:
    """Run real-process + headless Chromium E2E baseline for all 5 task-line metrics on current old page."""
    from playwright.sync_api import sync_playwright

    out_dir.mkdir(parents=True, exist_ok=True)
    base_tmp = _local_disk_base(scratch_base)
    sweep_stale_orphans([base_tmp])
    scratch = Path(tempfile.mkdtemp(prefix="covey-page-e2e-", dir=str(base_tmp)))
    os.chmod(scratch, 0o700)
    env = IsolatedEnv(build_dir, scratch, out_dir, keep_scratch=keep_scratch)
    console_errors: list[str] = []
    cleanup_report: dict = {}
    logs_copied = False

    try:
        env.start()
        with sync_playwright() as pw:
            chromium = _launch_browser(pw, browser_path, launch_env=env.browser_env())
            context = chromium.new_context(
                locale="zh-CN",
                timezone_id="Asia/Shanghai",
                viewport={"width": 1440, "height": 900},
            )
            context.add_cookies([{"name": env.cookie[0], "value": env.cookie[1], "url": env.base}])
            context.add_init_script("try { localStorage.setItem('covey.theme', 'dark'); } catch (e) {}")
            page = context.new_page()
            page.on("pageerror", lambda err: console_errors.append(f"pageerror: {err}"))

            topic_url = f"{env.base}/topics/{env.topic_id}"
            page.goto(topic_url, wait_until="networkidle", timeout=30000)
            _wait_feed_contains(page, "验收基线话题已就绪", timeout_s=20.0)

            # 1. Say (accept + enqueue) & 4. Finish-to-display trials
            say_accept_ms: list[float] = []
            say_enqueue_ms: list[float] = []
            say_accept_to_enqueue_ms: list[float] = []
            finish_display_ms: list[float] = []
            finish_job_to_display_ms: list[float] = []

            for i in range(1, runs + 1):
                ev_mark = len(env.read_events())
                marker = f"say-{i}-{int(time.time() * 1000) % 100000}"
                _focus_and_fill_composer(page, f"[E2E:finish:220:{marker}] 发话与跑完基线 {marker}")
                send_btn = page.locator('[data-testid="composer-send-btn"]').first
                t_send, resp = _click_and_expect_outbox(page, send_btn, "say")
                accept_ms = (resp["mono"] - t_send) * 1000.0
                say_accept_ms.append(round(accept_ms, 2))
                op_id = resp["op_id"]
                _row, enq_at = _wait_outbox_done(env, op_id, timeout_s=30.0)
                # Ensure job record exists on disk before calling enqueue settled.
                job_file = env.state_dir / "jobs" / f"web-{op_id}.json"
                _wait_condition(job_file.is_file, timeout_s=10.0, interval_s=0.02, label=f"job file {job_file.name}")
                enqueue_ms = (max(enq_at, time.monotonic()) - t_send) * 1000.0
                say_enqueue_ms.append(round(enqueue_ms, 2))
                say_accept_to_enqueue_ms.append(round(max(0.0, enqueue_ms - accept_ms), 2))

                cli_ev, _ = _wait_cli_event(env, ev_mark, "cli_result", timeout_s=30.0)
                t_done_page = _wait_feed_contains(page, f"基线任务已完成（finish:220:{marker}）", timeout_s=30.0, not_running=True)
                t_done_wall = time.time()
                finish_display_ms.append(round(max(0.0, (t_done_page - cli_ev["mono"]) * 1000.0), 2))
                try:
                    job_rec = json.loads(job_file.read_text(encoding="utf-8"))
                    timings = job_rec.get("timings") if isinstance(job_rec.get("timings"), dict) else {}
                    fin = timings["finished"] if "finished" in timings else job_rec.get("finished_at")
                    if isinstance(fin, (int, float)):
                        finish_job_to_display_ms.append(round(max(0.0, (t_done_wall - float(fin)) * 1000.0), 2))
                    elif isinstance(fin, str) and fin.strip():
                        fin_ts = dt.datetime.fromisoformat(fin.replace("Z", "+00:00")).timestamp()
                        finish_job_to_display_ms.append(round(max(0.0, (t_done_wall - fin_ts) * 1000.0), 2))
                except (OSError, ValueError):
                    pass

            # 2. Stop trials (click Stop on running real runner -> page displays stopped)
            stop_accept_ms: list[float] = []
            stop_display_ms: list[float] = []
            stop_runner_exit_ms: list[float] = []

            for i in range(1, runs + 1):
                ev_mark = len(env.read_events())
                _focus_and_fill_composer(page, f"[E2E:hold:60] 停止基线第 {i} 轮")
                _, say_resp = _click_and_expect_outbox(page, page.locator('[data-testid="composer-send-btn"]').first, "say")
                _wait_outbox_done(env, say_resp["op_id"], timeout_s=30.0)
                cli_run, _ = _wait_cli_event(env, ev_mark, "cli_running", timeout_s=30.0)
                cli_pid = int(cli_run["pid"])
                _wait_pill(page, lambda txt: "在做" in txt, timeout_s=20.0, label="在做")
                stop_btn = page.locator('[data-testid="composer-stop-btn"]').first
                t_click, stop_resp = _click_and_expect_outbox(page, stop_btn, "stop")
                stop_accept_ms.append(round((stop_resp["mono"] - t_click) * 1000.0, 2))
                _wait_outbox_done(env, stop_resp["op_id"], timeout_s=30.0)
                _pill_txt, t_stopped = _wait_pill(
                    page,
                    lambda txt: ("已停" in txt or "停止" in txt or "取消" in txt) and "正在停" not in txt and "在做" not in txt,
                    timeout_s=30.0,
                    label="已停",
                )
                stop_display_ms.append(round((t_stopped - t_click) * 1000.0, 2))
                _wait_condition(lambda: not _pid_alive(cli_pid), timeout_s=15.0, interval_s=0.04, label="fake cli exited")
                stop_runner_exit_ms.append(round((time.monotonic() - t_click) * 1000.0, 2))

            # 3. Question Answer trials (native AskUserQuestion -> pick option -> submit -> converged)
            answer_accept_ms: list[float] = []
            answer_converged_ms: list[float] = []
            answer_cli_received_ms: list[float] = []

            for i in range(1, runs + 1):
                ev_mark = len(env.read_events())
                ask_marker = f"ask-{i}-{int(time.time() * 1000) % 100000}"
                _focus_and_fill_composer(page, f"[E2E:ask:{ask_marker}] 问题卡答题基线第 {i} 轮")
                _, say_resp = _click_and_expect_outbox(page, page.locator('[data-testid="composer-send-btn"]').first, "say")
                _wait_outbox_done(env, say_resp["op_id"], timeout_s=30.0)
                _wait_cli_event(env, ev_mark, "question_asked", timeout_s=30.0)

                opt = page.locator(".qc button.opt").first
                opt.wait_for(state="visible", timeout=25000)
                opt.click()
                submit_btn = page.locator('[data-testid="question-submit-btn"]').first
                ans_ev_mark = len(env.read_events())
                t_submit, ans_resp = _click_and_expect_outbox(page, submit_btn, "answer")
                answer_accept_ms.append(round((ans_resp["mono"] - t_submit) * 1000.0, 2))
                _wait_outbox_done(env, ans_resp["op_id"], timeout_s=30.0)
                ans_cli_ev, _ = _wait_cli_event(env, ans_ev_mark, "question_answered", timeout_s=30.0)
                answer_cli_received_ms.append(round(max(0.0, (ans_cli_ev["mono"] - t_submit) * 1000.0), 2))
                # Converged when open options disappear and the continuation answer finishes on the page.
                t_conv = _wait_feed_contains(page, f"已按你的选择完成验收处理（ask:{ask_marker}）", timeout_s=30.0, not_running=True)
                _wait_condition(lambda: page.locator(".qc button.opt").count() == 0, timeout_s=10.0, interval_s=0.05,
                                label="question card closed")
                answer_converged_ms.append(round((t_conv - t_submit) * 1000.0, 2))

            # 5. Restart / upgrade blackout window (continuous reads + op submitted during Bridge outage)
            restart_trials: list[dict] = []
            bridge_downtime_ms: list[float] = []
            outage_op_accept_ms: list[float] = []
            outage_op_converged_ms: list[float] = []
            outage_finish_blackout_ms: list[float] = []
            probe_latencies_ms: list[float] = []
            probe_ok_total = 0
            probe_err_total = 0

            for i in range(1, max(1, restart_runs) + 1):
                # Sub-trial A: task running -> stop Bridge -> click Stop during outage -> restart Bridge -> converge
                ev_mark = len(env.read_events())
                _focus_and_fill_composer(page, f"[E2E:hold:60] 换版点停第 {i} 轮")
                _, say_resp = _click_and_expect_outbox(page, page.locator('[data-testid="composer-send-btn"]').first, "say")
                _wait_outbox_done(env, say_resp["op_id"], timeout_s=30.0)
                cli_run, _ = _wait_cli_event(env, ev_mark, "cli_running", timeout_s=30.0)
                cli_pid = int(cli_run["pid"])
                _wait_pill(page, lambda txt: "在做" in txt, timeout_s=20.0, label="在做")
                stop_btn = page.locator('[data-testid="composer-stop-btn"]').first
                stop_btn.wait_for(state="visible", timeout=15000)

                probe_stop = threading.Event()
                trial_probes = {"ok": 0, "err": 0, "ms": []}

                def _probe_loop():
                    while not probe_stop.is_set():
                        p0 = time.monotonic()
                        try:
                            st_code, _, _ = _http_json(
                                env.base,
                                f"/api/topics/{env.topic_id}/turns",
                                headers=env.api_headers(),
                                timeout=3.0,
                            )
                            if st_code == 200:
                                trial_probes["ok"] += 1
                                trial_probes["ms"].append(round((time.monotonic() - p0) * 1000.0, 2))
                            else:
                                trial_probes["err"] += 1
                        except (OSError, urllib.error.URLError, ValueError):
                            trial_probes["err"] += 1
                        probe_stop.wait(0.2)

                probe_thread = threading.Thread(target=_probe_loop, name="e2e-restart-probe", daemon=True)
                probe_thread.start()
                try:
                    t_down_start = time.monotonic()
                    env.stop_bridge()
                    time.sleep(max(0.0, restart_gap_s))
                    t_outage_click, stop_resp = _click_and_expect_outbox(page, stop_btn, "stop")
                    acc_ms = round((stop_resp["mono"] - t_outage_click) * 1000.0, 2)
                    # Confirm detached runner stayed alive while Bridge was absent (old page cannot stop directly).
                    runner_still_alive = _pid_alive(cli_pid)
                    t_up = env.start_bridge()
                    down_ms = round((t_up - t_down_start) * 1000.0, 2)
                    _wait_outbox_done(env, stop_resp["op_id"], timeout_s=45.0)
                    _, t_conv = _wait_pill(
                        page,
                        lambda txt: ("已停" in txt or "停止" in txt or "取消" in txt) and "正在停" not in txt and "在做" not in txt,
                        timeout_s=30.0,
                        label="换版后已停",
                    )
                    _wait_condition(lambda: not _pid_alive(cli_pid), timeout_s=15.0, interval_s=0.05, label="runner stopped after restart")
                    conv_ms = round((t_conv - t_outage_click) * 1000.0, 2)
                finally:
                    probe_stop.set()
                    probe_thread.join(timeout=5.0)

                bridge_downtime_ms.append(down_ms)
                outage_op_accept_ms.append(acc_ms)
                outage_op_converged_ms.append(conv_ms)
                probe_ok_total += trial_probes["ok"]
                probe_err_total += trial_probes["err"]
                probe_latencies_ms.extend(trial_probes["ms"])

                # Sub-trial B: runner finishes DURING Bridge outage -> measure status blackout until page updates.
                ev_mark2 = len(env.read_events())
                marker2 = f"outage-fin-{i}-{int(time.time() * 1000) % 100000}"
                _focus_and_fill_composer(page, f"[E2E:finish:1800:{marker2}] 换版中跑完 {marker2}")
                _, say_resp2 = _click_and_expect_outbox(page, page.locator('[data-testid="composer-send-btn"]').first, "say")
                _wait_outbox_done(env, say_resp2["op_id"], timeout_s=30.0)
                _wait_pill(page, lambda txt: "在做" in txt, timeout_s=20.0, label="换版跑完前在做")
                env.stop_bridge()
                cli_ev2, _ = _wait_cli_event(env, ev_mark2, "cli_result", timeout_s=20.0)
                # Confirm page is stale while Bridge is still down.
                stale_while_down = "在做" in page.evaluate(PILL_TEXT_JS)
                time.sleep(max(0.0, restart_gap_s))
                env.start_bridge()
                t_page_fin = _wait_feed_contains(page, f"基线任务已完成（finish:1800:{marker2}）", timeout_s=45.0, not_running=True)
                blackout_ms = round(max(0.0, (t_page_fin - cli_ev2["mono"]) * 1000.0), 2)
                outage_finish_blackout_ms.append(blackout_ms)

                restart_trials.append({
                    "trial": i,
                    "bridge_downtime_ms": down_ms,
                    "op_accept_during_outage_ms": acc_ms,
                    "op_converged_after_restart_ms": conv_ms,
                    "runner_alive_during_outage": runner_still_alive,
                    "finish_blackout_ms": blackout_ms,
                    "page_stale_while_bridge_down": stale_while_down,
                    "read_probes_ok": trial_probes["ok"],
                    "read_probes_err": trial_probes["err"],
                })

            context.close()
            chromium.close()

        saved_logs = env.copy_logs()
        logs_copied = True
        # Parse Bridge logs through scripts/bridge_timing.py so log-level web_op/web_sync metrics are included.
        timing_paths = [p for p in (env.bridge_log,) if p.is_file()]
        parsed_rows = sorted(bt.read(timing_paths), key=lambda row: row[0])
        parsed_web = sorted(bt.read_web(timing_paths), key=lambda row: row[0])
        bridge_timing_summary = bt.summarize_json(parsed_rows, parsed_web)
        return {
            "target": "old",
            "runs": runs,
            "restart_runs": max(1, restart_runs),
            "restart_gap_s": restart_gap_s,
            "console_errors": console_errors,
            "saved_logs": saved_logs,
            "stop": {
                "accept_ms": summarize(stop_accept_ms),
                "display_ms": summarize(stop_display_ms),
                "runner_exit_ms": summarize(stop_runner_exit_ms),
                "samples_ms": {"accept": stop_accept_ms, "display": stop_display_ms, "runner_exit": stop_runner_exit_ms},
            },
            "say": {
                "accept_ms": summarize(say_accept_ms),
                "enqueue_ms": summarize(say_enqueue_ms),
                "accept_to_enqueue_ms": summarize(say_accept_to_enqueue_ms),
                "samples_ms": {
                    "accept": say_accept_ms,
                    "enqueue": say_enqueue_ms,
                    "accept_to_enqueue": say_accept_to_enqueue_ms,
                },
            },
            "answer": {
                "accept_ms": summarize(answer_accept_ms),
                "cli_received_ms": summarize(answer_cli_received_ms),
                "converged_ms": summarize(answer_converged_ms),
                "samples_ms": {
                    "accept": answer_accept_ms,
                    "cli_received": answer_cli_received_ms,
                    "converged": answer_converged_ms,
                },
            },
            "finish": {
                "display_ms": summarize(finish_display_ms),
                "job_to_display_ms": summarize(finish_job_to_display_ms),
                "samples_ms": {"display": finish_display_ms, "job_to_display": finish_job_to_display_ms},
            },
            "restart": {
                "bridge_downtime_ms": summarize(bridge_downtime_ms),
                "op_accept_during_outage_ms": summarize(outage_op_accept_ms),
                "op_converged_after_restart_ms": summarize(outage_op_converged_ms),
                "finish_blackout_ms": summarize(outage_finish_blackout_ms),
                "read_latency_ms": summarize(probe_latencies_ms),
                "read_probes_ok": probe_ok_total,
                "read_probes_err": probe_err_total,
                "trials": restart_trials,
            },
            "bridge_timing": bridge_timing_summary,
        }
    finally:
        cleanup_report = env.close()
        if not logs_copied:
            with contextlib.suppress(OSError):
                env.copy_logs()
        if not keep_scratch:
            shutil.rmtree(scratch, ignore_errors=True)
        # Attach cleanup audit to stderr if anything survived.
        if cleanup_report.get("survivors"):
            sys.stderr.write(f"WARNING: stubborn survivors after cleanup: {cleanup_report}\n")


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
            sys.executable, "-B", str(REPO / "bin" / "covey_state.py"),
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
            ("say_accept_p50_ms", (e2e.get("say") or {}).get("accept_ms"), "p50"),
            ("say_accept_p90_ms", (e2e.get("say") or {}).get("accept_ms"), "p90"),
            ("answer_accept_p50_ms", (e2e.get("answer") or {}).get("accept_ms"), "p50"),
            ("answer_converged_p50_ms", (e2e.get("answer") or {}).get("converged_ms"), "p50"),
            ("finish_display_p50_ms", (e2e.get("finish") or {}).get("display_ms"), "p50"),
            ("finish_display_p90_ms", (e2e.get("finish") or {}).get("display_ms"), "p90"),
        )
        for name, bucket, stat in e2e_specs:
            if isinstance(bucket, dict) and stat in bucket:
                val = float(bucket[stat])
                limit = E2E_TARGETS[name]
                e2e_checks.append({"name": name, "actual": val, "limit": limit, "unit": "ms", "passed": val <= limit})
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
            ("say.accept_ms", (e2e.get("say") or {}).get("accept_ms")),
            ("say.enqueue_ms", (e2e.get("say") or {}).get("enqueue_ms")),
            ("answer.accept_ms", (e2e.get("answer") or {}).get("accept_ms")),
            ("answer.converged_ms", (e2e.get("answer") or {}).get("converged_ms")),
            ("finish.display_ms", (e2e.get("finish") or {}).get("display_ms")),
            ("restart.downtime_ms", (e2e.get("restart") or {}).get("bridge_downtime_ms")),
            ("restart.op_converged_ms", (e2e.get("restart") or {}).get("op_converged_after_restart_ms")),
            ("restart.finish_blackout_ms", (e2e.get("restart") or {}).get("finish_blackout_ms")),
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
            (c["name"], f"{c['actual']:.2f} {c['unit']}", f"<= {c['limit']:.2f} {c['unit']}", "PASS" if c["passed"] else "MISS")
            for c in gates["e2e_targets"]
        ]
        lines += ["", f"E2E Blueprint Targets ({mode_note})", bt.table(t_rows, ("target", "actual", "limit", "status"))]
    return "\n".join(lines)


def _install_signal_exit() -> None:
    def _handle(signum, _frame):
        raise SystemExit(128 + signum)
    signal.signal(signal.SIGTERM, _handle)
    signal.signal(signal.SIGINT, _handle)


def main(argv=None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    if args_list and args_list[0] == "_fake_cli":
        return run_fake_cli(args_list[1] if len(args_list) > 1 else "", args_list[2:])
    if args_list and args_list[0] == "_reaper":
        return run_reaper(args_list[1] if len(args_list) > 1 else "")

    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)

    def _add_common(p):
        p.add_argument("--out", type=Path, required=True, help="output directory for JSON report and collected logs")
        p.add_argument("--scratch-dir", type=Path, default=None, help="override local temp base dir (default: /var/tmp)")
        p.add_argument("--keep-scratch", action="store_true", help="preserve scratch directory for debugging")
        p.add_argument("--enforce-gates", action="store_true", help="exit 1 if any enforced redline gate fails")

    p_e2e = sub.add_parser("e2e", help="run real-process + headless Chromium 5-metric E2E baseline (use browser_env.playwright_python())")
    _add_common(p_e2e)
    p_e2e.add_argument("--build", type=Path, required=True, help="self-hosted web build directory (dist-selfhost)")
    p_e2e.add_argument("--target", choices=("old", "v2"), default="old",
                       help="workbench target (old for current main baseline; v2 reserved for upcoming v2 packages)")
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
    p_all.add_argument("--build", type=Path, required=True, help="self-hosted web build directory (dist-selfhost)")
    p_all.add_argument("--target", choices=("old", "v2"), default="old",
                       help="workbench target (old for current main baseline; v2 reserved for upcoming v2 packages)")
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
    _install_signal_exit()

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
        if args.target == "v2":
            raise SystemExit("target=v2 awaits Page DB / Hub / v2 frontend packages; use --target old for current main baseline")
        report["e2e"] = run_e2e_old(
            args.build.expanduser().resolve(),
            args.out.expanduser().resolve(),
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
    if args.enforce_gates and not report["gates"]["passed"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
