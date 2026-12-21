"""换配置 of a topic that has a turn queued or running, for an ordinary topic and a project's lead alike (core/butler.py
Traits ``switch_mode`` "defer_or_force"; the butler's own is the shared setting, app/web/web_switch.py switch_butler).

Such a switch is never refused for the turn alone. Without ``force`` (``defer``) a new model or budget of the Harness and
work mode the topic is on is written into its topic.json for its next turn; a new Harness or work mode is kept as the
topic's ``pending_switch`` (app/binding.py) and made once the topic has nothing queued or running (``consume_pending``):
what was queued before it runs on the binding it was queued with, as app/turns/job_dispatch.py's check before a start
wants. With ``force`` (停止本轮并切换) the running turn and those queued behind it are stopped first (``stop_jobs``), and
the switch waits for them outside every lock (FORCE_SWITCH_WAIT) before it is made here or at the turn's end.

A pending switch is made at the end of any turn of its topic (app/turns/detached.py after_job), when the last turn queued
before it is taken back (app/clicks/task_controls.py) and, for a lead, at its project loop's next look
(app/project/project_loop.py), whichever comes first; one that stood PENDING_SWITCH_TTL without being made is dropped and
the owner told (``lapsed``). Choosing again what the topic runs with now takes back the switch that waits (``kept``).
app/binding.py switch_topic does the switch itself and keeps every check it has (a worktree being made, an answer being
sent, a result not delivered). A role whose Traits row
``requires_bridge_tools`` (a lead) is switched only to a Harness that takes the Bridge's tools (``runs_lead``).
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import time

from covey.app.binding import (OPEN_FOR_THE_OWNER, PENDING_SWITCH, PENDING_SWITCH_TTL, active_task,
                               clear_pending_switch, pending_in, save_pending_switch, switch_receipt, switch_topic)
from covey.app.target_resolver import resolve
from covey.cards.switch_form import UNCHANGED
from covey.core import model_config_scope, worker_failover
from covey.core.butler import ROLE_LEAD, ROLE_TOPIC
from covey.app import butler_harness
from covey.core.jobs import JOB_STOP_ACTION_KIND, topic_job_records
from covey.core.locks import LOCK
from covey.core.state import Unreadable, read_for_write, write_json
from covey.core.store import directory_store
from covey.core.text import cut
from covey.core.topics import load_topic, remember_topic_message, topic_file

# Said where a model cannot run a lead: on the 换配置 card, by the web page's switch, to the butler's topic_start.
CANNOT_LEAD = "负责人只能用能接 Bridge 工具的 Harness（和管家能选的一样），它要用这些工具派话题，并在上面守住只读"
FORCE_SWITCH_WAIT = 3.0  # Seconds ``force`` waits outside locks for a stopping turn to settle synchronously.
FORCE_SWITCH_POLL = 0.15  # Poll interval while waiting for the stopping turn to exit.
RETUNE_MISSED = "配置刚刚变过或暂时读不到，没有改；请重新打开换配置再选"
FORCE_MISSED = "已停下当前轮，但这次换配置没能生效（期间被撤下或换成了别的），配置没有变；请重新打开换配置再选"
SWITCHABLE = (ROLE_TOPIC, ROLE_LEAD)  # The Traits roles whose switch_mode is "defer_or_force".


def runs_lead(app, model: str = "", state_dir=None) -> bool:
    """Whether ``app`` (at ``model`` when named, else via any capable model/agent) takes Bridge tools for a lead."""
    if model:
        return butler_harness.takes_tools(app, model=model, state_dir=state_dir)
    return butler_harness.has_tool_capable_model(app, state_dir=state_dir)


def stale_questions(state_dir, topic_id) -> bool:
    """Whether the topic ``topic_id`` has a question the owner has not answered (or set aside): a new Harness would void it
    (app/binding.py retire_open_questions), so a switch without ``force`` waits for the answer."""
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


def target(topics, state_dir, topic_id, chat):
    """The ordinary topic or lead ``topic_id`` of ``chat`` (app/target_resolver.py Target; a lead's context that of its
    专项卡, as the card's 换配置 has it), or None: no such topic here, retired, or its Harness's app missing."""
    return resolve(topics, state_dir, chat, topic_id, roles=SWITCHABLE, via_card=True)


@dataclass(frozen=True)
class SwitchPlan:
    """The binding a switch of a busy topic asks for; ``label`` names it to the owner."""
    harness: str
    model: str
    effort: str
    work_mode: str = ""
    label: str = ""

    @property
    def binding(self) -> tuple:
        """(harness, model, effort, work mode), as ``bound`` reads a topic's."""
        return self.harness, self.model, self.effort, self.work_mode


def bound(data, lead: bool = False) -> tuple:
    """(harness, model, effort, work mode) the topic whose topic.json is ``data`` runs with; ``lead``: a project's lead, whose
    work mode is none whatever an older record kept (core/butler.py Traits ``supports_work_mode``)."""
    return (str(data.get("harness_id") or ""), str(data.get("model") or ""), str(data.get("effort") or ""),
            "" if lead else str(data.get("work_mode") or ""))


def kept(ctx, plan: SwitchPlan, lead: bool):
    """None when ``plan`` is not what the topic of ``ctx`` runs with now (its topic.json, ``{}`` when it cannot be read);
    else ("cancelled", None) when a switch waited in its time (``pending_in``), taken back by choosing what it has, and
    ValueError UNCHANGED when nothing did: one past PENDING_SWITCH_TTL is dropped too, but nothing waited any more (as the
    page's switch reads it, app/web/web_switch.py). Also the topic.json read: ``(outcome or None, data)``."""
    try:
        now_on = load_topic(Path(ctx.state_dir), ctx.topic_id)
    except (OSError, ValueError):
        now_on = {}
    if bound(now_on, lead) != plan.binding:
        return None, now_on
    live = pending_in(now_on) is not None
    row = now_on.get(PENDING_SWITCH)
    # Only the one read here: a choice asked since (a newer ``at``) is not taken back by this one's answer.
    if clear_pending_switch(ctx, row.get("at") if isinstance(row, dict) else None) and live:
        return ("cancelled", None), now_on
    raise ValueError(UNCHANGED)


def intent(plan: SwitchPlan, *, force: bool, op_id: str, chat: str, by: str) -> dict:
    """The ``pending_switch`` row (app/binding.py pending_in) that asks for ``plan``."""
    return {"harness_id": plan.harness, "model": plan.model, "effort": plan.effort, "work_mode": plan.work_mode,
            "label": plan.label or f"{plan.harness} · {plan.model or '默认模型'}",
            "force": force, "at": time.time(), "op_id": str(op_id or ""), "chat_id": str(chat or ""), "by": by}


def refusal(topics, found, harness, model: str = "") -> str:
    """Why the topic ``found`` (a Target) cannot be switched to ``(harness, model)``, '' when it can."""
    if not found.traits.requires_bridge_tools:
        return ""
    state_dir = getattr(getattr(found, "ctx", None), "state_dir", None)
    return "" if runs_lead(topics.apps.get(harness), model=model, state_dir=state_dir) else CANNOT_LEAD


def put_off(env, app, ctx, chat, drop_revisit: bool = True) -> int:
    """What would wake the topic of ``ctx`` later, taken back when stopped: automatic retries, policy fallback retries,
    and 到点回来看 (``drop_revisit``: not for 停止本轮并切换, ``stop_jobs``, which only changes the topic's configuration, as
    app/panels/revisits.py reads its stop too); how many were cancelled. Never raises."""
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
    return count + (drop_revisit and bool(revisits.drop(ctx.state_dir, topic, "the topic was stopped", log)))  # Never raises.


def stop_jobs(env, app, ctx, chat: str, op_id: str, by: str) -> None:
    """Cancel every queued turn and request stop on running turns of the topic of ``ctx``, outside record locks."""
    from covey.app import runner_ipc

    state = Path(ctx.state_dir)
    put_off(env, app, ctx, chat, drop_revisit=False)
    topic_jobs = list(env.runtime.jobs.topic_jobs(ctx.topic_id, chat))
    queued = [job for job in topic_jobs if not job.execution_started and not getattr(job, "cancelled_before_start", False)]
    running = [job for job in topic_jobs if job.execution_started and not getattr(job, "cancelled_before_start", False)]
    owner_id = env.runtime.access.owner_id()
    for phase, jobs, queued_only in (("queued", queued, True), ("running", running, False)):
        for job in jobs:
            message = f"force-switch-{phase}-{op_id or 'switch'}-{job.job_id}"
            remember_topic_message(state, ctx.topic_id, chat, message)
            stop_ctx = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": message})
            # ``by`` "web" or "project": the owner's own stop, with no text reply of its own, as the switch says what happened.
            # ``switch``: its record says SWITCHED (core/jobs.py), not a stop that holds the topic (a project's lead may hand
            # it work again), and the task runner that gets it as its card's 停止 does not take a delegated member over for
            # it (app/clicks/task_controls.py). A runner of an older release reads it as the page's stop, as it did before.
            action = {"kind": JOB_STOP_ACTION_KIND, "job_id": str(job.job_id), "message_id": job.message_id, "by": by,
                      "switch": "1"}
            click = {"chat_id": chat, "message_id": message, "event_id": f"force-switch-{op_id}-{job.job_id}",
                     "operator_id": owner_id, "action_value": action}
            if not queued_only and runner_ipc.forward_card_action(env.runtime, stop_ctx, click, action):
                continue
            # The switch is made by ``force`` once they are out, after the page is answered: not by the last one's stop.
            app.controls.cancel_reply_job_from_card(stop_ctx, action, chat, message, operator=owner_id,
                                                    queued_only=queued_only, make_switch=False)


def force(env, app, ctx, chat: str, plan: SwitchPlan, op_id: str = "", by: str = "web", *, lead: bool = False) -> tuple:
    """Stop the running and queued turns of the topic of ``ctx`` and switch it to ``plan`` (停止本轮并切换). ``by``: "web"
    for the page, "project" for the 专项卡's 换配置 card; ``lead``: the topic is a project's lead.

    Nothing is stopped for what the topic runs with already (``kept``: a switch that waits is taken back). Else persists
    ``pending_switch`` first so nothing wakes the topic on its old binding while the old runner exits (a lead's project loop
    holds), stops the turns outside locks, then waits briefly for them to exit. ``("switched", pair)`` when made here,
    ``("applied", None)`` when the turn's own end made it first, ``("pending", None)`` when it is left to ``consume_pending``,
    ``("cancelled", None)``; ValueError UNCHANGED for no change, FORCE_MISSED when the turns settled with the switch gone
    unmade (dropped or replaced meanwhile)."""
    state = Path(ctx.state_dir)
    outcome, _ = kept(ctx, plan, lead)
    if outcome is not None:
        return outcome
    save_pending_switch(ctx, intent(plan, force=True, op_id=op_id, chat=chat, by=by))
    stop_jobs(env, app, ctx, chat, str(op_id or ""), by)
    deadline = time.monotonic() + FORCE_SWITCH_WAIT
    while active_task(env.topics, state, ctx.topic_id) and time.monotonic() < deadline:
        time.sleep(FORCE_SWITCH_POLL)
    if not active_task(env.topics, state, ctx.topic_id):
        switched = consume_pending(env, state, ctx.topic_id, chat, notify=False)
        if switched is not None:
            return "switched", switched
        try:
            now_on = load_topic(state, ctx.topic_id)
        except (OSError, ValueError):
            now_on = {}
        if pending_in(now_on) is None:
            if bound(now_on, lead) == plan.binding:
                return "applied", None  # The turn's own end (app/turns/detached.py after_job) made it first, and said so.
            raise ValueError(FORCE_MISSED)
    return "pending", None


def defer(env, ctx, chat: str, plan: SwitchPlan, op_id: str = "", by: str = "web", *, lead: bool = False) -> tuple:
    """The owner's switch of the busy topic of ``ctx`` without stopping it: a new model or budget of the Harness and work
    mode it is on is written into its topic.json for its next turn (no rebind; a lead's is its own from then on,
    core/model_config_scope.py ``mark``); a new Harness or work mode is the topic's ``pending_switch`` until nothing of it is
    queued or running (``consume_pending``), made at once if that is so already. ``("model", None)``, ``("switched", pair)``,
    ``("pending", None)`` or ``("cancelled", None)`` (``kept``); ValueError UNCHANGED for no change."""
    state = Path(ctx.state_dir)

    def same_session(data) -> bool:
        harness, _, _, mode = bound(data, lead)
        return (harness, mode) == (plan.harness, plan.work_mode)

    def retune(data) -> bool:
        if not same_session(data):
            return False
        data.update(model=plan.model, effort=plan.effort, model_settings_snapshot=True)
        if lead:
            model_config_scope.mark(data, by=by)
            data.pop("work_mode", None)
        data.pop("failover_active", None)
        data.pop(worker_failover.FIELD, None)  # The owner's choice ends a move to the backup model, as a switch does.
        data.pop(PENDING_SWITCH, None)  # A newer choice: what was waiting is no longer asked for.
        return True
    outcome, now_on = kept(ctx, plan, lead)
    if outcome is not None:
        return outcome
    # A new work mode starts a new session as a switch does (app/binding.py switch_topic): it waits for the turn too.
    if same_session(now_on):
        if not rewrite(topic_file(state, ctx.topic_id), retune):  # Unreadable now, or moved to another Harness meanwhile.
            raise ValueError(RETUNE_MISSED)
        env.runtime.log(f"busy topic retuned for its next turn topic={ctx.topic_id[:12]} model={plan.model or '-'}")
        return "model", None
    save_pending_switch(ctx, intent(plan, force=False, op_id=op_id, chat=chat, by=by))
    switched = consume_pending(env, state, ctx.topic_id, chat, notify=False)
    return ("switched", switched) if switched is not None else ("pending", None)


def busy_words(outcome: str, label: str, force: bool, *, lead: bool) -> str:
    """What the owner is told of a switch of a busy topic not made by this call (``defer``, ``force``'s outcome other than
    "switched"); ``lead``: the topic is a project's lead."""
    if outcome == "cancelled":
        return f"已取消之前安排的换配置，{'负责人' if lead else '话题'}继续用现在的配置"
    if lead:
        if outcome == "model":
            return f"负责人下一轮起改用 {label}，这一轮照旧做完"
        if outcome == "applied":
            return f"已停止负责人当前轮并切换为 {label}"
        if force:
            return f"已请负责人停下当前轮和排着的任务，停稳后将自动切换为 {label}；停稳前发给负责人的话仍由原来的配置回答"
        return f"负责人这一轮做完后将自动切换为 {label}，不打断这一轮"
    if outcome == "model":
        return f"下一句话起改用 {label}，在做和排着的任务照原来的配置做完"
    if outcome == "applied":
        return f"已停止当前任务并切换为 {label}"
    if force:
        return f"已请话题停下当前任务和排着的任务，停稳后将自动切换为 {label}；停稳前发来的话仍由原来的配置回答"
    return f"话题在做和排着的任务都做完后将自动切换为 {label}，不打断它们"


def project_words(record) -> str:
    """How the owner is told which project a lead's switch was: 专项「name」."""
    return f"专项「{cut(str(record.get('name') or ''), 30) or '专项'}」"


def consume_pending(env, state_dir, topic_id: str, chat: str = "", *, notify: bool = True):
    """Make the ``pending_switch`` of the topic ``topic_id`` once nothing of it is queued or running; ``(outgoing,
    incoming)`` or None.

    One without ``force`` also waits while the topic has a question the owner has not answered (``stale_questions``: the
    switch would void it, the turn that asked it was not to be cut short). One that stood PENDING_SWITCH_TTL without being
    made is dropped, and with ``notify`` the owner told so (``lapsed``); with ``notify`` a switch made is said in the
    topic's thread (a lead's: on its 专项卡)."""
    state = Path(state_dir)
    try:
        held = load_topic(state, topic_id)
    except (OSError, ValueError):
        return None
    pending, row = pending_in(held), held.get(PENDING_SWITCH)
    if pending is None:
        if notify and isinstance(row, dict) and str(row.get("harness_id") or "").strip():
            lapsed(env, state, topic_id, chat, row)
        return None
    if active_task(env.topics, state, topic_id) or (not pending.get("force") and stale_questions(state, topic_id)):
        return None
    chat_id = str(chat or pending.get("chat_id") or "")
    found = target(env.topics, state, topic_id, chat_id)
    if found is None:
        return None
    harness = str(pending.get("harness_id") or "")
    work_mode = str(pending.get("work_mode") or "")
    refused = refusal(env.topics, found, harness, model=str(pending.get("model") or "")) or ("" if harness in env.topics.apps else "本机没有启用 " + harness)
    if refused:
        clear_pending_switch(found.ctx, pending["at"])
        env.runtime.log(f"pending switch dropped topic={topic_id[:12]}: {refused}")
        return None
    form = {"harness_id": found.data.get("harness_id"), "binding_revision": found.data.get("binding_revision", 1),
            "job_id": None, "pending_at": pending["at"], "by": str(pending.get("by") or "switch")}
    try:
        switched = switch_topic(env.topics, found.ctx, chat_id, form, harness, str(pending.get("model") or ""),
                                str(pending.get("effort") or ""), work_mode)
    except ValueError as exc:
        if str(exc) == UNCHANGED:
            clear_pending_switch(found.ctx, pending["at"])
        else:
            env.runtime.log(f"pending switch waits topic={topic_id[:12]}: {cut(str(exc), 160)}")
        return None
    sync = getattr(env, "web_sync", None)
    if sync is not None and callable(getattr(sync, "task_ended", None)):
        try:
            sync.task_ended(topic_id)
        except Exception as exc:  # noqa: BLE001 - best-effort UI refresh
            env.runtime.log(f"pending switch web sync failed: {type(exc).__name__}")
    # Said on the topic's thread (a lead's 专项卡); a chat or quiet branch no Feishu message reaches has the page's word.
    from covey.app.access import topic_feishu_deliverable
    if notify and topic_feishu_deliverable(getattr(env.runtime, "access", None), state_dir, chat_id, topic_id):
        lead = found.traits.role == ROLE_LEAD
        try:
            now_app = env.topics.apps.get(harness) or found.app
            note = (project_words(found.project) if lead else "") + switch_receipt(env.topics.apps, *switched, lead=lead)
            now_app.messenger.reply(found.ctx, chat_id, note,
                                    now_app.key("switch-pending", str(pending.get("op_id") or topic_id)), voice=now_app.voice)
        except Exception as exc:  # noqa: BLE001 - switch already applied
            env.runtime.log(f"pending switch notice failed: {type(exc).__name__}")
    return switched


def after_turn(env, state_dir, topic_id: str, chat: str) -> bool:
    """At the end of a turn of ``topic_id`` (app/turns/detached.py after_job): its ``pending_switch`` made once nothing of it
    is queued or running, or dropped and the owner told (``lapsed``) once it stood PENDING_SWITCH_TTL: an ordinary topic has
    no other look than its turns' ends (a lead's project loop looks too). Whether one stood, in time, as the turn ended: no
    backup moves the topic over the switch the owner asked for."""
    try:
        held = load_topic(Path(state_dir), topic_id) if topic_id else {}
    except (OSError, ValueError):
        held = {}
    waiting = pending_in(held) is not None
    if isinstance(held.get(PENDING_SWITCH), dict):  # One past its time too: ``consume_pending`` drops it and says so.
        consume_pending(env, state_dir, topic_id, chat)
    return waiting


def lapsed(env, state, topic_id: str, chat: str, row: dict) -> None:
    """A ``pending_switch`` ``row`` that stood PENDING_SWITCH_TTL without being made: dropped (only that one, a newer one
    stays), and the owner told in the topic's thread (a lead's: on its 专项卡) that it was not switched. Never raises."""
    chat_id = str(chat or row.get("chat_id") or "")
    found = target(env.topics, state, topic_id, chat_id)
    if found is None:
        return
    try:
        if not clear_pending_switch(found.ctx, row.get("at")):
            return  # Dropped or replaced meanwhile (the turn's end and a lead's loop both look): told once.
        minutes = PENDING_SWITCH_TTL // 60
        label = str(row.get("label") or "新的配置")  # Every row is written with its label (``intent``).
        lead = found.traits.role == ROLE_LEAD
        who = project_words(found.project) + "：" if lead else ""
        note = (f"{who}之前安排的换配置（换成 {label}）{minutes} 分钟里一直没能生效，已作废，"
                f"{'负责人' if lead else '话题'}还用原来的配置；要换的话请重新点「换配置」。")
        from covey.app.access import topic_feishu_deliverable
        if topic_feishu_deliverable(getattr(env.runtime, "access", None), state, chat_id, topic_id):  # Quiet branch / no-Feishu chat: page shows it.
            found.app.messenger.reply(found.ctx, chat_id, note, found.app.key("switch-lapsed", str(row.get("op_id") or topic_id)),
                                      voice=found.app.voice)
        env.runtime.log(f"pending switch lapsed topic={topic_id[:12]} to={row.get('harness_id')}")
    except Exception as exc:  # noqa: BLE001 - the caller goes on; the record says it is gone or it is tried again
        env.runtime.log(f"pending switch lapse not told topic={topic_id[:12]}: {type(exc).__name__}")
