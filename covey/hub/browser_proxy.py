"""WebSocket reverse proxy for ``/api/v1/browser/ws`` forwarding to the persistent browser live channel.

Strictly locates the persistent browser service via ``covey.core.browser_client.service_dir()`` and
``browser_client.call()`` (never hardcoding socket paths), rewrites upstream ``Host`` and ``Origin``
to the loopback live channel address, and strips raw loopback port numbers (such as 18766) and
loopback renewal tickets before forwarding frames to the browser client. Standard library only.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from pathlib import Path
from urllib.parse import urlencode

from covey.core import browser_client
from covey.hub import protocol, ws_proto

_LOG = logging.getLogger(__name__)

UPSTREAM_CONNECT_TIMEOUT = 5.0
TICKET_TTL = 60
PING_TIMEOUT = 3.0
TICKET_CALL_TIMEOUT = 5.0
CLIENT_PING_SECONDS = 25.0
CLIENT_QUIET_MAX = 60.0


class BrowserProxyError(Exception):
    """Raised when the upstream persistent browser service cannot accept a live proxy connection."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def sanitize_upstream_text(payload: bytes, live_port: int) -> bytes | None:
    """Scrub raw loopback live port/URLs from upstream frames and drop raw loopback ``ticket`` renewals."""
    try:
        msg = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return payload
    if not isinstance(msg, dict):
        return payload

    kind = str(msg.get("t") or "")
    if kind == "ticket":
        # Direct loopback renewal tickets belong to the loopback live channel; hub clients re-authenticate via cookie.
        return None
    scrub_keys = {"ws_url", "live_url"}
    if kind in ("ready", "renew"):
        scrub_keys |= {"port", "live_port", "ticket"}
    if msg.get("port") == live_port or msg.get("live_port") == live_port:
        scrub_keys |= {"port", "live_port"}

    loopback_markers = (f"127.0.0.1:{live_port}", f"localhost:{live_port}", f"[::1]:{live_port}")
    raw_url = msg.get("url")
    if isinstance(raw_url, str) and any(marker in raw_url for marker in loopback_markers):
        scrub_keys.add("url")

    if any(key in msg for key in scrub_keys):
        cleaned = {k: v for k, v in msg.items() if k not in scrub_keys}
        return json.dumps(cleaned, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return payload


def _discover_live_channel(data_home: Path, topic: str) -> tuple[int, str]:
    """Ask the persistent browser service via ``browser_client`` for its live port and a one-time ticket."""
    browser_home = browser_client.home(data_home)
    svc_dir = browser_client.service_dir(browser_home)
    if not svc_dir.is_dir():
        raise BrowserProxyError(503, "hub_unavailable", "persistent browser service directory not ready")
    try:
        ping_ans = browser_client.call(browser_home, {"cmd": "ping"}, timeout=PING_TIMEOUT)
    except browser_client.Unreachable as exc:
        raise BrowserProxyError(503, "hub_unavailable", f"persistent browser service unreachable: {exc}") from None
    except OSError as exc:
        raise BrowserProxyError(502, "hub_unavailable", f"persistent browser ping failed: {exc}") from None

    live_info = ping_ans.get("live") if isinstance(ping_ans.get("live"), dict) else {}
    live_port = int(live_info.get("port") or 0)
    if not live_info.get("on", live_port > 0) or live_port <= 0 or live_port > 65535:
        raise BrowserProxyError(503, "hub_unavailable", "persistent browser live channel is not listening")

    upstream_origin = browser_client.origin_of(f"http://127.0.0.1:{live_port}")
    try:
        ticket_ans = browser_client.call(
            browser_home,
            {"cmd": "ticket", "topic": topic, "origins": [upstream_origin], "ttl": TICKET_TTL},
            timeout=TICKET_CALL_TIMEOUT,
        )
    except browser_client.Unreachable as exc:
        raise BrowserProxyError(503, "hub_unavailable", f"persistent browser service unreachable: {exc}") from None
    except OSError as exc:
        raise BrowserProxyError(502, "hub_unavailable", f"persistent browser ticket call failed: {exc}") from None

    token = str(ticket_ans.get("ticket") or "")
    if not ticket_ans.get("ok", bool(token)) or not token:
        raise BrowserProxyError(502, "hub_unavailable", str(ticket_ans.get("error") or "browser ticket refused"))
    return live_port, token


async def open_upstream_ws(
    live_port: int,
    ticket: str,
    quality: str = "",
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """Open an RFC 6455 client connection to ``127.0.0.1:<live_port>/live`` with rewritten Host and Origin."""
    reader, writer = await asyncio.wait_for(
        asyncio.open_connection("127.0.0.1", live_port, limit=ws_proto.MESSAGE_MAX),
        UPSTREAM_CONNECT_TIMEOUT,
    )
    try:
        params = {"ticket": ticket}
        if quality and quality.isascii() and quality.isdigit():
            params["quality"] = quality
        target = f"/live?{urlencode(params)}"
        ws_key = ws_proto.make_client_key()
        upstream_host = "127.0.0.1" if live_port == 80 else f"127.0.0.1:{live_port}"
        upstream_origin = browser_client.origin_of(f"http://127.0.0.1:{live_port}")
        request_lines = [
            f"GET {target} HTTP/1.1",
            f"Host: {upstream_host}",
            f"Origin: {upstream_origin}",
            "Upgrade: websocket",
            "Connection: Upgrade",
            f"Sec-WebSocket-Key: {ws_key}",
            "Sec-WebSocket-Version: 13",
            "",
            "",
        ]
        writer.write("\r\n".join(request_lines).encode("latin-1"))
        await asyncio.wait_for(writer.drain(), UPSTREAM_CONNECT_TIMEOUT)

        raw_head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), UPSTREAM_CONNECT_TIMEOUT)
        head_lines = raw_head[:-4].decode("latin-1").split("\r\n")
        if not head_lines or " 101 " not in head_lines[0]:
            status_line = head_lines[0] if head_lines else "empty response"
            raise BrowserProxyError(502, "hub_unavailable", f"upstream browser WS refused: {status_line}")

        resp_headers: dict[str, str] = {}
        for row in head_lines[1:]:
            name, sep, value = row.partition(":")
            if sep:
                resp_headers[name.strip().lower()] = value.strip()
        expected_accept = ws_proto.accept_key(ws_key)
        if resp_headers.get("sec-websocket-accept") != expected_accept:
            raise BrowserProxyError(502, "hub_unavailable", "upstream browser WS invalid Sec-WebSocket-Accept")
        return reader, writer
    except BaseException:
        writer.close()
        raise


