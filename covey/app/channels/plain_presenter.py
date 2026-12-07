"""Plain-text degradation presenter: fence-safe chunking, ref#i idempotent sends, and structured text blocks."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import logging
import time
from typing import Any, Literal

from covey.core import ask_kinds
from covey.core.channels import (
    ChannelAdapter,
    ChannelCapabilities,
    ChannelTarget,
    OutboundMessage,
    SEND_NOT_SENT,
    SEND_SENT,
    SEND_UNCERTAIN,
    SendResult,
    clean_markdown_for_plain,
    split_text_safe,
)

DEFAULT_MAX_SEGMENTS = 5
RETRY_BACKOFF_SECONDS = (1.0, 2.0, 4.0)
_LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class DeliveryReport:
    """Aggregate tri-state result of delivering one or more text segments."""

    outcome: Literal["SENT", "NOT_SENT", "UNCERTAIN"]
    sent_count: int
    total_count: int
    message_ids: tuple[str, ...] = ()
    last_result: SendResult | None = None

    @property
    def ok(self) -> bool:
        return self.outcome == SEND_SENT


def render_answer_segments(
    text: str,
    *,
    capabilities: ChannelCapabilities,
    max_segments: int = DEFAULT_MAX_SEGMENTS,
    web_hint: str = "",
    artifacts: Sequence[str] = (),
) -> list[str]:
    """Format an outbound reply for ``capabilities`` and split it safely across code fences."""
    body = clean_markdown_for_plain(text) if capabilities.format == "plain" else str(text or "").strip()
    artifact_lines = [str(item).strip() for item in artifacts if str(item or "").strip()]
    if artifact_lines:
        block = "产物：\n" + "\n".join(f"- {item}" for item in artifact_lines)
        body = f"{body}\n\n{block}" if body else block
    if not body:
        return []
    return split_text_safe(
        body,
        max_chars=capabilities.max_text,
        max_segments=max_segments,
        overflow_note=web_hint,
    )


def render_question_prompt(
    question: Mapping[str, Any],
    *,
    index: int = 1,
    total: int = 1,
    topic_label: str = "",
    approval_code: str = "",
) -> str:
    """Render one durable question as numbered plain text with explicit high-risk confirmation cues."""
    q_text = str(question.get("question") or "").strip()
    header = str(question.get("header") or "").strip()
    context = str(question.get("context") or "").strip()
    options = question.get("options") or ()
    multiple = bool(question.get("multiple"))

    kind = ask_kinds.question_kind(question)
    high_risk = kind in ask_kinds.HIGH_RISK
    kind_label = ask_kinds.BY_KEY[kind].short if high_risk and kind in ask_kinds.BY_KEY else ""

    lines: list[str] = []
    prefix = f"[{topic_label}] " if topic_label else ""
    if high_risk and kind_label:
        lines.append(f"{prefix}【高危确认 · {kind_label}】")
    title = f"[题 {index}/{total}] {header}：{q_text}" if header and header != q_text else f"[题 {index}/{total}] {q_text}"
    if not high_risk and prefix:
        title = prefix + title
    lines.append(title)
    if context:
        lines.append(context)

    for num, opt in enumerate(options, 1):
        if isinstance(opt, Mapping):
            label = str(opt.get("label") or "").strip()
            desc = str(opt.get("description") or "").strip()
            lines.append(f"{num}. {label} — {desc}" if desc else f"{num}. {label}")
        else:
            lines.append(f"{num}. {str(opt or '').strip()}")

    if high_risk:
        code = str(approval_code or "").strip()
        if code:
            lines.append(f"回复“同意 {code}”或“1 同意”批准，回复“拒绝”取消")
        else:
            lines.append("回复“1 同意”批准，回复“拒绝”取消")
    elif multiple:
        lines.append("可回复多个序号（如 1, 2），或直接补充说明")
    elif options:
        lines.append("回复序号选择，或直接补充说明")
    else:
        lines.append("请直接回复内容")

    return "\n".join(lines)


def render_relay_text(
    topic_label: str,
    *,
    state: str,
    summary: str = "",
    checkpoint: Mapping[str, Any] | None = None,
    job_id: str = "",
) -> str:
    """Render a topic relay or recovery card as compact plain text with actionable short commands."""
    label = str(topic_label or "话题").strip()
    clean_summary = clean_markdown_for_plain(summary) if summary else ""
    status_upper = str(state or "").strip().upper()
    if status_upper == "DONE":
        head = f"【{label} 做完】"
        return f"{head}{clean_summary}" if clean_summary else f"{head}做完了。"

    lines = [f"【{label} 停住了】" if status_upper == "STOPPED" else f"【{label} {status_upper or '状态更新'}】"]
    if clean_summary:
        lines.append(clean_summary)
    if isinstance(checkpoint, Mapping):
        phase = str(checkpoint.get("phase") or "").strip()
        completed = [str(item).strip() for item in (checkpoint.get("completed") or ()) if str(item or "").strip()]
        next_step = str(checkpoint.get("next_step") or "").strip()
        if phase:
            lines.append(f"停在：{phase}")
        if completed:
            shown = completed[-3:]
            suffix = f"（共 {len(completed)} 项）" if len(completed) > len(shown) else ""
            lines.append(f"做完的：{'；'.join(shown)}{suffix}")
        if next_step:
            lines.append(f"下一步：{next_step}")
    cmds = [f"“重试 {label}”", f"“看原因 {label}”"]
    if job_id:
        cmds.append(f"“停重试 #{str(job_id).lstrip('#')}”")
    lines.append("回复 " + " / ".join(cmds))
    return "\n".join(lines)


def render_owner_send_draft(short_id: str, *, recipient: str, text: str, why: str = "") -> str:
    """Render an owner-send draft as plain text with short confirmation commands."""
    tag = str(short_id or "").strip().lstrip("#")
    lines = [f"【代发草稿 #{tag}】", f"收件人：{recipient}"]
    if why:
        lines.append(f"原因：{why}")
    lines.append("正文：")
    lines.append(str(text or "").strip())
    lines.append(f"回复“发送 #{tag}”确认发出，或“取消 #{tag}”放弃")
    return "\n".join(lines)


def render_queue_notice(ahead_job_id: str = "", topic_label: str = "") -> str:
    """Render a one-line queue wait notice for plain-text channels."""
    ahead = str(ahead_job_id or "").strip().lstrip("#")
    prefix = f"[{topic_label}] " if topic_label else ""
    if ahead:
        return f"{prefix}已收到，排在 #{ahead} 后面"
    return f"{prefix}已收到，正在排队处理"


class PlainPresenter:
    """Sequential idempotent segment sender with bounded retry on retryable NOT_SENT only."""

    def __init__(self, retry_delays: Sequence[float] = RETRY_BACKOFF_SECONDS) -> None:
        self.retry_delays = tuple(float(d) for d in retry_delays)

    def _send_one(
        self,
        adapter: ChannelAdapter,
        target: ChannelTarget,
        ref: str,
        outbound: OutboundMessage,
    ) -> SendResult:
        """Send one segment under deterministic ``ref``, retrying only retryable ``NOT_SENT``."""
        attempt = 0
        while True:
            result = adapter.send(target, ref, outbound)
            if result.outcome == SEND_SENT:
                return result
            if result.outcome == SEND_UNCERTAIN or not result.retryable:
                return result
            if attempt >= len(self.retry_delays):
                return result
            delay = self.retry_delays[attempt]
            attempt += 1
            _LOG.info(
                "plain send retry channel=%s ref=%s attempt=%d/%d delay=%ss code=%s",
                adapter.channel_id,
                ref,
                attempt,
                len(self.retry_delays),
                delay,
                result.error_code or "-",
            )
            if delay > 0:
                time.sleep(delay)

    def deliver_segments(
        self,
        adapter: ChannelAdapter,
        target: ChannelTarget,
        *,
        delivery_key: str,
        segments: Sequence[str],
        kind: Literal["answer", "note", "ask", "push"] = "answer",
        reply_to: str = "",
    ) -> DeliveryReport:
        """Deliver pre-split ``segments`` sequentially using deterministic ``f'{delivery_key}#{i}'`` refs."""
        base_key = str(delivery_key or "").strip()
        if not base_key:
            raise ValueError("delivery_key must not be empty")
        items = [str(seg) for seg in segments if str(seg)]
        if not items:
            return DeliveryReport(outcome=SEND_SENT, sent_count=0, total_count=0)

        msg_ids: list[str] = []
        last_result: SendResult | None = None
        fmt = adapter.capabilities.format
        for idx, segment in enumerate(items):
            ref = f"{base_key}#{idx}"
            outbound = OutboundMessage(
                text=segment,
                kind=kind,
                reply_to=reply_to or target.reply_to_message_id,
                format=fmt,
            )
            res = self._send_one(adapter, target, ref, outbound)
            last_result = res
            if res.outcome != SEND_SENT:
                # Any failure after at least one segment went out leaves overall delivery uncertain.
                if idx > 0 or res.outcome == SEND_UNCERTAIN:
                    overall: Literal["SENT", "NOT_SENT", "UNCERTAIN"] = SEND_UNCERTAIN
                else:
                    overall = SEND_NOT_SENT
                return DeliveryReport(
                    outcome=overall,
                    sent_count=len(msg_ids),
                    total_count=len(items),
                    message_ids=tuple(msg_ids),
                    last_result=last_result,
                )
            if res.message_id:
                msg_ids.append(res.message_id)
        return DeliveryReport(
            outcome=SEND_SENT,
            sent_count=len(items),
            total_count=len(items),
            message_ids=tuple(msg_ids),
            last_result=last_result,
        )

    def deliver_text(
        self,
        adapter: ChannelAdapter,
        target: ChannelTarget,
        *,
        delivery_key: str,
        text: str,
        kind: Literal["answer", "note", "ask", "push"] = "answer",
        reply_to: str = "",
        web_hint: str = "",
        artifacts: Sequence[str] = (),
        max_segments: int = DEFAULT_MAX_SEGMENTS,
    ) -> DeliveryReport:
        """Render ``text`` for ``adapter.capabilities`` and deliver all resulting segments idempotently."""
        segments = render_answer_segments(
            text,
            capabilities=adapter.capabilities,
            max_segments=max_segments,
            web_hint=web_hint,
            artifacts=artifacts,
        )
        return self.deliver_segments(
            adapter,
            target,
            delivery_key=delivery_key,
            segments=segments,
            kind=kind,
            reply_to=reply_to,
        )
