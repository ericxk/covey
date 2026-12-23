"""切备用重试 of a turn whose model never answered, and the 看诊断 beside it (core/first_output.py; docs/web.md ``progress.silence``).

- ``view``: what the web page is told of a running turn that is (nearly) three minutes without its first output: the stage it is
  held at, the route's last error, and the backup model it may go on with, or why there is none. Read from the job's record and
  what the Bridge has in memory; no model is asked.
- ``ask``: the owner's click. The turn is looked at again (it may have answered since) and so is the backup, checked this time as
  before any turn moves; the ask is written on its record (``SWITCH``) and its task runner is told to end it as a hung request
  (app/clicks/task_controls.py ``stop_silent``, which looks once more under the turn's own lock: a model that began to answer or
  to think is never stopped for this). One whose runner cannot be reached is told so, the ask taken back. Its end then
  goes on on the backup: a butler's or a lead's as any hung turn of theirs does (app/turns/scheduler_failover.py), an ordinary
  topic's in app/turns/worker_failover.py because it was asked. Nothing here stops a turn by itself.

Only the backups the owner set are ever used: with none that can take the turn, the page says so and offers no button.
"""
from __future__ import annotations

import time
from pathlib import Path

from covey.app import availability, butler_harness, runner_ipc
from covey.app.turns import scheduler_failover, worker_failover
from covey.core import butler, butler_settings, first_output, model_config_scope
from covey.core import worker_failover as pool_rules
from covey.core.jobs import JOB_STOP_ACTION_KIND, find_job_record, update_job_record_if
from covey.core.state import read_object
from covey.core.topics import remember_topic_message, topic_file

QUEUED_BEHIND = "后面还排着 {count} 条消息，等它们做完或先撤下，才能换模型"
POOL_OFF = "自动备用没开，没有备用模型可以切"
NO_ROUTE = "没有设置能接手这个话题的备用模型"
NOT_ACTIVE = "这一轮跑的不是当前的主模型，等它结束后按现在的设置重新发一句"
NO_BACKUP = "没有给管家和负责人设置备用模型"
NO_OTHER = "没有别的备用模型可以切"
UNREACHED = "这一轮的任务进程已经结束或暂时连不上，没有切备用"
ANSWERED = "模型已经开始回应了，没有停下它"
KEPT_SECONDS = 20  # How long the page is told the same backup: judging it reads the settings, which every sync pass would.
_kept: dict = {}  # (state directory, job key) -> (until, what ``backup_for`` said), for ``view`` alone: ``ask`` judges anew.
ASKED = "正在停下这一轮，随后重试时用备用模型 {name}"


def backup_for(topics, state_dir, record, now, mode: availability.Mode = "preflight") -> tuple:
    """(the backup {harness, model, effort} the running turn of job ``record`` would go on with, '') or (None, why there is
    none), by its topic's row (core/butler.py Traits ``failover_scope``): the butler's and a following lead's as
    app/turns/scheduler_failover.py would pick it when the turn ends (past the models its round ran on already), any other
    topic's as the 备用池 would (app/turns/worker_failover.py). ``mode``: as scheduler_failover.py ``backup_usable`` takes it."""
    state, topic_id, chat = Path(state_dir), str(record.get("topic_id") or ""), str(record.get("chat_id") or "")
    apps, topic = topics.apps, read_object(topic_file(state, topic_id))
    scope = butler.traits_at(state, topic_id, chat).failover_scope
    harness, model = str(record.get("backend") or ""), str(record.get("model") or "")
    if scope == "scheduler" or (scope == "scheduler_or_topic" and not model_config_scope.explicit(topic)):
        settings = butler_settings.load(state)
        primary = butler_harness.configured(state, apps, settings)
        moved = butler_harness.active_failover(state, apps, primary, settings)
        running = moved["backup"] if moved is not None else primary
        if not primary or (running["harness"], running["model"]) != (harness, model):
            return None, NOT_ACTIVE
        ran = {(str(turn.get("backend") or ""), str(turn.get("model") or "")) for turn in pool_rules.chain(state, record)}
        found, tried = scheduler_failover.next_backup(state, apps, primary, running, moved is not None, runtime=topics.runtime,
                                                      ran=ran, now=now, settings=settings, mode=mode)
        if found is not None:
            return found, ""
        report = butler_harness.backup_report(state, apps, settings)
        if report["issue"]:
            return None, report["words"]
        looked = "；".join(f"{pool_rules.route_words(*route)} {scheduler_failover.why_words(why)}" for route, why in tried.items())
        return None, looked or (NO_OTHER if report["ready"] else NO_BACKUP)
    pool = butler_settings.load(state).worker_failover
    if not pool.enabled:
        return None, POOL_OFF
    if pool_rules.unfit(state, record, topic):
        return None, NO_ROUTE
    behind = sum(int(job.job_id) != int(record["job_id"]) for job in topics.runtime.jobs.topic_jobs(topic_id, chat))
    if behind:  # The topic would be busy still when this turn ends, and a busy one keeps its model (worker_failover.py go_on).
        return None, QUEUED_BEHIND.format(count=behind)
    candidates = pool_rules.candidates_for(pool, harness, model, state_dir=state)
    if not candidates:
        return None, NO_ROUTE
    target, why = worker_failover.pick_candidate(topics, state, record, candidates, now, mode)
    return (pool_rules.triple(target), "") if target is not None else (None, worker_failover.trouble_words(why))