class _ProxySession:
    def __init__(self, device_id: str, client_writer: asyncio.StreamWriter, upstream_writer: asyncio.StreamWriter):
        self.device_id = device_id
        self.client_writer = client_writer
        self.upstream_writer = upstream_writer
        self._loop = asyncio.get_running_loop()
        self.closed = asyncio.Event()
        self.done = asyncio.Event()
        self._close_code: int | None = None
        self._close_reason: str = ""
        self._close_requested = False
        self._client_lock = asyncio.Lock()
        self._upstream_lock = asyncio.Lock()

    async def send_client(self, data: bytes, timeout: float = 15.0) -> None:
        async with self._client_lock:
            await ws_proto.write_frame(self.client_writer, data, timeout=timeout)

    async def send_upstream(self, data: bytes, timeout: float = 15.0) -> None:
        async with self._upstream_lock:
            await ws_proto.write_frame(self.upstream_writer, data, timeout=timeout)

    def request_close(self, code: int | None = protocol.WS_CLOSE_GOING_AWAY, reason: str = "") -> None:
        """Record first close code/reason and signal ``relay()`` to execute the single unified close."""
        loop = self._loop
        if not loop.is_closed():
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            if running is not loop:
                with contextlib.suppress(RuntimeError):
                    loop.call_soon_threadsafe(self.request_close, code, reason)
                return
        if not self._close_requested:
            self._close_requested = True
            self._close_code = code
            self._close_reason = reason
            self.closed.set()

    async def close(self, code: int | None = protocol.WS_CLOSE_GOING_AWAY, reason: str = "") -> None:
        """Request shutdown and wait until ``relay()`` finishes sending CLOSE frames and closing transports."""
        self.request_close(code, reason)
        await self.done.wait()

    async def _finalize_close(self) -> None:
        """Send CLOSE frames to both ends and close/abort transports; owned exclusively by ``relay()``."""
        code = self._close_code if self._close_requested else 1000
        reason = self._close_reason if self._close_requested else ""
        wire_code = None if code in (None, 1005) else code

        client_timed_out = False
        try:
            async with self._client_lock:
                await ws_proto.write_frame(
                    self.client_writer,
                    ws_proto.encode_close(wire_code, reason if wire_code is not None else "", masked=False),
                    timeout=1.5,
                )
        except (OSError, asyncio.TimeoutError):
            client_timed_out = True

        upstream_timed_out = False
        try:
            async with self._upstream_lock:
                await ws_proto.write_frame(
                    self.upstream_writer,
                    ws_proto.encode_close(1000, "", masked=True),
                    timeout=1.0,
                )
        except (OSError, asyncio.TimeoutError):
            upstream_timed_out = True

        with contextlib.suppress(OSError):
            if client_timed_out and self.client_writer.transport is not None:
                self.client_writer.transport.abort()
            else:
                self.client_writer.close()
        with contextlib.suppress(OSError):
            if upstream_timed_out and self.upstream_writer.transport is not None:
                self.upstream_writer.transport.abort()
            else:
                self.upstream_writer.close()


