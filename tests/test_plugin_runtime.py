"""Integration tests for NDJSON bidirectional RPC, subprocess supervisor, multi-step auth flow and PluginManager."""
from __future__ import annotations

import io
import json
import os
import shutil
import signal
import sys
import threading
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest import mock

from support import local_dirs

from covey.app.plugins import auth_flow, manager, supervisor
from covey.core import plugin_logs, plugin_manifest, plugin_market, plugin_rpc, plugin_secrets, plugin_store
from covey.core.process import process_identity


FAKE_PLUGIN_SCRIPT = textwrap.dedent(
    """\
    import json
    import os
    import subprocess
    import sys
    import time

    behavior = json.loads(os.environ.get("FAKE_BEHAVIOR_JSON", "{}") or "{}")
    mode = behavior.get("mode", "normal")
    if mode == "exit_immediately":
        sys.exit(int(behavior.get("exit_code", 1)))
    if mode == "block_stdin":
        # Never read stdin; stay alive so host write buffer fills up and triggers write_timeout.
        time.sleep(30)
        sys.exit(0)

    grandchild = None
    if mode == "spawn_grandchild":
        grandchild = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        pid_file = behavior.get("grandchild_pid_file")
        if pid_file:
            with open(pid_file, "w", encoding="utf-8") as fh:
                fh.write(str(grandchild.pid))

    auth_polls = 0
    qr_refreshes = 0
    config_updates = []
    resumed_events = []

    def send(obj):
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\\n")
        sys.stdout.flush()

    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        msg = json.loads(line)
        method = msg.get("method")
        rid = msg.get("id")
        params = msg.get("params") or {}

        if method == "shutdown":
            break
        if method == "config.update":
            config_updates.append(params)
            continue
        if method == "connection.resumed":
            resumed_events.append(params)
            continue

        if method == "initialize":
            if mode == "hang_init":
                time.sleep(30)
            if mode == "fail_init":
                send({"jsonrpc": "2.0", "id": rid, "result": {"ok": False}})
                continue
            if mode == "emit_oversized_then_ok":
                sys.stdout.write("x" * (4 * 1024 * 1024 + 128) + "\\n")
                sys.stdout.flush()
            sys.stderr.write(f"plugin boot secret={params.get('secrets', {}).get('api_key', '')}\\n")
            sys.stderr.flush()
            init_result = {
                "ok": True,
                "version": params.get("version", "1.0.0"),
                "capabilities": ["status", "auth"],
                "auth_state": behavior.get("init_auth_state", "ready"),
            }
            if "init_auth_tracks" in behavior:
                init_result["auth_tracks"] = behavior["init_auth_tracks"]
            send({"jsonrpc": "2.0", "id": rid, "result": init_result})
            async_tracks = behavior.get("async_auth_tracks")
            if isinstance(async_tracks, list):
                import threading as _th
                delay_s = float(behavior.get("async_auth_delay", 0.05))
                def _push_async():
                    time.sleep(delay_s)
                    send({"jsonrpc": "2.0", "method": "auth.status", "params": {"tracks": async_tracks}})
                _th.Thread(target=_push_async, daemon=True).start()
            if mode == "crash_after_init":
                time.sleep(0.15)
                sys.exit(int(behavior.get("exit_code", 2)))
            continue

        if method == "ping":
            if mode == "hang_ping":
                time.sleep(30)
            send({"jsonrpc": "2.0", "id": rid, "result": {"pong": True}})
            continue

        if method == "echo":
            send({"jsonrpc": "2.0", "id": rid, "result": {"echo": params, "updates": len(config_updates), "resumed": len(resumed_events)}})
            continue

        if method == "env_snapshot":
            keys = ("TMPDIR", "TMP", "TEMP", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "COVEY_PLUGIN_CACHE_DIR", "HOME")
            send({"jsonrpc": "2.0", "id": rid, "result": {k: os.environ.get(k, "") for k in keys}})
            continue

        if method == "trigger_host_callback":
            send({"jsonrpc": "2.0", "method": "channel.receive", "params": {"text": "hello-from-plugin"}})
            send({"jsonrpc": "2.0", "id": "p-1", "method": "host.whoami", "params": {"ask": 1}})
            # Read host's reply to p-1 before finishing trigger_host_callback.
            reply_raw = sys.stdin.readline()
            reply = json.loads(reply_raw) if reply_raw else {}
            send({"jsonrpc": "2.0", "id": rid, "result": {"host_reply": reply.get("result")}})
            continue

        if method == "fail_with_code":
            send({
                "jsonrpc": "2.0",
                "id": rid,
                "error": {
                    "code": int(params.get("code", -32005)),
                    "message": str(params.get("message", "err")),
                    "data": params.get("data") or {},
                },
            })
            continue

        if method == "emit_auth_status":
            send({"jsonrpc": "2.0", "method": "auth.status", "params": {"tracks": params.get("tracks") or []}})
            send({"jsonrpc": "2.0", "id": rid, "result": {"ok": True}})
            continue

        if method == "exit_auth":
            send({"jsonrpc": "2.0", "id": rid, "result": {"bye": True}})
            sys.exit(3)

        if method == "settings.check":
            secret_val = (params.get("secrets") or {}).get("api_key", "")
            if params.get("config", {}).get("reply_prefix") == "BAD":
                send({"jsonrpc": "2.0", "id": rid, "result": {"ok": False, "message": f"upstream rejected key={secret_val}"}})
            else:
                send({"jsonrpc": "2.0", "id": rid, "result": {"ok": True, "message": "ok"}})
            continue

        if method == "auth.start":
            auth_polls = 0
            qr_refreshes = 0
            flow = behavior.get("auth_flow", "wechat_pin")
            if flow == "external_bad":
                send({"jsonrpc": "2.0", "id": rid, "result": {"step": "external_verify", "action_url": "https://evil.invalid/check", "instructions": "bad"}})
            elif flow == "external_ok":
                send({"jsonrpc": "2.0", "id": rid, "result": {"step": "external_verify", "action_url": "https://api.example.com/verify", "instructions": "请在浏览器完成验证"}})
            elif flow == "waiting_then_qr":
                send({
                    "jsonrpc": "2.0",
                    "id": rid,
                    "result": {
                        "step": "waiting",
                        "step_id": "loading",
                        "title": "正在打开登录页",
                        "prompt": "正在后台准备二维码",
                        "poll_interval_ms": 1500,
                        "expires_in_seconds": 180,
                    },
                })
            else:
                send({
                    "jsonrpc": "2.0",
                    "id": rid,
                    "result": {
                        "step": "qr",
                        "step_id": "s-qr-0",
                        "qr_url": "https://example.com/qr/initial",
                        "poll_interval_ms": 1500,
                        "expires_in_seconds": 180,
                    },
                })
            continue

        if method == "auth.poll":
            flow = behavior.get("auth_flow", "wechat_pin")
            if flow == "waiting_then_qr":
                auth_polls += 1
                if auth_polls == 1:
                    send({
                        "jsonrpc": "2.0",
                        "id": rid,
                        "result": {
                            "step": "qr",
                            "step_id": "scan",
                            "qr_url": "https://example.com/qr/after-wait",
                            "poll_interval_ms": 1500,
                            "expires_in_seconds": 180,
                        },
                    })
                else:
                    send({"jsonrpc": "2.0", "id": rid, "result": {"step": "succeeded", "account_id": "u-wait", "display_name": "已就绪"}})
                continue
            if flow == "qr_expire_loop":
                if params.get("refresh_qr"):
                    qr_refreshes += 1
                    send({
                        "jsonrpc": "2.0",
                        "id": rid,
                        "result": {
                            "step": "qr",
                            "step_id": f"s-qr-{qr_refreshes}",
                            "qr_url": f"https://example.com/qr/r{qr_refreshes}",
                            "poll_interval_ms": 1500,
                            "expires_in_seconds": 180,
                        },
                    })
                else:
                    send({"jsonrpc": "2.0", "id": rid, "result": {"step": "qr_expired"}})
                continue
            auth_polls += 1
            if auth_polls == 1:
                send({"jsonrpc": "2.0", "id": rid, "result": {"step": "scanned", "step_id": "s-scan", "prompt": "请在微信确认"}})
            else:
                send({
                    "jsonrpc": "2.0",
                    "id": rid,
                    "result": {
                        "step": "pin",
                        "step_id": "s-pin",
                        "title": "输入安全 PIN 码",
                        "prompt": "请输入手机微信上显示的 6 位数字验证码",
                        "input_mode": "numeric",
                        "min_length": 6,
                        "max_length": 6,
                        "attempts_left": 3,
                    },
                })
            continue

        if method == "auth.submit":
            values = params.get("values") or {}
            if "pin" in values and values["pin"] != "654321":
                send({"jsonrpc": "2.0", "id": rid, "result": {"step": "pin", "step_id": "s-pin", "attempts_left": 2, "error": "验证码错误"}})
            else:
                send({
                    "jsonrpc": "2.0",
                    "id": rid,
                    "result": {
                        "step": "succeeded",
                        "account_id": "acct_demo_01",
                        "display_name": "测试账号",
                        "credentials": {"bot_token": "demo_sealed_token_999999"},
                    },
                })
            continue

        if method == "auth.cancel":
            send({"jsonrpc": "2.0", "id": rid, "result": {"ok": True}})
            continue

        send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"unknown method {method}"}})
    """
)


