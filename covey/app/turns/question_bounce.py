"""A topic turn's checkpoint card sent back to the turn once before the owner sees it (问题卡退回, core/question_gate.py):
the job runs its backend a second time on the same native session, told what to fix, and the second reply and card take
the first ones' place. Its first reply is never lost: it stays the job's saved candidate until the second run has a reply
of its own (``HeldReplies``), so a second run that fails, stops or never replies leaves the turn as the first run ended it.

- ``due``: the Bounce of a turn's reply or card, None when it goes as it is: checks checkpoint question cards for
  ordinary topics (leads' cards come from project_ask and are checked there), and runs the unified plain-text
  dangling-question check (``question_gate.check_plain_reply``) across ordinary topics, owner-present project leads,
  and the butler when no card/question was issued (skipping 代答, CONSULT, group quiet skips, and silent wakes), once
  per job after a completed resumable first run.
- ``rerun``: the second run, its line on the task card, and what came of it on the job's record
  (core/question_gate.py ``FIELD``: REPLACED, KEPT, FAILED or SKIPPED). When the first reply stays (``_kept``), so does the
  card it came with, and the session is kept for the next turn only if the second run ended cleanly.
- ``HeldReplies``: the second run's verified-reply callback. Its run starts at the store's generation
  (core/reply_state.py START_GENERATION) and holds back its leading None notifications, replaying them just before its
  first reply: until then the first reply is still the store's candidate at its own generation. A reply from another
  session than the first run's (a Harness that could not resume it) is refused.

Rule 5 holds: whichever reply goes out is the one a run verified and the turn's end authorizes (app/turns/turn_settle.py).

The second run is not the card's alone: a working turn's reply sent back for what it says that is not so (实查退回,
app/turns/fact_bounce.py) runs the same way, its own ``Kind`` saying where what came of it is kept. A turn is sent back
once at most, for one or the other (``resumable`` is what both ask first).
"""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from pathlib import Path

from covey.app.project import cross_turn, project_end, project_loop
from covey.app.turns.leftovers import stop_task_leftovers
from covey.core import devices, question_gate, schedules, state_router, turn_source
from covey.core.checkpoint import needs_owner, normalize_questions, question_summary, read_checkpoint
from covey.core.harness import CONSULT, TOOL_LIMIT, RunInputs, RunRequest, normalize_run_result
from covey.core.jobs import find_job_record, upsert_job_record
from covey.core.locks import resource_lock
from covey.core.reply_state import START_GENERATION
from covey.core.saved_results import current_generation
from covey.core.session_guard import finish_native_session
from covey.core.state import write_private_text
from covey.core.topics import proxy_topic
from covey.state import client as state_client

REPLACED, KEPT, FAILED, SKIPPED = "replaced", "kept", "failed", "skipped"
# A context's options that a turn takes once (a ↩️ 回退's point to resume at, a compaction before it): the second run
# goes on from where the first one ended.
ONCE = ("resume_at", "rewind_token", "compact_first")
NOTE_KEY = "bridge-question-bounce"


@dataclass(frozen=True)
class Kind:
    """What a second run is for: ``field``, the job's attribute and its record's field that say why and what came of it
    ({"reasons", "how"}); ``note_key``, its line on the task card (Runs._bridge_note); ``name``, in the log."""

    field: str
    note_key: str
    name: str


QUESTION = Kind(question_gate.FIELD, NOTE_KEY, "question bounce")


class HeldReplies:
    """The second run's verified-reply callback: ``publish`` (the job's) gets nothing until the run's first reply, then the
    None notifications held so far, then each call as it comes. ``start``: the generation the run started at; ``session``:
    the first run's session, the only one a reply may come from (a Harness that opened a new one answers without the turn
    it was told to fix). ``flushed``: the store was touched, from the first replayed notification on."""

    def __init__(self, publish, start: int, session: str) -> None:
        self.publish, self.start, self.session = publish, start, session
        self.held = 0
        self.flushed = False

    def __call__(self, reply):
        if self.flushed:
            return self.publish(reply)
        if reply is None:
            self.held += 1
            return None
        if getattr(reply, "generation", None) != self.start + self.held or getattr(reply, "session_id", None) != self.session:
            # A Harness that does not start at START_GENERATION, or a new session: refused, and the first reply stays.
            raise ValueError("退回后的回复与保存结果的周期或会话不匹配")
        self.flushed = True
        for _ in range(self.held):
            self.publish(None)
        return self.publish(reply)


def _already_bounced(ctx, job, log) -> bool:
    """Whether this job already bounced once (in memory or on disk from an in-turn MCP/native refusal)."""
    if job.question_bounce or job.fact_bounce or job.handoff_bounce:
        return True
    ref = str(getattr(job, "message_id", "") or "") or str(getattr(job, "job_id", "") or "")
    if not ref:
        return False
    try:
        record = find_job_record(ctx.state_dir, ref)
    except (OSError, ValueError) as exc:
        log(f"question bounce disk check failed job=#{job.job_id}: {type(exc).__name__}")
        return False
    qb = record.get(question_gate.FIELD) if isinstance(record, dict) else None
    return isinstance(qb, dict) and qb.get("how") == "refused"


