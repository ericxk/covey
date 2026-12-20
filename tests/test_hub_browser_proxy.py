"""Unit and integration tests for /api/v1/browser/ws reverse proxy via browser_client abstraction."""
from __future__ import annotations

import asyncio
import contextlib
import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from covey.core import browser_client
from covey.hub import browser_proxy, config as hub_config, protocol, server as hub_server, ws_proto
from covey.service import browser_live


class _MockUpstreamBrowserLive:
    """Mock loopback browser_live WS server enforcing Host loopback, exact Origin and single-use ticket."""

    def __init__(self):
        self.server: asyncio.AbstractServer | None = None
        self.port = 0
        self.expected_ticket = "live-ticket-xyz"
        self.expected_origin = ""
        self.seen_host = ""
        self.seen_origin = ""
        self.seen_commands: list[dict] = []
        self.binary_frame = struct.pack(">cIHH", b"F", 7, 1280, 800) + b"\xff\xd8FAKEJPEG\xff\xd9"

    async def start(self) -> None:
        self.server = await asyncio.start_server(self._handle, host="127.0.0.1", port=0)
        self.port = int(self.server.sockets[0].getsockname()[1])
        self.expected_origin = f"http://127.0.0.1:{self.port}"

    async def stop(self) -> None:
        if self.server is not None:
            self.server.close()
            self.server = None

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw_head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5.0)
            lines = raw_head[:-4].decode("latin-1").split("\r\n")
            _, target, _ = lines[0].split(" ")
            hdrs: dict[str, str] = {}
            for row in lines[1:]:
                k, sep, v = row.partition(":")
                if sep:
                    hdrs[k.strip().lower()] = v.strip()

            self.seen_host = hdrs.get("host", "")
            self.seen_origin = hdrs.get("origin", "")
            query = parse_qs(urlsplit(target).query)
            ticket = (query.get("ticket") or [""])[0]

            # Enforce identical loopback Host, Origin and ticket rules as service/browser_live.py!
            if (
                not browser_live.loopback_host(self.seen_host)
                or self.seen_origin != self.expected_origin
                or ticket != self.expected_ticket
            ):
                writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                await writer.drain()
                return

            accept = ws_proto.accept_key(hdrs["sec-websocket-key"])
            writer.write(
                (
                    "HTTP/1.1 101 Switching Protocols\r\n"
                    "Upgrade: websocket\r\n"
                    "Connection: Upgrade\r\n"
                    f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                ).encode("latin-1")
            )
            await writer.drain()

            # Send ready (containing raw port), ticket renewal (containing raw port & ticket), and JPEG binary frame.
            await ws_proto.write_frame(
                writer,
                ws_proto.encode(
                    ws_proto.TEXT,
                    json.dumps({"t": "ready", "topic": "T100", "port": self.port, "frames_ahead": 2}).encode("utf-8"),
                    masked=False,
                ),
            )
            await ws_proto.write_frame(
                writer,
                ws_proto.encode(
                    ws_proto.TEXT,
                    json.dumps({"t": "ticket", "ticket": "secret-renew-18766", "port": 18766, "expires_at": 99999}).encode(
                        "utf-8"
                    ),
                    masked=False,
                ),
            )
            await ws_proto.write_frame(writer, ws_proto.encode(ws_proto.BINARY, self.binary_frame, masked=False))

            # Echo back client JSON commands as done responses.
            opcode, body = await asyncio.wait_for(ws_proto.read_message(reader, require_masked=True), 5.0)
            if opcode == ws_proto.TEXT:
                cmd = json.loads(body.decode("utf-8"))
                self.seen_commands.append(cmd)
                await ws_proto.write_frame(
                    writer,
                    ws_proto.encode(
                        ws_proto.TEXT,
                        json.dumps({"t": "done", "id": cmd.get("id"), "ok": True}).encode("utf-8"),
                        masked=False,
                    ),
                )
        except (ConnectionError, OSError, asyncio.TimeoutError):
            return
        finally:
            with contextlib.suppress(OSError):
                writer.close()


