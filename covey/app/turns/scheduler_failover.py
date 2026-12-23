"""Bridge-side scheduler failover orchestration for butler and project-lead roles.

Runs only inside the Bridge process (never inside a detached task runner, keeping rule 8 intact):
- Strictly limited to scheduler roles (butler root/tracks and project leads); ordinary working topics never auto-switch.
- When the active route is out for a while (core/scheduler_failover.py ``lasting``: its quota spent or its limit held on, a hung
  request, server faults in a row, or, with 遇到安全拒答自动交接 on, two refusals within the hour), activates
  ``<state>/scheduler-failover.json``, rebinds the scheduler topic to the next backup able to run it
  (app/butler_harness.py ``backup_candidates``), and immediately re-enqueues the failed turn there with a handoff
  (``MOVE``) so conversation/voice handling keeps moving. Within one round each route is tried once at most.
- With no backup able to take over, tells the owner once an outage (``tell_stuck``).
- Provides one-click ``restore_primary`` to switch idle scheduler topics back to the owner's configured primary model.
"""
from __future__ import annotations

import dataclasses
import time
from pathlib import Path

from covey.app import availability, butler_harness
from covey.app.binding import native_transcript, run_mode_of
from covey.app.channels.plain_presenter import deliver_system_notice
from covey.app.turns import auto_retry, quota_failure
from covey.core import assist as assist_records
from covey.core import butler, butler_settings, butler_tracks, collab, failure, model_config_scope
from covey.core import scheduler_failover as core_failover
from covey.core import worker_failover as pool_rules
from covey.core.jobs import find_job_record, owner_stopped
from covey.core.locks import LOCK
from covey.core.menu_choice import bridge_tool_choices, explicit, harness_of
from covey.core.roster import BUTLER_ORDER
from covey.core.session_state import capture_session_state, compare_and_set_session
from covey.core.state import Unreadable, read_for_write, read_object, write_json
from covey.core.topics import load_topic, topic_file, topic_files
from covey.feishu.messenger import unsent_outcome
from covey.feishu.transport import NOT_SENT, SENT


def is_scheduler_topic(state_dir, topic_id: str, chat_id: str) -> tuple[bool, str]:
    """Whether ``(topic_id, chat_id)`` is a scheduler role (``butler`` or ``lead``: core/butler.py Traits ``failover_scope``
    naming the scheduler's backups); ordinary topics always return False."""
    if not topic_id or collab.is_channel(topic_id):
        return False, ""
    row = butler.traits_at(state_dir, topic_id, chat_id)
    if row.failover_scope not in ("scheduler", "scheduler_or_topic"):
        return False, ""
    data = load_topic(Path(state_dir), topic_id)
    if row.role == butler.ROLE_LEAD:
        proj = data.get("project") if isinstance(data.get("project"), dict) else {}
        return (True, "lead") if proj.get("role") == "lead" else (False, "")
    if data.get("main_thread") is True or butler.is_butler_root(topic_id, chat_id) or butler_tracks.track_of(topic_id, chat_id):
        return True, "butler"
    return False, ""


# What app/availability.py's refusal of a backup is called in the 备用池's words (app/turns/worker_failover.py TROUBLE);
# a backend's own refusal is REFUSED with its error code after it (worker_failover.py ``trouble_words`` says it).
REFUSED = "backup_refused:"
BACKUP_WHY = {"retired_provider": "backup_model_unavailable", "missing_gateway": "backup_model_unavailable",
              availability.GATEWAY_NOT_READY: "backup_gateway_not_ready", availability.QUOTA_HELD: "backup_quota_held"}


