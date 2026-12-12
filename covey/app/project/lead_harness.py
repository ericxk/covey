"""What Harness, model and budget a project's lead runs with (docs/projects.md 负责人用哪个 Harness), COVEY_PROJECTS=1.

The lead and the butler have one setting: the web page's 管家和负责人 section of 设置, the butler's own
Harness, model and budget (core/butler_settings.py; app/butler_harness.py current). There is no 专项负责人 setting of its own any more.

A new lead (app/project/projects.py step_lead) takes what the butler's call named for it (topic_start with ``project`` true and a
``harness`` or ``model``, kept in the record's origin as ``lead``) while that can run it, else the butler's (``binding``). A
Harness can run a lead when it is enabled here and takes the Bridge's tools (core/harness.py bridge_tools: the lead's tools,
and the read-only hold app/turns/tool_limits.py puts on its turn).

A lead that is there follows the butler's setting (``follow``, from app/project/project_loop.py at each look of a live project): a
new model or budget is written into its topic.json for its next turn, as the butler's are (app/butler/butler.py keep_topic); a new
Harness waits until the lead has nothing queued, running or asked and then rebinds it as 换配置 does (app/binding.py
switch_topic: a new session, handed the conversation). A lead given its own (换配置 on the 专项卡, app/launch/harness_switch.py, or
on the web page, app/web/web_switch.py, both offering only the menu's models ``can_lead`` allows, and the butler's call naming
one) keeps it while the butler's setting stays what it was then (core/projects.py LEAD_OWN, in its topic.json); the
next change of the setting takes it along again.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import time

from covey.app import butler_harness
from covey.app.binding import (OPEN_FOR_THE_OWNER, active_task, clear_pending_switch, pending_switch_of,
                               save_pending_switch, switch_receipt, switch_topic)
from covey.cards.switch_form import UNCHANGED
from covey.core import projects
from covey.core.harness import backend_capabilities
from covey.core.jobs import JOB_STOP_ACTION_KIND, topic_job_records
from covey.core.locks import LOCK
from covey.core.state import Unreadable, read_for_write, write_json
from covey.core.store import directory_store
from covey.core.text import cut
from covey.core.topics import load_topic, remember_topic_message, topic_file

# Said where a model cannot run a lead: on the 换配置 card, by the web page's switch, to the butler's topic_start.
CANNOT_LEAD = "负责人只能用能接 Bridge 工具的 Harness（和管家能选的一样），它要用这些工具派话题，并在上面守住只读"
OWN = projects.LEAD_OWN  # topic.json of a lead given its own Harness, model and budget (``keeps_own``).
FORCE_SWITCH_WAIT = 3.0  # Seconds force_switch waits outside locks for a stopping lead turn to settle synchronously.
FORCE_SWITCH_POLL = 0.15  # Poll interval while waiting for the stopping lead turn to exit.


def can_lead(entry) -> bool:
    """Whether the menu entry ``entry`` (app/launch_models.py available_models) is a model a lead can run on: its Harness
    takes the Bridge's tools."""
    return bool(entry) and bool(entry.get("bridge_tools"))


def lead_choices(choices) -> dict:
    """``choices`` (the model menu) left with the models a lead can run on (``can_lead``), in their order."""
    return {key: entry for key, entry in choices.items() if can_lead(entry)}


def runs_lead(app) -> bool:
    """Whether the Harness app ``app`` (None: not enabled here) can run a lead: it takes the Bridge's tools on this machine."""
    harness = getattr(app, "harness", None)
    if app is None or harness is None:
        return False
    return bool(backend_capabilities(app.backend, harness.context).bridge_tools)


def refusal(apps, name) -> str:
    """Why the Harness ``name`` cannot run a lead here, '' when it can (``runs_lead``)."""
    app = apps.get(name)
    if app is None:
        return f"本机器人没有启用 {name}"
    if not runs_lead(app):
        return CANNOT_LEAD
    return ""


