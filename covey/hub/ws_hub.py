"""Multiplexed ``/api/v1/ws`` cursor hub with 4-layer subscriptions, backpressure and graceful drain.

Fans out incremental ``delta`` frames from ``state_bridge`` plus ``turn_live`` / ``turn_step`` frames to
all authenticated browser clients, evicts slow consumers past 512 frames or 4 MiB with Close ``4008``,
instantly disconnects revoked devices and broadcasts ``hub_restarting(grace_seconds=30)`` before Close ``1001``.
Standard library only.
"""
from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import logging
import time
from collections import deque

from covey.hub import protocol, state_bridge, ws_proto

_LOG = logging.getLogger(__name__)

REPLAY_BUFFER_MAX = 2048
WRITE_TIMEOUT = 15.0
CONTROL_QUEUE_MAX_FRAMES = 64
CONTROL_QUEUE_MAX_BYTES = 16 * 1024
_DROP_PENDING_CLOSE_CODES = frozenset({
    protocol.WS_CLOSE_SLOW_CONSUMER,
    protocol.WS_CLOSE_REPLACED,
    1002,
    1007,
})


@dataclasses.dataclass
class _BotCursor:
    """Isolated per-bot cursor state and bounded replay buffer inside a multi-bot ``WsHub``."""

    bot_id: str
    generation: str = "default"
    head_seq: int = 0
    min_seq: int = 0
    replay: deque[dict] = dataclasses.field(default_factory=lambda: deque(maxlen=REPLAY_BUFFER_MAX))


def _change_row_to_delta(bot_id: str, generation: str, row: dict) -> dict:
    entity = str(row.get("entity_type") or "")
    entity_id = str(row.get("entity_id") or "")
    op = str(row.get("op") or "upsert")
    if op not in protocol.WS_DELTA_OPS:
        op = "upsert"
    raw_payload = row.get("payload_json")
    patch: dict | None = None
    if isinstance(raw_payload, str) and raw_payload:
        try:
            decoded = json.loads(raw_payload)
            if isinstance(decoded, dict):
                patch = decoded
        except ValueError:
            patch = None
    elif isinstance(raw_payload, dict):
        patch = raw_payload
    frame: dict[str, object] = {
        "t": "delta",
        "generation": generation,
        "seq": int(row.get("seq") or 0),
        "entity": entity,
        "id": entity_id,
        "op": op,
        "rev": int(row.get("revision") or 0),
    }
    if bot_id:
        frame["bot_id"] = bot_id
    if patch is not None:
        frame["patch"] = patch
    return frame


