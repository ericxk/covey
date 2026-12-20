"""Unit and integration tests for single-data_home Hub flock, hot handover, Manager ensure_hub and port stagger."""
from __future__ import annotations

import asyncio
import json
import os
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from covey.hub import config as hub_config, http_proto, protocol, server as hub_server, ws_proto
from covey.service import hub_host, manager


class HubHotHandoverAndLockTest(unittest.TestCase):
    def test_hot_handover_drain_broadcasts_restarting_releases_port_and_hands_over(self):
        async def scenario() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                data_home = base / "data"
                lock_dir = base / "locks"
                lock_dir.mkdir(mode=0o700)
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                    probe.bind(("127.0.0.1", 0))
                    port = int(probe.getsockname()[1])

                # Start Hub #1 holding the per-data_home flock.
                lock1 = hub_host.acquire_instance_lock(data_home, lock_root=lock_dir, handover_wait=0.0)
                self.assertIsNotNone(lock1)
                assert lock1 is not None
                lock2: hub_host.InstanceLock | None = None
                srv1 = hub_server.HubServer(
                    data_home=data_home,
                    cfg=hub_config.HubConfig(host="127.0.0.1", port=port),
                    ctrl_sock_path=hub_host.ctrl_socket_path(data_home, lock_dir),
                    tunnel_sock_path=hub_host.tunnel_socket_path(data_home, lock_dir),
                )
                srv2: hub_server.HubServer | None = None
                try:
                    self.assertEqual(stat.S_IMODE(os.fstat(lock1.fd).st_mode), 0o600)
                    inflight_started = asyncio.Event()
                    release_inflight = asyncio.Event()

                    async def slow_router(req: http_proto.HttpRequest, _ctx: hub_server.RequestContext):
                        if req.path == "/api/v1/slow":
                            inflight_started.set()
                            await release_inflight.wait()
                            return http_proto.json_response(200, {"drained": True})
                        return None

                    srv1.register_api_router(slow_router)
                    await srv1.start()

                    origin = f"http://127.0.0.1:{port}"
                    _, token = srv1.store.create_device(label="HandoverClient")
                    cookie = f"{protocol.SESSION_COOKIE}={token}"

                    # 1) Duplicate spawn while Hub #1 is healthy loses flock immediately (returns None -> exit 0).
                    dup = hub_host.acquire_instance_lock(data_home, lock_root=lock_dir, handover_wait=1.0)
                    self.assertIsNone(dup)
                    loser_rc = await hub_host.serve_async(data_home, lock_root=lock_dir, handover_wait=0.5)
                    self.assertEqual(loser_rc, 0)

                    # 2) Open one live WS client and one in-flight HTTP request against Hub #1.
                    ws_r, ws_w = await asyncio.open_connection("127.0.0.1", port)
                    key = ws_proto.make_client_key()
                    ws_w.write(
                        (
                            f"GET {protocol.WS_PATH} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
                            f"Origin: {origin}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n"
                            f"Cookie: {cookie}\r\n\r\n"
                        ).encode("ascii")
                    )
                    await ws_w.drain()
                    ws_head = await asyncio.wait_for(ws_r.readuntil(b"\r\n\r\n"), 3.0)
                    self.assertIn(b"101 Switching Protocols", ws_head)

                    http_r, http_w = await asyncio.open_connection("127.0.0.1", port)
                    http_w.write(
                        f"GET /api/v1/slow HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
                        f"Cookie: {cookie}\r\nConnection: close\r\n\r\n".encode("ascii")
                    )
                    await http_w.drain()
                    await asyncio.wait_for(inflight_started.wait(), 3.0)

                    # 3) Send drain over 0600 ctrl UDS!
                    t0 = time.monotonic()
                    drain_ans = await asyncio.to_thread(
                        hub_host.request_drain,
                        data_home,
                        lock_root=lock_dir,
                        grace_seconds=30,
                        drain_timeout=2.5,
                        reason="upgrade",
                    )
                    self.assertTrue(drain_ans["ok"])
                    self.assertTrue(drain_ans["draining"])

                    # WS client receives hub_restarting(grace_seconds=30) immediately.
                    op1, body1 = await asyncio.wait_for(ws_proto.read_message(ws_r, require_masked=False), 3.0)
                    self.assertEqual(op1, ws_proto.TEXT)
                    notice = json.loads(body1.decode("utf-8"))
                    self.assertEqual(notice["t"], "hub_restarting")
                    self.assertEqual(notice["grace_seconds"], 30)

                    # Listening port is ALREADY closed (not waiting on wait_closed!) while in-flight HTTP finishes.
                    release_inflight.set()
                    http_reply = await asyncio.wait_for(http_r.read(), 3.0)
                    http_w.close()
                    self.assertIn(b"200 OK", http_reply)
                    self.assertIn(b'"drained":true', http_reply)

                    # WS client receives Close 1001 as Hub #1 finishes drain.
                    op2, body2 = await asyncio.wait_for(ws_proto.read_message(ws_r, require_masked=False), 3.0)
                    self.assertEqual(op2, ws_proto.CLOSE)
                    code, _ = ws_proto.decode_close(body2)
                    self.assertEqual(code, protocol.WS_CLOSE_GOING_AWAY)
                    ws_w.close()

                    await asyncio.wait_for(srv1.stopped.wait(), 3.0)
                    lock1.close()

                    # 4) Hub #2 acquires flock and binds the exact same port with SO_REUSEADDR within 2 seconds!
                    lock2 = hub_host.acquire_instance_lock(data_home, lock_root=lock_dir, handover_wait=5.0)
                    self.assertIsNotNone(lock2)
                    assert lock2 is not None
                    srv2 = hub_server.HubServer(
                        data_home=data_home,
                        cfg=hub_config.HubConfig(host="127.0.0.1", port=port),
                        ctrl_sock_path=hub_host.ctrl_socket_path(data_home, lock_dir),
                        tunnel_sock_path=hub_host.tunnel_socket_path(data_home, lock_dir),
                    )
                    await srv2.start()
                    elapsed = time.monotonic() - t0
                    self.assertLess(elapsed, 2.5)
                    ping2 = await asyncio.to_thread(hub_host.ping, data_home, lock_root=lock_dir)
                    self.assertTrue(ping2["ok"])
                    self.assertEqual(ping2["port"], port)
                finally:
                    if not srv1.stopped.is_set():
                        await srv1.stop(drain_timeout=0.3)
                    if srv2 is not None and not srv2.stopped.is_set():
                        await srv2.stop(drain_timeout=0.3)
                    lock1.close()
                    if lock2 is not None:
                        lock2.close()

        asyncio.run(scenario())

    def test_single_hub_per_data_home_stagger_ports_and_exit_0_no_backoff(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            data_home = base / "shared-data"
            svc_root = data_home / "bridge-services"
            services = svc_root / "services"
            services.mkdir(parents=True)

            # Two running bots sharing the same <data_home> with COVEY_WEB_SELFHOST_DIR set.
            for idx in (1, 2):
                manifest = {
                    "schema_version": 1,
                    "id": f"bot{idx:021d}",
                    "state_dir": str(data_home / f"bot-{idx}"),
                    "workdir": str(base),
                    "command": [sys.executable, "-B", str(hub_host.RELEASE / "bin" / "covey_bridge.py")],
                    "desired_state": "running",
                    "environment": {
                        "COVEY_DATA_HOME": str(data_home),
                        "COVEY_WEB_SELFHOST_DIR": str(base / "dist-selfhost"),
                    },
                }
                (services / f"bot{idx}.json").write_text(json.dumps(manifest), encoding="utf-8")

            targets = hub_host.wanted(svc_root, {"HOME": str(base), "PATH": os.environ.get("PATH", "")}, manager.service_environment)
            # Single HubTarget shared across both bots!
            self.assertEqual(len(targets), 1)
            target = targets[0]
            self.assertEqual(target.data_home, data_home.resolve())
            # Transition stagger defaults to 18660 / 18453 when COVEY_WEB_SELFHOST_DIR is set.
            self.assertEqual(target.cfg.port, 18660)
            self.assertEqual(target.cfg.public_port, 18453)

            # Without COVEY_WEB_SELFHOST_DIR, defaults revert to 18650 / 18443.
            cfg_plain = hub_host.resolve_hub_config({})
            self.assertEqual(cfg_plain.port, 18650)
            self.assertEqual(cfg_plain.public_port, 18443)

            # Explicit COVEY_HUB_PORT overrides stagger.
            cfg_explicit = hub_host.resolve_hub_config(
                {"COVEY_WEB_SELFHOST_DIR": "/absolute/dist", "COVEY_HUB_PORT": "19123"}
            )
            self.assertEqual(cfg_explicit.port, 19123)

            # Hub launch uses python3 -B (no -s/-I), preserves HOME and sets start_new_session=True.
            captured: dict[str, object] = {}

            class _FakeProc:
                pid = 424242

                def wait(self):
                    return 0

            def fake_popen(argv, **kwargs):
                captured["argv"] = argv
                captured["kwargs"] = kwargs
                return _FakeProc()

            with mock.patch.object(subprocess, "Popen", side_effect=fake_popen):
                proc = hub_host.launch(target)
            self.assertEqual(proc.pid, 424242)
            argv = captured["argv"]
            kwargs = captured["kwargs"]
            assert isinstance(argv, list) and isinstance(kwargs, dict)
            self.assertEqual(argv[1], "-B")
            self.assertNotIn("-s", argv)
            self.assertNotIn("-I", argv)
            self.assertTrue(kwargs["start_new_session"])
            self.assertIn("HOME", kwargs["env"])

            # Exit code 0 (flock race loser) does NOT increment failures or set retry_at backoff!
            logs: list[str] = []
            keeper = hub_host.HubKeeper(logs.append)
            keeper.child = _FakeProc()  # type: ignore[assignment]
            keeper._reap(keeper.child, time.monotonic())  # type: ignore[arg-type]
            self.assertEqual(keeper.failures, 0)
            self.assertEqual(keeper.retry_at, 0.0)

            # Manager.ensure_hub deduplicates to one HubKeeper for the shared data_home.
            mgr = manager.Manager(svc_root)
            with mock.patch.object(hub_host.HubKeeper, "tend", return_value="running") as mock_tend:
                mgr.ensure_hub()
            self.assertEqual(len(mgr.hub_keepers), 1)
            self.assertEqual(mock_tend.call_count, 1)


if __name__ == "__main__":
    unittest.main()
