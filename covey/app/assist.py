"""辅助模型 (assist, docs/configuration.md 辅助模型): the one way the Bridge's background model calls go out. 分流 (the track
judge), 整理专项 (its judge and, inside a run, the 话题要点 backfill), 记忆自己长 and the web chat area's summary and reply draft
(app/web/web_im_assist.py) and the 用量战报's short line (app/panels/report_view.py) all ask here (FEATURES); none of them
picks a Harness or calls app/butler/track_judge.py's ``tools``, ``ask`` or ``judge`` or a backend's ``ask_once`` itself
(tests/test_structure.py AssistExitTest). 看看, the evening candidates and 整理记忆 work by their rules alone, the
real-time merge and the patrol were taken out (T898).

Which Harness, model and budget (``route``), from the settings' 辅助模型 (the web page's 设置; core/butler_settings.py AssistChoice). One for
every feature (T924, the owner: 这块不用分开): no light model is picked for 分流 and 记忆自己长 and another for 整理专项.

- 不用模型 (``off``): no call at all; each feature has its own way without one (分流: a new track; 整理专项: no scheduled
  run, a run the owner starts says why; 记忆自己长: the checkpoint's 以后/别再 rule records the owner's corrections).
- A Harness named: that one only, on the model and budget named with it ('' each: the Harness's own). Not enabled, unable to answer one question by itself, unusable now (app/availability.py
  ``evaluate`` for the 辅助模型: its route, the availability watch's last preflight, the latest task outcomes the Bridge
  holds in memory that are not a passing limit, its gateway's readiness and quota, the backend's own refusal such as
  Antigravity's sign-in and accounts), broken for the background (core/assist.py ``breakers``), cooling for this feature or
  gated for the day: no call, and the reason says so. Never another Harness.
- 自动（跟随管家）: the butler's Harness while the butler or projects are on (core/butler.py ``enabled``; a project's lead
  runs on the same, T982), then the Harness of 新话题默认 where the settings name one (none named: the Bridge's default
  Harness), each with that setting's model and budget (``follow``, ``effort``: the butler's gemini-4-neon at xhigh is asked
  at xhigh, never a lower one put in its place; a level the model no longer lists at the level a job of it runs,
  core/budgets.py; an orchestration mode at its budget alone, core/defaults.py budget_of; a gateway's Codex model is
  asked through that gateway; a setting with no model leaves both to the Harness). The first that
  passes the checks above answers. One that fails on its environment (core/assist.py BREAKS) has
  the next one take the call (at most MAX_TRIES Harnesses a call), but for 分流, which asks once and falls back to a new
  track on any failure: it is on the path of the owner's message. A timeout or a refusal never goes to another Harness.

What a call leaves (core/assist.py ``settle``), for its lane (core/assist.py Lane: the Harness, the model it ran on, the
model gateway it went through; one lane's failures never stop another): its ``recent`` row; an environment failure breaks
that lane for the automatic calls for 15 minutes; an official refusal of a batch feature (BATCH) cools that feature on that
lane for 6 hours, and every refusal counts toward the lane's gate of the day. A call the owner asked for (``manual``) goes
past a break, a cooling or the gate, once a lane a minute (core/assist.py TRY_SECONDS), and its answer clears the break.
A change of the setting clears the breaks and the coolings.

Before a process starts the call is checked again against the settings read now (``allowed``): a Harness the owner no
longer allows is refused with a log line ``assist refused harness=… feature=…``. No process is kept between calls: each
question starts its own (app/butler/track_judge.py).
"""
from __future__ import annotations

import dataclasses
import threading
import time
from pathlib import Path
from typing import Callable

from covey.app import availability
from covey.app.butler import track_judge
from covey.app.butler.track_judge import Failed
from covey.core import assist as records
from covey.core import budgets, butler, butler_settings, gateways, projects
from covey.core.harness import backend_capability_contexts, context_for_model
from covey.core.defaults import budget_of

CLAUDE = track_judge.CLAUDE
AUTO, NONE = "auto", "none"  # The setting's two choices that are not a Harness (the cards' and the page's values).
MAX_TRIES = 2
SETTINGS_SECONDS = 5.0  # How long a read of main-thread.json is trusted (a write here forgets it at once).


@dataclasses.dataclass(frozen=True)
class Feature:
    label: str
    batch: bool = False  # A refusal cools the feature on that Harness (BATCH); else only the item it was about.
    row: str = ""  # The feature whose 后台活最近一次 row its calls are kept under ('' its own).
    max_effort: str = ""  # Optional upper bound on reasoning effort for latency-sensitive editing ('' keeps the setting's).


