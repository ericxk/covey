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
import itertools
import json
import logging
import os
from pathlib import Path

from covey.core import browser_client, paths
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


class StateBridgeError(Exception):
    """Structured error returned by ``covey-state`` including optional 4-key ``detail``."""

    def __init__(self, code: str, message: str, detail: dict | None = None):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.detail = detail


@dataclasses.dataclass(frozen=True)
class ChangeBatch:
    """Batch of incremental ``changes`` rows received from one mounted bot's ``changes.watch`` stream."""

    bot_id: str
    generation: str
    rows: tuple[dict, ...]
    head_seq: int
    min_seq: int
    epoch: int | None = None


@dataclasses.dataclass(frozen=True)
class CursorReady:
    """Initial cursor snapshot emitted once a mounted bot completes v3 ``hello``."""

    bot_id: str
    generation: str
    head_seq: int
    min_seq: int
    epoch: int | None = None


@dataclasses.dataclass(frozen=True)
class ResyncNotice:
    """Cursor invalidation notice emitted when ``generation_changed`` or ``cursor_expired`` occurs."""

    bot_id: str
    reason: str
    generation: str
    min_seq: int
    head_seq: int


async def _write_frame(writer: asyncio.StreamWriter, message: dict, timeout: float) -> None:
    writer.write(wire.encode(message))
    await asyncio.wait_for(writer.drain(), timeout)


