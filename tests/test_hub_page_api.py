"""End-to-end and unit tests for Covey 2.0 package-3 direct Hub APIs, WS cursor and localhost pairing.

Covers real-subprocess ``covey-state`` (page DB) + ``covey-hub`` integration: offline 20-op intake and
persistent monotonic ``n`` across hub restart, concurrent idempotency and A5.2/A6#5 validation matrix,
non-contiguous seq replay and empty-replay restart cursor checks, singular entity/step/bridge WS push,
``GET /api/v1/topics/by-number/<n>``, non-blocking startup ``code_hash()`` and ``localhost`` pair URLs.
"""
from __future__ import annotations

import ast
import asyncio
import contextlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from covey.core import browser_client, butler_tracks, desk_state
from covey.hub import (
    config as hub_config,
    http_proto,
    page_inbox,
    protocol,
    read_views,
    server as hub_server,
    state_bridge,
    version as hub_version,
    ws_hub,
    ws_proto,
)
from covey.service import hub_host
from covey.state import client as state_client, place
from support.checkout import local_checkout


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _sent(frame: bytes) -> dict:
    """The JSON of one TEXT frame as the hub encodes it for a page (unmasked)."""
    head = {126: 4, 127: 10}.get(frame[1] & 0x7F, 2)
    return json.loads(frame[head:])


class _CapSession:
    """A page's hub session that keeps the frames it was sent, decoded."""

    def __init__(self, bot_id: str = "bot_a", hello_received: bool = True) -> None:
        self.hello_received = hello_received
        self._bot_id = bot_id
        self.frames: list[dict] = []

    def wants_bot(self, bot_id: str) -> bool:
        return bot_id == self._bot_id

    def wants_delta(self, bot_id: str, _frame: dict) -> bool:
        return bot_id == self._bot_id

    def enqueue_json(self, payload: dict) -> bool:
        self.frames.append(payload)
        return True

    def enqueue_encoded(self, frame: bytes) -> bool:
        return self.enqueue_json(_sent(frame))


def _short_lock_root(base: Path) -> Path:
    parent = Path("/dev/shm") if Path("/dev/shm").is_dir() else Path("/tmp")
    path = Path(tempfile.mkdtemp(prefix="ch3-", dir=str(parent)))
    os.chmod(path, 0o700)
    return path


def _wait_for_path(path: Path, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return
        time.sleep(0.03)
    raise AssertionError(f"timed out waiting for {path}")


def _wait_for_hub_ready(data_home: Path, lock_root: Path, port: int, timeout: float = 10.0) -> dict:
    deadline = time.monotonic() + timeout
    last_err: Exception | None = None
    while time.monotonic() < deadline:
        try:
            ans = hub_host.ping(data_home, lock_root=lock_root, timeout=0.5)
            if ans.get("ok") and int(ans.get("port") or 0) == port:
                return ans
        except Exception as exc:  # noqa: BLE001 - retry until hub finishes bind
            last_err = exc
        time.sleep(0.04)
    raise AssertionError(f"hub did not become ready on port {port}: {last_err}")


def _stop_proc(proc: subprocess.Popen | None) -> None:
    if proc is None:
        return
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5.0)
    for stream in (proc.stdout, proc.stderr):
        if stream is not None:
            with contextlib.suppress(OSError):
                stream.close()


async def _http_call(
    port: int,
    method: str,
    target: str,
    *,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = 5.0,
) -> tuple[int, dict[str, str], bytes]:
    reader, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), timeout)
    try:
        hdrs = dict(headers or {})
        raw_body = body or b""
        lines = [f"{method} {target} HTTP/1.1", f"Host: localhost:{port}", "Connection: close"]
        if body is not None:
            lines.append(f"Content-Length: {len(raw_body)}")
        for k, v in hdrs.items():
            lines.append(f"{k}: {v}")
        lines.extend(["", ""])
        writer.write("\r\n".join(lines).encode("latin-1") + raw_body)
        await asyncio.wait_for(writer.drain(), timeout)
        raw_resp = await asyncio.wait_for(reader.read(), timeout)
    finally:
        writer.close()
        with contextlib.suppress(OSError):
            await writer.wait_closed()
    head, _, resp_body = raw_resp.partition(b"\r\n\r\n")
    head_lines = head.decode("latin-1").split("\r\n")
    status = int(head_lines[0].split(" ", 2)[1])
    resp_headers: dict[str, str] = {}
    for line in head_lines[1:]:
        name, sep, val = line.partition(":")
        if sep:
            resp_headers[name.strip().lower()] = val.strip()
    return status, resp_headers, resp_body


async def _open_ws(
    port: int,
    origin: str,
    cookie: str,
) -> tuple[int, asyncio.StreamReader, asyncio.StreamWriter]:
    reader, writer = await asyncio.open_connection("127.0.0.1", port, limit=ws_proto.MESSAGE_MAX)
    key = ws_proto.make_client_key()
    lines = [
        f"GET {protocol.WS_PATH} HTTP/1.1",
        f"Host: localhost:{port}",
        f"Origin: {origin}",
        "Upgrade: websocket",
        "Connection: Upgrade",
        f"Sec-WebSocket-Key: {key}",
        "Sec-WebSocket-Version: 13",
        f"Cookie: {cookie}",
        "",
        "",
    ]
    writer.write("\r\n".join(lines).encode("latin-1"))
    await writer.drain()
    raw_head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5.0)
    status = int(raw_head.split(b"\r\n", 1)[0].decode("latin-1").split(" ")[1])
    return status, reader, writer


async def _ws_send(writer: asyncio.StreamWriter, obj: dict) -> None:
    payload = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    await ws_proto.write_frame(writer, ws_proto.encode(ws_proto.TEXT, payload, masked=True))


async def _ws_recv(reader: asyncio.StreamReader, timeout: float = 5.0) -> dict:
    opcode, body = await asyncio.wait_for(ws_proto.read_message(reader, require_masked=False), timeout)
    assert opcode == ws_proto.TEXT, f"expected TEXT frame, got opcode {opcode}"
    return json.loads(body.decode("utf-8"))