TRACK, TIDY, BACKFILL, LEARN, CORRECTION, IMPORT, REPLY_POLISH, IM_ASSIST, REPORT_QUIP, GROUP_GATE, BRANCH_DISTILL = (
    "track", "tidy", "backfill", "learn", "correction", "import", "reply_polish", "im_assist", "report_quip",
    "group_gate", "branch_distill")
FEATURES = {
    TRACK: Feature("分流"),
    TIDY: Feature("整理专项", batch=True),
    BACKFILL: Feature("补话题要点", row=TIDY),  # Only inside a 整理 run (app/project/tidy_run.py), before it judges.
    LEARN: Feature("自动记记忆"),
    # The owner's words of a project's turn (app/project/corrections.py): a short list to match them with, no deep thought.
    CORRECTION: Feature("认出用户纠正", row=LEARN, max_effort="low"),
    IMPORT: Feature("首次导入"),  # 全部导入 on the 首次导入 card (app/panels/first_import.py), the owner's click.
    # Plain-language editing sits on the reply delivery path and does not benefit from heavy reasoning (xhigh thinking
    # alone times out before emitting text), so cap heavy budgets to low while staying on the owner's Harness and model.
    REPLY_POLISH: Feature("白话精修", max_effort="low"),
    # The chat area's summary and reply draft (app/web/web_im_assist.py): the owner waits on the page for a short answer, so
    # heavy budgets are capped to low as for REPLY_POLISH.
    IM_ASSIST: Feature("聊天摘要与拟回复", max_effort="low"),
    # 用量战报的一句短评 (app/panels/report_view.py): one short line from a few redacted numbers, warmed once a day in the
    # background or asked for on the page; heavy budgets add nothing to it, so capped to low as above.
    REPORT_QUIP: Feature("战报短评", max_effort="low"),
    # 群聊前置回复判定 (app/panels/group_gate.py): lightweight JSON verdict on pure-@ or unmentioned group-thread
    # messages; capped to low to keep gate latency bounded on background threads.
    GROUP_GATE: Feature("群聊前置判定", max_effort="low"),
    # 共创支线结论提炼 (app/web/web_branch.py): on-demand editable 300-600 char conclusion draft from branch history.
    BRANCH_DISTILL: Feature("支线结论提炼", max_effort="low"),
}
_HEAVY_EFFORTS = frozenset({"medium", "high", "xhigh", "max", "ultra"})
# The web page's 后台活最近一次 lists these first, in this order (another feature only when its latest call is on the
# setting's lane now, ``recent``).
SHOWN = (TRACK, TIDY, LEARN)


@dataclasses.dataclass(frozen=True)
class Choice:
    """One Harness a call may go through: its name, backend and context, and the model id of the setting it goes by
    (``follow``: named with the Harness or followed; its provider is the call's; '' the Harness's own). ``lane``: its core/assist.py Lane when the check worked it out (None:
    worked out when the call is kept, ``lane_for``); ``bypass``: the reason (broken, cooling, refusal_gate) a call the owner
    asked for goes past (core/assist.py ``take_try`` before it starts), '' none. ``effort``: the budget of that setting,
    with ``follow`` ('' none: the Harness's own). ``named``: the setting names this Harness (not 自动)."""
    name: str
    backend: object = None
    ctx: object = None
    follow: str = ""
    lane: object = None
    bypass: str = ""
    effort: str = ""
    named: bool = False


@dataclasses.dataclass(frozen=True)
class Route:
    """Where a call goes: ``first`` (None: nowhere, ``why`` says why: core/assist.py NOT_ASKED or a reason of the Harness
    ``about``), ``rest`` the further Harnesses of 自动, ``mode`` auto, named or none. ``lane``: with ``first`` None, the
    lane of ``about`` the setting named (``setting_lane``; an empty one with no Harness), kept with the row of the call."""
    first: Choice | None = None
    rest: tuple = ()
    mode: str = AUTO
    why: str = ""
    about: str = ""
    detail: str = ""
    lane: records.Lane = records.Lane("")

    @property
    def harness(self) -> str:
        return self.first.name if self.first is not None else ""


def name_of(harness, apps=None) -> str:
    """Display title for ``harness`` from live Bridge apps or the Harness roster."""
    name = str(harness or "")
    if not name:
        return ""
    app = (apps or {}).get(name)
    title = getattr(getattr(app, "spec", None), "title", "") if app is not None else ""
    if title:
        return str(title)
    from covey.app.harnesses import title_of
    return title_of(name)


# What the settings say, read with a short memory -------------------------------------------------------------------

_lock = threading.Lock()
_settings: dict = {}  # state directory -> (monotonic time, Settings)


def settings_of(state, *, fresh=False):
    key = str(state)
    now = time.monotonic()
    with _lock:
        held = _settings.get(key)
        if held is not None and not fresh and now - held[0] < SETTINGS_SECONDS:
            return held[1]
    value = butler_settings.load(state)
    with _lock:
        _settings[key] = (time.monotonic(), value)
    return value