class BrowserProxyTest(unittest.TestCase):
    def test_sanitize_upstream_text_scrubs_18766_from_ready_and_renew(self):
        ready = json.dumps({"t": "ready", "topic": "T1", "port": 18766, "frames_ahead": 2}).encode("utf-8")
        cleaned_ready = browser_proxy.sanitize_upstream_text(ready, 18766)
        assert cleaned_ready is not None
        self.assertNotIn(b"18766", cleaned_ready)
        parsed = json.loads(cleaned_ready.decode("utf-8"))
        self.assertEqual(parsed, {"t": "ready", "topic": "T1", "frames_ahead": 2})

        # Direct loopback renewal ticket frame is dropped completely.
        ticket_msg = json.dumps({"t": "ticket", "ticket": "tok-18766", "expires_at": 12345}).encode("utf-8")
        self.assertIsNone(browser_proxy.sanitize_upstream_text(ticket_msg, 18766))

        # Any explicit renew frame also has port & ticket scrubbed.
        renew_msg = json.dumps({"t": "renew", "port": 18766, "ticket": "tok", "ok": True}).encode("utf-8")
        cleaned_renew = browser_proxy.sanitize_upstream_text(renew_msg, 18766)
        assert cleaned_renew is not None
        self.assertNotIn(b"18766", cleaned_renew)
        self.assertEqual(json.loads(cleaned_renew.decode("utf-8")), {"t": "renew", "ok": True})

        # ws_url / live_url and loopback live URLs are scrubbed while normal browsed page URLs stay intact.
        state_msg = json.dumps({
            "t": "state",
            "url": "https://example.com/page",
            "ws_url": "ws://127.0.0.1:18766/live",
            "live_url": "http://127.0.0.1:18766/",
        }).encode("utf-8")
        cleaned_state = browser_proxy.sanitize_upstream_text(state_msg, 18766)
        assert cleaned_state is not None
        self.assertEqual(json.loads(cleaned_state.decode("utf-8")), {"t": "state", "url": "https://example.com/page"})

    def test_end_to_end_proxy_uses_browser_client_rewrites_host_origin_and_relays_frames(self):
        async def scenario() -> None:
            upstream = _MockUpstreamBrowserLive()
            await upstream.start()
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                data_home = base / "data"
                custom_svc_dir = base / "relocated-browser-runtime" / "service"
                custom_svc_dir.mkdir(parents=True)

                srv = hub_server.HubServer(
                    data_home=data_home,
                    cfg=hub_config.HubConfig(host="127.0.0.1", port=0),
                    ctrl_sock_path=base / "ctrl.sock",
                    tunnel_sock_path=base / "tunnel.sock",
                    extra_origins=("https://hub.example.com",),
                )
                await srv.start()

                calls: list[dict] = []

                def fake_service_dir(_home_dir: Path) -> Path:
                    return custom_svc_dir

                def fake_call(_home_dir: Path, request: dict, **_kwargs) -> dict:
                    calls.append(dict(request))
                    if request.get("cmd") == "ping":
                        return {"ok": True, "live": {"on": True, "port": upstream.port}}
                    if request.get("cmd") == "ticket":
                        return {"ok": True, "ticket": upstream.expected_ticket, "expires_at": 99999}
                    return {"ok": False}

                try:
                    _, token = srv.store.create_device(label="BrowserTab")
                    cookie = f"{protocol.SESSION_COOKIE}={token}"

                    with mock.patch.object(browser_client, "service_dir", side_effect=fake_service_dir) as mock_sdir, mock.patch.object(
                        browser_client, "call", side_effect=fake_call
                    ):
                        # Unauthenticated upgrade is refused with 401 before touching browser_client.
                        r0, w0 = await asyncio.open_connection("127.0.0.1", srv.bound_port)
                        w0.write(
                            (
                                f"GET {protocol.BROWSER_WS_PATH}?topic=T100 HTTP/1.1\r\n"
                                f"Host: hub.example.com\r\nOrigin: https://hub.example.com\r\n"
                                f"Upgrade: websocket\r\nConnection: Upgrade\r\n"
                                f"Sec-WebSocket-Key: {ws_proto.make_client_key()}\r\nSec-WebSocket-Version: 13\r\n\r\n"
                            ).encode("ascii")
                        )
                        await w0.drain()
                        head0 = await asyncio.wait_for(r0.readuntil(b"\r\n\r\n"), 3.0)
                        w0.close()
                        self.assertIn(b"401 Unauthorized", head0)
                        self.assertEqual(calls, [])

                        # Authenticated upgrade from public Origin rewrites upstream Host/Origin to 127.0.0.1:<port>!
                        reader, writer = await asyncio.open_connection("127.0.0.1", srv.bound_port, limit=ws_proto.MESSAGE_MAX)
                        writer.write(
                            (
                                f"GET {protocol.BROWSER_WS_PATH}?topic=T100&quality=70 HTTP/1.1\r\n"
                                f"Host: hub.example.com\r\nOrigin: https://hub.example.com\r\n"
                                f"Cookie: {cookie}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                                f"Sec-WebSocket-Key: {ws_proto.make_client_key()}\r\nSec-WebSocket-Version: 13\r\n\r\n"
                            ).encode("ascii")
                        )
                        await writer.drain()
                        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5.0)
                        self.assertIn(b"101 Switching Protocols", head)

                        # 1) First frame is scrubbed ready (NO port field!).
                        op1, body1 = await asyncio.wait_for(ws_proto.read_message(reader, require_masked=False), 5.0)
                        self.assertEqual(op1, ws_proto.TEXT)
                        ready_msg = json.loads(body1.decode("utf-8"))
                        self.assertEqual(ready_msg, {"t": "ready", "topic": "T100", "frames_ahead": 2})
                        self.assertNotIn("port", ready_msg)

                        # 2) Second frame is binary JPEG (the upstream "ticket" frame was suppressed!).
                        op2, body2 = await asyncio.wait_for(ws_proto.read_message(reader, require_masked=False), 5.0)
                        self.assertEqual(op2, ws_proto.BINARY)
                        self.assertEqual(body2, upstream.binary_frame)

                        # 3) Send client input command and receive upstream done reply.
                        cmd = {"t": "takeover", "id": "cmd-1"}
                        await ws_proto.write_frame(
                            writer,
                            ws_proto.encode(ws_proto.TEXT, json.dumps(cmd).encode("utf-8"), masked=True),
                        )
                        op3, body3 = await asyncio.wait_for(ws_proto.read_message(reader, require_masked=False), 5.0)
                        self.assertEqual(op3, ws_proto.TEXT)
                        self.assertEqual(json.loads(body3.decode("utf-8")), {"t": "done", "id": "cmd-1", "ok": True})
                        writer.close()

                        # Verify browser_client.service_dir() & browser_client.call() were used and Host/Origin rewritten!
                        self.assertGreaterEqual(mock_sdir.call_count, 1)
                        self.assertEqual([c["cmd"] for c in calls], ["ping", "ticket"])
                        self.assertEqual(calls[1]["origins"], [f"http://127.0.0.1:{upstream.port}"])
                        self.assertEqual(upstream.seen_host, f"127.0.0.1:{upstream.port}")
                        self.assertEqual(upstream.seen_origin, f"http://127.0.0.1:{upstream.port}")
                        self.assertEqual(upstream.seen_commands, [cmd])
                finally:
                    await srv.stop(drain_timeout=0.3)
                    await upstream.stop()

        asyncio.run(scenario())

    def test_upstream_ping_forwarded_dead_client_timeout_and_mid_prepare_revocation(self):
        async def scenario() -> None:
            ping_received_by_client = asyncio.Event()
            upstream_closed = asyncio.Event()
            upstream_pong_seen: list[bytes] = []

            async def ping_upstream_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
                try:
                    raw_head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5.0)
                    lines = raw_head[:-4].decode("latin-1").split("\r\n")
                    hdrs = {k.strip().lower(): v.strip() for row in lines[1:] if ":" in row for k, _, v in [row.partition(":")]}
                    accept = ws_proto.accept_key(hdrs["sec-websocket-key"])
                    writer.write(
                        (
                            "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                            f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                        ).encode("latin-1")
                    )
                    await writer.drain()
                    # Send PING to proxy; proxy must forward to downstream, NOT spoof PONG for a dead client!
                    await ws_proto.write_frame(writer, ws_proto.encode(ws_proto.PING, b"hb1", masked=False))
                    await ws_proto.read_message(
                        reader,
                        on_pong=lambda p: _append_async(upstream_pong_seen, p),
                        quiet=3.0,
                        require_masked=True,
                    )
                except (asyncio.IncompleteReadError, ConnectionError, OSError, asyncio.TimeoutError, ws_proto.ProtocolError):
                    pass
                finally:
                    upstream_closed.set()
                    with contextlib.suppress(OSError):
                        writer.close()

            async def _append_async(box: list[bytes], data: bytes) -> None:
                box.append(data)

            up_srv = await asyncio.start_server(ping_upstream_handler, host="127.0.0.1", port=0)
            up_port = int(up_srv.sockets[0].getsockname()[1])

            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                data_home = base / "data"
                svc_dir = base / "svc"
                svc_dir.mkdir()
                srv = hub_server.HubServer(
                    data_home=data_home,
                    cfg=hub_config.HubConfig(host="127.0.0.1", port=0),
                    ctrl_sock_path=base / "ctrl.sock",
                    tunnel_sock_path=base / "tunnel.sock",
                )
                srv.browser_proxy = browser_proxy.BrowserProxy(data_home, client_ping_seconds=0.5, client_quiet_max=1.0)
                await srv.start()
                try:
                    origin = f"http://127.0.0.1:{srv.bound_port}"
                    dev, token = srv.store.create_device(label="DeadTab")
                    cookie = f"{protocol.SESSION_COOKIE}={token}"

                    def fake_call(_home: Path, req: dict, **_kw) -> dict:
                        if req.get("cmd") == "ping":
                            return {"ok": True, "live": {"on": True, "port": up_port}}
                        return {"ok": True, "ticket": "t-ping"}

                    with mock.patch.object(browser_client, "service_dir", return_value=svc_dir), mock.patch.object(
                        browser_client, "call", side_effect=fake_call
                    ):
                        # Non-ASCII quality parameter (%C2%B2) does not crash open_upstream_ws.
                        r_c, w_c = await asyncio.open_connection("127.0.0.1", srv.bound_port)
                        w_c.write(
                            (
                                f"GET {protocol.BROWSER_WS_PATH}?topic=T_dead&quality=%C2%B2 HTTP/1.1\r\n"
                                f"Host: 127.0.0.1:{srv.bound_port}\r\nOrigin: {origin}\r\nCookie: {cookie}\r\n"
                                f"Upgrade: websocket\r\nConnection: Upgrade\r\n"
                                f"Sec-WebSocket-Key: {ws_proto.make_client_key()}\r\nSec-WebSocket-Version: 13\r\n\r\n"
                            ).encode("ascii")
                        )
                        await w_c.drain()
                        head = await asyncio.wait_for(r_c.readuntil(b"\r\n\r\n"), 3.0)
                        self.assertIn(b"101 Switching Protocols", head)

                        # Client receives the forwarded upstream PING frame and does NOT answer PONG.
                        _, op_p, payload_p = await asyncio.wait_for(
                            ws_proto.read_frame(r_c, require_masked=False), 3.0
                        )
                        self.assertEqual(op_p, ws_proto.PING)
                        self.assertEqual(payload_p, b"hb1")
                        ping_received_by_client.set()
                        self.assertEqual(upstream_pong_seen, [])

                        # Dead downstream tab times out after client_quiet_max=1.0s and closes upstream too!
                        await asyncio.wait_for(upstream_closed.wait(), 3.0)
                        w_c.close()

                        # Device revoked mid-prepare() is refused 401 before 101 and up_writer is closed.
                        dev2, token2 = srv.store.create_device(label="RevokeMidPrepare")
                        cookie2 = f"{protocol.SESSION_COOKIE}={token2}"
                        orig_prepare = srv.browser_proxy.prepare
                        closed_flag = {"up_closed": False}

                        async def prepare_and_revoke(topic: str, quality: str = ""):
                            lp, ur, uw = await orig_prepare(topic=topic, quality=quality)
                            orig_close = uw.close

                            def track_close():
                                closed_flag["up_closed"] = True
                                orig_close()

                            uw.close = track_close  # type: ignore[method-assign]
                            srv.store.revoke_device(dev2["device_id"])
                            return lp, ur, uw

                        with mock.patch.object(srv.browser_proxy, "prepare", side_effect=prepare_and_revoke):
                            r_m, w_m = await asyncio.open_connection("127.0.0.1", srv.bound_port)
                            w_m.write(
                                (
                                    f"GET {protocol.BROWSER_WS_PATH}?topic=T_rev HTTP/1.1\r\n"
                                    f"Host: 127.0.0.1:{srv.bound_port}\r\nOrigin: {origin}\r\nCookie: {cookie2}\r\n"
                                    f"Upgrade: websocket\r\nConnection: Upgrade\r\n"
                                    f"Sec-WebSocket-Key: {ws_proto.make_client_key()}\r\nSec-WebSocket-Version: 13\r\n\r\n"
                                ).encode("ascii")
                            )
                            await w_m.drain()
                            head_m = await asyncio.wait_for(r_m.readuntil(b"\r\n\r\n"), 3.0)
                            w_m.close()
                        self.assertIn(b"401 Unauthorized", head_m)
                        self.assertTrue(closed_flag["up_closed"])
                finally:
                    await srv.stop(drain_timeout=0.3)
                    up_srv.close()

        asyncio.run(scenario())

    def test_r2_logout_to_thread_kicks_browser_proxy_unified_close_race_and_browser_live_slot_leak(self):
        async def scenario() -> None:
            # 1. R2-P0-1: POST /api/v1/auth/logout (via to_thread) with active /api/v1/browser/ws returns 200,
            # emits Set-Cookie clear header and closes the active browser proxy session cleanly.
            async def hold_upstream(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
                try:
                    raw_h = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 5.0)
                    hdrs = {k.strip().lower(): v.strip() for row in raw_h[:-4].decode("latin-1").split("\r\n")[1:] if ":" in row for k, _, v in [row.partition(":")]}
                    acc = ws_proto.accept_key(hdrs["sec-websocket-key"])
                    w.write(
                        (
                            "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                            f"Connection: Upgrade\r\nSec-WebSocket-Accept: {acc}\r\n\r\n"
                        ).encode("latin-1")
                    )
                    await w.drain()
                    with contextlib.suppress(asyncio.IncompleteReadError, ConnectionError, OSError, asyncio.TimeoutError):
                        await ws_proto.read_message(r, require_masked=True, quiet=5.0)
                finally:
                    with contextlib.suppress(OSError):
                        w.close()

            up_srv = await asyncio.start_server(hold_upstream, host="127.0.0.1", port=0)
            up_port = int(up_srv.sockets[0].getsockname()[1])

            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                data_home = base / "data"
                svc_dir = base / "svc"
                svc_dir.mkdir()
                srv = hub_server.HubServer(
                    data_home=data_home,
                    cfg=hub_config.HubConfig(host="127.0.0.1", port=0),
                    ctrl_sock_path=base / "ctrl.sock",
                    tunnel_sock_path=base / "tunnel.sock",
                )
                await srv.start()
                try:
                    origin = f"http://127.0.0.1:{srv.bound_port}"
                    _, tok = srv.store.create_device(label="ActiveBrowser")
                    cookie = f"{protocol.SESSION_COOKIE}={tok}"

                    def fake_call(_home: Path, req: dict, **_kw) -> dict:
                        if req.get("cmd") == "ping":
                            return {"ok": True, "live": {"on": True, "port": up_port}}
                        return {"ok": True, "ticket": "t-logout"}

                    with mock.patch.object(browser_client, "service_dir", return_value=svc_dir), mock.patch.object(
                        browser_client, "call", side_effect=fake_call
                    ):
                        br, bw = await asyncio.open_connection("127.0.0.1", srv.bound_port)
                        bw.write(
                            (
                                f"GET {protocol.BROWSER_WS_PATH}?topic=T_logout HTTP/1.1\r\n"
                                f"Host: 127.0.0.1:{srv.bound_port}\r\nOrigin: {origin}\r\nCookie: {cookie}\r\n"
                                f"Upgrade: websocket\r\nConnection: Upgrade\r\n"
                                f"Sec-WebSocket-Key: {ws_proto.make_client_key()}\r\nSec-WebSocket-Version: 13\r\n\r\n"
                            ).encode("ascii")
                        )
                        await bw.drain()
                        h101 = await asyncio.wait_for(br.readuntil(b"\r\n\r\n"), 3.0)
                        self.assertIn(b"101 Switching Protocols", h101)
                        await asyncio.sleep(0.05)
                        self.assertEqual(len(srv.browser_proxy._sessions), 1)

                        # Logout runs inside asyncio.to_thread and must dispatch kick onto event loop cleanly.
                        lr, lw = await asyncio.open_connection("127.0.0.1", srv.bound_port)
                        lw.write(
                            (
                                f"POST /api/v1/auth/logout HTTP/1.1\r\nHost: 127.0.0.1:{srv.bound_port}\r\n"
                                f"Origin: {origin}\r\nX-Covey-CSRF: 1\r\nCookie: {cookie}\r\n"
                                f"Content-Length: 2\r\nConnection: close\r\n\r\n{{}}"
                            ).encode("ascii")
                        )
                        await lw.drain()
                        logout_resp = await asyncio.wait_for(lr.read(4096), 3.0)
                        lw.close()
                        self.assertIn(b"200 OK", logout_resp)
                        self.assertIn(b"Set-Cookie:", logout_resp)

                        op_c, body_c = await asyncio.wait_for(ws_proto.read_message(br, require_masked=False), 2.0)
                        self.assertEqual(op_c, ws_proto.CLOSE)
                        self.assertEqual(ws_proto.decode_close(body_c)[0], protocol.WS_CLOSE_REPLACED)
                        for _ in range(30):
                            if not srv.browser_proxy._sessions:
                                break
                            await asyncio.sleep(0.02)
                        self.assertEqual(len(srv.browser_proxy._sessions), 0)
                        bw.close()
                finally:
                    await srv.stop(drain_timeout=0.3)
                    up_srv.close()

            # 2. R2-P1-7: relay() owns the single _finalize_close() so slow client drain completes AND upstream gets CLOSE.
            events: list[tuple[str, str]] = []

            class _SlowWriter:
                transport = None

                def __init__(self, tag: str, delay: float = 0.0):
                    self.tag = tag
                    self.delay = delay

                def write(self, _data: bytes) -> None:
                    events.append((self.tag, "write"))

                async def drain(self) -> None:
                    if self.delay:
                        await asyncio.sleep(self.delay)
                    events.append((self.tag, "drained"))

                def close(self) -> None:
                    events.append((self.tag, "close"))

            c_reader = asyncio.StreamReader()
            c_reader.feed_data(ws_proto.encode(ws_proto.TEXT, b"unmasked", masked=False))
            c_reader.feed_eof()
            u_reader = asyncio.StreamReader()
            c_writer = _SlowWriter("client", delay=0.05)
            u_writer = _SlowWriter("upstream", delay=0.01)
            proxy = browser_proxy.BrowserProxy(Path("/tmp"), client_ping_seconds=10.0, client_quiet_max=10.0)
            await proxy.relay(
                device_id="dev_race",
                live_port=18766,
                client_reader=c_reader,
                client_writer=c_writer,  # type: ignore[arg-type]
                up_reader=u_reader,
                up_writer=u_writer,  # type: ignore[arg-type]
            )
            self.assertIn(("client", "drained"), events)
            self.assertIn(("upstream", "drained"), events)
            self.assertLess(events.index(("client", "drained")), events.index(("client", "close")))
            self.assertLess(events.index(("upstream", "drained")), events.index(("upstream", "close")))

            # 3. P2-1: browser_live non-ASCII Sec-WebSocket-Key refuses 400 and never leaks LiveServer.open slot.
            class _FakeHost:
                async def changed(self) -> None:
                    pass

            class _FakeService:
                host = _FakeHost()

            live_srv = browser_live.LiveServer(_FakeService(), lambda _msg: None)
            tok_live, _ = live_srv.tickets.issue("T1", ["http://127.0.0.1:18650"], 60)
            bad_r = asyncio.StreamReader()
            bad_r.feed_data(
                (
                    f"GET /live?ticket={tok_live} HTTP/1.1\r\nHost: 127.0.0.1:18766\r\n"
                    "Origin: http://127.0.0.1:18650\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                    "Sec-WebSocket-Key: \xe2\x98\x83\r\nSec-WebSocket-Version: 13\r\n\r\n"
                ).encode("latin-1")
            )
            bad_r.feed_eof()
            written = bytearray()

            class _BufWriter:
                transport = None

                def write(self, data: bytes) -> None:
                    written.extend(data)

                async def drain(self) -> None:
                    pass

                def close(self) -> None:
                    pass

            conn = await live_srv.handshake(bad_r, _BufWriter())
            self.assertIsNone(conn)
            self.assertEqual(len(live_srv.open), 0)
            self.assertIn(b"400 Bad Request", bytes(written))

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
