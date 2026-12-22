"""Whether a Harness on a model may take work now: ``evaluate``, the one rule every caller asks (a task's dispatch and
start, the 辅助模型, the 备用池 and the scheduler's failover, the 换配置 hint, the switch handoff, a lead's wake).

The model's route comes from core/model_route.py ``resolve_route`` and decides what is asked at all: a retired provider
or a gateway the Bridge no longer has is refused outright (``model_unavailable``), never put on a native account; the
native sign-in is asked only of a route that uses the native account (Claude Code not signed in is refused even while
a gateway of its own is ready), a gateway's readiness and held quota only of a route through it.

What each caller asks is one row of CALLERS (``Policy``); ``mode`` says how:

- ``"fast"`` (the hot paths: the 辅助模型 on every butler message, the 换配置 hint, a lead's wake, the handoff in a task
  runner): nothing is started and nothing waited on, and no more is read than the caller uses. The Harness's program
  and sign-in, and the recent outcomes, are what the availability watch last saw (``runtime.availability_health``;
  without a runtime the outcomes are read from the state directory); whether a gateway is the native login's account
  is what was last read (core/same_account.py ``folded``); a gateway only its adapter can judge
  (``Gateway.ready_by_adapter``) is what the watch kept less than GATEWAY_READY_SECONDS ago (``gateway_ready``:
  unknown counts as ready); the backend's own refusal is asked ``quick`` and kept BACKEND_SECONDS; a held quota's words
  leave out the model list.
- ``"preflight"`` (a task's dispatch and start, a backup before the topic moves, the watch): asked now, which may run
  ``claude auth status`` or a plugin's adapter command; never under ``LOCK``, ``topic_lock`` or a start-up lock.

Recent task outcomes (``observe``, ``<state>/backend-health``: turns that ran on this machine's Harness, not ones on a
device or refused before they started) count by the route's bucket (its provider, or the native account with Antigravity's quota group):
HARD_OBSERVED (the account, the quota, the model) stops every caller that weighs them until a later turn there
succeeds; TRANSIENT_OBSERVED (a passing limit, a server fault) never stops the 辅助模型 (core/assist.py PASSING), and
the callers that pick among routes steer clear of it as well. A device's Harness is judged by what the device said
(``device_check``) alone: none of this machine's routes, outcomes, quotas, gateways or backend refusals.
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
from covey.core import (gateways, model_route, plugin_cache, plugin_gateways, quota_hold, same_account, state_adapter,
                        state_router)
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
_logins: dict = {}  # executable -> monotonic time of its last passing login check (under ``_kept_lock``)

NOT_NOW_SECONDS = 900  # How long an observed failure stands (core/assist.py BREAK_SECONDS is the same window).
# An observed failure the next try would very likely meet too: the account's login, its quota, the model itself.
HARD_OBSERVED = frozenset({"authentication_error", "quota_exhausted", "model_blocked", "model_unavailable"})
# One that passes by itself within minutes.
TRANSIENT_OBSERVED = frozenset({"rate_limited", "server_fault"})
# Observed failures that are one model's: another model on the same account is not stopped by them.
MODEL_SCOPED = frozenset({"model_unavailable", "model_blocked", "transport_error"})
# Past the watch's next round, which starts a minute after the last one ended and takes a while itself (core/loops.py
# ``every``): a gateway it found not ready stays so between two rounds.
GATEWAY_READY_SECONDS = 150.0
BACKEND_SECONDS = 60.0  # How long a backend's own refusal is kept for ``mode="fast"``.
# Verdict reasons a caller tells apart.
GATEWAY_NOT_READY, QUOTA_HELD, BACKEND_REFUSAL = "gateway_not_ready", "gateway_quota_held", "backend_refusal"
OBSERVED, NOT_SIGNED_IN = "observed_failure", "not_signed_in"
# Routes that sign with the Harness's own login (beside a gateway on the same account, ``shares_native_account``).
NATIVE_SIGN_IN = ("native", "turn_relay")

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
    NOT_NOW_SECONDS), ``quota`` (the gateway quota it draws on is not held), ``ready`` (the route's gateway can take a
    request) and ``backend`` (the backend's own refusal, BackendRuntime.start_refusal)."""
    route: bool = True
    local: bool = False
    observed: frozenset = frozenset()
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
    # app/assist.py ``check``, on every butler message.
    "assist": Policy(local=True, observed=HARD_OBSERVED, ready=True, quota=True, backend=True),
    # A backup on another Harness than the failed turn's (app/turns/scheduler_failover.py, worker_failover.py).
    "failover": Policy(local=True, observed=PICKING, ready=True, quota=True, backend=True),
    # A backup on the failed turn's own Harness: how its routes rest is the pool's (core/worker_failover.py rest).
    "backup": Policy(ready=True, quota=True, backend=True),
    # The 换配置 card's 换个 Harness (app/launch/harness_switch.py other_harness_key).
    "switch_hint": Policy(local=True, observed=PICKING, ready=True, quota=True, backend=True),
    # The old model of a switch, asked for a handoff summary in the task runner (app/launch/switch_handoff.py unfit).
    "handoff": Policy(observed=PICKING | {"transport_error"}, quota=True),
    # A lead's wake (app/project/project_loop.py limit_wait): held while its gateway's quota is; no route is resolved.
    "lead_wake": Policy(route=False, quota=True),
}

