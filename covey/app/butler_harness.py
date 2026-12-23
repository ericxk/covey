"""Which Harness the butler runs on (docs/butler.md 管家用哪个 Harness), and with it a project's lead (app/project/projects.py
step_lead, app/project/project_loop.py): the one the settings name (core/butler_settings.py Settings.harness) when they name one;
else the first of the roster's butler order (core/roster.py BUTLER_ORDER: Claude Code, Codex, Antigravity, then the others)
that is enabled here and takes the Bridge's tools (core/gates.py BUTLER). A Harness the settings name that is not enabled
or cannot take the tools is not replaced: the owner chose it, and the start says so (app/butler/butler.py harness_note).

``drawn`` is the settings as the cards draw them: an empty ``harness`` shows the one the butler runs on now. It is never
saved, so a deployment that names none follows what is enabled (Claude Code installed later takes over again).

A model and budget saved with no Harness named are the Harness's they were picked for (``model_harness``: the settings
save the first of the order as '' and name it there, and a model picked for another Harness saves that Harness with it,
app/web/web_rules.py ``changes``); a file from before ``model_harness`` says nothing, and its model is the first of the
order's (core/butler.py HARNESS), as it always was. On another Harness the butler runs on its own default model instead
(``model_of``)."""
from __future__ import annotations

import contextlib
import dataclasses
from pathlib import Path

from covey.core import butler as contract
from covey.core import butler_settings, butler_tracks, devices, gates, model_route, scheduler_failover, worker_failover
from covey.core.harness import backend_capabilities, backend_capability_contexts, context_for_model
from covey.core.jobs import topic_job_records
from covey.core.locks import LOCK, shared_file_lock
from covey.core.roster import BUTLER_ORDER
from covey.core.session_state import capture_session_state, compare_and_set_session
from covey.core.state import Unreadable, read_for_write, write_json
from covey.core.statuses import OPEN_QUESTIONS
from covey.core.store import directory_store
from covey.core.topics import topic_file
from covey.core.workspaces import load_config


def takes_tools(app, model: str = "", state_dir=None) -> bool:
    """Whether ``app`` (at ``model`` when named) can run the butler or a project lead: it takes Bridge tools on this
    machine."""
    harness = getattr(app, "harness", None)
    if app is None or harness is None:
        return False
    ctx = context_for_model(harness.context, model, state_dir=state_dir)
    return gates.allows(backend_capabilities(app.backend, ctx), gates.BUTLER, ctx)


def has_tool_capable_model(app, state_dir=None) -> bool:
    """Whether ``app`` has at least one model/agent context capable of taking Bridge tools."""
    harness = getattr(app, "harness", None)
    if app is None or harness is None:
        return False
    return any(
        gates.allows(backend_capabilities(app.backend, candidate), gates.BUTLER, candidate)
        for candidate in backend_capability_contexts(app.backend, harness.context, state_dir=state_dir)
    )


def filtered_options(apps, ctx, role: str) -> list[dict]:
    """Collect structured filter reasons from enabled Harness backends for ``role`` (``bridge_tools`` or ``ask_once``)."""
    rows: list[dict] = []
    for app in (apps or {}).values():
        fn = getattr(getattr(app, "backend", None), "filtered_options", None)
        if callable(fn):
            rows.extend(fn(ctx, role) or ())
    return rows


def preferred() -> str:
    """The first of the roster's butler order (core/roster.py BUTLER_ORDER): the one the settings save as ''."""
    return contract.HARNESS


def default_name(apps, state_dir=None) -> str:
    """The Harness the butler runs on when its settings name none: the first of the roster's butler order
    (core/roster.py BUTLER_ORDER: Claude Code, Codex, Antigravity, then the roster's others; then any other enabled one)
    that can; the first of that order when none can (the start says it is missing)."""
    order = [*BUTLER_ORDER, *(name for name in apps if name not in BUTLER_ORDER)]
    return next((name for name in order if has_tool_capable_model(apps.get(name), state_dir=state_dir)), contract.HARNESS)