def wanted_of(value) -> dict:
    """{harness, model, effort} of a choice saved for a lead (the record's origin ``lead``), the texts stripped; {} when it
    names no Harness."""
    if not isinstance(value, dict):
        return {}
    found = {key: value.get(key).strip() if isinstance(value.get(key), str) else "" for key in ("harness", "model", "effort")}
    return found if found["harness"] else {}


def binding(apps, root, call=None, state_dir=None) -> dict:
    """{harness_id, model, effort, source} a new lead runs with: ``call`` (what the butler's call named for it), taken
    while its Harness can run a lead (``runs_lead``); else ``root``'s own, the butler's topic.json (what the butler runs on,
    by the setting both share; ``follow`` brings it along where the setting changed since). ``source`` says which: "call" or
    "butler"."""
    choice = wanted_of(call)
    if choice and runs_lead(apps.get(choice["harness"])):
        harness_id, model, effort, source = choice["harness"], choice["model"], choice["effort"], "call"
    else:
        harness_id = str(root.get("harness_id") or "")
        model, effort, source = str(root.get("model") or ""), str(root.get("effort") or ""), "butler"
    model, effort = butler_harness.resolve_model(apps.get(harness_id), model, effort, state_dir=state_dir)
    return {"harness_id": harness_id, "model": model, "effort": effort, "source": source}


def triple(data) -> tuple:
    """(harness, model, effort) of a topic.json ``data`` (harness_id) or an app/butler_harness.py ``current``-shaped mapping."""
    return (str(data.get("harness_id", data.get("harness")) or ""), str(data.get("model") or ""), str(data.get("effort") or ""))


def keeps_own(data, butler) -> bool:
    """Whether the lead whose topic.json is ``data`` keeps its own Harness, model and budget against the butler's ``butler``:
    it was given them (``OWN``) while the butler's were what they are still."""
    own = data.get(OWN)
    return isinstance(own, dict) and triple(own) == triple(butler)


def stale_questions(state_dir, topic_id) -> bool:
    """Whether the lead ``topic_id`` has a question the owner has not answered (or set aside): a new Harness would void it
    (app/binding.py retire_open_questions), so the switch waits for the answer."""
    return any(record.get("status") in OPEN_FOR_THE_OWNER
               for _, record in directory_store(Path(state_dir) / "questions").query(topic_id=topic_id))


def rewrite(path, change) -> bool:
    """topic.json at ``path`` changed in place under LOCK by ``change(data)`` (False: leave it), read with read_for_write so a
    file that cannot be read now is not written. Whether it was written."""
    with LOCK:
        try:
            fresh = read_for_write(path)
        except Unreadable:
            return False
        if not fresh or not change(fresh):
            return False
        write_json(path, fresh, ensure_ascii=False, indent=2)
    return True


def same_harness(data, butler, failover: bool = False) -> bool:
    """``data`` (a lead's topic.json) given the butler's model and budget while it is on the butler's Harness still; the old
    model's own work mode, if any, goes with it, as does a choice of its own (``OWN``). Whether it applies."""
    if data.get("harness_id") != butler["harness"]:
        return False
    if data.get("model") != butler["model"]:
        data.pop("work_mode", None)
    data.update(model=butler["model"], effort=butler["effort"])
    data.pop(OWN, None)
    if not failover:
        data.pop("failover_active", None)
    return True


