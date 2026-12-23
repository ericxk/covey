"""Unit tests for async v3 state_bridge (in-memory UDS mock), /api/v1/ws fanout, backpressure and API router hook."""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from covey.core import browser_client
from covey.hub import config as hub_config, http_proto, protocol, server as hub_server, state_bridge, ws_hub, ws_proto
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
                        # Mirrors real M2-P1.5 hello(): returns ping metadata without latest_seq/min_changes_seq.
                        writer.write(
                            self._reply(
                                req_id,
                                {
                                    "proto": 3,
                                    "service_version": 3,
                                    "generation": self.generation,
                                    "warm": True,
                                    "busy": False,
                                },
                            )
                        )
                    await writer.drain()
                    continue

                if op == "ping":
                    writer.write(self._reply(req_id, {"pong": True, "generation": self.generation}))
                    await writer.drain()
                    continue

                if op == "status":
                    head = self.rows[-1]["seq"] if self.rows else 0
                    writer.write(
                        self._reply(
                            req_id,
                            {
                                "service_version": 3,
                                "generation": self.generation,
                                "warm": True,
                                "busy": False,
                                "last_change_seq": head,
                            },
                        )
                    )
                    await writer.drain()
                    continue

                if op == "changes.since":
                    req_gen = args.get("generation")
                    after_seq = int(args.get("after_seq", 0))
                    limit = max(1, int(args.get("limit", 500)))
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
                    elif after_seq < self.min_changes_seq - 1:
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
                    else:
                        matching = [r for r in self.rows if r["seq"] > after_seq]
                        taken = matching[:limit]
                        writer.write(
                            self._reply(
                                req_id,
                                {
                                    "rows": taken,
                                    "more": len(matching) > limit,
                                    "generation": self.generation,
                                    "min_changes_seq": self.min_changes_seq,
                                    "latest_seq": head,
                                },
                            )
                        )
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
                    # Pre-hello deltas are not prematurely fanned out before hello_ok.
                    srv.ws_hub.publish_delta("topic", "T_pre", patch={"i": -1})
                    hello_bytes = json.dumps(
                        {"t": "hello", "generation": "default", "after_seq": 1, "client_rev": "v2"},
                        separators=(",", ":"),
                    ).encode("utf-8")
                    await ws_proto.write_frame(w_ws, ws_proto.encode(ws_proto.TEXT, hello_bytes, masked=True))
                    hello_ok = await _ws_recv_json(r_ws)
                    self.assertEqual(hello_ok["t"], "hello_ok")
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
                    hello_bytes2 = json.dumps(
                        {"t": "hello", "generation": "default", "after_seq": srv.ws_hub.head_seq, "client_rev": "v2"},
                        separators=(",", ":"),
                    ).encode("utf-8")
                    await ws_proto.write_frame(w_ws2, ws_proto.encode(ws_proto.TEXT, hello_bytes2, masked=True))
                    self.assertEqual((await _ws_recv_json(r_ws2))["t"], "hello_ok")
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

    def test_eof_reconnect_real_subprocess_more_pagination_busy_backoff_and_pool_no_deadlock(self):
        async def scenario() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                # 1. Real child subprocess UDS server mirroring M2-P1.5 hello/changes.since/changes.watch + abrupt EOF.
                sock = base / "sub-state.sock"
                ready_file = base / "ready"
                sub_code = r'''
import json, os, socket, sys
from covey.core import browser_client
from covey.state import wire
sock_path, ready_path = sys.argv[1], sys.argv[2]
srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
with browser_client.short(sock_path) as bind_addr:
    srv.bind(bind_addr)
srv.listen(8)
open(ready_path, "w").write("ok")
gen = "gen-sub-1"
rows = [{"seq": i, "entity_type": "topic", "entity_id": f"pre-{i}", "op": "upsert", "revision": i, "quiet": 0, "payload_json": "{}", "ts": 1.0} for i in range(1, 6)]
watch_calls = 0

def read_f(conn):
    buf = b""
    while len(buf) < wire.HEADER.size:
        chunk = conn.recv(wire.HEADER.size - len(buf))
        if not chunk:
            return None
        buf += chunk
    (sz,) = wire.HEADER.unpack(buf)
    body = b""
    while len(body) < sz:
        chunk = conn.recv(sz - len(body))
        if not chunk:
            return None
        body += chunk
    return json.loads(body.decode("utf-8"))

def reply(conn, rid, res=None, err=None):
    msg = {"id": rid, "ok": err is None, "epoch": 1, "generation": gen, "mode": "db"}
    if err is None:
        msg["result"] = res or {}
    else:
        msg["error"] = err
    conn.sendall(wire.encode(msg))

for conn_idx in range(3):
    conn, _ = srv.accept()
    try:
        while True:
            req = read_f(conn)
            if req is None:
                break
            rid, op, args = req["id"], req["op"], req.get("args") or {}
            if op == "hello":
                reply(conn, rid, {"proto": 3, "service_version": 3, "generation": gen, "warm": True, "busy": False})
            elif op == "changes.since":
                reply(conn, rid, {"rows": rows[:1], "more": True, "generation": gen, "min_changes_seq": 1, "latest_seq": rows[-1]["seq"]})
            elif op == "changes.watch":
                watch_calls += 1
                if watch_calls == 1:
                    # Drop connection abruptly (EOF) to verify watcher catches IncompleteReadError and reconnects!
                    conn.close()
                    break
                if watch_calls == 2:
                    # Return paginated more=True batch (seq 6 only while latest_seq=10) to verify batch head_seq=6.
                    r6 = {"seq": 6, "entity_type": "topic", "entity_id": "live-6", "op": "upsert", "revision": 6, "quiet": 0, "payload_json": "{}", "ts": 2.0}
                    reply(conn, rid, {"rows": [r6], "more": True, "generation": gen, "min_changes_seq": 1, "latest_seq": 10})
                else:
                    r7 = {"seq": 7, "entity_type": "topic", "entity_id": "live-7", "op": "upsert", "revision": 7, "quiet": 0, "payload_json": "{}", "ts": 3.0}
                    reply(conn, rid, {"rows": [r7], "more": False, "generation": gen, "min_changes_seq": 1, "latest_seq": 7})
                    conn.close()
                    srv.close()
                    sys.exit(0)
            else:
                reply(conn, rid, {"ok": True})
    finally:
        try:
            conn.close()
        except OSError:
            pass
'''
                repo_root = str(Path(__file__).resolve().parents[1])
                env = dict(os.environ, PYTHONPATH=repo_root)
                proc = subprocess.Popen(
                    [sys.executable, "-B", "-c", sub_code, str(sock), str(ready_file)],
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
                try:
                    for _ in range(500):
                        if ready_file.exists():
                            break
                        if proc.poll() is not None:
                            break
                        await asyncio.sleep(0.02)
                    if not ready_file.exists():
                        err_out = proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else ""
                        self.fail(f"mock state subprocess did not become ready (rc={proc.poll()}): {err_out}")

                    events: list = []
                    bridge = state_bridge.BotStateBridge(
                        "bot-sub", sock, watch_wait_ms=500, pool_size=2, backoff_min=0.02, backoff_max=0.1
                    )
                    bridge.add_listener(events.append)
                    bridge.start()
                    for _ in range(100):
                        if sum(isinstance(ev, state_bridge.ChangeBatch) for ev in events) >= 2:
                            break
                        await asyncio.sleep(0.03)
                    await bridge.stop()

                    # Cold start initialized head_seq=5 without replaying pre-seeded rows 1..5.
                    cursors = [ev for ev in events if isinstance(ev, state_bridge.CursorReady)]
                    batches = [ev for ev in events if isinstance(ev, state_bridge.ChangeBatch)]
                    self.assertEqual(len(cursors), 1)
                    self.assertEqual((cursors[0].head_seq, cursors[0].min_seq), (5, 1))
                    # Reconnected after abrupt EOF and delivered live seq=6 (more=True -> head_seq=6, NOT 10) and seq=7.
                    self.assertGreaterEqual(len(batches), 2)
                    self.assertEqual(batches[0].rows[0]["seq"], 6)
                    self.assertEqual(batches[0].head_seq, 6)
                    self.assertEqual(batches[1].rows[0]["seq"], 7)
                finally:
                    proc.wait(timeout=5.0)
                    if proc.stdout is not None:
                        proc.stdout.close()
                    if proc.stderr is not None:
                        proc.stderr.close()

                # 2. Short-query Semaphore pool never deadlocks when callers > pool_size and in-flight calls fail.
                pool_sock = base / "pool.sock"
                call_idx = 0

                async def flaky_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
                    nonlocal call_idx
                    try:
                        while True:
                            raw_head = await reader.readexactly(wire.HEADER.size)
                            (size,) = wire.HEADER.unpack(raw_head)
                            body = await reader.readexactly(size)
                            req = json.loads(body.decode("utf-8"))
                            if req["op"] == "hello":
                                writer.write(
                                    wire.encode({"id": req["id"], "ok": True, "result": {"proto": 3, "generation": "g"}})
                                )
                                await writer.drain()
                                continue
                            call_idx += 1
                            if call_idx <= 2:
                                writer.close()
                                return
                            await asyncio.sleep(0.02)
                            writer.write(wire.encode({"id": req["id"], "ok": True, "result": {"n": call_idx}}))
                            await writer.drain()
                    except (asyncio.IncompleteReadError, ConnectionError, OSError):
                        pass
                    finally:
                        with contextlib.suppress(OSError):
                            writer.close()

                with browser_client.short(pool_sock) as addr:
                    flaky_srv = await asyncio.start_unix_server(flaky_handler, path=addr)
                pool_bridge = state_bridge.BotStateBridge("bot-pool", pool_sock, pool_size=2, query_timeout=1.5)
                try:
                    results = await asyncio.wait_for(
                        asyncio.gather(
                            *(pool_bridge.query("ping", timeout=1.5) for _ in range(6)),
                            return_exceptions=True,
                        ),
                        timeout=3.0,
                    )
                    succeeded = [r for r in results if isinstance(r, dict)]
                    self.assertGreaterEqual(len(succeeded), 4)
                finally:
                    await pool_bridge.stop()
                    flaky_srv.close()

                # 3. busy on changes.watch after hello=ok escalates backoff instead of resetting to 50ms.
                busy_sock = base / "busy.sock"
                connect_times: list[float] = []

                async def busy_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
                    import time as _t

                    connect_times.append(_t.monotonic())
                    try:
                        while True:
                            raw_head = await reader.readexactly(wire.HEADER.size)
                            (size,) = wire.HEADER.unpack(raw_head)
                            req = json.loads((await reader.readexactly(size)).decode("utf-8"))
                            if req["op"] == "hello":
                                writer.write(
                                    wire.encode(
                                        {"id": req["id"], "ok": True, "result": {"proto": 3, "generation": "gb", "warm": True, "busy": False}}
                                    )
                                )
                            elif req["op"] == "changes.since":
                                writer.write(
                                    wire.encode(
                                        {"id": req["id"], "ok": True, "result": {"rows": [], "more": False, "generation": "gb", "min_changes_seq": 1, "latest_seq": 0}}
                                    )
                                )
                            else:
                                writer.write(
                                    wire.encode({"id": req["id"], "ok": False, "error": {"code": "busy", "message": "watchers full"}})
                                )
                            await writer.drain()
                    except (asyncio.IncompleteReadError, ConnectionError, OSError):
                        pass
                    finally:
                        with contextlib.suppress(OSError):
                            writer.close()

                with browser_client.short(busy_sock) as addr:
                    busy_srv = await asyncio.start_unix_server(busy_handler, path=addr)
                busy_bridge = state_bridge.BotStateBridge("bot-busy", busy_sock, backoff_min=0.04, backoff_max=0.4)
                try:
                    busy_bridge.start()
                    await asyncio.sleep(0.35)
                finally:
                    await busy_bridge.stop()
                    busy_srv.close()
                # With exponential backoff (0.04 + 0.08 + 0.16 = 0.28s), connects stay <= 5 (not 20/s storm).
                self.assertLessEqual(len(connect_times), 5)

        asyncio.run(scenario())

    def test_multibot_ws_hub_isolation_kick_closes_tcp_immediately_and_dynamic_manifest_sync(self):
        async def scenario() -> None:
            # 1. Per-bot independent cursors, replay buffers and strict bot:<id> AND isolation.
            hub = ws_hub.WsHub()
            hub.on_state_event(state_bridge.CursorReady("bot_a", "gen-A", head_seq=10, min_seq=1))
            hub.on_state_event(
                state_bridge.ChangeBatch(
                    "bot_a",
                    "gen-A",
                    rows=({"seq": 11, "entity_type": "topic", "entity_id": "T1", "op": "upsert", "revision": 1},),
                    head_seq=11,
                    min_seq=1,
                )
            )
            hub.on_state_event(state_bridge.CursorReady("bot_b", "gen-B", head_seq=1, min_seq=1))
            hub.on_state_event(
                state_bridge.ChangeBatch(
                    "bot_b",
                    "gen-B",
                    rows=({"seq": 2, "entity_type": "topic", "entity_id": "T1", "op": "upsert", "revision": 1},),
                    head_seq=2,
                    min_seq=1,
                )
            )
            self.assertEqual(hub.cursors_snapshot()["bot_a"]["head_seq"], 11)
            self.assertEqual(hub.cursors_snapshot()["bot_b"]["head_seq"], 2)
            self.assertEqual(len(hub._replay), 2)

            # A session scoped to bot:bot_a + topic:T1 must NOT receive bot_b's topic:T1 events.
            fake_reader = asyncio.StreamReader()

            class _StubWriter:
                transport = None

                def write(self, _data: bytes) -> None:
                    pass

                async def drain(self) -> None:
                    pass

                def close(self) -> None:
                    pass

            sess = ws_hub.WsSession(hub, "dev1", fake_reader, _StubWriter())  # type: ignore[arg-type]
            sess.subscriptions = {"bot:bot_a", "topic:T1"}
            self.assertTrue(sess.wants_delta("bot_a", {"entity": "topic", "id": "T1"}))
            self.assertFalse(sess.wants_delta("bot_b", {"entity": "topic", "id": "T1"}))
            self.assertFalse(sess.wants_bot("bot_b"))
            self.assertTrue(sess.wants_turn_event("T1", "j1", bot_id="bot_a"))
            self.assertFalse(sess.wants_turn_event("T1", "j1", bot_id="bot_b"))

            # Control frame queue is bounded and evicts PING flooders with 4008.
            tiny_hub = ws_hub.WsHub(max_outbound_frames=2, max_outbound_bytes=1024)
            flood_sess = ws_hub.WsSession(tiny_hub, "dev-flood", fake_reader, _StubWriter())  # type: ignore[arg-type]
            for _ in range(ws_hub.CONTROL_QUEUE_MAX_FRAMES + 10):
                flood_sess.enqueue_control(ws_proto.encode(ws_proto.PONG, b"x" * 16))
            self.assertTrue(flood_sess.closed.is_set())

            # 2. Live WsSession: kick_device(4009) closes TCP and removes session even if peer refuses FIN and pings!
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                srv = hub_server.HubServer(
                    data_home=base / "data",
                    cfg=hub_config.HubConfig(host="127.0.0.1", port=0),
                    ctrl_sock_path=base / "ctrl.sock",
                    tunnel_sock_path=base / "tunnel.sock",
                )
                await srv.start()
                try:
                    origin = f"http://127.0.0.1:{srv.bound_port}"
                    dev, token = srv.store.create_device(label="KickedTab")
                    cookie = f"{protocol.SESSION_COOKIE}={token}"
                    st, r_k, w_k = await _open_hub_ws(srv.bound_port, protocol.WS_PATH, origin=origin, cookie=cookie)
                    self.assertEqual(st, 101)
                    self.assertEqual(len(srv.ws_hub.sessions), 1)
                    srv.ws_hub.kick_device(dev["device_id"])
                    op, body = await asyncio.wait_for(ws_proto.read_message(r_k, require_masked=False), 2.0)
                    self.assertEqual(op, ws_proto.CLOSE)
                    self.assertEqual(ws_proto.decode_close(body)[0], protocol.WS_CLOSE_REPLACED)
                    # Even without client sending FIN (and while trying to send PING), server session is already gone!
                    with contextlib.suppress(OSError):
                        w_k.write(ws_proto.encode(ws_proto.PING, b"keepalive", masked=True))
                        await w_k.drain()
                    for _ in range(30):
                        if not srv.ws_hub.sessions:
                            break
                        await asyncio.sleep(0.02)
                    self.assertEqual(len(srv.ws_hub.sessions), 0)
                    w_k.close()

                    # HTTP/1.0 WS upgrade and non-16B Sec-WebSocket-Key are rejected before 101.
                    r_bad, w_bad = await asyncio.open_connection("127.0.0.1", srv.bound_port)
                    w_bad.write(
                        (
                            f"GET {protocol.WS_PATH} HTTP/1.1\r\nHost: 127.0.0.1:{srv.bound_port}\r\n"
                            f"Origin: {origin}\r\nCookie: {cookie}\r\nUpgrade: websocket\r\n"
                            "Connection: keep-alive\r\nConnection: Upgrade\r\n"
                            "Sec-WebSocket-Key: shortkey\r\nSec-WebSocket-Version: 13\r\n\r\n"
                        ).encode("ascii")
                    )
                    await w_bad.drain()
                    head_bad = await asyncio.wait_for(r_bad.readuntil(b"\r\n\r\n"), 3.0)
                    w_bad.close()
                    self.assertIn(b"400 Bad Request", head_bad)

                    # 3. Dynamic manifest sync mounts added bots, unmounts stopped bots and respects manifest lock root.
                    data_home = base / "dyn-data"
                    svc_dir = data_home / "bridge-services" / "services"
                    svc_dir.mkdir(parents=True)
                    bot1_dir = data_home / "bot1"
                    bot1_dir.mkdir()
                    short_root = "/dev/shm" if Path("/dev/shm").is_dir() else None
                    with tempfile.TemporaryDirectory(prefix="cl-", dir=short_root) as lock_override:
                        m1 = {
                            "id": "bot1",
                            "desired_state": "running",
                            "state_dir": str(bot1_dir),
                            "environment": {"COVEY_DATA_HOME": str(data_home), "COVEY_LOCK_ROOT": lock_override},
                        }
                        (svc_dir / "bot1.json").write_text(json.dumps(m1), encoding="utf-8")
                        reg = state_bridge.StateBridgeRegistry(data_home)
                        reg.add_listener(hub.on_state_event)
                        reg.add_unmount_listener(hub.remove_bot)
                        try:
                            mounted = await reg.sync_manifests()
                            self.assertEqual(mounted, ["bot1"])
                            b1 = reg.get("bot1")
                            assert b1 is not None
                            self.assertTrue(str(b1.socket_path).startswith(str(Path(lock_override).resolve())))
                            self.assertEqual(b1.state_dir, bot1_dir)  # Where its task runners take a stop (page_inbox.py).
                            # Named another way, the page socket the same: its new task runners go by the new name.
                            (data_home / "moved").symlink_to(bot1_dir)
                            (svc_dir / "bot1.json").write_text(json.dumps({**m1, "state_dir": str(data_home / "moved")}), encoding="utf-8")
                            await reg.sync_manifests()
                            renamed = reg.get("bot1")
                            self.assertEqual((renamed.state_dir, renamed.socket_path), (data_home / "moved", b1.socket_path))
                            await reg.sync_manifests()
                            self.assertIs(reg.get("bot1"), renamed)  # Nothing changed: left as it is.
                            hub.set_cursor("gen-b1", head_seq=3, min_seq=1, bot_id="bot1")
                            self.assertIn("bot1", hub.cursors_snapshot())
                            # Stop bot1 -> sync_manifests unmounts it and clears WsHub cursor automatically.
                            m1["desired_state"] = "stopped"
                            (svc_dir / "bot1.json").write_text(json.dumps(m1), encoding="utf-8")
                            mounted_after = await reg.sync_manifests()
                            self.assertEqual(mounted_after, [])
                            self.assertIsNone(reg.get("bot1"))
                            self.assertNotIn("bot1", hub.cursors_snapshot())
                        finally:
                            await reg.stop_all()

                    # 4. R2-P0-1 cross-thread ws_hub.kick_device wakes idle event loop immediately (<0.25s).
                    import threading as _threading
                    import time as _time

                    sess_xt = ws_hub.WsSession(hub, "dev_xt", fake_reader, _StubWriter())  # type: ignore[arg-type]
                    hub.sessions.add(sess_xt)
                    try:
                        def _bg_kick() -> None:
                            _time.sleep(0.05)
                            hub.kick_device("dev_xt", protocol.WS_CLOSE_REPLACED, "revoked")

                        t_start = _time.monotonic()
                        th = _threading.Thread(target=_bg_kick, daemon=True)
                        th.start()
                        await asyncio.wait_for(sess_xt._notify.wait(), timeout=0.6)
                        elapsed = _time.monotonic() - t_start
                        th.join(timeout=1.0)
                        self.assertLess(elapsed, 0.35)
                        self.assertTrue(sess_xt.closed.is_set())
                    finally:
                        hub.sessions.discard(sess_xt)

                    # 5. P2-3: ChangeBatch cross-generation resets head_seq, empty subscriptions return False for wants_bot,
                    # and rejected single-bot hello leaves hello_received=False.
                    hub.set_cursor("gen-1", head_seq=500, min_seq=1, bot_id="bot_g")
                    hub.on_state_event(
                        state_bridge.ChangeBatch(
                            "bot_g",
                            "gen-2",
                            rows=({"seq": 1, "entity_type": "topic", "entity_id": "T9", "op": "upsert", "revision": 1},),
                            head_seq=1,
                            min_seq=1,
                        )
                    )
                    self.assertEqual(hub.cursors_snapshot()["bot_g"]["head_seq"], 1)

                    sess_empty = ws_hub.WsSession(hub, "dev_e", fake_reader, _StubWriter())  # type: ignore[arg-type]
                    sess_empty.subscriptions = set()
                    self.assertFalse(sess_empty.wants_bot("bot_g"))

                    sess_rej = ws_hub.WsSession(hub, "dev_rej", fake_reader, _StubWriter())  # type: ignore[arg-type]
                    sess_rej._handle_client_frame({"t": "hello", "bot_id": "bot_g", "generation": "stale-gen", "after_seq": 0})
                    self.assertFalse(sess_rej.hello_received)
                finally:
                    await srv.stop(drain_timeout=0.3)

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
