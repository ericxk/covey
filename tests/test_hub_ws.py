"""Unit tests for async v3 state_bridge (in-memory UDS mock), /api/v1/ws fanout, backpressure and API router hook."""
from __future__ import annotations

import asyncio
import contextlib
import json
import tempfile
import unittest
from pathlib import Path

from covey.core import browser_client
from covey.hub import config as hub_config, http_proto, protocol, server as hub_server, ws_proto
from covey.state import wire


class _MockStateV3Server:
    """Pure in-memory asyncio UDS mock implementing protocol v3 hello, changes.watch and 4-key error.detail."""

    def __init__(self, sock_path: Path):
        self.sock_path = sock_path
        self.generation = "gen-1"
        self.epoch = 1
        self.min_changes_seq = 1
        self.rows: list[dict] = []
        self.server: asyncio.AbstractServer | None = None
        self.hello_calls: list[dict] = []
        self.active_watchers = 0
        self.max_watchers_seen = 0
        self._event = asyncio.Event()
        self._writers: set[asyncio.StreamWriter] = set()

    async def start(self) -> None:
        with browser_client.short(self.sock_path) as addr:
            self.server = await asyncio.start_unix_server(self._handle, path=addr, limit=wire.MAX_FRAME)

    async def stop(self) -> None:
        self._event.set()
        for writer in list(self._writers):
            with contextlib.suppress(OSError):
                writer.close()
        if self.server is not None:
            self.server.close()
            with contextlib.suppress(asyncio.TimeoutError, OSError):
                await asyncio.wait_for(self.server.wait_closed(), timeout=2.0)
            self.server = None
        for writer in list(self._writers):
            with contextlib.suppress(OSError, asyncio.TimeoutError):
                await asyncio.wait_for(writer.wait_closed(), timeout=1.0)
        self._writers.clear()
        with contextlib.suppress(OSError):
            self.sock_path.unlink()

    def push_change(self, entity_type: str, entity_id: str, payload: dict) -> int:
        seq = (self.rows[-1]["seq"] + 1) if self.rows else 1
        self.rows.append({
            "seq": seq,
            "entity_type": entity_type,
            "entity_id": entity_id,
            "op": "upsert",
            "revision": seq,
            "quiet": 0,
            "payload_json": json.dumps(payload),
            "ts": 1700000000.0 + seq,
        })
        self._event.set()
        return seq

    def rotate_generation(self, new_gen: str) -> None:
        self.generation = new_gen
        self.rows.clear()
        self.min_changes_seq = 1
        self._event.set()

    def trim_to(self, min_seq: int) -> None:
        self.min_changes_seq = min_seq
        self.rows = [row for row in self.rows if row["seq"] >= min_seq]
        self._event.set()

    def _reply(self, req_id: int, result: dict | None = None, error: dict | None = None) -> bytes:
        msg: dict[str, object] = {
            "id": req_id,
            "ok": error is None,
            "epoch": self.epoch,
            "generation": self.generation,
            "mode": "db",
        }
        if error is None:
            msg["result"] = result or {}
        else:
            msg["error"] = error
        return wire.encode(msg)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._writers.add(writer)
        try:
            while True:
                try:
                    raw_head = await reader.readexactly(wire.HEADER.size)
                except asyncio.IncompleteReadError:
                    return
                (size,) = wire.HEADER.unpack(raw_head)
                body = await reader.readexactly(size) if size else b""
                req = json.loads(body.decode("utf-8"))
                req_id = req["id"]
                op = req["op"]
                args = req.get("args") or {}

                if op == "hello":
                    self.hello_calls.append(args)
                    if args.get("proto_min") != 3 or args.get("proto_max") != 3:
                        writer.write(self._reply(req_id, error={"code": "proto_unsupported", "message": "need v3"}))
                    else:
                        head = self.rows[-1]["seq"] if self.rows else 0
                        writer.write(
                            self._reply(
                                req_id,
                                {
                                    "proto": 3,
                                    "service_version": 3,
                                    "generation": self.generation,
                                    "latest_seq": head,
                                    "min_changes_seq": self.min_changes_seq,
                                },
                            )
                        )
                    await writer.drain()
                    continue

                if op == "ping":
                    writer.write(self._reply(req_id, {"pong": True, "generation": self.generation}))
                    await writer.drain()
                    continue

                if op == "changes.watch":
                    self.active_watchers += 1
                    self.max_watchers_seen = max(self.max_watchers_seen, self.active_watchers)
                    try:
                        req_gen = args.get("generation")
                        after_seq = int(args.get("after_seq", 0))
                        wait_ms = int(args.get("wait_ms", 1000))
                        head = self.rows[-1]["seq"] if self.rows else 0
                        if req_gen != self.generation:
                            writer.write(
                                self._reply(
                                    req_id,
                                    error={
                                        "code": "generation_changed",
                                        "message": "generation changed",
                                        "detail": {
                                            "reason": "generation_changed",
                                            "generation": self.generation,
                                            "min_seq": self.min_changes_seq,
                                            "head_seq": head,
                                        },
                                    },
                                )
                            )
                            await writer.drain()
                            continue
                        if after_seq < self.min_changes_seq - 1:
                            writer.write(
                                self._reply(
                                    req_id,
                                    error={
                                        "code": "cursor_expired",
                                        "message": "trimmed",
                                        "detail": {
                                            "reason": "trimmed",
                                            "generation": self.generation,
                                            "min_seq": self.min_changes_seq,
                                            "head_seq": head,
                                        },
                                    },
                                )
                            )
                            await writer.drain()
                            continue
                        matching = [r for r in self.rows if r["seq"] > after_seq]
                        if not matching and wait_ms > 0:
                            self._event.clear()
                            with contextlib.suppress(asyncio.TimeoutError):
                                await asyncio.wait_for(self._event.wait(), timeout=wait_ms / 1000.0)
                            head = self.rows[-1]["seq"] if self.rows else 0
                            if req_gen != self.generation:
                                writer.write(
                                    self._reply(
                                        req_id,
                                        error={
                                            "code": "generation_changed",
                                            "message": "generation changed",
                                            "detail": {
                                                "reason": "generation_changed",
                                                "generation": self.generation,
                                                "min_seq": self.min_changes_seq,
                                                "head_seq": head,
                                            },
                                        },
                                    )
                                )
                                await writer.drain()
                                continue
                            if after_seq < self.min_changes_seq - 1:
                                writer.write(
                                    self._reply(
                                        req_id,
                                        error={
                                            "code": "cursor_expired",
                                            "message": "trimmed",
                                            "detail": {
                                                "reason": "trimmed",
                                                "generation": self.generation,
                                                "min_seq": self.min_changes_seq,
                                                "head_seq": head,
                                            },
                                        },
                                    )
                                )
                                await writer.drain()
                                continue
                            matching = [r for r in self.rows if r["seq"] > after_seq]
                        writer.write(
                            self._reply(
                                req_id,
                                {
                                    "rows": matching,
                                    "more": False,
                                    "generation": self.generation,
                                    "min_changes_seq": self.min_changes_seq,
                                    "latest_seq": self.rows[-1]["seq"] if self.rows else 0,
                                },
                            )
                        )
                        await writer.drain()
                    finally:
                        self.active_watchers -= 1
                    continue

                writer.write(self._reply(req_id, error={"code": "unknown_op", "message": op}))
                await writer.drain()
        except (ConnectionError, OSError):
            return
        finally:
            self._writers.discard(writer)
            with contextlib.suppress(OSError):
                writer.close()


