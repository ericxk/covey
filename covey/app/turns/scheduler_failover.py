"""Bridge-side scheduler failover orchestration for butler and project-lead roles.

Runs only inside the Bridge process (never inside a detached task runner, keeping rule 8 intact):
- Strictly limited to scheduler roles (butler root/tracks and project leads); ordinary working topics never auto-switch.
- On quota exhaustion or sustained rate limiting verified against the active model's subpool, activates
  ``<state>/scheduler-failover.json``, rebinds the scheduler topic to the optional backup model, and immediately
  re-enqueues the failed turn on the backup Harness so conversation/voice handling keeps moving.
- Provides one-click ``restore_primary`` to switch idle scheduler topics back to the owner's configured primary model.
"""
from __future__ import annotations

import dataclasses
import time
from pathlib import Path

from covey.app import availability, butler_harness
from covey.app.turns import auto_retry, quota_failure
from covey.core import butler, butler_settings, butler_tracks, collab, failure, model_config_scope
from covey.core import scheduler_failover as core_failover
from covey.core import worker_failover as pool_rules
from covey.core.jobs import find_job_record, owner_stopped
from covey.core.locks import LOCK
from covey.core.session_state import capture_session_state, compare_and_set_session
from covey.core.state import Unreadable, read_for_write, read_object, write_json
from covey.core.topics import load_topic, topic_file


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


