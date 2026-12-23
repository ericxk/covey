"""Stopping a topic: the one way the web page's 停止, a card's 停止 (the task's own or its 派发卡's), a stop word, the butler's topic_stop
and a lead's project_topic_stop all take, so the topic is left the same whichever the owner used.

A stop is two things. The tasks are asked to stop (app/project/project_clicks.py ``stop_task``: sent on to the task runner that has the
task, as its card's click is). Then what would hold the topic open or wake it again is put away (``clear``): the questions that wait for
the owner and the turns waiting on them, the launch cards not started yet, the automatic retries and 到点回来看 to come, and the
collaborations waiting on this topic. A card's click once did only the first, so a topic stopped in Feishu still stood in 等你, or went
on by itself with a retry, while the same topic stopped on the page did not.

Not a stop of the topic, and so without ``clear``: taking a queued message back, 停这一轮 of a project's lead, 停止专项 (its topics stay
as they are for a 继续), 停止本轮并切换 (app/binding_switch.py ``stop_jobs``), the owner's recall of a message, and a group member's click
(the questions are the owner's). tests/test_structure.py keeps the steps of ``clear`` from being called one by one elsewhere."""
from __future__ import annotations

from dataclasses import dataclass

from covey.app import binding, binding_switch
from covey.app.project import project_clicks
from covey.app.runtime import ended_in_runner, job_stage
from covey.core.jobs import topic_job_records
from covey.core.store import directory_store

NOTE = "你停了这个话题"  # On the cards a stop made in Feishu puts away (cards/question_cards.py CANCEL_REASONS ``owner_stop``).
GROUP_NOTE = "停了这个话题"  # The same in a group's topic, whose cards name who (core/by_line.py).


@dataclass(frozen=True)
class Cleared:
    """What ``clear`` put away, counted: questions (or turns waiting on one), launch cards, wake-ups to come, collaboration asks."""
    questions: int = 0
    launches: int = 0
    wakeups: int = 0
    asks: int = 0


def waiting(state_dir, topic, chat) -> int:
    """How many questions (or, when more, turns waiting on one) of ``topic`` wait for the owner."""
    asked = sum(1 for _, row in directory_store(state_dir / "questions").query(topic_id=topic, chat_id=chat)
                if row.get("status") in binding.OPEN_FOR_THE_OWNER)
    held = sum(1 for row in topic_job_records(state_dir, topic, chat_id=chat)
               if row.get("status") == "waiting_user" and row.get("key"))
    return max(asked, held)


def clear(env, app, ctx, chat, *, by, reason, note) -> Cleared:
    """Put away what would hold the topic of ``ctx`` open or wake it after its stop. ``by``: who stopped it (core/jobs.py
    STOP_SOURCES); ``reason``: the questions' ``cancel_reason``; ``note``: what the cards and the waiting turns say of it. Counted
    first where the step says nothing itself. Takes no lock across the steps."""
    from covey.app.launch.launch import close_open_launches  # Imports the launch cards' app, which imports this package's callers.

    questions = waiting(ctx.state_dir, ctx.topic_id, chat)
    if questions:
        binding.retire_open_questions(env.topics, app, ctx, chat, reason=reason, job_status="cancelled", by=by, message=note)
    return Cleared(questions=questions, launches=close_open_launches(ctx, chat, env.messenger, note),
                   wakeups=binding_switch.put_off(env, app, ctx, chat),
                   asks=env.collab.stop_topic(ctx, chat, ctx.topic_id, by=by) if env.collab is not None else 0)


def stop(env, app, ctx, chat, *, by, reason, note, event_id, why="", jobs=None) -> tuple:
    """(tasks asked to stop, ``Cleared``) of stopping the topic of ``ctx``: ``jobs`` of it, or every one queued or running when None.
    ``event_id`` names this stop, its tasks' numbers after it; ``why`` goes into the tasks' records."""
    jobs = env.runtime.jobs.open_in_topic(ctx.topic_id, chat) if jobs is None else jobs
    for job in jobs:
        project_clicks.stop_task(app.controls, ctx, ctx.topic_id, chat, job, f"{event_id}-{job.job_id}", by=by, why=why)
    return len(jobs), clear(env, app, ctx, chat, by=by, reason=reason, note=note)


def words(env, chat) -> dict:
    """``reason`` and ``note`` of a stop the owner made in Feishu, by a card or a word: a group's cards name who stopped it."""
    if chat == env.runtime.access.owner_space():
        return {"reason": "owner_stop", "note": NOTE}
    return {"reason": "owner_stop_group", "note": GROUP_NOTE}


def by_word(env, app, ctx, chat, sender, event_id) -> int:
    """A stop word that stops the topic of ``ctx``: its queued and running tasks, how many, and with them, when ``sender`` is the owner,
    what waits in it. A topic with no such task is left as it is: the word was said of another, or of nothing."""
    if not env.runtime.jobs.open_in_topic(ctx.topic_id, chat):
        return 0
    if not env.runtime.access.is_owner(sender):
        return project_clicks.stop_tasks(app.controls, ctx, [ctx.topic_id], chat, event_id, by="word")
    return stop(env, app, ctx, chat, by="word", event_id=event_id, **words(env, chat))[0]


def stops_topic(runtime, topic, chat, job_id) -> bool:
    """Whether a click on 停止 of task ``job_id`` stops ``topic``: the task is at work (``job_stage``), not queued behind another
    (that takes a message back) nor ended."""
    return any(str(job.job_id) == str(job_id or "") and job_stage(job) != "queued"
               for job in runtime.jobs.open_in_topic(topic, chat))


def still_unstopped(runtime, state_dir, topic, chat, job_id) -> bool:
    """Whether task ``job_id`` is still open in ``topic``, at work and with no stop requested on it yet."""
    for job in runtime.jobs.open_in_topic(topic, chat):
        if str(job.job_id) == str(job_id or ""):
            return not (job.cancel_event.is_set() or getattr(job, "cancelled_before_start", False)
                        or ended_in_runner(runtime, state_dir, job))
    return False