_kept_lock = threading.Lock()  # Over the three below.
_ready_kept: dict = {}  # gateway name -> (monotonic time, ready, plugin id, ``_plugins_now`` then)
# (state directory, harness, model) -> (monotonic time, Verdict or None, ``_plugins_now`` then): this machine's alone, a
# device's Harness is never asked (``evaluate``).
_refusals: dict = {}


def evaluate(state_dir, harness, model="", *, runtime=None, ctx=None, backend=None, mode: Mode = "fast", caller="task",
             now=None) -> Verdict:
    """Whether ``harness`` on ``model`` ('' its own default) may take work now for ``caller`` (a key of CALLERS), asked the
    ``mode`` way (the module docstring). ``runtime``: the Bridge's (the watch's last preflight and observations; its
    ``log``); ``ctx``: the context a local or device check and the backend's refusal read (the backend's scoped here to
    ``model``, '' included), whose device a task on it runs on; ``backend``: the Harness's BackendRuntime. Never starts
    nor waits on anything in ``"fast"`` mode. The answer's ``route`` is the model's where the policy needed it, else None."""
    policy = CALLERS[caller]
    name, model = str(harness or ""), str(model or "")
    if not name:
        return Verdict(True)
    if ctx is not None and device_of(ctx):
        # What the device last said (its kept answers, two small files): nothing of this machine's is the device's.
        found = _said(device_check(name, ctx)) if policy.local else None
        return found or Verdict(True)
    fast = mode == "fast"
    route = (model_route.resolve_route(name, model, state_dir=state_dir, kept=fast)
             if policy.route or policy.local or policy.observed or policy.ready else None)
    found = None
    if policy.route and route.unavailable:
        found = Verdict(False, "hard", "model_unavailable", route.kind, route.notice)
    if found is None and policy.local:
        found = _local(name, route, runtime, ctx, mode)
    if found is None and policy.observed:
        health = getattr(runtime, "availability_health", None) if fast else None
        rows = (health.get("observations") or ()) if health is not None else snapshot(state_dir)
        found = _observed(state_dir, name, route, rows, policy.observed, time.time() if now is None else now, fast)
    if found is None and policy.quota:  # Before the readiness: it says when it is back, and reads one file.
        held = quota_hold.blocks(state_dir, name, model, now)  # Its own clock when no ``now`` is given.
        if held is not None:
            # Where to go instead is named from Codex's model list: read only for a turn's card, which shows it.
            words = quota_hold.failure_words(*held, now, catalog={} if fast else None)
            found = Verdict(False, "hard", "quota_exhausted", QUOTA_HELD, words, float(held[1].get("reset_at") or 0))
    if found is None and policy.ready:
        found = _gateway(route, mode)
    if found is None and policy.backend and backend is not None and ctx is not None:
        target = context_for_model(ctx, model, state_dir, exact=True)
        found = _backend(state_dir, name, model, target, backend, runtime, mode)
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
    """Whether a turn on ``route`` signs in with its Harness's own login: a native model, a turn relayed through it
    (NATIVE_SIGN_IN), a gateway on the same account. Never a gateway or agent that signs the request itself, dsh's
    gateway, nor a route gone (a missing gateway, a retired provider), which is refused as such."""
    return route.kind in NATIVE_SIGN_IN or route.shares_native_account


def _local(name, route, runtime, ctx, mode) -> Verdict | None:
    """This machine's Harness program and the native sign-in its route needs: asked now (``preflight``), else what the
    watch last saw."""
    login = needs_native_login(route)
    if mode == "fast":
        check = ((getattr(runtime, "availability_health", None) or {}).get("preflight") or {}).get(name) or {}
        if check.get("login") == "no":  # Not signed in, though a gateway was ready (``local_check``): "configured".
            check = {**check, "status": "unavailable", "reason": "authentication"}
        return _said(check, login)
    if ctx is None:
        return None
    if name == "claude" and login:
        executable = _executable(ctx)
        with _kept_lock:
            passed = _logins.get(executable)
        if passed is not None and time.monotonic() - passed < LOGIN_REUSE and shutil.which(executable):
            return None  # A pass less than LOGIN_REUSE ago, the program still there.
    return _said(_probe(name, ctx, login=login), login)