class WsSession:
    """Single authenticated ``/api/v1/ws`` connection with bounded frame/byte outbound queue."""

    def __init__(
        self,
        hub: WsHub,
        device_id: str,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ):
        self.hub = hub
        self.device_id = device_id
        self.reader = reader
        self.writer = writer
        self.subscriptions: set[str] = {"*"}
        self.closed = asyncio.Event()
        self.hello_received = False

        try:
            self._loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            self._loop = None
        self._queue: deque[bytes] = deque()
        self._queued_bytes = 0
        self._notify = asyncio.Event()
        self._close_frame: bytes | None = None
        self._drop_pending = False

    def enqueue_json(self, payload: dict) -> bool:
        """Encode ``payload`` as a WS TEXT frame and enqueue if within frame/byte bounds; evict on overflow."""
        if self.closed.is_set():
            return False
        frame = ws_proto.encode(ws_proto.TEXT, json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        if (
            len(self._queue) + 1 > self.hub.max_outbound_frames
            or self._queued_bytes + len(frame) > self.hub.max_outbound_bytes
        ):
            self.trigger_close(protocol.WS_CLOSE_SLOW_CONSUMER, "slow consumer", drop_pending=True)
            return False
        self._queue.append(frame)
        self._queued_bytes += len(frame)
        self._notify.set()
        return True

    def enqueue_control(self, frame: bytes) -> None:
        """Enqueue a bounded control frame (PING/PONG); evict slow clients on control backlog overflow."""
        if self.closed.is_set():
            return
        max_frames = self.hub.max_outbound_frames + CONTROL_QUEUE_MAX_FRAMES
        max_bytes = self.hub.max_outbound_bytes + CONTROL_QUEUE_MAX_BYTES
        if len(self._queue) + 1 > max_frames or self._queued_bytes + len(frame) > max_bytes:
            self.trigger_close(protocol.WS_CLOSE_SLOW_CONSUMER, "control backlog overflow", drop_pending=True)
            return
        self._queue.append(frame)
        self._queued_bytes += len(frame)
        self._notify.set()

    def trigger_close(self, code: int = 1000, reason: str = "", drop_pending: bool = False) -> None:
        """Schedule connection closure with a CLOSE frame; safe from non-loop threads."""
        loop = self._loop
        if loop is not None and not loop.is_closed():
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            if running is not loop:
                with contextlib.suppress(RuntimeError):
                    loop.call_soon_threadsafe(self.trigger_close, code, reason, drop_pending)
                return
        if self.closed.is_set():
            return
        if drop_pending or code in _DROP_PENDING_CLOSE_CODES:
            self._drop_pending = True
            self._queue.clear()
            self._queued_bytes = 0
        self._close_frame = ws_proto.encode_close(code, reason)
        self.closed.set()
        self._notify.set()

    def _bot_scopes(self) -> set[str]:
        return {sub[4:] for sub in self.subscriptions if sub.startswith("bot:") and len(sub) > 4}

    def wants_bot(self, bot_id: str) -> bool:
        """Whether this session's subscriptions include events from ``bot_id``."""
        if not self.subscriptions:
            return False
        if "*" in self.subscriptions:
            return True
        scopes = self._bot_scopes()
        if not scopes:
            return True
        return bool(bot_id) and bot_id in scopes

    def wants_delta(self, bot_id: str, frame: dict) -> bool:
        """Whether this session's 4-layer subscriptions match ``delta`` frame with strict ``bot:<id>`` isolation."""
        if "*" in self.subscriptions:
            return True
        scopes = self._bot_scopes()
        if scopes and (not bot_id or bot_id not in scopes):
            return False
        non_bot_subs = [sub for sub in self.subscriptions if not sub.startswith("bot:")]
        if not non_bot_subs:
            return bool(scopes)
        entity = str(frame.get("entity") or "")
        entity_id = str(frame.get("id") or "")
        if f"entity:{entity}" in self.subscriptions:
            return True
        if entity and entity_id and f"{entity}:{entity_id}" in self.subscriptions:
            return True
        patch = frame.get("patch")
        if isinstance(patch, dict) and patch.get("topic_id") and f"topic:{patch['topic_id']}" in self.subscriptions:
            return True
        return False

    def wants_turn_event(self, topic_id: str, job_key: str, bot_id: str = "") -> bool:
        """Whether this session subscribed to ``turn_live`` / ``turn_step`` for ``(topic_id, job_key, bot_id)``."""
        if "*" in self.subscriptions:
            return True
        scopes = self._bot_scopes()
        if scopes and (not bot_id or bot_id not in scopes):
            return False
        non_bot_subs = [sub for sub in self.subscriptions if not sub.startswith("bot:")]
        if not non_bot_subs:
            return bool(scopes)
        if topic_id and f"topic:{topic_id}" in self.subscriptions:
            return True
        if job_key and f"turn:{job_key}" in self.subscriptions:
            return True
        return False

    async def run(self) -> None:
        """Run concurrent reader, writer and keepalive ping loops, tearing down immediately when either ends."""
        self._loop = asyncio.get_running_loop()
        read_task = asyncio.create_task(self._read_loop())
        writer_task = asyncio.create_task(self._write_loop())
        ping_task = asyncio.create_task(self._ping_loop())
        force_abort = False
        try:
            done, _ = await asyncio.wait({read_task, writer_task}, return_when=asyncio.FIRST_COMPLETED)
            self.closed.set()
            self._notify.set()
            ping_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await ping_task
            if writer_task not in done:
                with contextlib.suppress(asyncio.TimeoutError, Exception):
                    await asyncio.wait_for(writer_task, timeout=2.0)
            if not writer_task.done():
                force_abort = True
                writer_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await writer_task
            if not read_task.done():
                read_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await read_task
        finally:
            self.closed.set()
            self._notify.set()
            for task in (ping_task, read_task, writer_task):
                if not task.done():
                    if task is writer_task:
                        force_abort = True
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await task
            self._close_writer(abort=force_abort)

    def _close_writer(self, abort: bool) -> None:
        try:
            if abort and self.writer.transport is not None:
                self.writer.transport.abort()
            else:
                self.writer.close()
        except OSError:
            pass

    async def _write_loop(self) -> None:
        abort_transport = False
        try:
            while True:
                while self._queue and not self._drop_pending:
                    frame = self._queue.popleft()
                    self._queued_bytes = max(0, self._queued_bytes - len(frame))
                    self.writer.write(frame)
                    await asyncio.wait_for(self.writer.drain(), WRITE_TIMEOUT)
                if self.closed.is_set():
                    if self._close_frame is not None:
                        self.writer.write(self._close_frame)
                        await asyncio.wait_for(self.writer.drain(), 2.0)
                    return
                self._notify.clear()
                await self._notify.wait()
        except asyncio.CancelledError:
            abort_transport = True
            self.closed.set()
            raise
        except (ConnectionError, OSError, asyncio.TimeoutError):
            abort_transport = True
            self.closed.set()
        finally:
            self._close_writer(abort=abort_transport)

    async def _ping_loop(self) -> None:
        while not self.closed.is_set():
            await asyncio.sleep(self.hub.ping_seconds)
            if self.closed.is_set():
                return
            self.enqueue_json({"t": "ping", "ts": int(time.time() * 1000)})

    async def _read_loop(self) -> None:
        async def on_ping(payload: bytes) -> None:
            self.enqueue_control(ws_proto.encode(ws_proto.PONG, payload))

        try:
            while not self.closed.is_set():
                opcode, payload = await ws_proto.read_message(
                    self.reader,
                    on_ping=on_ping,
                    quiet=self.hub.idle_timeout,
                    require_masked=True,
                )
                if opcode == ws_proto.CLOSE:
                    self.trigger_close(1000, "")
                    return
                if opcode != ws_proto.TEXT:
                    continue
                try:
                    msg = json.loads(payload.decode("utf-8"))
                except (UnicodeDecodeError, ValueError):
                    continue
                if not isinstance(msg, dict):
                    continue
                self._handle_client_frame(msg)
        except ws_proto.ProtocolError as exc:
            _LOG.debug("ws protocol error for device %s: %s", self.device_id, exc)
            self.trigger_close(exc.close_code, "protocol error", drop_pending=True)
        except asyncio.TimeoutError:
            self.trigger_close(protocol.WS_CLOSE_GOING_AWAY, "idle timeout")
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            self.closed.set()

    def _handle_client_frame(self, msg: dict) -> None:
        kind = str(msg.get("t") or "")
        if kind == "ping":
            self.enqueue_json({"t": "pong", "ts": msg.get("ts", int(time.time() * 1000))})
            return
        if kind == "pong":
            return
        if kind == "sub":
            channel = str(msg.get("channel") or "").strip()
            if channel:
                self.subscriptions.add(channel)
            return
        if kind == "unsub":
            channel = str(msg.get("channel") or "").strip()
            self.subscriptions.discard(channel)
            return
        if kind == "hello":
            raw_subs = msg.get("subscriptions")
            if isinstance(raw_subs, list):
                cleaned = {str(item).strip() for item in raw_subs if str(item).strip()}
                self.subscriptions = cleaned if cleaned else {"*"}
            raw_cursors = msg.get("cursors")
            if isinstance(raw_cursors, dict):
                self.hello_received = True
                self.hub.answer_hello_multi(self, raw_cursors)
                return
            req_bot = str(msg.get("bot_id") or "")
            req_gen = str(msg.get("generation") or "")
            raw_seq = msg.get("after_seq", 0)
            after_seq = int(raw_seq) if isinstance(raw_seq, int) and not isinstance(raw_seq, bool) else 0
            if self.hub.answer_hello(self, req_gen, after_seq, bot_id=req_bot):
                self.hello_received = True


class WsHub:
    """In-process ``/api/v1/ws`` connection registry, per-bot replay buffers and event fanout coordinator."""

    def __init__(
        self,
        max_outbound_frames: int = protocol.WS_OUTBOUND_MAX_FRAMES,
        max_outbound_bytes: int = protocol.WS_OUTBOUND_MAX_BYTES,
        ping_seconds: float = protocol.WS_PING_SECONDS,
        idle_timeout: float = protocol.WS_IDLE_TIMEOUT_SECONDS,
        replay_limit: int = REPLAY_BUFFER_MAX,
    ):
        self.max_outbound_frames = max(1, int(max_outbound_frames))
        self.max_outbound_bytes = max(1024, int(max_outbound_bytes))
        self.ping_seconds = max(0.5, float(ping_seconds))
        self.idle_timeout = max(1.0, float(idle_timeout))
        self.replay_limit = max(64, int(replay_limit))
        self.sessions: set[WsSession] = set()
        self._cursors: dict[str, _BotCursor] = {}
        self._primary_bot_id: str = ""

    def _cursor_for(self, bot_id: str, create: bool = True) -> _BotCursor:
        key = str(bot_id or "") or self._primary_bot_id
        cursor = self._cursors.get(key)
        if cursor is None and create:
            cursor = _BotCursor(bot_id=key, replay=deque(maxlen=self.replay_limit))
            self._cursors[key] = cursor
            if not self._primary_bot_id or (self._primary_bot_id == "" and key):
                self._primary_bot_id = key
        return cursor if cursor is not None else _BotCursor(bot_id=key, replay=deque(maxlen=self.replay_limit))

    @property
    def generation(self) -> str:
        cursor = self._cursors.get(self._primary_bot_id)
        return cursor.generation if cursor is not None else "default"

    @property
    def head_seq(self) -> int:
        cursor = self._cursors.get(self._primary_bot_id)
        return cursor.head_seq if cursor is not None else 0

    @property
    def min_seq(self) -> int:
        cursor = self._cursors.get(self._primary_bot_id)
        return cursor.min_seq if cursor is not None else 0

    @property
    def _replay(self) -> tuple[tuple[str, dict], ...]:
        combined: list[tuple[str, dict]] = []
        for bid, cursor in self._cursors.items():
            for frame in cursor.replay:
                combined.append((bid, frame))
        return tuple(combined)

    def cursors_snapshot(self) -> dict[str, dict[str, object]]:
        """Return a snapshot mapping each mounted ``bot_id`` to its ``{generation, head_seq, min_seq}``."""
        return {
            bid: {"generation": cur.generation, "head_seq": cur.head_seq, "min_seq": cur.min_seq}
            for bid, cur in sorted(self._cursors.items())
            if bid
        }

    def remove_bot(self, bot_id: str) -> None:
        """Drop cursor state and replay buffer for an unmounted bot."""
        key = str(bot_id or "")
        if not key:
            return
        self._cursors.pop(key, None)
        if self._primary_bot_id == key:
            remaining = sorted(bid for bid in self._cursors if bid)
            self._primary_bot_id = remaining[0] if remaining else ("" if "" in self._cursors else "")

    def set_cursor(self, generation: str, head_seq: int, min_seq: int = 0, bot_id: str = "") -> None:
        """Initialize or reset one bot's canonical cursor state (defaults to primary cursor)."""
        cursor = self._cursor_for(bot_id, create=True)
        new_gen = str(generation or "default")
        if new_gen != cursor.generation:
            cursor.replay.clear()
        cursor.generation = new_gen
        cursor.head_seq = int(head_seq)
        cursor.min_seq = int(min_seq)

    async def serve_connection(
        self,
        device_id: str,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        """Register and run one upgraded ``/api/v1/ws`` session until closed."""
        session = WsSession(self, device_id=device_id, reader=reader, writer=writer)
        self.sessions.add(session)
        try:
            await session.run()
        finally:
            self.sessions.discard(session)

    def _validate_cursor(self, cursor: _BotCursor, req_gen: str, after_seq: int) -> str | None:
        if req_gen and cursor.generation and req_gen != cursor.generation:
            return "generation_changed"
        floor = max(cursor.min_seq - 1, 0)
        if cursor.replay:
            oldest_buffered = int(cursor.replay[0].get("seq") or 0)
            if after_seq < cursor.head_seq and after_seq < oldest_buffered - 1:
                floor = max(floor, oldest_buffered - 1)
        if after_seq < floor or (after_seq < cursor.head_seq and not cursor.replay):
            return "cursor_expired"
        return None

    def answer_hello(self, session: WsSession, req_gen: str, after_seq: int, bot_id: str = "") -> bool:
        """Respond to a single-cursor client ``hello`` frame with ``hello_ok`` + replay or ``resync_required``."""
        cursor = self._cursor_for(bot_id, create=False)
        defect = self._validate_cursor(cursor, req_gen, after_seq)
        if defect is not None:
            notice: dict[str, object] = {
                "t": "resync_required",
                "reason": defect,
                "generation": cursor.generation,
                "head_seq": cursor.head_seq,
            }
            if cursor.bot_id:
                notice["bot_id"] = cursor.bot_id
            session.enqueue_json(notice)
            return False

        hello_ok: dict[str, object] = {
            "t": "hello_ok",
            "generation": cursor.generation,
            "head_seq": cursor.head_seq,
            "min_seq": cursor.min_seq,
            "server_time": round(time.time(), 3),
        }
        if cursor.bot_id:
            hello_ok["bot_id"] = cursor.bot_id
        snap = self.cursors_snapshot()
        if snap:
            hello_ok["cursors"] = snap
        session.enqueue_json(hello_ok)
        for frame in list(cursor.replay):
            if int(frame.get("seq") or 0) > after_seq and session.wants_delta(cursor.bot_id, frame):
                session.enqueue_json(frame)
        return True

    def answer_hello_multi(self, session: WsSession, raw_cursors: dict) -> None:
        """Respond to a multi-bot ``hello`` containing per-bot ``{generation, after_seq}`` cursors."""
        primary = self._cursor_for("", create=False)
        hello_ok: dict[str, object] = {
            "t": "hello_ok",
            "generation": primary.generation,
            "head_seq": primary.head_seq,
            "min_seq": primary.min_seq,
            "cursors": self.cursors_snapshot(),
            "server_time": round(time.time(), 3),
        }
        session.enqueue_json(hello_ok)

        for bid, cursor in sorted(self._cursors.items()):
            if not bid or not session.wants_bot(bid):
                continue
            entry = raw_cursors.get(bid)
            if not isinstance(entry, dict):
                continue
            req_gen = str(entry.get("generation") or "")
            raw_seq = entry.get("after_seq", 0)
            after_seq = int(raw_seq) if isinstance(raw_seq, int) and not isinstance(raw_seq, bool) else 0
            defect = self._validate_cursor(cursor, req_gen, after_seq)
            if defect is not None:
                session.enqueue_json({
                    "t": "resync_required",
                    "bot_id": bid,
                    "reason": defect,
                    "generation": cursor.generation,
                    "head_seq": cursor.head_seq,
                })
                continue
            for frame in list(cursor.replay):
                if int(frame.get("seq") or 0) > after_seq and session.wants_delta(bid, frame):
                    session.enqueue_json(frame)

    def on_state_event(self, event: state_bridge.ChangeBatch | state_bridge.CursorReady | state_bridge.ResyncNotice) -> None:
        """Handle a ``ChangeBatch``, ``CursorReady`` or ``ResyncNotice`` in strict per-bot isolation."""
        bot_id = str(event.bot_id or "")
        cursor = self._cursor_for(bot_id, create=True)
        if isinstance(event, state_bridge.CursorReady):
            self.set_cursor(event.generation, event.head_seq, event.min_seq, bot_id=bot_id)
            return
        if isinstance(event, state_bridge.ResyncNotice):
            self.set_cursor(event.generation, event.head_seq, event.min_seq, bot_id=bot_id)
            notice: dict[str, object] = {
                "t": "resync_required",
                "reason": event.reason,
                "generation": event.generation,
                "head_seq": event.head_seq,
            }
            if bot_id:
                notice["bot_id"] = bot_id
            for session in list(self.sessions):
                if session.hello_received and session.wants_bot(bot_id):
                    session.enqueue_json(notice)
            return

        if event.generation and event.generation != cursor.generation:
            cursor.replay.clear()
            cursor.generation = event.generation
            cursor.head_seq = 0
            cursor.min_seq = 0
        cursor.min_seq = event.min_seq
        cursor.head_seq = max(cursor.head_seq, event.head_seq)
        for row in event.rows:
            delta = _change_row_to_delta(bot_id, cursor.generation, row)
            seq = int(delta["seq"])
            if seq > cursor.head_seq:
                cursor.head_seq = seq
            cursor.replay.append(delta)
            for session in list(self.sessions):
                if session.hello_received and session.wants_delta(bot_id, delta):
                    session.enqueue_json(delta)

    def publish_delta(
        self,
        entity: str,
        entity_id: str,
        op: str = "upsert",
        rev: int = 1,
        patch: dict | None = None,
        seq: int | None = None,
        bot_id: str = "",
    ) -> dict:
        """Publish an incremental ``delta`` frame directly to subscribed clients and that bot's replay buffer."""
        cursor = self._cursor_for(bot_id, create=True)
        next_seq = (cursor.head_seq + 1) if seq is None else int(seq)
        cursor.head_seq = max(cursor.head_seq, next_seq)
        effective_bot = bot_id or cursor.bot_id
        frame: dict[str, object] = {
            "t": "delta",
            "generation": cursor.generation,
            "seq": next_seq,
            "entity": entity,
            "id": entity_id,
            "op": op,
            "rev": int(rev),
        }
        if effective_bot:
            frame["bot_id"] = effective_bot
        if patch is not None:
            frame["patch"] = patch
        cursor.replay.append(frame)
        for session in list(self.sessions):
            if session.hello_received and session.wants_delta(effective_bot, frame):
                session.enqueue_json(frame)
        return frame

    def publish_turn_live(
        self,
        topic_id: str,
        job_key: str,
        track: int,
        live_state: dict,
        bot_id: str = "",
    ) -> None:
        """Fan out a ``turn_live`` runtime status frame to matching subscribers."""
        frame: dict[str, object] = {
            "t": "turn_live",
            "topic_id": topic_id,
            "job_key": job_key,
            "track": int(track),
            "live_state": live_state,
        }
        if bot_id:
            frame["bot_id"] = bot_id
        for session in list(self.sessions):
            if session.hello_received and session.wants_turn_event(topic_id, job_key, bot_id=bot_id):
                session.enqueue_json(frame)

    def publish_turn_step(
        self,
        job_key: str,
        step_seq: int,
        kind: str,
        status: str,
        payload: dict,
        topic_id: str = "",
        bot_id: str = "",
    ) -> None:
        """Fan out a ``turn_step`` execution progress frame to matching subscribers."""
        frame: dict[str, object] = {
            "t": "turn_step",
            "job_key": job_key,
            "step_seq": int(step_seq),
            "kind": kind,
            "status": status,
            "payload": payload,
        }
        if bot_id:
            frame["bot_id"] = bot_id
        for session in list(self.sessions):
            if session.hello_received and session.wants_turn_event(topic_id, job_key, bot_id=bot_id):
                session.enqueue_json(frame)

    def kick_device(self, device_id: str, code: int = protocol.WS_CLOSE_REPLACED, reason: str = "session revoked") -> int:
        """Immediately disconnect all active WS sessions belonging to ``device_id``."""
        kicked = 0
        for session in list(self.sessions):
            if session.device_id == device_id:
                session.trigger_close(code, reason, drop_pending=True)
                kicked += 1
        return kicked

    def broadcast_restarting(self, grace_seconds: int = protocol.WS_RESTART_GRACE_SECONDS, reason: str = "upgrade") -> int:
        """Notify all active WS sessions of an imminent graceful hub restart."""
        frame = {"t": "hub_restarting", "grace_seconds": int(grace_seconds), "reason": str(reason)}
        count = 0
        for session in list(self.sessions):
            if session.enqueue_json(frame):
                count += 1
        return count

    async def close_all(self, code: int = protocol.WS_CLOSE_GOING_AWAY, reason: str = "hub restarting") -> None:
        """Close all connected WS sessions with ``code`` (default 1001) and wait briefly for flush."""
        for session in list(self.sessions):
            session.trigger_close(code, reason)
        deadline = time.monotonic() + 1.5
        while self.sessions and time.monotonic() < deadline:
            await asyncio.sleep(0.02)
