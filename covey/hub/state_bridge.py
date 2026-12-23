"""Non-blocking asyncio UDS client bridging ``covey-hub`` to mounted ``covey-state`` instances.

Reuses pure-stdlib ``covey.state.wire`` framing over ``asyncio.open_unix_connection`` with protocol v3
handshake (``hello(proto_min=3, proto_max=3)``), maintaining exactly one ``changes.watch`` long-poll
connection and a 2-4 connection short-query pool per mounted bot, fanning out updates in-process to
all connected browser WebSocket clients. Standard library and ``covey.state`` only.
"""
from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import inspect
import itertools
import json
import logging
import os
import time
from collections import deque
from pathlib import Path

from covey.core import browser_client, env as cenv, file_lock, paths
from covey.state import place, wire
from covey.hub import version as hub_version

_LOG = logging.getLogger(__name__)

PROTO_V3 = 3
WATCH_WAIT_MS = 25000
WATCH_LIMIT = 500
WATCH_TIMEOUT_SLACK = 5.0
QUERY_TIMEOUT = 5.0
POOL_MIN = 2
POOL_MAX = 4
BACKOFF_MIN = 0.05
BACKOFF_MAX = 2.0
DISCOVERY_INTERVAL = 10.0
MAX_HYDRATION_RETRIES = 3


class StateBridgeError(Exception):
    """Structured error returned by ``covey-state`` including optional 4-key ``detail``."""

    def __init__(self, code: str, message: str, detail: dict | None = None):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.detail = detail


class ListenerRetryError(Exception):
    """Raised by a listener when a ``ChangeBatch`` failed hydration and must be retried without advancing cursors."""


@dataclasses.dataclass(frozen=True)
class ChangeBatch:
    """Batch of incremental ``changes`` rows received from one mounted bot's ``changes.watch`` stream."""

    bot_id: str
    generation: str
    rows: tuple[dict, ...]
    head_seq: int
    min_seq: int
    epoch: int | None = None
    last_delta_seq: int | None = None
    more: bool = False


@dataclasses.dataclass(frozen=True)
class CursorReady:
    """Initial cursor snapshot emitted once a mounted bot completes v3 ``hello``."""

    bot_id: str
    generation: str
    head_seq: int
    min_seq: int
    epoch: int | None = None
    last_delta_seq: int | None = None


@dataclasses.dataclass(frozen=True)
class ResyncNotice:
    """Cursor invalidation notice emitted when ``generation_changed`` or ``cursor_expired`` occurs."""

    bot_id: str
    reason: str
    generation: str
    min_seq: int
    head_seq: int
    last_delta_seq: int | None = None


@dataclasses.dataclass(frozen=True)
class BridgeReconnected:
    """Emitted when the watcher reconnects to the same generation so listeners refresh volatile state."""

    bot_id: str
    generation: str
    epoch: int | None = None


async def _write_frame(writer: asyncio.StreamWriter, message: dict, timeout: float) -> None:
    writer.write(wire.encode(message))
    await asyncio.wait_for(writer.drain(), timeout)


async def _read_frame(reader: asyncio.StreamReader, timeout: float) -> dict:
    try:
        raw_head = await asyncio.wait_for(reader.readexactly(wire.HEADER.size), timeout)
        (size,) = wire.HEADER.unpack(raw_head)
        if size > wire.MAX_FRAME:
            raise wire.TooLarge(f"state frame {size} exceeds {wire.MAX_FRAME}")
        body = await asyncio.wait_for(reader.readexactly(size), timeout) if size else b""
    except (asyncio.IncompleteReadError, EOFError):
        raise ConnectionError("state socket closed (EOF)") from None
    parsed = json.loads(body.decode("utf-8"))
    if not isinstance(parsed, dict):
        raise ValueError("state frame is not a JSON object")
    return parsed


def _parse_reply(raw: dict, request_id: int) -> tuple[dict, int | None, str, str]:
    if raw.get("id") != request_id:
        raise ValueError(f"reply id {raw.get('id')!r} != {request_id}")
    raw_epoch = raw.get("epoch")
    epoch = raw_epoch if isinstance(raw_epoch, int) and not isinstance(raw_epoch, bool) else None
    generation = str(raw.get("generation") or "")
    mode = str(raw.get("mode") or "")
    if raw.get("ok"):
        result = raw.get("result")
        return (result if isinstance(result, dict) else {}), epoch, generation, mode
    err = raw.get("error") if isinstance(raw.get("error"), dict) else {}
    raw_detail = err.get("detail")
    detail = raw_detail if isinstance(raw_detail, dict) else None
    raise StateBridgeError(str(err.get("code") or "internal"), str(err.get("message") or ""), detail=detail)