def _said(check, login=True) -> Verdict | None:
    """The refusal ``check`` says (``_probe``'s, ``device_check``'s or the watch's): the program missing, or the sign-in
    when the route needs it (``login``); None for neither. dsh's gateway not ready is the gateway check's to say
    (``_gateway``), in the words every caller gives it."""
    if check.get("status") != "unavailable" or check.get("reason") == GATEWAY_NOT_READY:
        return None
    if check.get("reason") == "authentication":
        return Verdict(False, "hard", "authentication_error", NOT_SIGNED_IN, "模型后端尚未登录") if login else None
    return Verdict(False, "hard", "spawn_failed", str(check.get("reason") or "unavailable"), "模型后端程序不可用")


def _observed(state_dir, name, route, rows, codes, now, kept) -> Verdict | None:
    """The latest failure with one of ``codes`` on ``route``'s bucket (its provider, or the native account and its quota
    group) less than NOT_NOW_SECONDS ago, with no turn there succeeding since (a later failure of another kind leaves it
    standing); for a code of MODEL_SCOPED, on the same model. A Harness default with no provider of its own (an ACP
    default) counts every row of the Harness. ``kept``: the rows' routes as the hot path resolves them."""
    rows = [row for row in rows if isinstance(row, dict) and row.get("backend") == name
            and isinstance(row.get("checked_at"), (int, float))]
    if not rows:
        return None
    routes: dict = {}
    for row in rows:
        text = str(row.get("model") or "")
        if text not in routes:
            routes[text] = model_route.resolve_route(name, text, state_dir=state_dir, kept=kept)
    bucket = [row for row in rows if _same_bucket(route, routes[str(row.get("model") or "")])]
    account = [row for row in bucket if not (row.get("status") == "failed" and row.get("error") in MODEL_SCOPED)]
    mine = [row for row in bucket if str(row.get("model") or "") == route.model]
    for scope, wanted in ((account, codes - MODEL_SCOPED), (mine, codes & MODEL_SCOPED)):
        cleared = max((row["checked_at"] for row in scope if row.get("status") == "responded"), default=float("-inf"))
        latest = max((row for row in scope if row.get("status") == "failed" and row.get("error") in wanted
                      and row["checked_at"] > cleared), key=lambda row: row["checked_at"], default=None)
        if latest is not None and now - latest["checked_at"] < NOT_NOW_SECONDS:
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
    """Whether ``gateway`` can take a request (core/gateways.py ``ready``). A key (in the environment, the plugin's
    secret or a file; a plugin adapter that only lists models leaves it to the key) is read each time; a gateway only its
    adapter can judge (``Gateway.ready_by_adapter``: a plugin command that resolves, an extension's module) is kept
    GATEWAY_READY_SECONDS, and ``mode="fast"`` with nothing kept answers None (not known: counted as ready) without
    asking it. The watch asks every such gateway each round, its first included (``sample``). What was kept before a
    plugin or the gateway table changed (a key written or cleared, a plugin switched on or off, its ``gateways.dirty``:
    ``_plugins_now``) is not known any more."""
    if not gateway.ready_by_adapter:
        return gateways.ready(gateway)
    if mode == "fast":
        with _kept_lock:
            kept = _ready_kept.get(gateway.name)
        fresh = kept is not None and time.monotonic() - kept[0] < GATEWAY_READY_SECONDS and kept[3] == _plugins_now()
        return kept[1] if fresh else None
    seen = _plugins_now()  # Before asking: a change while it answers leaves this answer stale.
    ready = gateways.ready(gateway)
    with _kept_lock:
        _ready_kept[gateway.name] = (time.monotonic(), ready, gateway.plugin.plugin_id if gateway.plugin else "", seen)
    return ready


def _plugins_now() -> tuple:
    return gateways.generation(), plugin_cache.generation(), plugin_gateways.resolve_generation()


def invalidate_gateway_cache(plugin_id: str | None = None) -> None:
    """Drop the kept readiness of ``plugin_id``'s gateways (a plugin enabled, disabled or given a new key), of every
    gateway when omitted; and every backend's kept refusal, which does not say what it was worked out from."""
    with _kept_lock:
        _refusals.clear()
        for name in [name for name, kept in _ready_kept.items() if not plugin_id or kept[2] == plugin_id]:
            _ready_kept.pop(name, None)