def forget() -> None:
    """This process's memory of the settings, and the availability checks it keeps (app/availability.py), gone (a
    settings change, tests)."""
    with _lock:
        _settings.clear()
    availability.forget()
    records.forget()


def state_of(topics, state=None):
    if state is not None:
        return Path(state)
    found = getattr(getattr(topics, "runtime", None), "state_dir", None)
    if found is not None:
        return Path(found)
    for app in (getattr(topics, "apps", None) or {}).values():
        ctx = getattr(getattr(app, "harness", None), "context", None)
        if getattr(ctx, "state_dir", None) is not None:
            return Path(ctx.state_dir)
    return None


# The checks of one Harness -----------------------------------------------------------------------------------------

def tools_of(apps, name, model: str = ""):
    """(backend, context) of the Harness ``name`` when it answers one question (for ``model`` when named, else any
    verified agent/context of that Harness): through the Bridge's own one-shot (core/gates.py ONE_SHOT) or its own
    CLI (core/harness.py ask_once); (None, None) otherwise. The context is the one that passed the check (scoped to
    ``model``, or the first verified agent's), so the call goes the way the check saw: an ACP agent that answers by its own
    ``ask_once`` is never taken for the Bridge's Claude Code one-shot because the Harness's own context names another."""
    harness = getattr((apps or {}).get(name), "harness", None)
    backend, ctx = getattr(harness, "backend", None), getattr(harness, "context", None)
    if backend is None or ctx is None:
        return None, None
    if model:
        target = context_for_model(ctx, model)
        if track_judge.native(backend, target) or track_judge.bridge_one_shot(backend, target):
            return backend, target
        return None, None
    for candidate in backend_capability_contexts(backend, ctx):
        if track_judge.native(backend, candidate) or track_judge.bridge_one_shot(backend, candidate):
            return backend, candidate
    return None, None


def lane_for(choice, feature):
    """The core/assist.py Lane a call of ``feature`` through ``choice`` goes by: the Harness, the model it runs on
    (``shown_model``) and the model gateway of that model (core/gateways.py ``for_model``; '' none)."""
    if choice.lane is not None:
        return choice.lane
    model = shown_model(choice)
    return records.Lane(choice.name, model, gateway_of(choice.name, model or choice.follow))


def gateway_of(harness, model) -> str:
    """The name of the model gateway ``harness``'s ``model`` goes through (core/gateways.py ``for_model``), '' none."""
    try:
        return getattr(gateways.for_model(harness, model), "name", "") or ""
    except Exception:  # noqa: BLE001 - a gateway list that cannot be read names none
        return ""


def setting_lane(apps, name, model) -> records.Lane:
    """The lane of the setting's Harness ``name`` on ``model`` ('' its own default): a call's (``lane_for``) when the
    Harness answers one question here, else the one the setting names (that model and its gateway). Where a call goes,
    the lane a call that asked no model is kept under (``route``) and the lanes the setting goes to now (``lanes_now``)
    are this one rule, so 后台活最近一次 tells an earlier setting's row by it."""
    backend, ctx = tools_of(apps, name, model)
    if backend is None:
        return records.Lane(name, model, gateway_of(name, model))
    return lane_for(Choice(name, backend, ctx, model), TRACK)


def marked(data, harness) -> bool:
    """Whether the record holds anything for ``harness`` (a lane of it, its old break, cooling or count): only then is its
    lane worked out on the way (``check``: the 分流 of every butler message routes)."""
    lanes = any(isinstance(row, dict) and row.get("harness") == harness for row in (data.get("lanes") or {}).values())
    return (lanes or harness in (data.get("breakers") or {})
            or any(key.split(":", 1)[0] == harness for key in (data.get("cooling") or {}))
            or harness in ((data.get("refusals") or {}).get("counts") or {}))


def check(state, runtime, apps, name, feature, *, manual, data, now=None, follow="") -> tuple:
    """(reason, detail, lane, bypass): why the Harness ``name`` may not take a call of ``feature`` ('' it may); its lane when
    the record named it (``marked``, else None); the reason a call the owner asked for (``manual``) goes past (a break, a
    cooling, the gate: once a lane a minute, core/assist.py ``may_try``), '' none."""
    backend, ctx = tools_of(apps, name, follow)
    if (apps or {}).get(name) is None:
        return "not_enabled", "", None, ""
    if backend is None:
        return "not_one_shot", "", None, ""
    found = availability.evaluate(state, name, follow, runtime=runtime, ctx=ctx, backend=backend, caller="assist", now=now)
    if not found.usable:
        return "unusable", found.code, None, ""
    if not marked(data, name):
        return "", "", None, ""
    lane = lane_for(Choice(name, backend, ctx, follow), feature)
    why, detail = "", ""
    row = records.broken(data, lane, now)
    if row is not None:
        why, detail = "broken", str(row.get("code") or "")
    elif FEATURES[feature].batch and records.cooling(data, lane, feature, now):
        why = "cooling"
    elif records.gated(data, lane, now):
        why = "refusal_gate"
    if why and manual and records.may_try(data, lane, now):
        return "", "", lane, why
    return why, detail, lane, ""


