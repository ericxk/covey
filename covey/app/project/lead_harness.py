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
one) keeps it whatever the butler's setting does after (core/model_config_scope.py, the project layer over the global one)
until the owner sets it to follow again (the page's 恢复跟随).

The owner's switch of a lead that has a turn queued or running is app/binding_switch.py's, as an ordinary topic's is.
"""
from __future__ import annotations

from pathlib import Path

from covey.app import butler_harness
from covey.app.binding import pending_in, switch_topic
from covey.app.binding_switch import CANNOT_LEAD, rewrite, runs_lead, stale_questions
from covey.core import file_cache, menu_choice, model_config_scope, worker_failover
from covey.core.butler import ROLE_LEAD
from covey.core.text import cut
from covey.core.topics import topic_file


def can_lead(entry) -> bool:
    """Whether the menu entry ``entry`` (app/launch_models.py available_models) is a model a lead can run on: its Harness
    takes the Bridge's tools."""
    return bool(entry) and bool(entry.get("bridge_tools"))


def lead_choices(choices) -> dict:
    """``choices`` (the model menu) left with the models a lead can run on (``can_lead``), in their order."""
    return menu_choice.bridge_tool_choices(choices)


def refusal(apps, name, model: str = "", state_dir=None) -> str:
    """Why ``(name, model)`` cannot run a lead here, '' when it can (``runs_lead``)."""
    app = apps.get(name)
    if app is None:
        return f"本机器人没有启用 {name}"
    if not runs_lead(app, model=model, state_dir=state_dir):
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
    if choice and runs_lead(apps.get(choice["harness"]), model=choice["model"], state_dir=state_dir):
        harness_id, model, effort, source = choice["harness"], choice["model"], choice["effort"], "call"
    else:
        harness_id = str(root.get("harness_id") or "")
        model, effort, source = str(root.get("model") or ""), str(root.get("effort") or ""), "butler"
    model, effort = butler_harness.resolve_model(apps.get(harness_id), model, effort, state_dir=state_dir)
    return {"harness_id": harness_id, "model": model, "effort": effort, "source": source}


def same_harness(data, butler, failover: bool = False) -> bool:
    """``data`` (a lead's topic.json) given the butler's model and budget while it is on the butler's Harness still; a lead
    runs with no work mode of its own (core/butler.py Traits ``supports_work_mode``), and one it was left with goes, as does
    a move to the 备用池's model it made while it had its own (core/worker_failover.py FIELD: its 切回原模型 would take that
    one back). ``failover``: the butler's setting it takes is the 备用调度模型's (app/butler_harness.py effective ``backup``),
    which it then says it is on (``failover_active``: the page's bar, and app/turns/scheduler_failover.py
    rebind_failover_topics takes it back with the butler); else it is on none. Whether it applies."""
    if data.get("harness_id") != butler["harness"]:
        return False
    data.update(model=butler["model"], effort=butler["effort"])
    data.pop("work_mode", None)
    data.pop(worker_failover.FIELD, None)
    if failover:
        data["failover_active"] = True
    else:
        data.pop("failover_active", None)
    return True


def follow(topics, state_dir, record) -> str:
    """The lead of the live project ``record`` brought to the butler's setting (app/butler_harness.py current) unless it was
    set on its own (core/model_config_scope.py ``explicit``): a new model or budget written into its topic.json under LOCK
    (its next turn takes it, as the butler's does), a new Harness through app/binding.py switch_topic (a new session, handed
    the conversation) once it has nothing queued, running or waiting for the owner and its 专项卡 was sent. What it did: ""
    nothing, "model", "harness", or "wait" (a new Harness that waits). Never raises past a ValueError of the switch (busy:
    "wait")."""
    state, lead, chat = Path(state_dir), str(record.get("lead_topic_id") or ""), str(record.get("chat_id") or "")
    if not lead or not chat:
        return ""
    path = topic_file(state, lead)
    # Looked at every project loop tick: the disk's topic.json, not the page's copy, but taken again only when its stamp moved
    # (core/file_cache.py), a stat rather than an open on the network disk. Every write below reads it again under LOCK
    # (``rewrite``), and one that cannot be read now ({}) changes nothing.
    with file_cache.bypass():
        data = file_cache.read_object_cached(path)
    if not data.get("harness_id") or not isinstance(data.get("project"), dict):
        return ""  # Not bound yet (app/project/projects.py step_lead writes it).
    if pending_in(data) is not None:
        return "wait"  # Explicit owner switch pending; never overwrite it with butler follow.
    primary = butler_harness.configured(state, topics.apps)
    eff = butler_harness.effective(state, topics.apps)
    butler = {"harness": eff["harness"], "model": eff["model"], "effort": eff["effort"]} if eff else {}
    in_failover = bool(eff.get("backup"))
    if not butler or not runs_lead(topics.apps.get(butler["harness"]), model=butler["model"], state_dir=state):
        return ""
    legacy = model_config_scope.LEGACY in data and model_config_scope.OVERRIDE not in data
    if legacy and not primary:
        return ""  # The setting an older release's mark is judged against cannot be read now (not the backup it runs on).
    if model_config_scope.explicit(data, primary):
        if legacy:  # Set on its own before the marks of model_config_scope: kept so from now on.
            def migrate(fresh) -> bool:
                if model_config_scope.LEGACY not in fresh or model_config_scope.OVERRIDE in fresh:
                    return False
                model_config_scope.mark(fresh, by="legacy")
                return True
            rewrite(path, migrate)
        return ""
    if legacy:  # The butler's setting moved since that one: it follows from now on.
        def let_go(fresh) -> bool:
            # Read again under the lock: the owner's own choice since (``mark``, which drops this key) stays.
            if model_config_scope.LEGACY not in fresh or model_config_scope.OVERRIDE in fresh:
                return False
            fresh.pop(model_config_scope.LEGACY)
            return True
        if not rewrite(path, let_go):
            return ""  # Given its own meanwhile, or unreadable now: the next look sees which.
        data = {key: value for key, value in data.items() if key != model_config_scope.LEGACY}
    if model_config_scope.triple(data) == model_config_scope.triple(butler) and not data.get("work_mode"):
        if in_failover and data.get("failover_active") is not True:
            # On the backup's model already (moved before the flag was kept, or by hand): marked as on it, so the page shows
            # its bar and the butler's return to its own model takes it back too.
            def mark(fresh) -> bool:
                if model_config_scope.explicit(fresh) or fresh.get("failover_active") is True:
                    return False
                fresh["failover_active"] = True
                return True
            rewrite(path, mark)
        return ""
    if data["harness_id"] == butler["harness"]:
        def follows(fresh) -> bool:
            # Read again under the lock: the owner's own choice (换配置 while the lead ran, app/binding_switch.py ``defer``)
            # may have come since the read above, and the butler's must not write over it.
            if model_config_scope.explicit(fresh) or pending_in(fresh):
                return False
            return same_harness(fresh, butler, failover=in_failover)
        if not rewrite(path, follows):
            return ""
        topics.runtime.log(f"project lead follows butler project={str(record.get('id'))[:8]} model={butler['model'] or '-'}")
        return "model"
    if stale_questions(state, lead):
        return "wait"
    found = target(topics, state, lead, chat, switch=True)  # One frozen off a Harness gone from here moves too.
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


def target(topics, state_dir, topic_id, chat, project=None, *, switch: bool = False):
    """(app, context, topic.json, project record) of a project's lead ``topic_id`` in ``chat``, for a 换配置 of it (the 专项卡's,
    app/launch/harness_switch.py, or the web page's, app/web/web_switch.py): the context that of the 专项卡's message, which routes to the
    lead (a reply to it is the lead's, quoting it at the chat's top level); a project with no card (a deployment with the web
    page alone sends none) is reached by the lead's own alias, as a say from the page reaches it (app/target_resolver.py
    ``lead_context``). ``project``: the project's id the click named (None: the one ``topic_id`` leads). ``switch``: a switch
    that moves it off a Harness or provider gone from here takes it too, frozen for that (app/topics.py SWITCHABLE_RETIRED;
    ``app`` None when its Harness has no app here), as an ordinary topic's 换配置 does (Topics.switch_target). None when it
    is not a lead of this chat (or projects are off), or its topic.json or its Harness's app is missing."""
    from covey.app.target_resolver import LIVE, resolve
    from covey.app.topics import SWITCHABLE_RETIRED
    found = resolve(topics, state_dir, chat, topic_id, roles=(ROLE_LEAD,), via_card=True, project=project,
                    retired=SWITCHABLE_RETIRED if switch else LIVE, carrier=switch)
    return None if found is None else (found.app, found.ctx, found.data, found.project)


def named(record) -> dict:
    """{project_id, name} of the project ``record`` as a 换配置 record keeps it (app/launch/harness_switch.py ``lead``): its words
    name the project."""
    return {"project_id": str(record.get("id") or ""), "name": cut(str(record.get("name") or ""), 30)}
