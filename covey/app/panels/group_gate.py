"""Asynchronous pre-gate for uncertain group chat entries (pure-@ without body, and unmentioned messages in
participated threads when ``im:message.group_msg`` is available).

Runs off the Feishu intake thread with bounded concurrency so auxiliary model cold starts never block normal
messages or card clicks. Normal ``@bot + body`` messages bypass this gate completely. While an event is pending in
this gate, its ``event_spool`` settlement and ``inbound_ledger`` claim stay open until the gate either skips or
dispatches it, or releases the uncommitted claim on shutdown so restart replays cleanly.
"""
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
from covey.core import group_reply, inbound_ledger, paths as core_paths
from covey.core.group_reply import GateLogEntry
from covey.core.jobs import find_job_record
from covey.core.text import cut
from covey.feishu import event_spool, forward, message_read
from covey.feishu.events import with_parent
from covey.feishu.mentions import drop_mentions, quote_label_lines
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

MEDIA_TYPES = frozenset({"image", "file", "media", "audio", "video", "merge_forward"})
ENRICH_ONLY_TYPES = frozenset({"interactive", "share_chat", "share_user", "location"})
_FEISHU_STRUCT_KEYS = frozenset({"text", "content", "elements", "body", "header", "image_key", "file_key", "title"})


@dataclasses.dataclass
class _Item:
    event: dict[str, Any]
    admitted: Any
    settle: Any = None
    claimed: bool = False


@dataclasses.dataclass
class _Batch:
    ctx: Any
    items: list[_Item]
    first_at: float
    deadline: float
    dropped: int = 0
    flush_now: bool = False


def needs_enrichment(event: dict[str, Any]) -> bool:
    """Whether ``event`` relies on ``enrich_incoming_event`` to materialize its body (cards, shares, locations)."""
    kind = str(event.get("message_type") or "").strip().lower()
    return kind in ENRICH_ONLY_TYPES


def extract_plain_text(event: dict[str, Any]) -> str:
    """Plain text carried by ``event`` after bot-mention stripping, preserving arbitrary JSON text verbatim."""
    kind = str(event.get("message_type") or "").strip().lower()
    if kind == "sticker" or kind in ENRICH_ONLY_TYPES:
        return ""
    raw = str(event.get("content") or "").strip()
    if not raw:
        return ""
    if kind in ("", "text") and raw.startswith("{"):
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            if set(parsed) == {"text"} and isinstance(parsed.get("text"), str):
                return parsed["text"].strip()
            if not (set(parsed) & _FEISHU_STRUCT_KEYS) or len(parsed) > 1:
                return raw
    parts, images, files = collect_message_parts(raw)
    if parts:
        return "\n".join(parts).strip()
    if raw.startswith("{"):
        texts = text_message_texts(raw, plain=True)
        if texts:
            return "\n".join(texts).strip()
        if kind in ("", "text") and not images and not files:
            return raw
        return ""
    return raw


def has_attachments(event: dict[str, Any]) -> bool:
    """Whether ``event`` carries images, files, media or a merged forward (never misclassifies stickers)."""
    kind = str(event.get("message_type") or "").strip().lower()
    if kind == "sticker":
        return False
    if kind in MEDIA_TYPES:
        return True
    if kind in ("", "text"):
        return False
    raw = str(event.get("content") or "").strip()
    if not raw:
        return False
    _, images, files = collect_message_parts(raw)
    return bool(images or files)


def _item_summary(event: dict[str, Any]) -> str:
    text = extract_plain_text(event)
    if text:
        return " ".join(quote_label_lines(text).split())
    kind = str(event.get("message_type") or "").strip().lower()
    if kind in group_context.KINDS:
        return group_context.KINDS[kind]
    if kind == "interactive":
        return "[卡片消息]"
    if kind == "sticker":
        return "[表情]"
    if kind in ENRICH_ONLY_TYPES:
        return f"[{kind}]"
    if has_attachments(event):
        return "[附件]"
    return "[消息]"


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