def install_fake_plugin(
    paths: plugin_store.PluginPaths,
    plugin_id: str,
    version: str,
    *,
    activation: str = "on_startup",
    idle_timeout: int = 600,
    script: str = FAKE_PLUGIN_SCRIPT,
    behavior: dict | None = None,
    enabled: bool = True,
    previous_version: str = "",
) -> Path:
    vdir = paths.plugin_version_dir(plugin_id, version)
    vdir.mkdir(parents=True, exist_ok=True)
    # Bake behavior JSON directly inside plugin script so build_plugin_env never needs extra env vars.
    header = f"import os; os.environ['FAKE_BEHAVIOR_JSON'] = {json.dumps(json.dumps(behavior or {}))}\n"
    (vdir / "plugin_main.py").write_text(header + script, encoding="utf-8")
    manifest_data = {
        "manifest_version": 1,
        "id": plugin_id,
        "name": f"测试插件 {plugin_id}",
        "version": version,
        "description": "测试用子进程插件",
        "publisher": "covey-test",
        "homepage": "https://example.com/plugins/" + plugin_id,
        "license": "MIT",
        "official_protocol": True,
        "risk_notice": "",
        "engines": {"covey": ">=0.3.0", "plugin_protocol": 1},
        "runtime": {
            "kind": "python_venv",
            "entry": ["python", "-I", "plugin_main.py"],
            "activation": activation,
            "idle_timeout_seconds": idle_timeout,
            "ready_timeout_seconds": 10,
            "rpc_timeout_seconds": 10,
        },
        "contributes": {
            "channel": {"id": "demo", "display_name": "示例", "connection_provider": "demo_proto", "capabilities": {"format": "plain"}, "yields": []},
            "connector": {"id": "demo-auth", "capabilities": ["status", "auth"], "connection_provider": "demo_proto"},
            "declarative": {"skills": [], "prompts": []},
            "mcp_servers": [],
        },
        "auth": {
            "connection_provider": "demo_proto",
            "mode": "multi_step",
            "supported_steps": ["qr", "scanned", "pin", "external_verify"],
            "requires_login_after_install": False,
        },
        "configuration": {
            "type": "object",
            "properties": {
                "base_url": {
                    "type": "string",
                    "format": "uri",
                    "default": "https://api.example.com",
                    "clears_secrets": ["api_key"],
                },
                "reply_prefix": {"type": "string", "default": ""},
            },
        },
        "secrets": [{"key": "api_key", "title": "接口密钥", "managed_by": "user", "required": False}],
        "settings_check": {"enabled": True, "timeout_seconds": 5},
        "permissions": {
            "network_hosts": ["api.example.com"],
            "local_data": True,
            "connections": ["demo_proto:owner"],
            "write_confirmation": "confirm_always",
            "risk_level": "low",
            "summary": ["本地集成测试插件"],
        },
    }
    (vdir / plugin_manifest.MANIFEST_FILENAME).write_text(json.dumps(manifest_data), encoding="utf-8")
    plugin_store.upsert_installed(
        paths,
        plugin_id,
        {
            "id": plugin_id,
            "name": manifest_data["name"],
            "current_version": version,
            "previous_version": previous_version,
            "origin_market_id": "",
            "source": "local",
            "enabled": enabled,
            "permissions_digest": plugin_manifest.permissions_digest(manifest_data["permissions"]),
            "runtime_kind": "python_venv",
            "activation": activation,
            "official_protocol": True,
            "skipped_versions": [],
        },
    )
    return vdir


class RpcTransportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.paths = plugin_store.resolve_paths(data_home=self.root / "data", state_dir=self.root / "state")
        plugin_store.ensure_layout(self.paths)

    def test_build_plugin_env_strips_bridge_and_secret_vars(self):
        dirty = {
            "PATH": "/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "COVEY_TASK_DIR": "/tmp/task",
            "LARK_BRIDGE_TASK_DIR": "/tmp/old",
            "LARK_BRIDGE_APP_SECRET": "secret1",
            "COVEY_WEB_CONFIG": "/tmp/web.json",
            "COVEY_EXTENSIONS": "foo",
            "COVEY_EXTENSION_PATH": "/tmp/ext",
            "OPENAI_API_KEY": "sk-fake",
            "MY_BOT_TOKEN": "tok-fake",
            "OTHER_SECRET": "sec-fake",
        }
        cleaned = plugin_rpc.build_plugin_env(
            "demo-p", "1.0.0", self.root / "pkg", self.root / "data_p", self.root / "home_p", base_vars=dirty
        )
        self.assertEqual(cleaned["COVEY_PLUGIN_ID"], "demo-p")
        self.assertEqual(cleaned["COVEY_PLUGIN_PROTOCOL"], "1")
        for forbidden in ("COVEY_TASK_DIR", "LARK_BRIDGE_TASK_DIR", "LARK_BRIDGE_APP_SECRET",
                          "COVEY_WEB_CONFIG", "COVEY_EXTENSIONS", "OPENAI_API_KEY", "MY_BOT_TOKEN", "OTHER_SECRET"):
            self.assertNotIn(forbidden, cleaned)

    def test_build_plugin_env_and_context_env_use_short_tmpdir_and_local_xdg_config_home(self):
        import stat
        from covey.core import local_paths

        max_pid = "p" + "x" * 31  # 32-char max plugin ID.
        data_dir = self.paths.plugin_data_dir(max_pid)
        cache_dir = self.paths.plugin_cache_dir(max_pid)
        log_dir = self.paths.plugin_log_dir(max_pid)
        tmp_dir = self.paths.plugin_tmp_dir(max_pid)
        private_home = data_dir / ".home"

        env = plugin_rpc.build_plugin_env(
            max_pid,
            "1.0.0",
            self.root / "pkg",
            data_dir,
            private_home,
            cache_dir=cache_dir,
            log_dir=log_dir,
            tmp_dir=tmp_dir,
        )
        expected_config = str((cache_dir / "config").resolve())
        self.assertEqual(env["XDG_CONFIG_HOME"], expected_config)
        self.assertTrue(Path(expected_config).is_dir())
        self.assertEqual(stat.S_IMODE(os.lstat(expected_config).st_mode), 0o700)
        self.assertNotEqual(Path(expected_config).resolve(), (private_home / ".config").resolve())

        self.assertEqual(env["TMPDIR"], env["TMP"])
        self.assertEqual(env["TMPDIR"], env["TEMP"])
        self.assertEqual(env["TMPDIR"], str(tmp_dir.resolve()))
        self.assertLessEqual(len(os.fsencode(env["TMPDIR"])), local_paths.PLUGIN_TMP_MAX_BYTES)
        self.assertTrue(Path(env["TMPDIR"]).is_dir())
        self.assertEqual(stat.S_IMODE(os.lstat(env["TMPDIR"]).st_mode), 0o700)

        # Even when tmp_dir is omitted and cache_dir/tmp exceeds 58 bytes, plugin_context_env falls back to a short TMPDIR.
        long_cache = self.root / ("nested-long-cache-segment-" * 3) / max_pid
        ctx_env = dict(
            plugin_rpc.plugin_context_env(
                max_pid,
                "1.0.0",
                self.root / "pkg",
                data_dir,
                long_cache,
                log_dir,
                create_dirs=True,
            )
        )
        self.assertEqual(ctx_env["XDG_CONFIG_HOME"], str((long_cache / "config").resolve()))
        self.assertTrue(Path(ctx_env["XDG_CONFIG_HOME"]).is_dir())
        self.assertEqual(ctx_env["TMPDIR"], ctx_env["TMP"])
        self.assertEqual(ctx_env["TMPDIR"], ctx_env["TEMP"])
        self.assertLessEqual(len(os.fsencode(ctx_env["TMPDIR"])), local_paths.PLUGIN_TMP_MAX_BYTES)
        self.assertTrue(Path(ctx_env["TMPDIR"]).is_dir())
        self.assertEqual(stat.S_IMODE(os.lstat(ctx_env["TMPDIR"]).st_mode), 0o700)

        # End-to-end via PluginSupervisor: real 32-char plugin subprocess receives short TMPDIR & local XDG_CONFIG_HOME.
        install_fake_plugin(self.paths, max_pid, "1.0.0", activation="on_call")
        sup = supervisor.PluginSupervisor(self.paths)
        self.addCleanup(sup.stop_all)
        seen = sup.call(max_pid, "env_snapshot", {})
        self.assertEqual(seen["TMPDIR"], str(tmp_dir.resolve()))
        self.assertEqual(seen["TMPDIR"], seen["TMP"])
        self.assertEqual(seen["TMPDIR"], seen["TEMP"])
        self.assertLessEqual(len(os.fsencode(seen["TMPDIR"])), local_paths.PLUGIN_TMP_MAX_BYTES)
        self.assertEqual(seen["XDG_CONFIG_HOME"], expected_config)
        self.assertEqual(seen["XDG_CACHE_HOME"], str(cache_dir.resolve()))
        self.assertEqual(seen["HOME"], str(private_home.resolve()))

    def test_bidirectional_rpc_handshake_gate_error_codes_and_oversized_frame(self):
        vdir = install_fake_plugin(self.paths, "demo-rpc", "1.0.0", behavior={"mode": "emit_oversized_then_ok"})
        ring = plugin_logs.PluginLogRing("demo-rpc", log_path=self.paths.plugin_log_file("demo-rpc"))
        ring.set_secrets(["superSecretKey987"])
        client = plugin_rpc.PluginRpcClient("demo-rpc", log_ring=ring, write_timeout=2.0, rpc_timeout=5.0)
        self.addCleanup(lambda: client.close(shutdown_grace=1.0, term_grace=1.0))

        notifications: list[tuple[str, dict]] = []
        client.set_notification_handler(lambda m, p: notifications.append((m, p)))
        client.set_request_handler(lambda m, p: {"who": "host", "got": p})

        child_env = plugin_rpc.build_plugin_env("demo-rpc", "1.0.0", vdir, self.paths.plugin_data_dir("demo-rpc"), self.root / "h")
        client.start([sys.executable, "-I", "plugin_main.py"], cwd=vdir, env=child_env)

        # Business RPC before initialize must be rejected.
        with self.assertRaisesRegex(plugin_rpc.PluginRpcError, "initialize"):
            client.call("echo", {"x": 1})

        init_resp = client.initialize({"protocol": 1, "version": "1.0.0", "secrets": {"api_key": "superSecretKey987"}})
        self.assertTrue(init_resp["ok"])
        self.assertGreaterEqual(client.oversized_lines, 1)

        # Bidirectional: plugin sends notification + incoming request to host.
        res = client.call("trigger_host_callback", {})
        self.assertEqual(res["host_reply"], {"who": "host", "got": {"ask": 1}})
        self.assertEqual(notifications, [("channel.receive", {"text": "hello-from-plugin"})])

        # Standardized send_uncertain (-32005) and send_not_sent (-32006).
        with self.assertRaises(plugin_rpc.PluginRpcError) as ctx_unc:
            client.call("fail_with_code", {"code": plugin_rpc.ERR_SEND_UNCERTAIN, "message": "timeout"})
        self.assertEqual(ctx_unc.exception.kind, "send_uncertain")
        self.assertEqual(ctx_unc.exception.sent, "unknown")

        with self.assertRaises(plugin_rpc.PluginRpcError) as ctx_not:
            client.call("fail_with_code", {"code": plugin_rpc.ERR_SEND_NOT_SENT, "message": "bad args"})
        self.assertEqual(ctx_not.exception.kind, "send_not_sent")
        self.assertEqual(ctx_not.exception.sent, "no")

        # Secret printed on stderr must be redacted in log ring.
        time.sleep(0.1)
        all_logs = "\n".join(line["text"] for line in ring.tail()["lines"])
        self.assertNotIn("superSecretKey987", all_logs)

    def test_write_timeout_prevents_deadlock_on_full_pipe(self):
        vdir = install_fake_plugin(self.paths, "demo-block", "1.0.0", behavior={"mode": "block_stdin"})
        timeouts: list[str] = []
        client = plugin_rpc.PluginRpcClient("demo-block", write_timeout=0.3, rpc_timeout=1.0)
        client.set_write_timeout_handler(lambda reason: timeouts.append(reason))
        self.addCleanup(lambda: client.close(shutdown_grace=0.5, term_grace=0.5))

        child_env = plugin_rpc.build_plugin_env("demo-block", "1.0.0", vdir, self.paths.plugin_data_dir("demo-block"), self.root / "hb")
        client.start([sys.executable, "-I", "plugin_main.py"], cwd=vdir, env=child_env)
        big_chunk = "A" * 65536
        timed_out = False
        for i in range(64):
            try:
                client.notify("flood", {"i": i, "pad": big_chunk}, timeout=0.3)
            except plugin_rpc.RpcTimeoutError as exc:
                self.assertEqual(exc.kind, "write_timeout")
                timed_out = True
                break
        self.assertTrue(timed_out, "expected bounded write_timeout when child stops reading stdin")
        self.assertTrue(timeouts)

    def test_process_group_shutdown_reaps_grandchild(self):
        pid_file = self.root / "grandchild.pid"
        vdir = install_fake_plugin(
            self.paths,
            "demo-pg",
            "1.0.0",
            behavior={"mode": "spawn_grandchild", "grandchild_pid_file": str(pid_file)},
        )
        client = plugin_rpc.PluginRpcClient("demo-pg", write_timeout=2.0, rpc_timeout=5.0)
        child_env = plugin_rpc.build_plugin_env("demo-pg", "1.0.0", vdir, self.paths.plugin_data_dir("demo-pg"), self.root / "hp")
        client.start([sys.executable, "-I", "plugin_main.py"], cwd=vdir, env=child_env)
        client.initialize({"protocol": 1, "version": "1.0.0"})
        deadline = time.monotonic() + 3.0
        while not pid_file.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(pid_file.exists())
        gc_pid = int(pid_file.read_text(encoding="utf-8").strip())
        self.assertIsNotNone(process_identity(gc_pid))
        self.assertTrue(client.close(shutdown_grace=0.5, term_grace=1.0))
        # Wait briefly for kernel reap; grandchild must be gone.
        reap_deadline = time.monotonic() + 2.0
        while process_identity(gc_pid) is not None and time.monotonic() < reap_deadline:
            time.sleep(0.05)
        self.assertIsNone(process_identity(gc_pid))