async def _read_frame(reader: asyncio.StreamReader, timeout: float) -> dict:
    raw_head = await asyncio.wait_for(reader.readexactly(wire.HEADER.size), timeout)
    (size,) = wire.HEADER.unpack(raw_head)
    if size > wire.MAX_FRAME:
        raise wire.TooLarge(f"state frame {size} exceeds {wire.MAX_FRAME}")
    body = await asyncio.wait_for(reader.readexactly(size), timeout) if size else b""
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
        return self.reader is not None and self.writer is not None and not self.writer.is_closing()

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
    ):
        self.bot_id = str(bot_id)
        self.socket_path = Path(socket_path)
        self.watch_wait_ms = max(0, min(int(watch_wait_ms), 30000))
        self.watch_timeout = self.watch_wait_ms / 1000.0 + WATCH_TIMEOUT_SLACK
        self.pool_size = max(POOL_MIN, min(int(pool_size), POOL_MAX))
        self.query_timeout = float(query_timeout)
        self.backoff_min = max(0.005, float(backoff_min))
        self.backoff_max = max(self.backoff_min, float(backoff_max))
        self._release = hub_version.RELEASE.name

        self.generation: str = ""
        self.head_seq: int = 0
        self.min_seq: int = 0
        self.epoch: int | None = None
        self.connected: bool = False

        self._listeners: list = []
        self._pool: asyncio.Queue[_AsyncStateConn] = asyncio.Queue(maxsize=self.pool_size)
        self._pool_created = 0
        self._pool_lock = asyncio.Lock()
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

    def _emit(self, event: ChangeBatch | CursorReady | ResyncNotice) -> None:
        for callback in list(self._listeners):
            try:
                callback(event)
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
        while not self._pool.empty():
            conn = self._pool.get_nowait()
            conn.close()
        self._pool_created = 0

    async def _acquire_pool_conn(self) -> _AsyncStateConn:
        with contextlib.suppress(asyncio.QueueEmpty):
            conn = self._pool.get_nowait()
            if conn.connected:
                return conn
            conn.close()
            async with self._pool_lock:
                self._pool_created = max(0, self._pool_created - 1)

        async with self._pool_lock:
            if self._pool_created < self.pool_size:
                self._pool_created += 1
                create_new = True
            else:
                create_new = False

        if create_new:
            conn = _AsyncStateConn(self.socket_path, self._release)
            try:
                await conn.connect(timeout=self.query_timeout)
            except BaseException:
                async with self._pool_lock:
                    self._pool_created = max(0, self._pool_created - 1)
                raise
            return conn

        conn = await self._pool.get()
        if not conn.connected:
            await conn.connect(timeout=self.query_timeout)
        return conn

    async def _release_pool_conn(self, conn: _AsyncStateConn, healthy: bool) -> None:
        if healthy and conn.connected and not self._stopping.is_set():
            try:
                self._pool.put_nowait(conn)
                return
            except asyncio.QueueFull:
                pass
        conn.close()
        async with self._pool_lock:
            self._pool_created = max(0, self._pool_created - 1)

    async def query(self, op: str, args: dict | None = None, timeout: float | None = None) -> dict:
        """Execute a short RPC query against the mounted bot's UDS pool (default 5s timeout)."""
        deadline = self.query_timeout if timeout is None else float(timeout)
        conn = await self._acquire_pool_conn()
        healthy = False
        try:
            result, _ = await conn.call(op, args or {}, timeout=deadline)
            healthy = True
            return result
        except StateBridgeError:
            # Protocol-level error leaves the framed connection healthy for subsequent calls.
            healthy = True
            raise
        finally:
            await self._release_pool_conn(conn, healthy)

    async def _watch_loop(self) -> None:
        delay = self.backoff_min
        while not self._stopping.is_set():
            conn = _AsyncStateConn(self.socket_path, self._release)
            self._watch_conn = conn
            try:
                hello = await conn.connect(timeout=self.query_timeout)
                self.connected = True
                delay = self.backoff_min
                new_epoch = conn.epoch
                new_gen = conn.generation or str(hello.get("generation") or "")
                latest_seq = int(hello.get("latest_seq") or 0)
                min_seq = int(hello.get("min_changes_seq") or 0)
                if self.generation and new_gen and new_gen != self.generation:
                    self.generation = new_gen
                    self.head_seq = latest_seq
                    self.min_seq = min_seq
                    self._emit(
                        ResyncNotice(
                            bot_id=self.bot_id,
                            reason="generation_changed",
                            generation=new_gen,
                            min_seq=min_seq,
                            head_seq=latest_seq,
                        )
                    )
                elif not self.generation:
                    self.generation = new_gen
                    self.head_seq = latest_seq
                    self.min_seq = min_seq
                    if new_gen:
                        self._emit(
                            CursorReady(
                                bot_id=self.bot_id,
                                generation=new_gen,
                                head_seq=latest_seq,
                                min_seq=min_seq,
                                epoch=new_epoch,
                            )
                        )
                self.epoch = new_epoch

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
                            detail = exc.detail or {}
                            gen = str(detail.get("generation") or conn.generation or self.generation)
                            min_s = int(detail.get("min_seq") or 0)
                            head_s = int(detail.get("head_seq") or 0)
                            reason = "generation_changed" if exc.code == "generation_changed" else "cursor_expired"
                            self.generation = gen
                            self.min_seq = min_s
                            self.head_seq = max(head_s, max(min_s - 1, 0))
                            self._emit(
                                ResyncNotice(
                                    bot_id=self.bot_id,
                                    reason=reason,
                                    generation=gen,
                                    min_seq=min_s,
                                    head_seq=self.head_seq,
                                )
                            )
                            continue
                        raise

                    if reply_epoch is not None and self.epoch is not None and reply_epoch != self.epoch:
                        self.epoch = reply_epoch
                        raise ConnectionError(f"state service epoch changed to {reply_epoch}")

                    rows = res.get("rows") if isinstance(res.get("rows"), list) else []
                    res_gen = str(res.get("generation") or self.generation)
                    res_min = int(res.get("min_changes_seq") or self.min_seq)
                    res_head = int(res.get("latest_seq") or self.head_seq)
                    if res_gen:
                        self.generation = res_gen
                    self.min_seq = res_min
                    if rows:
                        last_row_seq = int(rows[-1].get("seq") or res_head)
                        self.head_seq = max(self.head_seq, last_row_seq)
                        self._emit(
                            ChangeBatch(
                                bot_id=self.bot_id,
                                generation=self.generation,
                                rows=tuple(rows),
                                head_seq=max(res_head, self.head_seq),
                                min_seq=self.min_seq,
                                epoch=reply_epoch,
                            )
                        )
                    else:
                        self.head_seq = max(self.head_seq, res_head)
            except asyncio.CancelledError:
                raise
            except (OSError, ValueError, wire.TooLarge, asyncio.TimeoutError, StateBridgeError) as exc:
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
        self._listeners: list = []

    def add_listener(self, callback) -> None:
        """Subscribe to events from all currently and subsequently mounted bots."""
        if callback not in self._listeners:
            self._listeners.append(callback)
        for bridge in self._bots.values():
            bridge.add_listener(callback)

    def mount(
        self,
        bot_id: str,
        socket_path: Path | str,
        auto_start: bool = True,
        watch_wait_ms: int = WATCH_WAIT_MS,
        pool_size: int = POOL_MIN,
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
        )
        for callback in self._listeners:
            bridge.add_listener(callback)
        self._bots[bot_id] = bridge
        if auto_start:
            bridge.start()
        return bridge

    async def unmount(self, bot_id: str) -> None:
        """Stop and remove a mounted bot bridge."""
        bridge = self._bots.pop(bot_id, None)
        if bridge is not None:
            await bridge.stop()

    def get(self, bot_id: str) -> BotStateBridge | None:
        return self._bots.get(bot_id)

    def bot_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._bots))

    def primary_cursor(self) -> tuple[str, int, int]:
        """Return ``(generation, head_seq, min_seq)`` of the primary mounted bot, or defaults."""
        if not self._bots:
            return ("default", 0, 0)
        first = self._bots[sorted(self._bots)[0]]
        return (first.generation or "default", first.head_seq, first.min_seq)

    def discover_manifests(self, service_root: Path | None = None, lock_root: str | None = None) -> list[str]:
        """Discover running bots belonging to ``self.data_home`` from Manager service manifests."""
        root = service_root or (self.data_home / "bridge-services")
        services_dir = root / "services"
        if not services_dir.is_dir():
            return []
        mounted: list[str] = []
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
            bot_dir = Path(raw_dir).expanduser().resolve()
            env_map = manifest.get("environment") if isinstance(manifest.get("environment"), dict) else {}
            owner_home = paths.configured_data_home(env_map)
            belongs = (owner_home == resolved_home) if owner_home is not None else bot_dir.is_relative_to(resolved_home)
            if not belongs:
                continue
            bot_id = str(manifest.get("id") or place.service_key(bot_dir))
            sock = place.socket_path(lock_root, place.service_key(bot_dir))
            self.mount(bot_id, sock, auto_start=True)
            mounted.append(bot_id)
        return mounted

    async def stop_all(self) -> None:
        """Stop all mounted bot bridges cleanly."""
        bridges = list(self._bots.values())
        self._bots.clear()
        for bridge in bridges:
            await bridge.stop()