def follow(topics, state_dir, record) -> str:
    """The lead of the live project ``record`` brought to the butler's setting (app/butler_harness.py current) unless it keeps its own
    (``keeps_own``): a new model or budget written into its topic.json under LOCK (its next turn takes it, as the butler's
    does), a new Harness through app/binding.py switch_topic (a new session, handed the conversation) once it has nothing
    queued, running or waiting for the owner and its 专项卡 was sent. What it did: "" nothing, "model", "harness", or "wait"
    (a new Harness that waits). Never raises past a ValueError of the switch (busy: "wait")."""
    state, lead, chat = Path(state_dir), str(record.get("lead_topic_id") or ""), str(record.get("chat_id") or "")
    if not lead or not chat:
        return ""
    path = topic_file(state, lead)
    try:
        data = read_for_write(path)  # Read for a write: one that cannot be read now changes nothing.
    except Unreadable:
        return ""
    if not data.get("harness_id") or not isinstance(data.get("project"), dict):
        return ""  # Not bound yet (app/project/projects.py step_lead writes it).
    if pending_switch_of(state, lead) is not None:
        return "wait"  # Explicit owner switch pending; never overwrite it with butler follow.
    primary = butler_harness.configured(state, topics.apps)
    eff = butler_harness.effective(state, topics.apps)
    butler = {"harness": eff["harness"], "model": eff["model"], "effort": eff["effort"]} if eff else {}
    in_failover = bool(eff.get("backup"))
    if (not butler or not runs_lead(topics.apps.get(butler["harness"]))
            or keeps_own(data, primary or butler)
            or (in_failover and isinstance(data.get(OWN), dict))):
        return ""
    if triple(data) == triple(butler):
        if OWN in data:  # Given its own once, and the butler's caught up with it since: it follows from now on.
            rewrite(path, lambda fresh: fresh.pop(OWN, None) or True)
        return ""
    if data["harness_id"] == butler["harness"]:
        if not rewrite(path, lambda fresh: same_harness(fresh, butler, failover=in_failover)):
            return ""
        topics.runtime.log(f"project lead follows butler project={str(record.get('id'))[:8]} model={butler['model'] or '-'}")
        return "model"
    if stale_questions(state, lead):
        return "wait"
    found = target(topics, state, lead, chat)
    if found is None:
        return "wait"
    _, context, topic, _ = found
    form = {"harness_id": topic.get("harness_id"), "binding_revision": topic.get("binding_revision", 1), "job_id": None}
    try:
        switch_topic(topics, context, chat, form, butler["harness"], butler["model"], butler["effort"], following=True)
    except ValueError as exc:  # Busy, or changed meanwhile: a later look tries again.
        topics.runtime.log(f"project lead follow waits project={str(record.get('id'))[:8]}: {exc}"[:300])
        return "wait"
    topics.runtime.log(f"project lead follows butler project={str(record.get('id'))[:8]} harness={butler['harness']}")
    return "harness"


def target(topics, state_dir, topic_id, chat, project=None):
    """(app, context, topic.json, project record) of a project's lead ``topic_id`` in ``chat``, for a 换配置 of it (the 专项卡's,
    app/launch/harness_switch.py, or the web page's, app/web/web_switch.py): the context that of the 专项卡's message, which routes to the
    lead (a reply to it is the lead's, quoting it at the chat's top level). ``project``: the project's id the click named
    (None: the one ``topic_id`` leads). None when it is not a lead of this chat (or projects are off), that project's card
    was never sent, or its topic.json or its Harness's app is missing."""
    state = Path(state_dir)
    record = projects.lead_record(state, str(topic_id or ""), chat or None)
    if not record or (project is not None and record.get("id") != project) or record.get("chat_id") != chat:
        return None
    message = projects.card_message(record)
    if not message:
        return None
    try:
        topic = load_topic(state, topic_id)
    except (OSError, ValueError):
        return None
    app = topics.apps.get(topic.get("harness_id"))
    if app is None:
        return None
    context = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": message})
    return (app, context, topic, record) if context.topic_id == topic_id else None


def named(record) -> dict:
    """{project_id, name} of the project ``record`` as a 换配置 record keeps it (app/launch/harness_switch.py ``lead``): its words
    name the project."""
    return {"project_id": str(record.get("id") or ""), "name": cut(str(record.get("name") or ""), 30)}


