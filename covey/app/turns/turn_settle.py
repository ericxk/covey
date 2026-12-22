"""How a finished turn ended, settled before anything is delivered (rule 5's core): ``settle_turn`` checks the
backend's execution facts, authorizes a verified public reply, protects or records the native session and sets the
``TurnResult``'s status and text. app/turns/worker.py runs it and delivers the result (TurnDelivery)."""
from __future__ import annotations

import dataclasses
from dataclasses import replace
from pathlib import Path
from typing import Any

from covey.app.availability import observe
from covey.core import agent_command, group_reply, turn_source
from covey.core.checkpoint import needs_owner, read_checkpoint
from covey.core.harness import JobCancelled
from covey.core.jobs import harness_of
from covey.core.butler import is_butler_topic, is_lead, traits_of, worded
from covey.core.butler_tracks import owner_stop_drops_reply
from covey.core.result import INCOMPLETE_STATUS, STATUS_MESSAGES
from covey.core.saved_results import (authorize_verified_reply, mark_paused_question_delivery,
                                               observe_verified_reply)
from covey.core.topics import proxy_topic


@dataclasses.dataclass
class TurnResult:
    """How one turn ended, settled before its result is delivered."""

    status: str = "done"
    status_message: str = "任务完成"
    final_text: str = ""
    allow_resume: bool = False
    session_finalized: bool = False
    verified_delivery: Any = None
    verified_outcome: Any = None
    outcome: Any = None  # The backend's ExecutionOutcome as settled, when it gave one.
    limit: Any = None  # What a limit or fault said of itself (RunResult.limit): its reset, the rows it came as.
    failure_detail: str = ""  # The backend's own words for a failure (RunResult.failure_detail): a refusal's who and what.
    failure_said: str = ""  # What the Harness itself said of the failure (RunResult.backend_said), shown in 技术详情.
    failure_error_id: str = ""  # The failed request's id (RunResult.backend_error_id), 技术详情's 报错号.
    quiet_skip: bool = False  # Group turn settled quietly without posting to the chat.
    quiet_skip_reason: str = ""


def settle_turn(turn, result, ctx, job, *, sessions, session_id, revision, runtime, prefix):
    """Settle how the turn ended from the backend's ``result``: check its execution facts, authorize
    a verified public reply, protect or record the native session, and set ``turn``'s status and
    text. Raises what the job's handlers turn into a failed or stopped turn; ``turn`` keeps
    whether the session was already finalized."""
    try:
        reply, is_error, outcome, claimed_roots = _turn_facts(turn, result, job, session_id=session_id)
        if result.public_reply is not None and outcome is not None:
            outcome, reply = _authorize_public_reply(turn, result, ctx, job, outcome, reply, sessions=sessions,
                                                     session_id=session_id, revision=revision)
        else:
            _finalize_without_public_reply(turn, result, ctx, job, reply, claimed_roots, sessions=sessions,
                                           session_id=session_id, revision=revision)
        _settle_status(turn, result, job, outcome, reply, is_error, ctx=ctx, runtime=runtime)
    finally:
        _observe_route(turn, result, ctx, job, runtime=runtime, prefix=prefix)


def _observe_route(turn, result, ctx, job, *, runtime, prefix):
    """Keep how the turn's route did (app/availability.py ``observe``), of a turn that raised as well. A turn let pass in
    silence did answer: ``output_missing`` is how the backend says that its model wrote nothing."""
    if result.refused_before_start:  # The Harness was never asked: nothing of its route to observe.
        return
    failed = result.is_error and not turn.quiet_skip
    error = result.outcome.error_code if result.outcome else 'root_failed' if failed else ''
    try:
        observe(ctx, harness_of(job, job.result_backend or prefix), job.model, status='failed' if failed else 'responded',
                error='' if turn.quiet_skip else error)
    except OSError:
        runtime.log('backend availability observation could not be saved')