def _base_resumable(runs, ctx, job, result) -> bool:
    """Whether ``result``'s turn can run a once-per-turn bounce on the same session (excluding CONSULT, PROXY, non-own
    delivery, errors, stopped runs, or turns that already bounced)."""
    outcome = result.outcome
    if (not job.checkpoint_path or proxy_topic(ctx)
            or ctx.options.get(TOOL_LIMIT) == CONSULT
            or not turn_source.behavior(job).own_delivery
            or result.is_error or result.public_reply is None
            or not result.session_id or outcome is None
            or outcome.status != "completed" or not outcome.resume_allowed
            or job.cancel_event.is_set() or job.interrupted):
        return False
    return not _already_bounced(ctx, job, runs.runtime.log)


def resumable(runs, ctx, job, result) -> bool:
    """Whether ``result``'s turn may be sent back here as an ordinary topic turn (used by fact_bounce and card checks;
    excludes the butler and project leads, and excludes 代答/CONSULT/already-bounced turns)."""
    return (_base_resumable(runs, ctx, job, result)
            and not runs.lead_turn(ctx, job) and not runs.slim(ctx, job))


def _role_and_target(runs, ctx, job) -> tuple[str, str]:
    """(role key for stats, Bounce.prompt target) for ``job`` across topic, project lead, and butler."""
    if runs.lead_turn(ctx, job):
        return "lead", question_gate.LEAD
    if runs.slim(ctx, job):
        return "butler", question_gate.BUTLER
    return "topic", question_gate.CHECKPOINT


def silent_wake(ctx, job, cp: dict, is_lead: bool) -> bool:
    """Whether ``job`` is a silent/background wake-up or internal cross-project consultation with no owner present."""
    if is_lead:
        if project_loop.woken(ctx.state_dir, job):
            return True
        direct = cross_turn.anchor(job)
        if direct.get("back") is True and not direct.get("owner_present") and not project_loop.present(ctx.state_dir, job):
            return True
        if project_end.ended_lead(ctx.state_dir, job.topic_id or ctx.topic_id):
            return True
        return False
    if schedules.is_quiet_job(ctx.state_dir, job) and not schedules.notify_user(cp):
        return True
    return turn_source.kind(job) == turn_source.BRIDGE_WAKE and cp.get("unchanged") is True


def _has_turn_question(runs, ctx, job, cp: dict) -> bool:
    """Whether this turn already carries any pending question card, native question, checkpoint questions, or project_ask."""
    if needs_owner(cp) or bool(cp.get("questions")):
        return True
    if (getattr(job, "native_question_deferred", False)
            or getattr(job, "native_question_active", False)
            or getattr(job, "paused_question_delivery", None) is not None):
        return True
    return bool(runs.questions.has_open_native_questions(ctx, job.job_id))


def due(runs, ctx, job, session_id, result):
    """The Bounce of ``result``'s turn: either a checkpoint card check (ordinary topics with ``needs_owner``) or the
    unified plain-text dangling-question check (ordinary topics, owner-present project leads, and the butler when the
    turn has no question card). Returns None when the reply goes out as it is."""
    if not _base_resumable(runs, ctx, job, result):
        return None
    cp = read_checkpoint(Path(job.checkpoint_path))
    is_lead = runs.lead_turn(ctx, job)
    is_slim = runs.slim(ctx, job)
    if not is_lead and not is_slim and needs_owner(cp):
        if runs.questions.has_open_native_questions(ctx, job.job_id):
            return None
        try:
            questions = normalize_questions(cp.get("questions"), question_summary(cp))
        except ValueError:
            return None
        return question_gate.check(questions, reply=result.text, request=job.user_text, first_turn=session_id is None)
    if silent_wake(ctx, job, cp, is_lead):
        return None
    has_q = _has_turn_question(runs, ctx, job, cp)
    return question_gate.check_plain_reply(result.text, has_questions=has_q)