# Where a call goes -------------------------------------------------------------------------------------------------

def asked_at(state, harness, model, effort) -> str:
    """The budget a call on ``harness``'s ``model`` is asked at for the saved ``effort``: the level a job of that model runs
    it at (core/budgets.py, as every 思考预算 row draws it), an orchestration mode at its budget alone (budget_of); ''
    with no model named (the Harness's own)."""
    return budget_of(budgets.lookup(state, harness, model).runs(effort)) if model else ""


def followed(settings, apps, default) -> list:
    """[(Harness, model id, saved budget)] of 自动 in its order (the module docstring), each Harness once; ``route`` asks at
    ``asked_at`` of the budget."""
    from covey.app import butler_harness
    out = []
    if butler.enabled() or projects.enabled():  # The projects' leads run on the butler's setting too (T982).
        name = butler_harness.name_of(settings, apps)
        out.append((name, *butler_harness.model_of(settings, name)))
    if settings.topic_defaults.harness:
        row = settings.topic_defaults
        out.append((row.harness, row.model, row.effort))
    if not out and default:
        out.append((default, "", ""))
    seen, kept = set(), []
    for name, model, effort in out:
        if name not in seen:
            seen.add(name)
            kept.append((name, model, effort))
    return kept


def default_of(topics) -> str:
    """The Bridge's default Harness (app/topics.py ``default``), else the first one enabled."""
    return getattr(topics, "default", "") or next(iter(getattr(topics, "apps", None) or {}), "")


def route(topics, feature=TRACK, *, manual=False, state=None, now=None) -> Route:
    """Where a call of ``feature`` goes now (the module docstring). Never raises."""
    state = state_of(topics, state)
    apps = getattr(topics, "apps", None) or {}
    runtime = getattr(topics, "runtime", None)
    if state is None:
        return Route(why="no_backend")
    settings = settings_of(state)
    choice = settings.assist
    if choice.off:
        return Route(mode=NONE, why="none")
    data = records.read(state)
    if choice.harness:
        why, detail, lane, bypass = check(state, runtime, apps, choice.harness, feature, manual=manual, data=data, now=now,
                                          follow=choice.model)
        if why:
            return Route(mode="named", why=why, about=choice.harness, detail=detail,
                         lane=lane or setting_lane(apps, choice.harness, choice.model))
        backend, ctx = tools_of(apps, choice.harness, choice.model)
        return Route(Choice(choice.harness, backend, ctx, choice.model, lane, bypass,
                            asked_at(state, choice.harness, choice.model, choice.effort), named=True), mode="named")
    passed, first_bad = [], None
    for name, model, effort in followed(settings, apps, default_of(topics)):
        why, detail, lane, bypass = check(state, runtime, apps, name, feature, manual=manual, data=data, now=now, follow=model)
        if why:
            first_bad = first_bad or (why, name, detail, lane or setting_lane(apps, name, model))
            continue
        backend, ctx = tools_of(apps, name, model)
        passed.append(Choice(name, backend, ctx, model, lane, bypass, asked_at(state, name, model, effort)))
    if passed:
        return Route(passed[0], tuple(passed[1:]))
    if first_bad:
        why, about, detail, lane = first_bad
        return Route(why=why, about=about, detail=detail, lane=lane)
    return Route(why="no_backend")


def allowed(topics, feature, harness, *, state=None) -> bool:
    """Whether ``harness`` is one the settings, read now, let a call of ``feature`` go to: the named one, or under 自动
    one of the Harnesses it follows; never with 不用模型. The last check before a process starts."""
    state = state_of(topics, state)
    if state is None:
        return False
    choice = settings_of(state, fresh=True).assist
    if choice.off:
        return False
    if choice.harness:
        return harness == choice.harness
    settings = settings_of(state)
    return harness in {row[0] for row in followed(settings, getattr(topics, "apps", None) or {}, default_of(topics))}


# The calls ---------------------------------------------------------------------------------------------------------

def claude_model(choice) -> str:
    """The Claude Code model of a call through ``choice``: the setting's (``follow``), else '' (Claude Code's own
    default: no ``--model``)."""
    return choice.follow


