"""Separate local backend readiness from recently observed model access."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import time

from covey.core.loops import every
from covey.core.state import read_json, write_json
from covey.core.roster import HARNESSES
from covey.core.process import device_of
from covey.core import gateways, model_route, plugin_gateways, providers
from covey.core.result import ERROR_CODES

# `claude auth status` takes 1.0-2.0 s before every Claude task (S33). A passing one is reused this long:
# a logout then shows when a task runs, not before it starts. The
# availability watch checks every minute and refreshes or clears it.
LOGIN_REUSE = 300
_logins: dict = {}  # executable -> monotonic time of its last passing login check


def _executable(ctx):
    command = ctx.backend_cmd
    return command[0] if isinstance(command, (list, tuple)) else command


def device_check(name, ctx):
    """A Harness's readiness on the device ``ctx`` works on, from what the device last said (its cached ``hello`` and the
    environment profile of its last self-check, core/devices.py): never a command looked for on this machine. No
    ``hello`` younger than ``HELLO_TTL`` (nothing has talked to the device lately) is 'unknown', which does not stop a
    task: the turn's own connection (and the 5-second check before it) says if the device is gone."""
    from covey.core import devices
    alias = device_of(ctx)
    hello = devices.read_hello(ctx.state_dir, alias)
    if hello is None:
        return {'status': 'unknown', 'reason': 'device_not_checked', 'scope': 'device_preflight'}
    tool = (hello.get('tools') or {}).get(name)
    if not isinstance(tool, dict) or not tool.get('found'):
        return {'status': 'unavailable', 'reason': 'executable_missing', 'scope': 'device_preflight'}
    if tool.get('login') == 'no':
        return {'status': 'unavailable', 'reason': 'authentication', 'scope': 'device_preflight'}
    # The last minimal request (self-check) said it is not signed in: the same answer as a cached local probe.
    probe = (devices.read_profile(ctx.state_dir, alias).get('probe') or {}).get(name) or {}
    if probe.get('reason') == 'not_logged_in':
        return {'status': 'unavailable', 'reason': 'authentication', 'scope': 'device_probe'}
    return {'status': 'configured', 'scope': 'device_preflight; model access not probed'}


def local_check(name, ctx):
    if device_of(ctx):
        return device_check(name, ctx)
    if name == 'acp':  # Each configured agent has its own program (core/acp_agents.py); one found is enough.
        from covey.core import acp_agents
        if not any(shutil.which(agent.command[0]) for agent in acp_agents.agents().values()):
            return {'status': 'unavailable', 'reason': 'executable_missing', 'scope': 'local_preflight'}
        return {'status': 'configured', 'scope': 'local_preflight; model access not probed'}
    executable = _executable(ctx)
    if not executable or not shutil.which(executable):
        return {'status': 'unavailable', 'reason': 'executable_missing', 'scope': 'local_preflight'}
    if name == 'claude':
        # The last pass stays reusable while this runs: cleared up front, a task starting during the
        # watch's check ran its own (2 s). A ready unified gateway lets Claude Code run without an official login.
        ready_gateway = any(gateways.ready(g) for g in gateways.for_harness('claude'))
        try:
            proc = subprocess.run([executable, 'auth', 'status', '--json'], cwd=ctx.workdir,
                                  text=True, capture_output=True, timeout=8, check=False)
            data = json.loads(proc.stdout)
            if data.get('loggedIn') is False:
                _logins.pop(executable, None)
                if ready_gateway:
                    return {'status': 'configured', 'scope': 'local_preflight; gateway ready'}
                return {'status': 'unavailable', 'reason': 'authentication', 'scope': 'local_preflight'}
        except (OSError, ValueError, subprocess.SubprocessError):
            _logins.pop(executable, None)
            if ready_gateway:
                return {'status': 'configured', 'scope': 'local_preflight; gateway ready'}
            return {'status': 'unknown', 'reason': 'auth_check_unavailable', 'scope': 'local_preflight'}
        _logins[executable] = time.monotonic()
    if name == 'dsh':
        gateway = gateways.dsh_gateway()
        if gateway is None or not gateways.ready(gateway):
            return {'status': 'unavailable', 'reason': 'authentication', 'scope': 'local_preflight'}
    return {'status': 'configured', 'scope': 'local_preflight; model access not probed'}


def observe(ctx, name, model, *, status, error=''):
    # Only canonical backend outcome codes, never exception text or user content.
    if error not in ERROR_CODES:
        error = 'process_exit'
    key = name + '-' + hashlib.sha256(model.encode()).hexdigest()[:16]
    write_json(ctx.state_dir / 'backend-health' / (key + '.json'), {
        'backend': name, 'model': model, 'checked_at': time.time(), 'status': status,
        'error': error, 'scope': 'last_task_observation; not an active availability probe'})