def backup_usable(state_dir, target_app, backup: dict, *, runtime=None, tools=True, other=False, now=None) -> tuple[bool, str]:
    """Whether ``backup`` ({harness, model, effort}) may take the turn now, and why not: it takes Bridge tools when
    ``tools`` (a scheduler role's; an ordinary topic's backup, app/turns/worker_failover.py, needs none), and
    app/availability.py ``evaluate`` lets it start, asked now: as a ``failover`` onto ``other`` Harness than the failed
    turn's (the watch's preflight and the recent failures of its provider count), else as a ``backup`` (route, gateway,
    quota, the backend's own refusal)."""
    model = str(backup.get("model") or "")
    if tools and not butler_harness.takes_tools(target_app, model=model, state_dir=state_dir):
        return False, "backup_no_bridge_tools"
    base_ctx = getattr(getattr(target_app, "harness", None), "context", None)
    probe_ctx = (dataclasses.replace(base_ctx, state_dir=Path(state_dir), model=model, effort=backup.get("effort") or "")
                 if base_ctx is not None and dataclasses.is_dataclass(base_ctx) else None)
    found = availability.evaluate(state_dir, backup["harness"], model, runtime=runtime, ctx=probe_ctx,
                                  backend=getattr(target_app, "backend", None), mode="preflight",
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


def _rebind_topic(state_dir: Path, topic_id: str, target_app, choice: dict, runtime, *, failover_flag: bool,
                  skip_busy: bool = False) -> dict | None:
    """Update a scheduler topic's ``topic.json`` to ``choice`` under LOCK and clear the target session pointer."""
    path = topic_file(state_dir, topic_id)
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
    if record.get("status") != "failed" or record.get("retried_by") or owner_stopped(record):
        return False
    primary = butler_harness.configured(state_dir, apps)
    candidates = butler_harness.backup_candidates(state_dir, apps)
    if not primary or not candidates:
        return False
    settings = butler_settings.load(state_dir)
    unified_chain = bool(settings.worker_failover.enabled and settings.worker_failover.chain)
    active_state = core_failover.active(state_dir, primary, backups=candidates)
    if active_state is not None and not unified_chain:
        return False  # Legacy single-backup mode: already on backup; never ping-pong.
    if active_state is not None and record.get("retry_of"):
        return False  # Already switched within this retried round; never ping-pong.
    running = active_state.get("backup") if active_state is not None and isinstance(active_state.get("backup"), dict) else primary
    active_harness = str(running.get("harness") or primary["harness"]).strip()
    active_model = str(running.get("model") or primary["model"]).strip()
    # A lead configured differently from the current scheduler setting never triggers global failover.
    if rec_harness and rec_harness != active_harness:
        return False
    if rec_model and active_model and rec_model != active_model:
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
    if active_harness == "claude" and quota_failure.own_login(ctx, "claude"):
        try:
            claude_snap = quota_failure.snapshot(ctx, now_ts)
        except Exception as exc:  # noqa: BLE001 - best-effort snapshot lookup
            runtime.log(f"scheduler failover snapshot lookup failed: {type(exc).__name__}")
    active_pool = core_failover.pool_identity(state_dir, active_harness, active_model)["key"]
    eligible = [
        cand for cand in candidates
        if not (active_pool and core_failover.pool_identity(state_dir, cand["harness"], cand["model"])["key"] == active_pool)
        and (cand["harness"], cand["model"]) != (active_harness, active_model)
    ]
    if not eligible:
        runtime.log(f"scheduler failover skipped role={role} job=#{job.job_id}: same_pool_backup")
        return False
    code = failure.failure_code(record)
    if unified_chain and code == "server_fault":
        first = butler_settings.WorkerRoute(eligible[0]["harness"], eligible[0]["model"], eligible[0].get("effort", ""))
        ok, why = pool_rules.decide(state_dir, record, first, claude_snapshot=claude_snap, now=now_ts)
    else:
        ok, why = core_failover.should_failover(
            state_dir,
            active_harness,
            active_model,
            record,
            eligible[0],
            claude_snapshot=claude_snap,
            now=now_ts,
        )
    if not ok:
        if why not in ("unsupported_code:none", "backup_unconfigured"):
            runtime.log(f"scheduler failover skipped role={role} job=#{job.job_id}: {why}")
        return False
    reset_at = record.get("auto_retry_reset_at")
    if reset_at is None and isinstance(record.get("limit"), dict):
        reset_at = record["limit"].get("reset_at")
    if unified_chain:
        pool_rules.rest(state_dir, active_harness, active_model, code, reset_at, now_ts)
    backup, target_app, last_why = None, None, ""
    for cand in eligible:
        cand_app = apps.get(cand["harness"])
        if cand_app is None:
            last_why = last_why or "backup_harness_off"
            continue
        if unified_chain and pool_rules.resting(state_dir, cand["harness"], cand["model"], now_ts):
            last_why = last_why or "backup_resting"
            continue
        usable, unusable_why = backup_usable(state_dir, cand_app, cand, runtime=runtime,
                                             other=cand["harness"] != active_harness, now=now_ts)
        if usable:
            backup, target_app = cand, cand_app
            break
        last_why = last_why or unusable_why
    if backup is None or target_app is None:
        runtime.log(f"scheduler failover backup unusable role={role} job=#{job.job_id}: {last_why}")
        return False
    # Cancel any pending auto-retry on the exhausted primary model before switching.
    if getattr(app, "controls", None) is not None:
        try:
            auto_retry.cancel(app.controls, ctx, record, "failover")
        except Exception as exc:  # noqa: BLE001 - best-effort cancel of old retry
            runtime.log(f"scheduler failover auto-retry cancel failed job=#{job.job_id}: {type(exc).__name__}")
    pool_key = core_failover.pool_identity(state_dir, active_harness, active_model)["key"]
    returning_primary = (backup["harness"], backup["model"]) == (primary["harness"], primary["model"])
    if returning_primary:
        core_failover.restore(state_dir, reason="chain_returned_primary", now=now_ts)
        target_choice = primary
    else:
        activated = core_failover.activate(
            state_dir,
            primary=primary,
            backup=backup,
            reason_code=str(record.get("failure_code") or ""),
            reason_detail=str(record.get("failure_detail") or ""),
            reset_at=reset_at,
            pool_key=pool_key,
            triggered_by_job=str(record.get("key") or job.message_id),
            triggered_role=role,
            now=now_ts,
        )
        if not activated:
            runtime.log(f"scheduler failover state unreadable, skipped job=#{job.job_id}")
            return False
        target_choice = backup
    updated_topic = _rebind_topic(state_dir, topic_id, target_app, target_choice, runtime, failover_flag=not returning_primary)
    if updated_topic is None:
        runtime.log(f"scheduler failover could not rebind topic={topic_id[:12]}")
        return False
    target_ctx = _target_context(target_app, state_dir, updated_topic, record)
    backup_label = _label_of(target_choice, apps)
    note = (f"备用模型受限，已自动切回原主模型（{backup_label}）继续处理" if returning_primary
            else f"主模型受限，已自动切到备用模型（{backup_label}）继续处理" if unified_chain
            else f"主模型受限，已自动切到管家与负责人备用（{backup_label}）继续处理")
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
    topics_dir = state / "topics"
    if not topics_dir.is_dir():
        return 0
    count = 0
    for tpath in sorted(topics_dir.glob("*/topic.json")):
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
        if _rebind_topic(state, tid, primary_app, primary, runtime, failover_flag=False, skip_busy=True) is not None:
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