def effort_of(choice, model, feature: str = "") -> str:
    """The budget a call through ``choice`` is asked at: the setting's, when it runs on that setting's model ('' otherwise:
    the Harness's own). Features that declare ``max_effort`` cap heavy budgets to that ceiling so delivery-path editing
    does not spend its timeout thinking."""
    cap = FEATURES[feature].max_effort if feature in FEATURES else ""
    if not choice.effort:
        return cap if (cap and not track_judge.bridge_one_shot(choice.backend, choice.ctx)) else ""
    budget = choice.effort if not track_judge.bridge_one_shot(choice.backend, choice.ctx) or model == choice.follow else ""
    if cap and budget in _HEAVY_EFFORTS:
        return cap
    return budget


def failed_of(route_) -> Failed:
    exc = Failed(route_.why or "no_backend", route_.detail)
    exc.via, exc.model = route_.about, ""
    return exc


def format_stage_timings(timings: dict[str, int] | None) -> str:
    """Compact `` key=value`` timing metadata for assist/polish log lines; numbers only, never content."""
    if not timings:
        return ""
    order = ("prep_ms", "popen_ms", "run_ms")
    parts = [f"{k}={int(timings[k])}" for k in order if k in timings]
    return (" " + " ".join(parts)) if parts else ""


def ask(feature, system, data, *, topics, limit, cwd, manual=False, state=None,
        log: Callable[[str], None] | None = None) -> str:
    """One question of ``feature`` (FEATURES), its raw answer as Claude Code's JSON envelope (app/butler/track_judge.py
    ``answer_text`` reads it); Failed with the reason otherwise (``via``: the Harness it concerns, ``model``). ``manual``: the owner asked for it (✨ 整理, the butler's projects_tidy): a break, a cooling or the
    day's gate does not stop it, once a lane a minute. Asked again each call: a loop over topics never keeps a backend
    across calls."""
    if feature not in FEATURES:
        raise ValueError(f"unknown assist feature {feature!r}")
    state = state_of(topics, state)
    log = log or (getattr(getattr(topics, "runtime", None), "log", None) or print)
    kept = FEATURES[feature].row or feature  # The recent row (and a batch feature's cooling) it is kept under.
    found = route(topics, feature, manual=manual, state=state)
    if found.first is None:
        if state is not None:
            records.settle(state, feature=kept, harness=found.about, model=found.lane.model, gateway=found.lane.gateway,
                           code=found.why, manual=manual, batch=FEATURES[feature].batch)
        raise failed_of(found)
    tries = [found.first, *found.rest][:MAX_TRIES]
    for number, choice in enumerate(tries):
        if not allowed(topics, feature, choice.name, state=state):
            log(f"assist refused harness={choice.name} feature={feature}")
            exc = Failed("not_allowed")
            exc.via, exc.model = choice.name, ""
            raise exc
        lane = lane_for(choice, feature)
        if choice.bypass:
            if not records.take_try(state, lane):  # Another of his calls went past it within the minute.
                exc = Failed(choice.bypass, "tried")
                exc.via, exc.model = choice.name, lane.model
                raise exc
            log(f"assist past {choice.bypass} harness={choice.name} feature={feature}: the owner's call, once a minute")
        started = time.monotonic()
        try:
            # The setting's model and budget, every feature alike (``claude_model``; a native Harness's own CLI checks the
            # model and budget against its catalog, backends/agy/judge.py, backends/codex/judge.py ``choose``).
            asked = claude_model(choice)
            with track_judge.collect_timings() as call_timings:
                raw = track_judge.ask(system, data, backend=choice.backend, ctx=choice.ctx, limit=limit, cwd=cwd,
                                      model=asked, follow=choice.follow, effort=effort_of(choice, asked, feature))
            track_judge.answer_text(raw)  # An error envelope is a failure of the call, with its reason.
        except Failed as exc:
            ms = round((time.monotonic() - started) * 1000)
            code = exc.reason
            records.settle(state, feature=kept, harness=choice.name, model=lane.model, gateway=lane.gateway, code=code, ms=ms,
                           manual=manual, batch=FEATURES[feature].batch)
            log(f"assist failed feature={feature} harness={choice.name} reason={code} ms={ms}"
                + format_stage_timings(call_timings)
                + (f" detail={exc.detail[:160]}" if exc.detail else ""))
            exc.via, exc.model = choice.name, lane.model
            if records.kind_of(code) == "break" and number + 1 < len(tries):
                log(f"assist next feature={feature} from={choice.name} to={tries[number + 1].name}")
                continue
            raise
        ms = round((time.monotonic() - started) * 1000)
        records.settle(state, feature=kept, harness=choice.name, model=lane.model, gateway=lane.gateway, ms=ms, manual=manual,
                       batch=FEATURES[feature].batch)
        return raw
    raise failed_of(found)  # Not reached: the last try raises.