class CountingPipe(io.RawIOBase):
    """A pipe's read end that hands out ``data`` and counts the reads made of it; an ``error`` raised once it is read out."""

    def __init__(self, data: bytes, error: BaseException | None = None):
        self.data, self.pos, self.reads, self.error = data, 0, 0, error

    def readable(self):
        return True

    def readinto(self, buffer):
        self.reads += 1
        if self.pos >= len(self.data) and self.error is not None:
            raise self.error
        size = min(len(buffer), len(self.data) - self.pos)
        buffer[:size] = self.data[self.pos:self.pos + size]
        self.pos += size
        return size


class PipeReaderTests(unittest.TestCase):
    """The reader threads read the plugin's pipes through a buffer (a raw pipe's readline() made one read per byte), and
    still split frames, drop an oversized one and settle the waiting calls when the pipe ends."""

    def client(self, stdout=b"", stderr=b"", exit_code=0, error=None):
        ring = plugin_logs.PluginLogRing("demo-buf")
        client = plugin_rpc.PluginRpcClient("demo-buf", log_ring=ring)
        client.process = mock.Mock(stdout=CountingPipe(stdout, error), stderr=CountingPipe(stderr),
                                   wait=mock.Mock(return_value=exit_code), poll=mock.Mock(return_value=exit_code))
        client.set_write_timeout_handler(lambda reason: None)
        return client, ring

    def waiting(self, client, rid):
        event, box = threading.Event(), {}
        client._pending[rid] = (event, box)
        return event, box

    @staticmethod
    def frame(obj) -> bytes:
        return (json.dumps(obj) + "\n").encode()

    def test_many_frames_in_one_chunk_take_a_few_reads(self):
        frames = [self.frame({"jsonrpc": "2.0", "method": "channel.receive", "params": {"i": i, "pad": "x" * 200}})
                  for i in range(100)]
        blob = b"".join(frames) + self.frame({"jsonrpc": "2.0", "id": 1, "result": {"pong": True}})
        client, _ = self.client(blob)
        got = []
        client.set_notification_handler(lambda method, params: got.append(params["i"]))
        event, box = self.waiting(client, 1)
        client._stdout_loop()
        self.assertEqual(got, list(range(100)))
        self.assertTrue(event.is_set())
        self.assertEqual(box["result"], {"pong": True})
        self.assertLess(client.process.stdout.reads, 10, f"{len(blob)} bytes")  # Raw: one read per byte.

    def test_oversized_frame_is_dropped_and_the_next_one_in_the_same_chunk_kept(self):
        big = b"x" * (plugin_rpc.MAX_LINE_BYTES + 128) + b"\n"
        client, ring = self.client(big + self.frame({"jsonrpc": "2.0", "id": 7, "result": {"ok": True}}))
        event, box = self.waiting(client, 7)
        with mock.patch.object(client, "_reply") as replied:
            client._stdout_loop()
        self.assertEqual(client.oversized_lines, 1)
        self.assertEqual(replied.call_args.kwargs["error"][2], {"kind": "line_too_large"})
        self.assertEqual(box, {"result": {"ok": True}})
        self.assertTrue(event.is_set())
        self.assertIn("丢弃超长协议帧", "\n".join(line["text"] for line in ring.tail()["lines"]))

    def test_a_frame_split_across_reads_is_read_whole(self):
        whole = self.frame({"jsonrpc": "2.0", "id": 3, "result": {"text": "回包" * 3000}})
        client, _ = self.client(whole)
        event, box = self.waiting(client, 3)
        client._stdout_loop()
        self.assertEqual(box["result"]["text"], "回包" * 3000)
        self.assertGreater(client.process.stdout.reads, 2)  # More than one buffer's worth: read in pieces, kept together.

    def test_exit_code_settles_the_waiting_calls_and_tells_the_exit_handler(self):
        client, _ = self.client(exit_code=plugin_rpc.EXIT_AUTH)
        exits = []
        client.set_exit_handler(exits.append)
        event, box = self.waiting(client, 5)
        client._stdout_loop()
        self.assertTrue(event.is_set())
        self.assertEqual(box["error"].kind, "auth_expired")
        self.assertEqual(exits, [plugin_rpc.EXIT_AUTH])

    def test_read_error_is_logged_and_settles_the_waiting_calls(self):
        client, ring = self.client(b'{"jsonrpc": "2.0", "method": "half', exit_code=1, error=OSError("pipe broke"))
        event, box = self.waiting(client, 9)
        client._stdout_loop()
        self.assertTrue(event.is_set())
        self.assertEqual(box["error"].kind, "process_exited")
        self.assertIn("stdout 读取异常: OSError: pipe broke", "\n".join(line["text"] for line in ring.tail()["lines"]))

    def test_stderr_lines_go_to_the_log_ring_through_a_buffer(self):
        text = "".join(f"plugin line {i}\n" for i in range(200)).encode()
        client, ring = self.client(stderr=text)
        client._stderr_loop()
        lines = [line["text"] for line in ring.tail(source="plugin")["lines"]]
        self.assertEqual(lines[0], "plugin line 0")
        self.assertEqual(lines[-1], "plugin line 199")
        self.assertLess(client.process.stderr.reads, 5)


class SupervisorAuthManagerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.paths = plugin_store.resolve_paths(data_home=self.root / "data", state_dir=self.root / "state")
        plugin_store.ensure_layout(self.paths)

    def test_on_call_demand_start_idle_reclaim_and_startup_runtime_reconcile(self):
        install_fake_plugin(self.paths, "demo-tool", "1.0.0", activation="on_call", idle_timeout=30)
        sup = supervisor.PluginSupervisor(self.paths, tick_interval=60.0)
        self.addCleanup(lambda: sup.stop_all(total_timeout=3.0))

        # Demand start on first RPC call.
        res = sup.call("demo-tool", "echo", {"k": "v"})
        self.assertEqual(res["echo"], {"k": "v"})
        self.assertEqual(sup.get_managed("demo-tool").snapshot()["status"], "running")

        # Advance virtual time past idle_timeout to trigger idle reclamation.
        managed = sup.get_managed("demo-tool")
        sup.tick_once(now=managed.last_activity_mono + 31.0)
        self.assertEqual(managed.snapshot()["status"], "stopped")
        self.assertFalse(managed.snapshot()["pid_alive"])

        # Simulate dead Bridge leaving status="running" in runtime.json and verify startup reconciliation.
        raw = {
            "schema_version": 1,
            "owner": {"pid": 99999999, "start_ticks": "1", "boot_id": "old-boot"},
            "plugins": {"demo-tool": {"status": "running", "pid_alive": True, "uptime_sec": 42}},
        }
        self.paths.runtime_file.write_text(json.dumps(raw), encoding="utf-8")
        reset = sup.reconcile_runtime_on_startup()
        self.assertEqual(reset, 1)
        reloaded = json.loads(self.paths.runtime_file.read_text(encoding="utf-8"))
        self.assertEqual(reloaded["plugins"]["demo-tool"]["status"], "stopped")
        self.assertFalse(reloaded["plugins"]["demo-tool"]["pid_alive"])

    def test_five_crashes_trip_circuit_breaker_to_error_paused(self):
        install_fake_plugin(self.paths, "demo-crash", "1.0.0", behavior={"mode": "exit_immediately", "exit_code": 2})
        alerts: list[tuple[str, str, str]] = []
        sup = supervisor.PluginSupervisor(
            self.paths,
            crash_window_seconds=600.0,
            circuit_break_crashes=5,
            backoff_schedule=(1, 2, 4),
        )
        sup.set_alert_handler(lambda pid, kind, msg: alerts.append((pid, kind, msg)))
        self.addCleanup(lambda: sup.stop_all(total_timeout=5.0))

        for _ in range(5):
            with self.assertRaises(Exception):
                sup.start_plugin("demo-crash")
        snap = sup.get_managed("demo-crash").snapshot()
        self.assertEqual(snap["status"], "error_paused")
        self.assertTrue(snap["circuit_open"])
        self.assertEqual(snap["crash_count_10m"], 5)
        self.assertTrue(any(kind == "circuit_open" for _, kind, _ in alerts))

        # Circuit open refuses start until reset_circuit().
        with self.assertRaisesRegex(RuntimeError, "熔断"):
            sup.start_plugin("demo-crash")
        sup.reset_circuit("demo-crash")
        self.assertFalse(sup.get_managed("demo-crash").snapshot()["circuit_open"])

    def test_three_strike_kill_and_exit_auth_preserves_config_with_single_alert(self):
        install_fake_plugin(self.paths, "demo-hang", "1.0.0", behavior={"mode": "hang_ping"})
        sup = supervisor.PluginSupervisor(self.paths, ping_interval=1.0, ping_timeout=0.2)
        self.addCleanup(lambda: sup.stop_all(total_timeout=5.0))
        sup.start_plugin("demo-hang")
        managed = sup.get_managed("demo-hang")
        for step in range(1, 4):
            sup.tick_once(now=managed.last_ping_mono + 2.0 * step)
        self.assertFalse(managed.snapshot()["pid_alive"])
        self.assertEqual(managed.snapshot()["status"], "error")

        # Exit code 3 (auth_expired) must preserve config and emit only 1 alert for the current auth_epoch.
        install_fake_plugin(self.paths, "demo-auth-exp", "1.0.0", behavior={"mode": "normal"})
        plugin_store.write_config(self.paths, "demo-auth-exp", {"base_url": "https://api.example.com", "reply_prefix": "keepme"})
        plugin_store.bump_auth_epoch(self.paths, "demo_proto:default", "demo-auth-exp", provider="demo_proto", auth_state="signed_in")
        alerts: list[tuple[str, str, str]] = []
        sup.set_alert_handler(lambda pid, kind, msg: alerts.append((pid, kind, msg)))
        sup.start_plugin("demo-auth-exp")
        sup.call("demo-auth-exp", "exit_auth", {})
        deadline = time.monotonic() + 3.0
        while sup.get_managed("demo-auth-exp").snapshot()["auth_state"] != "expired" and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(sup.get_managed("demo-auth-exp").snapshot()["auth_state"], "expired")
        self.assertEqual(plugin_store.read_config(self.paths, "demo-auth-exp")["reply_prefix"], "keepme")
        auth_alerts = [a for a in alerts if a[1] == "auth_expired"]
        self.assertEqual(len(auth_alerts), 1)
        # Re-triggering within same epoch must NOT duplicate alert.
        sup._mark_connections_expired_and_alert("demo-auth-exp", "repeat")
        self.assertEqual(len([a for a in alerts if a[1] == "auth_expired"]), 1)

    def test_multi_step_wechat_pin_qr_refresh_and_external_verify(self):
        install_fake_plugin(self.paths, "wechat-sim", "1.0.0", behavior={"auth_flow": "wechat_pin"})
        sup = supervisor.PluginSupervisor(self.paths)
        flow = auth_flow.AuthFlowManager(self.paths, sup)
        self.addCleanup(lambda: sup.stop_all(total_timeout=5.0))

        s0 = flow.start("wechat-sim")
        self.assertEqual(s0["state"], "qr")
        self.assertIn("qr_matrix", s0)
        png_bytes = auth_flow.render_qr_png(s0["qr_matrix"])
        self.assertTrue(png_bytes.startswith(b"\x89PNG\r\n\x1a\n"))

        s1 = flow.poll(s0["session_id"])
        self.assertEqual(s1["state"], "scanned")
        s2 = flow.poll(s0["session_id"])
        self.assertEqual(s2["state"], "pin")
        self.assertEqual(s2["input_mode"], "numeric")

        # Wrong PIN stays in pin state with attempts_left decremented; right PIN succeeds & seals credentials.
        s3 = flow.submit(s0["session_id"], {"pin": "000000"})
        self.assertEqual(s3["state"], "pin")
        self.assertEqual(s3["attempts_left"], 2)

        s4 = flow.submit(s0["session_id"], {"pin": "654321"})
        self.assertEqual(s4["state"], "succeeded")
        self.assertNotIn("credentials", s4)
        sealed = plugin_secrets.read_connection_secrets(self.paths, "demo_proto:default")
        self.assertEqual(sealed["bot_token"], "demo_sealed_token_999999")
        conn = plugin_store.get_connection(self.paths, "demo_proto:default")
        self.assertEqual(conn["auth_state"], "signed_in")
        self.assertEqual(conn["auth_epoch"], 1)
        # PIN value must NEVER appear in logs.
        log_dump = "\n".join(line["text"] for line in sup.log_ring("wechat-sim").tail()["lines"])
        self.assertNotIn("654321", log_dump)

        # QR expiry refreshes up to 3 times then transitions to expired.
        install_fake_plugin(self.paths, "qr-loop", "1.0.0", behavior={"auth_flow": "qr_expire_loop"})
        q0 = flow.start("qr-loop")
        for expected in (1, 2, 3):
            q_next = flow.poll(q0["session_id"])
            self.assertEqual(q_next["state"], "qr")
            self.assertEqual(q_next["qr_refresh_count"], expected)
        q_end = flow.poll(q0["session_id"])
        self.assertEqual(q_end["state"], "expired")

        # External verify URL outside permissions.network_hosts must be rejected.
        install_fake_plugin(self.paths, "ext-bad", "1.0.0", behavior={"auth_flow": "external_bad"})
        with self.assertRaisesRegex(auth_flow.AuthFlowError, "白名单"):
            flow.start("ext-bad")

        # Waiting step stays credential-free without QR matrix and advances cleanly to QR then succeeded.
        install_fake_plugin(self.paths, "wait-sim", "1.0.0", behavior={"auth_flow": "waiting_then_qr"})
        w0 = flow.start("wait-sim", connection_id="demo_proto:wait")
        self.assertEqual(w0["state"], "waiting")
        self.assertEqual(w0["title"], "正在打开登录页")
        self.assertEqual(w0["prompt"], "正在后台准备二维码")
        self.assertNotIn("qr_matrix", w0)
        w1 = flow.poll(w0["session_id"])
        self.assertEqual(w1["state"], "qr")
        self.assertIn("qr_matrix", w1)
        w2 = flow.poll(w0["session_id"])
        self.assertEqual(w2["state"], "succeeded")

    def test_multi_track_auth_tracks_sync_and_secondary_expiry_keeps_primary_running(self):
        vdir = install_fake_plugin(
            self.paths,
            "demo-multitrack",
            "1.0.0",
            behavior={
                "init_auth_state": "signed_out",
                "init_auth_tracks": [
                    {"track_id": "primary_web", "state": "signed_in"},
                    {"track_id": "secondary_ro", "state": "signed_out"},
                ],
            },
        )
        mpath = vdir / plugin_manifest.MANIFEST_FILENAME
        manifest_data = json.loads(mpath.read_text(encoding="utf-8"))
        manifest_data["auth"]["tracks"] = [
            {"id": "primary_web", "label": "网页主轨", "connection_provider": "demo_proto", "unofficial": True},
            {"id": "secondary_ro", "label": "只读副轨", "connection_provider": "demo_ro", "optional": True},
        ]
        manifest_data["permissions"]["connections"] = ["demo_proto", "demo_ro"]
        mpath.write_text(json.dumps(manifest_data), encoding="utf-8")

        plugin_store.bump_auth_epoch(self.paths, "demo_proto:default", "demo-multitrack", provider="demo_proto", auth_state="signed_in")
        plugin_store.bump_auth_epoch(self.paths, "demo_ro:default", "demo-multitrack", provider="demo_ro", auth_state="signed_in")

        sup = supervisor.PluginSupervisor(self.paths)
        self.addCleanup(lambda: sup.stop_all(total_timeout=5.0))
        snap = sup.start_plugin("demo-multitrack")
        self.assertEqual(snap["status"], "running")
        self.assertEqual(snap["auth_tracks"], {"primary_web": "signed_in", "secondary_ro": "signed_out"})

        # Secondary track ERR_AUTH_EXPIRED must NOT flip primary_web or stand down the plugin.
        with self.assertRaises(plugin_rpc.PluginRpcError):
            sup.call(
                "demo-multitrack",
                "fail_with_code",
                {"code": plugin_rpc.ERR_AUTH_EXPIRED, "message": "副轨过期", "data": {"track_id": "secondary_ro"}},
            )
        after_sec = sup.get_managed("demo-multitrack").snapshot()
        self.assertEqual(after_sec["status"], "running")
        self.assertEqual(after_sec["auth_tracks"]["primary_web"], "signed_in")
        self.assertEqual(after_sec["auth_tracks"]["secondary_ro"], "expired")
        self.assertEqual(plugin_store.get_connection(self.paths, "demo_proto:default")["auth_state"], "signed_in")
        self.assertEqual(plugin_store.get_connection(self.paths, "demo_ro:default")["auth_state"], "expired")

        # auth.status notification syncs track states into snapshot().
        sup.call(
            "demo-multitrack",
            "emit_auth_status",
            {"tracks": [{"track_id": "primary_web", "state": "signed_in"}, {"track_id": "secondary_ro", "state": "signed_in"}]},
        )
        deadline = time.monotonic() + 3.0
        while sup.get_managed("demo-multitrack").snapshot()["auth_tracks"].get("secondary_ro") != "signed_in" and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(sup.get_managed("demo-multitrack").snapshot()["auth_tracks"], {"primary_web": "signed_in", "secondary_ro": "signed_in"})

        # Primary track ERR_AUTH_EXPIRED DOES mark primary_web expired and stands the plugin down to needs_setup.
        with self.assertRaises(plugin_rpc.PluginRpcError):
            sup.call(
                "demo-multitrack",
                "fail_with_code",
                {"code": plugin_rpc.ERR_AUTH_EXPIRED, "message": "主轨过期", "data": {"track_id": "primary_web"}},
            )
        after_pri = sup.get_managed("demo-multitrack").snapshot()
        self.assertEqual(after_pri["status"], "needs_setup")
        self.assertEqual(after_pri["auth_tracks"]["primary_web"], "expired")
        self.assertEqual(plugin_store.get_connection(self.paths, "demo_proto:default")["auth_state"], "expired")

        # auth.status restoring primary_web brings the running process back out of needs_setup.
        sup.call(
            "demo-multitrack",
            "emit_auth_status",
            {"tracks": [{"track_id": "primary_web", "state": "signed_in"}, {"track_id": "secondary_ro", "state": "signed_out"}]},
        )
        deadline = time.monotonic() + 3.0
        while sup.get_managed("demo-multitrack").snapshot()["status"] != "running" and time.monotonic() < deadline:
            time.sleep(0.05)
        restored = sup.get_managed("demo-multitrack").snapshot()
        self.assertEqual(restored["status"], "running")
        self.assertEqual(restored["auth_tracks"]["primary_web"], "signed_in")

    def test_manager_static_view_settings_check_and_upgrade_auto_rollback(self):
        # Task runner static view reads manifests with zero subprocess spawns.
        install_fake_plugin(self.paths, "demo-static", "1.0.0", activation="on_startup")
        static_view = manager.PluginStaticView(self.paths)
        with mock.patch("subprocess.Popen", side_effect=AssertionError("task runner must not spawn plugins")):
            manifests = static_view.enabled_manifests()
        self.assertEqual([m.id for m in manifests], ["demo-static"])

        # Manager settings.check redacts candidate secrets on failure and pushes config.update on success.
        mgr = manager.PluginManager(self.paths)
        self.addCleanup(mgr.close)
        mgr.supervisor.start_plugin("demo-static")
        bad = mgr.save_config(
            "demo-static",
            {"base_url": "https://api.example.com", "reply_prefix": "BAD"},
            secret_updates={"api_key": "candidateSecret98765"},
        )
        self.assertFalse(bad["ok"])
        self.assertNotIn("candidateSecret98765", bad["message"])
        self.assertIn("[已隐藏]", bad["message"])

        good = mgr.save_config(
            "demo-static",
            {"base_url": "https://api.example.com", "reply_prefix": "OK"},
            secret_updates={"api_key": "candidateSecret98765"},
        )
        self.assertTrue(good["ok"])

        # Upgrade of on_startup plugin that crashes during observation window auto-rolls back & records skipped version.
        v2_src = self.root / "v2_src"
        v2_src.mkdir()
        header = f"import os; os.environ['FAKE_BEHAVIOR_JSON'] = {json.dumps(json.dumps({'mode': 'crash_after_init'}))}\n"
        (v2_src / "plugin_main.py").write_text(header + FAKE_PLUGIN_SCRIPT, encoding="utf-8")
        v1_mf = plugin_manifest.load_manifest(self.paths.plugin_version_dir("demo-static", "1.0.0")).to_dict()
        v1_mf["version"] = "2.0.0"
        (v2_src / plugin_manifest.MANIFEST_FILENAME).write_text(json.dumps(v1_mf), encoding="utf-8")

        plan = mgr.preview_install(str(v2_src))
        self.assertTrue(plan["is_upgrade"])
        commit = mgr.commit_install(
            plan["plan_id"],
            plan["plan_hash"],
            risk_acknowledged=True,
            install_deps=False,
            observe_seconds=0.8,
        )
        self.assertFalse(commit["ok"])
        self.assertTrue(commit["rolled_back"])
        self.assertEqual(commit["current_version"], "1.0.0")
        self.assertIn("2.0.0", commit["skipped_versions"])
        self.assertEqual(plugin_store.get_installed(self.paths, "demo-static")["current_version"], "1.0.0")

    def test_tick_once_reconciles_external_cli_install_disable_uninstall_and_corrupt_guard(self):
        mgr = manager.PluginManager(self.paths)
        self.addCleanup(mgr.close)
        events: list[tuple[str, str]] = []
        mgr.add_lifecycle_listener(lambda ev, pid: events.append((ev, pid)))

        # 1) External CLI writes registry.json (install + enable on_startup) -> tick_once starts & emits enabled.
        install_fake_plugin(self.paths, "cli-hot", "1.0.0", activation="on_startup")
        mgr.supervisor.tick_once()
        snap = mgr.supervisor.get_managed("cli-hot").snapshot()
        self.assertTrue(snap["pid_alive"])
        self.assertEqual(snap["status"], "running")
        self.assertIn(("enabled", "cli-hot"), events)

        # 2) Corrupt registry.json must not stop running plugins.
        raw_backup = self.paths.registry_file.read_bytes()
        self.paths.registry_file.write_text("{broken-json", encoding="utf-8")
        mgr.supervisor.tick_once()
        self.assertTrue(mgr.supervisor.get_managed("cli-hot").snapshot()["pid_alive"])
        self.paths.registry_file.write_bytes(raw_backup)

        # 3) suspend_reconcile blocks tick_once from touching a plugin undergoing in-process op.
        events.clear()
        with mgr.supervisor.suspend_reconcile("cli-hot"):
            plugin_store.set_enabled(self.paths, "cli-hot", False)
            mgr.supervisor.tick_once()
            self.assertTrue(mgr.supervisor.get_managed("cli-hot").snapshot()["pid_alive"])
            self.assertEqual(events, [])

        # 4) Once lock released, next tick_once observes disabled state, stops process and emits disabled.
        mgr.supervisor.tick_once()
        snap_off = mgr.supervisor.get_managed("cli-hot").snapshot()
        self.assertFalse(snap_off["pid_alive"])
        self.assertEqual(snap_off["status"], "disabled")
        self.assertEqual(events, [("disabled", "cli-hot")])

        # 5) External CLI uninstall removes record -> tick_once clears plugin and emits uninstalled.
        events.clear()
        plugin_store.remove_installed(self.paths, "cli-hot")
        mgr.supervisor.tick_once()
        self.assertEqual(events, [("uninstalled", "cli-hot")])