def rerun(runs, ctx, job, first, bounce, progress_callback, callbacks, instructions, kind=QUESTION):
    """The job's second run on ``first``'s session, told ``bounce``'s prompt (a question_gate.Bounce, or ``kind`` another's
    with the same ``reasons``, ``prompt()`` and ``note``); the result the turn ends with: the second's when it completed
    with a reply (``REPLACED``); the second's too when it replied and then failed, or asked a native question of its own
    (``FAILED``); else the first's (``KEPT``, ``_kept``)."""
    role, target = _role_and_target(runs, ctx, job)
    is_plain = kind is QUESTION and question_gate.PLAIN_ASK in bounce.reasons
    initial = {"reasons": list(bounce.reasons), **({"role": role} if is_plain else {})}
    setattr(job, kind.field, initial)
    log = runs.runtime.log
    backend = job.result_backend or runs.harness.spec.name
    try:
        start = current_generation(ctx, job, backend)
        # Put back when the first reply stays (``_kept``); in DB mode a row of the database.
        saved = state_router.read_text(job.checkpoint_path)
    except (OSError, ValueError, state_client.Refused) as exc:
        log(f"{kind.name} of job=#{job.job_id} skipped: {type(exc).__name__}")
        return _settled(ctx, job, first, SKIPPED, log, kind, {"card_added": False} if is_plain else None)
    if is_plain:
        try:
            # Record before rerun so in-turn project_ask / native_questions enforce once-per-turn across processes.
            upsert_job_record(ctx.state_dir, job.message_id, **{kind.field: initial})
        except (OSError, ValueError) as exc:
            log(f"{kind.name} pre-record of job=#{job.job_id} failed: {type(exc).__name__}")
    log(f"{kind.name} job=#{job.job_id} reasons={','.join(bounce.reasons)} generation={start}")
    try:
        runs._bridge_note(ctx, job, kind.note_key, bounce.note)
    except Exception as exc:  # noqa: BLE001 - only the card's line: the turn goes on
        log(f"{kind.name} note of job=#{job.job_id} not shown: {type(exc).__name__}")
    claims = set(job.native_session_claims)
    held = HeldReplies(callbacks.verified_reply, start, first.session_id)
    options = {key: value for key, value in ctx.options.items() if key not in ONCE}
    # A device's seed is the checkpoint as it is now, with the card the first run wrote (core/devices.py spawn_extras).
    again = devices.spawn_extras(dataclasses.replace(ctx, options={**options, START_GENERATION: start}), job.checkpoint_path)
    # The turn a ↩️ 回退 drops starts at the first run's prompt: the second's is not recorded over it (app/launch/rewind.py).
    told = dataclasses.replace(callbacks, verified_reply=held, event=lambda name, data, control: (
        None if name == "prompt_read" else callbacks.event(name, data, control)))
    prompt_text = bounce.prompt(target) if kind is QUESTION else bounce.prompt()
    request = RunRequest(again, prompt_text, first.session_id, progress_callback, told,
                         RunInputs(job.cancel_event, job.checkpoint_path, (), job.bridge_run_id), instructions)
    try:
        second = normalize_run_result(runs.harness.backend.run(request))
    except Exception as exc:  # noqa: BLE001 - a stop (JobCancelled) too: the first reply stands while the second never replaced it
        if held.flushed:
            raise
        log(f"{kind.name} of job=#{job.job_id} ended without a reply: {type(exc).__name__}")
        return _settled(ctx, job, _kept(ctx, job, first, None, saved, claims, backend, log), KEPT, log, kind,
                        {"card_added": False} if is_plain else None)
    finally:
        stop_task_leftovers(runs.runtime, runs.interaction, ctx, job)
    outcome = second.outcome
    if (second.public_reply is not None and not second.is_error and outcome is not None
            and outcome.status == "completed"):
        extra = ({"card_added": _has_turn_question(runs, ctx, job, read_checkpoint(Path(job.checkpoint_path)))}
                 if is_plain else None)
        return _settled(ctx, job, second, REPLACED, log, kind, extra)
    if held.flushed or job.native_question_deferred or runs.questions.has_open_native_questions(ctx, job.job_id):
        extra = ({"card_added": _has_turn_question(runs, ctx, job, read_checkpoint(Path(job.checkpoint_path)))}
                 if is_plain else None)
        return _settled(ctx, job, second, FAILED, log, kind, extra)
    return _settled(ctx, job, _kept(ctx, job, first, second, saved, claims, backend, log), KEPT, log, kind,
                    {"card_added": False} if is_plain else None)


def _kept(ctx, job, first, second, saved, claims, backend, log):
    """``first`` to end the turn with after a second run that never replaced its reply (``second``: its result, None when
    it raised): the checkpoint as the first run left it (the card that goes with that reply), a session the second run
    opened let go, and the first session kept for the next turn only when the second run ended cleanly (identity and
    cleanup confirmed, not stopped): else, as after any run that did not, the next turn opens a new one."""
    with resource_lock("checkpoint", Path(job.checkpoint_path)):
        write_private_text(Path(job.checkpoint_path), saved)
    for sid in sorted(set(job.native_session_claims) - claims):
        try:
            finish_native_session(ctx, backend, sid, job.bridge_run_id, False)
        except Exception as exc:  # noqa: BLE001 - its claim is dropped below either way; the guard keeps it blocked
            log(f"second run of job=#{job.job_id}: session {sid} not let go: {type(exc).__name__}")
        job.native_session_claims.discard(sid)
    done = second.outcome if second is not None else None
    clean = (done is not None and done.identity_confirmed and done.cleanup_confirmed and done.status != "unknown"
             and not job.cancel_event.is_set() and not job.interrupted)
    if clean or first.outcome is None:
        return first
    return dataclasses.replace(first, outcome=dataclasses.replace(first.outcome, resume_allowed=False))


def _settled(ctx, job, result, how, log, kind, extra=None):
    """``result``, with what came of the second run on the job (its ``kind.field``) and its record."""
    done = {**getattr(job, kind.field), "how": how, **(extra or {})}
    setattr(job, kind.field, done)
    try:
        upsert_job_record(ctx.state_dir, job.message_id, **{kind.field: done})
    except (OSError, ValueError) as exc:
        log(f"{kind.name} of job=#{job.job_id} not recorded: {type(exc).__name__}")
    return result
