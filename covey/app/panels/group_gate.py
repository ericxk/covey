"""Asynchronous pre-gate for uncertain group chat entries (pure-@ without body, and unmentioned messages in
participated threads when ``im:message.group_msg`` is available).

Runs off the Feishu intake thread with bounded concurrency so auxiliary model cold starts never block normal
messages or card clicks. Normal ``@bot + body`` messages bypass this gate completely. When the gate decides not
to reply, it exits with zero side effects (no topic, no T number, no card, no reaction) and writes a desensitized
line to ``group-gate-log.jsonl``."""
from __future__ import annotations

import dataclasses
import json
import threading
import time
from pathlib import Path
from typing import Any

from covey.app import assist
from covey.app.butler import track_judge
from covey.app.butler.track_judge import Failed
from covey.app.panels import group_context
from covey.core import group_reply, inbound_ledger
from covey.core.group_reply import GateLogEntry
from covey.core.text import cut
from covey.feishu import forward, message_read
from covey.feishu.events import with_parent
from covey.feishu.message_parts import collect_message_parts, text_message_texts

GATE_TIMEOUT = 25
MAX_WORKERS = 2
MAX_PENDING = 16
TEXT_CHARS = 1200
REPLIED_CHARS = 800
CONTEXT_CHARS = 2500

DEBOUNCE_SECONDS = group_reply.DEBOUNCE_SECONDS
DEBOUNCE_MAX_SECONDS = group_reply.DEBOUNCE_MAX_SECONDS
DEBOUNCE_MAX_BATCH = group_reply.DEBOUNCE_MAX_BATCH


@dataclasses.dataclass
class _Batch:
    ctx: Any
    admitted: Any
    events: list[dict[str, Any]]
    first_at: float
    deadline: float
    dropped: int = 0
    flush_now: bool = False


def extract_plain_text(event: dict[str, Any]) -> str:
    """Plain text carried by ``event`` after bot-mention stripping, handling JSON and raw text payloads."""
    raw = str(event.get("content") or "").strip()
    if not raw:
        return ""
    parts, _, _ = collect_message_parts(raw)
    if parts:
        return "\n".join(parts).strip()
    if raw.startswith("{"):
        return "\n".join(text_message_texts(raw, plain=True)).strip()
    return raw


def has_attachments(event: dict[str, Any]) -> bool:
    """Whether ``event`` carries images, files, media or a merged forward."""
    kind = str(event.get("message_type") or "").strip().lower()
    if kind in ("image", "file", "media", "audio", "video", "merge_forward"):
        return True
    raw = str(event.get("content") or "").strip()
    if not raw:
        return False
    _, images, files = collect_message_parts(raw)
    return bool(images or files)


def _replied_summary(event: dict[str, Any], ctx: Any, log) -> str:
    normalized = with_parent(event)
    message_id = str(normalized.get("message_id") or "")
    target_id = str(normalized.get("parent_id") or "")
    if not target_id:
        target_id = str(normalized.get("root_id") or "")
    if not target_id or target_id == message_id:
        return ""
    profile = getattr(ctx, "profile", None)
    try:
        detail = message_read.fetch_message_detail(target_id, profile)
    except Exception as exc:  # noqa: BLE001 - missing detail falls back to other context
        log(f"group gate replied fetch failed ({type(exc).__name__})")
        return ""
    if not isinstance(detail, dict) or detail.get("ok") is False:
        return ""
    item = message_read.message_item(detail, target_id)
    if not isinstance(item, dict):
        return ""
    text = " ".join(forward.message_text(item).split())
    if text:
        return cut(text, REPLIED_CHARS)
    kind = str(message_read.item_type(item) or "").lower()
    return group_context.KINDS.get(kind, "")