@dataclass(frozen=True)
class SwitchPlan:
    """Validated target binding for a lead force-switch request."""
    harness: str
    model: str
    effort: str
    work_mode: str = ""
    key: str = ""
    budget: str = ""
    label: str = ""


def put_off(env, app, ctx, chat) -> int:
    """What would wake the topic of ``ctx`` later, taken back when stopped: automatic retries, policy fallback retries,
    and 到点回来看; how many were cancelled. Never raises."""
    from covey.app.panels import revisits
    from covey.app.turns import auto_retry, policy_retry

    topic, log = ctx.topic_id, getattr(getattr(env, "runtime", None), "log", None)
    count = 0
    try:
        apps = getattr(getattr(env, "topics", None), "apps", None) or {}
        jobs = topic_job_records(Path(ctx.state_dir), topic, chat_id=chat)
    except Exception as exc:  # noqa: BLE001 - the stop itself is done; the retry's own checks stay
        jobs = []
        if log is not None:
            log(f"stop of topic={topic[-8:]}: retries not read: {type(exc).__name__}")
    for job in jobs:
        owner_app = apps.get(job.get("backend")) or app
        if auto_retry.pending(job):
            try:
                count += bool(auto_retry.cancel(owner_app, ctx, job, "stopped"))
            except Exception as exc:  # noqa: BLE001 - one retry's card never keeps the others or the revisit
                if log is not None:
                    log(f"stop of topic={topic[-8:]}: retry of job #{job.get('job_id')} not taken back: {type(exc).__name__}")
        if policy_retry.pending(job):
            try:
                count += bool(policy_retry.cancel(owner_app, ctx, job, "owner"))
            except Exception as exc:  # noqa: BLE001 - one retry's card never keeps the others or the revisit
                if log is not None:
                    log(f"stop of topic={topic[-8:]}: policy retry of job #{job.get('job_id')} not taken back: {type(exc).__name__}")
    return count + bool(revisits.drop(ctx.state_dir, topic, "the topic was stopped", log))  # Never raises.


def stop_lead_jobs(env, app, ctx, chat: str, op_id: str, by: str) -> None:
    """Cancel every queued turn and request stop on running turns of a lead topic, outside record locks."""
    from covey.app import runner_ipc

    state = Path(ctx.state_dir)
    put_off(env, app, ctx, chat)
    topic_jobs = list(env.runtime.jobs.topic_jobs(ctx.topic_id, chat))
    queued = [job for job in topic_jobs if not job.execution_started and not getattr(job, "cancelled_before_start", False)]
    running = [job for job in topic_jobs if job.execution_started and not getattr(job, "cancelled_before_start", False)]
    owner_id = env.runtime.access.owner_id()
    for phase, jobs, queued_only in (("queued", queued, True), ("running", running, False)):
        for job in jobs:
            message = f"force-switch-{phase}-{op_id or 'lead'}-{job.job_id}"
            remember_topic_message(state, ctx.topic_id, chat, message)
            stop_ctx = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": message})
            action = {"kind": JOB_STOP_ACTION_KIND, "job_id": str(job.job_id), "message_id": job.message_id, "by": by}
            click = {"chat_id": chat, "message_id": message, "event_id": f"force-switch-{op_id}-{job.job_id}",
                     "operator_id": owner_id, "action_value": action}
            if not queued_only and runner_ipc.forward_card_action(env.runtime, stop_ctx, click, action):
                continue
            app.controls.cancel_reply_job_from_card(stop_ctx, action, chat, message, quiet=True, queued_only=queued_only)