def _backup_shown(topics, state_dir, record, now) -> tuple:
    """``backup_for`` as the page shows it, judged at most once in KEPT_SECONDS a turn, by what the Bridge knows already: a sync
    pass waits on no check of a sign-in or a program."""
    key = (str(state_dir), record["key"])
    known = _kept.get(key)
    if known is None or now >= known[0]:
        for old in [each for each, (until, _) in list(_kept.items()) if now >= until]:
            _kept.pop(old, None)  # The turns that ended since.
        known = _kept[key] = (now + KEPT_SECONDS, backup_for(topics, state_dir, record, now, mode="fast"))
    return known[1]


def view(env, state_dir, record, activity, now) -> dict | None:
    """``progress.silence`` of the running turn of job ``record`` (``activity``: app/web/web_turns.py ``live_activity`` of it): what
    core/first_output.py ``silence`` says, the route it asked (``route``), and ``backup`` (its label) or ``backup_why``;
    ``switching`` once 切备用重试 was asked. None for a turn that is not silent."""
    health = getattr(env.runtime, "availability_health", None) or {}
    found = first_output.silence(record, answered="first_output" in activity or bool(activity.get("has_steps")),
                                 activity_at=activity.get("last_activity_at"), observations=health.get("observations"), now=now)
    if found is None:
        return None
    found["route"] = pool_rules.route_words(str(record.get("backend") or ""), str(record.get("model") or ""))
    if record.get(first_output.SWITCH):
        found["switching"] = True
    elif found["switchable"]:
        backup, why = _backup_shown(env.topics, state_dir, record, now)
        if backup is not None:
            found["backup"] = worker_failover.label_of(backup)
        else:
            found["backup_why"] = why
    return found


def ask(env, state_dir, record, activity, op_id: str) -> str:
    """The owner's 切备用重试 of the running turn of job ``record``: what it says; ValueError when nothing was done (it answered
    meanwhile, no backup can take it, or its process cannot be reached)."""
    topics, now = env.topics, time.time()
    found = view(env, state_dir, record, activity, now)
    if found is None or not found["switchable"]:
        raise ValueError(ANSWERED if found is None else found["words"] + "，换模型帮不上")
    if found.get("switching"):
        return "已经在切备用模型了"
    backup, why = backup_for(topics, state_dir, record, now)
    if backup is None:
        raise ValueError(f"没有切备用：{why}")
    app, chat = topics.apps[record["backend"]], str(record.get("chat_id") or "")
    asked = {"at": now, "by": str(topics.runtime.access.owner_id() or "")}
    if update_job_record_if(state_dir, record["key"], lambda r: r.get("status") == "running" and not r.get(first_output.SWITCH),
                            **{first_output.SWITCH: asked}) is None:
        raise ValueError("这一轮已经结束，没有切备用")
    message = f"silent-switch-{op_id or record['job_id']}"
    remember_topic_message(Path(state_dir), record["topic_id"], chat, message)
    ctx = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": message})
    # ``by`` the page: whatever becomes of it is said there, never by a message in the topic's Feishu chat.
    action = {"kind": JOB_STOP_ACTION_KIND, "job_id": str(record["job_id"]), "message_id": str(record.get("message_id") or ""),
              "silence": "1", "by": "web"}
    click = {"chat_id": chat, "message_id": message, "event_id": message, "operator_id": asked["by"], "action_value": action}
    try:
        sent = runner_ipc.forward_card_action(topics.runtime, ctx, click, action)
    except OSError as exc:  # Its runner's inbox could not be written.
        topics.runtime.log(f"silent switch not sent job=#{record['job_id']}: {type(exc).__name__}: {exc}")
        sent = False
    if not sent:
        job = topics.runtime.jobs.find(int(record["job_id"]), action["message_id"])
        if job is None or job.detached_run_dir is not None:  # Its own process has the turn, or none does: nothing here ends it.
            update_job_record_if(state_dir, record["key"], lambda r: bool(r.get(first_output.SWITCH)), **{first_output.SWITCH: None})
            raise ValueError(UNREACHED)
        app.controls.cancel_reply_job_from_card(ctx, action, chat, message, operator=asked["by"])
        if not (find_job_record(state_dir, record["key"]) or {}).get(first_output.SWITCH):
            raise ValueError(ANSWERED)
    topics.runtime.log(f"silent switch asked job=#{record['job_id']} stage={found['stage']} -> {backup['harness']}:{backup['model']}")
    return ASKED.format(name=worker_failover.label_of(backup))