def judge(message, *, topics, question="", log=print, environ=None, state=None):
    """分流's verdict on ``message`` (app/butler/track_judge.py ``judge``) through the route of TRACK: one Harness, one try (it is on
    the owner's message's path); with none (不用模型, the named one unusable) a ``new`` Verdict whose ``why`` says why."""
    state = state_of(topics, state)
    found = route(topics, TRACK, state=state)
    if found.first is None:
        verdict = track_judge.judge(message, question=question, log=log, environ=environ,
                                    unrouted=found.why)
        if verdict.why == found.why and state is not None:
            records.settle(state, feature=TRACK, harness=found.about, model=found.lane.model, gateway=found.lane.gateway,
                           code=found.why)
        return verdict
    choice = found.first
    if not allowed(topics, TRACK, choice.name, state=state):
        log(f"assist refused harness={choice.name} feature={TRACK}")
        return track_judge.judge(message, question=question, log=log, environ=environ,
                                 unrouted="not_allowed")
    model = claude_model(choice)
    verdict = track_judge.judge(message, question=question, backend=choice.backend, ctx=choice.ctx,
                                log=log, environ=environ, follow=choice.follow, model=model,
                                effort=effort_of(choice, model))
    if verdict.why not in track_judge.NOT_CALLED and state is not None:
        code = "" if verdict.why in ("ok", "low_confidence") else verdict.why
        lane = lane_for(choice, TRACK)
        records.settle(state, feature=TRACK, harness=choice.name, model=lane.model, gateway=lane.gateway, code=code,
                       ms=verdict.ms)
    return verdict


# The settings changed ------------------------------------------------------------------------------------------------

def on_settings_changed(state_dir, before, after) -> None:
    """main-thread.json written (core/butler_settings.py ``listen``): the settings read again from now on; a change of the
    辅助模型 clears its breaks and coolings."""
    forget()
    try:
        if before is not None and after is not None and before.assist != after.assist:
            records.clear(state_dir)
    except Exception:  # noqa: BLE001 - the write itself is done
        pass


butler_settings.listen(on_settings_changed)


# What the web page's 设置 says ------------------------------------------------------------------------------------

def shown_model(choice) -> str:
    """The model id a call through ``choice`` runs on ('' not known: the Harness's own default): Claude Code's
    ``claude_model``; Codex's and Antigravity's as their backend says (``ask_model``)."""
    if choice is None:
        return ""
    if track_judge.bridge_one_shot(choice.backend, choice.ctx):
        return claude_model(choice)
    pick = getattr(choice.backend, "ask_model", None)
    if pick is None:
        return ""
    try:
        return str(pick(choice.ctx, follow=choice.follow) or "")
    except Exception:  # noqa: BLE001
        return ""


def describe(topics, *, state=None) -> dict:
    """What the 辅助模型 section says under its rows: {mode, harness, model, effort, why, about, words}; ``words``: 现在：
    （跟随管家）Antigravity · gemini-4-neon · xhigh."""
    found = route(topics, TRACK, manual=True, state=state)
    setting = settings_of(state_of(topics, state)).assist if state_of(topics, state) is not None else None
    mode = NONE if setting is not None and setting.off else ("named" if setting is not None and setting.harness else AUTO)
    if found.first is None:
        about = name_of(found.about) if found.about else ""
        reason = records.words(found.detail or found.why) if found.why == "unusable" else records.words(found.why)
        words = "不调模型，只按规则做。" if found.why == "none" else \
            f"现在用不了：{about + ' ' if about else ''}{reason}。先只按规则做。"
        return {"mode": mode, "harness": found.about, "model": "", "effort": "", "why": found.why, "about": found.about,
                "words": words}
    model = shown_model(found.first)
    effort = (effort_of(found.first, model) if track_judge.bridge_one_shot(found.first.backend, found.first.ctx)
              else found.first.effort)
    # Named as U5 asks (docs/ui.md 13): a model the Harness picks itself is its login's, a budget left to it is not said.
    shown = " · ".join([name_of(found.first.name), model or "当前登录账号的模型", *([effort] if effort else [])])
    # The row's own line already names the background calls (cards/settings_rows.py ASSIST_NOTE): only what it runs on.
    words = f"现在：{'跟随管家，' if mode == AUTO else ''}{shown}。"
    return {"mode": mode, "harness": found.first.name, "model": model, "effort": effort, "why": "", "about": "",
            "words": words}


