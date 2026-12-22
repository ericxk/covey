"""跨角色检查点权限结构化硬检退回与正文宣称磁盘核对观察器（复用 app/turns/question_bounce.py 退回链路）。

- Layer-1（``due``）：核对本轮检查点是否存在当前轮次无权发出的 ``collab_ask`` / ``ask_lead`` / ``ask_butler``，
  通过 ``question_bounce.rerun`` 退回一次，要求清除非法字段并修正正文，不依赖自然语言正则。
- Layer-2（``observe_unbacked``）：核对三角色磁盘结构化记录（检查点、``projects/<pid>.json`` 的 ``acted``、
  ``butler-asks/*.json``、``main-thread/opened/*.json``，绝不读 ``tool_trace``）；若正文强宣称已发起跨角色咨询/转交
  但磁盘无对应记录，仅写统计观察字段 ``handoff_claim_observe`` 与日志，不触发退回。
"""
from __future__ import annotations

from pathlib import Path

from covey.app.butler import butler_asks
from covey.app.collab import collab_flow
from covey.app.turns import question_bounce
from covey.core import butler_opened, handoff_gate, projects, state_router, turn_source
from covey.core.checkpoint import read_checkpoint
from covey.core.harness import CONSULT, TOOL_LIMIT
from covey.core.jobs import job_key, upsert_job_record
from covey.core.state import read_object
from covey.core.topics import proxy_topic

HANDOFF = question_bounce.Kind(handoff_gate.BOUNCE_FIELD, "bridge-handoff-bounce", "handoff bounce")
LEAD_SEND_ACTIONS = frozenset({"peer_send", "ask_butler", "start", "send", "fork", "answer", "escalate", "ask"})


def _topic_access_flags(runs, ctx, job) -> dict[str, bool | None]:
    access = getattr(getattr(runs, "runtime", None), "access", None)
    if access is None:
        return {"direct_collab": None, "direct_ask": None, "agent_chat_private": None, "topic_allowed": None}
    topic = str(getattr(job, "topic_id", "") or ctx.topic_id or "")
    chat = str(getattr(job, "chat_id", "") or "")
    return {
        "direct_collab": collab_flow.direct(job, access),
        "direct_ask": butler_asks.direct(job, access, ctx.state_dir),
        "agent_chat_private": bool(access.agent_chat(chat, group=False)),
        "topic_allowed": butler_asks.topic_ok(ctx.state_dir, topic, chat, access),
    }


def due(runs, ctx, job, result) -> handoff_gate.HandoffBounce | None:
    """Layer-1 structured checkpoint permission check for ordinary/member topics."""
    if (not question_bounce.resumable(runs, ctx, job, result)
            or runs.questions.has_open_native_questions(ctx, job.job_id)):
        return None
    cp = read_checkpoint(Path(job.checkpoint_path))
    if not handoff_gate.present_fields(cp):
        return None
    topic = str(getattr(job, "topic_id", "") or ctx.topic_id or "")
    chat = str(getattr(job, "chat_id", "") or "")
    flags = _topic_access_flags(runs, ctx, job)
    return handoff_gate.check_checkpoint_bounce(
        cp,
        state_dir=ctx.state_dir,
        topic_id=topic,
        chat_id=chat,
        job_record=job,
        **flags,
    )


def _has_butler_ask_record(state: Path, key: str) -> bool:
    """Whether ``butler-asks/`` holds a sent/sending record for ``key`` (including peer_send and ask_butler)."""
    if not key:
        return False
    for path in (butler_asks.record_path(state, key), butler_asks.lead_record_path(state, key)):
        if state_router.exists(path):
            rec = read_object(path)
            if rec and rec.get("state") in (*butler_asks.HANDED, "skipped_duplicate"):
                return True
    folder = state / butler_asks.FOLDER
    try:
        paths = state_router.json_paths(folder)
    except OSError:
        return False
    for path in paths:
        rec = read_object(path)
        if not rec:
            continue
        if rec.get("job_key") == key or rec.get("lead_job") == key:
            if rec.get("state") in (*butler_asks.HANDED, "skipped_duplicate"):
                return True
    return False