def name_of(settings, apps, state_dir=None) -> str:
    """The butler's Harness under ``settings`` (core/butler_settings.py Settings): theirs, or ``default_name``."""
    return settings.harness or default_name(apps, state_dir=state_dir)


def chosen(state_dir, apps) -> tuple:
    """(name, app) of the Harness the butler runs on now (including active scheduler failover): the app None when that
    Harness (or its selected model) is not enabled here or cannot take the Bridge's tools."""
    eff = effective(state_dir, apps)
    if eff:
        return eff["harness"], apps.get(eff["harness"])
    settings = butler_settings.load(state_dir)
    name = name_of(settings, apps, state_dir=state_dir)
    app = apps.get(name)
    model, _ = model_of(settings, name, app=app, state_dir=state_dir)
    ok = takes_tools(app, model=model, state_dir=state_dir) if model else has_tool_capable_model(app, state_dir=state_dir)
    return name, (app if ok else None)


def _saved_model_of(settings, name) -> tuple:
    """Raw (model, budget) saved in settings for Harness ``name`` (empty on any other Harness)."""
    owner = settings.harness or getattr(settings, "model_harness", "") or contract.HARNESS
    if name != owner:
        return "", ""
    return settings.model, settings.effort


def resolve_model(app, model, effort, state_dir=None) -> tuple:
    """Resolve omitted (model, effort) through ``app.backend.resolve_default_settings`` when provided."""
    model = str(model or "")
    effort = str(effort or "")
    if app is None or (model not in ("", "default") and effort not in ("", "default")):
        return model, effort
    resolver = getattr(getattr(app, "backend", None), "resolve_default_settings", None)
    if not callable(resolver):
        return model, effort
    ctx = getattr(getattr(app, "harness", None), "context", None)
    if state_dir is not None and ctx is not None and dataclasses.is_dataclass(ctx):
        ctx = dataclasses.replace(ctx, state_dir=Path(state_dir))
    return resolver(ctx, model, effort)


def model_of(settings, name, app=None, state_dir=None) -> tuple:
    """(model, budget) the butler runs with on the Harness ``name``: the settings', but on a Harness other than the one
    they were picked for (``harness``, else ``model_harness``, else the first of the butler order: a file from before
    ``model_harness``), its own default; when ``app`` is given and its backend declares explicit default resolution
    (Claude Code), omitted model/budget resolve to the configured main model and matching effort."""
    model, effort = _saved_model_of(settings, name)
    return resolve_model(app, model, effort, state_dir=state_dir)


def configured(state_dir, apps, settings=None) -> dict:
    """Primary {harness, model, effort} configured in main-thread.json (ignoring any active failover). ``settings``: that file
    as the caller has read it already, here and in the functions below: one look at the backups reads it once."""
    settings = settings or butler_settings.load(state_dir)
    name = name_of(settings, apps, state_dir=state_dir)
    app = apps.get(name)
    if app is None:
        return {}
    model, effort = model_of(settings, name, app=app, state_dir=state_dir)
    if model:
        if not takes_tools(app, model=model, state_dir=state_dir):
            return {}
        return {"harness": name, "model": model, "effort": effort}
    if takes_tools(app, state_dir=state_dir):
        return {"harness": name, "model": model, "effort": effort}
    if not has_tool_capable_model(app, state_dir=state_dir):
        return {}
    catalog_fn = getattr(getattr(app, "backend", None), "model_catalog", None)
    if callable(catalog_fn):
        ctx = context_for_model(app.harness.context, state_dir=state_dir)
        for candidate_model in (catalog_fn(ctx) or {}):
            if takes_tools(app, model=candidate_model, state_dir=state_dir):
                return {"harness": name, "model": candidate_model, "effort": effort}
    return {}


def backup_configured(state_dir, apps) -> dict:
    """Optional backup {harness, model, effort} configured in main-thread.json ({} when disabled or unusable)."""
    settings = butler_settings.load(state_dir)
    fb = settings.fallback
    if not fb.harness:
        return {}
    app = apps.get(fb.harness)
    model, effort = resolve_model(app, fb.model, fb.effort, state_dir=state_dir)
    if not takes_tools(app, model=model, state_dir=state_dir):
        return {}
    return {"harness": fb.harness, "model": model, "effort": effort}