def backup_usable(state_dir, target_app, backup: dict, *, runtime=None, tools=True, other=False, now=None,
                  mode: availability.Mode = "preflight") -> tuple[bool, str]:
    """Whether ``backup`` ({harness, model, effort}) may take the turn now, and why not: it takes Bridge tools when
    ``tools`` (a scheduler role's; an ordinary topic's backup, app/turns/worker_failover.py, needs none), and
    app/availability.py ``evaluate`` lets it start: as a ``failover`` onto ``other`` Harness than the failed turn's (its
    program, its sign-in and the recent failures of its provider count), else as a ``backup`` (route, gateway, quota, the
    backend's own refusal). ``mode``: "preflight" before a turn moves, "fast" where a page only shows which it would be."""
    model = str(backup.get("model") or "")
    if tools and not butler_harness.takes_tools(target_app, model=model, state_dir=state_dir):
        return False, "backup_no_bridge_tools"
    base_ctx = getattr(getattr(target_app, "harness", None), "context", None)
    probe_ctx = (dataclasses.replace(base_ctx, state_dir=Path(state_dir), model=model, effort=backup.get("effort") or "")
                 if base_ctx is not None and dataclasses.is_dataclass(base_ctx) else None)
    found = availability.evaluate(state_dir, backup["harness"], model, runtime=runtime, ctx=probe_ctx,
                                  backend=getattr(target_app, "backend", None), mode=mode,
                                  caller="failover" if other else "backup", now=now)
    if found.usable:
        return True, ""
    return False, BACKUP_WHY.get(found.reason) or (REFUSED + found.code if found.reason == availability.BACKEND_REFUSAL
                                                   else "backup_unavailable")


def _clear_session_pointer(topic_dir: Path, app, runtime) -> None:
    pointer = topic_dir / app.spec.session_filename
    lock = getattr(runtime, "session_lock", None)
    if lock is not None:
        with lock:
            rev, sid = capture_session_state(pointer, app.spec.session_pattern)
            if sid:
                compare_and_set_session(pointer, app.spec.session_pattern, rev, sid, None)
    else:
        rev, sid = capture_session_state(pointer, app.spec.session_pattern)
        if sid:
            compare_and_set_session(pointer, app.spec.session_pattern, rev, sid, None)


def _outgoing(state_dir: Path, topic_id: str, apps) -> dict:
    """The binding a scheduler topic is about to leave, in the shape app/binding.py ``switch_topic`` records one: what the
    handoff of its next session says it came from (app/launch/switch_handoff.py), its native session's file among it."""
    topic = read_object(topic_file(state_dir, topic_id))
    name = str(topic.get("harness_id") or "")
    app = (apps or {}).get(name)
    session = transcript = ""
    if app is not None:
        session = app.sessions.read_session_id(topic_file(state_dir, topic_id).parent / app.spec.session_filename) or ""
        transcript = native_transcript(app, Path(str(topic.get("workdir") or "")), session) or ""
    return {"harness_id": name, "title": app.spec.title if app is not None else name, "model": str(topic.get("model") or ""),
            "effort": str(topic.get("effort") or ""), "work_mode": "", "session_id": session, "transcript": str(transcript),
            "workspace": str(topic.get("workspace_name") or ""), "workdir": str(topic.get("workdir") or ""),
            "run_mode": run_mode_of(topic.get("workdir") or "")}


def _rebind_topic(state_dir: Path, topic_id: str, target_app, choice: dict, runtime, *, failover_flag: bool,
                  skip_busy: bool = False, apps=None, reason: str = "") -> dict | None:
    """Update a scheduler topic's ``topic.json`` to ``choice`` under LOCK and clear the target session pointer: its next turn
    opens a new session, which the move on record (``MOVE``, with ``reason``, the failure's code, '' when the owner went
    back to the primary) hands the conversation to."""
    path = topic_file(state_dir, topic_id)
    outgoing = _outgoing(state_dir, topic_id, apps)  # Looks for a file on the network disk: outside LOCK.
    with LOCK:
        try:
            saved = read_for_write(path)
        except Unreadable:
            return None
        if not saved:
            return None
        if skip_busy:
            jobs = getattr(runtime, "jobs", None)
            chat_id = str(saved.get("chat_id") or "")
            if ((jobs is not None and callable(getattr(jobs, "in_topic", None)) and jobs.in_topic(topic_id))
                    or (chat_id and butler_harness.waits(state_dir, topic_id, chat_id))):
                return None
        moved_harness = saved.get("harness_id") != choice["harness"]
        updated = {
            **saved,
            "harness_id": choice["harness"],
            "model": choice["model"],
            "effort": choice["effort"],
        }
        if moved_harness:
            updated["binding_revision"] = int(saved.get("binding_revision") or 1) + 1
            updated.pop("work_mode", None)
        if moved_harness or str(saved.get("model") or "") != choice["model"]:
            updated[core_failover.MOVE] = {
                "at": time.time(), "from": outgoing, "summary": False,
                "to": {**outgoing, "harness_id": choice["harness"], "title": target_app.spec.title, "model": choice["model"],
                       "effort": choice["effort"], "session_id": "", "transcript": ""},
                **({"failover": {"reason": reason, "auto": True, "check": []}} if reason else {})}
        if failover_flag:
            updated["failover_active"] = True
        else:
            updated.pop("failover_active", None)
        if updated != saved:
            write_json(path, updated, ensure_ascii=False, indent=2)
        _clear_session_pointer(path.parent, target_app, runtime)
        return updated