def _backend(state_dir, name, model, target, backend, runtime, mode) -> Verdict | None:
    key = (str(state_dir), name, model)
    if mode == "fast":
        with _kept_lock:
            kept = _refusals.get(key)
        if kept is not None and time.monotonic() - kept[0] < BACKEND_SECONDS and kept[2] == _plugins_now():
            return kept[1]
    seen = _plugins_now()  # As in ``gateway_ready``: a plugin changed while the backend answers leaves its answer stale.
    found = backend_refusal(backend, target, name=name, log=getattr(runtime, "log", None), quick=mode == "fast")
    verdict = None
    if found is not None:
        code, words, reset, *more = found
        meta = tuple(more[0].items()) if more and isinstance(more[0], dict) else ()
        verdict = Verdict(False, "hard", code, BACKEND_REFUSAL, words, float(reset or 0), meta)
    with _kept_lock:
        _refusals[key] = (time.monotonic(), verdict, seen)
    return verdict


def backend_refusal(backend, ctx, *, name="", log=None, quick=False):
    """The backend's own refusal of a turn on ``ctx`` (BackendRuntime.start_refusal: (error code, words, reset epoch or
    0[, {more fields}])), None for none; ``quick``: what it reads at once alone (the hot path). A check that raises
    refuses nothing and is logged; an answer of another shape refuses nothing."""
    check = getattr(backend, "start_refusal", None)
    if not callable(check):
        return None
    try:
        found = check(ctx, quick=True) if quick else check(ctx)  # A backend's own check may not know ``quick``.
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
    """The kept gateway readiness, backend refusals and passing logins gone (a settings change, tests)."""
    with _kept_lock:
        _ready_kept.clear()
        _refusals.clear()
        _logins.clear()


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
            passed = data.get('loggedIn') is not False
        except (OSError, ValueError, subprocess.SubprocessError):
            with _kept_lock:
                _logins.pop(executable, None)
            return {'status': 'unknown', 'reason': 'auth_check_unavailable', 'scope': 'local_preflight'}
        with _kept_lock:
            if passed:
                _logins[executable] = time.monotonic()
            else:
                _logins.pop(executable, None)
        if not passed:
            return {'status': 'unavailable', 'reason': 'authentication', 'scope': 'local_preflight'}
    if name == 'dsh':
        gateway = gateways.dsh_gateway()
        if gateway is None or not gateway_ready(gateway, "preflight"):
            # Said in the gateway's words by its own check (``_gateway``), or as a route gone when there is none.
            return {'status': 'unavailable', 'reason': GATEWAY_NOT_READY, 'scope': 'local_preflight'}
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
    """Keep how a turn of ``name`` on ``model`` ended (``_observed`` reads the latest). Nothing of one that ran on a device:
    it used the device's own account, and says nothing of this machine's."""
    if device_of(ctx):
        return
    # Only canonical backend outcome codes, never exception text or user content.
    if error not in ERROR_CODES:
        error = 'process_exit'
    key = name + '-' + hashlib.sha256(model.encode()).hexdigest()[:16]
    write_json(ctx.state_dir / 'backend-health' / (key + '.json'), {
        'backend': name, 'model': model, 'checked_at': time.time(), 'status': status,
        'error': error, 'scope': 'last_task_observation; not an active availability probe'})


def snapshot(state):
    values = []
    try:  # In DB mode the observations are rows: listed through the routing layer.
        paths = state_router.json_paths(Path(state) / 'backend-health')
    except (OSError, *state_adapter.UNAVAILABLE) as exc:  # Not listed now: no observations this time, never a failure.
        LOG.warning('backend-health not listed: %s', type(exc).__name__)
        return values
    for path in paths:
        try:
            row = read_json(path)
            if row.get('backend') not in HARNESSES:
                continue  # Left by a Harness no longer in the roster.
            row['age_seconds'] = max(0, round(time.time() - row['checked_at']))
            row['stale'] = row['age_seconds'] > 900
            values.append(row)
        except (OSError, ValueError, KeyError, *state_adapter.UNAVAILABLE):
            continue
    return values


def watch(gateway, ctx):
    every(gateway.runtime, 60, sample, args=(gateway, ctx))


def sample(gateway, ctx):
    """Each Harness's local preflight and the model-access observations, for the health endpoint and the hot path; then
    what the hot path reads kept but never asks itself, from the first round on: every gateway only its adapter can
    judge (``gateway_ready``) and each Harness's same-account fold (core/same_account.py ``folded``)."""
    contexts = {name: harness.context for name, harness in list(gateway.harnesses.items())}
    checks = {}
    for name, target in contexts.items():
        try:
            checks[name] = {**local_check(name, target), 'checked_at': time.time()}
        except (OSError, ValueError, TypeError, AttributeError):
            checks[name] = {'status': 'unknown', 'scope': 'local_preflight'}
    gateway.runtime.availability_health = {'preflight': checks, 'observations': snapshot(ctx.state_dir)}
    for found in gateways.all_gateways():
        if found.ready_by_adapter:
            gateway_ready(found, "preflight")
    for harness in same_account.READERS:
        same_account.folded(harness)
