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


if __name__ == "__main__":
    unittest.main()