async def _open_hub_ws(
    port: int,
    path: str,
    origin: str,
    cookie: str = "",
) -> tuple[int, asyncio.StreamReader, asyncio.StreamWriter]:
    reader, writer = await asyncio.open_connection("127.0.0.1", port, limit=ws_proto.MESSAGE_MAX)
    key = ws_proto.make_client_key()
    lines = [
        f"GET {path} HTTP/1.1",
        f"Host: 127.0.0.1:{port}",
        f"Origin: {origin}",
        "Upgrade: websocket",
        "Connection: Upgrade",
        f"Sec-WebSocket-Key: {key}",
        "Sec-WebSocket-Version: 13",
    ]
    if cookie:
        lines.append(f"Cookie: {cookie}")
    lines.extend(["", ""])
    writer.write("\r\n".join(lines).encode("latin-1"))
    await writer.drain()
    raw_head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5.0)
    status = int(raw_head.split(b"\r\n", 1)[0].decode("latin-1").split(" ")[1])
    return status, reader, writer


async def _ws_recv_json(reader: asyncio.StreamReader, timeout: float = 5.0) -> dict:
    op, body = await asyncio.wait_for(ws_proto.read_message(reader, require_masked=False), timeout)
    assert op == ws_proto.TEXT, f"expected TEXT frame, got opcode {op}"
    return json.loads(body.decode("utf-8"))