def _target_context(target_app, state_dir: Path, topic: dict, record: dict):
    base = target_app.harness.context
    topic_id = str(topic["topic_id"]) if topic.get("topic_id") else str(record.get("topic_id") or "")
    raw_workdir = topic["workdir"] if topic.get("workdir") else (record["workdir"] if record.get("workdir") else base.workdir)
    raw_workspace = topic["workspace_name"] if topic.get("workspace_name") else (record["workspace_name"] if record.get("workspace_name") else base.workspace_name)
    workdir = Path(str(raw_workdir))
    topic_dir = topic_file(state_dir, topic_id).parent
    options = {**dict(getattr(base, "options", None) or {}), "binding_revision": int(topic.get("binding_revision") or 1)}
    return dataclasses.replace(
        base,
        state_dir=state_dir,
        topic_id=topic_id,
        reply_to_message_id=str(record.get("reply_to_message_id") or ""),
        workspace_name=str(raw_workspace),
        workdir=workdir,
        history_path=topic_dir / "history.jsonl",
        session_path=topic_dir / target_app.spec.session_filename,
        sessions_dir=topic_dir,
        model=str(topic.get("model") or ""),
        effort=str(topic.get("effort") or ""),
        options=options,
    )


def _label_of(choice: dict, apps) -> str:
    titles = {name: getattr(getattr(app, "spec", None), "title", name) for name, app in (apps or {}).items()}
    h = titles.get(choice.get("harness", ""), choice.get("harness", ""))
    return " · ".join(part for part in (h, choice.get("model", ""), choice.get("effort", "")) if part)


def _push_web_settings(sync, runtime, *, topic_id: str = "", chat_id: str = "") -> None:
    if sync is None:
        return
    chat = str(chat_id or "")
    if not chat and runtime is not None:
        access = getattr(runtime, "access", None)
        owner_chat = getattr(access, "owner_chat", None)
        if callable(owner_chat):
            chat = str(owner_chat() or "")
    try:
        if topic_id and callable(getattr(sync, "task_ended", None)):
            sync.task_ended(topic_id)
        if hasattr(sync, "settings_due"):
            sync.settings_due = True
        if callable(getattr(sync, "push_settings", None)):
            sync.push_settings(chat, time.time(), need=("config",))
    except Exception as exc:  # noqa: BLE001 - best-effort UI refresh
        log = getattr(runtime, "log", None)
        if callable(log):
            log(f"scheduler failover web sync wake failed: {type(exc).__name__}")


def _wake_web(gateway, topic_id: str = "", chat_id: str = "") -> None:
    _push_web_settings(
        getattr(gateway, "web_sync", None),
        getattr(gateway, "runtime", None),
        topic_id=topic_id,
        chat_id=chat_id,
    )


# Why no backup took over, in the words of the owner's notice (``tell_stuck``); a route's own refusal by its error code, as
# app/turns/worker_failover.py says it on a card.
STUCK_WHY = {**butler_harness.ROUTE_WHY, "backup_no_bridge_tools": butler_harness.ROUTE_WHY[butler_harness.NO_TOOLS],
             "backup_resting": "刚出过限流或故障，还在冷却", "backup_model_unavailable": "网关没装好或供应商已下线",
             "backup_gateway_not_ready": "网关还没准备好", "backup_quota_held": "网关额度用完了",
             "backup_unavailable": "刚失败过或没登录", "tried": "这一轮已经试过"}


def why_words(reason: str) -> str:
    """Why a route cannot take over (``next_backup``'s reasons) in the owner's words."""
    return assist_records.words(reason[len(REFUSED):]) if reason.startswith(REFUSED) else STUCK_WHY.get(reason, "现在用不了")