class BrowserProxy:
    """Manage active ``/api/v1/browser/ws`` reverse proxy connections for one ``<data_home>``."""

    def __init__(
        self,
        data_home: Path | str,
        client_ping_seconds: float = CLIENT_PING_SECONDS,
        client_quiet_max: float = CLIENT_QUIET_MAX,
    ):
        self.data_home = Path(data_home)
        self.client_ping_seconds = max(0.5, float(client_ping_seconds))
        self.client_quiet_max = max(1.0, float(client_quiet_max))
        self._sessions: set[_ProxySession] = set()
        self._topic_locks: dict[str, asyncio.Lock] = {}

    async def prepare(self, topic: str, quality: str = "") -> tuple[int, asyncio.StreamReader, asyncio.StreamWriter]:
        """Validate ``topic``, request an upstream ticket via ``browser_client`` and open the upstream WS."""
        clean_topic = str(topic or "").strip()
        if not clean_topic or len(clean_topic) > 200:
            raise BrowserProxyError(400, "bad_request", "query parameter topic is required")
        lock = self._topic_locks.setdefault(clean_topic, asyncio.Lock())
        async with lock:
            live_port, ticket = await asyncio.to_thread(_discover_live_channel, self.data_home, clean_topic)
            up_reader, up_writer = await open_upstream_ws(live_port, ticket, quality=quality)
            return live_port, up_reader, up_writer

    async def relay(
        self,
        device_id: str,
        live_port: int,
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
        up_reader: asyncio.StreamReader,
        up_writer: asyncio.StreamWriter,
    ) -> None:
        """Bidirectionally relay WS frames with downstream liveness checks and serialized writes."""
        session = _ProxySession(device_id, client_writer, up_writer)
        self._sessions.add(session)

        async def client_to_upstream() -> None:
            async def on_client_ping(payload: bytes) -> None:
                await session.send_client(ws_proto.encode(ws_proto.PONG, payload, masked=False), timeout=5.0)

            async def on_client_pong(payload: bytes) -> None:
                # Forward downstream PONG to upstream so browser_live only keeps alive responsive tabs.
                await session.send_upstream(ws_proto.encode(ws_proto.PONG, payload, masked=True), timeout=5.0)

            try:
                while not session.closed.is_set():
                    opcode, payload = await ws_proto.read_message(
                        client_reader,
                        on_ping=on_client_ping,
                        on_pong=on_client_pong,
                        quiet=self.client_quiet_max,
                        require_masked=True,
                    )
                    if opcode == ws_proto.CLOSE:
                        code, reason = ws_proto.validate_close_payload(payload)
                        session.request_close(code, reason)
                        return
                    await session.send_upstream(ws_proto.encode(opcode, payload, masked=True), timeout=15.0)
            except ws_proto.ProtocolError as exc:
                session.request_close(exc.close_code, "protocol error")
            except asyncio.TimeoutError:
                session.request_close(protocol.WS_CLOSE_GOING_AWAY, "idle timeout")
            except (asyncio.IncompleteReadError, ConnectionError, OSError):
                session.request_close(1000, "")

        async def upstream_to_client() -> None:
            async def on_up_ping(payload: bytes) -> None:
                # Propagate upstream PING to the real browser client rather than spoofing PONG for dead tabs.
                await session.send_client(ws_proto.encode(ws_proto.PING, payload, masked=False), timeout=5.0)

            try:
                while not session.closed.is_set():
                    opcode, payload = await ws_proto.read_message(
                        up_reader,
                        on_ping=on_up_ping,
                        require_masked=False,
                    )
                    if opcode == ws_proto.CLOSE:
                        code, reason = ws_proto.validate_close_payload(payload)
                        session.request_close(code, reason)
                        return
                    if opcode == ws_proto.TEXT:
                        scrubbed = sanitize_upstream_text(payload, live_port)
                        if scrubbed is None:
                            continue
                        payload = scrubbed
                    await session.send_client(ws_proto.encode(opcode, payload, masked=False), timeout=15.0)
            except ws_proto.ProtocolError as exc:
                session.request_close(exc.close_code, "protocol error")
            except (asyncio.IncompleteReadError, ConnectionError, OSError, asyncio.TimeoutError):
                session.request_close(1000, "")

        async def client_ping_loop() -> None:
            try:
                while not session.closed.is_set():
                    await asyncio.sleep(self.client_ping_seconds)
                    if session.closed.is_set():
                        return
                    await session.send_client(ws_proto.encode(ws_proto.PING, b"", masked=False), timeout=5.0)
            except (ConnectionError, OSError, asyncio.TimeoutError):
                session.request_close(protocol.WS_CLOSE_GOING_AWAY, "client ping timeout")

        c2u = asyncio.create_task(client_to_upstream())
        u2c = asyncio.create_task(upstream_to_client())
        ping_task = asyncio.create_task(client_ping_loop())
        stop_waiter = asyncio.create_task(session.closed.wait())
        tasks = (c2u, u2c, ping_task, stop_waiter)
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in tasks:
                if not task.done():
                    task.cancel()
            for task in tasks:
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            await session._finalize_close()
        finally:
            self._sessions.discard(session)
            for task in tasks:
                if not task.done():
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await task
            with contextlib.suppress(OSError):
                client_writer.close()
            with contextlib.suppress(OSError):
                up_writer.close()
            session.done.set()

    def kick_device(self, device_id: str) -> int:
        """Immediately terminate active browser proxy connections for a revoked device (thread-safe)."""
        kicked = 0
        for session in list(self._sessions):
            if session.device_id == device_id:
                session.request_close(protocol.WS_CLOSE_REPLACED, "session revoked")
                kicked += 1
        return kicked

    async def close_all(self, code: int = protocol.WS_CLOSE_GOING_AWAY, reason: str = "hub restarting") -> None:
        """Concurrently close all active browser proxy sessions during graceful drain."""
        sessions = list(self._sessions)
        if not sessions:
            return
        for session in sessions:
            session.request_close(code, reason)
        await asyncio.gather(*(session.done.wait() for session in sessions), return_exceptions=True)
