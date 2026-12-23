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
from collections.abc import Callable

from covey.hub import protocol, read_views, state_bridge, ws_proto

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


_DELTA_TABLE_MAP: dict[str, tuple[str, str]] = {
    "turns": ("turn", "job_key"),
    "checkpoints": ("checkpoint", "job_key"),
    "topics": ("topic", "topic_id"),
    "questions": ("question", "token"),
}
_SINGULAR_ENTITIES = frozenset(protocol.WS_ENTITY_TYPES)


_VISIBLE_QUESTIONS_LIMIT = 4096


@dataclasses.dataclass
class _BotCursor:
    """Isolated per-bot cursor state, bridge heartbeat cache and bounded replay buffer inside ``WsHub``."""

    bot_id: str
    generation: str = "default"
    head_seq: int = 0
    last_delta_seq: int = 0
    min_seq: int = 0
    evicted_max_seq: int = 0
    blocked_seq: int | None = None
    blocked_generation: str = ""
    replay: deque[dict] = dataclasses.field(default_factory=deque)
    visible_questions: dict[str, None] = dataclasses.field(default_factory=dict)
    bridge_enabled: bool = False
    bridge_doc: dict[str, object] | None = None
    bridge_last_key: tuple[object, ...] | None = None
    bridge_unread: bool = False  # The last read of the heartbeat failed: ``bridge_doc`` is older than the page database.