def stuck_text(apps, primary: dict, running: dict, routes: list, code: str, tried: dict, reset_at=None) -> str:
    """The owner's notice that neither the primary nor any backup can run the butler and the leads: which route stopped and
    why, every other one (``routes``: ``backup_routes``) and why it cannot take over (``tried``: (harness, model) to the
    reason this failure's look gave), and what to do."""
    why = pool_rules.REASONS.get(code, "出错")
    until = f"（预计 {failure.clock(reset_at)} 恢复）" if reset_at else ""
    lines = ["**管家和负责人暂时没有能用的模型**", f"- 正在用的 {_label_of(running, apps)}：{why}{until}"]
    said = {(running["harness"], running["model"])}
    for name, route in (("主模型", primary), *(("备用", row) for row in routes)):
        if (route["harness"], route["model"]) in said:
            continue
        said.add((route["harness"], route["model"]))
        reason = tried.get((route["harness"], route["model"]))
        lines.append(f"- {name} {_label_of(route, apps)}：{why_words(reason) if reason else '先前已经停下'}")
    lines.append("没做完的那条消息还在原处，可以稍后重试。要马上恢复：在网页设置「模型」里换个主模型，或在「自动备用」里补一个能接 Bridge 工具的模型。")
    return "\n".join(lines)


def note_backups(runtime, state_dir, apps) -> dict:
    """The butler's and the leads' backups judged (app/butler_harness.py ``backup_report``) where they may have changed: as the
    Bridge starts and as the settings are saved. Kept for the health endpoint (app/health.py, which ``covey_doctor.py`` reads)
    and said in the log while none can take over; the report. Never raises: it is a note of what is saved already, and neither
    the start nor the save fails for it."""
    try:
        report = butler_harness.backup_report(state_dir, apps)
    except Exception as exc:  # noqa: BLE001 - said in the log; the backups are judged again when one is needed
        runtime.log(f"scheduler backup not judged: {type(exc).__name__}: {exc}")
        report = {"ready": 0, "issue": "", "words": ""}
    runtime.scheduler_backup_health = report
    if report["issue"]:
        runtime.log(f"scheduler backup: {report['issue']}: {report['words']}")
    return report


def next_backup(state_dir, apps, primary: dict, running: dict, on_backup: bool, *, runtime=None, ran=(), now=None,
                settings=None, mode: availability.Mode = "preflight") -> tuple:
    """The backup {harness, model, effort} the butler's and the leads' turns move to from ``running`` (the primary, or with
    ``on_backup`` a backup already), None when none can take over; and why each route looked at cannot ({(harness, model): a key of
    STUCK_WHY, or a backend's refusal}). The saved routes in order (app/butler_harness.py ``backup_routes``), past those that
    ran already (``ran``: "tried"), on ``running``'s own pool, resting after a failure, or refused by ``backup_usable`` now.
    Off a backup of the 备用池, the primary is what is left after them, once it no longer rests. ``settings``: as
    app/butler_harness.py ``configured`` takes them; ``mode``: as ``backup_usable`` does."""
    settings = settings or butler_settings.load(state_dir)
    unified = bool(settings.worker_failover.enabled and settings.worker_failover.chain)
    order = butler_harness.backup_routes(state_dir, apps, settings=settings)
    if unified and on_backup and all((row["harness"], row["model"]) != (primary["harness"], primary["model"]) for row in order):
        order.append({**primary, "why": ""})
    here = (running["harness"], running["model"])
    here_pool = core_failover.pool_identity(state_dir, *here)["key"]
    found = {}
    for row in order:
        route = (row["harness"], row["model"])
        if route == here or route in found:
            continue
        if route in ran:
            why = "tried"
        elif row["why"]:
            why = row["why"]
        elif here_pool and core_failover.pool_identity(state_dir, *route)["key"] == here_pool:
            why = butler_harness.SAME_POOL
        elif unified and pool_rules.resting(state_dir, *route, now):
            why = "backup_resting"
        else:
            usable, why = backup_usable(state_dir, apps[row["harness"]], row, runtime=runtime,
                                        other=row["harness"] != running["harness"], now=now, mode=mode)
            if usable:
                return {key: row[key] for key in ("harness", "model", "effort")}, found
        found[route] = why
    return None, found