class GroupGate:
    """Background pre-gate controller with unmentioned debounce batching and bounded concurrency."""

    def __init__(self, runtime, topics, dispatch) -> None:
        self.runtime = runtime
        self.topics = topics
        self.dispatch = dispatch
        self._lock = threading.Lock()
        self._slots = threading.BoundedSemaphore(MAX_WORKERS)
        self._batches: dict[tuple[str, str], _Batch] = {}
        self._threads: set[threading.Thread] = set()
        self._closed = False

    def submit(self, ctx: Any, event: dict[str, Any], admitted: Any, *, pure_at: bool = False) -> None:
        """Queue an uncertain group message for background gate judgment; never blocks the caller."""
        normalized = dict(with_parent(event))
        chat_id = str(normalized.get("chat_id") or "")
        thread_id = str(normalized.get("thread_id") or "")
        message_id = str(normalized.get("message_id") or "")
        if not chat_id or not message_id:
            return
        busy_fallback = False
        with self._lock:
            if self._closed or self.runtime.shutdown.is_set():
                return
            active = len(self._threads)
            if not admitted.mentioned:
                key = (chat_id, thread_id)
                now = time.monotonic()
                existing = self._batches.get(key)
                if existing is not None:
                    existing.events.append(normalized)
                    if len(existing.events) > DEBOUNCE_MAX_BATCH:
                        existing.dropped += len(existing.events) - DEBOUNCE_MAX_BATCH
                        existing.events = existing.events[-DEBOUNCE_MAX_BATCH:]
                    existing.deadline = min(existing.first_at + DEBOUNCE_MAX_SECONDS, now + DEBOUNCE_SECONDS)
                    return
                if active >= MAX_PENDING:
                    self._record(ctx.state_dir, GateLogEntry(
                        chat_id=chat_id, thread_id=thread_id, message_id=message_id,
                        mentioned=False, decision="skip", via="rule", reason="gate_busy", ms=0))
                    return
                delay = max(0.0, float(DEBOUNCE_SECONDS))
                self._batches[key] = _Batch(ctx=ctx, admitted=admitted, events=[normalized],
                                            first_at=now, deadline=now + delay)
                self._spawn_locked(self._wait_batch, (key,))
                return
            if active >= MAX_PENDING:
                busy_fallback = True
            else:
                self._spawn_locked(self._run_worker, (ctx, [normalized], admitted, pure_at, 0))
        if busy_fallback:
            # Never swallow an explicit @ when the background queue is saturated (outside self._lock).
            self._record(ctx.state_dir, GateLogEntry(
                chat_id=chat_id, thread_id=thread_id, message_id=message_id,
                mentioned=True, decision="reply", via="rule", reason="gate_busy_fallback", ms=0))
            self._handoff(ctx, normalized, admitted, pure_at=pure_at, batch_lines=())

    def _spawn_locked(self, target, args: tuple) -> None:
        thread = threading.Thread(target=self._run_tracked, args=(target, args), name="group-gate", daemon=True)
        self._threads.add(thread)
        thread.start()

    def _run_tracked(self, target, args: tuple) -> None:
        current = threading.current_thread()
        try:
            target(*args)
        finally:
            with self._lock:
                self._threads.discard(current)

    def _wait_batch(self, key: tuple[str, str]) -> None:
        while True:
            with self._lock:
                if self._closed or self.runtime.shutdown.is_set():
                    self._batches.pop(key, None)
                    return
                batch = self._batches.get(key)
                if batch is None:
                    return
                remaining = batch.deadline - time.monotonic()
                if batch.flush_now or remaining <= 0:
                    self._batches.pop(key, None)
                    break
            if self.runtime.shutdown.wait(min(0.05, max(0.005, remaining))):
                with self._lock:
                    self._batches.pop(key, None)
                return
        self._run_worker(batch.ctx, batch.events, batch.admitted, False, batch.dropped)

    def _run_worker(self, ctx: Any, events: list[dict[str, Any]], admitted: Any, pure_at: bool, dropped: int) -> None:
        if self._closed or self.runtime.shutdown.is_set():
            return
        with self._slots:
            if self._closed or self.runtime.shutdown.is_set():
                return
            try:
                self._evaluate(ctx, events, admitted, pure_at, dropped)
            except Exception as exc:  # noqa: BLE001 - isolate background gate errors from the Bridge
                anchor = events[-1]
                chat_id = str(anchor.get("chat_id") or "")
                thread_id = str(anchor.get("thread_id") or "")
                message_id = str(anchor.get("message_id") or "")
                self.runtime.log(f"group gate error msg={message_id[-10:]}: {type(exc).__name__}")
                if admitted.mentioned:
                    self._record(ctx.state_dir, GateLogEntry(
                        chat_id=chat_id, thread_id=thread_id, message_id=message_id,
                        mentioned=True, decision="reply", via="rule", reason=f"error_fallback:{type(exc).__name__}", ms=0))
                    self._handoff(ctx, anchor, admitted, pure_at=pure_at, batch_lines=())
                else:
                    self._record(ctx.state_dir, GateLogEntry(
                        chat_id=chat_id, thread_id=thread_id, message_id=message_id,
                        mentioned=False, decision="skip", via="rule", reason=f"error_skip:{type(exc).__name__}", ms=0))

    def _evaluate(self, ctx: Any, events: list[dict[str, Any]], admitted: Any, pure_at: bool, dropped: int) -> None:
        started = time.monotonic()
        anchor = dict(events[-1])
        access = self.runtime.access
        chat_id = str(anchor.get("chat_id") or "")
        thread_id = str(anchor.get("thread_id") or "")
        parent_id = str(anchor.get("parent_id") or "")
        message_id = str(anchor.get("message_id") or "")
        mentioned = bool(admitted.mentioned)

        if not mentioned:
            blocked = group_reply.check_unmentioned_rate(ctx.state_dir, chat_id, thread_id)
            if blocked:
                self._skip(ctx.state_dir, anchor, admitted, via="rule", reason=blocked, started=started)
                return

        topic_id = access.participated_thread(anchor)
        replied = _replied_summary(anchor, ctx, self.runtime.log)
        context_lines = group_context.preview(
            anchor, state_dir=ctx.state_dir, profile=getattr(ctx, "profile", None),
            access=access, topic_id=topic_id, log=self.runtime.log,
        )
        if pure_at and not thread_id and not parent_id and not replied and not context_lines:
            access.ignore(anchor, "empty")
            self._skip(ctx.state_dir, anchor, admitted, via="rule", reason="isolated_pure_at", started=started)
            return

        earlier_lines = [
            f"- {access.speaker(chat_id, str(ev.get('sender_id') or ''))}：{extract_plain_text(ev) or '[消息]'}"
            for ev in events[:-1]
        ]
        if dropped > 0:
            earlier_lines.insert(0, f"（另有 {dropped} 条更早连续消息已略去）")
        anchor_text = extract_plain_text(anchor)
        combined_text = "\n".join((*earlier_lines, anchor_text)).strip() if earlier_lines else anchor_text
        mentions_others = any(
            (isinstance(ev.get("mentions"), list) and bool(ev.get("mentions")))
            or "@_all" in str(ev.get("content") or "")
            for ev in events
        )
        payload = {
            "mentioned": mentioned,
            "pure_at": pure_at,
            "mentions_others": mentions_others,
            "sender": access.sender_label(anchor),
            "text": cut(combined_text, TEXT_CHARS),
            "replied": cut(replied, REPLIED_CHARS),
            "context": cut("\n".join(context_lines), CONTEXT_CHARS),
            "batched_count": len(events) + dropped,
        }

        decision, via, reason = self._ask_gate(ctx.state_dir, payload, mentioned)
        if decision != "reply":
            self._skip(ctx.state_dir, anchor, admitted, via=via, reason=reason, started=started)
            return
        if not mentioned:
            blocked = group_reply.claim_unmentioned_slot(ctx.state_dir, chat_id, thread_id)
            if blocked:
                self._skip(ctx.state_dir, anchor, admitted, via="rule", reason=blocked, started=started)
                return
        ms = round((time.monotonic() - started) * 1000)
        self._record(ctx.state_dir, GateLogEntry(
            chat_id=chat_id, thread_id=thread_id, message_id=message_id,
            mentioned=mentioned, decision="reply", via=via, reason=reason, ms=ms))
        self._handoff(ctx, anchor, admitted, pure_at=pure_at, batch_lines=tuple(earlier_lines))

    def _ask_gate(self, state_dir: Path, payload: dict[str, Any], mentioned: bool) -> tuple[str, str, str]:
        try:
            raw = assist.ask(
                assist.GROUP_GATE,
                group_reply.GATE_SYSTEM_PROMPT,
                json.dumps(payload, ensure_ascii=False),
                topics=self.topics,
                limit=GATE_TIMEOUT,
                cwd=Path(state_dir) / "tmp" / "group-gate",
                state=state_dir,
                log=self.runtime.log,
            )
            verdict = group_reply.parse_gate_verdict(track_judge.answer_text(raw))
        except Failed as exc:
            if mentioned:
                return "reply", "rule", f"assist_fallback:{exc.reason}"
            return "skip", "rule", f"assist_unavailable:{exc.reason}"
        if not verdict.valid:
            if mentioned:
                return "reply", "rule", f"assist_fallback:{verdict.reason}"
            return "skip", "rule", f"assist_unavailable:{verdict.reason}"
        return ("reply" if verdict.reply else "skip"), "assist", verdict.reason

    def _skip(self, state_dir: Path, event: dict[str, Any], admitted: Any, *, via: str, reason: str, started: float) -> None:
        ms = round((time.monotonic() - started) * 1000)
        chat_id = str(event.get("chat_id") or "")
        thread_id = str(event.get("thread_id") or "")
        message_id = str(event.get("message_id") or "")
        self._record(state_dir, GateLogEntry(
            chat_id=chat_id, thread_id=thread_id, message_id=message_id,
            mentioned=bool(admitted.mentioned), decision="skip", via=via, reason=reason, ms=ms))
        if admitted.owner and message_id:
            inbound_ledger.note(state_dir, message_id, "ignored", reason="group_gate_skip")

    def _record(self, state_dir: Path | None, entry: GateLogEntry) -> None:
        line = group_reply.append_gate_log(state_dir, entry)
        self.runtime.log(line)

    def _handoff(self, ctx: Any, event: dict[str, Any], admitted: Any, *, pure_at: bool, batch_lines: tuple[str, ...]) -> None:
        forwarded = dict(event)
        forwarded["_group_defer_card"] = True
        if pure_at:
            forwarded["_group_pure_at"] = True
        if not admitted.mentioned:
            forwarded["_group_listen"] = True
        if batch_lines:
            forwarded["_group_batch_lines"] = list(batch_lines)
        self.dispatch(ctx, forwarded, admitted)

    def drain(self, timeout: float = 5.0) -> None:
        """Flush pending debounce batches immediately and wait for active gate evaluations to finish."""
        with self._lock:
            for batch in self._batches.values():
                batch.flush_now = True
        deadline = time.monotonic() + max(0.1, float(timeout))
        while time.monotonic() < deadline:
            with self._lock:
                pending = list(self._threads)
            if not pending:
                return
            for thread in pending:
                left = max(0.01, deadline - time.monotonic())
                thread.join(timeout=left)

    def close(self) -> None:
        """Cancel pending debounce waits on Bridge shutdown."""
        with self._lock:
            self._closed = True
            self._batches.clear()