def snapshot(state):
    values = []
    for path in (Path(state) / 'backend-health').glob('*.json'):
        try:
            row = read_json(path)
            if row.get('backend') not in HARNESSES:
                continue  # Left by a Harness no longer in the roster.
            row['age_seconds'] = max(0, round(time.time() - row['checked_at']))
            row['stale'] = row['age_seconds'] > 900
            values.append(row)
        except (OSError, ValueError, KeyError):
            continue
    return values


# A last task that failed this way: another one now would very likely fail the same (``usable``).
NOT_NOW = frozenset({"rate_limited", "server_fault", "quota_exhausted", "model_blocked", "authentication_error"})
NOT_NOW_SECONDS = 900


def unusable_reason(preflight, observations, name, now=None, *, model: str = "", default_own: bool = False,
                    state_dir=None) -> str:
    """Why Harness ``name`` (scoped to ``model``'s provider when named or ``default_own`` is True) cannot take work now,
    or '' when it can. Shared single entry point for ``usable`` (butler, lead and topic failover) and ``app/assist.py``
    (background assist calls and settings status)."""
    entry = (preflight or {}).get(name) or {}
    rows = [
        row for row in (observations or ())
        if isinstance(row, dict) and row.get("backend") == name
        and isinstance(row.get("checked_at"), (int, float))
    ]
    if entry.get("status") != "unavailable" and not rows:
        return ""
    table = providers.providers()
    among = gateways.for_harness(name)
    relays = plugin_gateways.turn_relays() if name == "claude" else ()
    claude_state = state_dir if name == "claude" else None
    target_route = (
        model_route.resolve_route(name, model, state_dir=claude_state, table=table, gateways_among=among, relays=relays)
        if (model or default_own)
        else None
    )
    if entry.get("status") == "unavailable":
        external_gw = (
            target_route is not None
            and target_route.kind in ("gateway", "acp_agent")
            and not target_route.shares_native_account
        )
        if not (external_gw and entry.get("reason") == "authentication"):
            return "authentication_error" if entry.get("reason") == "authentication" else "spawn_failed"
    now = time.time() if now is None else now
    if target_route is not None and target_route.provider_key:
        rows = [
            row for row in rows
            if (row_route := model_route.resolve_route(
                name, str(row.get("model") or ""), state_dir=claude_state, table=table,
                gateways_among=among, relays=relays,
            )).provider_key == target_route.provider_key
            or (target_route.shares_native_account and row_route.shares_native_account)
        ]
    latest = max(rows, key=lambda row: row["checked_at"], default=None)
    if latest and latest.get("status") == "failed" and latest.get("error") in NOT_NOW \
            and now - latest["checked_at"] < NOT_NOW_SECONDS:
        return str(latest["error"])
    return ""


def usable(runtime, state, name, now=None, *, model: str = "") -> bool:
    """Whether Harness ``name`` (optionally scoped to ``model``'s provider) may take a task now: preflight does not report
    unavailable, and the latest observed task on that Harness (or that provider when ``model`` is named) did not fail in the
    last NOT_NOW_SECONDS with a limit or login error (NOT_NOW). Unseen Harnesses/providers count as usable."""
    preflight = (getattr(runtime, "availability_health", None) or {}).get("preflight") or {}
    return not unusable_reason(preflight, snapshot(state), name, now, model=model, state_dir=state)


def check_or_raise(name, ctx):
    executable = _executable(ctx)
    if name == 'claude' and not device_of(ctx):
        passed = _logins.get(executable)
        if passed is not None and time.monotonic() - passed < LOGIN_REUSE and shutil.which(executable):
            return {'status': 'configured', 'scope': 'local_preflight; login check reused'}
        if executable and shutil.which(executable) and any(gateways.ready(g) for g in gateways.for_harness('claude')):
            return {'status': 'configured', 'scope': 'local_preflight; gateway ready'}
    check = local_check(name, ctx)
    if check['status'] == 'unavailable':
        raise ValueError('模型后端尚未登录' if check['reason'] == 'authentication' else '模型后端程序不可用')
    return check


def watch(gateway, ctx):
    every(gateway.runtime, 60, sample, args=(gateway, ctx))


def sample(gateway, ctx):
    """Each Harness's local preflight and the model-access observations, for the health endpoint."""
    contexts = {name: harness.context for name, harness in list(gateway.harnesses.items())}
    checks = {}
    for name, target in contexts.items():
        try:
            checks[name] = {**local_check(name, target), 'checked_at': time.time()}
        except (OSError, ValueError, TypeError, AttributeError):
            checks[name] = {'status': 'unknown', 'scope': 'local_preflight'}
    gateway.runtime.availability_health = {'preflight': checks, 'observations': snapshot(ctx.state_dir)}
