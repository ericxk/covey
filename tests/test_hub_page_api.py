"""End-to-end and unit tests for Covey 2.0 package-3 direct Hub APIs, WS cursor and localhost pairing.

Covers real-subprocess ``covey-state`` (page DB) + ``covey-hub`` integration: offline 20-op intake and
persistent monotonic ``n`` across hub restart, concurrent idempotency and A5.2/A6#5 validation matrix,
non-contiguous seq replay and empty-replay restart cursor checks, singular entity/step/bridge WS push,
``GET /api/v1/topics/by-number/<n>``, non-blocking startup ``code_hash()`` and ``localhost`` pair URLs.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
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

from covey.hub import (
    config as hub_config,
    http_proto,
    page_inbox,
    protocol,
    server as hub_server,
    state_bridge,
    version as hub_version,
    ws_hub,
    ws_proto,
)
from covey.service import hub_host
from covey.state import client as state_client, place

REPO = Path(__file__).resolve().parents[1]


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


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
            "command": [sys.executable, "-B", str(REPO / "bin" / "covey_bridge.py")],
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
            PYTHONPATH=str(REPO),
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
                str(REPO / "bin" / "covey_state.py"),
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
                str(REPO / "bin" / "covey_hub.py"),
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
                            str(REPO / "bin" / "covey_hub.py"),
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
        sent_a: list[dict] = []
        sent_b: list[dict] = []

        class _CapSession:
            def __init__(self, sink: list[dict]):
                self._sink = sink
                self.hello_received = True

            def wants_bot(self, bid: str) -> bool:
                return bid == "bot_a"

            def wants_delta(self, bid: str, _frame: dict) -> bool:
                return bid == "bot_a"

            def enqueue_json(self, payload: dict) -> bool:
                self._sink.append(payload)
                return True

        sess_a = _CapSession(sent_a)
        sess_b = _CapSession(sent_b)
        hub.sessions.add(sess_a)  # type: ignore[arg-type]
        with mock.patch.object(time, "time", return_value=now_t + 35.0):
            hub.answer_hello(sess_b, "gen-a", 3, bot_id="bot_a")  # type: ignore[arg-type]
        self.assertTrue(any(f.get("t") == "bridge" and f.get("online") is False for f in sent_b))
        hub.check_bridge_liveness(now=now_t + 35.0)
        self.assertTrue(any(f.get("t") == "bridge" and f.get("online") is False for f in sent_a))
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

                srv = hub_server.HubServer(
                    data_home=base / "data",
                    cfg=hub_config.HubConfig(host="127.0.0.1", port=0),
                    ctrl_sock_path=base / "ctrl.sock",
                    tunnel_sock_path=base / "tunnel.sock",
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
            resp_503 = await router.handle(req, ctx_miss)
            assert resp_503 is not None
            self.assertEqual(resp_503.status, 503)
            self.assertEqual(json.loads(resp_503.body)["code"], "hub_unavailable")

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
            resp_409 = await router.handle(req, ctx_diff)
            assert resp_409 is not None
            self.assertEqual(resp_409.status, 409)
            self.assertEqual(json.loads(resp_409.body)["code"], "op_id_conflict")

        asyncio.run(async_checks())


if __name__ == "__main__":
    unittest.main()
