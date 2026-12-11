"""A topic turn's checkpoint card sent back to the turn once before the owner sees it (问题卡退回, core/question_gate.py):
the job runs its backend a second time on the same native session, told what to fix, and the second reply and card take
the first ones' place. Its first reply is never lost: it stays the job's saved candidate until the second run has a reply
of its own (``HeldReplies``), so a second run that fails, stops or never replies leaves the turn as the first run ended it.

- ``due``: the Bounce of a turn's card, None when it goes as it is: only an ordinary topic's turn (not the butler's or a
  lead's, whose cards come from project_ask and are checked there; not a 代答 topic, which never asks), once a job, after
  a first run that completed with a reply it may resume from, with no native question of its own still open.
- ``rerun``: the second run, its line on the task card, and what came of it on the job's record
  (core/question_gate.py ``FIELD``: REPLACED, KEPT, FAILED or SKIPPED).
- ``HeldReplies``: the second run's verified-reply callback. Its run starts at the store's generation
  (core/reply_state.py START_GENERATION) and holds back its leading None notifications, replaying them just before its
  first reply: until then the first reply is still the store's candidate at its own generation.

Rule 5 holds: whichever reply goes out is the one a run verified and the turn's end authorizes (app/turns/turn_settle.py).
"""
from __future__ import annotations

import dataclasses
from pathlib import Path

from covey.app.turns.leftovers import stop_task_leftovers
from covey.core import question_gate
from covey.core.checkpoint import needs_owner, normalize_questions, question_summary, read_checkpoint
from covey.core.harness import RunInputs, RunRequest, normalize_run_result
from covey.core.jobs import upsert_job_record
from covey.core.reply_state import START_GENERATION
from covey.core.saved_results import current_generation
from covey.core.topics import proxy_topic

REPLACED, KEPT, FAILED, SKIPPED = "replaced", "kept", "failed", "skipped"
# A context's options that a turn takes once (a ↩️ 回退's point to resume at, a compaction before it): the second run
# goes on from where the first one ended.
ONCE = ("resume_at", "rewind_token", "compact_first")
NOTE_KEY = "bridge-question-bounce"


class HeldReplies:
    """The second run's verified-reply callback: ``publish`` (the job's) gets nothing until the run's first reply, then the
    None notifications held so far, then each call as it comes. ``start``: the generation the run started at."""

    def __init__(self, publish, start: int) -> None:
        self.publish, self.start = publish, start
        self.held = 0
        self.flushed = False

    def __call__(self, reply):
        if self.flushed:
            return self.publish(reply)
        if reply is None:
            self.held += 1
            return None
        if getattr(reply, "generation", None) != self.start + self.held:
            # A Harness that does not start at START_GENERATION: its reply is refused and the first one stays.
            raise ValueError("退回后的回复与保存结果的周期不匹配")
        for _ in range(self.held):
            self.publish(None)
        self.flushed = True
        return self.publish(reply)


def due(runs, ctx, job, session_id, result):
    """The Bounce of the card ``result``'s turn leaves in its checkpoint (core/question_gate.py check), None when it goes as it
    is or may not be sent back here. ``session_id``: the session the turn started from (None: a new one)."""
    outcome = result.outcome
    if (job.question_bounce or not job.checkpoint_path or runs.lead_turn(ctx, job) or runs.slim(ctx, job) or proxy_topic(ctx)
            or result.is_error or result.public_reply is None or not result.session_id or outcome is None
            or outcome.status != "completed" or not outcome.resume_allowed
            or job.cancel_event.is_set() or job.interrupted):
        return None
    cp = read_checkpoint(Path(job.checkpoint_path))
    if not needs_owner(cp) or runs.questions.has_open_native_questions(ctx, job.job_id):
        return None
    try:
        questions = normalize_questions(cp.get("questions"), question_summary(cp))
    except ValueError:
        return None
    return question_gate.check(questions, reply=result.text, request=job.user_text, first_turn=session_id is None)


def rerun(runs, ctx, job, first, bounce, progress_callback, callbacks, instructions):
    """The job's second run on ``first``'s session, told ``bounce``'s prompt; the result the turn ends with: the second's when
    it completed with a reply, else the first's while the second never replaced its reply, else the second's."""
    job.question_bounce = {"reasons": list(bounce.reasons)}
    backend = job.result_backend or runs.harness.spec.name
    try:
        start = current_generation(ctx, job, backend)
    except (OSError, ValueError) as exc:
        runs.runtime.log(f"question bounce of job=#{job.job_id} skipped: {type(exc).__name__}")
        return _settled(ctx, job, first, SKIPPED, runs.runtime.log)
    runs.runtime.log(f"question bounce job=#{job.job_id} reasons={','.join(bounce.reasons)} generation={start}")
    runs._bridge_note(ctx, job, NOTE_KEY, bounce.note)
    held = HeldReplies(callbacks.verified_reply, start)
    options = {key: value for key, value in ctx.options.items() if key not in ONCE}
    request = RunRequest(dataclasses.replace(ctx, options={**options, START_GENERATION: start}), bounce.prompt(),
                         first.session_id, progress_callback, dataclasses.replace(callbacks, verified_reply=held),
                         RunInputs(job.cancel_event, job.checkpoint_path, (), job.bridge_run_id), instructions)
    try:
        second = normalize_run_result(runs.harness.backend.run(request))
    except Exception as exc:  # noqa: BLE001 - a stop (JobCancelled) too: the first reply stands while the second never replaced it
        if held.flushed:
            raise
        runs.runtime.log(f"question bounce of job=#{job.job_id} ended without a reply: {type(exc).__name__}")
        return _settled(ctx, job, first, KEPT, runs.runtime.log)
    finally:
        stop_task_leftovers(runs.runtime, runs.interaction, ctx, job)
    outcome = second.outcome
    if (second.public_reply is not None and not second.is_error and outcome is not None
            and outcome.status == "completed"):
        return _settled(ctx, job, second, REPLACED, runs.runtime.log)
    if not held.flushed:
        return _settled(ctx, job, first, KEPT, runs.runtime.log)
    return _settled(ctx, job, second, FAILED, runs.runtime.log)


def _settled(ctx, job, result, how, log):
    """``result``, with what came of the bounce on the job (its ``question_bounce``) and its record."""
    job.question_bounce = {**job.question_bounce, "how": how}
    try:
        upsert_job_record(ctx.state_dir, job.message_id, **{question_gate.FIELD: job.question_bounce})
    except (OSError, ValueError) as exc:
        log(f"question bounce of job=#{job.job_id} not recorded: {type(exc).__name__}")
    return result