def offered(topics, *, state=None) -> list:
    """The 辅助模型 row's choices [(value, words)]: 自动, each Harness enabled here that answers one question by itself
    (the roster's order), 不用模型; a Harness the settings name that is not among them is kept, so the row says it."""
    from covey.core.roster import NAMES as ROSTER
    apps = getattr(topics, "apps", None) or {}
    names = [name for name in (*ROSTER, *apps) if name in apps and tools_of(apps, name)[0] is not None]
    names = list(dict.fromkeys(names))
    state = state_of(topics, state)
    named = settings_of(state).assist.harness if state is not None else ""
    if named and named not in names:
        names.append(named)
    from covey.cards.settings_rows import ASSIST_AUTO, ASSIST_NONE, ASSIST_WORDS
    return [(ASSIST_AUTO, ASSIST_WORDS[ASSIST_AUTO]), *((name, name_of(name, apps)) for name in names),
            (ASSIST_NONE, ASSIST_WORDS[ASSIST_NONE])]


def current(settings) -> str:
    """The row's value of ``settings`` (core/butler_settings.py Settings): auto, none or the Harness named."""
    from covey.cards.settings_rows import ASSIST_AUTO, ASSIST_NONE
    choice = settings.assist
    return ASSIST_NONE if choice.off else choice.harness or ASSIST_AUTO


def chosen(option, offered_) -> object:
    """The AssistChoice a click on ``option`` saves, None when it is not offered."""
    from covey.cards.settings_rows import ASSIST_AUTO, ASSIST_NONE
    if option not in {value for value, _ in offered_}:
        return None
    if option == ASSIST_AUTO:
        return butler_settings.AssistChoice()
    if option == ASSIST_NONE:
        return butler_settings.AssistChoice(off=True)
    return butler_settings.AssistChoice(harness=option)


def available(topics, *, state=None) -> tuple:
    """(whether the background calls have a model now, the words when not): for 设置's 能做什么."""
    found = route(topics, TIDY, manual=True, state=state)
    if found.first is not None:
        return True, ""
    if found.why == "none":
        return False, "辅助模型选了不用模型：不做定时整理专项，手动整理会说明原因；分流一律新开一件"
    about = name_of(found.about) if found.about else ""
    reason = records.words(found.detail or found.why) if found.why == "unusable" else records.words(found.why)
    return False, f"辅助模型现在用不了：{about + ' ' if about else ''}{reason}"


def lanes_now(topics, state=None) -> tuple:
    """(lane keys, own, off) of the setting read now: the lane (``setting_lane``) of each Harness a call may go through
    (the named one, or each one 自动 follows, ``followed``); ``own`` the Harnesses it sends to their own default model (none
    named); ``off`` with 不用模型. What 后台活最近一次 tells a row of the setting now from one an earlier setting left
    (``recent``)."""
    state = state_of(topics, state)
    if state is None:
        return set(), set(), False
    apps = getattr(topics, "apps", None) or {}
    settings = settings_of(state)
    choice = settings.assist
    if choice.off:
        return set(), set(), True
    pairs = ([(choice.harness, choice.model)] if choice.harness else
             [(name, model) for name, model, _ in followed(settings, apps, default_of(topics))])
    return ({setting_lane(apps, name, model).key for name, model in pairs}, {name for name, model in pairs if not model},
            False)


def via_of(harness, model, gateway) -> str:
    """Who a row's call went to, in the page's words: the Harness, then the model gateway and the model without its
    prefix (Claude Code · SuperRelay · kimi-k3.1-pro), or the model as kept when its gateway is no longer configured."""
    name = name_of(harness)
    if not name:
        return ""
    found = gateways.named(gateway) if gateway else None
    if found is not None and found.prefix and model.startswith(found.prefix):
        return " · ".join([name, found.display or found.name, model[len(found.prefix):]])
    return " · ".join([name, *([model] if model else [])])


QUIET_OFF = frozenset({"none", "not_enabled"})
GATE_ONLY_CODES = frozenset({"broken", "cooling", "refusal_gate", "unusable", "no_backend", "not_allowed", "not_one_shot"})
_NO_GATE = {"kind": "none", "code": "", "until": 0, "words": ""}


def _live_lane_gate(state, runtime, apps, harness: str, model: str, feature: str, now: float) -> dict:
    """Read-only fast availability check for a current lane via the single ``check`` entry (never spawns probes or
    duplicates ``availability.evaluate``)."""
    if not harness:
        return dict(_NO_GATE)
    why, detail, _lane, _bypass = check(state, runtime, apps, harness, feature, manual=False, data=records.empty(),
                                        now=now, follow=model)
    if not why:
        return dict(_NO_GATE)
    code = (detail or "unusable") if why == "unusable" else why
    return {"kind": "unavailable", "code": code, "until": 0, "words": records.words(code)}