def _encode_frame(payload: dict) -> bytes:
    return ws_proto.encode(ws_proto.TEXT, json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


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
        """Encode ``payload`` for this session alone and enqueue it; a frame for many goes through ``WsHub._broadcast``."""
        return self.enqueue_encoded(_encode_frame(payload))

    def enqueue_encoded(self, frame: bytes) -> bool:
        """Enqueue one encoded WS TEXT frame if within frame/byte bounds; evict on overflow."""
        if self.closed.is_set():
            return False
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
        self._bridges: state_bridge.StateBridgeRegistry | None = None

    def bind_bridges(self, bridges: state_bridge.StateBridgeRegistry) -> None:
        """Attach the ``StateBridgeRegistry`` used to hydrate full entity rows on page-DB changes."""
        self._bridges = bridges

    def _refresh_primary_bot_id(self) -> None:
        named = sorted(bid for bid in self._cursors if bid)
        if named:
            self._primary_bot_id = named[0]
        elif "" in self._cursors:
            self._primary_bot_id = ""
        else:
            self._primary_bot_id = ""

    def _cursor_for(self, bot_id: str, create: bool = True) -> _BotCursor:
        key = str(bot_id or "") or self._primary_bot_id
        cursor = self._cursors.get(key)
        if cursor is None and create:
            cursor = _BotCursor(bot_id=key)
            self._cursors[key] = cursor
            self._refresh_primary_bot_id()
        return cursor if cursor is not None else _BotCursor(bot_id=key)

    def _append_replay(self, cursor: _BotCursor, frame: dict) -> None:
        while len(cursor.replay) >= self.replay_limit:
            evicted = cursor.replay.popleft()
            evicted_seq = int(evicted.get("seq") or 0)
            if evicted_seq > cursor.evicted_max_seq:
                cursor.evicted_max_seq = evicted_seq
        cursor.replay.append(frame)

    @property
    def generation(self) -> str:
        cursor = self._cursors.get(self._primary_bot_id)
        return cursor.generation if cursor is not None else "default"

    @property
    def head_seq(self) -> int:
        cursor = self._cursors.get(self._primary_bot_id)
        return cursor.last_delta_seq if cursor is not None else 0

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
            bid: {"generation": cur.generation, "head_seq": cur.last_delta_seq, "min_seq": cur.min_seq}
            for bid, cur in sorted(self._cursors.items())
            if bid
        }

    def remove_bot(self, bot_id: str) -> None:
        """Drop cursor state and replay buffer for an unmounted bot and tell its pages the Bridge is gone."""
        key = str(bot_id or "")
        if not key:
            return
        cursor = self._cursors.pop(key, None)
        self._refresh_primary_bot_id()
        if cursor is None or not cursor.bridge_enabled:
            return
        cursor.bridge_doc = None
        self._maybe_broadcast_bridge(cursor)
        # A page shows the last ``bridge`` frame it got, whichever bot it was about: end on the bots still mounted.
        for other in self._cursors.values():
            other.bridge_last_key = None
            self._maybe_broadcast_bridge(other)

    def set_cursor(
        self,
        generation: str,
        head_seq: int,
        min_seq: int = 0,
        bot_id: str = "",
        *,
        last_delta_seq: int | None = None,
        evicted_max_seq: int | None = None,
    ) -> None:
        """Initialize or reset one bot's canonical cursor state (defaults to primary cursor)."""
        cursor = self._cursor_for(bot_id, create=True)
        new_gen = str(generation or "default")
        if new_gen != cursor.generation:
            cursor.replay.clear()
            cursor.evicted_max_seq = 0
            cursor.visible_questions.clear()
        cursor.generation = new_gen
        cursor.head_seq = int(head_seq)
        cursor.last_delta_seq = int(head_seq) if last_delta_seq is None else int(last_delta_seq)
        cursor.min_seq = int(min_seq)
        cursor.blocked_seq = None
        cursor.blocked_generation = ""
        if evicted_max_seq is not None:
            cursor.evicted_max_seq = int(evicted_max_seq)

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
        if after_seq >= cursor.last_delta_seq:
            return None
        if (
            after_seq < max(cursor.min_seq - 1, 0)
            or after_seq < cursor.evicted_max_seq
            or not cursor.replay
        ):
            return "cursor_expired"
        return None

    def _bridge_frame(self, cursor: _BotCursor, now: float | None = None) -> tuple[dict[str, object], tuple[object, ...]]:
        status = read_views.bridge_status_from_kv(cursor.bridge_doc, now=now)
        frame: dict[str, object] = {"t": "bridge", **status}
        if cursor.bot_id:
            frame["bot_id"] = cursor.bot_id
        # The page ages ``at`` by itself, so every new heartbeat must reach it, not only health transitions.
        health_key = (status["online"], status["at"], status["copy_ok_at"], status["version"], status["reconcile_degraded"])
        return frame, health_key

    def _broadcast(self, payload: dict, wants: Callable[[WsSession], bool]) -> int:
        """Send ``payload`` to every session ``wants`` picks, encoded once for all of them; return how many took it.

        Encoding it per page holds the event loop for tens of milliseconds once dozens of pages are open on a busy host.
        """
        sessions = [session for session in self.sessions if wants(session)]
        if not sessions:
            return 0
        frame = _encode_frame(payload)
        return sum([session.enqueue_encoded(frame) for session in sessions])

    def _maybe_broadcast_bridge(self, cursor: _BotCursor, now: float | None = None) -> None:
        if not cursor.bridge_enabled:
            return
        frame, health_key = self._bridge_frame(cursor, now=now)
        if health_key == cursor.bridge_last_key:
            return
        cursor.bridge_last_key = health_key
        self._broadcast(frame, lambda session: session.hello_received and session.wants_bot(cursor.bot_id))

    def check_bridge_liveness(self, now: float | None = None) -> None:
        """Re-evaluate cached bridge heartbeats so a silent bridge is pushed as offline without a new heartbeat."""
        current = time.time() if now is None else float(now)
        for cursor in list(self._cursors.values()):
            self._maybe_broadcast_bridge(cursor, now=current)

    def answer_hello(self, session: WsSession, req_gen: str, after_seq: int, bot_id: str = "") -> bool:
        """Respond to a single-cursor client ``hello`` frame with ``hello_ok`` + ``bridge`` + replay or ``resync_required``."""
        cursor = self._cursor_for(bot_id, create=False)
        defect = self._validate_cursor(cursor, req_gen, after_seq)
        if defect is not None:
            notice: dict[str, object] = {
                "t": "resync_required",
                "reason": defect,
                "generation": cursor.generation,
                "head_seq": cursor.last_delta_seq,
            }
            if cursor.bot_id:
                notice["bot_id"] = cursor.bot_id
            session.enqueue_json(notice)
            return False

        hello_ok: dict[str, object] = {
            "t": "hello_ok",
            "generation": cursor.generation,
            "head_seq": cursor.last_delta_seq,
            "min_seq": cursor.min_seq,
            "server_time": round(time.time(), 3),
        }
        if cursor.bot_id:
            hello_ok["bot_id"] = cursor.bot_id
        snap = self.cursors_snapshot()
        if snap:
            hello_ok["cursors"] = snap
        session.enqueue_json(hello_ok)
        if cursor.bridge_enabled:
            bridge_frame, _ = self._bridge_frame(cursor)
            session.enqueue_json(bridge_frame)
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
            "head_seq": primary.last_delta_seq,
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
                    "head_seq": cursor.last_delta_seq,
                })
                continue
            if cursor.bridge_enabled:
                bridge_frame, _ = self._bridge_frame(cursor)
                session.enqueue_json(bridge_frame)
            for frame in list(cursor.replay):
                if int(frame.get("seq") or 0) > after_seq and session.wants_delta(bid, frame):
                    session.enqueue_json(frame)

    def _fanout_delta(self, cursor: _BotCursor, bot_id: str, frame: dict) -> None:
        seq = int(frame.get("seq") or 0)
        if seq > cursor.last_delta_seq:
            cursor.last_delta_seq = seq
        if seq > cursor.head_seq:
            cursor.head_seq = seq
        self._append_replay(cursor, frame)
        self._broadcast(frame, lambda session: session.hello_received and session.wants_delta(bot_id, frame))

    @staticmethod
    def _hydration_spec(row: dict) -> tuple[str, dict[str, object]] | None:
        if int(row.get("quiet") or 0) != 0:
            return None
        op = str(row.get("op") or "upsert")
        if op == "delete":
            return None
        table = str(row.get("entity_type") or "")
        entity_id = str(row.get("entity_id") or "")
        if table in _DELTA_TABLE_MAP:
            return (table, {_DELTA_TABLE_MAP[table][1]: entity_id})
        if table == "workflows" and entity_id.startswith("page_op:"):
            return ("workflows", {"kind": "page_op", "wf_id": entity_id[8:]})
        if table == "turn_steps" and ":" in entity_id:
            job_key, raw_seq = entity_id.rsplit(":", 1)
            if job_key and raw_seq.isascii() and raw_seq.isdigit():
                return ("turn_steps", {"job_key": job_key, "step_seq": int(raw_seq)})
        if table == "kv_settings" and entity_id == "page:bridge":
            return ("kv_settings", {"namespace": "page", "key": "bridge"})
        return None

    @staticmethod
    def _is_required_delta_key(table: str, entity_id: str) -> bool:
        return table in _DELTA_TABLE_MAP or (table == "workflows" and entity_id.startswith("page_op:"))

    def _invalidate_cursor_and_resync(
        self,
        bot_id: str,
        *,
        reason: str,
        generation: str,
        min_seq: int,
        head_seq: int,
        last_delta_seq: int,
    ) -> None:
        cursor = self._cursor_for(bot_id, create=True)
        cursor.replay.clear()
        cursor.blocked_seq = None
        cursor.blocked_generation = ""
        self.set_cursor(
            generation,
            head_seq,
            min_seq,
            bot_id=bot_id,
            last_delta_seq=last_delta_seq,
            evicted_max_seq=last_delta_seq,
        )
        notice: dict[str, object] = {
            "t": "resync_required",
            "reason": reason,
            "generation": generation,
            "head_seq": last_delta_seq,
        }
        if bot_id:
            notice["bot_id"] = bot_id
        self._broadcast(notice, lambda session: session.hello_received and session.wants_bot(bot_id))

    async def handle_state_event(
        self,
        event: (
            state_bridge.ChangeBatch
            | state_bridge.CursorReady
            | state_bridge.ResyncNotice
            | state_bridge.BridgeReconnected
        ),
    ) -> None:
        """Async state-bridge listener that hydrates page-DB rows and fans out singular deltas / steps / bridge."""
        bot_id = str(event.bot_id or "")
        bridge = self._bridges.get(bot_id) if self._bridges is not None else None
        if isinstance(event, state_bridge.CursorReady):
            self.on_state_event(event)
            if bridge is not None:
                await self._refresh_bridge_status(bot_id, bridge)
            return
        if isinstance(event, state_bridge.ResyncNotice):
            self.on_state_event(event)
            if bridge is not None:
                await self._refresh_bridge_status(bot_id, bridge)
            return
        if isinstance(event, state_bridge.BridgeReconnected):
            if bridge is not None:
                await self._refresh_bridge_status(bot_id, bridge)
            return

        cursor = self._cursor_for(bot_id, create=True)
        if cursor.blocked_seq is not None and (
            not event.generation
            or event.generation == cursor.blocked_generation
            or event.generation == cursor.generation
        ):
            non_quiet_seqs = [int(row.get("seq") or 0) for row in event.rows if int(row.get("quiet") or 0) == 0]
            if non_quiet_seqs and min(non_quiet_seqs) > cursor.blocked_seq:
                target_head = max(cursor.head_seq, event.head_seq)
                target_delta = max(
                    cursor.last_delta_seq,
                    event.last_delta_seq if event.last_delta_seq is not None else event.head_seq,
                )
                self._invalidate_cursor_and_resync(
                    bot_id,
                    reason="cursor_expired",
                    generation=event.generation or cursor.generation,
                    min_seq=event.min_seq,
                    head_seq=target_head,
                    last_delta_seq=target_delta,
                )
                return

        hydrated: dict[tuple[str, str], dict | None] = {}
        enriched_topics: dict[str, dict[str, object]] = {}
        failed_required: dict[tuple[str, str], str] = {}
        if bridge is not None:
            needed: dict[tuple[str, str], tuple[str, dict[str, object]]] = {}
            for row in event.rows:
                spec = self._hydration_spec(row)
                if spec is not None:
                    cache_key = (str(row.get("entity_type") or ""), str(row.get("entity_id") or ""))
                    needed.setdefault(cache_key, spec)
            if needed:
                keys = list(needed.keys())
                results = await asyncio.gather(
                    *(
                        bridge.query("table.get", {"table": table, "key": key})
                        for table, key in (needed[k] for k in keys)
                    ),
                    return_exceptions=True,
                )
                topic_rows_to_enrich: list[tuple[str, dict]] = []
                for cache_key, res in zip(keys, results):
                    if isinstance(res, asyncio.CancelledError):
                        raise res
                    if isinstance(res, dict) and res.get("found") and isinstance(res.get("row"), dict):
                        hydrated[cache_key] = res["row"]
                        if cache_key[0] == "topics":
                            topic_rows_to_enrich.append((cache_key[1], res["row"]))
                    elif isinstance(res, dict):
                        hydrated[cache_key] = None
                    else:
                        _LOG.warning("ws_hub hydration failed for %s %s: %s", bot_id, cache_key, res)
                        if self._is_required_delta_key(cache_key[0], cache_key[1]):
                            failed_required[cache_key] = str(res)

                if topic_rows_to_enrich and not failed_required:
                    topic_results = await asyncio.gather(
                        *(read_views.enrich_topic_row(trow, bridge) for _, trow in topic_rows_to_enrich),
                        return_exceptions=True,
                    )
                    for (tid, _), tres in zip(topic_rows_to_enrich, topic_results):
                        if isinstance(tres, asyncio.CancelledError):
                            raise tres
                        if isinstance(tres, dict):
                            enriched_topics[tid] = tres
                        else:
                            _LOG.warning("ws_hub topic enrich failed for %s %s: %s", bot_id, tid, tres)
                            failed_required[("topics", tid)] = str(tres)

        if failed_required:
            failed_seqs = [
                int(row.get("seq") or 0)
                for row in event.rows
                if int(row.get("quiet") or 0) == 0
                and (str(row.get("entity_type") or ""), str(row.get("entity_id") or "")) in failed_required
            ]
            failed_seq = min(failed_seqs) if failed_seqs else event.head_seq
            failed_gen = event.generation or cursor.generation
            if cursor.blocked_seq is None or cursor.blocked_generation != failed_gen or failed_seq < cursor.blocked_seq:
                cursor.blocked_seq = failed_seq
                cursor.blocked_generation = failed_gen
            raise state_bridge.ListenerRetryError(
                f"ws_hub hydration failed for {bot_id} seq={failed_seq}: {next(iter(failed_required.values()))}"
            )

        cursor.blocked_seq = None
        cursor.blocked_generation = ""
        self._apply_change_batch(event, hydrated, enriched_topics)

    async def _refresh_bridge_status(self, bot_id: str, bridge: state_bridge.BotStateBridge) -> None:
        """Read the bot's Bridge heartbeat and push what changed; a failed read keeps the last one and is read again."""
        cursor = self._cursor_for(bot_id, create=True)
        doc_before = cursor.bridge_doc
        try:
            res = await bridge.query(
                "table.get",
                {"table": "kv_settings", "key": {"namespace": "page", "key": "bridge"}},
            )
        except (state_bridge.StateBridgeError, OSError, asyncio.TimeoutError, ValueError) as exc:
            if isinstance(exc, state_bridge.StateBridgeError) and exc.code == "unknown_op":
                return
            _LOG.debug("ws_hub bridge refresh failed for %s: %s", bot_id, exc)
            cursor.bridge_unread = True
            return
        if self._cursors.get(cursor.bot_id) is not cursor or cursor.bridge_doc is not doc_before:
            return  # Unmounted, or a newer heartbeat came in while this one was being read.
        cursor.bridge_enabled = True
        cursor.bridge_unread = False
        row = res.get("row") if res.get("found") and isinstance(res.get("row"), dict) else None
        cursor.bridge_doc = read_views.parse_json_dict(row.get("value_json")) if row else None
        self._maybe_broadcast_bridge(cursor)

    async def refresh_unread_bridges(self) -> None:
        """Read again each Bridge heartbeat whose last read failed: a Bridge gone by then writes no other to push."""
        if self._bridges is None:
            return
        unread = [cursor.bot_id for cursor in self._cursors.values() if cursor.bridge_unread]
        await asyncio.gather(*(
            self._refresh_bridge_status(bot_id, bridge)
            for bot_id in unread
            if (bridge := self._bridges.get(bot_id)) is not None
        ))

    def _apply_change_batch(
        self,
        event: state_bridge.ChangeBatch,
        hydrated: dict[tuple[str, str], dict | None],
        enriched_topics: dict[str, dict[str, object]] | None = None,
    ) -> None:
        bot_id = str(event.bot_id or "")
        cursor = self._cursor_for(bot_id, create=True)
        if event.generation and event.generation != cursor.generation:
            cursor.replay.clear()
            cursor.evicted_max_seq = 0
            cursor.visible_questions.clear()
            cursor.generation = event.generation
            cursor.head_seq = 0
            cursor.last_delta_seq = 0
            cursor.min_seq = 0
        cursor.min_seq = event.min_seq
        cursor.head_seq = max(cursor.head_seq, event.head_seq)
        topic_patches = enriched_topics or {}

        for row in event.rows:
            if int(row.get("quiet") or 0) != 0:
                continue
            table = str(row.get("entity_type") or "")
            entity_id = str(row.get("entity_id") or "")
            seq = int(row.get("seq") or 0)
            op = str(row.get("op") or "upsert")
            if op not in protocol.WS_DELTA_OPS:
                op = "upsert"

            if table in _DELTA_TABLE_MAP:
                entity = _DELTA_TABLE_MAP[table][0]
                if op == "delete":
                    if table == "questions":
                        cursor.visible_questions.pop(entity_id, None)
                    frame: dict[str, object] = {
                        "t": "delta",
                        "generation": cursor.generation,
                        "seq": seq,
                        "entity": entity,
                        "id": entity_id,
                        "op": "delete",
                        "rev": int(row.get("revision") or 0),
                    }
                    if bot_id:
                        frame["bot_id"] = bot_id
                    self._fanout_delta(cursor, bot_id, frame)
                    continue
                full_row = hydrated.get((table, entity_id))
                if full_row is None:
                    continue
                if table == "turns":
                    patch = read_views.turn_object(full_row, include_body=True)
                elif table == "checkpoints":
                    patch = read_views.checkpoint_object(full_row)
                elif table == "topics":
                    patch = topic_patches.get(entity_id)
                    if patch is None:
                        continue
                else:
                    q_status = read_views.question_status(full_row)
                    if q_status == "held":
                        q_rev = int(full_row.get("revision") or 0)
                        was_visible = (entity_id in cursor.visible_questions) or (q_rev > 1)
                        cursor.visible_questions.pop(entity_id, None)
                        if not was_visible:
                            continue
                        patch = read_views.question_hidden_patch(full_row)
                    else:
                        if entity_id not in cursor.visible_questions and len(cursor.visible_questions) >= _VISIBLE_QUESTIONS_LIMIT:
                            cursor.visible_questions.pop(next(iter(cursor.visible_questions)))
                        cursor.visible_questions[entity_id] = None
                        patch = read_views.question_object(full_row)
                frame = {
                    "t": "delta",
                    "generation": cursor.generation,
                    "seq": seq,
                    "entity": entity,
                    "id": entity_id,
                    "op": "upsert",
                    "rev": int(patch["rev"]),
                    "patch": patch,
                }
                if bot_id:
                    frame["bot_id"] = bot_id
                self._fanout_delta(cursor, bot_id, frame)
                continue

            if table == "workflows" and entity_id.startswith("page_op:"):
                op_id = entity_id[8:]
                if op == "delete":
                    frame = {
                        "t": "delta",
                        "generation": cursor.generation,
                        "seq": seq,
                        "entity": "page_op",
                        "id": op_id,
                        "op": "delete",
                        "rev": int(row.get("revision") or 0),
                    }
                    if bot_id:
                        frame["bot_id"] = bot_id
                    self._fanout_delta(cursor, bot_id, frame)
                    continue
                full_row = hydrated.get((table, entity_id))
                if full_row is None:
                    continue
                patch = read_views.page_op_object(full_row)
                frame = {
                    "t": "delta",
                    "generation": cursor.generation,
                    "seq": seq,
                    "entity": "page_op",
                    "id": op_id,
                    "op": "upsert",
                    "rev": int(patch["rev"]),
                    "patch": patch,
                }
                if bot_id:
                    frame["bot_id"] = bot_id
                self._fanout_delta(cursor, bot_id, frame)
                continue

            if table == "turn_steps":
                if op == "delete":
                    continue
                full_row = hydrated.get((table, entity_id))
                if full_row is None:
                    continue
                step = read_views.turn_step_object(full_row)
                payload_dict = step["payload"] if isinstance(step.get("payload"), dict) else {}
                self.publish_turn_step(
                    job_key=str(step["job_key"]),
                    step_seq=int(step["step_seq"]),
                    kind=str(step["kind"]),
                    status=str(step["status"]),
                    payload=payload_dict,
                    topic_id=str(payload_dict.get("topic_id") or ""),
                    bot_id=bot_id,
                    ts=step.get("ts") if isinstance(step.get("ts"), (int, float)) else None,
                )
                continue

            if table == "kv_settings" and entity_id == "page:bridge":
                if op != "delete" and (table, entity_id) not in hydrated:
                    # Not read is not gone: the last heartbeat goes on ageing, and is read again.
                    cursor.bridge_unread = True
                    continue
                full_row = None if op == "delete" else hydrated[(table, entity_id)]
                cursor.bridge_enabled = True
                cursor.bridge_unread = False
                cursor.bridge_doc = read_views.parse_json_dict(full_row.get("value_json")) if full_row else None
                self._maybe_broadcast_bridge(cursor)
                continue

            if table in _SINGULAR_ENTITIES:
                delta = _change_row_to_delta(bot_id, cursor.generation, row)
                self._fanout_delta(cursor, bot_id, delta)

        if event.last_delta_seq is not None and event.last_delta_seq > cursor.last_delta_seq:
            cursor.last_delta_seq = event.last_delta_seq

    def on_state_event(
        self,
        event: (
            state_bridge.ChangeBatch
            | state_bridge.CursorReady
            | state_bridge.ResyncNotice
            | state_bridge.BridgeReconnected
        ),
    ) -> None:
        """Handle a ``ChangeBatch``, ``CursorReady``, ``ResyncNotice`` or ``BridgeReconnected`` in strict per-bot isolation."""
        bot_id = str(event.bot_id or "")
        if isinstance(event, state_bridge.BridgeReconnected):
            return
        if isinstance(event, state_bridge.CursorReady):
            effective_delta = event.head_seq if event.last_delta_seq is None else event.last_delta_seq
            self.set_cursor(
                event.generation,
                event.head_seq,
                event.min_seq,
                bot_id=bot_id,
                last_delta_seq=effective_delta,
                evicted_max_seq=effective_delta,
            )
            return
        if isinstance(event, state_bridge.ResyncNotice):
            effective_delta = event.head_seq if event.last_delta_seq is None else event.last_delta_seq
            self._invalidate_cursor_and_resync(
                bot_id,
                reason=event.reason,
                generation=event.generation,
                min_seq=event.min_seq,
                head_seq=event.head_seq,
                last_delta_seq=effective_delta,
            )
            return

        self._apply_change_batch(event, {})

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
        next_seq = (cursor.last_delta_seq + 1) if seq is None else int(seq)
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
        self._fanout_delta(cursor, effective_bot, frame)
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
        self._broadcast(
            frame, lambda session: session.hello_received and session.wants_turn_event(topic_id, job_key, bot_id=bot_id)
        )

    def publish_turn_step(
        self,
        job_key: str,
        step_seq: int,
        kind: str,
        status: str,
        payload: dict,
        topic_id: str = "",
        bot_id: str = "",
        ts: float | None = None,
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
        if ts is not None:
            frame["ts"] = float(ts)
        self._broadcast(
            frame, lambda session: session.hello_received and session.wants_turn_event(topic_id, job_key, bot_id=bot_id)
        )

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
        return self._broadcast(frame, lambda _session: True)

    async def close_all(self, code: int = protocol.WS_CLOSE_GOING_AWAY, reason: str = "hub restarting") -> None:
        """Close all connected WS sessions with ``code`` (default 1001) and wait briefly for flush."""
        for session in list(self.sessions):
            session.trigger_close(code, reason)
        deadline = time.monotonic() + 1.5
        while self.sessions and time.monotonic() < deadline:
            await asyncio.sleep(0.02)
