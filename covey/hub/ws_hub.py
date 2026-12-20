"""Multiplexed ``/api/v1/ws`` cursor hub with 4-layer subscriptions, backpressure and graceful drain.

Fans out incremental ``delta`` frames from ``state_bridge`` plus ``turn_live`` / ``turn_step`` frames to
all authenticated browser clients, evicts slow consumers past 512 frames or 4 MiB with Close ``4008``,
instantly disconnects revoked devices and broadcasts ``hub_restarting(grace_seconds=30)`` before Close ``1001``.
Standard library only.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections import deque

from covey.hub import protocol, state_bridge, ws_proto

_LOG = logging.getLogger(__name__)

REPLAY_BUFFER_MAX = 2048
WRITE_TIMEOUT = 15.0


def _change_row_to_delta(generation: str, row: dict) -> dict:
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

        self._queue: deque[bytes] = deque()
        self._queued_bytes = 0
        self._notify = asyncio.Event()
        self._close_frame: bytes | None = None
        self._slow_evicted = False

    def enqueue_json(self, payload: dict) -> bool:
        """Encode ``payload`` as a WS TEXT frame and enqueue if within frame/byte bounds; evict on overflow."""
        if self.closed.is_set():
            return False
        frame = ws_proto.encode(ws_proto.TEXT, json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        if (
            len(self._queue) + 1 > self.hub.max_outbound_frames
            or self._queued_bytes + len(frame) > self.hub.max_outbound_bytes
        ):
            self._slow_evicted = True
            self.trigger_close(protocol.WS_CLOSE_SLOW_CONSUMER, "slow consumer")
            return False
        self._queue.append(frame)
        self._queued_bytes += len(frame)
        self._notify.set()
        return True

    def enqueue_control(self, frame: bytes) -> None:
        """Enqueue a small control frame (PING/PONG) without tripping data-queue limits."""
        if self.closed.is_set():
            return
        self._queue.append(frame)
        self._queued_bytes += len(frame)
        self._notify.set()

    def trigger_close(self, code: int = 1000, reason: str = "") -> None:
        """Schedule connection closure with a CLOSE frame; idempotent."""
        if self.closed.is_set():
            return
        self._close_frame = ws_proto.encode_close(code, reason)
        self.closed.set()
        self._notify.set()

    def wants_delta(self, bot_id: str, frame: dict) -> bool:
        """Whether this session's 4-layer subscriptions match ``delta`` frame."""
        if "*" in self.subscriptions:
            return True
        if bot_id and f"bot:{bot_id}" in self.subscriptions:
            return True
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

    def wants_turn_event(self, topic_id: str, job_key: str) -> bool:
        """Whether this session subscribed to ``turn_live`` / ``turn_step`` for ``(topic_id, job_key)``."""
        if "*" in self.subscriptions:
            return True
        if topic_id and f"topic:{topic_id}" in self.subscriptions:
            return True
        if job_key and f"turn:{job_key}" in self.subscriptions:
            return True
        return False

    async def run(self) -> None:
        """Run concurrent reader, writer and keepalive ping loops until closed."""
        writer_task = asyncio.create_task(self._write_loop())
        ping_task = asyncio.create_task(self._ping_loop())
        try:
            await self._read_loop()
        finally:
            self.closed.set()
            self._notify.set()
            ping_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await ping_task
            with contextlib.suppress(asyncio.TimeoutError, Exception):
                await asyncio.wait_for(writer_task, timeout=2.0)
            if not writer_task.done():
                writer_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await writer_task
            try:
                self.writer.close()
            except OSError:
                pass

    async def _write_loop(self) -> None:
        try:
            while True:
                while self._queue and not self._slow_evicted:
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
        except (ConnectionError, OSError, asyncio.TimeoutError):
            self.closed.set()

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
            self.trigger_close(1002, "protocol error")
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
            self.hello_received = True
            raw_subs = msg.get("subscriptions")
            if isinstance(raw_subs, list):
                cleaned = {str(item).strip() for item in raw_subs if str(item).strip()}
                self.subscriptions = cleaned if cleaned else {"*"}
            req_gen = str(msg.get("generation") or "")
            raw_seq = msg.get("after_seq", 0)
            after_seq = int(raw_seq) if isinstance(raw_seq, int) and not isinstance(raw_seq, bool) else 0
            self.hub.answer_hello(self, req_gen, after_seq)