class _AsyncStateConn:
    """Single async Unix-socket connection speaking ``covey.state.wire`` with v3 hello."""

    def __init__(self, socket_path: Path, release_name: str):
        self.socket_path = socket_path
        self.release_name = release_name
        self.reader: asyncio.StreamReader | None = None
        self.writer: asyncio.StreamWriter | None = None
        self._req_ids = itertools.count(1)
        self.epoch: int | None = None
        self.generation: str = ""
        self.mode: str = ""

    @property
    def connected(self) -> bool:
        return (
            self.reader is not None
            and self.writer is not None
            and not self.writer.is_closing()
            and not self.reader.at_eof()
        )

    async def connect(self, timeout: float = QUERY_TIMEOUT) -> dict:
        self.close()
        with browser_client.short(self.socket_path) as addr:
            reader, writer = await asyncio.wait_for(
                asyncio.open_unix_connection(addr, limit=wire.MAX_FRAME),
                timeout,
            )
        self.reader, self.writer = reader, writer
        try:
            hello_req = {
                "id": 0,
                "op": "hello",
                "args": {
                    "proto_min": PROTO_V3,
                    "proto_max": PROTO_V3,
                    "role": "hub",
                    "release": self.release_name,
                    "pid": os.getpid(),
                },
            }
            await _write_frame(writer, hello_req, timeout)
            raw = await _read_frame(reader, timeout)
            result, epoch, generation, mode = _parse_reply(raw, 0)
            self.epoch = epoch
            self.generation = generation or str(result.get("generation") or "")
            self.mode = mode or str(result.get("mode") or "")
            return result
        except BaseException:
            self.close()
            raise

    async def call(self, op: str, args: dict | None = None, timeout: float = QUERY_TIMEOUT) -> tuple[dict, int | None]:
        if not self.connected or self.reader is None or self.writer is None:
            raise ConnectionError("state connection is not open")
        req_id = next(self._req_ids)
        await _write_frame(self.writer, {"id": req_id, "op": op, "args": args or {}}, timeout)
        raw = await _read_frame(self.reader, timeout)
        raw_epoch = raw.get("epoch")
        if isinstance(raw_epoch, int) and not isinstance(raw_epoch, bool):
            self.epoch = raw_epoch
        raw_gen = raw.get("generation")
        if isinstance(raw_gen, str) and raw_gen:
            self.generation = raw_gen
        result, epoch, generation, mode = _parse_reply(raw, req_id)
        if epoch is not None:
            self.epoch = epoch
        if generation:
            self.generation = generation
        if mode:
            self.mode = mode
        return result, epoch

    def close(self) -> None:
        writer = self.writer
        self.reader = None
        self.writer = None
        if writer is not None:
            with contextlib.suppress(OSError, RuntimeError):
                writer.close()