def _slow_handshake(delay: float):
    """Patch for ``PluginRpcClient.initialize`` that holds the handshake open, as a venv plugin on a network disk."""
    real = plugin_rpc.PluginRpcClient.initialize

    def slow(client, params, timeout=10.0):
        time.sleep(delay)
        return real(client, params, timeout=timeout)

    return mock.patch.object(plugin_rpc.PluginRpcClient, "initialize", slow)


def _wait_until(check, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.05)
    return check()


class PluginLifecycleRaceTests(unittest.TestCase):
    """Starts that overlap, stops that land mid-handshake, and operations that fail halfway."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.paths = plugin_store.resolve_paths(data_home=self.root / "data", state_dir=self.root / "state")
        plugin_store.ensure_layout(self.paths)

    def _supervisor(self) -> supervisor.PluginSupervisor:
        sup = supervisor.PluginSupervisor(self.paths, tick_interval=60.0)
        self.addCleanup(lambda: sup.stop_all(total_timeout=3.0))
        return sup

    def _manager(self) -> manager.PluginManager:
        mgr = manager.PluginManager(self.paths)
        self.addCleanup(mgr.close)
        return mgr

    def _new_version_dir(self, plugin_id: str, from_version: str, version: str, behavior: dict | None = None) -> Path:
        src = self.root / f"{plugin_id}-{version}-src"
        shutil.copytree(self.paths.plugin_version_dir(plugin_id, from_version), src)
        script = (src / "plugin_main.py").read_text(encoding="utf-8").split("\n", 1)[1]
        header = f"import os; os.environ['FAKE_BEHAVIOR_JSON'] = {json.dumps(json.dumps(behavior or {}))}\n"
        (src / "plugin_main.py").write_text(header + script, encoding="utf-8")
        mf = json.loads((src / plugin_manifest.MANIFEST_FILENAME).read_text(encoding="utf-8"))
        mf["version"] = version
        (src / plugin_manifest.MANIFEST_FILENAME).write_text(json.dumps(mf), encoding="utf-8")
        return src

    def test_concurrent_cold_starts_spawn_one_process(self):
        install_fake_plugin(self.paths, "demo-tool", "1.0.0", activation="on_call")
        sup = self._supervisor()
        spawned: list[plugin_rpc.PluginRpcClient] = []
        real_start = plugin_rpc.PluginRpcClient.start

        def counting_start(client, argv, cwd, env):
            spawned.append(client)
            return real_start(client, argv, cwd, env)

        barrier = threading.Barrier(2)
        results: list[object] = []

        def worker():
            barrier.wait()
            results.append(sup.call("demo-tool", "echo", {"k": 1}))

        with _slow_handshake(0.5), mock.patch.object(plugin_rpc.PluginRpcClient, "start", counting_start):
            threads = [threading.Thread(target=worker) for _ in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=15.0)
        self.addCleanup(lambda: [c.close(shutdown_grace=0.2, term_grace=0.2) for c in spawned])
        self.assertEqual(len(results), 2)
        self.assertEqual(len(spawned), 1)
        self.assertIs(sup.get_managed("demo-tool").client, spawned[0])

    def test_stop_during_handshake_discards_the_new_process(self):
        install_fake_plugin(self.paths, "demo-res", "1.0.0", activation="on_startup")
        sup = self._supervisor()
        spawned: list[plugin_rpc.PluginRpcClient] = []
        real_start = plugin_rpc.PluginRpcClient.start

        def counting_start(client, argv, cwd, env):
            spawned.append(client)
            return real_start(client, argv, cwd, env)

        errors: list[BaseException] = []

        def starter():
            try:
                sup.start_plugin("demo-res")
            except Exception as exc:  # noqa: BLE001 - the overtaken start is expected to fail
                errors.append(exc)

        with _slow_handshake(0.8), mock.patch.object(plugin_rpc.PluginRpcClient, "start", counting_start):
            thread = threading.Thread(target=starter)
            thread.start()
            self.assertTrue(_wait_until(lambda: bool(spawned)))
            plugin_store.set_enabled(self.paths, "demo-res", False)
            sup.stop_plugin("demo-res", mark_disabled=True)
            thread.join(timeout=15.0)
        snap = sup.get_managed("demo-res").snapshot()
        self.assertEqual(snap["status"], "disabled")
        self.assertFalse(snap["pid_alive"])
        self.assertEqual(snap["crash_count_10m"], 0)
        self.assertTrue(_wait_until(lambda: not spawned[0].is_alive))
        self.assertEqual(len(errors), 1)

    def test_restart_while_another_start_is_handshaking_brings_the_plugin_up(self):
        install_fake_plugin(self.paths, "demo-rs", "1.0.0", activation="on_startup")
        sup = self._supervisor()
        spawned: list[plugin_rpc.PluginRpcClient] = []
        real_start = plugin_rpc.PluginRpcClient.start

        def counting_start(client, argv, cwd, env):
            spawned.append(client)
            return real_start(client, argv, cwd, env)

        first = threading.Thread(target=lambda: self.assertRaises(plugin_rpc.PluginRpcError, sup.start_plugin, "demo-rs"))
        with _slow_handshake(0.6), mock.patch.object(plugin_rpc.PluginRpcClient, "start", counting_start):
            first.start()
            self.assertTrue(_wait_until(lambda: bool(spawned)))
            # The web page's restart: stop, then start. Its start waits for the one it overtook, then runs its own.
            sup.stop_plugin("demo-rs")
            snap = sup.start_plugin("demo-rs")
            first.join(timeout=15.0)
        self.assertEqual(snap["status"], "running")
        self.assertTrue(sup.get_managed("demo-rs").snapshot()["pid_alive"])
        self.assertEqual(len(spawned), 2)
        self.assertFalse(spawned[0].is_alive)

    def test_shutdown_during_start_preparation_spawns_nothing(self):
        install_fake_plugin(self.paths, "demo-prep", "1.0.0", activation="on_startup")
        sup = supervisor.PluginSupervisor(self.paths, tick_interval=60.0)
        reading = threading.Event()
        release = threading.Event()
        real_collect = sup._collect_secrets_and_connections

        def slow_collect(plugin_id, manifest):
            reading.set()
            release.wait(10.0)
            return real_collect(plugin_id, manifest)

        errors: list[BaseException] = []
        spawned: list[plugin_rpc.PluginRpcClient] = []
        real_start = plugin_rpc.PluginRpcClient.start

        def counting_start(client, argv, cwd, env):
            spawned.append(client)
            return real_start(client, argv, cwd, env)

        def starter():
            try:
                sup.start_plugin("demo-prep")
            except Exception as exc:  # noqa: BLE001 - the start a shutdown overtook is expected to fail
                errors.append(exc)

        with mock.patch.object(sup, "_collect_secrets_and_connections", slow_collect), \
                mock.patch.object(plugin_rpc.PluginRpcClient, "start", counting_start):
            thread = threading.Thread(target=starter)
            thread.start()
            self.assertTrue(reading.wait(5.0))
            self.assertIn("demo-prep", sup.stop_all(total_timeout=3.0))
            release.set()
            thread.join(timeout=10.0)
        self.assertEqual(spawned, [])
        self.assertEqual(len(errors), 1)
        self.assertFalse(sup.get_managed("demo-prep").snapshot()["pid_alive"])

    def test_plugin_held_for_an_upgrade_does_not_start_until_released(self):
        install_fake_plugin(self.paths, "demo-held", "1.0.0", activation="on_call")
        sup = self._supervisor()
        with sup.hold_stopped("demo-held"):
            with self.assertRaisesRegex(plugin_rpc.PluginRpcError, "升级、回滚或卸载") as refused:
                sup.call("demo-held", "echo", {"k": 1})
            # Never written to the plugin: a channel reply in this window is "not sent, retry", not "maybe sent".
            self.assertEqual((refused.exception.code, refused.exception.sent), (plugin_rpc.ERR_SEND_NOT_SENT, "no"))
            self.assertFalse(sup.get_managed("demo-held").snapshot()["pid_alive"])
        self.assertEqual(sup.call("demo-held", "echo", {"k": 1})["echo"], {"k": 1})

    def test_relogin_after_expiry_rearms_crash_restart(self):
        install_fake_plugin(self.paths, "demo-ch", "1.0.0", activation="on_startup")
        sup = self._supervisor()
        sup.start_plugin("demo-ch")
        managed = sup.get_managed("demo-ch")
        sup._on_notification("demo-ch", "channel.status", {"state": "needs_auth", "detail": "token expired"})
        self.assertEqual(managed.snapshot()["status"], "needs_setup")

        plugin_store.bump_auth_epoch(self.paths, "demo_proto:default", "demo-ch", provider="demo_proto", auth_state="signed_in")
        sup.broadcast_connection_resumed("demo_proto:default")
        self.assertEqual(managed.snapshot()["status"], "running")

        os.kill(managed.client.process.pid, signal.SIGKILL)
        self.assertTrue(_wait_until(lambda: managed.snapshot()["status"] == "error"))
        self.assertGreater(managed.next_restart_at, 0)
        sup.tick_once(now=time.monotonic() + 400)
        self.assertTrue(managed.snapshot()["pid_alive"])

    def test_same_version_reinstall_restarts_the_running_process(self):
        install_fake_plugin(self.paths, "dev-re", "1.0.0", activation="on_startup")
        sup = self._supervisor()
        sup.start_plugin("dev-re")
        managed = sup.get_managed("dev-re")
        first_pid = managed.client.process.pid

        # Reinstalled from outside the Bridge (CLI, dev-install): same version number, new code.
        src = self._new_version_dir("dev-re", "1.0.0", "1.0.0", behavior={"mode": "normal", "rev": 2})
        plan = plugin_market.preview_install(self.paths, str(src))
        plugin_market.commit_install(self.paths, plan["plan_id"], plan["plan_hash"], risk_acknowledged=True,
                                     install_deps=False)
        sup.tick_once()
        self.assertTrue(managed.snapshot()["pid_alive"])
        self.assertNotEqual(managed.client.process.pid, first_pid)

    def test_relogin_or_saved_settings_keep_every_connection_redacted(self):
        install_fake_plugin(self.paths, "demo-multi", "1.0.0", activation="on_startup")
        for cid, value in (("demo_proto:alpha", "sessionAlpha12345678"), ("demo_proto:bravo", "sessionBravo87654321")):
            plugin_store.bump_auth_epoch(self.paths, cid, "demo-multi", provider="demo_proto", auth_state="signed_in")
            plugin_secrets.write_connection_secrets(self.paths, cid, {"session": value})
        mgr = self._manager()
        mgr.supervisor.start_plugin("demo-multi")
        ring = mgr.supervisor.log_ring("demo-multi")
        line = "cookie dump sessionAlpha12345678 sessionBravo87654321"

        mgr.supervisor.broadcast_connection_resumed("demo_proto:alpha")
        self.assertNotIn("sessionBravo87654321", ring.sanitize(line))
        saved = mgr.save_config("demo-multi", {"base_url": "https://api.example.com", "reply_prefix": "x"},
                                secret_updates={"api_key": "pluginKey0123456789"}, run_check=False)
        self.assertTrue(saved["ok"])
        cleaned = ring.sanitize(line + " pluginKey0123456789")
        for secret in ("sessionAlpha12345678", "sessionBravo87654321", "pluginKey0123456789"):
            self.assertNotIn(secret, cleaned)

    def test_failed_upgrade_rollback_or_uninstall_brings_the_resident_plugin_back(self):
        install_fake_plugin(self.paths, "demo-keep", "1.0.0", activation="on_startup", previous_version="0.9.0")
        mgr = self._manager()
        mgr.supervisor.start_plugin("demo-keep")
        managed = mgr.supervisor.get_managed("demo-keep")
        plan = mgr.preview_install(str(self._new_version_dir("demo-keep", "1.0.0", "2.0.0")))

        failures = (
            ("commit_install", lambda: mgr.commit_install(plan["plan_id"], plan["plan_hash"], risk_acknowledged=True,
                                                          install_deps=False)),
            ("rollback_plugin", lambda: mgr.rollback_plugin("demo-keep")),
            ("uninstall_plugin", lambda: mgr.uninstall_plugin("demo-keep")),
        )
        for market_step, run in failures:
            with self.subTest(market_step):
                with mock.patch.object(manager.plugin_market, market_step,
                                       side_effect=plugin_market.MarketError("pip 超时")):
                    with self.assertRaisesRegex(plugin_market.MarketError, "pip 超时"):
                        run()
                snap = mgr.supervisor.get_managed("demo-keep").snapshot()
                self.assertEqual(snap["status"], "running")
                self.assertTrue(snap["pid_alive"])
        self.assertEqual(plugin_store.get_installed(self.paths, "demo-keep")["current_version"], "1.0.0")
        self.assertIsNotNone(managed)

    def test_upgrade_starts_a_plugin_that_needs_a_login_when_it_still_has_one(self):
        """``requires_login_after_install`` asks for a login after an install, not after an upgrade that kept it."""
        for auth_state, wants in (("signed_in", ""), ("expired", "auth"), ("signed_out", "auth")):
            with self.subTest(auth_state):
                pid = "demo-" + auth_state.replace("_", "-")
                version_dir = install_fake_plugin(self.paths, pid, "1.0.0", activation="on_startup")
                manifest_file = version_dir / plugin_manifest.MANIFEST_FILENAME
                manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
                manifest["auth"]["requires_login_after_install"] = True
                manifest_file.write_text(json.dumps(manifest), encoding="utf-8")
                plugin_store.upsert_connection(self.paths, f"demo_proto:{pid}", {
                    "provider": "demo_proto", "owner_plugin_id": pid, "auth_state": auth_state,
                })
                mgr = self._manager()
                mgr.supervisor.start_plugin(pid)
                plan = mgr.preview_install(str(self._new_version_dir(pid, "1.0.0", "2.0.0")))
                done = mgr.commit_install(plan["plan_id"], plan["plan_hash"], risk_acknowledged=True,
                                          install_deps=False, observe_seconds=0.3)
                snap = mgr.supervisor.get_managed(pid).snapshot()
                self.assertEqual((done["version"], done["next_action"], done["rolled_back"]), ("2.0.0", wants, False))
                self.assertEqual(snap["pid_alive"], not wants)
                self.assertEqual(snap["status"] == "running", not wants)

    def test_failed_health_check_rolls_back_an_upgrade_that_kept_its_login(self):
        version_dir = install_fake_plugin(self.paths, "demo-bad", "1.0.0", activation="on_startup")
        manifest_file = version_dir / plugin_manifest.MANIFEST_FILENAME
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
        manifest["auth"]["requires_login_after_install"] = True
        manifest_file.write_text(json.dumps(manifest), encoding="utf-8")
        plugin_store.upsert_connection(self.paths, "demo_proto:owner", {
            "provider": "demo_proto", "owner_plugin_id": "demo-bad", "auth_state": "signed_in",
        })
        mgr = self._manager()
        mgr.supervisor.start_plugin("demo-bad")
        plan = mgr.preview_install(str(self._new_version_dir("demo-bad", "1.0.0", "2.0.0", {"mode": "crash_after_init"})))
        done = mgr.commit_install(plan["plan_id"], plan["plan_hash"], risk_acknowledged=True, install_deps=False,
                                  observe_seconds=0.8)
        self.assertEqual((done["rolled_back"], done["current_version"]), (True, "1.0.0"))
        self.assertTrue(mgr.supervisor.get_managed("demo-bad").snapshot()["pid_alive"])

    def test_restart_during_the_upgrade_handshake_is_not_a_failed_upgrade(self):
        install_fake_plugin(self.paths, "demo-hs", "1.0.0", activation="on_startup")
        mgr = self._manager()
        mgr.supervisor.start_plugin("demo-hs")
        plan = mgr.preview_install(str(self._new_version_dir("demo-hs", "1.0.0", "2.0.0")))
        managed = mgr.supervisor.get_managed("demo-hs")
        outcome: list[dict] = []
        with _slow_handshake(0.8):
            thread = threading.Thread(target=lambda: outcome.append(mgr.commit_install(
                plan["plan_id"], plan["plan_hash"], risk_acknowledged=True, install_deps=False, observe_seconds=1.0)))
            thread.start()
            self.assertTrue(_wait_until(lambda: managed.pending_client is not None, timeout=10.0))
            # The owner presses restart while the new version is still handshaking.
            mgr.supervisor.stop_plugin("demo-hs")
            mgr.supervisor.start_plugin("demo-hs")
            thread.join(timeout=20.0)

        self.assertEqual(len(outcome), 1)
        self.assertFalse(outcome[0]["rolled_back"])
        record = plugin_store.get_installed(self.paths, "demo-hs")
        self.assertEqual((record["current_version"], record["skipped_versions"]), ("2.0.0", []))
        self.assertTrue(managed.snapshot()["pid_alive"])

    def test_disabling_during_the_upgrade_watch_is_not_a_failed_upgrade(self):
        install_fake_plugin(self.paths, "demo-watch", "1.0.0", activation="on_startup")
        mgr = self._manager()
        mgr.supervisor.start_plugin("demo-watch")
        plan = mgr.preview_install(str(self._new_version_dir("demo-watch", "1.0.0", "2.0.0")))
        outcome: list[dict] = []
        thread = threading.Thread(target=lambda: outcome.append(mgr.commit_install(
            plan["plan_id"], plan["plan_hash"], risk_acknowledged=True, install_deps=False, observe_seconds=6.0)))
        thread.start()
        managed = mgr.supervisor.get_managed("demo-watch")
        self.assertTrue(_wait_until(
            lambda: plugin_store.get_installed(self.paths, "demo-watch")["current_version"] == "2.0.0"
            and managed.snapshot()["pid_alive"], timeout=10.0))
        mgr.disable_plugin("demo-watch")
        thread.join(timeout=20.0)

        self.assertEqual(len(outcome), 1)
        self.assertFalse(outcome[0]["rolled_back"])
        record = plugin_store.get_installed(self.paths, "demo-watch")
        self.assertEqual(record["current_version"], "2.0.0")
        self.assertEqual(record["skipped_versions"], [])
        self.assertFalse(record["enabled"])
        self.assertEqual(managed.snapshot()["status"], "disabled")

    def test_cleared_plugin_blocks_revival_and_reconcile_rechecks_reinstall(self):
        from covey.core import plugin_market

        install_fake_plugin(self.paths, "demo-hold", "1.0.0", activation="on_call")
        mgr = self._manager()
        sup = mgr.supervisor
        sup.start_plugin("demo-hold")

        # 1) After clear_plugin inside hold_stopped, ensure_started must fail WITHOUT inserting ManagedPlugin back.
        with sup.hold_stopped("demo-hold"):
            sup.clear_plugin("demo-hold")
            self.assertNotIn("demo-hold", sup._plugins)
            with self.assertRaises(Exception):
                sup.ensure_started("demo-hold")
            self.assertNotIn("demo-hold", sup._plugins, "ensure_started during hold_stopped must not revive ManagedPlugin")

        # 2) Reinstalling a declarative plugin must clear _cleared_plugins on start_plugin.
        sup._cleared_plugins.add("demo-decl")
        decl_dir = self.paths.plugin_version_dir("demo-decl", "1.0.0")
        decl_dir.mkdir(parents=True, exist_ok=True)
        (decl_dir / "covey-plugin.json").write_text(json.dumps({
            "manifest_version": 1,
            "id": "demo-decl",
            "name": "Demo Decl",
            "version": "1.0.0",
            "description": "Demo declarative plugin",
            "publisher": "covey-test",
            "homepage": "https://example.com/plugins/demo-decl",
            "license": "MIT",
            "official_protocol": True,
            "risk_notice": "",
            "engines": {"covey": ">=0.3.0", "plugin_protocol": 1},
            "contributes": {"declarative": {"skills": [], "prompts": []}},
            "permissions": {
                "network_hosts": [],
                "local_data": False,
                "connections": [],
                "write_confirmation": "none",
                "risk_level": "low",
                "summary": ["声明式插件回归测试"],
            },
        }), encoding="utf-8")
        plugin_store.upsert_installed(self.paths, "demo-decl", {
            "id": "demo-decl", "current_version": "1.0.0", "enabled": True,
            "runtime_kind": "declarative", "activation": "on_call",
        })
        sup.start_plugin("demo-decl")
        self.assertNotIn("demo-decl", sup._cleared_plugins)

        # 3) _reconcile_registry_changes must NOT call cleanup_plugin_runtime_files if plugin was concurrently reinstalled.
        sup._known_registry["demo-reinst"] = (True, "1.0.0", "python_venv", "on_call", "sha", "venv")
        with mock.patch.object(plugin_store, "read_registry", return_value={}), \
                mock.patch.object(sup, "_read_registry_stat", return_value=(1, 2, 3)), \
                mock.patch.object(plugin_store, "get_installed", return_value={"id": "demo-reinst", "enabled": True}), \
                mock.patch.object(plugin_market, "cleanup_plugin_runtime_files") as cleanup_mock:
            sup._reconcile_registry_changes()
        cleanup_mock.assert_not_called()

        # 4) Whitespace-padded capability items are stripped.
        from covey.app.plugins import supervisor as supervisor_mod
        self.assertEqual(
            supervisor_mod._parse_capabilities([" outbound_upload_in_cache_dir ", ""]),
            {"outbound_upload_in_cache_dir": True},
        )


class OnCallAuthProbeTests(unittest.TestCase):
    """Short non-fatal auth probe on first install/enable for ``on_call`` plugins, ``auth.status`` sync and restart retention."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.paths = plugin_store.resolve_paths(data_home=self.root / "data", state_dir=self.root / "state")
        plugin_store.ensure_layout(self.paths)

    def _manager(self) -> manager.PluginManager:
        mgr = manager.PluginManager(self.paths)
        self.addCleanup(mgr.close)
        return mgr

    def _make_package_dir(
        self,
        plugin_id: str,
        version: str = "1.0.0",
        *,
        behavior: dict | None = None,
        with_auth: bool = True,
        requires_login: bool = False,
        tracks: list[dict] | None = None,
        provider: str = "demo_proto",
    ) -> Path:
        src = self.root / f"pkg-{plugin_id}-{version}-{time.monotonic_ns()}"
        src.mkdir(parents=True, exist_ok=True)
        header = f"import os; os.environ['FAKE_BEHAVIOR_JSON'] = {json.dumps(json.dumps(behavior or {}))}\n"
        (src / "plugin_main.py").write_text(header + FAKE_PLUGIN_SCRIPT, encoding="utf-8")
        manifest_data: dict = {
            "manifest_version": 1,
            "id": plugin_id,
            "name": f"按需插件 {plugin_id}",
            "version": version,
            "description": "按需认证探测测试插件",
            "publisher": "covey-test",
            "homepage": "https://example.com/plugins/" + plugin_id,
            "license": "MIT",
            "official_protocol": True,
            "risk_notice": "",
            "engines": {"covey": ">=0.3.0", "plugin_protocol": 1},
            "runtime": {
                "kind": "python_venv",
                "entry": ["python", "-I", "plugin_main.py"],
                "activation": "on_call",
                "idle_timeout_seconds": 600,
                "ready_timeout_seconds": 15,
                "rpc_timeout_seconds": 15,
            },
            "contributes": {
                "connector": {"id": f"{plugin_id}-conn", "capabilities": ["status", "auth"], "connection_provider": provider},
                "declarative": {"skills": [], "prompts": []},
                "mcp_servers": [],
            },
            "permissions": {
                "network_hosts": ["api.example.com"],
                "local_data": True,
                "connections": [provider] if with_auth else [],
                "write_confirmation": "none",
                "risk_level": "low",
                "summary": ["按需插件探测测试"],
            },
        }
        if with_auth:
            auth_obj: dict = {
                "connection_provider": provider,
                "mode": "multi_step",
                "supported_steps": ["external_verify"],
                "requires_login_after_install": requires_login,
            }
            if tracks is not None:
                auth_obj["tracks"] = tracks
            manifest_data["auth"] = auth_obj
        (src / plugin_manifest.MANIFEST_FILENAME).write_text(json.dumps(manifest_data), encoding="utf-8")
        return src

    def _install_direct(
        self,
        plugin_id: str,
        *,
        behavior: dict | None = None,
        enabled: bool = True,
        with_auth: bool = True,
        requires_login: bool = False,
        tracks: list[dict] | None = None,
        provider: str = "demo_proto",
    ) -> Path:
        src = self._make_package_dir(
            plugin_id,
            behavior=behavior,
            with_auth=with_auth,
            requires_login=requires_login,
            tracks=tracks,
            provider=provider,
        )
        plan = plugin_market.preview_install(self.paths, str(src))
        plugin_market.commit_install(
            self.paths,
            plan["plan_id"],
            plan["plan_hash"],
            risk_acknowledged=True,
            enable_after=enabled,
            install_deps=False,
        )
        return self.paths.plugin_version_dir(plugin_id, "1.0.0")

    def test_three_entries_probe_on_call_auth_and_stop_after(self):
        # 1) commit_install entry: async auth.status updates primary track -> signed_in, then process stops.
        mgr = self._manager()
        src_install = self._make_package_dir(
            "relay-install",
            provider="relay_prov",
            tracks=[
                {"id": "api_key", "label": "主轨", "optional": False},
                {"id": "cli_token", "label": "副轨", "optional": True},
            ],
            behavior={
                "init_auth_state": "signed_out",
                "async_auth_delay": 0.05,
                "async_auth_tracks": [
                    {"track_id": "api_key", "state": "signed_in", "account": "alice（本机令牌）"},
                    {"track_id": "cli_token", "state": "signed_out"},
                ],
            },
        )
        plan = mgr.preview_install(str(src_install))
        done = mgr.commit_install(plan["plan_id"], plan["plan_hash"], risk_acknowledged=True, install_deps=False)
        self.assertTrue(done["ok"])
        snap1 = mgr.supervisor.get_managed("relay-install").snapshot()
        self.assertEqual(snap1["status"], "stopped")
        self.assertFalse(snap1["pid_alive"])
        self.assertEqual(snap1["auth_state"], "signed_in")
        self.assertEqual(snap1["auth_tracks"], {"api_key": "signed_in", "cli_token": "signed_out"})
        self.assertEqual(snap1["crash_count_10m"], 0)
        self.assertEqual(snap1["last_error"], "")

        # 2) enable_plugin entry: disabled on_call plugin with auth probes on hot-enable and stops after.
        self._install_direct(
            "plan-enable",
            enabled=False,
            provider="plan_prov",
            tracks=[{"id": "sso", "label": "SSO 账号"}],
            behavior={
                "init_auth_state": "signed_in",
                "async_auth_delay": 0.03,
                "async_auth_tracks": [{"track_id": "sso", "state": "signed_in", "account": "bob（Pro）"}],
            },
        )
        enabled_res = mgr.enable_plugin("plan-enable")
        self.assertTrue(enabled_res["ok"])
        snap2 = enabled_res["runtime"]
        self.assertEqual(snap2["status"], "stopped")
        self.assertFalse(snap2["pid_alive"])
        self.assertEqual(snap2["auth_state"], "signed_in")
        self.assertEqual(snap2["auth_tracks"], {"sso": "signed_in"})

        # 3) External CLI / preinstall registry reconcile entry via tick_once().
        events: list[tuple[str, str]] = []
        mgr.add_lifecycle_listener(lambda ev, pid: events.append((ev, pid)))
        self._install_direct(
            "cli-oncall",
            enabled=True,
            provider="cli_prov",
            behavior={"init_auth_state": "signed_in"},
        )
        mgr.supervisor.tick_once()
        snap3 = mgr.supervisor.get_managed("cli-oncall").snapshot()
        self.assertEqual(snap3["status"], "stopped")
        self.assertFalse(snap3["pid_alive"])
        self.assertEqual(snap3["auth_state"], "signed_in")
        self.assertIn(("enabled", "cli-oncall"), events)
        self.assertEqual(supervisor.list_active_pids(mgr.supervisor), [])

        # Subsequent tick_once must not re-probe unchanged registry entries.
        with mock.patch.object(mgr.supervisor, "probe_on_call_auth") as probe_mock:
            mgr.supervisor.tick_once()
        probe_mock.assert_not_called()

    def test_skips_probe_for_no_auth_and_requires_login_after_install(self):
        mgr = self._manager()
        src_no_auth = self._make_package_dir("tool-no-auth", with_auth=False)
        src_req_login = self._make_package_dir("tool-req-login", with_auth=True, requires_login=True, provider="req_prov")

        with mock.patch.object(plugin_rpc.PluginRpcClient, "start", side_effect=AssertionError("must not spawn")):
            for src in (src_no_auth, src_req_login):
                plan = mgr.preview_install(str(src))
                res = mgr.commit_install(plan["plan_id"], plan["plan_hash"], risk_acknowledged=True, install_deps=False)
                self.assertTrue(res["ok"])
            mgr.disable_plugin("tool-no-auth")
            mgr.enable_plugin("tool-no-auth")
            mgr.disable_plugin("tool-req-login")
            mgr.enable_plugin("tool-req-login")
            self._install_direct("cli-no-auth", with_auth=False, enabled=True)
            self._install_direct("cli-req-login", with_auth=True, requires_login=True, provider="req_cli", enabled=True)
            mgr.supervisor.tick_once()

    def test_probe_failure_and_timeout_degrade_silently_without_error_or_crash_count(self):
        mgr = self._manager()

        # 1) Immediate exit (simulates missing external CLI tool) via commit_install.
        src_exit = self._make_package_dir(
            "missing-cli",
            provider="miss_prov",
            behavior={"mode": "exit_immediately", "exit_code": 1},
        )
        plan = mgr.preview_install(str(src_exit))
        res = mgr.commit_install(plan["plan_id"], plan["plan_hash"], risk_acknowledged=True, install_deps=False)
        self.assertTrue(res["ok"])
        snap_exit = mgr.supervisor.get_managed("missing-cli").snapshot()
        self.assertEqual(snap_exit["status"], "stopped")
        self.assertEqual(snap_exit["auth_state"], "signed_out")
        self.assertEqual(snap_exit["last_error"], "")
        self.assertEqual(snap_exit["crash_count_10m"], 0)
        self.assertFalse(snap_exit["circuit_open"])
        self.assertFalse(snap_exit["pid_alive"])
        logs_exit = "\n".join(line["text"] for line in mgr.tail_logs("missing-cli")["lines"])
        self.assertIn("首次启用短探测未完成", logs_exit)

        # 2) Timeout on initialize via enable_plugin (short bounded timeout).
        self._install_direct(
            "slow-init",
            enabled=False,
            provider="slow_prov",
            behavior={"mode": "hang_init"},
        )
        t0 = time.monotonic()
        with mock.patch.object(supervisor, "ON_CALL_AUTH_PROBE_TIMEOUT", 0.6):
            en = mgr.enable_plugin("slow-init")
        elapsed = time.monotonic() - t0
        self.assertTrue(en["ok"])
        self.assertLess(elapsed, 5.0)
        snap_to = en["runtime"]
        self.assertEqual(snap_to["status"], "stopped")
        self.assertEqual(snap_to["auth_state"], "signed_out")
        self.assertEqual(snap_to["last_error"], "")
        self.assertEqual(snap_to["crash_count_10m"], 0)
        self.assertFalse(snap_to["circuit_open"])
        self.assertFalse(snap_to["pid_alive"])

        # 3) Timeout on ping via external registry reconcile.
        self._install_direct(
            "slow-ping",
            enabled=True,
            provider="ping_prov",
            behavior={"mode": "hang_ping"},
        )
        with mock.patch.object(supervisor, "ON_CALL_AUTH_PROBE_TIMEOUT", 0.6):
            mgr.supervisor.tick_once()
        snap_ping = mgr.supervisor.get_managed("slow-ping").snapshot()
        self.assertEqual(snap_ping["status"], "stopped")
        self.assertEqual(snap_ping["auth_state"], "signed_out")
        self.assertEqual(snap_ping["last_error"], "")
        self.assertEqual(snap_ping["crash_count_10m"], 0)
        self.assertFalse(snap_ping["pid_alive"])

        # Catalog reports zero attention / red-dot across all failed probes.
        catalog = mgr.list_plugins(include_official=False)
        by_id = {item["id"]: item for item in catalog["items"]}
        for pid in ("missing-cli", "slow-init", "slow-ping"):
            self.assertEqual(by_id[pid]["status"], "stopped", pid)
            self.assertEqual(by_id[pid]["auth_state"], "signed_out", pid)
            self.assertFalse(by_id[pid]["attention"], pid)
            self.assertEqual(by_id[pid]["status_note"], "", pid)
        self.assertEqual(supervisor.list_active_pids(mgr.supervisor), [])

    def test_auth_status_syncs_primary_track_only_to_managed_auth_state(self):
        vdir = install_fake_plugin(
            self.paths,
            "sync-track",
            "1.0.0",
            activation="on_startup",
            behavior={"init_auth_state": "signed_out"},
        )
        mpath = vdir / plugin_manifest.MANIFEST_FILENAME
        mf = json.loads(mpath.read_text(encoding="utf-8"))
        mf["auth"]["tracks"] = [
            {"id": "primary", "label": "主轨", "connection_provider": "demo_proto"},
            {"id": "secondary", "label": "副轨", "connection_provider": "demo_sec", "optional": True},
        ]
        mf["permissions"]["connections"] = ["demo_proto", "demo_sec"]
        mpath.write_text(json.dumps(mf), encoding="utf-8")

        sup = supervisor.PluginSupervisor(self.paths, tick_interval=60.0)
        self.addCleanup(lambda: sup.stop_all(total_timeout=3.0))
        sup.start_plugin("sync-track")
        self.assertEqual(sup.get_managed("sync-track").snapshot()["auth_state"], "signed_out")

        # Secondary-only auth.status must not overwrite managed.auth_state.
        sup.call("sync-track", "emit_auth_status", {"tracks": [{"track_id": "secondary", "state": "expired"}]})
        self.assertTrue(_wait_until(lambda: sup.get_managed("sync-track").snapshot()["auth_tracks"].get("secondary") == "expired"))
        self.assertEqual(sup.get_managed("sync-track").snapshot()["auth_state"], "signed_out")

        # Primary track auth.status syncs straight to managed.auth_state.
        sup.call(
            "sync-track",
            "emit_auth_status",
            {"tracks": [{"track_id": "primary", "state": "signed_in"}, {"track_id": "secondary", "state": "signed_out"}]},
        )
        self.assertTrue(_wait_until(lambda: sup.get_managed("sync-track").snapshot()["auth_state"] == "signed_in"))
        self.assertEqual(sup.get_managed("sync-track").snapshot()["auth_tracks"]["primary"], "signed_in")

    def test_probed_on_call_auth_survives_bridge_restart(self):
        # First Bridge instance: install & probe both single-track and multi-track on_call plugins.
        mgr1 = manager.PluginManager(self.paths)
        src_multi = self._make_package_dir(
            "restart-relay",
            provider="relay_restart",
            tracks=[
                {"id": "api_key", "label": "个人 API Key", "optional": False},
                {"id": "cli_token", "label": "本机工具登录", "optional": True},
            ],
            behavior={
                "init_auth_state": "signed_out",
                "async_auth_delay": 0.04,
                "async_auth_tracks": [
                    {"track_id": "api_key", "state": "signed_in", "account": "alice（API Key）"},
                    {"track_id": "cli_token", "state": "signed_out"},
                ],
            },
        )
        p1 = mgr1.preview_install(str(src_multi))
        mgr1.commit_install(p1["plan_id"], p1["plan_hash"], risk_acknowledged=True, install_deps=False)

        src_single = self._make_package_dir(
            "restart-plan",
            provider="plan_restart",
            tracks=[{"id": "sso", "label": "SSO 账号", "optional": False}],
            behavior={
                "init_auth_state": "signed_in",
                "async_auth_delay": 0.04,
                "async_auth_tracks": [{"track_id": "sso", "state": "signed_in", "account": "bob（Demo Plan）"}],
            },
        )
        p2 = mgr1.preview_install(str(src_single))
        mgr1.commit_install(p2["plan_id"], p2["plan_hash"], risk_acknowledged=True, install_deps=False)
        mgr1.close()

        # Simulate Bridge process restart: brand-new PluginManager with empty in-memory supervisor.
        mgr2 = self._manager()
        mgr2.start(background=False)

        snap_multi = mgr2.supervisor.get_managed("restart-relay").snapshot()
        self.assertEqual(snap_multi["status"], "stopped")
        self.assertFalse(snap_multi["pid_alive"])
        self.assertEqual(snap_multi["auth_state"], "signed_in")
        self.assertEqual(snap_multi["auth_tracks"], {"api_key": "signed_in", "cli_token": "signed_out"})

        snap_single = mgr2.supervisor.get_managed("restart-plan").snapshot()
        self.assertEqual(snap_single["status"], "stopped")
        self.assertFalse(snap_single["pid_alive"])
        self.assertEqual(snap_single["auth_state"], "signed_in")
        self.assertEqual(snap_single["auth_tracks"], {"sso": "signed_in"})

        # Persisted runtime.json must NOT have been overwritten back to auth_state="none".
        persisted = json.loads(self.paths.runtime_file.read_text(encoding="utf-8"))["plugins"]
        self.assertEqual(persisted["restart-relay"]["auth_state"], "signed_in")
        self.assertEqual(persisted["restart-plan"]["auth_state"], "signed_in")

        # Unified catalog stays signed_in with account names and zero attention, and no on_call process spawned.
        catalog = mgr2.list_plugins(include_official=False)
        by_id = {item["id"]: item for item in catalog["items"]}
        self.assertEqual(by_id["restart-relay"]["auth_state"], "signed_in")
        self.assertEqual(by_id["restart-relay"]["auth_account"], "alice（API Key）")
        self.assertFalse(by_id["restart-relay"]["attention"])
        self.assertEqual(by_id["restart-plan"]["auth_state"], "signed_in")
        self.assertEqual(by_id["restart-plan"]["auth_account"], "bob（Demo Plan）")
        self.assertFalse(by_id["restart-plan"]["attention"])

        # Even if runtime_states is absent, catalog resolves primary track connection (signed_in) over optional signed_out.
        from covey.core import plugin_catalog
        fallback = {
            item["id"]: item
            for item in plugin_catalog.project_installed_plugins(self.paths, runtime_states={})
        }
        self.assertEqual(fallback["restart-relay"]["auth_state"], "signed_in")
        self.assertEqual(fallback["restart-relay"]["auth_account"], "alice（API Key）")
        self.assertEqual(fallback["restart-plan"]["auth_state"], "signed_in")
        self.assertEqual(supervisor.list_active_pids(mgr2.supervisor), [])


tearDownModule = local_dirs.check


if __name__ == "__main__":
    unittest.main()