class WsHub:
    """In-process ``/api/v1/ws`` connection registry, replay buffer and event fanout coordinator."""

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
        self.sessions: set[WsSession] = set()
        self.generation: str = "default"
        self.head_seq: int = 0
        self.min_seq: int = 0
        self._replay: deque[tuple[str, dict]] = deque(maxlen=max(64, int(replay_limit)))

    def set_cursor(self, generation: str, head_seq: int, min_seq: int = 0) -> None:
        """Initialize or reset the current canonical cursor state."""
        if generation != self.generation:
            self._replay.clear()
        self.generation = str(generation or "default")
        self.head_seq = int(head_seq)
        self.min_seq = int(min_seq)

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

    def answer_hello(self, session: WsSession, req_gen: str, after_seq: int) -> None:
        """Respond to a client ``hello`` frame with ``hello_ok`` + replay or ``resync_required``."""
        if req_gen and self.generation and req_gen != self.generation:
            session.enqueue_json({
                "t": "resync_required",
                "reason": "generation_changed",
                "generation": self.generation,
                "head_seq": self.head_seq,
            })
            return

        floor = max(self.min_seq - 1, 0)
        if self._replay:
            oldest_buffered = int(self._replay[0][1].get("seq") or 0)
            if after_seq < self.head_seq and after_seq < oldest_buffered - 1:
                floor = max(floor, oldest_buffered - 1)

        if after_seq < floor or (after_seq < self.head_seq and not self._replay):
            session.enqueue_json({
                "t": "resync_required",
                "reason": "cursor_expired",
                "generation": self.generation,
                "head_seq": self.head_seq,
            })
            return

        session.enqueue_json({
            "t": "hello_ok",
            "generation": self.generation,
            "head_seq": self.head_seq,
            "min_seq": self.min_seq,
            "server_time": round(time.time(), 3),
        })
        for bot_id, frame in list(self._replay):
            if int(frame.get("seq") or 0) > after_seq and session.wants_delta(bot_id, frame):
                session.enqueue_json(frame)

    def on_state_event(self, event: state_bridge.ChangeBatch | state_bridge.CursorReady | state_bridge.ResyncNotice) -> None:
        """Handle a ``ChangeBatch``, ``CursorReady`` or ``ResyncNotice`` from ``StateBridgeRegistry``."""
        if isinstance(event, state_bridge.CursorReady):
            if self.generation == "default" or self.generation == event.generation:
                self.set_cursor(event.generation, event.head_seq, event.min_seq)
            return
        if isinstance(event, state_bridge.ResyncNotice):
            self.set_cursor(event.generation, event.head_seq, event.min_seq)
            notice = {
                "t": "resync_required",
                "reason": event.reason,
                "generation": event.generation,
                "head_seq": event.head_seq,
            }
            for session in list(self.sessions):
                session.enqueue_json(notice)
            return

        if event.generation and event.generation != self.generation:
            self._replay.clear()
            self.generation = event.generation
        self.min_seq = event.min_seq
        self.head_seq = max(self.head_seq, event.head_seq)
        for row in event.rows:
            delta = _change_row_to_delta(self.generation, row)
            seq = int(delta["seq"])
            if seq > self.head_seq:
                self.head_seq = seq
            self._replay.append((event.bot_id, delta))
            for session in list(self.sessions):
                if session.wants_delta(event.bot_id, delta):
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
        """Publish an incremental ``delta`` frame directly to subscribed clients and replay buffer."""
        next_seq = (self.head_seq + 1) if seq is None else int(seq)
        self.head_seq = max(self.head_seq, next_seq)
        frame: dict[str, object] = {
            "t": "delta",
            "generation": self.generation,
            "seq": next_seq,
            "entity": entity,
            "id": entity_id,
            "op": op,
            "rev": int(rev),
        }
        if patch is not None:
            frame["patch"] = patch
        self._replay.append((bot_id, frame))
        for session in list(self.sessions):
            if session.wants_delta(bot_id, frame):
                session.enqueue_json(frame)
        return frame

    def publish_turn_live(self, topic_id: str, job_key: str, track: int, live_state: dict) -> None:
        """Fan out a ``turn_live`` runtime status frame to matching subscribers."""
        frame = {
            "t": "turn_live",
            "topic_id": topic_id,
            "job_key": job_key,
            "track": int(track),
            "live_state": live_state,
        }
        for session in list(self.sessions):
            if session.wants_turn_event(topic_id, job_key):
                session.enqueue_json(frame)

    def publish_turn_step(
        self,
        job_key: str,
        step_seq: int,
        kind: str,
        status: str,
        payload: dict,
        topic_id: str = "",
    ) -> None:
        """Fan out a ``turn_step`` execution progress frame to matching subscribers."""
        frame = {
            "t": "turn_step",
            "job_key": job_key,
            "step_seq": int(step_seq),
            "kind": kind,
            "status": status,
            "payload": payload,
        }
        for session in list(self.sessions):
            if session.wants_turn_event(topic_id, job_key):
                session.enqueue_json(frame)

    def kick_device(self, device_id: str, code: int = protocol.WS_CLOSE_REPLACED, reason: str = "session revoked") -> int:
        """Immediately disconnect all active WS sessions belonging to ``device_id``."""
        kicked = 0
        for session in list(self.sessions):
            if session.device_id == device_id:
                session.trigger_close(code, reason)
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