class BotStateBridge:
    """One mounted bot's single ``changes.watch`` stream plus a bounded short-query UDS pool."""

    def __init__(
        self,
        bot_id: str,
        socket_path: Path | str,
        watch_wait_ms: int = WATCH_WAIT_MS,
        pool_size: int = POOL_MIN,
        query_timeout: float = QUERY_TIMEOUT,
        backoff_min: float = BACKOFF_MIN,
        backoff_max: float = BACKOFF_MAX,
        state_dir: Path | None = None,
    ):
        self.bot_id = str(bot_id)
        self.socket_path = Path(socket_path)
        self.state_dir = state_dir  # The bot's own state directory, where its task runners are (page_inbox.py); None unknown.
        self.watch_wait_ms = max(0, min(int(watch_wait_ms), 30000))
        self.watch_timeout = self.watch_wait_ms / 1000.0 + WATCH_TIMEOUT_SLACK
        self.pool_size = max(POOL_MIN, min(int(pool_size), POOL_MAX))
        self.query_timeout = float(query_timeout)
        self.backoff_min = max(0.005, float(backoff_min))
        self.backoff_max = max(self.backoff_min, float(backoff_max))
        self._release = hub_version.RELEASE.name

        self.generation: str = ""
        self.head_seq: int = 0
        self.last_delta_seq: int = 0
        self.min_seq: int = 0
        self.epoch: int | None = None
        self.connected: bool = False

        self._listeners: list = []
        self._pool_sem = asyncio.Semaphore(self.pool_size)
        self._idle: deque[_AsyncStateConn] = deque()
        self._watch_task: asyncio.Task | None = None
        self._watch_conn: _AsyncStateConn | None = None
        self._stopping = asyncio.Event()

    def add_listener(self, callback) -> None:
        """Register an in-process listener ``callback(event)`` for ``ChangeBatch`` / ``ResyncNotice``."""
        if callback not in self._listeners:
            self._listeners.append(callback)

    def remove_listener(self, callback) -> None:
        """Unregister a previously attached in-process listener."""
        with contextlib.suppress(ValueError):
            self._listeners.remove(callback)

    async def _emit(self, event: ChangeBatch | CursorReady | ResyncNotice | BridgeReconnected) -> None:
        for callback in list(self._listeners):
            try:
                ret = callback(event)
                if inspect.isawaitable(ret):
                    await ret
            except (asyncio.CancelledError, ListenerRetryError):
                raise
            except Exception as exc:  # noqa: BLE001 - isolate subscriber exceptions from watcher loop
                _LOG.warning("state_bridge listener error for %s: %s", self.bot_id, exc)

    def start(self) -> None:
        """Start the single background ``changes.watch`` task if not already running."""
        self._stopping.clear()
        if self._watch_task is None or self._watch_task.done():
            self._watch_task = asyncio.create_task(self._watch_loop(), name=f"state-watch-{self.bot_id}")

    async def stop(self) -> None:
        """Stop the watcher task and close all pooled UDS connections."""
        self._stopping.set()
        if self._watch_conn is not None:
            self._watch_conn.close()
        task = self._watch_task
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._watch_task = None
        self.connected = False
        while self._idle:
            conn = self._idle.popleft()
            conn.close()

    async def query(self, op: str, args: dict | None = None, timeout: float | None = None) -> dict:
        """Execute a short RPC query against the mounted bot's Semaphore-bounded UDS pool."""
        total_timeout = max(0.05, self.query_timeout if timeout is None else float(timeout))
        deadline = time.monotonic() + total_timeout
        await asyncio.wait_for(self._pool_sem.acquire(), total_timeout)
        conn: _AsyncStateConn | None = None
        healthy = False
        try:
            while self._idle:
                candidate = self._idle.popleft()
                if candidate.connected:
                    conn = candidate
                    break
                candidate.close()
            if conn is None:
                rem = max(0.05, deadline - time.monotonic())
                conn = _AsyncStateConn(self.socket_path, self._release)
                await conn.connect(timeout=rem)
            rem = max(0.05, deadline - time.monotonic())
            result, _ = await conn.call(op, args or {}, timeout=rem)
            if conn.generation and not self.generation:
                self.generation = conn.generation
            healthy = True
            return result
        except StateBridgeError:
            # Protocol-level error leaves the framed connection healthy for subsequent calls.
            healthy = True
            raise
        finally:
            if conn is not None:
                if healthy and conn.connected and not self._stopping.is_set():
                    self._idle.append(conn)
                else:
                    conn.close()
            self._pool_sem.release()

    @staticmethod
    def _extract_last_delta_seq(payload: dict) -> int | None:
        raw = payload.get("last_delta_seq")
        if isinstance(raw, int) and not isinstance(raw, bool):
            return raw
        return None

    async def _read_last_delta_seq(
        self,
        conn: _AsyncStateConn,
        generation: str,
        after_seq: int,
    ) -> int | None:
        try:
            res, _ = await conn.call(
                "changes.since",
                {"generation": generation, "after_seq": after_seq, "limit": 1},
                timeout=self.query_timeout,
            )
            return self._extract_last_delta_seq(res)
        except StateBridgeError:
            return None

    async def _probe_cursor(self, conn: _AsyncStateConn, generation: str) -> tuple[str, int, int, int | None]:
        """Accurately read ``(generation, head_seq, min_seq, last_delta_seq)`` without broadcasting historical rows."""
        try:
            res, _ = await conn.call(
                "changes.since",
                {"generation": generation, "after_seq": 0, "limit": 1},
                timeout=self.query_timeout,
            )
            gen = str(res.get("generation") or generation)
            head = int(res.get("latest_seq") or 0)
            min_s = int(res.get("min_changes_seq") or 0)
            last_delta = self._extract_last_delta_seq(res)
            return gen, head, min_s, last_delta
        except StateBridgeError as exc:
            if exc.code in ("cursor_expired", "generation_changed"):
                detail = exc.detail or {}
                gen = str(detail.get("generation") or conn.generation or generation)
                min_s = int(detail.get("min_seq") or 0)
                head = max(int(detail.get("head_seq") or 0), max(min_s - 1, 0))
                last_delta = await self._read_last_delta_seq(conn, gen, head)
                return gen, head, min_s, last_delta
            if exc.code != "unknown_op":
                raise

        # Fallback for servers exposing status/changes.watch without changes.since.
        try:
            res, _ = await conn.call(
                "changes.watch",
                {"generation": generation, "after_seq": 0, "limit": 1, "wait_ms": 0},
                timeout=self.query_timeout,
            )
            gen = str(res.get("generation") or generation)
            head = int(res.get("latest_seq") or 0)
            min_s = int(res.get("min_changes_seq") or 0)
            last_delta = self._extract_last_delta_seq(res)
            return gen, head, min_s, last_delta
        except StateBridgeError as exc:
            if exc.code in ("cursor_expired", "generation_changed"):
                detail = exc.detail or {}
                gen = str(detail.get("generation") or conn.generation or generation)
                min_s = int(detail.get("min_seq") or 0)
                head = max(int(detail.get("head_seq") or 0), max(min_s - 1, 0))
                return gen, head, min_s, None
            raise

    async def _watch_loop(self) -> None:
        delay = self.backoff_min
        hydration_retries = 0
        while not self._stopping.is_set():
            conn = _AsyncStateConn(self.socket_path, self._release)
            self._watch_conn = conn
            try:
                hello = await conn.connect(timeout=self.query_timeout)
                if hello.get("busy") or hello.get("warm") is False:
                    raise StateBridgeError("busy", "state service is warming up or draining")
                new_epoch = conn.epoch
                new_gen = conn.generation or str(hello.get("generation") or "")
                if not new_gen:
                    raise StateBridgeError("busy", "state service has not published a generation")

                if not self.generation:
                    probed_gen, latest_seq, min_seq, last_delta = await self._probe_cursor(conn, new_gen)
                    self.generation = probed_gen
                    self.head_seq = latest_seq
                    self.last_delta_seq = latest_seq if last_delta is None else last_delta
                    self.min_seq = min_seq
                    self.epoch = new_epoch
                    self.connected = True
                    hydration_retries = 0
                    await self._emit(
                        CursorReady(
                            bot_id=self.bot_id,
                            generation=probed_gen,
                            head_seq=latest_seq,
                            min_seq=min_seq,
                            epoch=new_epoch,
                            last_delta_seq=last_delta,
                        )
                    )
                elif new_gen != self.generation:
                    probed_gen, latest_seq, min_seq, last_delta = await self._probe_cursor(conn, new_gen)
                    self.generation = probed_gen
                    self.head_seq = latest_seq
                    self.last_delta_seq = latest_seq if last_delta is None else last_delta
                    self.min_seq = min_seq
                    self.epoch = new_epoch
                    self.connected = True
                    hydration_retries = 0
                    await self._emit(
                        ResyncNotice(
                            bot_id=self.bot_id,
                            reason="generation_changed",
                            generation=probed_gen,
                            min_seq=min_seq,
                            head_seq=latest_seq,
                            last_delta_seq=last_delta,
                        )
                    )
                else:
                    self.epoch = new_epoch
                    self.connected = True
                    await self._emit(
                        BridgeReconnected(
                            bot_id=self.bot_id,
                            generation=self.generation,
                            epoch=new_epoch,
                        )
                    )

                while not self._stopping.is_set():
                    watch_args = {
                        "generation": self.generation,
                        "after_seq": self.head_seq,
                        "limit": WATCH_LIMIT,
                        "wait_ms": self.watch_wait_ms,
                    }
                    try:
                        res, reply_epoch = await conn.call("changes.watch", watch_args, timeout=self.watch_timeout)
                    except StateBridgeError as exc:
                        if exc.code in ("generation_changed", "cursor_expired"):
                            delay = self.backoff_min
                            hydration_retries = 0
                            detail = exc.detail or {}
                            gen = str(detail.get("generation") or conn.generation or self.generation)
                            min_s = int(detail.get("min_seq") or 0)
                            head_s = max(int(detail.get("head_seq") or 0), max(min_s - 1, 0))
                            reason = "generation_changed" if exc.code == "generation_changed" else "cursor_expired"
                            last_delta = await self._read_last_delta_seq(conn, gen, head_s)
                            self.generation = gen
                            self.min_seq = min_s
                            self.head_seq = head_s
                            self.last_delta_seq = head_s if last_delta is None else last_delta
                            await self._emit(
                                ResyncNotice(
                                    bot_id=self.bot_id,
                                    reason=reason,
                                    generation=gen,
                                    min_seq=min_s,
                                    head_seq=self.head_seq,
                                    last_delta_seq=last_delta,
                                )
                            )
                            continue
                        raise

                    delay = self.backoff_min
                    if reply_epoch is not None and self.epoch is not None and reply_epoch != self.epoch:
                        self.epoch = reply_epoch
                        raise ConnectionError(f"state service epoch changed to {reply_epoch}")

                    rows = res.get("rows") if isinstance(res.get("rows"), list) else []
                    more = bool(res.get("more"))
                    res_gen = str(res.get("generation") or self.generation)
                    res_min = int(res.get("min_changes_seq") or self.min_seq)
                    res_head = int(res.get("latest_seq") or self.head_seq)
                    res_last_delta = self._extract_last_delta_seq(res)
                    if res_gen:
                        self.generation = res_gen
                    if rows:
                        last_row_seq = int(rows[-1].get("seq") or res_head)
                        batch_head = last_row_seq if more else max(res_head, last_row_seq)
                        batch_last_delta: int | None = None
                        if res_last_delta is not None:
                            batch_last_delta = min(res_last_delta, last_row_seq) if more else res_last_delta
                        batch = ChangeBatch(
                            bot_id=self.bot_id,
                            generation=self.generation,
                            rows=tuple(rows),
                            head_seq=batch_head,
                            min_seq=res_min,
                            epoch=reply_epoch,
                            last_delta_seq=batch_last_delta,
                            more=more,
                        )
                        # Only advance watcher cursors AFTER all listeners finish hydrating and applying this batch.
                        try:
                            await self._emit(batch)
                        except ListenerRetryError as exc:
                            hydration_retries += 1
                            _LOG.warning(
                                "state_bridge batch hydration retry %d/%d for %s (after_seq=%d): %s",
                                hydration_retries,
                                MAX_HYDRATION_RETRIES,
                                self.bot_id,
                                self.head_seq,
                                exc,
                            )
                            if hydration_retries >= MAX_HYDRATION_RETRIES:
                                hydration_retries = 0
                                self.min_seq = res_min
                                self.head_seq = max(self.head_seq, batch_head)
                                effective_delta = batch_last_delta if batch_last_delta is not None else self.head_seq
                                self.last_delta_seq = max(self.last_delta_seq, effective_delta)
                                await self._emit(
                                    ResyncNotice(
                                        bot_id=self.bot_id,
                                        reason="cursor_expired",
                                        generation=self.generation,
                                        min_seq=self.min_seq,
                                        head_seq=self.head_seq,
                                        last_delta_seq=self.last_delta_seq,
                                    )
                                )
                            else:
                                retry_wait = min(self.backoff_max, self.backoff_min * (2.0 ** (hydration_retries - 1)))
                                with contextlib.suppress(asyncio.TimeoutError):
                                    await asyncio.wait_for(self._stopping.wait(), timeout=retry_wait)
                            continue
                        hydration_retries = 0
                        self.min_seq = res_min
                        self.head_seq = max(self.head_seq, batch_head)
                        if batch_last_delta is not None:
                            self.last_delta_seq = max(self.last_delta_seq, batch_last_delta)
                    else:
                        self.min_seq = res_min
                        self.head_seq = max(self.head_seq, res_head)
                        if res_last_delta is not None:
                            self.last_delta_seq = max(self.last_delta_seq, res_last_delta)
            except asyncio.CancelledError:
                raise
            except (
                OSError,
                EOFError,
                ValueError,
                wire.TooLarge,
                asyncio.TimeoutError,
                StateBridgeError,
                ListenerRetryError,
            ) as exc:
                self.connected = False
                _LOG.debug("state_bridge watch reconnect for %s in %.2fs (%s)", self.bot_id, delay, exc)
            finally:
                conn.close()
                if self._watch_conn is conn:
                    self._watch_conn = None
                self.connected = False

            if self._stopping.is_set():
                break
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._stopping.wait(), timeout=delay)
            delay = min(self.backoff_max, delay * 2.0)