def _turn_facts(turn, result, job, *, session_id):
    """Check the backend's execution facts and whether its native session may be resumed (sets
    ``turn.allow_resume``). Returns (reply, is_error, outcome, claimed root sessions)."""
    reply, new_session_id, is_error = result.text, result.session_id, result.is_error
    job.session_id = new_session_id or session_id
    outcome = result.outcome
    if result.public_reply is not None and outcome is None:
        raise ValueError("公开回复缺少独立执行事实")
    # A SIGTERM after the backend finished (``finished_before``) leaves the turn as it ended.
    if job.cancel_event.is_set() and not job.interrupted:
        if getattr(job, "loop_stop", None):
            raise JobCancelled("触发防死循环保护，任务已停止")
        if outcome is None or result.public_reply is None:
            raise JobCancelled("任务已停止")
        if outcome.status == "cancelled" and owner_stop_drops_reply(job.topic_id, job.chat_id, job.cancel_requested_by):
            # The backend kept the last complete reply of a turn that waited for background tasks (多路并行): the
            # owner stopped the task, so nothing is delivered.
            raise JobCancelled("任务已停止，不再发送后台等待中的回复")
        outcome = replace(outcome, status="cancelled", error_code="cancelled", resume_allowed=False)
    turn.allow_resume = (not is_error) if outcome is None else outcome.resume_allowed
    if outcome is not None and turn.allow_resume and (is_error or result.public_reply is None
            or not outcome.reply_fingerprint or outcome.reply_fingerprint != result.public_reply.fingerprint
            or result.public_reply.session_id != new_session_id):
        raise ValueError("原生续接缺少匹配的已验证根回复")
    claimed_roots = set(job.native_session_claims)
    claimed_roots.update(sid for sid in (session_id, new_session_id) if sid)
    if turn.allow_resume and len(claimed_roots) > 1:
        turn.allow_resume = False
        if outcome is not None:
            outcome = replace(outcome, status="failed", error_code="session_guard", resume_allowed=False)
        else:
            is_error = True
            reply = "本轮出现多个未确认的根会话，已禁止续接。"
    return reply, is_error, outcome, claimed_roots


def _authorize_public_reply(turn, result, ctx, job, outcome, reply, *, sessions, session_id, revision):
    """Authorize the backend's public reply and protect, then record, its native session.
    Returns (outcome, reply): the reply is the verified candidate's text once authorized."""
    new_session_id = result.session_id
    candidate = result.public_reply
    if not job.verified_result_key:
        observe_verified_reply(ctx, job, candidate.backend, candidate)
    # Keep the native identity blocked until the exact current candidate
    # has passed the persistent generation and authorization checks.
    protected = sessions.finalize_session_from_worker(ctx, job, session_id, new_session_id, revision, allow_resume=False,
                                                     clear_pointer=not turn.allow_resume)
    if not protected:
        outcome = replace(outcome, protection_confirmed=False, resume_allowed=False)
    authorized = authorize_verified_reply(ctx, job, candidate.backend, candidate, outcome)
    if not authorized:
        sessions.finalize_session_from_worker(ctx, job, session_id, new_session_id, revision, allow_resume=False)
        turn.session_finalized = True
        turn.allow_resume = False
        if outcome.status == "completed":
            raise ValueError("公开回复未满足最终发布条件")
    else:
        if turn.allow_resume:
            protected = sessions.finalize_session_from_worker(ctx, job, session_id, new_session_id, revision, allow_resume=True)
            if not protected:
                observe_verified_reply(ctx, job, candidate.backend, None)
                raise ValueError("原生会话保护未确认")
            sessions.record_session_from_worker(ctx, session_id, new_session_id, revision)
        turn.verified_delivery, turn.verified_outcome = candidate, outcome
        reply = candidate.text
        turn.session_finalized = True
    return outcome, reply


def _finalize_without_public_reply(turn, result, ctx, job, reply, claimed_roots, *, sessions, session_id, revision):
    """Protect or record the native session of a turn without a public reply to authorize; a paused
    native question keeps its session blocked for the answer."""
    new_session_id = result.session_id
    if turn.allow_resume and job.native_question_deferred:
        if len(claimed_roots) != 1 or not sessions.finalize_session_from_worker(ctx, job, session_id, new_session_id, revision, allow_resume=False):
            raise ValueError("原生问答会话保护未确认")
        mark_paused_question_delivery(ctx, job, job.result_backend, new_session_id,
                                      job.last_backend_control, reply)
        turn.allow_resume = False  # Only a confirmed answer may transfer this blocked SID.
    protected = sessions.finalize_session_from_worker(ctx, job, session_id, new_session_id, revision,
                                                     allow_resume=turn.allow_resume)
    if turn.allow_resume and not protected:
        raise ValueError("原生会话保护未确认")
    turn.session_finalized = True
    if turn.allow_resume and protected:
        sessions.record_session_from_worker(ctx, session_id, new_session_id, revision)


def _group_quiet_eligible(ctx, job, runtime) -> bool:
    chat = str(getattr(job, "chat_id", "") or "")
    topic_id = str(getattr(job, "topic_id", "") or "")
    if not chat or is_butler_topic(topic_id, chat) or is_lead(topic_id, chat):
        return False
    if not turn_source.behavior(job).own_delivery:
        return False
    if ctx is not None:
        if proxy_topic(ctx):
            return False
        state_dir = getattr(ctx, "state_dir", None)
        if state_dir is not None and topic_id and agent_command.answer_only(state_dir, topic_id):
            return False
    access = getattr(runtime, "access", None) if runtime is not None else None
    if access is not None:
        spaces_obj = getattr(access, "spaces", None)
        if spaces_obj is not None and chat in spaces_obj.personal_groups:
            return False
        proxy_fn = getattr(access, "proxy_chat", None)
        if callable(proxy_fn) and proxy_fn(chat):
            return False
        group_fn = getattr(access, "group", None)
        group_rec = group_fn(chat) if callable(group_fn) else {}
        if isinstance(group_rec, dict) and group_rec.get("deactivated_at"):
            return False
    else:
        group_fn, proxy_fn, spaces_obj, group_rec = None, None, None, {}
    if getattr(job, "group_card_hold", False) or getattr(job, "group_listen", False):
        return True
    if access is None:
        return False
    if access.active(chat):
        return True
    if not callable(group_fn) or not callable(proxy_fn) or spaces_obj is None:
        return False
    return bool(group_rec) and chat not in spaces_obj.personal_groups and not proxy_fn(chat)