# Why a saved backup route is no backup of the butler's and the leads' (``judged`` ``why``), in the owner's words.
OFF, GONE, NO_TOOLS, SAME_POOL = "harness_off", "model_gone", "no_bridge_tools", "same_pool"
ROUTE_WHY = {OFF: "所在的 Harness 没启用", GONE: "模型已失效（网关没装好或供应商已下线）",
             NO_TOOLS: "接不了 Bridge 工具，只能给普通话题用", SAME_POOL: "和主模型用同一份额度，会一起停"}


def judged(state_dir, apps, routes, primary=None) -> list[dict]:
    """``routes`` (core/butler_settings.py WorkerRoute) as backups of the butler and the leads: {harness, model, effort, why},
    ``why`` '' when it can take their turns, else OFF (its Harness is not enabled here), GONE (no route takes its model any
    more: its gateway is not installed, or its provider was retired), NO_TOOLS (it cannot take the Bridge's tools,
    ``takes_tools``: an ordinary topic may still move to it) or SAME_POOL (with ``primary`` given: one limit with the
    primary's route, so it is out when that one is). The one place a saved backup is judged for these roles."""
    main_pool = scheduler_failover.pool_identity(state_dir, primary["harness"], primary["model"])["key"] if primary else ""
    found = []
    for route in routes:
        app = (apps or {}).get(route.harness)
        model, effort = resolve_model(app, route.model, route.effort, state_dir=state_dir)
        if app is None:
            why = OFF
        elif model_route.resolve_route(route.harness, model, state_dir=state_dir, kept=True).unavailable:
            why = GONE
        elif not takes_tools(app, model=model, state_dir=state_dir):
            why = NO_TOOLS
        elif main_pool and scheduler_failover.pool_identity(state_dir, route.harness, model)["key"] == main_pool:
            why = SAME_POOL
        else:
            why = ""
        found.append({"harness": route.harness, "model": model, "effort": effort, "why": why})
    return found


def backup_routes(state_dir, apps, primary=None, settings=None) -> list[dict]:
    """The backup routes set for the butler and the project leads, in priority order, each ``judged``: the 备用池's ``chain``
    while it is on, else the single ``fallback`` of a configuration from before it."""
    settings = settings or butler_settings.load(state_dir)
    pool, single = settings.worker_failover, settings.fallback
    routes = pool.chain if pool.enabled and pool.chain else (single,) if single.harness else ()
    return judged(state_dir, apps, routes, primary)


def backup_candidates(state_dir, apps, settings=None) -> list[dict]:
    """The backup {harness, model, effort} choices a butler's or a lead's turn may move to, in priority order: the saved
    routes (``backup_routes``) that can take it. One on the primary's own pool stays:
    a chain that lists the primary goes back to it so (app/turns/scheduler_failover.py)."""
    return [{key: route[key] for key in ("harness", "model", "effort")}
            for route in backup_routes(state_dir, apps, settings=settings) if not route["why"]]


def backup_report(state_dir, apps, settings=None) -> dict:
    """What the butler and the leads can fall back on now: ``ready`` (how many routes can take over), ``issue`` and ``words``.
    ``issue``: '' (one can take over, or no backup was asked for), "empty" (自动备用 is on with no route) or "none_ready" (none
    of the routes can: the primary's limit would stop them all)."""
    settings = settings or butler_settings.load(state_dir)
    routes = backup_routes(state_dir, apps, configured(state_dir, apps, settings), settings)
    ready = sum(not route["why"] for route in routes)
    if ready:
        return {"ready": ready, "issue": "", "words": f"管家和负责人有 {ready} 个可用备用"}
    if routes:
        return {"ready": 0, "issue": "none_ready", "words": "主模型受限时，管家和负责人没有备用能接手：" + "；".join(
            f"{worker_failover.route_words(route['harness'], route['model'])} {ROUTE_WHY[route['why']]}" for route in routes)}
    if settings.worker_failover.enabled:
        return {"ready": 0, "issue": "empty", "words": "自动备用开着，但管家和负责人一个备用模型都没有，主模型受限时会停下"}
    return {"ready": 0, "issue": "", "words": ""}