def force_switch(env, app, ctx, chat: str, plan: SwitchPlan, op_id: str = "", by: str = "web") -> tuple:
    """Stop any running/queued turns of a project lead and switch it to ``plan``.

    Persists ``pending_switch`` first so ProjectLoop cannot re-wake the lead while the old runner exits, cancels all
    queued turns and stops the running turn outside locks, then briefly waits for exit. Returns ``("switched", pair)``
    if completed inline or ``("pending", None)`` when deferred to ``after_job`` / ``ProjectLoop.tick``.
    """
    if not runs_lead(env.topics.apps.get(plan.harness)):
        raise ValueError(CANNOT_LEAD)
    state = Path(ctx.state_dir)
    save_pending_switch(ctx, {
        "harness_id": plan.harness,
        "model": plan.model,
        "effort": plan.effort,
        "work_mode": plan.work_mode,
        "key": plan.key,
        "budget": plan.budget,
        "label": plan.label or f"{plan.harness} · {plan.model or '默认模型'}",
        "force": True,
        "at": time.time(),
        "op_id": str(op_id or ""),
        "chat_id": str(chat or ""),
        "by": str(by or "web"),
    })
    stop_lead_jobs(env, app, ctx, chat, str(op_id or ""), str(by or "web"))
    deadline = time.monotonic() + FORCE_SWITCH_WAIT
    while active_task(env.topics, state, ctx.topic_id) and time.monotonic() < deadline:
        time.sleep(FORCE_SWITCH_POLL)
    if not active_task(env.topics, state, ctx.topic_id):
        switched = consume_pending(env, state, ctx.topic_id, chat, notify=False)
        if switched is not None:
            return "switched", switched
    return "pending", None


def consume_pending(env, state_dir, topic_id: str, chat: str = "", *, notify: bool = True):
    """Apply a lead's ``pending_switch`` once its topic has no active task; returns ``(outgoing, incoming)`` or None."""
    state = Path(state_dir)
    pending = pending_switch_of(state, topic_id)
    if pending is None or active_task(env.topics, state, topic_id):
        return None
    chat_id = str(chat or pending.get("chat_id") or "")
    found = target(env.topics, state, topic_id, chat_id)
    if found is None:
        return None
    app, ctx, topic, record = found
    harness = str(pending.get("harness_id") or "")
    model = str(pending.get("model") or "")
    effort = str(pending.get("effort") or "")
    work_mode = str(pending.get("work_mode") or "")
    if not runs_lead(env.topics.apps.get(harness)):
        clear_pending_switch(ctx)
        env.runtime.log(f"pending switch dropped topic={topic_id[:12]}: {harness} cannot lead")
        return None
    form = {"harness_id": topic.get("harness_id"), "binding_revision": topic.get("binding_revision", 1), "job_id": None}
    try:
        switched = switch_topic(env.topics, ctx, chat_id, form, harness, model, effort, work_mode)
    except ValueError as exc:
        if str(exc) == UNCHANGED:
            clear_pending_switch(ctx)
        else:
            env.runtime.log(f"pending switch waits topic={topic_id[:12]}: {cut(str(exc), 160)}")
        return None
    if pending.get("key"):
        try:
            from covey.app.launch import model_usage
            model_usage.record(state, chat_id, str(pending["key"]), str(pending.get("budget") or ""), work_mode,
                               "switch", form="force-" + str(pending.get("op_id") or int(time.time())))
        except OSError as exc:
            env.runtime.log(f"model usage save failed on pending switch: {type(exc).__name__}")
    sync = getattr(env, "web_sync", None)
    if sync is not None and callable(getattr(sync, "task_ended", None)):
        try:
            sync.task_ended(topic_id)
        except Exception as exc:  # noqa: BLE001 - best-effort UI refresh
            env.runtime.log(f"pending switch web sync failed: {type(exc).__name__}")
    if notify:
        try:
            now_app = env.topics.apps.get(harness) or app
            note = f"专项「{named(record)['name'] or '专项'}」" + switch_receipt(env.topics.apps, *switched, lead=True)
            now_app.messenger.reply(ctx, chat_id, note, now_app.key("switch-pending", str(pending.get("op_id") or topic_id)),
                                    voice=now_app.voice)
        except Exception as exc:  # noqa: BLE001 - switch already applied
            env.runtime.log(f"pending switch notice failed: {type(exc).__name__}")
    return switched
