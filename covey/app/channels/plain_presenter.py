"""Plain-text degradation presenter: fence-safe chunking, ref#i idempotent sends, and structured text blocks."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import logging
import threading
import time
from typing import Any, Literal

from covey.core import ask_kinds, channel_ids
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
from covey.core.text import cut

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


def render_merged_relay_text(items: Sequence[Mapping[str, Any]]) -> str:
    """Render multiple merged DONE topic relays as one compact plain-text summary."""
    rows = [item for item in items if isinstance(item, Mapping)]
    if not rows:
        return ""
    if len(rows) == 1:
        only = rows[0]
        summary = str(only["lead"]) if only.get("lead") else str(only.get("title") or "")
        return render_relay_text(
            str(only.get("label") or "话题"),
            state="DONE",
            summary=summary,
        )
    lines = [f"【{len(rows)} 个话题做完了】"]
    for item in rows:
        label = str(item.get("label") or "话题").strip()
        title = str(item.get("title") or "").strip()
        lead = clean_markdown_for_plain(str(item.get("lead") or "")).replace("\n", " ").strip()
        head = f"{label} {title}" if title and title != label else label
        lines.append(f"- {head}：{cut(lead, 120)}" if lead else f"- {head}")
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


TYPING_PULSE_SECONDS = 5.0


class TypingPulse:
    """Context manager emitting periodic ``channel.typing`` pulses while a turn runs on a plain-text channel."""

    def __init__(self, adapter: Any, target: ChannelTarget | None, interval: float = TYPING_PULSE_SECONDS) -> None:
        self._adapter = adapter
        self._target = target
        self._interval = max(0.5, float(interval))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._active = False

    def __enter__(self) -> TypingPulse:
        if (
            self._adapter is None
            or self._target is None
            or getattr(getattr(self._adapter, "capabilities", None), "typing", False) is not True
            or not callable(getattr(self._adapter, "send_typing", None))
        ):
            return self
        self._active = True
        self._emit(True)
        self._thread = threading.Thread(
            target=self._loop,
            name=f"typing-{getattr(self._adapter, 'channel_id', 'ch')}",
            daemon=True,
        )
        self._thread.start()
        return self

    def _emit(self, on: bool) -> None:
        try:
            self._adapter.send_typing(self._target, on)
        except Exception as exc:  # noqa: BLE001 - typing indicator is strictly best-effort
            _LOG.debug("typing pulse failed (%s)", type(exc).__name__)

    def _loop(self) -> None:
        while not self._stop.wait(self._interval):
            self._emit(True)

    def __exit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> None:
        if not self._active:
            return
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=0.5)
        self._emit(False)


def _read_attr(obj: Any, name: str) -> str:
    if obj is None:
        return ""
    if isinstance(obj, Mapping):
        return str(obj.get(name, "") or "").strip()
    return str(getattr(obj, name, "") or "").strip()


def is_external_channel(target_obj: Any, ctx: Any = None) -> str:
    """Return the external plain-text channel slug for ``target_obj``/``ctx``, or '' for Feishu/web."""
    explicit = _read_attr(target_obj, "reply_channel")
    if not explicit and ctx is not None:
        ctx_ch = _read_attr(ctx, "channel")
        if ctx_ch and ctx_ch not in (channel_ids.FEISHU, channel_ids.WEB):
            explicit = ctx_ch
    if explicit:
        return "" if explicit in (channel_ids.FEISHU, channel_ids.WEB) else explicit
    chat_id = _read_attr(target_obj, "reply_chat_id") or _read_attr(target_obj, "chat_id")
    inferred = channel_ids.parse_channel(chat_id)
    if inferred and inferred not in (channel_ids.FEISHU, channel_ids.WEB):
        return inferred
    return ""


def resolve_plain_channel(
    runtime: Any,
    target_obj: Any,
    ctx: Any = None,
) -> tuple[ChannelAdapter, ChannelTarget] | None:
    """Resolve ``(adapter, target)`` when ``target_obj``/``ctx`` targets a registered plain-text channel."""
    channel_id = is_external_channel(target_obj, ctx)
    if not channel_id:
        return None
    channels = getattr(runtime, "channels", None) if runtime is not None else None
    if channels is None:
        return None
    adapter = channels.get(channel_id)
    if adapter is None or getattr(adapter.capabilities, "rich_cards", False) is True:
        return None
    chat_id = _read_attr(target_obj, "reply_chat_id") or _read_attr(target_obj, "chat_id")
    if not chat_id:
        access = getattr(runtime, "access", None)
        if access is not None and hasattr(access, "channel_owner_chat"):
            chat_id = str(access.channel_owner_chat(channel_id) or "").strip()
    raw_peer = _read_attr(target_obj, "reply_peer_id") or _read_attr(target_obj, "raw_peer_id")
    account = _read_attr(target_obj, "reply_account") or _read_attr(ctx, "account_id")
    peer_lookup = getattr(adapter, "peer_for", None)
    if callable(peer_lookup) and chat_id and (not raw_peer or not account):
        cached_peer, cached_acct = peer_lookup(chat_id)
        if not raw_peer:
            raw_peer = cached_peer
        if not account:
            account = cached_acct
    reply_to = _read_attr(target_obj, "reply_to_message_id") or _read_attr(ctx, "reply_to_message_id")
    target = ChannelTarget(
        channel=channel_id,
        account_id=account,
        chat_id=chat_id,
        raw_peer_id=raw_peer,
        reply_to_message_id=reply_to,
    )
    return adapter, target


def deliver_system_notice(
    runtime: Any,
    notice_key: str,
    text: str,
    delivery_key: str,
    preferred: Sequence[str] = (),
) -> tuple[str, bool]:
    """Route a system notice with 3-minute cross-channel dedup.

    Returns ``("deduped", True)`` if another channel already pushed ``notice_key`` within 3 minutes,
    ``("feishu", False)`` when Feishu should execute its native rich send, ``("none", False)`` when no
    ready channel is available, or ``(channel_id, delivered_ok)`` after plain-text delivery.
    """
    channels = getattr(runtime, "channels", None) if runtime is not None else None
    if channels is None:
        return "feishu", False
    adapter = channels.preferred_notify_channel(preferred)
    if adapter is None:
        access = getattr(runtime, "access", None)
        if access is None or access.channel_enabled(channel_ids.FEISHU):
            if not channels.claim_push(notice_key, channel_ids.FEISHU):
                return "deduped", True
            return "feishu", False
        return "none", False
    if not channels.claim_push(notice_key, adapter.channel_id):
        return "deduped", True
    if getattr(adapter.capabilities, "rich_cards", False) is True:
        return adapter.channel_id, False
    access = getattr(runtime, "access", None)
    chat_id = access.channel_owner_chat(adapter.channel_id) if access is not None and hasattr(access, "channel_owner_chat") else ""
    peer_lookup = getattr(adapter, "peer_for", None)
    raw_peer, account = peer_lookup(chat_id) if callable(peer_lookup) and chat_id else ("", "")
    if not chat_id and not raw_peer:
        return adapter.channel_id, False
    presenter = getattr(runtime, "plain_presenter", None) or PlainPresenter()
    report = presenter.deliver_text(
        adapter,
        ChannelTarget(channel=adapter.channel_id, account_id=account, chat_id=chat_id, raw_peer_id=raw_peer),
        delivery_key=delivery_key,
        text=text,
        kind="push",
    )
    return adapter.channel_id, report.ok