class StateBridgeRegistry:
    """Manage all mounted ``BotStateBridge`` instances for one ``<data_home>`` Hub."""

    def __init__(self, data_home: Path | str):
        self.data_home = Path(data_home)
        self._bots: dict[str, BotStateBridge] = {}
        self._discovered_ids: set[str] = set()
        self._listeners: list = []
        self._unmount_listeners: list = []
        self._discovery_task: asyncio.Task | None = None

    def add_listener(self, callback) -> None:
        """Subscribe to events from all currently and subsequently mounted bots."""
        if callback not in self._listeners:
            self._listeners.append(callback)
        for bridge in self._bots.values():
            bridge.add_listener(callback)

    def add_unmount_listener(self, callback) -> None:
        """Register ``callback(bot_id)`` invoked whenever a mounted bot bridge is unmounted."""
        if callback not in self._unmount_listeners:
            self._unmount_listeners.append(callback)

    def mount(
        self,
        bot_id: str,
        socket_path: Path | str,
        auto_start: bool = True,
        watch_wait_ms: int = WATCH_WAIT_MS,
        pool_size: int = POOL_MIN,
        state_dir: Path | None = None,
    ) -> BotStateBridge:
        """Mount one bot's ``covey-state`` socket and attach all registry listeners."""
        existing = self._bots.get(bot_id)
        if existing is not None:
            return existing
        bridge = BotStateBridge(
            bot_id=bot_id,
            socket_path=socket_path,
            watch_wait_ms=watch_wait_ms,
            pool_size=pool_size,
            state_dir=state_dir,
        )
        for callback in self._listeners:
            bridge.add_listener(callback)
        self._bots[bot_id] = bridge
        if auto_start:
            bridge.start()
        return bridge

    async def unmount(self, bot_id: str) -> None:
        """Stop and remove a mounted bot bridge and notify unmount listeners."""
        self._discovered_ids.discard(bot_id)
        bridge = self._bots.pop(bot_id, None)
        if bridge is not None:
            await bridge.stop()
        for callback in list(self._unmount_listeners):
            try:
                callback(bot_id)
            except Exception as exc:  # noqa: BLE001 - isolate unmount listener errors
                _LOG.warning("state_bridge unmount listener error for %s: %s", bot_id, exc)

    def get(self, bot_id: str) -> BotStateBridge | None:
        return self._bots.get(bot_id)

    def bot_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._bots))

    def default_bot_id(self) -> str:
        """Canonical lexicographically-first mounted ``bot_id`` (shared rule with ``WsHub``)."""
        ids = self.bot_ids()
        return ids[0] if ids else ""

    def resolve(self, bot_id: str = "") -> BotStateBridge | None:
        """Resolve an explicit ``bot_id`` (exact match) or the default primary mounted bot when omitted."""
        key = str(bot_id or "").strip()
        if key:
            return self._bots.get(key)
        default_id = self.default_bot_id()
        return self._bots.get(default_id) if default_id else None

    def primary_cursor(self) -> tuple[str, int, int]:
        """Return ``(generation, head_seq, min_seq)`` of the primary mounted bot, or defaults."""
        first = self.resolve()
        if first is None:
            return ("default", 0, 0)
        return (first.generation or "default", first.last_delta_seq, first.min_seq)

    def _scan_manifests(
        self,
        service_root: Path | None = None,
        lock_root: str | None = None,
    ) -> dict[str, tuple[Path, Path]]:
        """Each running bot's (page state socket, state directory as its manifest writes it) by bot id."""
        if service_root is not None:
            root = Path(service_root)
        else:
            env_svc_root = cenv.get("COVEY_SERVICE_ROOT", "")
            root = Path(env_svc_root) if env_svc_root else (self.data_home / "bridge-services")
        services_dir = root / "services"
        if not services_dir.is_dir():
            return {}
        desired: dict[str, tuple[Path, Path]] = {}
        resolved_home = self.data_home.resolve()
        for manifest_file in sorted(services_dir.glob("*.json")):
            try:
                manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(manifest, dict) or manifest.get("desired_state") != "running":
                continue
            raw_dir = manifest.get("state_dir")
            if not isinstance(raw_dir, str) or not raw_dir:
                continue
            try:
                bot_dir = Path(raw_dir).expanduser().resolve()
                env_map = manifest.get("environment") if isinstance(manifest.get("environment"), dict) else {}
                owner_home = paths.configured_data_home(env_map)
                belongs = (owner_home == resolved_home) if owner_home is not None else bot_dir.is_relative_to(resolved_home)
                if not belongs:
                    continue
                bot_id = str(manifest.get("id") or place.service_key(bot_dir))
                bot_lock_root = cenv.get(file_lock.LOCK_ROOT_ENV, None, env_map) or lock_root
                sock = place.page_socket_path(bot_dir, bot_lock_root)
            except (OSError, ValueError, RuntimeError) as exc:
                _LOG.warning("skipping state manifest %s: %s", manifest_file.name, exc)
                continue
            # Unresolved: a task runner's command line names its run directory below it so (core/run_dir.py names_alive).
            desired[bot_id] = (sock, Path(raw_dir).expanduser())
        return desired

    def discover_manifests(self, service_root: Path | None = None, lock_root: str | None = None) -> list[str]:
        """Discover running bots belonging to ``self.data_home`` from Manager service manifests."""
        desired = self._scan_manifests(service_root=service_root, lock_root=lock_root)
        mounted: list[str] = []
        for bot_id, (sock, state_dir) in desired.items():
            try:
                self.mount(bot_id, sock, auto_start=True, state_dir=state_dir)
                self._discovered_ids.add(bot_id)
                mounted.append(bot_id)
            except (OSError, ValueError) as exc:
                _LOG.warning("failed to mount discovered bot %s: %s", bot_id, exc)
        return mounted

    async def sync_manifests(self, service_root: Path | None = None, lock_root: str | None = None) -> list[str]:
        """Reconcile discovered bots against running manifests: mount added bots and unmount stopped ones."""
        desired = await asyncio.to_thread(self._scan_manifests, service_root, lock_root)
        stale_ids = [bid for bid in list(self._discovered_ids) if bid not in desired]
        for bid in stale_ids:
            await self.unmount(bid)
        mounted: list[str] = []
        for bot_id, (sock, state_dir) in desired.items():
            existing = self._bots.get(bot_id)
            if existing is not None and (existing.socket_path, existing.state_dir) != (sock, state_dir):
                await self.unmount(bot_id)
            try:
                self.mount(bot_id, sock, auto_start=True, state_dir=state_dir)
                self._discovered_ids.add(bot_id)
                mounted.append(bot_id)
            except (OSError, ValueError) as exc:
                _LOG.warning("failed to mount discovered bot %s: %s", bot_id, exc)
        return mounted

    def start_discovery(
        self,
        service_root: Path | None = None,
        lock_root: str | None = None,
        interval: float = DISCOVERY_INTERVAL,
    ) -> None:
        """Start periodic background reconciliation of running bot manifests."""
        if self._discovery_task is not None and not self._discovery_task.done():
            return
        period = max(0.5, float(interval))

        async def _loop() -> None:
            while True:
                await asyncio.sleep(period)
                try:
                    await self.sync_manifests(service_root=service_root, lock_root=lock_root)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - periodic discovery never crashes hub
                    _LOG.warning("periodic manifest discovery failed: %s", exc)

        self._discovery_task = asyncio.create_task(_loop(), name="state-manifest-discovery")

    async def stop_all(self) -> None:
        """Stop periodic discovery and all mounted bot bridges cleanly."""
        if self._discovery_task is not None:
            self._discovery_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._discovery_task
            self._discovery_task = None
        bridges = list(self._bots.values())
        self._bots.clear()
        self._discovered_ids.clear()
        for bridge in bridges:
            await bridge.stop()