def suggested_backup(state_dir, apps, choices, runtime=None) -> dict | None:
    """A backup {harness, model, effort} the owner could add for the butler and the leads when none can take over: the first
    model of the menu (``choices``), the Harnesses in the butler's order, that takes the Bridge's tools on another pool than
    the primary's and can start as far as the Bridge knows (the page waits on no check of it); None when this machine has
    none. Only offered: nothing is switched to it unsaved."""
    primary = butler_harness.configured(state_dir, apps)
    if not primary:
        return None
    offered = explicit(bridge_tool_choices(choices))
    ranks = {name: rank for rank, name in enumerate(BUTLER_ORDER)}
    seen = {core_failover.pool_identity(state_dir, primary["harness"], primary["model"])["key"]}
    for key in sorted(offered, key=lambda key: ranks.get(harness_of(key, offered[key]), len(ranks))):  # Stable: the menu's order.
        found = {"harness": harness_of(key, offered[key]), "model": key.partition(":")[2], "effort": ""}
        pool = core_failover.pool_identity(state_dir, found["harness"], found["model"])["key"]
        if pool in seen:
            continue
        seen.add(pool)  # One model asked of each pool: the others stand or fall with it.
        if found["harness"] in apps and backup_usable(state_dir, apps[found["harness"]], found, runtime=runtime, other=True,
                                                        mode="fast")[0]:
            return found
    return None


def tell_stuck(gateway, ctx, job_key: str, text: str, now: float) -> None:
    """Tell the owner once an outage (core/scheduler_failover.py ``claim_alert``) that no model can run the butler and the
    leads. Never raises: the failed turn's own card stands whatever becomes of it."""
    runtime = gateway.runtime
    try:
        chat, key = runtime.access.owner_space(), gateway.voice.safe_key(f"scheduler-stuck-{job_key}")
        if not chat or not core_failover.claim_alert(ctx.state_dir, job_key, now):
            return
        channel, delivered = deliver_system_notice(runtime, f"scheduler-stuck:{job_key}", text, key)
        how = SENT if delivered else NOT_SENT
        if channel == "feishu":
            sent = gateway.messenger.send_message(ctx.profile, chat, text, key, voice=gateway.voice)
            how = SENT if sent else unsent_outcome(gateway.messenger)
        if how == NOT_SENT:
            core_failover.drop_alert(ctx.state_dir, job_key)
        runtime.log(f"scheduler failover told the owner no model is left: {how}")
    except Exception as exc:  # noqa: BLE001 - said in the log; the turn's card says what failed
        runtime.log(f"scheduler failover notice failed: {type(exc).__name__}: {exc}")