def _settle_spool(item: _Item) -> None:
    fn = item.settle
    item.settle = None
    if callable(fn):
        try:
            fn()
        except Exception:  # noqa: BLE001 - best-effort spool settlement
            pass


def _finish_item(state_dir: Path | None, item: _Item, note_reason: str = "") -> None:
    mid = str(item.event.get("message_id") or "")
    if state_dir is not None and mid:
        if note_reason and item.admitted.owner:
            inbound_ledger.note(state_dir, mid, "ignored", reason=note_reason)
        if item.claimed:
            inbound_ledger.finish_claim(state_dir, mid)
            item.claimed = False
    _settle_spool(item)


def _release_item(state_dir: Path | None, item: _Item) -> None:
    """Release an uncommitted claim on shutdown without settling spool so restart replays the message."""
    mid = str(item.event.get("message_id") or "")
    if state_dir is not None and mid and item.claimed:
        inbound_ledger.release_if_uncommitted(state_dir, mid)
        item.claimed = False
    item.settle = None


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

    def submit(self, ctx: Any, event: dict[str, Any], admitted: Any, *, pure_at: bool = False,
               claimed: bool = False) -> bool:
        """Queue an uncertain group message for background gate judgment; never blocks the caller.

        Returns True when the gate took ownership of ``inbound_ledger`` claim and ``event_spool`` settlement.
        """
        normalized = dict(with_parent(event))
        chat_id = str(normalized.get("chat_id") or "")
        thread_id = str(normalized.get("thread_id") or "")
        message_id = str(normalized.get("message_id") or "")
        if not chat_id or not message_id:
            return False
        settle = event_spool.hold()
        item = _Item(event=normalized, admitted=admitted, settle=settle, claimed=claimed)
        dropped_items: list[_Item] = []
        busy_skip = False
        busy_fallback = False
        with self._lock:
            if self._closed or self.runtime.shutdown.is_set():
                _release_item(ctx.state_dir, item)
                return True
            active = len(self._threads)
            if not admitted.mentioned:
                key = (chat_id, thread_id)
                now = time.monotonic()
                existing = self._batches.get(key)
                if existing is not None:
                    existing.items.append(item)
                    if len(existing.items) > DEBOUNCE_MAX_BATCH:
                        cut_at = len(existing.items) - DEBOUNCE_MAX_BATCH
                        dropped_items = existing.items[:cut_at]
                        existing.dropped += cut_at
                        existing.items = existing.items[cut_at:]
                    existing.deadline = min(existing.first_at + DEBOUNCE_MAX_SECONDS, now + DEBOUNCE_SECONDS)
                elif active >= MAX_PENDING:
                    busy_skip = True
                else:
                    delay = max(0.0, float(DEBOUNCE_SECONDS))
                    self._batches[key] = _Batch(ctx=ctx, items=[item], first_at=now, deadline=now + delay)
                    try:
                        self._spawn_locked(self._wait_batch, (key,))
                    except RuntimeError:
                        self._batches.pop(key, None)
                        _release_item(ctx.state_dir, item)
                        return True
            elif active >= MAX_PENDING:
                busy_fallback = True
            else:
                try:
                    self._spawn_locked(self._run_worker, (ctx, [item], pure_at, 0))
                except RuntimeError:
                    _release_item(ctx.state_dir, item)
                    return True
        for dropped in dropped_items:
            _finish_item(ctx.state_dir, dropped, note_reason="group_gate_skip")
        if busy_skip:
            self._record(ctx.state_dir, GateLogEntry(
                chat_id=chat_id, thread_id=thread_id, message_id=message_id,
                mentioned=False, decision="skip", via="rule", reason="gate_busy", ms=0))
            _finish_item(ctx.state_dir, item, note_reason="group_gate_skip")
            return True
        if busy_fallback:
            self._record(ctx.state_dir, GateLogEntry(
                chat_id=chat_id, thread_id=thread_id, message_id=message_id,
                mentioned=True, decision="reply", via="rule", reason="gate_busy_fallback", ms=0))
            with self._lock:
                if self._closed or self.runtime.shutdown.is_set():
                    _release_item(ctx.state_dir, item)
                    return True
                try:
                    self._spawn_locked(self._handoff_async, (ctx, item, pure_at))
                except RuntimeError:
                    _release_item(ctx.state_dir, item)
                    return True
        return True

    def cancel_batch(self, chat_id: str, thread_id: str) -> None:
        """Cancel any pending unmentioned debounce batch for ``(chat_id, thread_id)`` when an explicit @ arrives."""
        if not chat_id or not thread_id:
            return
        with self._lock:
            batch = self._batches.pop((chat_id, thread_id), None)
        if batch is None:
            return
        for item in batch.items:
            _finish_item(batch.ctx.state_dir, item, note_reason="group_gate_batched")

    def _handoff_async(self, ctx: Any, item: _Item, pure_at: bool) -> None:
        try:
            self._handoff(ctx, item, (), pure_at=pure_at, batch_lines=(), claim_token="")
        except Exception as exc:  # noqa: BLE001 - isolate background fallback errors
            mid = str(item.event.get("message_id") or "")
            self.runtime.log(f"group gate busy fallback error msg={mid[-10:]}: {type(exc).__name__}")
            _release_item(ctx.state_dir, item)

    def _spawn_locked(self, target, args: tuple) -> None:
        thread = threading.Thread(target=self._run_tracked, args=(target, args), name="group-gate", daemon=True)
        self._threads.add(thread)
        try:
            thread.start()
        except BaseException:
            self._threads.discard(thread)
            raise

    def _run_tracked(self, target, args: tuple) -> None:
        current = threading.current_thread()
        try:
            target(*args)
        finally:
            with self._lock:
                self._threads.discard(current)

    def _wait_batch(self, key: tuple[str, str]) -> None:
        batch: _Batch | None = None
        while True:
            with self._lock:
                if self._closed or self.runtime.shutdown.is_set():
                    abandoned = self._batches.pop(key, None)
                    if abandoned is not None:
                        for item in abandoned.items:
                            _release_item(abandoned.ctx.state_dir, item)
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
                    abandoned = self._batches.pop(key, None)
                if abandoned is not None:
                    for item in abandoned.items:
                        _release_item(abandoned.ctx.state_dir, item)
                return
        if batch is not None and batch.items:
            self._run_worker(batch.ctx, batch.items, False, batch.dropped)

    def _run_worker(self, ctx: Any, items: list[_Item], pure_at: bool, dropped: int) -> None:
        if self._closed or self.runtime.shutdown.is_set():
            for item in items:
                _release_item(ctx.state_dir, item)
            return
        with self._slots:
            if self._closed or self.runtime.shutdown.is_set():
                for item in items:
                    _release_item(ctx.state_dir, item)
                return
            try:
                self._evaluate(ctx, items, pure_at, dropped)
            except Exception as exc:  # noqa: BLE001 - isolate background gate errors from the Bridge
                anchor_item = items[-1]
                anchor = anchor_item.event
                chat_id = str(anchor.get("chat_id") or "")
                thread_id = str(anchor.get("thread_id") or "")
                message_id = str(anchor.get("message_id") or "")
                self.runtime.log(f"group gate error msg={message_id[-10:]}: {type(exc).__name__}")
                if anchor_item.admitted.mentioned:
                    self._record(ctx.state_dir, GateLogEntry(
                        chat_id=chat_id, thread_id=thread_id, message_id=message_id,
                        mentioned=True, decision="reply", via="rule", reason=f"error_fallback:{type(exc).__name__}", ms=0))
                    try:
                        self._handoff(ctx, anchor_item, items[:-1], pure_at=pure_at, batch_lines=(), claim_token="")
                    except Exception as handoff_exc:  # noqa: BLE001 - never leave worker thread crashing
                        self.runtime.log(f"group gate fallback handoff error msg={message_id[-10:]}: {type(handoff_exc).__name__}")
                        for item in items:
                            _release_item(ctx.state_dir, item)
                else:
                    self._record(ctx.state_dir, GateLogEntry(
                        chat_id=chat_id, thread_id=thread_id, message_id=message_id,
                        mentioned=False, decision="skip", via="rule", reason=f"error_skip:{type(exc).__name__}", ms=0))
                    for item in items:
                        if item.claimed:
                            _finish_item(ctx.state_dir, item, note_reason="group_gate_skip")

    def _evaluate(self, ctx: Any, items: list[_Item], pure_at: bool, dropped: int) -> None:
        started = time.monotonic()
        anchor_item = items[-1]
        anchor = dict(anchor_item.event)
        admitted = anchor_item.admitted
        access = self.runtime.access
        chat_id = str(anchor.get("chat_id") or "")
        thread_id = str(anchor.get("thread_id") or "")
        parent_id = str(anchor.get("parent_id") or "")
        message_id = str(anchor.get("message_id") or "")
        mentioned = bool(admitted.mentioned)

        if not mentioned:
            blocked = group_reply.check_unmentioned_rate(ctx.state_dir, chat_id, thread_id)
            if blocked:
                self._skip(ctx.state_dir, items, via="rule", reason=blocked, started=started)
                return

        topic_id = access.participated_thread(anchor)
        replied = _replied_summary(anchor, ctx, self.runtime.log)
        context_lines = group_context.preview(
            anchor, state_dir=ctx.state_dir, profile=getattr(ctx, "profile", None),
            access=access, topic_id=topic_id, log=self.runtime.log,
        )
        if pure_at and not thread_id and not parent_id and not replied and not context_lines:
            access.ignore(anchor, "empty")
            self._skip(ctx.state_dir, items, via="rule", reason="isolated_pure_at", started=started,
                       note_ledger=False)
            return

        earlier_lines = [
            f"- {access.speaker(chat_id, str(it.event.get('sender_id') or ''))}：{_item_summary(it.event)}"
            for it in items[:-1]
        ]
        if dropped > 0:
            earlier_lines.insert(0, f"（另有 {dropped} 条更早连续消息已略去）")
        anchor_text = extract_plain_text(anchor) or ("" if pure_at else _item_summary(anchor))
        combined_text = "\n".join((*earlier_lines, anchor_text)).strip() if earlier_lines else anchor_text
        own_ids = access.own_ids()
        mentions_others = any(
            bool(drop_mentions(it.event.get("mentions"), own_ids))
            or "@_all" in str(it.event.get("content") or "")
            for it in items
        )
        payload = {
            "mentioned": mentioned,
            "pure_at": pure_at,
            "mentions_others": mentions_others,
            "sender": access.sender_label(anchor),
            "text": cut(combined_text, TEXT_CHARS),
            "replied": cut(replied, REPLIED_CHARS),
            "context": cut("\n".join(context_lines), CONTEXT_CHARS),
            "batched_count": len(items) + dropped,
        }

        decision, via, reason = self._ask_gate(ctx.state_dir, payload, mentioned)
        if self._closed or self.runtime.shutdown.is_set():
            for item in items:
                _release_item(ctx.state_dir, item)
            return
        if decision != "reply":
            self._skip(ctx.state_dir, items, via=via, reason=reason, started=started)
            return
        claim_token = ""
        if not mentioned:
            claim_token = group_reply.new_claim_token()
            blocked = group_reply.claim_unmentioned_slot(ctx.state_dir, chat_id, thread_id, token=claim_token)
            if blocked:
                self._skip(ctx.state_dir, items, via="rule", reason=blocked, started=started)
                return
        ms = round((time.monotonic() - started) * 1000)
        self._record(ctx.state_dir, GateLogEntry(
            chat_id=chat_id, thread_id=thread_id, message_id=message_id,
            mentioned=mentioned, decision="reply", via=via, reason=reason, ms=ms))
        self._handoff(ctx, anchor_item, items[:-1], pure_at=pure_at, batch_lines=tuple(earlier_lines),
                      claim_token=claim_token)

    def _ask_gate(self, state_dir: Path, payload: dict[str, Any], mentioned: bool) -> tuple[str, str, str]:
        try:
            raw = assist.ask(
                assist.GROUP_GATE,
                group_reply.GATE_SYSTEM_PROMPT,
                json.dumps(payload, ensure_ascii=False),
                topics=self.topics,
                limit=GATE_TIMEOUT,
                cwd=core_paths.tmpdir(Path(state_dir)) / "group-gate",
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

    def _skip(self, state_dir: Path, items: list[_Item], *, via: str, reason: str, started: float,
              note_ledger: bool = True) -> None:
        ms = round((time.monotonic() - started) * 1000)
        anchor_item = items[-1]
        event = anchor_item.event
        chat_id = str(event.get("chat_id") or "")
        thread_id = str(event.get("thread_id") or "")
        message_id = str(event.get("message_id") or "")
        self._record(state_dir, GateLogEntry(
            chat_id=chat_id, thread_id=thread_id, message_id=message_id,
            mentioned=bool(anchor_item.admitted.mentioned), decision="skip", via=via, reason=reason, ms=ms))
        note_reason = "group_gate_skip" if note_ledger else ""
        for item in items:
            _finish_item(state_dir, item, note_reason=note_reason)

    def _record(self, state_dir: Path | None, entry: GateLogEntry) -> None:
        line = group_reply.append_gate_log(state_dir, entry)
        self.runtime.log(line)

    def _handoff(self, ctx: Any, anchor_item: _Item, earlier_items: list[_Item] | tuple[_Item, ...], *,
                 pure_at: bool, batch_lines: tuple[str, ...], claim_token: str) -> None:
        forwarded = dict(anchor_item.event)
        forwarded["_group_defer_card"] = True
        if pure_at:
            forwarded["_group_pure_at"] = True
        if not anchor_item.admitted.mentioned:
            forwarded["_group_listen"] = True
            if claim_token:
                forwarded["_group_listen_token"] = claim_token
        if batch_lines:
            forwarded["_group_batch_lines"] = list(batch_lines)
        settle = anchor_item.settle
        anchor_item.settle = None
        chat_id = str(forwarded.get("chat_id") or "")
        thread_id = str(forwarded.get("thread_id") or "")
        mid = str(forwarded.get("message_id") or "")
        try:
            with event_spool.settling(settle, on_error=lambda: None):
                self.dispatch(ctx, forwarded, anchor_item.admitted)
        except Exception:
            if claim_token:
                group_reply.release_unmentioned_slot(ctx.state_dir, chat_id, thread_id, token=claim_token)
            _release_item(ctx.state_dir, anchor_item)
            for item in earlier_items:
                _release_item(ctx.state_dir, item)
            raise
        for item in earlier_items:
            _finish_item(ctx.state_dir, item, note_reason="group_gate_batched")
        if claim_token and mid and find_job_record(ctx.state_dir, mid) is None:
            group_reply.release_unmentioned_slot(ctx.state_dir, chat_id, thread_id, token=claim_token)
        if anchor_item.claimed and mid:
            inbound_ledger.finish_claim(ctx.state_dir, mid)
            anchor_item.claimed = False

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
        """Cancel pending debounce waits on Bridge shutdown and release uncommitted claims for clean restart replay."""
        with self._lock:
            self._closed = True
            abandoned = list(self._batches.values())
            self._batches.clear()
        for batch in abandoned:
            for item in batch.items:
                _release_item(batch.ctx.state_dir, item)
