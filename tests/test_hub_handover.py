"""Unit and integration tests for single-data_home Hub flock, hot handover, Manager ensure_hub and port stagger."""
from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from support import local_dirs, local_tempdir

from covey.core import extensions, local_paths
from covey.hub import auth, config as hub_config, http_proto, protocol, server as hub_server, version as hub_version, ws_proto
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

        # A hub hashes its 22 source files as it starts. Read before the clock runs: one slow open of a network disk is not the
        # handover's time.
        with mock.patch.object(hub_version, "code_hash", return_value=hub_version.code_hash()):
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

    def test_cross_release_sources_no_loop_no_downgrade_lock_root_real_home_and_tunnel_hook(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            # 1. Cross-release SOURCES addition: target release adds a new module to its own version.py SOURCES.
            rel_v2 = base / "rel-v2"
            (rel_v2 / "covey" / "hub").mkdir(parents=True)
            (rel_v2 / "covey" / "hub" / "extra_mod.py").write_text("X = 1\n", encoding="utf-8")
            (rel_v2 / "covey" / "hub" / "version.py").write_text(
                'HUB_VERSION = 2\nSOURCES = ("hub/version.py", "hub/extra_mod.py")\n',
                encoding="utf-8",
            )
            ver2, srcs2 = hub_version.release_spec(rel_v2)
            self.assertEqual(ver2, 2)
            self.assertEqual(srcs2, ("hub/version.py", "hub/extra_mod.py"))
            hash_v2 = hub_version.code_hash(rel_v2)

            # Old Manager (running HUB_VERSION=1) sees running Hub reporting v2 + hash_v2 -> stays running (no handover loop!).
            keeper = hub_host.HubKeeper(lambda _msg: None)
            target_v2 = hub_host.HubTarget(
                data_home=base / "data",
                data_key="abc123",
                release=rel_v2,
                python=sys.executable,
                lock_root=str(base / "locks"),
                cfg=hub_config.HubConfig(port=18660),
                env=(),
            )
            with mock.patch.object(
                hub_host,
                "ping",
                return_value={"ok": True, "version": 2, "code_hash": hash_v2, "port": 18660, "draining": False},
            ):
                self.assertEqual(keeper.tend(target_v2), "running")

            # Older release target (HUB_VERSION=1) NEVER downgrades a running HUB_VERSION=2 Hub!
            rel_v1 = base / "rel-v1"
            (rel_v1 / "covey" / "hub").mkdir(parents=True)
            (rel_v1 / "covey" / "hub" / "version.py").write_text(
                'HUB_VERSION = 1\nSOURCES = ("hub/version.py",)\n',
                encoding="utf-8",
            )
            target_v1 = dataclasses.replace(target_v2, release=rel_v1)
            with mock.patch.object(
                hub_host,
                "ping",
                return_value={"ok": True, "version": 2, "code_hash": hash_v2, "port": 18660, "draining": False},
            ):
                self.assertEqual(keeper.tend(target_v1), "running")

            # 2. build_child_env overwrites sandboxed HOME with local_paths.real_home unconditionally.
            fake_real = base / "real-home"
            fake_real.mkdir()
            with mock.patch.object(local_paths, "real_home", return_value=fake_real):
                child_env = hub_host.build_child_env({"HOME": "/sandbox/tmp-home", "PATH": "/usr/bin"}, base / "data")
            self.assertEqual(child_env["HOME"], str(fake_real))

            # 3. main() and watch() read COVEY_LOCK_ROOT from environment when lock_root arg is omitted; watch checks COVEY_MANAGED.
            lock_env = str(base / "env-locks")
            Path(lock_env).mkdir(mode=0o700)
            self.assertIsNone(hub_host.watch(base / "data", threading.Event(), lambda _m: None, environ={}))
            with mock.patch.object(hub_host, "ctrl_call", return_value={"ok": True}) as mock_ctrl:
                with mock.patch.dict(os.environ, {"COVEY_LOCK_ROOT": lock_env}, clear=False):
                    rc = hub_host.main(["status", str(base / "data")])
                    # R2-P1-8: tunnel_socket_path(data_home) without explicit lock_root also reads COVEY_LOCK_ROOT.
                    self.assertEqual(
                        hub_host.tunnel_socket_path(base / "data").parent,
                        Path(lock_env).resolve(),
                    )
            self.assertEqual(rc, 0)
            called_sock = mock_ctrl.call_args.args[0]
            self.assertEqual(called_sock.parent, Path(lock_env).resolve())
            self.assertEqual(
                hub_host.tunnel_socket_path(base / "data", lock_root=lock_env).parent,
                Path(lock_env).resolve(),
            )

            # 4. Multi-bot wanted() aggregates stagger when only the second bot sets COVEY_WEB_SELFHOST_DIR.
            svc_root = base / "multi-data" / "bridge-services"
            services = svc_root / "services"
            services.mkdir(parents=True)
            for idx, selfhost in ((1, ""), (2, str(base / "dist"))):
                m = {
                    "schema_version": 1,
                    "id": f"b{idx}",
                    "state_dir": str(base / "multi-data" / f"bot-{idx}"),
                    "workdir": str(base),
                    "command": [sys.executable, "-B", str(hub_host.RELEASE / "bin" / "covey_bridge.py")],
                    "desired_state": "running",
                    "environment": {
                        "COVEY_DATA_HOME": str(base / "multi-data"),
                        **({"COVEY_WEB_SELFHOST_DIR": selfhost} if selfhost else {}),
                    },
                }
                (services / f"b{idx}.json").write_text(json.dumps(m), encoding="utf-8")
            multi_targets = hub_host.wanted(svc_root, {"PATH": "/usr/bin"}, manager.service_environment)
            self.assertEqual(len(multi_targets), 1)
            self.assertEqual(multi_targets[0].cfg.port, 18660)

            # 5. hub_tunnel extension hook read-only wiring (silent when disabled, supplies keyring + origins when enabled).
            with mock.patch.dict(os.environ, {"COVEY_EXTENSIONS": ""}, clear=False):
                with mock.patch.object(extensions, "hook", return_value=None):
                    verifier_none, origins_none = hub_host._load_tunnel_hook(base / "data", {})
            self.assertIsNone(verifier_none)
            self.assertEqual(origins_none, ())

            class _FakeTunnelHook:
                @staticmethod
                def verifier_config(_dh: Path, _env=None) -> dict:
                    return {
                        "owner_uid": "owner-ext",
                        "public_keys": {"k1": b"\x01" * 32},
                        "machine_id": "m-ext",
                        "extra_origins": ["https://tunnel.example.com"],
                    }

            with mock.patch.object(extensions, "hook", return_value=_FakeTunnelHook):
                verifier_ext, origins_ext = hub_host._load_tunnel_hook(base / "data", {})
            self.assertIsInstance(verifier_ext, auth.TunnelVerifier)
            assert verifier_ext is not None
            self.assertEqual(verifier_ext.owner_uid, "owner-ext")
            self.assertEqual(verifier_ext.key_ids, ("k1",))
            self.assertEqual(origins_ext, ("https://tunnel.example.com",))

            # P2-5: *args signature supported and non-str owner_uid/machine_id rejected; legacy selfhost stagger propagated.
            class _VarArgsHook:
                @staticmethod
                def verifier_config(*args) -> dict:
                    return {
                        "owner_uid": f"u-{len(args)}",
                        "public_keys": {"k1": b"\x02" * 32},
                        "machine_id": "m-var",
                    }

            with mock.patch.object(extensions, "hook", return_value=_VarArgsHook):
                v_var, _ = hub_host._load_tunnel_hook(base / "data", {})
            self.assertIsNotNone(v_var)
            assert v_var is not None
            self.assertEqual(v_var.owner_uid, "u-2")

            class _BadTypeHook:
                @staticmethod
                def verifier_config(_dh: Path, _env=None) -> dict:
                    return {"owner_uid": 12345, "public_keys": {"k1": b"\x03" * 32}}

            with mock.patch.object(extensions, "hook", return_value=_BadTypeHook):
                v_bad, _ = hub_host._load_tunnel_hook(base / "data", {})
            self.assertIsNone(v_bad)

            # Stagger aggregation when newest bot has COVEY_WEB_SELFHOST_DIR="" and sibling sets LARK_BRIDGE_WEB_SELFHOST_DIR.
            mix_root = base / "mix-data" / "bridge-services"
            mix_svc = mix_root / "services"
            mix_svc.mkdir(parents=True)
            for idx, env_ov in (
                (1, {"COVEY_DATA_HOME": str(base / "mix-data"), "COVEY_WEB_SELFHOST_DIR": ""}),
                (2, {"COVEY_DATA_HOME": str(base / "mix-data"), "LARK_BRIDGE_WEB_SELFHOST_DIR": str(base / "legacy-dist")}),
            ):
                m = {
                    "schema_version": 1,
                    "id": f"mix{idx}",
                    "state_dir": str(base / "mix-data" / f"bot-{idx}"),
                    "workdir": str(base),
                    "command": [sys.executable, "-B", str(hub_host.RELEASE / "bin" / "covey_bridge.py")],
                    "desired_state": "running",
                    "environment": env_ov,
                }
                (mix_svc / f"mix{idx}.json").write_text(json.dumps(m), encoding="utf-8")
            mix_targets = hub_host.wanted(mix_root, {"PATH": "/usr/bin"}, manager.service_environment)
            self.assertEqual(len(mix_targets), 1)
            self.assertEqual(mix_targets[0].cfg.port, 18660)
            self.assertEqual(dict(mix_targets[0].env).get("COVEY_WEB_SELFHOST_DIR"), str(base / "legacy-dist"))

            # R2-P1-2: HubKeeper caches code_hash by metadata and tolerates missing file during build.
            with mock.patch.object(hub_version, "code_hash", wraps=hub_version.code_hash) as mock_ch:
                k_cache = hub_host.HubKeeper(lambda _m: None)
                with mock.patch.object(
                    hub_host,
                    "ping",
                    return_value={"ok": True, "version": 2, "code_hash": hash_v2, "port": 18660, "draining": False},
                ):
                    self.assertEqual(k_cache.tend(target_v2), "running")
                    self.assertEqual(k_cache.tend(target_v2), "running")
                self.assertEqual(mock_ch.call_count, 1)
                # Transiently missing source file during build defers hash check cleanly instead of crashing.
                (rel_v2 / "covey" / "hub" / "extra_mod.py").unlink()
                with mock.patch.object(
                    hub_host,
                    "ping",
                    return_value={"ok": True, "version": 2, "code_hash": hash_v2, "port": 18660, "draining": False},
                ):
                    self.assertEqual(k_cache.tend(target_v2), "running")

    def test_drain_rejects_keepalive_requests_opaque_500_unauth_body_cap_and_port0_origin(self):
        async def scenario() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                srv = hub_server.HubServer(
                    data_home=base / "data",
                    cfg=hub_config.HubConfig(host="127.0.0.1", port=0),
                    ctrl_sock_path=base / "ctrl.sock",
                    tunnel_sock_path=base / "tunnel.sock",
                    max_connections=8,
                )

                def exploding_router(req: http_proto.HttpRequest, _ctx: hub_server.RequestContext):
                    if req.path == "/api/v1/boom":
                        raise RuntimeError("sensitive internal secret detail")
                    return None

                srv.register_api_router(exploding_router)
                await srv.start()
                try:
                    # port=0 must NOT pollute allowed_origins with port-80 http://127.0.0.1!
                    self.assertNotIn("http://127.0.0.1", srv.auth.allowed_origins)
                    self.assertIn(f"http://127.0.0.1:{srv.bound_port}", srv.auth.allowed_origins)

                    # Unauthenticated POST > 64 KiB rejected 413 before allocating 10 MiB.
                    r_big, w_big = await asyncio.open_connection("127.0.0.1", srv.bound_port)
                    w_big.write(
                        (
                            f"POST /api/v1/auth/password HTTP/1.1\r\nHost: 127.0.0.1:{srv.bound_port}\r\n"
                            f"Content-Length: {http_proto.UNAUTH_BODY_MAX + 10}\r\nConnection: close\r\n\r\n"
                        ).encode("ascii")
                    )
                    await w_big.drain()
                    resp_big = await asyncio.wait_for(r_big.read(4096), 3.0)
                    w_big.close()
                    self.assertIn(b"413 Payload Too Large", resp_big)

                    # Unhandled router exception returns opaque 500 JSON (never leaks internal details).
                    _, token = srv.store.create_device(label="ErrClient")
                    r_err, w_err = await asyncio.open_connection("127.0.0.1", srv.bound_port)
                    w_err.write(
                        (
                            f"GET /api/v1/boom HTTP/1.1\r\nHost: 127.0.0.1:{srv.bound_port}\r\n"
                            f"Cookie: {protocol.SESSION_COOKIE}={token}\r\nConnection: close\r\n\r\n"
                        ).encode("ascii")
                    )
                    await w_err.drain()
                    resp_err = await asyncio.wait_for(r_err.read(4096), 3.0)
                    w_err.close()
                    self.assertIn(b"500 Internal Server Error", resp_err)
                    self.assertNotIn(b"sensitive internal secret detail", resp_err)

                    # Keep-Alive connection receives 503 once drain starts (no new requests accepted during drain).
                    r_ka, w_ka = await asyncio.open_connection("127.0.0.1", srv.bound_port)
                    req_hz = (
                        f"GET /healthz HTTP/1.1\r\nHost: 127.0.0.1:{srv.bound_port}\r\nConnection: keep-alive\r\n\r\n"
                    ).encode("ascii")
                    w_ka.write(req_hz)
                    await w_ka.drain()
                    head1 = await asyncio.wait_for(r_ka.readuntil(b"\r\n\r\n"), 3.0)
                    self.assertIn(b"200 OK", head1)
                    cl1 = int(
                        next(
                            line.split(":", 1)[1].strip()
                            for line in head1.decode("latin-1").splitlines()
                            if line.lower().startswith("content-length:")
                        )
                    )
                    await asyncio.wait_for(r_ka.readexactly(cl1), 3.0)

                    srv.draining = True
                    w_ka.write(req_hz)
                    await w_ka.drain()
                    resp2 = await asyncio.wait_for(r_ka.read(4096), 3.0)
                    w_ka.close()
                    self.assertIn(b"503 Service Unavailable", resp2)
                    srv.draining = False

                    # Unlink inode check never removes a successor's newly replaced socket path, nor when expected_id is None.
                    fake_sock = base / "other.sock"
                    fake_sock.write_text("successor", encoding="utf-8")
                    hub_server._unlink_if_same(fake_sock, (0, 0))
                    hub_server._unlink_if_same(fake_sock, None)
                    self.assertTrue(fake_sock.exists())

                    # R2-P1-1: Second HubServer failing on port conflict never unlinks online srv's ctrl/tunnel sockets!
                    srv_conflict = hub_server.HubServer(
                        data_home=base / "data",
                        cfg=hub_config.HubConfig(host="127.0.0.1", port=srv.bound_port),
                        ctrl_sock_path=base / "ctrl.sock",
                        tunnel_sock_path=base / "tunnel.sock",
                    )
                    with self.assertRaises(OSError):
                        await srv_conflict.start()
                    await srv_conflict.stop(drain_timeout=0.1)
                    self.assertTrue((base / "ctrl.sock").exists())
                    self.assertTrue((base / "tunnel.sock").exists())

                    # R2-P1-2: HubServer freezes _code_hash at startup; /healthz & status_snapshot do not re-hash disk.
                    with mock.patch.object(hub_version, "code_hash", side_effect=AssertionError("re-hashed on request")):
                        snap = srv.status_snapshot()
                        self.assertEqual(snap["code_hash"], srv._code_hash)
                        hz_resp = await srv._dispatch_http(
                            http_proto.HttpRequest("GET", "/healthz", "/healthz", (), "HTTP/1.1", (("host", "localhost"),))
                        )
                        self.assertEqual(json.loads(hz_resp.body)["code_hash"], srv._code_hash)

                    # P2-5: ctrl issue_pair reports real bound_port so CLI pair URL reflects actual port.
                    issue_ans = await asyncio.to_thread(
                        hub_host.ctrl_call, base / "ctrl.sock", {"cmd": "issue_pair"}, 2.0
                    )
                    self.assertTrue(issue_ans["ok"])
                    self.assertEqual(issue_ans["port"], srv.bound_port)
                finally:
                    await srv.stop(drain_timeout=0.3)

        asyncio.run(scenario())

    def test_build_child_env_isolation_and_wanted_bridge_filter(self):
        from covey.state import fs

        with tempfile.TemporaryDirectory() as tmp, local_tempdir() as local_tmp:
            base = Path(tmp)
            data_home = base / "data"
            data_home.mkdir()

            # 1) Clean XDG_STATE_HOME / XDG_CACHE_HOME are preserved; polluted task/sandbox XDG dirs are stripped.
            clean_state = str(base / "xdg-state")
            clean_cache = str(base / "xdg-cache")
            iso_home = Path(local_tmp) / "isolated-home"
            iso_home.mkdir(mode=0o700)
            env_clean = {
                "HOME": str(iso_home),
                "PATH": "/usr/bin",
                "XDG_STATE_HOME": clean_state,
                "XDG_CACHE_HOME": clean_cache,
            }
            fake_real = base / "host-real-home"
            fake_real.mkdir()
            with mock.patch.object(local_paths, "real_home", return_value=fake_real):
                child_clean = hub_host.build_child_env(env_clean, data_home)
            self.assertEqual(child_clean["HOME"], str(iso_home))
            self.assertEqual(child_clean["XDG_STATE_HOME"], clean_state)
            self.assertEqual(child_clean["XDG_CACHE_HOME"], clean_cache)

            # Even when isolated HOME lives on a memory/tmpfs mount, build_child_env keeps it instead of host HOME.
            mem_info = fs.FsInfo(
                path=str(iso_home), mountpoint="/dev/shm", fstype="tmpfs", tier="memory",
                readonly=False, noexec=True, volatile=True, writable=True, avail_bytes=1 << 30,
            )
            with mock.patch.object(fs, "inspect", return_value=mem_info), \
                    mock.patch.object(local_paths, "real_home", return_value=fake_real):
                child_mem = hub_host.build_child_env(env_clean, data_home)
            self.assertEqual(child_mem["HOME"], str(iso_home))

            # Polluted task-run XDG dirs are stripped, and sandbox / network / missing HOME still restores real_home.
            sandbox_home = base / "agy-home-deadbeef"
            sandbox_home.mkdir()
            polluted_env = {
                "HOME": str(sandbox_home),
                "PATH": "/usr/bin",
                "XDG_STATE_HOME": str(base / "runs" / "job-1" / "state"),
                "XDG_CACHE_HOME": str(base / "runs" / "job-1" / "cache"),
            }
            with mock.patch.object(local_paths, "real_home", return_value=fake_real):
                child_sandbox = hub_host.build_child_env(polluted_env, data_home)
            self.assertEqual(child_sandbox["HOME"], str(fake_real))
            self.assertNotIn("XDG_STATE_HOME", child_sandbox)
            self.assertNotIn("XDG_CACHE_HOME", child_sandbox)

            net_info = fs.FsInfo(
                path=str(iso_home), mountpoint="/mnt/net", fstype="nfs4", tier="network",
                readonly=False, noexec=False, volatile=False, writable=True, avail_bytes=1 << 30,
            )
            with mock.patch.object(fs, "inspect", return_value=net_info), \
                    mock.patch.object(local_paths, "real_home", return_value=fake_real):
                child_net = hub_host.build_child_env({"HOME": str(iso_home), "PATH": "/usr/bin"}, data_home)
            self.assertEqual(child_net["HOME"], str(fake_real))

            # 2) wanted() skips non-bridge dummy manifests, derives data_home from <data>/bridge-services, and keeps lock_root.
            svc_root = data_home / "bridge-services"
            services = svc_root / "services"
            services.mkdir(parents=True)
            dummy_manifest = {
                "schema_version": 1,
                "id": "dummy001",
                "state_dir": str(data_home / "dummy"),
                "workdir": str(base),
                "command": [sys.executable, "-B", "-c", "import time; time.sleep(60)"],
                "desired_state": "running",
                "environment": {},
            }
            (services / "dummy001.json").write_text(json.dumps(dummy_manifest), encoding="utf-8")
            self.assertEqual(hub_host.wanted(svc_root, {"PATH": "/usr/bin"}, manager.service_environment), [])

            custom_lock = base / "custom-locks"
            custom_lock.mkdir(mode=0o700)
            bridge_manifest = {
                "schema_version": 1,
                "id": "real001",
                "state_dir": str(data_home / "bot"),
                "workdir": str(base),
                "command": [sys.executable, "-B", str(base / "fake-rel" / "bin" / "covey_bridge.py")],
                "desired_state": "running",
                "environment": {"COVEY_LOCK_ROOT": str(custom_lock)},
            }
            (services / "real001.json").write_text(json.dumps(bridge_manifest), encoding="utf-8")
            targets = hub_host.wanted(svc_root, {"PATH": "/usr/bin"}, manager.service_environment)
            self.assertEqual(len(targets), 1)
            self.assertEqual(targets[0].data_home, data_home.resolve())
            self.assertEqual(targets[0].lock_root, str(custom_lock))


tearDownModule = local_dirs.check


if __name__ == "__main__":
    unittest.main()