class _RealStack:
    """Manage a real ``covey_state.py`` page DB subprocess + real ``covey_hub.py`` subprocess."""

    def __init__(self, root: Path):
        self.root = root
        self.data_home = root / "data"
        self.bot_dir = self.data_home / "bot-main"
        self.bot_dir.mkdir(parents=True)
        self.lock_root = _short_lock_root(root)
        self.page_dir = place.page_state_dir(self.bot_dir)
        self.page_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.page_sock = place.page_socket_path(self.bot_dir, str(self.lock_root))
        self.bot_id = place.service_key(self.bot_dir)
        self.port = _free_port()
        self.origin = f"http://localhost:{self.port}"

        svc_dir = self.data_home / "bridge-services" / "services"
        svc_dir.mkdir(parents=True, exist_ok=True)
        manifest = {
            "schema_version": 1,
            "id": self.bot_id,
            "desired_state": "running",
            "state_dir": str(self.bot_dir),
            "command": [sys.executable, "-B", str(local_checkout() / "bin" / "covey_bridge.py")],
            "environment": {
                "COVEY_DATA_HOME": str(self.data_home),
                "COVEY_LOCK_ROOT": str(self.lock_root),
            },
        }
        (svc_dir / f"{self.bot_id}.json").write_text(json.dumps(manifest), encoding="utf-8")

        self.state_proc: subprocess.Popen | None = None
        self.hub_proc: subprocess.Popen | None = None
        self.client: state_client.Client | None = None
        self.cookie: str = ""

    def _child_env(self) -> dict[str, str]:
        env = dict(os.environ)
        env.pop("COVEY_WEB_SELFHOST_DIR", None)
        env.pop("LARK_BRIDGE_WEB_SELFHOST_DIR", None)
        env.update(
            PYTHONPATH=str(local_checkout()),
            PYTHONDONTWRITEBYTECODE="1",
            COVEY_DATA_HOME=str(self.data_home),
            COVEY_LOCK_ROOT=str(self.lock_root),
            COVEY_HUB_PORT=str(self.port),
            COVEY_EXTENSIONS="",
        )
        return env

    def start_state(self) -> None:
        self.state_proc = subprocess.Popen(
            [
                sys.executable,
                "-B",
                str(local_checkout() / "bin" / "covey_state.py"),
                "serve",
                "--state-dir",
                str(self.page_dir),
                "--lock-root",
                str(self.lock_root),
            ],
            env=self._child_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        _wait_for_path(self.page_sock, timeout=10.0)
        self.client = state_client.Client(self.page_sock, role="test")
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            try:
                st = self.client.call("status", {})
                if st.get("warm"):
                    return
            except Exception:  # noqa: BLE001 - retry until state service warms
                pass
            time.sleep(0.03)
        raise AssertionError("page state service failed to warm")

    def start_hub(self) -> None:
        self.hub_proc = subprocess.Popen(
            [
                sys.executable,
                "-B",
                str(local_checkout() / "bin" / "covey_hub.py"),
                "serve",
                str(self.data_home),
                str(self.lock_root),
            ],
            env=self._child_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        _wait_for_hub_ready(self.data_home, self.lock_root, self.port, timeout=10.0)

    def restart_hub(self) -> None:
        if self.hub_proc is not None and self.hub_proc.poll() is None:
            with contextlib.suppress(hub_host.Unreachable):
                hub_host.request_drain(self.data_home, lock_root=self.lock_root, drain_timeout=1.5, reason="test-restart")
            try:
                self.hub_proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                _stop_proc(self.hub_proc)
            else:
                _stop_proc(self.hub_proc)
            self.hub_proc = None
        self.start_hub()

    def ensure_cookie(self) -> str:
        if self.cookie:
            return self.cookie
        store = hub_server.auth_store.AuthStore(self.data_home)
        _, token = store.create_device(label="E2EBrowser")
        self.cookie = f"{protocol.SESSION_COOKIE}={token}"
        return self.cookie

    def stop_all(self) -> None:
        if self.client is not None:
            with contextlib.suppress(Exception):
                self.client.close()
            self.client = None
        if self.hub_proc is not None and self.hub_proc.poll() is None:
            with contextlib.suppress(hub_host.Unreachable):
                hub_host.request_drain(self.data_home, lock_root=self.lock_root, drain_timeout=1.0, reason="teardown")
        _stop_proc(self.hub_proc)
        self.hub_proc = None
        _stop_proc(self.state_proc)
        self.state_proc = None
        with contextlib.suppress(OSError):
            import shutil

            shutil.rmtree(self.lock_root, ignore_errors=True)
            shutil.rmtree(self.page_dir, ignore_errors=True)


def _seed_page_data(client: state_client.Client, now: float) -> None:
    """Seed realistic topics, turns, checkpoints, turn_steps, questions and bridge heartbeat."""
    client.call(
        "table.upsert",
        {
            "table": "kv_settings",
            "row": {
                "namespace": "page",
                "key": "bridge",
                "value_json": json.dumps(
                    {
                        "ts": now,
                        "version": "abc12345",
                        "copy_ok_at": now,
                        "reconcile_ok_at": now - 10.0,
                        "reconcile_ms": 14.2,
                        "reconcile_degraded": False,
                    }
                ),
                "schema_version": 1,
                "updated_at": now,
            },
        },
    )
    client.call(
        "table.upsert",
        {
            "table": "topics",
            "row": {
                "topic_id": "topic_main_1",
                "topic_number": 3280,
                "title": "直连服务验证话题",
                "extra_json": json.dumps(
                    {
                        "feishu": "https://example.invalid/feishu/3280",
                        "old_page": "https://example.invalid/old/3280",
                    }
                ),
                "updated_at": now - 2.0,
            },
        },
    )
    client.call(
        "table.upsert",
        {
            "table": "topics",
            "row": {
                "topic_id": "topic_old_2",
                "topic_number": 3180,
                "title": "历史对照话题",
                "extra_json": json.dumps({"links": {"feishu": "https://example.invalid/feishu/3180"}}),
                "updated_at": now - 100.0,
            },
        },
    )
    for jid, jkey, status, exec_status, merged, never_started, updated in (
        (101, "web-op_done_0001", "done", "done", 0, False, now - 30.0),
        (102, "web-op_supp_0002", "cancelled", "", 103, False, now - 20.0),
        (103, "web-op_run_00003", "running", "", 0, False, now - 5.0),
        (104, "web-op_wdr_00004", "cancelled", "", 0, True, now - 4.0),
        (105, "web-op_unk_00005", "custom_mystery_state", "", 0, False, now - 60.0),
    ):
        client.call(
            "table.upsert",
            {
                "table": "turns",
                "row": {
                    "job_key": jkey,
                    "job_id": jid,
                    "topic_id": "topic_main_1" if jid <= 104 else "topic_old_2",
                    "track": 0,
                    "status": status,
                    "execution_status": exec_status,
                    "model": "opus",
                    "merged_into_job_id": merged,
                    "tool_step_count": 3,
                    "final_text": f"reply for {jkey}" if status == "done" else "",
                    "payload_json": json.dumps(
                        {
                            "src": 1,
                            "user_text": f"prompt for {jkey}",
                            "status_message": "doing work" if status == "running" else None,
                            "failure_reason": None,
                            "never_started": never_started,
                            "started_at": updated - 10.0,
                            "finished_at": updated if status == "done" else None,
                        }
                    ),
                    "created_at": updated - 12.0,
                    "updated_at": updated,
                },
            },
        )
    client.call(
        "table.upsert",
        {
            "table": "checkpoints",
            "row": {
                "job_key": "web-op_run_00003",
                "topic_id": "topic_main_1",
                "phase": "正在核对读接口",
                "next_step": "跑端到端用例",
                "requires_user": 0,
                "payload_json": json.dumps({"plan": [{"title": "建库", "status": "done"}, {"title": "联调", "status": "doing"}]}),
                "updated_at": now - 3.0,
            },
        },
    )
    for seq in (1, 2, 3):
        client.call(
            "table.upsert",
            {
                "table": "turn_steps",
                "row": {
                    "job_key": "web-op_run_00003",
                    "step_seq": seq,
                    "kind": "tool",
                    "status": "done" if seq < 3 else "running",
                    "stopped": 0,
                    "payload_json": json.dumps({"title": f"step-{seq}", "detail": f"cmd {seq}", "started_at": now - 10 + seq}),
                    "ts": now - 10 + seq,
                },
            },
        )
    client.call(
        "table.upsert",
        {
            "table": "questions",
            "row": {
                "token": "qtoken_open_0001",
                "topic_id": "topic_main_1",
                "job_id": 103,
                "job_key": "web-op_run_00003",
                "status": "pending",
                "origin": "project_ask",
                "payload_json": json.dumps(
                    {
                        "src": 2,
                        "page_status": "open",
                        "title": "端口怎么选",
                        "summary": "请确认",
                        "project_id": "proj_1",
                        "origin": "project_ask",
                        "triage_state": "",
                        "source_topics": [3180],
                        "questions": [
                            {
                                "id": "port",
                                "header": "端口",
                                "question": "端口用哪个？",
                                "context": "",
                                "multiple": False,
                                "must_owner": False,
                                "options": [{"label": "18650（推荐）", "description": "", "recommended": True}],
                            }
                        ],
                        "delegatable": True,
                        "aside_offered": True,
                        "restorable": False,
                    }
                ),
                "created_at": now - 8.0,
                "updated_at": now - 8.0,
            },
        },
    )
    client.call(
        "table.upsert",
        {
            "table": "questions",
            "row": {
                "token": "qtoken_held_0002",
                "topic_id": "topic_main_1",
                "job_id": 103,
                "job_key": "web-op_run_00003",
                "status": "pending",
                "payload_json": json.dumps({"src": 1, "page_status": "held", "title": "负责人先看"}),
                "created_at": now - 7.0,
                "updated_at": now - 7.0,
            },
        },
    )


class HubPageApiE2ETest(unittest.TestCase):
    def test_e2e_1_offline_20_ops_and_persistent_n_across_hub_restart(self):
        async def scenario() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                stack = _RealStack(Path(tmp))
                try:
                    stack.start_state()
                    cookie = stack.ensure_cookie()
                    stack.start_hub()

                    # Bridge is offline (no page.bridge row at all); bootstrap reports online=False and omits auth_caps.
                    st_b, _, body_b = await _http_call(
                        stack.port,
                        "GET",
                        protocol.BOOTSTRAP_PATH,
                        headers={"Cookie": cookie},
                    )
                    self.assertEqual(st_b, 200)
                    boot = json.loads(body_b.decode("utf-8"))
                    self.assertEqual(boot["bot_id"], stack.bot_id)
                    self.assertFalse(boot["bridge"]["online"])
                    self.assertNotIn("auth_caps", boot)

                    ops_batch = [
                        ("say", {"text": "第一条发话", "delivery": "steer", "seen_status": "running"}),
                        ("say", {"text": "第二条排队发话", "delivery": "queue"}),
                        ("stop", {"target_job_id": "90123", "seen_status": "running"}),
                        ("stop", {"job_id": "90124", "seen_status": "queued"}),
                        ("recover", {"job_id": "90125", "action": "retry", "seen_status": "failed"}),
                        (
                            "answer",
                            {
                                "token": "qtok_000001",
                                "answers": {"port": "18650（推荐）", "extra": ["任务页", "问题卡"], "note_q": {"skip": True}},
                                "note": "按这个执行",
                                "from_project_inline": False,
                            },
                        ),
                        ("answer", {"token": "qtok_000002", "skip": True, "answers": {}, "note": "只补充说明"}),
                        ("answer", {"token": "qtok_000003", "delegate": True, "note": "你定"}),
                        ("answer", {"token": "qtok_000004", "aside": True}),
                        ("answer", {"token": "qtok_000005", "restore": True}),
                        ("answer", {"token": "qtok_000006", "hold_auto": True}),
                        ("answer", {"token": "qtok_000007", "stop_auto": True}),
                        ("answer", {"token": "qtok_000008", "override_auto": True}),
                    ]
                    while len(ops_batch) < 20:
                        idx = len(ops_batch) + 1
                        ops_batch.append(("say", {"text": f"补充离线操作 #{idx}"}))

                    seen_ns: list[int] = []
                    for idx, (kind, payload) in enumerate(ops_batch, start=1):
                        op_id = f"op_off_{idx:04d}_1234"
                        t0 = time.monotonic()
                        st, _, raw = await _http_call(
                            stack.port,
                            "POST",
                            protocol.OPS_PATH,
                            headers={
                                "Cookie": cookie,
                                "Origin": stack.origin,
                                protocol.CSRF_HEADER: protocol.CSRF_VALUE,
                                protocol.OP_ID_HEADER: op_id,
                                "Content-Type": "application/json",
                            },
                            body=json.dumps(
                                {"kind": kind, "target": {"topic_id": "topic_offline_1"}, "payload": payload}
                            ).encode("utf-8"),
                        )
                        elapsed = time.monotonic() - t0
                        self.assertEqual(st, 202, raw.decode("utf-8", errors="replace"))
                        self.assertLess(elapsed, 1.0)
                        doc = json.loads(raw.decode("utf-8"))
                        self.assertTrue(doc["ok"])
                        self.assertEqual(doc["op_id"], op_id)
                        self.assertFalse(doc["result"]["duplicate"])
                        self.assertEqual(doc["result"]["op"]["state"], "accepted")
                        self.assertGreater(doc["seq"], 0)
                        self.assertTrue(doc["generation"])
                        seen_ns.append(doc["result"]["op"]["n"])

                    self.assertEqual(seen_ns, list(range(1, 21)))

                    # Restart real Hub subprocess and verify monotonic n continues from 21.
                    stack.restart_hub()
                    after_ns: list[int] = []
                    for idx in range(21, 24):
                        op_id = f"op_rst_{idx:04d}_5678"
                        st, _, raw = await _http_call(
                            stack.port,
                            "POST",
                            protocol.OPS_PATH,
                            headers={
                                "Cookie": cookie,
                                "Origin": stack.origin,
                                protocol.CSRF_HEADER: protocol.CSRF_VALUE,
                                protocol.OP_ID_HEADER: op_id,
                                "Content-Type": "application/json",
                            },
                            body=json.dumps(
                                {"kind": "say", "target": {"topic_id": "topic_offline_1"}, "payload": {"text": f"after-{idx}"}}
                            ).encode("utf-8"),
                        )
                        self.assertEqual(st, 202, raw.decode("utf-8", errors="replace"))
                        doc = json.loads(raw.decode("utf-8"))
                        after_ns.append(doc["result"]["op"]["n"])
                    self.assertEqual(after_ns, [21, 22, 23])

                    # Bootstrap surfaces all 23 accepted page_ops in ascending n order.
                    st_b2, _, body_b2 = await _http_call(
                        stack.port,
                        "GET",
                        protocol.BOOTSTRAP_PATH,
                        headers={"Cookie": cookie},
                    )
                    self.assertEqual(st_b2, 200)
                    boot2 = json.loads(body_b2.decode("utf-8"))
                    self.assertEqual([op["n"] for op in boot2["page_ops"]], list(range(1, 24)))
                finally:
                    stack.stop_all()

        asyncio.run(scenario())

    def test_e2e_2_concurrent_idempotency_conflict_and_strict_validation_matrix(self):
        async def scenario() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                stack = _RealStack(Path(tmp))
                try:
                    stack.start_state()
                    cookie = stack.ensure_cookie()
                    stack.start_hub()

                    base_headers = {
                        "Cookie": cookie,
                        "Origin": stack.origin,
                        protocol.CSRF_HEADER: protocol.CSRF_VALUE,
                        "Content-Type": "application/json",
                    }
                    dup_op_id = "op_conc_same_001"
                    dup_body = json.dumps(
                        {"kind": "say", "target": {"topic_id": "t_idem"}, "payload": {"text": "same content"}}
                    ).encode("utf-8")

                    # 10 concurrent identical requests with same op_id -> exactly 1 row and identical n.
                    replies = await asyncio.gather(
                        *(
                            _http_call(
                                stack.port,
                                "POST",
                                protocol.OPS_PATH,
                                headers={**base_headers, protocol.OP_ID_HEADER: dup_op_id},
                                body=dup_body,
                            )
                            for _ in range(10)
                        )
                    )
                    statuses = [r[0] for r in replies]
                    parsed = [json.loads(r[2].decode("utf-8")) for r in replies]
                    self.assertEqual(statuses.count(202), 1)
                    self.assertEqual(statuses.count(200), 9)
                    ns = {doc["result"]["op"]["n"] for doc in parsed}
                    self.assertEqual(len(ns), 1)
                    assert stack.client is not None
                    wf_rows = stack.client.call("table.list", {"table": "workflows", "where": {"kind": "page_op"}})["rows"]
                    self.assertEqual(len(wf_rows), 1)

                    # Same op_id with different payload -> 409 op_id_conflict.
                    st_conf, _, raw_conf = await _http_call(
                        stack.port,
                        "POST",
                        protocol.OPS_PATH,
                        headers={**base_headers, protocol.OP_ID_HEADER: dup_op_id},
                        body=json.dumps(
                            {"kind": "say", "target": {"topic_id": "t_idem"}, "payload": {"text": "mutated"}}
                        ).encode("utf-8"),
                    )
                    self.assertEqual(st_conf, 409)
                    self.assertEqual(json.loads(raw_conf)["code"], "op_id_conflict")

                    # Unauthenticated -> 401; bad Origin -> 403 origin_invalid; missing CSRF -> 403 csrf_invalid.
                    st_401, _, raw_401 = await _http_call(
                        stack.port,
                        "POST",
                        protocol.OPS_PATH,
                        headers={
                            "Origin": stack.origin,
                            protocol.CSRF_HEADER: protocol.CSRF_VALUE,
                            protocol.OP_ID_HEADER: "op_unauth_0001",
                            "Content-Type": "application/json",
                        },
                        body=dup_body,
                    )
                    self.assertEqual(st_401, 401)
                    self.assertEqual(json.loads(raw_401)["code"], "unauthorized")

                    st_orig, _, raw_orig = await _http_call(
                        stack.port,
                        "POST",
                        protocol.OPS_PATH,
                        headers={**base_headers, "Origin": "https://evil.example", protocol.OP_ID_HEADER: "op_bad_orig_01"},
                        body=dup_body,
                    )
                    self.assertEqual(st_orig, 403)
                    self.assertEqual(json.loads(raw_orig)["code"], "origin_invalid")

                    no_csrf = {k: v for k, v in base_headers.items() if k != protocol.CSRF_HEADER}
                    st_csrf, _, raw_csrf = await _http_call(
                        stack.port,
                        "POST",
                        protocol.OPS_PATH,
                        headers={**no_csrf, protocol.OP_ID_HEADER: "op_no_csrf_001"},
                        body=dup_body,
                    )
                    self.assertEqual(st_csrf, 403)
                    self.assertEqual(json.loads(raw_csrf)["code"], "csrf_invalid")

                    # Missing op_id -> 400 op_id_missing; invalid op_id -> 400 bad_request.
                    st_miss, _, raw_miss = await _http_call(
                        stack.port, "POST", protocol.OPS_PATH, headers=base_headers, body=dup_body
                    )
                    self.assertEqual(st_miss, 400)
                    self.assertEqual(json.loads(raw_miss)["code"], "op_id_missing")

                    for bad_id in ("short", "has:colon:1234", "bad space 123", "x" * 65):
                        st_id, _, raw_id = await _http_call(
                            stack.port,
                            "POST",
                            protocol.OPS_PATH,
                            headers={**base_headers, protocol.OP_ID_HEADER: bad_id},
                            body=dup_body,
                        )
                        self.assertEqual(st_id, 400, bad_id)
                        self.assertEqual(json.loads(raw_id)["code"], "bad_request")

                    # Exhaustive A5.2 & A6#5 negative payload matrix.
                    invalid_cases: list[tuple[str, dict, str]] = [
                        ("expect_rev", {"kind": "say", "target": {"topic_id": "t1"}, "expect_rev": 1, "payload": {"text": "hi"}}, "bad_request"),
                        ("unsupported_kind", {"kind": "launch", "target": {"topic_id": "t1"}, "payload": {"text": "hi"}}, "unsupported_op"),
                        ("extra_env_key", {"kind": "say", "target": {"topic_id": "t1"}, "payload": {"text": "hi"}, "extra": 1}, "bad_request"),
                        ("extra_target_key", {"kind": "say", "target": {"topic_id": "t1", "project_id": "p1"}, "payload": {"text": "hi"}}, "bad_request"),
                        ("say_blank", {"kind": "say", "target": {"topic_id": "t1"}, "payload": {"text": "   "}}, "bad_request"),
                        ("say_too_long", {"kind": "say", "target": {"topic_id": "t1"}, "payload": {"text": "a" * 20001}}, "bad_request"),
                        ("say_bad_delivery", {"kind": "say", "target": {"topic_id": "t1"}, "payload": {"text": "hi", "delivery": "now"}}, "bad_request"),
                        ("say_target_room", {"kind": "say", "target": {"topic_id": "t1"}, "payload": {"text": "hi", "target_room": "r"}}, "bad_request"),
                        ("say_files", {"kind": "say", "target": {"topic_id": "t1"}, "payload": {"text": "hi", "files": ["a"]}}, "bad_request"),
                        ("stop_missing_ids", {"kind": "stop", "target": {"topic_id": "t1"}, "payload": {}}, "bad_request"),
                        ("stop_both_ids", {"kind": "stop", "target": {"topic_id": "t1"}, "payload": {"target_job_id": "1", "job_id": "2"}}, "bad_request"),
                        ("stop_zero_id", {"kind": "stop", "target": {"topic_id": "t1"}, "payload": {"target_job_id": "0"}}, "bad_request"),
                        ("stop_int_id", {"kind": "stop", "target": {"topic_id": "t1"}, "payload": {"target_job_id": 12}}, "bad_request"),
                        ("stop_collab", {"kind": "stop", "target": {"topic_id": "t1"}, "payload": {"target_job_id": "1", "collab": True}}, "bad_request"),
                        ("recover_bad_action", {"kind": "recover", "target": {"topic_id": "t1"}, "payload": {"job_id": "1", "action": "resume"}}, "bad_request"),
                        ("answer_bad_token", {"kind": "answer", "target": {"topic_id": "t1"}, "payload": {"token": "bad", "aside": True}}, "bad_request"),
                        ("answer_files", {"kind": "answer", "target": {"topic_id": "t1"}, "payload": {"token": "tok_123456", "answers": {"a": "b"}, "files": ["f"]}}, "bad_request"),
                        ("answer_reuse_images", {"kind": "answer", "target": {"topic_id": "t1"}, "payload": {"token": "tok_123456", "answers": {"a": "b"}, "reuse_images": ["i"]}}, "bad_request"),
                        ("answer_ask_key", {"kind": "answer", "target": {"topic_id": "t1"}, "payload": {"token": "tok_123456", "answers": {"a": "b"}, "ask": True}}, "bad_request"),
                        ("answer_action_false", {"kind": "answer", "target": {"topic_id": "t1"}, "payload": {"token": "tok_123456", "aside": False}}, "bad_request"),
                        ("answer_two_actions", {"kind": "answer", "target": {"topic_id": "t1"}, "payload": {"token": "tok_123456", "delegate": True, "aside": True}}, "bad_request"),
                        ("answer_normal_empty", {"kind": "answer", "target": {"topic_id": "t1"}, "payload": {"token": "tok_123456", "answers": {}, "note": "  "}}, "bad_request"),
                        ("answer_bad_list", {"kind": "answer", "target": {"topic_id": "t1"}, "payload": {"token": "tok_123456", "answers": {"q": []}}}, "bad_request"),
                        ("answer_bad_skip_val", {"kind": "answer", "target": {"topic_id": "t1"}, "payload": {"token": "tok_123456", "answers": {"q": {"skip": False}}}}, "bad_request"),
                        ("answer_skip_blank_note", {"kind": "answer", "target": {"topic_id": "t1"}, "payload": {"token": "tok_123456", "skip": True, "note": "   "}}, "bad_request"),
                        ("answer_skip_nonempty_answers", {"kind": "answer", "target": {"topic_id": "t1"}, "payload": {"token": "tok_123456", "skip": True, "note": "ok", "answers": {"q": "a"}}}, "bad_request"),
                        ("answer_delegate_with_answers", {"kind": "answer", "target": {"topic_id": "t1"}, "payload": {"token": "tok_123456", "delegate": True, "answers": {"q": "a"}}}, "bad_request"),
                        ("answer_aside_with_note", {"kind": "answer", "target": {"topic_id": "t1"}, "payload": {"token": "tok_123456", "aside": True, "note": "x"}}, "bad_request"),
                        ("answer_hold_with_note", {"kind": "answer", "target": {"topic_id": "t1"}, "payload": {"token": "tok_123456", "hold_auto": True, "note": "x"}}, "bad_request"),
                        ("answer_stop_auto_with_answers", {"kind": "answer", "target": {"topic_id": "t1"}, "payload": {"token": "tok_123456", "stop_auto": True, "answers": {}}}, "bad_request"),
                    ]
                    for idx, (label, doc_in, want_code) in enumerate(invalid_cases):
                        st_v, _, raw_v = await _http_call(
                            stack.port,
                            "POST",
                            protocol.OPS_PATH,
                            headers={**base_headers, protocol.OP_ID_HEADER: f"op_bad_{idx:03d}_abcd"},
                            body=json.dumps(doc_in).encode("utf-8"),
                        )
                        self.assertEqual(st_v, 400, f"{label}: {raw_v.decode('utf-8', errors='replace')}")
                        err = json.loads(raw_v)
                        self.assertEqual(err["code"], want_code, label)
                        if label in ("answer_files", "answer_reuse_images"):
                            self.assertIn("旧页面", err["message"])

                    # Oversized > 2 MiB body -> 413 bad_request.
                    big_payload = json.dumps(
                        {"kind": "say", "target": {"topic_id": "t1"}, "payload": {"text": "x" * (page_inbox.MAX_OP_BODY_BYTES + 128)}}
                    ).encode("utf-8")
                    st_413, _, raw_413 = await _http_call(
                        stack.port,
                        "POST",
                        protocol.OPS_PATH,
                        headers={**base_headers, protocol.OP_ID_HEADER: "op_big_body_0001"},
                        body=big_payload,
                    )
                    self.assertEqual(st_413, 413)
                    self.assertEqual(json.loads(raw_413)["code"], "bad_request")
                finally:
                    stack.stop_all()

        asyncio.run(scenario())

    def test_e2e_3_ws_noncontiguous_replay_empty_replay_restart_and_singular_push(self):
        async def scenario() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                stack = _RealStack(Path(tmp))
                try:
                    stack.start_state()
                    assert stack.client is not None
                    now = time.time()
                    _seed_page_data(stack.client, now)
                    cookie = stack.ensure_cookie()
                    stack.start_hub()

                    # Fetch bootstrap first to get authoritative generation + head_seq (= meta.last_delta_seq).
                    st_b, _, body_b = await _http_call(
                        stack.port, "GET", protocol.BOOTSTRAP_PATH, headers={"Cookie": cookie}
                    )
                    self.assertEqual(st_b, 200)
                    boot = json.loads(body_b.decode("utf-8"))
                    gen = boot["generation"]
                    head0 = boot["head_seq"]
                    self.assertTrue(boot["bridge"]["online"])

                    # Connect WS client with bot:<bot_id> subscription -> hello_ok + immediate bridge frame.
                    st_ws, r1, w1 = await _open_ws(stack.port, stack.origin, cookie)
                    self.assertEqual(st_ws, 101)
                    await _ws_send(
                        w1,
                        {
                            "t": "hello",
                            "bot_id": stack.bot_id,
                            "generation": gen,
                            "after_seq": head0,
                            "client_rev": "v2-test",
                            "subscriptions": [f"bot:{stack.bot_id}"],
                        },
                    )
                    f_ok = await _ws_recv(r1)
                    self.assertEqual(f_ok["t"], "hello_ok")
                    self.assertEqual(f_ok["head_seq"], head0)
                    f_br = await _ws_recv(r1)
                    self.assertEqual(f_br["t"], "bridge")
                    self.assertTrue(f_br["online"])

                    # Live singular deltas: turn, checkpoint, topic, question, page_op + turn_step + quiet delete filter.
                    stack.client.call(
                        "table.upsert",
                        {
                            "table": "turns",
                            "row": {
                                "job_key": "web-op_live_0001",
                                "job_id": 201,
                                "topic_id": "topic_main_1",
                                "status": "running",
                                "final_text": "",
                                "payload_json": json.dumps({"src": 1, "user_text": "hello live", "started_at": now}),
                                "created_at": now,
                                "updated_at": now,
                            },
                        },
                    )
                    d_turn = await _ws_recv(r1)
                    self.assertEqual((d_turn["t"], d_turn["entity"], d_turn["id"]), ("delta", "turn", "web-op_live_0001"))
                    self.assertEqual(d_turn["patch"]["user_text"], "hello live")
                    self.assertEqual(d_turn["rev"], d_turn["patch"]["rev"])

                    stack.client.call(
                        "table.upsert",
                        {
                            "table": "checkpoints",
                            "row": {
                                "job_key": "web-op_live_0001",
                                "topic_id": "topic_main_1",
                                "phase": "推送检查点",
                                "next_step": "验证单数实体",
                                "payload_json": json.dumps({"plan": [{"title": "步1", "status": "doing"}]}),
                                "updated_at": now,
                            },
                        },
                    )
                    d_cp = await _ws_recv(r1)
                    self.assertEqual((d_cp["t"], d_cp["entity"], d_cp["id"]), ("delta", "checkpoint", "web-op_live_0001"))
                    self.assertEqual(d_cp["patch"]["phase"], "推送检查点")

                    stack.client.call(
                        "table.upsert",
                        {
                            "table": "turn_steps",
                            "row": {
                                "job_key": "web-op_live_0001",
                                "step_seq": 1,
                                "kind": "tool",
                                "status": "running",
                                "stopped": 0,
                                "payload_json": json.dumps({"title": "读文件", "detail": "hub/ws_hub.py"}),
                                "ts": now,
                            },
                        },
                    )
                    f_step = await _ws_recv(r1)
                    self.assertEqual(f_step["t"], "turn_step")
                    self.assertEqual(f_step["job_key"], "web-op_live_0001")
                    self.assertEqual(f_step["step_seq"], 1)

                    # Quiet delete must NOT produce any WS delta; followed by a real question delta to prove order.
                    stack.client.call(
                        "table.delete",
                        {"table": "checkpoints", "key": {"job_key": "web-op_live_0001"}, "quiet": True},
                    )
                    stack.client.call(
                        "table.upsert",
                        {
                            "table": "questions",
                            "row": {
                                "token": "qtoken_live_0003",
                                "topic_id": "topic_main_1",
                                "status": "pending",
                                "payload_json": json.dumps({"src": 1, "page_status": "open", "title": "实时题"}),
                                "created_at": now,
                                "updated_at": now,
                            },
                        },
                    )
                    d_q = await _ws_recv(r1)
                    self.assertEqual((d_q["t"], d_q["entity"], d_q["id"]), ("delta", "question", "qtoken_live_0003"))
                    d1_seq = d_q["seq"]
                    w1.close()
                    with contextlib.suppress(OSError):
                        await w1.wait_closed()

                    # Non-contiguous seq gap: 6 heartbeats + 10 steps + 1 new real delta D2.
                    for hb in range(6):
                        stack.client.call(
                            "table.upsert",
                            {
                                "table": "kv_settings",
                                "row": {
                                    "namespace": "page",
                                    "key": "bridge",
                                    "value_json": json.dumps(
                                        {"ts": time.time(), "version": "abc12345", "copy_ok_at": time.time(), "reconcile_degraded": False}
                                    ),
                                    "schema_version": 1,
                                    "updated_at": time.time() + hb * 0.01,
                                },
                            },
                        )
                    for step_n in range(2, 12):
                        stack.client.call(
                            "table.upsert",
                            {
                                "table": "turn_steps",
                                "row": {
                                    "job_key": "web-op_live_0001",
                                    "step_seq": step_n,
                                    "kind": "tool",
                                    "status": "done",
                                    "stopped": 0,
                                    "payload_json": json.dumps({"title": f"s-{step_n}"}),
                                    "ts": time.time(),
                                },
                            },
                        )
                    d2_res = stack.client.call(
                        "table.upsert",
                        {
                            "table": "topics",
                            "row": {
                                "topic_id": "topic_main_1",
                                "topic_number": 3280,
                                "title": "直连服务验证话题（已更新）",
                                "extra_json": "{}",
                                "updated_at": time.time(),
                            },
                        },
                    )
                    d2_seq = int(d2_res["seq"])
                    self.assertGreater(d2_seq, d1_seq + 15)

                    # Give Hub watcher a brief moment to ingest the batch, then reconnect at after_seq=d1_seq.
                    await asyncio.sleep(0.15)
                    st_ws2, r2, w2 = await _open_ws(stack.port, stack.origin, cookie)
                    self.assertEqual(st_ws2, 101)
                    await _ws_send(
                        w2,
                        {
                            "t": "hello",
                            "bot_id": stack.bot_id,
                            "generation": gen,
                            "after_seq": d1_seq,
                            "client_rev": "v2-test",
                            "subscriptions": [f"bot:{stack.bot_id}"],
                        },
                    )
                    ok2 = await _ws_recv(r2)
                    self.assertEqual(ok2["t"], "hello_ok")
                    self.assertEqual(ok2["head_seq"], d2_seq)
                    br2 = await _ws_recv(r2)
                    self.assertEqual(br2["t"], "bridge")
                    replayed = await _ws_recv(r2)
                    self.assertEqual((replayed["t"], replayed["entity"], replayed["seq"]), ("delta", "topic", d2_seq))
                    self.assertEqual(replayed["patch"]["title"], "直连服务验证话题（已更新）")
                    w2.close()
                    with contextlib.suppress(OSError):
                        await w2.wait_closed()

                    # Idle page after 6 more heartbeats + real Hub restart (empty replay) -> direct hello_ok!
                    for _ in range(6):
                        stack.client.call(
                            "table.upsert",
                            {
                                "table": "kv_settings",
                                "row": {
                                    "namespace": "page",
                                    "key": "bridge",
                                    "value_json": json.dumps(
                                        {"ts": time.time(), "version": "abc12345", "copy_ok_at": time.time(), "reconcile_degraded": False}
                                    ),
                                    "schema_version": 1,
                                    "updated_at": time.time(),
                                },
                            },
                        )
                    stack.restart_hub()
                    await asyncio.sleep(0.15)

                    st_ws3, r3, w3 = await _open_ws(stack.port, stack.origin, cookie)
                    self.assertEqual(st_ws3, 101)
                    await _ws_send(
                        w3,
                        {
                            "t": "hello",
                            "bot_id": stack.bot_id,
                            "generation": gen,
                            "after_seq": d2_seq,
                            "client_rev": "v2-test",
                            "subscriptions": [f"bot:{stack.bot_id}"],
                        },
                    )
                    ok3 = await _ws_recv(r3)
                    self.assertEqual(ok3["t"], "hello_ok")
                    self.assertEqual(ok3["head_seq"], d2_seq)
                    br3 = await _ws_recv(r3)
                    self.assertEqual(br3["t"], "bridge")
                    w3.close()
                    with contextlib.suppress(OSError):
                        await w3.wait_closed()

                    # New real delta D3 committed BEFORE Hub restart -> client at d2_seq receives cursor_expired!
                    d3_res = stack.client.call(
                        "table.upsert",
                        {
                            "table": "topics",
                            "row": {
                                "topic_id": "topic_main_1",
                                "topic_number": 3280,
                                "title": "重启前落库更新",
                                "extra_json": "{}",
                                "updated_at": time.time(),
                            },
                        },
                    )
                    d3_seq = int(d3_res["seq"])
                    stack.restart_hub()
                    await asyncio.sleep(0.15)

                    st_ws4, r4, w4 = await _open_ws(stack.port, stack.origin, cookie)
                    self.assertEqual(st_ws4, 101)
                    await _ws_send(
                        w4,
                        {
                            "t": "hello",
                            "bot_id": stack.bot_id,
                            "generation": gen,
                            "after_seq": d2_seq,
                            "client_rev": "v2-test",
                            "subscriptions": [f"bot:{stack.bot_id}"],
                        },
                    )
                    resync = await _ws_recv(r4)
                    self.assertEqual(resync["t"], "resync_required")
                    self.assertEqual(resync["reason"], "cursor_expired")
                    self.assertEqual(resync["head_seq"], d3_seq)
                    w4.close()
                    with contextlib.suppress(OSError):
                        await w4.wait_closed()

                    # Even if D4 lands after restart, stale client at d2_seq still gets cursor_expired (never skips D3),
                    # whereas a client at d3_seq receives hello_ok + replayed D4.
                    d4_res = stack.client.call(
                        "table.upsert",
                        {
                            "table": "topics",
                            "row": {
                                "topic_id": "topic_main_1",
                                "topic_number": 3280,
                                "title": "重启后新增更新",
                                "extra_json": "{}",
                                "updated_at": time.time(),
                            },
                        },
                    )
                    d4_seq = int(d4_res["seq"])
                    await asyncio.sleep(0.15)

                    st_ws5, r5, w5 = await _open_ws(stack.port, stack.origin, cookie)
                    self.assertEqual(st_ws5, 101)
                    await _ws_send(
                        w5,
                        {
                            "t": "hello",
                            "bot_id": stack.bot_id,
                            "generation": gen,
                            "after_seq": d2_seq,
                            "client_rev": "v2-test",
                            "subscriptions": [f"bot:{stack.bot_id}"],
                        },
                    )
                    resync5 = await _ws_recv(r5)
                    self.assertEqual(resync5["t"], "resync_required")
                    self.assertEqual(resync5["reason"], "cursor_expired")
                    w5.close()
                    with contextlib.suppress(OSError):
                        await w5.wait_closed()

                    st_ws6, r6, w6 = await _open_ws(stack.port, stack.origin, cookie)
                    self.assertEqual(st_ws6, 101)
                    await _ws_send(
                        w6,
                        {
                            "t": "hello",
                            "bot_id": stack.bot_id,
                            "generation": gen,
                            "after_seq": d3_seq,
                            "client_rev": "v2-test",
                            "subscriptions": [f"bot:{stack.bot_id}"],
                        },
                    )
                    ok6 = await _ws_recv(r6)
                    self.assertEqual(ok6["t"], "hello_ok")
                    _ = await _ws_recv(r6)  # bridge frame
                    rep6 = await _ws_recv(r6)
                    self.assertEqual((rep6["t"], rep6["seq"]), ("delta", d4_seq))
                    w6.close()
                    with contextlib.suppress(OSError):
                        await w6.wait_closed()
                finally:
                    stack.stop_all()

        asyncio.run(scenario())

    def test_e2e_4_read_views_by_number_and_localhost_pair_url(self):
        async def scenario() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                stack = _RealStack(Path(tmp))
                try:
                    stack.start_state()
                    assert stack.client is not None
                    now = time.time()
                    _seed_page_data(stack.client, now)
                    cookie = stack.ensure_cookie()
                    stack.start_hub()

                    hdrs = {"Cookie": cookie}

                    # 1) GET /api/v1/bootstrap: active_runs omits heavy body, held question excluded, A4 tone exact.
                    st_b, _, body_b = await _http_call(stack.port, "GET", protocol.BOOTSTRAP_PATH, headers=hdrs)
                    self.assertEqual(st_b, 200)
                    boot = json.loads(body_b)
                    self.assertNotIn("auth_caps", boot)
                    self.assertTrue(boot["bridge"]["online"])
                    for run in boot["active_runs"]:
                        self.assertNotIn("user_text", run)
                        self.assertNotIn("text", run)
                    unk_run = next(r for r in boot["active_runs"] if r["job_key"] == "web-op_unk_00005")
                    self.assertEqual(unk_run["status"], "custom_mystery_state")
                    q_tokens = [q["token"] for q in boot["pending_questions"]]
                    self.assertIn("qtoken_open_0001", q_tokens)
                    self.assertNotIn("qtoken_held_0002", q_tokens)
                    topic_by_id = {t["id"]: t for t in boot["desk_topics"]}
                    self.assertEqual(topic_by_id["topic_main_1"]["tone"], "waiting")
                    self.assertEqual(topic_by_id["topic_main_1"]["number"], 3280)
                    self.assertEqual(topic_by_id["topic_main_1"]["links"]["feishu"], "https://example.invalid/feishu/3280")

                    # 2) GET /api/v1/topics/by-number/<n> & /api/v1/topics/<id>.
                    st_n, _, body_n = await _http_call(
                        stack.port, "GET", f"{protocol.API_PREFIX}/topics/by-number/3280", headers=hdrs
                    )
                    self.assertEqual(st_n, 200)
                    t_num = json.loads(body_n)
                    self.assertEqual(t_num["id"], "topic_main_1")
                    self.assertEqual(t_num["number"], 3280)
                    self.assertEqual(t_num["tone"], "waiting")

                    st_n404, _, _ = await _http_call(
                        stack.port, "GET", f"{protocol.API_PREFIX}/topics/by-number/99999", headers=hdrs
                    )
                    self.assertEqual(st_n404, 404)
                    st_n400, _, _ = await _http_call(
                        stack.port, "GET", f"{protocol.API_PREFIX}/topics/by-number/0", headers=hdrs
                    )
                    self.assertEqual(st_n400, 400)

                    st_t, _, body_t = await _http_call(
                        stack.port, "GET", f"{protocol.API_PREFIX}/topics/topic_old_2", headers=hdrs
                    )
                    self.assertEqual(st_t, 200)
                    self.assertEqual(json.loads(body_t)["number"], 3180)

                    # 3) GET /api/v1/topics/<id>/turns with pagination, fold_work ignored, checkpoints & questions included.
                    st_tt, _, body_tt = await _http_call(
                        stack.port,
                        "GET",
                        f"{protocol.API_PREFIX}/topics/topic_main_1/turns?limit=2&fold_work=1",
                        headers=hdrs,
                    )
                    self.assertEqual(st_tt, 200)
                    tt = json.loads(body_tt)
                    self.assertTrue(tt["has_more"])
                    self.assertEqual([item["job_id"] for item in tt["items"]], [104, 103])
                    self.assertEqual(tt["items"][1]["user_text"], "prompt for web-op_run_00003")
                    self.assertEqual([cp["job_key"] for cp in tt["checkpoints"]], ["web-op_run_00003"])
                    self.assertEqual([q["token"] for q in tt["questions"]], ["qtoken_open_0001"])

                    st_tt2, _, body_tt2 = await _http_call(
                        stack.port,
                        "GET",
                        f"{protocol.API_PREFIX}/topics/topic_main_1/turns?limit=10&before_job_id=103",
                        headers=hdrs,
                    )
                    self.assertEqual(st_tt2, 200)
                    tt2 = json.loads(body_tt2)
                    self.assertFalse(tt2["has_more"])
                    self.assertEqual([item["job_id"] for item in tt2["items"]], [102, 101])
                    self.assertEqual(tt2["items"][1]["text"], "reply for web-op_done_0001")

                    # 4) GET /api/v1/turns/<job_key> + /steps?after_seq= + /questions/<token>.
                    st_turn, _, body_turn = await _http_call(
                        stack.port, "GET", f"{protocol.API_PREFIX}/turns/web-op_run_00003", headers=hdrs
                    )
                    self.assertEqual(st_turn, 200)
                    turn_doc = json.loads(body_turn)
                    self.assertEqual(turn_doc["op_id"], "op_run_00003")
                    self.assertEqual(turn_doc["checkpoint"]["phase"], "正在核对读接口")

                    st_steps, _, body_steps = await _http_call(
                        stack.port,
                        "GET",
                        f"{protocol.API_PREFIX}/turns/web-op_run_00003/steps?after_seq=1&limit=1",
                        headers=hdrs,
                    )
                    self.assertEqual(st_steps, 200)
                    steps_doc = json.loads(body_steps)
                    self.assertEqual(steps_doc["job_key"], "web-op_run_00003")
                    self.assertTrue(steps_doc["has_more"])
                    self.assertEqual([s["step_seq"] for s in steps_doc["items"]], [2])

                    st_q, _, body_q = await _http_call(
                        stack.port, "GET", f"{protocol.API_PREFIX}/questions/qtoken_open_0001", headers=hdrs
                    )
                    self.assertEqual(st_q, 200)
                    q_doc = json.loads(body_q)
                    self.assertEqual(q_doc["source_topics"], [3180])
                    self.assertTrue(q_doc["delegatable"])
                    self.assertEqual(q_doc["questions"][0]["options"][0]["recommended"], True)

                    # 5) Real CLI `bin/covey_hub.py pair` prints http://localhost:<port>/pair?token=...
                    pair_out = subprocess.check_output(
                        [
                            sys.executable,
                            "-B",
                            str(local_checkout() / "bin" / "covey_hub.py"),
                            "pair",
                            str(stack.data_home),
                            str(stack.lock_root),
                        ],
                        env=stack._child_env(),
                        text=True,
                        timeout=10.0,
                    )
                    pair_doc = json.loads(pair_out)
                    self.assertTrue(pair_doc["ok"])
                    self.assertTrue(pair_doc["url"].startswith(f"http://localhost:{stack.port}/pair?token="))
                finally:
                    stack.stop_all()

        asyncio.run(scenario())

    def test_unit_async_code_hash_startup_pair_url_multibot_sort_and_ambiguous_recovery(self):
        # 1) pair_url normalizes loopback hosts to localhost without overwriting custom non-loopback hosts.
        self.assertEqual(hub_config.DEFAULT_HOST, "127.0.0.1")
        self.assertEqual(hub_host.pair_url("127.0.0.1", 18650, "tok"), "http://localhost:18650/pair?token=tok")
        self.assertEqual(hub_host.pair_url("::1", 18650, "tok"), "http://localhost:18650/pair?token=tok")
        self.assertEqual(hub_host.pair_url("localhost", 18650, "tok"), "http://localhost:18650/pair?token=tok")
        self.assertEqual(hub_host.pair_url("hub.example.com", 18650, "tok"), "http://hub.example.com:18650/pair?token=tok")
        self.assertEqual(hub_host.pair_url("2001:db8::1", 18650, "tok"), "http://[2001:db8::1]:18650/pair?token=tok")

        # 2) Multi-bot default bot_id sorting matches lexicographical order in both StateBridgeRegistry and WsHub.
        reg = state_bridge.StateBridgeRegistry(Path("/tmp/unused-data"))
        reg.mount("bot_z", Path("/tmp/z.sock"), auto_start=False)
        reg.mount("bot_a", Path("/tmp/a.sock"), auto_start=False)
        self.assertEqual(reg.default_bot_id(), "bot_a")
        self.assertEqual(reg.resolve().bot_id, "bot_a")  # type: ignore[union-attr]

        hub = ws_hub.WsHub()
        hub.on_state_event(state_bridge.CursorReady("bot_z", "gen-z", head_seq=9, min_seq=1, last_delta_seq=9))
        hub.on_state_event(state_bridge.CursorReady("bot_a", "gen-a", head_seq=3, min_seq=1, last_delta_seq=3))
        self.assertEqual(hub.generation, "gen-a")
        self.assertEqual(hub.head_seq, 3)

        # 2b) Late-joining client seeing expired bridge heartbeat does not suppress offline broadcast to existing clients.
        now_t = 1_700_000_000.0
        cur_a = hub._cursor_for("bot_a")
        cur_a.bridge_enabled = True
        cur_a.bridge_doc = {"ts": now_t, "version": "v1", "copy_ok_at": now_t, "reconcile_degraded": False}
        _, cur_a.bridge_last_key = hub._bridge_frame(cur_a, now=now_t)
        sess_a, sess_b = _CapSession(), _CapSession()
        sent_a, sent_b = sess_a.frames, sess_b.frames
        hub.sessions.add(sess_a)  # type: ignore[arg-type]
        with mock.patch.object(time, "time", return_value=now_t + 35.0):
            hub.answer_hello(sess_b, "gen-a", 3, bot_id="bot_a")  # type: ignore[arg-type]
        self.assertTrue(any(f.get("t") == "bridge" and f.get("online") is False for f in sent_b))
        hub.check_bridge_liveness(now=now_t + 35.0)
        self.assertTrue(any(f.get("t") == "bridge" and f.get("online") is False for f in sent_a))

        # 2c) A healthy bridge still pushes each new heartbeat (the page calls it offline once ``at`` is 30s old),
        # and re-checking an unchanged heartbeat pushes nothing.
        sent_a.clear()
        for beat in (40.0, 50.0, 60.0):
            cur_a.bridge_doc = {"ts": now_t + beat, "version": "v1", "copy_ok_at": now_t + beat, "reconcile_degraded": False}
            hub._maybe_broadcast_bridge(cur_a, now=now_t + beat)
            hub.check_bridge_liveness(now=now_t + beat + 5.0)
        self.assertEqual([(f["online"], f["at"]) for f in sent_a], [(True, now_t + 40.0), (True, now_t + 50.0), (True, now_t + 60.0)])
        hub.sessions.discard(sess_a)  # type: ignore[arg-type]

        # 3) HubServer.start() binds sockets BEFORE slow code_hash() finishes on shared disk.
        async def async_checks() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                gate = threading.Event()
                started_hash = threading.Event()

                def slow_hash() -> str:
                    started_hash.set()
                    gate.wait(timeout=3.0)
                    return "deadbeef01234567"

                sock_dir = _short_lock_root(base)
                srv = hub_server.HubServer(
                    data_home=base / "data",
                    cfg=hub_config.HubConfig(host="127.0.0.1", port=0),
                    ctrl_sock_path=sock_dir / "ctrl.sock",
                    tunnel_sock_path=sock_dir / "tunnel.sock",
                )
                try:
                    with mock.patch.object(hub_version, "code_hash", side_effect=slow_hash):
                        t0 = time.monotonic()
                        await srv.start()
                        bind_elapsed = time.monotonic() - t0
                    self.assertLess(bind_elapsed, 0.3)
                    self.assertGreater(srv.bound_port, 0)
                    # /healthz responds immediately even while code_hash is still blocked.
                    st_hz, _, body_hz = await _http_call(srv.bound_port, "GET", "/healthz")
                    self.assertEqual(st_hz, 200)
                    self.assertEqual(json.loads(body_hz)["code_hash"], "")

                    gate.set()
                    for _ in range(50):
                        if srv._code_hash == "deadbeef01234567":
                            break
                        await asyncio.sleep(0.02)
                    self.assertEqual(srv._code_hash, "deadbeef01234567")
                    st_hz2, _, body_hz2 = await _http_call(srv.bound_port, "GET", "/healthz")
                    self.assertEqual(st_hz2, 200)
                    self.assertEqual(json.loads(body_hz2)["code_hash"], "deadbeef01234567")
                finally:
                    gate.set()
                    await srv.stop(drain_timeout=0.3)
                    shutil.rmtree(sock_dir, ignore_errors=True)

            # 4) Ambiguous unanswered page_op.put probes table.get before answering 200/409/503.
            router = page_inbox.PageInboxRouter()
            req_body = json.dumps({"kind": "say", "target": {"topic_id": "t1"}, "payload": {"text": "hi"}}).encode("utf-8")
            req = http_proto.HttpRequest(
                method="POST",
                target=protocol.OPS_PATH,
                path=protocol.OPS_PATH,
                query=(),
                version="HTTP/1.1",
                headers=(
                    ("host", "localhost:18650"),
                    ("content-type", "application/json"),
                    (protocol.OP_ID_HEADER.lower(), "op_ambig_0001"),
                ),
                body=req_body,
            )
            parsed = page_inbox.parse_page_op(req)

            class _FakeBridge:
                bot_id = "b1"
                generation = "gen-x"

                def __init__(self, get_result):
                    self._get_result = get_result

                async def query(self, op: str, args: dict | None = None, timeout: float | None = None) -> dict:
                    if op == "page_op.put":
                        raise asyncio.TimeoutError("silent drop")
                    if isinstance(self._get_result, Exception):
                        raise self._get_result
                    return self._get_result

            class _FakeReg:
                def __init__(self, bridge):
                    self._bridge = bridge

                def resolve(self, _bot_id: str = ""):
                    return self._bridge

            ctx_found = types.SimpleNamespace(state_bridges=_FakeReg(_FakeBridge({
                "found": True,
                "row": {
                    "kind": "page_op",
                    "wf_id": "op_ambig_0001",
                    "topic_id": "t1",
                    "state": "accepted",
                    "payload_json": json.dumps({"n": 7, "kind": "say", "req_hash": parsed.req_hash, "payload": {"text": "hi"}}),
                    "revision": 1,
                    "created_at": 100.0,
                    "updated_at": 100.0,
                },
            })))
            resp_ok = await router.handle(req, ctx_found)
            assert resp_ok is not None
            self.assertEqual(resp_ok.status, 200)
            self.assertEqual(json.loads(resp_ok.body)["result"]["op"]["n"], 7)

            ctx_miss = types.SimpleNamespace(state_bridges=_FakeReg(_FakeBridge({"found": False, "row": None})))
            with self.assertRaises(http_proto.HttpError) as unsaved:  # Answered as its status and code (HubServer).
                await router.handle(req, ctx_miss)
            self.assertEqual((unsaved.exception.status, unsaved.exception.code), (503, "hub_unavailable"))

            ctx_diff = types.SimpleNamespace(state_bridges=_FakeReg(_FakeBridge({
                "found": True,
                "row": {
                    "kind": "page_op",
                    "wf_id": "op_ambig_0001",
                    "topic_id": "t1",
                    "state": "accepted",
                    "payload_json": json.dumps({"n": 7, "kind": "say", "req_hash": "other-hash", "payload": {"text": "other"}}),
                    "revision": 1,
                    "created_at": 100.0,
                    "updated_at": 100.0,
                },
            })))
            with self.assertRaises(http_proto.HttpError) as other:
                await router.handle(req, ctx_diff)
            self.assertEqual((other.exception.status, other.exception.code), (409, "op_id_conflict"))

        asyncio.run(async_checks())

    def test_regression_1_hydration_failure_never_advances_cursor_retries_or_resyncs(self):
        async def scenario() -> None:
            # Part A: direct WsHub handle_state_event (matches review probe seq=101 timeout / seq=102 ok).
            class _MockReg:
                def __init__(self, handler) -> None:
                    self._handler = handler

                def get(self, bot_id: str):
                    return self if bot_id == "bot_a" else None

                async def query(self, op: str, args: dict | None = None, timeout: float | None = None) -> dict:
                    return await self._handler(op, args or {})

            def _change(seq: int, table: str, entity_id: str) -> state_bridge.ChangeBatch:
                return state_bridge.ChangeBatch(
                    bot_id="bot_a",
                    generation="g1",
                    min_seq=1,
                    head_seq=seq,
                    last_delta_seq=seq,
                    rows=({"seq": seq, "entity_type": table, "entity_id": entity_id, "op": "upsert", "revision": seq, "quiet": 0},),
                )

            def _turn_row(job_key: str, job_id: int) -> dict:
                return {
                    "job_key": job_key,
                    "job_id": job_id,
                    "topic_id": "topic-1",
                    "track": 0,
                    "status": "running",
                    "execution_status": "",
                    "revision": job_id,
                    "created_at": float(job_id),
                    "updated_at": float(job_id),
                    "payload_json": "{}",
                }

            hub = ws_hub.WsHub()
            hub.set_cursor("g1", 100, min_seq=1, bot_id="bot_a", last_delta_seq=100, evicted_max_seq=0)
            sess = _CapSession()
            hub.sessions.add(sess)  # type: ignore[arg-type]

            async def flaky_query(_op: str, args: dict) -> dict:
                if args.get("key", {}).get("job_key") == "job-101":
                    raise TimeoutError("constructed read timeout")
                return {"found": True, "row": _turn_row("job-102", 102)}

            hub.bind_bridges(_MockReg(flaky_query))  # type: ignore[arg-type]
            with self.assertRaises(state_bridge.ListenerRetryError):
                await hub.handle_state_event(_change(101, "turns", "job-101"))
            self.assertEqual(hub.head_seq, 100)
            self.assertEqual([f for f in sess.frames if f.get("t") == "delta"], [])

            # Feeding seq=102 while seq=101 remains blocked must invalidate replay and send resync_required,
            # never delivering seq=102 past the missing seq=101.
            await hub.handle_state_event(_change(102, "turns", "job-102"))
            self.assertEqual([f for f in sess.frames if f.get("t") == "delta"], [])
            self.assertTrue(any(f.get("t") == "resync_required" and f.get("reason") == "cursor_expired" for f in sess.frames))
            reconnect_100 = _CapSession()
            self.assertFalse(hub.answer_hello(reconnect_100, "g1", 100, bot_id="bot_a"))  # type: ignore[arg-type]
            self.assertEqual(reconnect_100.frames[0]["t"], "resync_required")
            reconnect_101 = _CapSession()
            self.assertFalse(hub.answer_hello(reconnect_101, "g1", 101, bot_id="bot_a"))  # type: ignore[arg-type]
            self.assertEqual(reconnect_101.frames[0]["t"], "resync_required")

            # Also verify cold uninitialized WsHub (no prior CursorReady, default generation != event generation).
            cold_hub = ws_hub.WsHub()
            cold_sess = _CapSession()
            cold_hub.sessions.add(cold_sess)  # type: ignore[arg-type]
            cold_hub.bind_bridges(_MockReg(flaky_query))  # type: ignore[arg-type]
            with self.assertRaises(state_bridge.ListenerRetryError):
                await cold_hub.handle_state_event(_change(101, "turns", "job-101"))
            await cold_hub.handle_state_event(_change(102, "turns", "job-102"))
            self.assertEqual([f for f in cold_sess.frames if f.get("t") == "delta"], [])
            self.assertTrue(any(f.get("t") == "resync_required" for f in cold_sess.frames))
            cold_re = _CapSession()
            self.assertFalse(cold_hub.answer_hello(cold_re, "g1", 101, bot_id="bot_a"))  # type: ignore[arg-type]
            self.assertEqual(cold_re.frames[0]["t"], "resync_required")

            # Part B: Real BotStateBridge._watch_loop retries seq=101 without advancing after_seq until recovery,
            # then delivers both seq=101 and seq=102 in order; persistent failure triggers ResyncNotice.
            from covey.state import wire as state_wire

            for recover_on_second_try in (True, False):
                with tempfile.TemporaryDirectory() as tmp:
                    sock_dir = _short_lock_root(Path(tmp))
                    sock = sock_dir / "watch-retry.sock"
                    watch_after_seqs: list[int] = []
                    get_101_calls = 0

                    async def mock_state_server(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
                        nonlocal get_101_calls
                        try:
                            while True:
                                raw_head = await reader.readexactly(state_wire.HEADER.size)
                                (size,) = state_wire.HEADER.unpack(raw_head)
                                req = json.loads((await reader.readexactly(size)).decode("utf-8"))
                                rid, op, args = req["id"], req["op"], req.get("args") or {}
                                if op == "hello":
                                    ans = {"id": rid, "ok": True, "epoch": 1, "generation": "g-retry", "mode": "db",
                                           "result": {"proto": 3, "generation": "g-retry", "warm": True, "busy": False}}
                                elif op == "changes.since":
                                    ans = {"id": rid, "ok": True, "epoch": 1, "generation": "g-retry", "mode": "db",
                                           "result": {"rows": [], "more": False, "generation": "g-retry",
                                                      "min_changes_seq": 1, "latest_seq": 100, "last_delta_seq": 100}}
                                elif op == "changes.watch":
                                    after = int(args.get("after_seq") or 0)
                                    watch_after_seqs.append(after)
                                    if after == 100:
                                        rows = [
                                            {"seq": 101, "entity_type": "turns", "entity_id": "job-101", "op": "upsert", "revision": 1, "quiet": 0},
                                            {"seq": 102, "entity_type": "turns", "entity_id": "job-102", "op": "upsert", "revision": 1, "quiet": 0},
                                        ]
                                        ans = {"id": rid, "ok": True, "epoch": 1, "generation": "g-retry", "mode": "db",
                                               "result": {"rows": rows, "more": False, "generation": "g-retry",
                                                          "min_changes_seq": 1, "latest_seq": 102, "last_delta_seq": 102}}
                                    else:
                                        await asyncio.sleep(0.3)
                                        ans = {"id": rid, "ok": True, "epoch": 1, "generation": "g-retry", "mode": "db",
                                               "result": {"rows": [], "more": False, "generation": "g-retry",
                                                          "min_changes_seq": 1, "latest_seq": 102, "last_delta_seq": 102}}
                                elif op == "table.get":
                                    tbl = args.get("table")
                                    key = args.get("key") or {}
                                    if tbl == "kv_settings":
                                        ans = {"id": rid, "ok": True, "epoch": 1, "generation": "g-retry", "mode": "db",
                                               "result": {"found": False, "row": None}}
                                    elif key.get("job_key") == "job-101":
                                        get_101_calls += 1
                                        if not recover_on_second_try or get_101_calls == 1:
                                            ans = {"id": rid, "ok": False, "epoch": 1, "generation": "g-retry", "mode": "db",
                                                   "error": {"code": "busy", "message": "temporary hydration failure"}}
                                        else:
                                            ans = {"id": rid, "ok": True, "epoch": 1, "generation": "g-retry", "mode": "db",
                                                   "result": {"found": True, "row": _turn_row("job-101", 101)}}
                                    else:
                                        ans = {"id": rid, "ok": True, "epoch": 1, "generation": "g-retry", "mode": "db",
                                               "result": {"found": True, "row": _turn_row("job-102", 102)}}
                                else:
                                    ans = {"id": rid, "ok": True, "epoch": 1, "generation": "g-retry", "mode": "db", "result": {}}
                                writer.write(state_wire.encode(ans))
                                await writer.drain()
                        except (asyncio.IncompleteReadError, ConnectionError, OSError):
                            pass
                        finally:
                            with contextlib.suppress(OSError):
                                writer.close()

                    with browser_client.short(sock) as addr:
                        srv = await asyncio.start_unix_server(mock_state_server, path=addr)
                    reg = state_bridge.StateBridgeRegistry(Path(tmp))
                    loop_hub = ws_hub.WsHub()
                    loop_hub.bind_bridges(reg)
                    reg.add_listener(loop_hub.handle_state_event)
                    bridge = state_bridge.BotStateBridge(
                        "bot_a", sock, watch_wait_ms=200, pool_size=2, backoff_min=0.02, backoff_max=0.05
                    )
                    bridge.add_listener(loop_hub.handle_state_event)
                    reg._bots["bot_a"] = bridge
                    client_sess = _CapSession()
                    loop_hub.sessions.add(client_sess)  # type: ignore[arg-type]
                    bridge.start()
                    try:
                        deadline = time.monotonic() + 3.0
                        while time.monotonic() < deadline:
                            if recover_on_second_try:
                                if [f.get("seq") for f in client_sess.frames if f.get("t") == "delta"] == [101, 102]:
                                    break
                            else:
                                if any(f.get("t") == "resync_required" for f in client_sess.frames):
                                    break
                            await asyncio.sleep(0.02)
                    finally:
                        await bridge.stop()
                        srv.close()
                        with contextlib.suppress(Exception):
                            await asyncio.wait_for(srv.wait_closed(), 1.0)
                        shutil.rmtree(sock_dir, ignore_errors=True)

                    if recover_on_second_try:
                        self.assertGreaterEqual(watch_after_seqs.count(100), 2)
                        self.assertEqual([f.get("seq") for f in client_sess.frames if f.get("t") == "delta"], [101, 102])
                        re_sess = _CapSession()
                        self.assertTrue(loop_hub.answer_hello(re_sess, "g-retry", 100, bot_id="bot_a"))  # type: ignore[arg-type]
                        self.assertEqual([f.get("seq") for f in re_sess.frames if f.get("t") == "delta"], [101, 102])
                    else:
                        self.assertEqual(watch_after_seqs.count(100), state_bridge.MAX_HYDRATION_RETRIES)
                        self.assertEqual([f for f in client_sess.frames if f.get("t") == "delta"], [])
                        self.assertTrue(any(f.get("t") == "resync_required" for f in client_sess.frames))
                        re_sess = _CapSession()
                        self.assertFalse(loop_hub.answer_hello(re_sess, "g-retry", 100, bot_id="bot_a"))  # type: ignore[arg-type]
                        self.assertEqual(re_sess.frames[0]["t"], "resync_required")

        asyncio.run(scenario())

    def test_regression_2_3_held_question_redaction_and_topic_full_enrichment(self):
        async def scenario() -> None:
            question_rows: dict[str, dict] = {
                "q-first-held": {
                    "token": "q-first-held",
                    "topic_id": "t-1",
                    "status": "pending",
                    "revision": 1,
                    "created_at": 10.0,
                    "updated_at": 10.0,
                    "payload_json": json.dumps({
                        "page_status": "held",
                        "title": "负责人先看机密",
                        "summary": "未公开背景",
                        "questions": [{"id": "q1", "question": "绝不能外泄的题干"}],
                    }),
                },
                "q-rehold": {
                    "token": "q-rehold",
                    "topic_id": "t-1",
                    "status": "pending",
                    "revision": 1,
                    "created_at": 11.0,
                    "updated_at": 11.0,
                    "payload_json": json.dumps({
                        "page_status": "open",
                        "title": "公开提问",
                        "summary": "公开摘要",
                        "questions": [{"id": "q1", "question": "选 A 还是 B？"}],
                    }),
                },
            }
            topic_row = {
                "topic_id": "t-1",
                "topic_number": 77,
                "title": "正在运行的话题",
                "retired": "",
                "updated_at": 50.0,
                "revision": 3,
                "extra_json": json.dumps({"custody": desk_state.CUSTODY_DELEGATED}),
            }
            turn_rows = [
                {
                    "job_key": "web-run-99",
                    "job_id": 99,
                    "topic_id": "t-1",
                    "track": 0,
                    "status": "running",
                    "execution_status": "",
                    "revision": 2,
                    "created_at": 45.0,
                    "updated_at": 49.0,
                    "payload_json": json.dumps({"started_at": 46.0}),
                }
            ]
            fail_topic_list = False

            class _FakeBridge:
                bot_id = "bot_a"
                generation = "g-ht"

                def get(self, bot_id: str):
                    return self if bot_id == "bot_a" else None

                async def query(self, op: str, args: dict | None = None, timeout: float | None = None) -> dict:
                    args = args or {}
                    tbl = args.get("table")
                    if op == "table.get":
                        key = args.get("key") or {}
                        if tbl == "questions":
                            row = question_rows.get(str(key.get("token") or ""))
                            return {"found": row is not None, "row": row}
                        if tbl == "topics" and key.get("topic_id") == "t-1":
                            return {"found": True, "row": topic_row}
                        return {"found": False, "row": None}
                    if op == "table.list":
                        if fail_topic_list:
                            raise TimeoutError("topic enrich list failed")
                        where = args.get("where") or {}
                        if tbl == "turns":
                            if isinstance(where.get("created_at"), dict) and "lte" in where["created_at"]:
                                return {"rows": [], "more": False, "next_offset": 0}
                            return {"rows": list(turn_rows), "more": False, "next_offset": len(turn_rows)}
                        if tbl == "questions":
                            rows = [r for r in question_rows.values() if r.get("topic_id") == where.get("topic_id")]
                            return {"rows": rows, "more": False, "next_offset": len(rows)}
                    return {"rows": [], "more": False, "next_offset": 0}

            bridge = _FakeBridge()
            router = read_views.ReadViewsRouter()

            # 1) GET /api/v1/questions/<held-token> returns 404 without serializing body.
            with self.assertRaises(http_proto.HttpError) as ctx_err:
                await router._question("q-first-held", bridge)  # type: ignore[arg-type]
            self.assertEqual(ctx_err.exception.status, 404)
            self.assertEqual(ctx_err.exception.code, "not_found")

            # 2) WS first-seen held (rev=1) broadcasts nothing and stores nothing in replay.
            hub = ws_hub.WsHub()
            hub.set_cursor("g-ht", 300, min_seq=1, bot_id="bot_a", last_delta_seq=300, evicted_max_seq=0)
            hub.bind_bridges(bridge)  # type: ignore[arg-type]
            sess = _CapSession()
            hub.sessions.add(sess)  # type: ignore[arg-type]

            await hub.handle_state_event(
                state_bridge.ChangeBatch(
                    bot_id="bot_a",
                    generation="g-ht",
                    min_seq=1,
                    head_seq=301,
                    last_delta_seq=301,
                    rows=({"seq": 301, "entity_type": "questions", "entity_id": "q-first-held", "op": "upsert", "revision": 1, "quiet": 0},),
                )
            )
            self.assertEqual(sess.frames, [])
            self.assertEqual(len(hub._replay), 0)

            # 3) open -> held emits minimal upsert hide patch (no delete tombstone, zero question body) and replay has zero body.
            await hub.handle_state_event(
                state_bridge.ChangeBatch(
                    bot_id="bot_a",
                    generation="g-ht",
                    min_seq=1,
                    head_seq=302,
                    last_delta_seq=302,
                    rows=({"seq": 302, "entity_type": "questions", "entity_id": "q-rehold", "op": "upsert", "revision": 1, "quiet": 0},),
                )
            )
            self.assertEqual(sess.frames[-1]["patch"]["status"], "open")
            self.assertEqual(len(sess.frames[-1]["patch"]["questions"]), 1)

            question_rows["q-rehold"] = {
                **question_rows["q-rehold"],
                "revision": 2,
                "payload_json": json.dumps({
                    "page_status": "held",
                    "title": "收走后的秘密标题",
                    "summary": "收走后的秘密摘要",
                    "questions": [{"id": "q1", "question": "收走后绝不能露出的问题"}],
                    "answer_text": "秘密草稿",
                }),
            }
            await hub.handle_state_event(
                state_bridge.ChangeBatch(
                    bot_id="bot_a",
                    generation="g-ht",
                    min_seq=1,
                    head_seq=303,
                    last_delta_seq=303,
                    rows=({"seq": 303, "entity_type": "questions", "entity_id": "q-rehold", "op": "upsert", "revision": 2, "quiet": 0},),
                )
            )
            hide_frame = sess.frames[-1]
            self.assertEqual(hide_frame["op"], "upsert")
            self.assertEqual(hide_frame["rev"], 2)
            self.assertEqual(hide_frame["patch"]["status"], "held")
            self.assertEqual(hide_frame["patch"]["title"], "")
            self.assertEqual(hide_frame["patch"]["summary"], "")
            self.assertEqual(hide_frame["patch"]["questions"], [])
            self.assertIsNone(hide_frame["patch"]["answer_text"])
            self.assertNotIn("绝不能露出", json.dumps(hide_frame, ensure_ascii=False))

            # Replay buffer reconnect after seq=302 receives only the redacted hide frame.
            re_sess = _CapSession()
            self.assertTrue(hub.answer_hello(re_sess, "g-ht", 302, bot_id="bot_a"))  # type: ignore[arg-type]
            re_deltas = [f for f in re_sess.frames if f.get("t") == "delta"]
            self.assertEqual(len(re_deltas), 1)
            self.assertEqual(re_deltas[0]["seq"], 303)
            self.assertEqual(re_deltas[0]["patch"]["questions"], [])
            self.assertNotIn("秘密", json.dumps(re_deltas, ensure_ascii=False))

            # 4) WS topic delta reuses full REST enrichment (real tone="running", last_job_key="web-run-99", custody="lead").
            await hub.handle_state_event(
                state_bridge.ChangeBatch(
                    bot_id="bot_a",
                    generation="g-ht",
                    min_seq=1,
                    head_seq=304,
                    last_delta_seq=304,
                    rows=({"seq": 304, "entity_type": "topics", "entity_id": "t-1", "op": "upsert", "revision": 3, "quiet": 0},),
                )
            )
            topic_frame = sess.frames[-1]
            self.assertEqual(topic_frame["entity"], "topic")
            self.assertEqual(topic_frame["patch"]["tone"], "running")
            self.assertEqual(topic_frame["patch"]["last_job_key"], "web-run-99")
            self.assertEqual(topic_frame["patch"]["custody"], "lead")
            rest_topic = await router._topic("t-1", bridge)  # type: ignore[arg-type]
            self.assertEqual(topic_frame["patch"], rest_topic)

            # Enrich failure on topic delta raises ListenerRetryError instead of emitting fake idle/null.
            fail_topic_list = True
            with self.assertRaises(state_bridge.ListenerRetryError):
                await hub.handle_state_event(
                    state_bridge.ChangeBatch(
                        bot_id="bot_a",
                        generation="g-ht",
                        min_seq=1,
                        head_seq=305,
                        last_delta_seq=305,
                        rows=({"seq": 305, "entity_type": "topics", "entity_id": "t-1", "op": "upsert", "revision": 4, "quiet": 0},),
                    )
                )
            self.assertEqual(hub.head_seq, 304)

        asyncio.run(scenario())

    def test_regression_4_5_6_12_bootstrap_a4_order_unbounded_501_custody_and_started_at(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = _RealStack(root)
            try:
                env.ensure_cookie()
                env.start_state()
                env.start_hub()
                cli = env.client
                assert cli is not None
                now = time.time()

                # Seed 220 background turns with updated_at in [300..519], created_at in [300..519].
                for idx in range(220):
                    cli.call(
                        "table.upsert",
                        {
                            "table": "turns",
                            "row": {
                                "job_key": f"web-bg-{idx:04d}",
                                "job_id": 1000 + idx,
                                "topic_id": f"topic-bg-{idx % 10}",
                                "status": "done",
                                "execution_status": "done",
                                "created_at": 300.0 + idx,
                                "updated_at": 300.0 + idx,
                                "payload_json": json.dumps({"src": 1, "started_at": 300.5 + idx}),
                            },
                        },
                    )

                # Topic A ("t-flip"): old failed turn has huge updated_at (in top-200 updated_at),
                # while newer done turn has older updated_at (evicted from top-200 updated_at, inside top-200 created_at).
                cli.call("table.upsert", {"table": "topics", "row": {
                    "topic_id": "t-flip", "topic_number": 901, "title": "反序A",
                    "extra_json": json.dumps({"custody": desk_state.CUSTODY_DELEGATED}), "updated_at": now,
                }})
                cli.call("table.upsert", {"table": "turns", "row": {
                    "job_key": "web-flip-old-failed", "job_id": 50, "topic_id": "t-flip",
                    "status": "failed", "created_at": 100.0, "updated_at": now + 50.0,
                    "payload_json": json.dumps({"src": 1}),
                }})
                cli.call("table.upsert", {"table": "turns", "row": {
                    "job_key": "web-flip-new-done", "job_id": 51, "topic_id": "t-flip",
                    "status": "done", "execution_status": "done", "created_at": 600.0, "updated_at": 50.0,
                    "payload_json": json.dumps({"src": 1, "started_at": 601.0}),
                }})

                # Topic B ("t-deep"): newer done turn is evicted from BOTH global updated_at top-200 AND created_at top-200!
                cli.call("table.upsert", {"table": "topics", "row": {
                    "topic_id": "t-deep", "topic_number": 902, "title": "反序B",
                    "extra_json": json.dumps({"custody": desk_state.CUSTODY_OWNER}), "updated_at": now - 1.0,
                }})
                cli.call("table.upsert", {"table": "turns", "row": {
                    "job_key": "web-deep-old-failed", "job_id": 60, "topic_id": "t-deep",
                    "status": "failed", "created_at": 100.0, "updated_at": now + 40.0,
                    "payload_json": json.dumps({"src": 1}),
                }})
                cli.call("table.upsert", {"table": "turns", "row": {
                    "job_key": "web-deep-new-done", "job_id": 61, "topic_id": "t-deep",
                    "status": "done", "execution_status": "done", "created_at": 150.0, "updated_at": 40.0,
                    "payload_json": json.dumps({"src": 1, "started_at": 151.0}),
                }})

                # 501 open questions + 501 accepted page_ops (> 500 single-page boundary).
                for qi in range(501):
                    cli.call("table.upsert", {"table": "questions", "row": {
                        "token": f"qopen_{qi:04d}",
                        "topic_id": "t-qbulk",
                        "status": "pending",
                        "created_at": now - 3000 - qi,
                        "updated_at": now - 3000 - qi,
                        "payload_json": json.dumps({
                            "src": 1,
                            "page_status": "open",
                            "title": f"Q{qi}",
                            "questions": [{"id": "q", "question": "选？", "options": [{"label": "是"}]}],
                        }),
                    }})
                for oi in range(501):
                    cli.call("page_op.put", {
                        "op_id": f"op_bulk_{oi:04d}",
                        "topic_id": "t-flip",
                        "kind": "say",
                        "req_hash": f"h{oi:04d}",
                        "payload": {"text": f"msg-{oi}"},
                        "created_at": now - 2000 - oi,
                    })

                # Temporarily move questions out of t-flip/t-deep? Actually test A4 tone on clean topics first,
                # so also add t-flip-clean / t-deep-clean without open questions to verify tone == "done" directly.
                cli.call("table.upsert", {"table": "topics", "row": {
                    "topic_id": "t-flip-clean", "topic_number": 903, "title": "无题反序A",
                    "extra_json": json.dumps({"custody": "unknown_custody_mode"}), "updated_at": now - 2.0,
                }})
                cli.call("table.upsert", {"table": "turns", "row": {
                    "job_key": "web-fc-old-failed", "job_id": 70, "topic_id": "t-flip-clean",
                    "status": "failed", "created_at": 100.0, "updated_at": now + 30.0,
                    "payload_json": json.dumps({"src": 1}),
                }})
                cli.call("table.upsert", {"table": "turns", "row": {
                    "job_key": "web-fc-new-done", "job_id": 71, "topic_id": "t-flip-clean",
                    "status": "done", "execution_status": "done", "created_at": 180.0, "updated_at": 30.0,
                    "payload_json": json.dumps({"src": 1, "started_at": 181.0}),
                }})

                async def verify_http() -> None:
                    headers = {"Cookie": env.cookie}
                    st, _, body = await _http_call(env.port, "GET", protocol.BOOTSTRAP_PATH, headers=headers)
                    self.assertEqual(st, 200)
                    boot = json.loads(body)

                    # #5: All 501 open questions and all 501 accepted page_ops returned without silent truncation.
                    self.assertEqual(len(boot["pending_questions"]), 501)
                    self.assertEqual(len(boot["page_ops"]), 501)
                    self.assertNotIn("degraded", boot)

                    topics_by_id = {t["id"]: t for t in boot["desk_topics"]}
                    runs_by_key = {r["job_key"]: r for r in boot["active_runs"]}

                    # #4: Authoritative A4 latest turn wins over global updated_at top-200 slice.
                    self.assertEqual(topics_by_id["t-flip"]["last_job_key"], "web-flip-new-done")
                    self.assertEqual(topics_by_id["t-flip"]["tone"], "done")
                    self.assertEqual(topics_by_id["t-deep"]["last_job_key"], "web-deep-new-done")
                    self.assertEqual(topics_by_id["t-deep"]["tone"], "done")
                    self.assertEqual(topics_by_id["t-flip-clean"]["last_job_key"], "web-fc-new-done")
                    self.assertEqual(topics_by_id["t-flip-clean"]["tone"], "done")
                    self.assertEqual(topics_by_id["t-qbulk"]["tone"], "waiting")
                    self.assertIn("web-flip-new-done", runs_by_key)
                    self.assertIn("web-deep-new-done", runs_by_key)
                    self.assertIn("web-fc-new-done", runs_by_key)

                    # #6: Custody enum contract mapping (delegated -> lead, owner_driven -> owner, unknown preserved).
                    self.assertEqual(topics_by_id["t-flip"]["custody"], "lead")
                    self.assertEqual(topics_by_id["t-deep"]["custody"], "owner")
                    self.assertEqual(topics_by_id["t-flip-clean"]["custody"], "unknown_custody_mode")

                    # #12: Never-started / unstarted turn has started_at == 0 (never masquerades created_at).
                    self.assertEqual(runs_by_key["web-fc-old-failed"]["started_at"], 0)
                    self.assertEqual(runs_by_key["web-fc-old-failed"]["created_at"], 100.0)
                    self.assertEqual(runs_by_key["web-fc-new-done"]["started_at"], 181.0)

                    # #5 degraded safety ceiling contract: explicit degraded=True + remaining counts, never silent.
                    router = read_views.ReadViewsRouter()
                    bridge = state_bridge.BotStateBridge(env.bot_id, env.page_sock)
                    reg = state_bridge.StateBridgeRegistry(env.data_home)
                    reg._bots[env.bot_id] = bridge
                    ctx = types.SimpleNamespace(device={"device_id": "d1", "label": "L"}, state_bridges=reg)
                    try:
                        with mock.patch.object(read_views, "BOOTSTRAP_UNBOUNDED_SAFETY_LIMIT", 50):
                            degraded_boot = await router._bootstrap(ctx, bridge)
                        self.assertTrue(degraded_boot.get("degraded"))
                        trunc = degraded_boot.get("truncated")
                        self.assertIsInstance(trunc, dict)
                        assert isinstance(trunc, dict)
                        self.assertEqual(trunc.get("active_questions_remaining"), 451)
                        self.assertEqual(trunc.get("active_page_ops_remaining"), 451)
                    finally:
                        await bridge.stop()

                asyncio.run(verify_http())

                # Direct contract check covering every core desk_state.CUSTODIES enum value.
                mapped = {c: read_views.normalize_custody(c) for c in desk_state.CUSTODIES}
                self.assertEqual(mapped[desk_state.CUSTODY_DELEGATED], "lead")
                self.assertEqual(mapped[desk_state.CUSTODY_OWNER], "owner")
                self.assertEqual(read_views.normalize_custody(""), "owner")
                self.assertEqual(read_views.normalize_custody(None), "owner")
                self.assertEqual(read_views.normalize_custody("lead"), "lead")
                self.assertEqual(read_views.normalize_custody("owner"), "owner")
                self.assertEqual(read_views.normalize_custody("custom_custody"), "custom_custody")
            finally:
                env.stop_all()

    def test_regression_7_8_same_gen_bridge_reconnect_and_code_hash_retry_recovery(self):
        async def scenario() -> None:
            # Part A (#7): Same-generation state service reconnect refreshes page.bridge and broadcasts transitions
            # (offline -> online, online -> offline, version change) to multiple subscribed clients.
            from covey.state import wire as state_wire

            with tempfile.TemporaryDirectory() as tmp:
                sock_dir = _short_lock_root(Path(tmp))
                sock = sock_dir / "bridge-reconn.sock"
                now = time.time()
                bridge_kv_state: dict[str, object] = {
                    "ts": now - 60.0,
                    "version": "v1",
                    "copy_ok_at": now - 60.0,
                    "reconcile_degraded": False,
                }
                epoch_box = [1]
                drop_watch = asyncio.Event()

                async def mock_bridge_srv(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
                    my_epoch = epoch_box[0]
                    try:
                        while True:
                            raw_head = await reader.readexactly(state_wire.HEADER.size)
                            (size,) = state_wire.HEADER.unpack(raw_head)
                            req = json.loads((await reader.readexactly(size)).decode("utf-8"))
                            rid, op, args = req["id"], req["op"], req.get("args") or {}
                            if op == "hello":
                                ans = {"id": rid, "ok": True, "epoch": my_epoch, "generation": "gen-same", "mode": "db",
                                       "result": {"proto": 3, "generation": "gen-same", "warm": True, "busy": False}}
                            elif op == "changes.since":
                                ans = {"id": rid, "ok": True, "epoch": my_epoch, "generation": "gen-same", "mode": "db",
                                       "result": {"rows": [], "more": False, "generation": "gen-same",
                                                  "min_changes_seq": 1, "latest_seq": 5, "last_delta_seq": 5}}
                            elif op == "table.get" and args.get("table") == "kv_settings":
                                ans = {"id": rid, "ok": True, "epoch": my_epoch, "generation": "gen-same", "mode": "db",
                                       "result": {
                                           "found": True,
                                           "row": {"namespace": "page", "key": "bridge", "value_json": json.dumps(bridge_kv_state)},
                                       }}
                            elif op == "changes.watch":
                                try:
                                    await asyncio.wait_for(drop_watch.wait(), timeout=0.15)
                                    drop_watch.clear()
                                    writer.close()
                                    return
                                except asyncio.TimeoutError:
                                    ans = {"id": rid, "ok": True, "epoch": my_epoch, "generation": "gen-same", "mode": "db",
                                           "result": {"rows": [], "more": False, "generation": "gen-same",
                                                      "min_changes_seq": 1, "latest_seq": 5, "last_delta_seq": 5}}
                            else:
                                ans = {"id": rid, "ok": True, "epoch": my_epoch, "generation": "gen-same", "mode": "db", "result": {}}
                            writer.write(state_wire.encode(ans))
                            await writer.drain()
                    except (asyncio.IncompleteReadError, ConnectionError, OSError):
                        pass
                    finally:
                        with contextlib.suppress(OSError):
                            writer.close()

                with browser_client.short(sock) as addr:
                    srv = await asyncio.start_unix_server(mock_bridge_srv, path=addr)
                reg = state_bridge.StateBridgeRegistry(Path(tmp))
                hub = ws_hub.WsHub()
                hub.bind_bridges(reg)
                bridge = state_bridge.BotStateBridge("bot_a", sock, watch_wait_ms=150, pool_size=2, backoff_min=0.02, backoff_max=0.05)
                bridge.add_listener(hub.handle_state_event)
                reg._bots["bot_a"] = bridge

                sess_a1 = _CapSession("bot_a", hello_received=True)
                sess_a2 = _CapSession("bot_a", hello_received=True)
                sess_b = _CapSession("bot_b", hello_received=True)
                sess_unhello = _CapSession("bot_a", hello_received=False)
                for s in (sess_a1, sess_a2, sess_b, sess_unhello):
                    hub.sessions.add(s)  # type: ignore[arg-type]

                bridge.start()
                try:
                    # Wait for initial CursorReady + initial offline bridge_doc load.
                    for _ in range(100):
                        cur = hub._cursors.get("bot_a")
                        if cur is not None and cur.bridge_enabled:
                            break
                        await asyncio.sleep(0.02)
                    # That first read reaches the pages which said hello before it, and no other.
                    self.assertEqual([[(f["t"], f["online"]) for f in s.frames] for s in (sess_a1, sess_a2, sess_b, sess_unhello)],
                                     [[("bridge", False)], [("bridge", False)], [], []])
                    sess_a1.frames.clear()
                    sess_a2.frames.clear()

                    # 1) Offline -> Online across same-generation epoch bump without any business ChangeBatch.
                    fresh = time.time()
                    bridge_kv_state.update({"ts": fresh, "copy_ok_at": fresh, "version": "v1"})
                    epoch_box[0] = 2
                    drop_watch.set()
                    for _ in range(100):
                        if any(f.get("t") == "bridge" and f.get("online") is True for f in sess_a1.frames):
                            break
                        await asyncio.sleep(0.02)
                    self.assertTrue(any(f.get("t") == "bridge" and f.get("online") is True for f in sess_a1.frames))
                    self.assertTrue(any(f.get("t") == "bridge" and f.get("online") is True for f in sess_a2.frames))
                    self.assertEqual(sess_b.frames, [])
                    self.assertEqual(sess_unhello.frames, [])

                    # 2) Version change (v1 -> v2) across same-generation reconnect broadcasts new version.
                    fresh2 = time.time()
                    bridge_kv_state.update({"ts": fresh2, "copy_ok_at": fresh2, "version": "v2"})
                    epoch_box[0] = 3
                    drop_watch.set()
                    for _ in range(100):
                        if any(f.get("t") == "bridge" and f.get("version") == "v2" for f in sess_a1.frames):
                            break
                        await asyncio.sleep(0.02)
                    self.assertTrue(any(f.get("t") == "bridge" and f.get("version") == "v2" for f in sess_a1.frames))
                    self.assertTrue(any(f.get("t") == "bridge" and f.get("version") == "v2" for f in sess_a2.frames))

                    # 3) Online -> Offline across same-generation reconnect broadcasts online=False.
                    stale = time.time() - 60.0
                    bridge_kv_state.update({"ts": stale, "copy_ok_at": stale, "version": "v2"})
                    epoch_box[0] = 4
                    drop_watch.set()
                    for _ in range(100):
                        if any(f.get("t") == "bridge" and f.get("online") is False for f in sess_a1.frames):
                            break
                        await asyncio.sleep(0.02)
                    self.assertTrue(any(f.get("t") == "bridge" and f.get("online") is False for f in sess_a1.frames))
                    self.assertTrue(any(f.get("t") == "bridge" and f.get("online") is False for f in sess_a2.frames))

                    # New client hello receives the refreshed offline state.
                    new_client = _CapSession("bot_a", hello_received=True)
                    self.assertTrue(hub.answer_hello(new_client, "gen-same", 5, bot_id="bot_a"))  # type: ignore[arg-type]
                    self.assertTrue(any(f.get("t") == "bridge" and f.get("online") is False and f.get("version") == "v2" for f in new_client.frames))
                finally:
                    await bridge.stop()
                    srv.close()

            # Part B (#8): Background code_hash failure exposes failed state, retries until recovery,
            # and HubKeeper replaces instances stuck in failed state instead of skipping handover.
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                sock_dir = _short_lock_root(base)
                calls = 0

                def flaky_hash() -> str:
                    nonlocal calls
                    calls += 1
                    if calls == 1:
                        raise OSError("transient NFS read error")
                    return "0123456789abcdef"

                srv = hub_server.HubServer(
                    data_home=base / "data",
                    cfg=hub_config.HubConfig(host="127.0.0.1", port=0),
                    ctrl_sock_path=sock_dir / "ctrl.sock",
                    tunnel_sock_path=sock_dir / "tunnel.sock",
                )
                try:
                    with (
                        mock.patch.object(hub_server, "CODE_HASH_RETRY_DELAYS", (0.05, 0.05)),
                        mock.patch.object(hub_version, "code_hash", side_effect=flaky_hash),
                    ):
                        await srv.start()
                        # Wait for first failure to be recorded.
                        for _ in range(50):
                            if srv._code_hash_state in ("failed", "ready"):
                                break
                            await asyncio.sleep(0.005)
                        if srv._code_hash_state == "failed":
                            st_fail, _, body_fail = await _http_call(srv.bound_port, "GET", "/healthz")
                            self.assertEqual(st_fail, 200)
                            hz_fail = json.loads(body_fail)
                            self.assertEqual(hz_fail["code_hash"], "")
                            self.assertEqual(hz_fail["code_hash_state"], "failed")
                            snap_fail = srv.status_snapshot()
                            self.assertEqual(snap_fail["code_hash_state"], "failed")
                            self.assertIn("OSError", snap_fail["code_hash_error"])

                        # Retries automatically and recovers to ready + real hash without touching request path.
                        for _ in range(100):
                            if srv._code_hash_state == "ready":
                                break
                            await asyncio.sleep(0.02)
                        self.assertEqual(srv._code_hash_state, "ready")
                        self.assertEqual(srv._code_hash, "0123456789abcdef")
                        self.assertGreaterEqual(calls, 2)
                        st_ok, _, body_ok = await _http_call(srv.bound_port, "GET", "/healthz")
                        self.assertEqual(st_ok, 200)
                        hz_ok = json.loads(body_ok)
                        self.assertEqual(hz_ok["code_hash"], "0123456789abcdef")
                        self.assertEqual(hz_ok["code_hash_state"], "ready")
                finally:
                    await srv.stop(drain_timeout=0.3)
                    shutil.rmtree(sock_dir, ignore_errors=True)

                # HubKeeper.tend behavior for pending vs stuck failed vs recovered mismatched hash.
                rel = base / "rel"
                (rel / "covey" / "hub").mkdir(parents=True)
                (rel / "covey" / "hub" / "version.py").write_text(
                    'HUB_VERSION = 1\nSOURCES = ("hub/version.py",)\n',
                    encoding="utf-8",
                )
                target = hub_host.HubTarget(
                    data_home=base / "data",
                    data_key="k1",
                    release=rel,
                    python=sys.executable,
                    lock_root=str(base / "locks"),
                    cfg=hub_config.HubConfig(port=18660),
                    env=(),
                )
                keeper = hub_host.HubKeeper(lambda _m: None)
                with mock.patch.object(keeper, "_run_async") as mock_run:
                    with mock.patch.object(
                        hub_host,
                        "ping",
                        return_value={"ok": True, "version": 1, "code_hash": "", "code_hash_state": "pending", "uptime": 2.0, "port": 18660, "draining": False},
                    ):
                        self.assertEqual(keeper.tend(target), "running")
                        mock_run.assert_not_called()

                    with mock.patch.object(
                        hub_host,
                        "ping",
                        return_value={"ok": True, "version": 1, "code_hash": "", "code_hash_state": "failed", "uptime": 45.0, "port": 18660, "draining": False},
                    ):
                        self.assertEqual(keeper.tend(target), "replacing")
                        self.assertEqual(mock_run.call_count, 1)

                    with mock.patch.object(
                        hub_host,
                        "ping",
                        return_value={"ok": True, "version": 1, "code_hash": "oldhash000000000", "code_hash_state": "ready", "uptime": 10.0, "port": 18660, "draining": False},
                    ):
                        self.assertEqual(keeper.tend(target), "replacing")
                        self.assertEqual(mock_run.call_count, 2)

        asyncio.run(scenario())


class StopFromHubTest(unittest.IsolatedAsyncioTestCase):
    """What the hub does beside answering a stop: it hands it to the task's runner itself, whether a Bridge runs or not."""

    def setUp(self):
        self.sent = mock.Mock(return_value="")
        patch = mock.patch.object(page_inbox.task_stop, "stop_runner", self.sent)
        patch.start()
        self.addCleanup(patch.stop)
        self.router, self.state, self.turns = page_inbox.PageInboxRouter(), "accepted", [
            {"job_key": "web-op_run_00003", "job_id": 103, "topic_id": "topic_main_1", "legacy_chat_id": "oc_1"}]
        self.seen: dict[str, dict] = {}

    async def _query(self, op: str, args: dict | None = None, timeout: float | None = None) -> dict:
        assert args is not None
        if op == "table.list":
            self.assertEqual((args["table"], set(args["where"]), args["columns"]), ("turns", {"job_id"}, "summary"))
            return {"rows": [row for row in self.turns if row["job_id"] == args["where"]["job_id"]]}
        self.assertEqual(op, "page_op.put")
        duplicate = args["op_id"] in self.seen
        row = self.seen.setdefault(args["op_id"], {
            "kind": "page_op", "wf_id": args["op_id"], "topic_id": args["topic_id"], "state": self.state, "revision": 1,
            "payload_json": json.dumps({"n": 1, "kind": args["kind"], "req_hash": args["req_hash"], "payload": args["payload"]}),
            "created_at": 1.0, "updated_at": 1.0})
        return {"row": row, "duplicate": duplicate, "seq": 0 if duplicate else 5}

    async def _ask(self, payload: dict, kind: str = "stop", op_id: str = "op_stop_0001", topic: str = "topic_main_1") -> int:
        """The status one operation is answered with."""
        body = json.dumps({"kind": kind, "target": {"topic_id": topic}, "payload": payload}).encode("utf-8")
        request = http_proto.HttpRequest(
            method="POST", target=protocol.OPS_PATH, path=protocol.OPS_PATH, query=(), version="HTTP/1.1", body=body,
            headers=(("host", "localhost:18650"), ("content-type", "application/json"), (protocol.OP_ID_HEADER.lower(), op_id)))
        bridge = types.SimpleNamespace(bot_id="b1", generation="gen-x", state_dir=Path("/state"), query=self._query)
        ctx = types.SimpleNamespace(state_bridges=types.SimpleNamespace(resolve=lambda _bot_id="": bridge))
        response = await asyncio.wait_for(self.router.handle(request, ctx), timeout=3.0)
        assert response is not None
        return response.status

    async def _settled(self) -> None:
        while self.router.stops:
            await asyncio.wait(list(self.router.stops.values()), timeout=3.0)

    async def test_the_page_is_answered_before_the_runner_is_told(self):
        disk = threading.Event()  # The state directory's disk hangs until it is set.
        self.sent.side_effect = lambda *_args, **_kwargs: disk.wait(3.0) and ""
        try:
            self.assertEqual(await self._ask({"target_job_id": "103"}), 202)
            self.assertEqual(len(self.router.stops), 1)
        finally:
            disk.set()
        with self.assertLogs(page_inbox._LOG, "INFO") as logged:
            await self._settled()
        self.assertIn("sent to its task runner", logged.output[0])
        self.sent.assert_called_once_with(Path("/state"), "web-op_run_00003", 103, "topic_main_1",
                                          event_id="web-stop-op_stop_0001-103")

    async def test_the_same_stop_sent_again_is_handed_over_again(self):
        self.assertEqual(await self._ask({"target_job_id": "103"}), 202)
        await self._settled()
        self.assertEqual(await self._ask({"target_job_id": "103"}), 200)  # Its first answer was lost, maybe with its hub.
        await self._settled()
        self.assertEqual(self.sent.call_count, 2)

    async def test_a_slow_disk_holds_one_stop_a_task_and_a_few_in_all(self):
        """Each holds a thread of the ones the whole hub shares: pressed again and again on a slow disk, they took them all."""
        disk, at_once, most = threading.Event(), [], []
        lock = threading.Lock()

        def slow(_state, _key, job_id, _topic, event_id):
            with lock:
                at_once.append(job_id)
                most.append(len(at_once))
            disk.wait(3.0)
            with lock:
                at_once.remove(job_id)
            return ""

        self.sent.side_effect = slow
        others = range(104, 112)
        self.turns += [{**self.turns[0], "job_id": number} for number in others]
        try:
            for again in range(5):
                await self._ask({"target_job_id": "103"}, op_id=f"op_again_{again}")
            self.assertEqual(len(self.router.stops), 1)
            for number in others:
                await self._ask({"target_job_id": str(number)}, op_id=f"op_other_{number}")
            await asyncio.sleep(0.2)  # As far as they get.
            self.assertEqual(len(self.router.stops), 9)
        finally:
            disk.set()
        await self._settled()
        self.assertEqual((max(most), self.sent.call_count), (page_inbox.DIRECT_STOPS, 9))

    async def test_a_number_given_twice_is_the_one_of_the_pages_topic(self):
        page = self.turns[0]
        elsewhere = {**page, "job_key": "old", "topic_id": "topic_other"}
        self.turns = [elsewhere, page]
        await self._ask({"target_job_id": "103"})
        await self._settled()
        self.assertEqual(self.sent.call_args.args[1], "web-op_run_00003")
        self.turns = [elsewhere]
        with self.assertLogs(page_inbox._LOG, "INFO") as logged:
            await self._ask({"target_job_id": "103"}, op_id="op_stop_0002")
            await self._settled()
        self.assertIn("the page has no such task", logged.output[0])
        # On the butler's page the task may be on one of its tracks.
        self.turns = [{**page, "topic_id": butler_tracks.track_topic_id("oc_1", 1)}]
        with mock.patch.dict(os.environ, {butler_tracks.ENV: "1"}):
            await self._ask({"target_job_id": "103"}, op_id="op_stop_0003", topic=butler_tracks.track_topic_id("oc_1", 0))
            await self._settled()
        self.assertEqual(self.sent.call_count, 2)

    async def test_what_is_not_a_stop_of_a_running_task_is_the_bridges_alone(self):
        self.assertEqual(await self._ask({"job_id": "104"}, op_id="op_back_0001"), 202)  # A queued message taken back.
        self.assertEqual(await self._ask({"text": "停一下"}, kind="say", op_id="op_said_0001"), 202)
        self.state = "done"  # Sent again after a Bridge did it.
        self.assertEqual(await self._ask({"target_job_id": "103"}, op_id="op_done_0001"), 202)
        self.assertEqual(self.router.stops, {})
        self.sent.assert_not_called()

    async def test_a_stop_it_cannot_hand_over_is_still_taken_for_the_bridge(self):
        for case, says in (("refused", "left to the Bridge: it is not running"), ("broken", "not sent directly: OSError: disk full"),
                           ("unknown", "left to the Bridge: the page has no such task")):
            with self.subTest(case=case):
                self.sent.return_value = "it is not running"
                self.sent.side_effect = OSError("disk full") if case == "broken" else None
                self.turns = [] if case == "unknown" else self.turns
                with self.assertLogs(page_inbox._LOG, "INFO") as logged:
                    self.assertEqual(await self._ask({"target_job_id": "103"}, op_id=f"op_{case}_1"), 202)
                    await self._settled()
                self.assertIn(says, logged.output[0])

    async def test_a_hub_that_hands_over_sees_its_stops_off_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            sockets = _short_lock_root(Path(tmp))
            self.addCleanup(shutil.rmtree, sockets, ignore_errors=True)
            hub = hub_server.HubServer(data_home=Path(tmp), cfg=hub_config.HubConfig(host="127.0.0.1", port=0),
                                       ctrl_sock_path=sockets / "ctrl.sock", tunnel_sock_path=sockets / "tunnel.sock")
            await hub.start()
            told = []

            async def on_its_way() -> None:
                await asyncio.sleep(0.2)
                told.append(True)

            hub._page_inbox.stops["b1", 103] = asyncio.create_task(on_its_way())
            await hub.stop(drain_timeout=3.0)
            self.assertEqual(told, [True])


class HubHeartbeatTest(unittest.TestCase):
    """Heartbeats reaching pages: what a failed read, a late read and an unmounted bot show, and what a push costs."""

    NOW = 1_700_000_000.0

    class _Bridges:
        """The page database's ``page:bridge`` row; ``answer`` is the row's document, None for no row, or what a read raises."""

        def __init__(self, answer: object) -> None:
            self.answer = answer
            self.reads = 0

        def get(self, _bot_id: str):
            return self

        async def query(self, _op: str, _args: dict | None = None) -> dict:
            self.reads += 1
            if isinstance(self.answer, Exception):
                raise self.answer
            if self.answer is None:
                return {"found": False, "row": None}
            return {"found": True, "row": {"value_json": json.dumps(self.answer)}}

    def _beat(self, age: float = 0.0) -> dict[str, object]:
        return {"ts": self.NOW - age, "version": "v1", "copy_ok_at": self.NOW - age, "reconcile_degraded": False}

    def _hub(self, answer: object, bot_ids: tuple[str, ...] = ("bot_a",)) -> tuple[ws_hub.WsHub, _Bridges]:
        clock = mock.patch.object(time, "time", return_value=self.NOW)
        clock.start()
        self.addCleanup(clock.stop)
        hub, bridges = ws_hub.WsHub(), self._Bridges(answer)
        hub.bind_bridges(bridges)  # type: ignore[arg-type]
        for bot_id in bot_ids:
            asyncio.run(hub.handle_state_event(self._ready(bot_id)))
        return hub, bridges

    @staticmethod
    def _ready(bot_id: str = "bot_a") -> state_bridge.CursorReady:
        return state_bridge.CursorReady(bot_id, "g1", head_seq=1, min_seq=1, last_delta_seq=1)

    @staticmethod
    def _heartbeat_written(seq: int) -> state_bridge.ChangeBatch:
        row = {"seq": seq, "entity_type": "kv_settings", "entity_id": "page:bridge", "op": "upsert", "revision": seq, "quiet": 0}
        return state_bridge.ChangeBatch(bot_id="bot_a", generation="g1", min_seq=1, head_seq=seq, last_delta_seq=1, rows=(row,))

    @staticmethod
    def _online(session: _CapSession) -> list[bool]:
        return [frame["online"] for frame in session.frames if frame["t"] == "bridge"]

    def test_a_heartbeat_that_could_not_be_read_is_not_an_offline_bridge(self):
        hub, bridges = self._hub(self._beat(age=5.0))
        page = _CapSession()
        hub.sessions.add(page)  # type: ignore[arg-type]
        for seq, failure in enumerate((asyncio.TimeoutError(), state_bridge.StateBridgeError("busy", "retry"), ConnectionError()), 2):
            bridges.answer = failure
            asyncio.run(hub.handle_state_event(self._heartbeat_written(seq)))
        hub.check_bridge_liveness()
        self.assertEqual(self._online(page), [])

        bridges.answer = self._beat()
        asyncio.run(hub.refresh_unread_bridges())
        self.assertEqual([(f["online"], f["at"]) for f in page.frames], [(True, self.NOW)])
        reads = bridges.reads
        asyncio.run(hub.refresh_unread_bridges())
        self.assertEqual(bridges.reads, reads, "a heartbeat that was read is not read again")

        # What was read last still ages: a page database that stays unreadable does not hold the page online.
        bridges.answer = asyncio.TimeoutError()
        asyncio.run(hub.handle_state_event(self._heartbeat_written(9)))
        hub.check_bridge_liveness(now=self.NOW + 31.0)
        self.assertEqual(self._online(page), [True, False])

    def test_a_heartbeat_row_that_is_gone_is_an_offline_bridge(self):
        hub, bridges = self._hub(self._beat())
        page = _CapSession()
        hub.sessions.add(page)  # type: ignore[arg-type]
        bridges.answer = None
        asyncio.run(hub.handle_state_event(self._heartbeat_written(2)))
        self.assertEqual(self._online(page), [False])

    def test_an_older_read_does_not_undo_a_newer_heartbeat(self):
        hub, bridges = self._hub(self._beat(age=20.0))
        page = _CapSession()
        hub.sessions.add(page)  # type: ignore[arg-type]
        hub._cursors["bot_a"].bridge_unread = True

        async def newer_arrives_while_reading() -> None:
            asked, answered = asyncio.Event(), asyncio.Event()

            async def slow_query(_op: str, _args: dict | None = None) -> dict:
                asked.set()
                await answered.wait()
                return {"found": True, "row": {"value_json": json.dumps(self._beat(age=10.0))}}

            with mock.patch.object(bridges, "query", slow_query):
                reading = asyncio.create_task(hub.refresh_unread_bridges())
                await asked.wait()
                hub._apply_change_batch(
                    self._heartbeat_written(2), {("kv_settings", "page:bridge"): {"value_json": json.dumps(self._beat())}}
                )
                answered.set()
                await reading

        asyncio.run(newer_arrives_while_reading())
        self.assertEqual([frame["at"] for frame in page.frames], [self.NOW])

    def test_a_bridge_that_was_gone_before_the_first_read_is_still_said(self):
        hub, bridges = self._hub(ConnectionError())
        page = _CapSession()
        hub.sessions.add(page)  # type: ignore[arg-type]
        hub.answer_hello(page, "g1", 1, bot_id="bot_a")  # type: ignore[arg-type]
        self.assertEqual(self._online(page), [], "nothing is known yet")
        bridges.answer = self._beat(age=60.0)
        asyncio.run(hub.refresh_unread_bridges())
        self.assertEqual(self._online(page), [False])

    def test_a_re_read_that_breaks_does_not_end_the_offline_checks(self):
        hub = types.SimpleNamespace(draining=False, ws_hub=mock.Mock())
        rounds = 0

        async def _re_read() -> None:
            nonlocal rounds
            rounds += 1
            hub.draining = rounds == 2
            raise KeyError("unforeseen")

        hub.ws_hub.refresh_unread_bridges = _re_read
        with mock.patch.object(hub_server, "BRIDGE_LIVENESS_INTERVAL", 0.0), self.assertLogs(hub_server.__name__, "WARNING"):
            asyncio.run(hub_server.HubServer._bridge_liveness_loop(hub))  # type: ignore[arg-type]
        self.assertEqual(hub.ws_hub.check_bridge_liveness.call_count, 2)

    def test_a_page_that_said_hello_before_the_first_read_gets_that_heartbeat(self):
        hub, bridges = self._hub(self._beat(), bot_ids=())
        page = _CapSession()
        hub.sessions.add(page)  # type: ignore[arg-type]
        asyncio.run(hub.handle_state_event(self._ready()))
        self.assertEqual(self._online(page), [True])

    def test_an_unmounted_bot_goes_offline_on_its_pages_only(self):
        hub, _bridges = self._hub(self._beat(), bot_ids=("bot_a", "bot_b"))
        page_a, page_b = _CapSession("bot_a"), _CapSession("bot_b")
        hub.sessions.update((page_a, page_b))  # type: ignore[arg-type]
        hub.remove_bot("bot_a")
        self.assertEqual(self._online(page_a), [False])
        self.assertEqual(self._online(page_b), [True])
        hub.remove_bot("bot_a")
        self.assertEqual(self._online(page_a), [False])

    def test_a_page_of_every_bot_ends_on_one_that_is_still_mounted(self):
        hub, _bridges = self._hub(self._beat(), bot_ids=("bot_a", "bot_b"))
        page = _CapSession()
        page.wants_bot = lambda _bot_id: True  # type: ignore[method-assign]
        hub.sessions.add(page)  # type: ignore[arg-type]
        hub.remove_bot("bot_a")
        self.assertEqual([(f["bot_id"], f["online"]) for f in page.frames], [("bot_a", False), ("bot_b", True)])

    def test_a_frame_for_many_pages_is_encoded_once(self):
        async def scenario() -> None:
            hub = ws_hub.WsHub()
            hub.on_state_event(self._ready())
            hub._cursors["bot_a"].bridge_enabled = True
            hub._cursors["bot_a"].bridge_doc = self._beat()
            pages = [ws_hub.WsSession(hub, f"dev-{n}", asyncio.StreamReader(), mock.Mock()) for n in range(20)]
            for page in pages:
                page.hello_received = True
            hub.sessions.update(pages)
            pushes = {
                "bridge": hub.check_bridge_liveness,
                "delta": lambda: hub.publish_delta("turn", "j1", patch={"title": "进行中"}, bot_id="bot_a"),
                "turn_live": lambda: hub.publish_turn_live("t1", "j1", 0, {"phase": "x"}, bot_id="bot_a"),
                "turn_step": lambda: hub.publish_turn_step("j1", 1, "tool", "ok", {}, topic_id="t1", bot_id="bot_a"),
                "resync_required": lambda: hub.on_state_event(
                    state_bridge.ResyncNotice("bot_a", "cursor_expired", "g1", head_seq=5, min_seq=5)
                ),
                "hub_restarting": hub.broadcast_restarting,
            }
            for kind, push in pushes.items():
                with self.subTest(kind=kind), mock.patch.object(ws_proto, "encode", wraps=ws_proto.encode) as encode:
                    push()
                    self.assertEqual(encode.call_count, 1)
                    self.assertTrue(all(len(page._queue) == 1 for page in pages))
                    self.assertEqual(_sent(pages[0]._queue[0])["t"], kind)
                for page in pages:
                    page._queue.clear()

        asyncio.run(scenario())

    def test_no_loop_over_pages_encodes_for_each(self):
        hub_class = next(
            node for node in ast.parse(Path(ws_hub.__file__).read_text(encoding="utf-8")).body
            if isinstance(node, ast.ClassDef) and node.name == "WsHub"
        )
        loops = [
            node.lineno
            for node in ast.walk(hub_class)
            if isinstance(node, (ast.For, ast.AsyncFor, ast.ListComp, ast.GeneratorExp, ast.SetComp))
            and "self.sessions" in ast.unparse(node.iter if isinstance(node, (ast.For, ast.AsyncFor)) else node.generators[0].iter)
            and "enqueue_json" in ast.unparse(node)
        ]
        self.assertEqual(loops, [], "a frame for every page goes through WsHub._broadcast, which encodes it once")


if __name__ == "__main__":
    unittest.main()