def has_disk_backing(runs, ctx, job, role: str) -> bool:
    """Check structured disk ledgers (never ``tool_trace``) for a real cross-role action in ``job``."""
    state = Path(ctx.state_dir)
    topic = str(getattr(job, "topic_id", "") or ctx.topic_id or "")
    chat = str(getattr(job, "chat_id", "") or "")
    key = job_key(str(getattr(job, "message_id", "") or ""), getattr(job, "job_id", ""))

    if role == "topic":
        cp_path = getattr(job, "checkpoint_path", "")
        if not cp_path:
            return False
        cp = read_checkpoint(Path(cp_path))
        fields = handoff_gate.present_fields(cp)
        if not fields:
            return False
        refusals = handoff_gate.check_checkpoint_fields(
            fields,
            state_dir=state,
            topic_id=topic,
            chat_id=chat,
            job_record=job,
            **_topic_access_flags(runs, ctx, job),
        )
        refused = {item.field for item in refusals}
        return any(name not in refused for name in fields)

    if role == "lead":
        proj = butler_asks.lead_project(state, topic, chat)
        pid = str(proj.get("id") or "") if proj else ""
        if pid:
            record = projects.read_record(state, pid, readonly=True)
            for row in record.get("acted") or ():
                if isinstance(row, dict) and row.get("job") == key:
                    if set(row.get("whats") or ()) & LEAD_SEND_ACTIONS:
                        return True
        if any(butler_opened.answered(row) for _, row in butler_opened.by_job(state, key)):
            return True
        return _has_butler_ask_record(state, key)

    if role == "butler":
        if any(butler_opened.answered(row) for _, row in butler_opened.by_job(state, key)):
            return True
        return _has_butler_ask_record(state, key)

    return False


def observe_unbacked(runs, ctx, job, result) -> dict | None:
    """Layer-2 observe-only check: logs and records unbacked cross-role claims without bouncing the turn."""
    try:
        if (result is None or result.is_error or result.public_reply is None
                or proxy_topic(ctx) or ctx.options.get(TOOL_LIMIT) == CONSULT
                or not turn_source.behavior(job).own_delivery):
            return None
        is_lead = runs.lead_turn(ctx, job)
        is_butler = runs.slim(ctx, job) and not is_lead
        role = "lead" if is_lead else ("butler" if is_butler else "topic")
        key = job_key(str(getattr(job, "message_id", "") or ""), getattr(job, "job_id", ""))
        kind = turn_source.kind(job)
        obs = handoff_gate.observe_claim(
            result.text,
            role=role,
            turn_source_kind=kind,
            job_key=key,
            backed=False,
        )
        if obs is None:
            return None
        cp = read_checkpoint(Path(job.checkpoint_path)) if getattr(job, "checkpoint_path", "") else {}
        if question_bounce.silent_wake(ctx, job, cp, is_lead):
            return None
        if has_disk_backing(runs, ctx, job, role):
            return None
        job.handoff_claim_observe = obs
        runs.runtime.log(
            f"handoff claim observed job=#{job.job_id} role={role} kind={obs['kind']} match={obs['match']}"
        )
        try:
            upsert_job_record(ctx.state_dir, key, **{handoff_gate.OBSERVE_FIELD: obs})
        except (OSError, ValueError) as exc:
            runs.runtime.log(f"handoff claim observe not recorded job=#{job.job_id}: {type(exc).__name__}")
        return obs
    except Exception as exc:  # noqa: BLE001 - observe-only must never interfere with turn delivery
        runs.runtime.log(f"handoff claim observe failed job=#{getattr(job, 'job_id', '?')}: {type(exc).__name__}")
        return None