class StateBridgeAndWsHubTest(unittest.TestCase):
    def test_state_bridge_v3_fanout_single_watcher_and_resync_detail(self):
        async def scenario() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                mock_sock = base / "state.sock"
                mock_state = _MockStateV3Server(mock_sock)
                await mock_state.start()

                srv = hub_server.HubServer(
                    data_home=base / "data",
                    cfg=hub_config.HubConfig(host="127.0.0.1", port=0),
                    ctrl_sock_path=base / "ctrl.sock",
                    tunnel_sock_path=base / "tunnel.sock",
                )
                await srv.start()
                try:
                    bridge = srv.state_bridges.mount("bot-1", mock_sock, auto_start=True, watch_wait_ms=1500, pool_size=2)
                    # Wait for v3 handshake and initial watcher registration.
                    for _ in range(50):
                        if bridge.connected:
                            break
                        await asyncio.sleep(0.02)
                    self.assertTrue(bridge.connected)
                    self.assertTrue(any(c.get("proto_min") == 3 and c.get("proto_max") == 3 for c in mock_state.hello_calls))

                    # Short query pool works concurrently with watcher.
                    pong = await bridge.query("ping")
                    self.assertTrue(pong["pong"])

                    # Connect 6 browser WS clients and verify they ALL share exactly 1 covey-state watcher!
                    origin = f"http://127.0.0.1:{srv.bound_port}"
                    dev, token = srv.store.create_device(label="Tabs")
                    cookie = f"{protocol.SESSION_COOKIE}={token}"
                    clients = []
                    for _ in range(6):
                        st, r, w = await _open_hub_ws(srv.bound_port, protocol.WS_PATH, origin, cookie=cookie)
                        self.assertEqual(st, 101)
                        hello_bytes = json.dumps(
                            {"t": "hello", "generation": "gen-1", "after_seq": 0, "client_rev": "v2"},
                            separators=(",", ":"),
                        ).encode("utf-8")
                        await ws_proto.write_frame(w, ws_proto.encode(ws_proto.TEXT, hello_bytes, masked=True))
                        hello_ok = await _ws_recv_json(r)
                        self.assertEqual(hello_ok["t"], "hello_ok")
                        self.assertEqual(hello_ok["generation"], "gen-1")
                        clients.append((r, w))

                    # Push one change on mock covey-state -> fanned out to all 6 WS clients via 1 watcher!
                    mock_state.push_change("topic", "T999", {"title": "Fanout works"})
                    for r, _ in clients:
                        delta = await _ws_recv_json(r)
                        self.assertEqual(delta["t"], "delta")
                        self.assertEqual(delta["entity"], "topic")
                        self.assertEqual(delta["id"], "T999")
                        self.assertEqual(delta["patch"]["title"], "Fanout works")
                    self.assertEqual(mock_state.max_watchers_seen, 1)

                    # Rotate generation on mock covey-state -> all clients receive resync_required(generation_changed).
                    mock_state.rotate_generation("gen-2")
                    for r, _ in clients:
                        resync = await _ws_recv_json(r)
                        self.assertEqual(resync["t"], "resync_required")
                        self.assertEqual(resync["reason"], "generation_changed")
                        self.assertEqual(resync["generation"], "gen-2")

                    # Trim cursor ahead of watcher (after_seq=5 < min_changes_seq-1=9) -> cursor_expired 4-key error.detail.
                    for idx in range(5):
                        mock_state.push_change("topic", f"T{idx}", {"n": idx})
                    for r, _ in clients:
                        for _ in range(5):
                            await _ws_recv_json(r)
                    mock_state.trim_to(10)
                    for r, _ in clients:
                        trimmed_notice = await _ws_recv_json(r)
                        self.assertEqual(trimmed_notice["t"], "resync_required")
                        self.assertEqual(trimmed_notice["reason"], "cursor_expired")
                        self.assertEqual(trimmed_notice["generation"], "gen-2")

                    # Device revocation kills all live WS sessions for that device immediately with Close 4009!
                    srv.ws_hub.kick_device(dev["device_id"])
                    for r, w in clients:
                        op, payload = await asyncio.wait_for(ws_proto.read_message(r, require_masked=False), 3.0)
                        self.assertEqual(op, ws_proto.CLOSE)
                        code, _ = ws_proto.decode_close(payload)
                        self.assertEqual(code, protocol.WS_CLOSE_REPLACED)
                        w.close()
                        with contextlib.suppress(OSError):
                            await w.wait_closed()

                    # Verify after_seq == min_changes_seq - 1 boundary is accepted legally on hello with replay.
                    await srv.state_bridges.unmount("bot-1")
                    _, token2 = srv.store.create_device(label="BoundaryTab")
                    cookie2 = f"{protocol.SESSION_COOKIE}={token2}"
                    srv.ws_hub.set_cursor("gen-3", head_seq=10, min_seq=10)
                    srv.ws_hub.publish_delta("topic", "T10", seq=10, patch={"ok": True})
                    st_b, r_b, w_b = await _open_hub_ws(srv.bound_port, protocol.WS_PATH, origin, cookie=cookie2)
                    self.assertEqual(st_b, 101)
                    b_hello = json.dumps(
                        {"t": "hello", "generation": "gen-3", "after_seq": 9, "client_rev": "v2"},
                        separators=(",", ":"),
                    ).encode("utf-8")
                    await ws_proto.write_frame(w_b, ws_proto.encode(ws_proto.TEXT, b_hello, masked=True))
                    b_ok = await _ws_recv_json(r_b)
                    self.assertEqual(b_ok["t"], "hello_ok")
                    b_d = await _ws_recv_json(r_b)
                    self.assertEqual(b_d["seq"], 10)
                    w_b.close()
                    with contextlib.suppress(OSError):
                        await w_b.wait_closed()
                finally:
                    await srv.stop(drain_timeout=0.3)
                    await mock_state.stop()

        asyncio.run(scenario())

    def test_ws_slow_consumer_eviction_4008_and_register_api_router(self):
        async def scenario() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                srv = hub_server.HubServer(
                    data_home=base / "data",
                    cfg=hub_config.HubConfig(host="127.0.0.1", port=0),
                    ctrl_sock_path=base / "ctrl.sock",
                    tunnel_sock_path=base / "tunnel.sock",
                )
                # Tighten outbound frame limit for fast deterministic overflow verification.
                srv.ws_hub.max_outbound_frames = 4

                # Register a custom API router (extension point reserved for M2-P2).
                async def sample_router(req: http_proto.HttpRequest, ctx: hub_server.RequestContext):
                    if req.path == "/api/v1/bootstrap" and req.method == "GET":
                        return http_proto.json_response(200, {"device_id": ctx.device["device_id"], "mounted": True})
                    return None

                srv.register_api_router(sample_router)
                await srv.start()
                try:
                    origin = f"http://127.0.0.1:{srv.bound_port}"
                    dev, token = srv.store.create_device(label="SlowClient")
                    cookie = f"{protocol.SESSION_COOKIE}={token}"

                    # Verify register_api_router dispatches authenticated /api/v1/bootstrap.
                    r_http, w_http = await asyncio.open_connection("127.0.0.1", srv.bound_port)
                    w_http.write(
                        f"GET /api/v1/bootstrap HTTP/1.1\r\nHost: 127.0.0.1:{srv.bound_port}\r\n"
                        f"Cookie: {cookie}\r\nConnection: close\r\n\r\n".encode("ascii")
                    )
                    await w_http.drain()
                    raw = await asyncio.wait_for(r_http.read(), 3.0)
                    w_http.close()
                    self.assertIn(b"200 OK", raw)
                    self.assertIn(dev["device_id"].encode("ascii"), raw)

                    # Verify empty Origin WS upgrade is rejected with 403!
                    st_bad, _, w_bad = await _open_hub_ws(srv.bound_port, protocol.WS_PATH, origin="", cookie=cookie)
                    self.assertEqual(st_bad, 403)
                    w_bad.close()

                    # Slow consumer exceeding outbound queue cap gets evicted with Close 4008.
                    st, r_ws, w_ws = await _open_hub_ws(srv.bound_port, protocol.WS_PATH, origin=origin, cookie=cookie)
                    self.assertEqual(st, 101)
                    for idx in range(20):
                        srv.ws_hub.publish_delta("topic", f"T{idx}", patch={"i": idx})
                    # Drain until CLOSE frame arrives.
                    close_code = None
                    for _ in range(30):
                        op, body = await asyncio.wait_for(ws_proto.read_message(r_ws, require_masked=False), 3.0)
                        if op == ws_proto.CLOSE:
                            close_code, _ = ws_proto.decode_close(body)
                            break
                    self.assertEqual(close_code, protocol.WS_CLOSE_SLOW_CONSUMER)
                    w_ws.close()
                    with contextlib.suppress(OSError):
                        await w_ws.wait_closed()

                    # Also verify byte-cap slow consumer eviction (WS_OUTBOUND_MAX_BYTES -> Close 4008).
                    srv.ws_hub.max_outbound_frames = 512
                    srv.ws_hub.max_outbound_bytes = 2048
                    st2, r_ws2, w_ws2 = await _open_hub_ws(srv.bound_port, protocol.WS_PATH, origin=origin, cookie=cookie)
                    self.assertEqual(st2, 101)
                    big_text = "x" * 1024
                    for idx in range(5):
                        srv.ws_hub.publish_delta("topic", f"B{idx}", patch={"blob": big_text})
                    close_code2 = None
                    for _ in range(10):
                        op, body = await asyncio.wait_for(ws_proto.read_message(r_ws2, require_masked=False), 3.0)
                        if op == ws_proto.CLOSE:
                            close_code2, _ = ws_proto.decode_close(body)
                            break
                    self.assertEqual(close_code2, protocol.WS_CLOSE_SLOW_CONSUMER)
                    w_ws2.close()
                    with contextlib.suppress(OSError):
                        await w_ws2.wait_closed()
                finally:
                    await srv.stop(drain_timeout=0.3)

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