def after_turn(gateway, app, job, ctx, *, now: float | None = None) -> bool:
    """Inspect a finished turn in the Bridge process and fail over scheduler roles when eligible.

    Returns True when failover activated and the turn was re-enqueued on the backup model.
    """
    runtime = getattr(gateway, "runtime", None)
    if runtime is None or getattr(runtime, "in_runner", False):
        return False
    state_dir = Path(ctx.state_dir)
    topic_id = str(getattr(job, "topic_id", "") or "")
    chat_id = str(getattr(job, "chat_id", "") or "")
    is_sched, role = is_scheduler_topic(state_dir, topic_id, chat_id)
    if not is_sched:
        return False
    topic_data = load_topic(state_dir, topic_id)
    # A lead given its own: the 备用池 (app/turns/worker_failover.py) moves it, as an ordinary topic. Read as the pool reads
    # it (an older release's mark counts until the project loop settles it), so one of the two takes it, never both.
    if role == "lead" and model_config_scope.explicit(topic_data):
        return False
    record = find_job_record(state_dir, job.message_id)
    if not isinstance(record, dict):
        return False
    apps = getattr(gateway, "apps", None) or {}
    rec_harness = str(record["backend"] if "backend" in record else record.get("harness_id", "") or "").strip()
    rec_model = str(record.get("model") or "").strip()
    if record.get("status") in ("done", "waiting_user"):
        if rec_harness:
            core_failover.clear_streak(state_dir, rec_harness, rec_model)
        return False
    code = failure.failure_code(record)
    refusal = code in core_failover.REFUSALS
    if record.get(pool_rules.STATE) == pool_rules.SKIPPED:
        return False  # Stopped once it had failed (core/worker_failover.py stay).
    if owner_stopped(record) or (not refusal and (record.get("status") != "failed" or record.get("retried_by"))):
        return False
    settings = butler_settings.load(state_dir)
    pool = settings.worker_failover
    if refusal and not (pool.enabled and pool.on_refusal):
        return False
    primary = butler_harness.configured(state_dir, apps, settings)
    routes = butler_harness.backup_routes(state_dir, apps, settings=settings)
    if not primary or not routes:
        return False
    unified_chain = bool(pool.enabled and pool.chain)
    active_state = butler_harness.active_failover(state_dir, apps, primary, settings)
    running = active_state["backup"] if active_state is not None else primary
    active_harness = str(running.get("harness") or primary["harness"]).strip()
    active_model = str(running.get("model") or primary["model"]).strip()
    # A lead configured differently from the current scheduler setting never triggers global failover.
    if rec_harness and rec_harness != active_harness:
        return False
    # The retry on an older model after a refusal (app/turns/policy_retry.py) ran for the active one.
    if rec_model and active_model and rec_model != active_model and not record.get("policy_retry"):
        return False
    if role == "lead" and active_state is None:
        topic_model = str(topic_data.get("model") or "").strip()
        topic_effort = str(topic_data.get("effort") or "").strip()
        if primary["model"] and topic_model and topic_model != primary["model"]:
            return False
        if not primary["model"] and topic_model:
            return False
        if primary["effort"] and topic_effort and topic_effort != primary["effort"]:
            return False
    now_ts = time.time() if now is None else now
    claude_snap = None
    if active_harness == "claude" and code in ("quota_exhausted", "rate_limited") and quota_failure.own_login(ctx, "claude"):
        try:
            claude_snap = quota_failure.snapshot(ctx, now_ts)
        except Exception as exc:  # noqa: BLE001 - best-effort snapshot lookup
            runtime.log(f"scheduler failover snapshot lookup failed: {type(exc).__name__}")
    turns = pool_rules.chain(state_dir, record)  # This round's, back to its message's first.
    lasts, why = core_failover.lasting(state_dir, active_harness, active_model, record, code, claude_snapshot=claude_snap,
                                       asked=str(turns[-1].get("retry_of") or turns[-1]["key"]), now=now_ts)
    if not lasts:
        if why != "unsupported_code:none":
            runtime.log(f"scheduler failover skipped role={role} job=#{job.job_id}: {why}")
        return False
    if refusal and (record.get("retried_by") or record.get("policy_retry_state") in ("pending", "submitting", "queued")):
        return False  # Counted; the built-in retry on an older model goes first, and its own refusal moves the role.
    reset_at = record.get("auto_retry_reset_at")
    if reset_at is None and isinstance(record.get("limit"), dict):
        reset_at = record["limit"].get("reset_at")
    if unified_chain and not refusal:
        pool_rules.rest(state_dir, active_harness, active_model, code, reset_at, now_ts)
    active_pool = core_failover.pool_identity(state_dir, active_harness, active_model)["key"]
    # The routes this round ran on already: each is tried once at most, so a round walks the chain down and never back.
    ran = {(str(turn.get("backend") or ""), str(turn.get("model") or "")) for turn in turns}
    backup, tried = next_backup(state_dir, apps, primary, running, active_state is not None, runtime=runtime, ran=ran,
                                now=now_ts, settings=settings)
    target_app = apps.get(backup["harness"]) if backup is not None else None
    if backup is None or target_app is None:
        runtime.log(f"scheduler failover backup unusable role={role} job=#{job.job_id} ({why}): "
                    + ", ".join(f"{harness}:{model}={said}" for (harness, model), said in tried.items()))
        tell_stuck(gateway, ctx, str(record.get("key") or job.message_id),
                   stuck_text(apps, primary, running, routes, code, tried, reset_at), now_ts)
        return False
    # Cancel any pending auto-retry on the exhausted primary model before switching.
    if getattr(app, "controls", None) is not None:
        try:
            auto_retry.cancel(app.controls, ctx, record, "failover")
        except Exception as exc:  # noqa: BLE001 - best-effort cancel of old retry
            runtime.log(f"scheduler failover auto-retry cancel failed job=#{job.job_id}: {type(exc).__name__}")
    returning_primary = (backup["harness"], backup["model"]) == (primary["harness"], primary["model"])
    if returning_primary:
        core_failover.restore(state_dir, reason="chain_returned_primary", now=now_ts)
        target_choice = primary
    else:
        activated = core_failover.activate(
            state_dir,
            primary=primary,
            backup=backup,
            reason_code=code,
            reason_detail=str(record.get("failure_detail") or "") or pool_rules.REASONS.get(code, ""),
            reset_at=reset_at,
            pool_key=active_pool,
            triggered_by_job=str(record.get("key") or job.message_id),
            triggered_role=role,
            now=now_ts,
        )
        if not activated:
            runtime.log(f"scheduler failover state unreadable, skipped job=#{job.job_id}")
            return False
        target_choice = backup
    updated_topic = _rebind_topic(state_dir, topic_id, target_app, target_choice, runtime, failover_flag=not returning_primary,
                                  apps=apps, reason=code)
    if updated_topic is None:
        runtime.log(f"scheduler failover could not rebind topic={topic_id[:12]}")
        return False
    target_ctx = _target_context(target_app, state_dir, updated_topic, record)
    backup_label = _label_of(target_choice, apps)
    said = pool_rules.REASONS.get(code, "受限")
    note = (f"备用模型{said}，已自动切回原主模型（{backup_label}）继续处理" if returning_primary
            else f"{'备用' if active_state is not None else '主'}模型{said}，已自动切到备用模型（{backup_label}）继续处理" if unified_chain
            else f"主模型{said}，已自动切到管家与负责人备用（{backup_label}）继续处理")
    retry_mid = f"{record.get('message_id') or job.message_id}-failover"
    try:
        target_app.controls.requeue(
            target_ctx,
            chat_id,
            retry_mid,
            record,
            automatic=1,
            model_override=(target_choice["model"], target_choice["effort"]),
            queued_note=note,
        )
    except Exception as exc:  # noqa: BLE001 - failover stays active for next turns even if immediate requeue fails
        runtime.log(f"scheduler failover requeue failed role={role} job=#{job.job_id}: {type(exc).__name__}")
        _wake_web(gateway, topic_id, chat_id)
        return False
    runtime.log(
        f"scheduler failover {'restored' if returning_primary else 'activated'} role={role} job=#{job.job_id} "
        f"{active_harness}:{active_model} -> {target_choice['harness']}:{target_choice['model']} ({why})"
    )
    _wake_web(gateway, topic_id, chat_id)
    return True