def active_failover(state_dir, apps, primary, settings=None) -> dict | None:
    """The scheduler's move to a backup that is on now (core/scheduler_failover.py ``active``), None when none is. The
    backups are judged only while one is on record: every settings page, topic list and turn start asks this."""
    moved = scheduler_failover.active(state_dir, primary) if primary else None
    return moved if moved is not None and moved["backup"] in backup_candidates(state_dir, apps, settings) else None


def effective(state_dir, apps) -> dict:
    """Effective scheduler {harness, model, effort, backup} for the butler and following leads.

    Returns the active backup choice when scheduler failover is active and its Harness takes Bridge tools; otherwise
    returns the configured primary choice.
    """
    settings = butler_settings.load(state_dir)
    primary = configured(state_dir, apps, settings)
    if not primary:
        return {}
    failover = active_failover(state_dir, apps, primary, settings)
    if failover is not None:
        # One of ``backup_candidates``, resolved and able to take the tools.
        return {**{key: failover["backup"][key] for key in ("harness", "model", "effort")}, "backup": True}
    return {**primary, "backup": False}


def current(state_dir, apps) -> dict:
    """{harness, model, effort} the butler runs on now (respecting active scheduler failover), the one setting a
    project's lead runs on too (app/project/lead_harness.py follow). {} when no enabled Harness can run it."""
    eff = effective(state_dir, apps)
    if not eff:
        return {}
    return {"harness": eff["harness"], "model": eff["model"], "effort": eff["effort"]}


def drawn(settings, apps):
    """``settings`` with an empty ``harness`` as the one the butler runs on now (``default_name``), and its model as that
    Harness runs it (``_saved_model_of``): what the web page's 设置 draws and computes a model choice with. Never saved:
    a change saves the fields it changed alone (and the Harness with a model, app/web/web_rules.py ``changes``)."""
    if settings.harness:
        return settings
    name = default_name(apps)
    model, effort = _saved_model_of(settings, name)
    return dataclasses.replace(settings, harness=name, model=model, effort=effort)


def workspace_of(state_dir, default_workdir, settings) -> tuple:
    """(name, directory) of where a butler (or a lead) that has not run yet starts: the workspace an older release's
    settings saved, while it is listed still; else the home, the service's ``--workdir`` (``default_workdir``,
    docs/configuration.md 主目录与常用路径), under the name the workspace list gives that directory (its own name when the
    list has none). One that runs already keeps its directory (app/butler/butler.py keep_topic)."""
    config = load_config(state_dir, default_workdir)
    if settings.workspace in config["workspaces"] and not devices.is_device_value(config["workspaces"][settings.workspace]):
        return settings.workspace, str(Path(config["workspaces"][settings.workspace]).expanduser().resolve())
    home = Path(default_workdir).expanduser().resolve()
    name = next((space for space, where in config["workspaces"].items()
                 if not devices.is_device_value(where) and Path(where).expanduser().resolve() == home), home.name)
    return name, str(home)


def unwritten_topic(state_dir, apps) -> dict:
    """What the butler's topic.json says before its first message writes it (app/butler/butler.py keep_topic): the Harness it runs
    on (``chosen``), the settings' model and budget, and their workspace. What a project's lead starts from where the
    butler has not run yet (app/project/projects.py step_lead). {} when no enabled Harness can run it."""
    eff = effective(state_dir, apps)
    if not eff:
        return {}
    name, app = eff["harness"], apps.get(eff["harness"])
    if app is None:
        return {}
    settings = butler_settings.load(state_dir)
    space, workdir = workspace_of(state_dir, app.harness.context.default_workdir, settings)
    return {"harness_id": name, "model": eff["model"], "effort": eff["effort"], "workspace_name": space, "workdir": workdir}