def _settle_status(turn, result, job, outcome, reply, is_error, *, ctx=None, runtime=None):
    """Set ``turn``'s reply, status and final text from how the turn ended."""
    main = traits_of(job)  # The Bridge's own texts below say the butler's words (worded).
    cp = read_checkpoint(Path(job.checkpoint_path)) if getattr(job, "checkpoint_path", "") else {}
    has_question = bool(getattr(job, "paused_question_delivery", None)
                        or getattr(job, "native_question_deferred", False)
                        or getattr(job, "native_question_active", False))
    group_eligible = _group_quiet_eligible(ctx, job, runtime)
    # A turn that ended properly with nothing to say: every backend reports it as the failure ``output_missing``, its text
    # the words of that failure. One that broke off has a code of its own (process_exit, root_incomplete ...) and is said,
    # as is one whose processes or session are not known to be left in order.
    output_missing_no_reply = (
        outcome is not None and outcome.error_code == "output_missing" and result.public_reply is None
        and outcome.cleanup_confirmed and outcome.protection_confirmed
        and group_eligible and cp.get("no_reply") is True and not needs_owner(cp) and not has_question
    )
    held = result.public_reply is not None and turn.verified_delivery is None
    # A reply the run wrote but whose save was refused or failed (storage_failed) is not the job's saved candidate:
    # the turn says its failure as its task card does (core/failure.py), never that a saved reply waits to be sent.
    unsaved = held and job.verified_reply != result.public_reply
    if outcome is not None and (result.public_reply is None or unsaved):
        reply = worded(outcome.failure_reply(result.failure_detail), main)
    elif held:
        reply = worded("本轮没做完，公开回复已保存，但还不能发送；下次会开新会话接着做。", main)
    turn.outcome = outcome
    turn.failure_detail = str(getattr(result, "failure_detail", "") or "")
    turn.failure_said = str(getattr(result, "backend_said", "") or "")
    turn.failure_error_id = str(getattr(result, "backend_error_id", "") or "")
    turn.limit = getattr(result, "limit", None)
    if output_missing_no_reply:
        turn.status = "done"
        turn.quiet_skip = True
        turn.quiet_skip_reason = "checkpoint_no_reply"
        turn.status_message = "无需回复，已安静跳过"
        turn.allow_resume = False
        turn.final_text = f"{group_reply.NO_REPLY_MARK} {turn.quiet_skip_reason}"
    elif outcome is not None:
        turn.status = outcome.job_status
        turn.status_message = "任务完成" if turn.status == "done" else STATUS_MESSAGES.get(
            outcome.error_code, INCOMPLETE_STATUS)
        if outcome.policy_event is not None:
            turn.status_message = outcome.summary(result.failure_detail)
        if turn.verified_delivery is None and turn.status == "done":
            if not is_error and group_eligible and cp.get("no_reply") is True and not needs_owner(cp) and not has_question:
                turn.quiet_skip = True
                turn.quiet_skip_reason = "checkpoint_no_reply"
                turn.status_message = "无需回复，已安静跳过"
                reply = f"{group_reply.NO_REPLY_MARK} {turn.quiet_skip_reason}"
            else:
                turn.status, turn.status_message = "failed", "未取得可交付的完整公开回复"
        turn.final_text = reply
    else:
        if is_error:
            turn.status, turn.status_message = "failed", "后端调用失败"
        turn.final_text = reply
    if not is_error and group_eligible and turn.status == "done" and not getattr(turn, "quiet_skip", False):
        qs = group_reply.parse_no_reply(turn.final_text, cp, has_question=has_question)
        if qs.skip:
            turn.quiet_skip = True
            turn.quiet_skip_reason = qs.reason
            turn.status_message = "无需回复，已安静跳过"
    # Waits only when there is something to ask (core/checkpoint.py needs_owner): ``requires_user`` with no question at all
    # stood 等你 with no card to answer.
    if (not getattr(turn, "quiet_skip", False) and turn.status == "done"
            and (turn.allow_resume or job.paused_question_delivery is not None) and needs_owner(cp)):
        turn.status, turn.status_message = "waiting_user", worded("等待你在本话题回答", main)