def rebind_failover_topics(state_dir, apps, primary: dict, *, runtime=None) -> int:
    """Rebind idle scheduler topics marked ``failover_active`` back to ``primary`` (skipping pinned leads)."""
    if not primary or primary["harness"] not in apps:
        return 0
    state = Path(state_dir)
    primary_app = apps[primary["harness"]]
    jobs = getattr(runtime, "jobs", None)
    count = 0
    for tpath in topic_files(state):
        data = read_object(tpath)
        if not data or data.get("failover_active") is not True:
            continue
        tid = str(data.get("topic_id") or tpath.parent.name)
        chat_id = str(data.get("chat_id") or "")
        is_sched, role = is_scheduler_topic(state, tid, chat_id)
        if not is_sched:
            continue
        if role == "lead" and model_config_scope.explicit(data):
            continue
        if ((jobs is not None and callable(getattr(jobs, "in_topic", None)) and jobs.in_topic(tid))
                or (chat_id and butler_harness.waits(state, tid, chat_id))):
            continue
        if _rebind_topic(state, tid, primary_app, primary, runtime, failover_flag=False, skip_busy=True, apps=apps) is not None:
            count += 1
    return count


def restore_primary(state_dir, apps, *, runtime=None, web_sync=None, now: float | None = None) -> str:
    """Restore scheduler roles from backup back to the configured primary model (idle topics immediately, busy next turn)."""
    state = Path(state_dir)
    primary = butler_harness.configured(state, apps)
    previous = core_failover.restore(state, reason="manual", now=now)
    if previous is None:
        return "当前已在使用原主模型，无需切回"
    rebind_failover_topics(state, apps, primary, runtime=runtime)
    _push_web_settings(web_sync, runtime)
    label = _label_of(primary, apps) if primary else "原主模型"
    return f"已切回原主模型（{label}），下一轮起生效"