def attention_of(current: bool, ok: bool, code: str, at: int, current_gate: dict, now: float) -> str:
    """Single source of truth for an assist row's UI attention level: ``none``, ``notice``, ``error``, or ``stale``.

    - Previous-setting rows (``current=False``), successes, and quiet-off rows (``none``/``not_enabled``): ``none``.
    - Active lane break / daily refusal gate / current unavailability: ``error``.
    - Active feature cooling or transient jitter (``PASSING``: timeout / rate_limited / server_fault): ``notice``.
    - Earlier gate-only rejections whose gate has already cleared, or aged hard errors older than
      ``records.HARD_ERROR_SECONDS`` with no active gate: ``stale`` (historical failure awaiting re-verification by
      this feature itself, never promoted to ``ok`` by another feature's success)."""
    if not current or ok or code in QUIET_OFF:
        return "none"
    gate_kind = str(current_gate.get("kind") or "none")
    if gate_kind == "broken" and code in records.PASSING:  # 熔断是同通道别的功能硬错触发的，单次超时行本身仍属橙色提示
        return "notice"
    if gate_kind in ("broken", "refusal_gate", "unavailable"):
        return "error"
    if gate_kind == "cooling" or code in records.PASSING:
        return "notice"
    if code in GATE_ONLY_CODES:
        return "stale"
    if at > 0 and now - at <= records.HARD_ERROR_SECONDS:  # ``at`` 四舍五入到秒，最多超前半秒
        return "error"
    return "stale"


def recent(topics, state=None, now=None) -> list:
    """The web page's 后台活最近一次: each feature's latest call with structured ``last_result``, ``current_gate`` and
    ``attention`` (``none`` / ``notice`` / ``error`` / ``stale``), plus legacy flat fields for compatibility.
    SHOWN's rows always, in its order; another feature's (白话精修, 聊天摘要…) after them only when it is current.
    ``current``: the call ran on a lane the setting goes to now (``lanes_now``), or asking no model was kept under one
    (``route``). A row an earlier setting left is kept for history, never carries "现在用不了", and never affects
    current attention."""
    state = state_of(topics, state)
    if state is None:
        return []
    now = time.time() if now is None else now
    apps = getattr(topics, "apps", None) or {}
    runtime = getattr(topics, "runtime", None)
    data = records.read(state)
    keys, own, off = lanes_now(topics, state=state)
    live_gates: dict[tuple[str, str], dict] = {}
    rows = []
    kept = data.get("recent") or {}
    for feature in (*SHOWN, *(name for name, spec in FEATURES.items() if name not in SHOWN and not spec.row)):
        row = kept.get(feature)
        if not isinstance(row, dict):
            continue
        code, harness = str(row.get("code") or ""), str(row.get("harness") or "")
        lane = records.Lane(harness, str(row.get("model") or ""), str(row.get("gateway") or ""))
        if not harness:
            current = off or not keys
        else:
            current = lane.key in keys or (not lane.model and not lane.gateway and harness in own)
        if not current and feature not in SHOWN:
            continue
        ok = bool(row.get("ok"))
        ms = int(row.get("ms") or 0)
        at = int(row.get("at") or 0)
        manual = bool(row.get("manual"))
        via = via_of(harness, lane.model, lane.gateway)
        if current and not ok:
            if harness:
                gate = records.gate_of(data, lane, feature, now, batch=FEATURES[feature].batch)
                if gate["kind"] == "none":
                    cache_key = (harness, lane.model)
                    if cache_key not in live_gates:
                        live_gates[cache_key] = _live_lane_gate(state, runtime, apps, harness, lane.model, feature, now)
                    gate = dict(live_gates[cache_key])
            elif not off and not keys and code not in QUIET_OFF:
                gate = {"kind": "unavailable", "code": "no_backend", "until": 0, "words": records.words("no_backend")}
            else:
                gate = dict(_NO_GATE)
        else:
            gate = dict(_NO_GATE)
        attention = attention_of(current, ok, code, at, gate, now)
        past = records.PAST_WORDS.get(code) if not current or attention == "stale" else None
        row_words = past or (records.words(code) if code else "")
        until = int(gate.get("until") or 0) if gate["kind"] == "broken" else 0
        last_result = {
            "ok": ok,
            "code": code,
            "words": row_words,
            "kind": "ok" if ok else records.kind_of(code),
            "ms": ms,
            "at": at,
            "manual": manual,
            "via": via,
        }
        rows.append({
            "feature": feature,
            "label": FEATURES[feature].label,
            "harness": harness,
            "name": name_of(harness),
            "model": lane.model,
            "gateway": lane.gateway,
            "via": via,
            "ok": ok,
            "code": code,
            "words": row_words,
            "ms": ms,
            "at": at,
            "manual": manual,
            "current": current,
            "until": until,
            "last_result": last_result,
            "current_gate": gate,
            "attention": attention,
        })
    return rows