def waits(state, topic_id, chat_id) -> bool:
    """Whether the butler's topic ``topic_id`` waits for the owner's answer: a job of it waiting_user, or a question of it open.
    Two index queries."""
    if topic_job_records(state, topic_id, readonly=True, chat_id=chat_id, status="waiting_user"):
        return True
    return any(True for _ in directory_store(Path(state) / "questions").query(chat_id=chat_id, topic_id=topic_id,
                                                                             status=OPEN_QUESTIONS, readonly=True))


def sync_topic_binding(state_dir, apps, chat_id: str, *, runtime=None) -> bool:
    """Sync the butler's topic.json (and idle parallel tracks on disk) to ``effective`` right after a settings change.

    Same-Harness model/effort updates apply immediately for the next turn without disturbing a running turn; a Harness
    change rebinds idle topics immediately (incrementing ``binding_revision`` and clearing the new Harness's session
    pointer) while leaving a busy topic for ``Butler.keep_topic`` once idle. A topic waiting for the owner's answer (``waits``)
    is busy too: no task runs it then, but its answer goes on with the turn that asked, on the Harness and model it asked
    with. Returns whether the root topic changed.
    """
    if not chat_id:
        return False
    eff = effective(state_dir, apps)
    if not eff:
        return False
    state = Path(state_dir)
    target_harness, target_model, target_effort = eff["harness"], eff["model"], eff["effort"]
    failover_flag = bool(eff.get("backup"))
    target_app = (apps or {}).get(target_harness)
    jobs = getattr(runtime, "jobs", None)
    session_lock = getattr(runtime, "session_lock", None)
    root_id = contract.butler_topic_id(chat_id)
    root_changed = False
    for tid in butler_tracks.family_ids(chat_id):
        path = topic_file(state, tid)
        try:
            saved = read_for_write(path)
        except Unreadable:
            continue
        if not saved or not saved.get("chat_id"):
            continue
        busy = (bool(jobs is not None and callable(getattr(jobs, "in_topic", None)) and jobs.in_topic(tid))
                or waits(state, tid, chat_id))
        moved = str(saved.get("harness_id") or "") != target_harness
        failover_changed = bool(saved.get("failover_active")) != failover_flag
        if (moved or failover_changed) and busy:
            continue
        if (not moved and not failover_changed
                and str(saved.get("model") or "") == target_model
                and str(saved.get("effort") or "") == target_effort):
            continue
        with shared_file_lock(path), LOCK:
            try:
                fresh = read_for_write(path)
            except Unreadable:
                continue
            if not fresh or not fresh.get("chat_id"):
                continue
            busy = (bool(jobs is not None and callable(getattr(jobs, "in_topic", None)) and jobs.in_topic(tid))
                    or waits(state, tid, chat_id))
            moved = str(fresh.get("harness_id") or "") != target_harness
            failover_changed = bool(fresh.get("failover_active")) != failover_flag
            if (moved or failover_changed) and busy:
                continue
            model_changed = str(fresh.get("model") or "") != target_model
            updated = dict(fresh)
            updated["model"] = target_model
            updated["effort"] = target_effort
            if failover_flag:
                updated["failover_active"] = True
            else:
                updated.pop("failover_active", None)
            if moved:
                updated["harness_id"] = target_harness
                updated["binding_revision"] = int(updated.get("binding_revision", 1)) + 1
            if (moved or (failover_changed and model_changed)) and target_app is not None:
                pointer = path.parent / target_app.spec.session_filename
                with session_lock if session_lock is not None else contextlib.nullcontext():
                    revision, session = capture_session_state(pointer, target_app.spec.session_pattern)
                    if session:
                        compare_and_set_session(pointer, target_app.spec.session_pattern, revision, session, None)
            if updated != fresh:
                write_json(path, updated, ensure_ascii=False, indent=2)
                if tid == root_id:
                    root_changed = True
    return root_changed
