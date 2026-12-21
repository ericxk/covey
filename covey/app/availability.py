"""Whether a Harness on a model may take work now: ``evaluate``, the one rule every caller asks (a task's dispatch and
start, the 辅助模型, the 备用池 and the scheduler's failover, the 换配置 hint, the switch handoff, a lead's wake).

The model's route comes from core/model_route.py ``resolve_route`` and decides what is asked at all: a retired provider
or a gateway the Bridge no longer has is refused outright (``model_unavailable``), never put on a native account; the
native sign-in is asked only of a route that uses the native account (Claude Code not signed in is refused even while
a gateway of its own is ready), a gateway's readiness and held quota only of a route through it.

What each caller asks is one row of CALLERS (``Policy``); ``mode`` says how:

- ``"fast"`` (the hot paths: the 辅助模型 on every butler message, the 换配置 hint, a lead's wake, the handoff in a task
  runner): nothing is started. The Harness's program and sign-in are what the availability watch last saw
  (``runtime.availability_health``); a gateway only its adapter can judge is what was kept less than
  GATEWAY_READY_SECONDS ago (``gateway_ready``: unknown counts as ready, and the watch reads it within a minute); the
  backend's own refusal is the one kept BACKEND_SECONDS.
- ``"preflight"`` (a task's dispatch and start, a backup before the topic moves, the watch): asked now, which may run
  ``claude auth status`` or a plugin's adapter command; never under ``LOCK``, ``topic_lock`` or a start-up lock.

Recent task outcomes (``observe``, ``<state>/backend-health``) count by the route's bucket (its provider, or the native
account with Antigravity's quota group): HARD_OBSERVED (the account, the quota, the model) stops every caller that
weighs them; TRANSIENT_OBSERVED (a passing limit, a server fault) never stops the 辅助模型 (core/assist.py PASSING), and
the callers that pick among routes steer clear of it as well. A device's Harness is judged by what the device said
(``device_check``), never by this machine's login or gateways.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
from pathlib import Path
import shutil
import subprocess
import threading
import time
from typing import Literal

from covey.core import assist as assist_records
from covey.core import gateways, model_route, quota_hold
from covey.core.harness import context_for_model
from covey.core.loops import every
from covey.core.model_route import ModelRoute
from covey.core.process import device_of
from covey.core.result import ERROR_CODES
from covey.core.roster import HARNESSES
from covey.core.state import read_json, write_json

LOG = logging.getLogger(__name__)

# `claude auth status` takes 1.0-2.0 s before every Claude task (S33). A passing one is reused this long:
# a logout then shows when a task runs, not before it starts. The
# availability watch checks every minute and refreshes or clears it.
LOGIN_REUSE = 300
_logins: dict = {}  # executable -> monotonic time of its last passing login check

NOT_NOW_SECONDS = 900  # How long an observed failure stands (core/assist.py BREAK_SECONDS is the same window).
# An observed failure the next try would very likely meet too: the account's login, its quota, the model itself.
HARD_OBSERVED = frozenset({"authentication_error", "quota_exhausted", "model_blocked", "model_unavailable"})
# One that passes by itself within minutes.
TRANSIENT_OBSERVED = frozenset({"rate_limited", "server_fault"})
# Observed failures that are one model's: another model on the same account is not stopped by them.
MODEL_SCOPED = frozenset({"model_unavailable", "model_blocked", "transport_error"})
GATEWAY_READY_SECONDS = 60.0
BACKEND_SECONDS = 60.0  # How long a backend's own refusal is kept for ``mode="fast"``.
# Verdict reasons a caller tells apart.
GATEWAY_NOT_READY, QUOTA_HELD, BACKEND_REFUSAL = "gateway_not_ready", "gateway_quota_held", "backend_refusal"
OBSERVED, NOT_SIGNED_IN = "observed_failure", "not_signed_in"
# Routes whose own gateway or agent signs the request: the Harness's native login is none of their business.
OWN_SIGN_IN = ("gateway", "acp_agent")

Mode = Literal["fast", "preflight"]


@dataclasses.dataclass(frozen=True)
class Verdict:
    """``evaluate``'s answer. ``severity``: "ok", "transient" (passes by itself) or "hard"; ``code``: a canonical error code
    (core/result.py ERROR_CODES); ``reason``: which check said it (the route's kind, NOT_SIGNED_IN, "executable_missing",
    GATEWAY_NOT_READY, QUOTA_HELD, BACKEND_REFUSAL, OBSERVED); ``detail``: the words for the owner; ``reset_at``: when a
    held quota is back (0 unknown); ``meta``: the backend's further fields for the refused turn's limit (agy's group)."""
    usable: bool
    severity: str = "ok"
    code: str = ""
    reason: str = ""
    detail: str = ""
    reset_at: float = 0.0
    meta: tuple = ()
    route: ModelRoute | None = None


@dataclasses.dataclass(frozen=True)
class Policy:
    """What one kind of caller asks, in this order: ``route`` (a retired provider or missing gateway), ``local`` (the
    Harness's program and native sign-in where it runs), ``observed`` (the observed failure codes that stop it within
    NOT_NOW_SECONDS; ``remembered``: read from the watch's memory rather than the state directory), ``quota`` (the
    gateway quota it draws on is not held), ``ready`` (the route's gateway can take a request) and ``backend`` (the
    backend's own refusal, BackendRuntime.start_refusal)."""
    route: bool = True
    local: bool = False
    observed: frozenset = frozenset()
    remembered: bool = False
    quota: bool = False
    ready: bool = False
    backend: bool = False


PICKING = HARD_OBSERVED | TRANSIENT_OBSERVED
CALLERS = {
    # app/turns/job_dispatch.py before a task runner starts: the program and the sign-in on the machine that runs it.
    # The route and the quotas are the turn's own start's (``task``), whose refusal carries their codes.
    "dispatch": Policy(route=False, local=True),
    # app/turns/runs.py ``_refusal``, before the turn starts on any Harness.
    "task": Policy(ready=True, quota=True, backend=True),
    # app/assist.py ``check``, on every butler message: no file read for the observations.
    "assist": Policy(local=True, observed=HARD_OBSERVED, remembered=True, ready=True, quota=True, backend=True),
    # A backup on another Harness than the failed turn's (app/turns/scheduler_failover.py, worker_failover.py).
    "failover": Policy(local=True, observed=PICKING, ready=True, quota=True, backend=True),
    # A backup on the failed turn's own Harness: how its routes rest is the pool's (core/worker_failover.py rest).
    "backup": Policy(ready=True, quota=True, backend=True),
    # The 换配置 card's 换个 Harness (app/launch/harness_switch.py other_harness_key).
    "switch_hint": Policy(local=True, observed=PICKING, ready=True, quota=True),
    # The old model of a switch, asked for a handoff summary in the task runner (app/launch/switch_handoff.py unfit).
    "handoff": Policy(observed=PICKING | {"transport_error"}, quota=True),
    # A lead's wake (app/project/project_loop.py limit_wait): held while its gateway's quota is.
    "lead_wake": Policy(route=False, quota=True),
}

_kept_lock = threading.Lock()
_ready_kept: dict = {}  # gateway name -> (monotonic time, ready, plugin id)
_wanted: set = set()  # gateways the hot path found nothing kept for: the watch reads them (``sample``)
_refusals: dict = {}  # (state directory, harness, model) -> (monotonic time, Verdict or None)


def evaluate(state_dir, harness, model="", *, runtime=None, ctx=None, backend=None, device="", mode: Mode = "fast",
             caller="task", now=None) -> Verdict:
    """Whether ``harness`` on ``model`` ('' its own default) may take work now for ``caller`` (a key of CALLERS), asked the
    ``mode`` way (the module docstring). ``runtime``: the Bridge's (the watch's last preflight and observations; its
    ``log``); ``ctx``: the context a local or device check and the backend's refusal read (scoped here to ``model``);
    ``backend``: the Harness's BackendRuntime; ``device``: the device alias (else ``ctx``'s). Never starts anything in
    ``"fast"`` mode."""
    policy = CALLERS[caller]
    name, model = str(harness or ""), str(model or "")
    if not name:
        return Verdict(True)
    route = model_route.resolve_route(name, model, state_dir=state_dir)
    device = device or (device_of(ctx) if ctx is not None else "")
    found = None
    if policy.route and route.kind in ("retired_provider", "missing_gateway"):
        found = Verdict(False, "hard", "model_unavailable", route.kind, route.notice)
    if found is None and policy.local:
        found = _local(name, route, runtime, ctx, device, mode)
    if found is None and policy.observed:
        found = _observed(state_dir, name, route, runtime, policy, time.time() if now is None else now)
    if found is None and policy.quota:  # Before the readiness: it says when it is back, and reads one file.
        held = quota_hold.blocks(state_dir, name, model, now)  # Its own clock when no ``now`` is given.
        if held is not None:
            found = Verdict(False, "hard", "quota_exhausted", QUOTA_HELD, quota_hold.failure_words(*held, now),
                            float(held[1].get("reset_at") or 0))
    if found is None and policy.ready and not device:
        found = _gateway(route, mode)
    if found is None and policy.backend and backend is not None and ctx is not None:
        found = _backend(state_dir, name, model, context_for_model(ctx, model, state_dir), backend, runtime, mode)
    return dataclasses.replace(found, route=route) if found is not None else Verdict(True, route=route)


def check_or_raise(name, ctx) -> None:
    """The dispatch check of a task on ``ctx`` before its runner starts (app/turns/job_dispatch.py): ``evaluate`` for
    ``dispatch``, asked now; ValueError in its words when the Harness's program or the sign-in its model needs is
    missing where the task runs."""
    found = evaluate(getattr(ctx, "state_dir", None), name, getattr(ctx, "model", ""), ctx=ctx, mode="preflight",
                     caller="dispatch")
    if not found.usable:
        raise ValueError(found.detail)


def needs_native_login(route: ModelRoute) -> bool:
    """Whether a turn on ``route`` signs in with its Harness's own login (a route whose gateway or agent signs it does
    not: OWN_SIGN_IN, not folded onto the native account)."""
    return not (route.kind in OWN_SIGN_IN and not route.shares_native_account)


def _local(name, route, runtime, ctx, device, mode) -> Verdict | None:
    """The Harness's program and native sign-in: asked now (``preflight``: the device's last word for a device), else
    the watch's last look at this machine."""
    login = needs_native_login(route)
    if mode == "preflight":
        if ctx is None:
            return None
        if device:
            check = device_check(name, ctx)
        elif name == "claude" and login and (passed := _logins.get(executable := _executable(ctx))) is not None \
                and time.monotonic() - passed < LOGIN_REUSE and shutil.which(executable):
            return None  # A pass less than LOGIN_REUSE ago, the program still there.
        else:
            check = _probe(name, ctx, login=login)
    else:
        if device:
            return None  # The watch looks at this machine's Harnesses only.
        check = ((getattr(runtime, "availability_health", None) or {}).get("preflight") or {}).get(name) or {}
        if check.get("login") == "no" and login:  # Not signed in, though a gateway was ready (``local_check``).
            return Verdict(False, "hard", "authentication_error", NOT_SIGNED_IN, "模型后端尚未登录")
    if check.get("status") != "unavailable":
        return None
    if check.get("reason") == "authentication":
        return None if not login else Verdict(False, "hard", "authentication_error", NOT_SIGNED_IN, "模型后端尚未登录")
    return Verdict(False, "hard", "spawn_failed", str(check.get("reason") or "unavailable"), "模型后端程序不可用")


def _observed(state_dir, name, route, runtime, policy, now) -> Verdict | None:
    """The latest outcome on ``route``'s bucket (its provider, or the native account and its quota group) that failed
    with one of ``policy.observed`` less than NOT_NOW_SECONDS ago; for a code of MODEL_SCOPED, the latest of the
    same model. A Harness default with no provider of its own (an ACP default) counts every row of the Harness."""
    if policy.remembered:
        rows = (getattr(runtime, "availability_health", None) or {}).get("observations") or ()
    else:
        rows = snapshot(state_dir)
    rows = [row for row in rows if isinstance(row, dict) and row.get("backend") == name
            and isinstance(row.get("checked_at"), (int, float))]
    if not rows:
        return None
    routes: dict = {}
    for row in rows:
        text = str(row.get("model") or "")
        if text not in routes:
            routes[text] = model_route.resolve_route(name, text, state_dir=state_dir)
    bucket = [row for row in rows if _same_bucket(route, routes[str(row.get("model") or "")])]
    account = [row for row in bucket if not (row.get("status") == "failed" and row.get("error") in MODEL_SCOPED)]
    mine = [row for row in bucket if str(row.get("model") or "") == route.model]
    for scope, codes in ((account, policy.observed - MODEL_SCOPED), (mine, policy.observed & MODEL_SCOPED)):
        latest = max(scope, key=lambda row: row["checked_at"], default=None)
        if (latest is not None and latest.get("status") == "failed" and latest.get("error") in codes
                and now - latest["checked_at"] < NOT_NOW_SECONDS):
            code = str(latest["error"])
            minutes = max(1, round((NOT_NOW_SECONDS - (now - latest["checked_at"])) / 60))
            return Verdict(False, "hard" if code in HARD_OBSERVED else "transient", code, OBSERVED,
                           f"这条线路最近一次{assist_records.words(code)}，{minutes} 分钟内先不用它")
    return None


def _same_bucket(target: ModelRoute, other: ModelRoute) -> bool:
    if not target.provider_key and not target.shares_native_account:
        return True
    if other.provider_key != target.provider_key and not (target.shares_native_account and other.shares_native_account):
        return False
    return not (target.account_group and other.account_group and target.account_group != other.account_group)


def _gateway(route, mode) -> Verdict | None:
    if route.kind not in ("gateway", "dsh_gateway") or route.gateway is None:
        return None
    if gateway_ready(route.gateway, mode) is not False:
        return None
    return Verdict(False, "hard", "authentication_error", GATEWAY_NOT_READY,
                   f"模型网关「{route.gateway.display}」还没准备好（缺密钥，或插件没有就绪）：到网页「设置 → 插件」补上，或换个模型")


def gateway_ready(gateway, mode: Mode = "fast") -> bool | None:
    """Whether ``gateway`` can take a request (core/gateways.py ``ready``). A key in the environment or a file is read
    each time; a gateway whose adapter judges it (a plugin's command, an extension's module) is kept
    GATEWAY_READY_SECONDS, and ``mode="fast"`` with nothing kept answers None (not known: counted as ready) without
    asking it, the watch asking it within a minute (``sample``)."""
    if not gateway.has_adapter:
        return gateways.ready(gateway)
    if mode == "fast":
        with _kept_lock:
            kept = _ready_kept.get(gateway.name)
            if kept is not None and time.monotonic() - kept[0] < GATEWAY_READY_SECONDS:
                return kept[1]
            _wanted.add(gateway.name)
        return None
    ready = gateways.ready(gateway)
    with _kept_lock:
        _ready_kept[gateway.name] = (time.monotonic(), ready, gateway.plugin.plugin_id if gateway.plugin else "")
    return ready


def invalidate_gateway_cache(plugin_id: str | None = None) -> None:
    """Drop the kept readiness of ``plugin_id``'s gateways (a plugin enabled, disabled or given a new key), of every
    gateway when omitted."""
    with _kept_lock:
        for name in [name for name, kept in _ready_kept.items() if not plugin_id or kept[2] == plugin_id]:
            _ready_kept.pop(name, None)


def _backend(state_dir, name, model, target, backend, runtime, mode) -> Verdict | None:
    key = (str(state_dir), name, model)
    if mode == "fast":
        with _kept_lock:
            kept = _refusals.get(key)
        if kept is not None and time.monotonic() - kept[0] < BACKEND_SECONDS:
            return kept[1]
    found = backend_refusal(backend, target, name=name, log=getattr(runtime, "log", None))
    verdict = None
    if found is not None:
        code, words, reset, *more = found
        meta = tuple(more[0].items()) if more and isinstance(more[0], dict) else ()
        verdict = Verdict(False, "hard", code, BACKEND_REFUSAL, words, float(reset or 0), meta)
    with _kept_lock:
        _refusals[key] = (time.monotonic(), verdict)
    return verdict


def backend_refusal(backend, ctx, *, name="", log=None):
    """The backend's own refusal of a turn on ``ctx`` (BackendRuntime.start_refusal: (error code, words, reset epoch or
    0[, {more fields}])), None for none. A check that raises refuses nothing and is logged; an answer of another
    shape refuses nothing."""
    check = getattr(backend, "start_refusal", None)
    if not callable(check):
        return None
    try:
        found = check(ctx)
    except Exception as exc:  # noqa: BLE001 - a check that fails never stops a turn
        said = f"start check of {name or 'the backend'} failed: {type(exc).__name__}"
        if callable(log):
            log(said)
        else:
            LOG.warning("%s", said)
        return None
    if (not isinstance(found, tuple) or len(found) not in (3, 4) or found[0] not in ERROR_CODES or not found[0]
            or not isinstance(found[1], str)):
        return None
    return found


def forget() -> None:
    """The kept gateway readiness and backend refusals gone (a settings change, tests)."""
    with _kept_lock:
        _ready_kept.clear()
        _wanted.clear()
        _refusals.clear()


# What the Harness's program and login, and the last tasks, said ----------------------------------------------------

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


def _probe(name, ctx, login=True):
    """This machine's Harness ``name``: its program found, and (``login``) Claude Code's native sign-in."""
    if name == 'acp':  # Each configured agent has its own program (core/acp_agents.py); one found is enough.
        from covey.core import acp_agents
        if not any(shutil.which(agent.command[0]) for agent in acp_agents.agents().values()):
            return {'status': 'unavailable', 'reason': 'executable_missing', 'scope': 'local_preflight'}
        return {'status': 'configured', 'scope': 'local_preflight; model access not probed'}
    executable = _executable(ctx)
    if not executable or not shutil.which(executable):
        return {'status': 'unavailable', 'reason': 'executable_missing', 'scope': 'local_preflight'}
    if name == 'claude' and login:
        # The last pass stays reusable while this runs: cleared up front, a task starting during the
        # watch's check ran its own (2 s).
        try:
            proc = subprocess.run([executable, 'auth', 'status', '--json'], cwd=ctx.workdir,
                                  text=True, capture_output=True, timeout=8, check=False)
            data = json.loads(proc.stdout)
            if data.get('loggedIn') is False:
                _logins.pop(executable, None)
                return {'status': 'unavailable', 'reason': 'authentication', 'scope': 'local_preflight'}
        except (OSError, ValueError, subprocess.SubprocessError):
            _logins.pop(executable, None)
            return {'status': 'unknown', 'reason': 'auth_check_unavailable', 'scope': 'local_preflight'}
        _logins[executable] = time.monotonic()
    if name == 'dsh':
        gateway = gateways.dsh_gateway()
        if gateway is None or not gateway_ready(gateway, "preflight"):
            return {'status': 'unavailable', 'reason': 'authentication', 'scope': 'local_preflight'}
    return {'status': 'configured', 'scope': 'local_preflight; model access not probed'}


def local_check(name, ctx):
    """The availability watch's look at Harness ``name`` (any model): its program and sign-in (``_probe``), the device's
    word on a device. Claude Code not signed in while a gateway of its own is ready can still run that gateway's models:
    'configured', with ``login`` "no" (or "unknown") kept beside it so that ``evaluate`` refuses its native models."""
    if device_of(ctx):
        return device_check(name, ctx)
    found = _probe(name, ctx)
    if name == 'claude' and found.get('reason') in ('authentication', 'auth_check_unavailable') \
            and any(gateway_ready(g, "preflight") for g in gateways.for_harness('claude')):
        return {'status': 'configured', 'scope': 'local_preflight; gateway ready',
                'login': 'no' if found['reason'] == 'authentication' else 'unknown'}
    return found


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


def watch(gateway, ctx):
    every(gateway.runtime, 60, sample, args=(gateway, ctx))


def sample(gateway, ctx):
    """Each Harness's local preflight and the model-access observations, for the health endpoint; and the readiness of
    the gateways the hot path asked about (``gateway_ready``), read again."""
    contexts = {name: harness.context for name, harness in list(gateway.harnesses.items())}
    checks = {}
    for name, target in contexts.items():
        try:
            checks[name] = {**local_check(name, target), 'checked_at': time.time()}
        except (OSError, ValueError, TypeError, AttributeError):
            checks[name] = {'status': 'unknown', 'scope': 'local_preflight'}
    gateway.runtime.availability_health = {'preflight': checks, 'observations': snapshot(ctx.state_dir)}
    with _kept_lock:
        asked = _wanted | set(_ready_kept)
        _wanted.clear()
    for found in gateways.all_gateways():
        if found.name in asked:
            gateway_ready(found, "preflight")
