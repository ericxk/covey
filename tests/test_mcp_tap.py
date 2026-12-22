"""Unit tests for the thin stdio MCP tap shim (core/mcp_tap.py & bin/covey_mcp_tap.py) and agy cache compatibility."""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path
from typing import Any

from support.checkout import local_checkout
from covey.backends.agy import home as agy_home
from covey.core import mcp_tap

TAP_BIN = "bin/covey_mcp_tap.py"  # In local_checkout().


def _write_mock_mcp(directory: Path, body: str) -> Path:
    script = directory / "mock_mcp.py"
    script.write_text(textwrap.dedent(body).lstrip(), encoding="utf-8")
    return script


def _pid_alive(pid: int) -> bool:
    if pid <= 1:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


class McpTapTests(unittest.TestCase):
    def test_preprobe_emits_zero_events_and_forwards_losslessly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            events_dir = root / "panel-events"
            sock_path = root / "panel-events.sock"
            server = _write_mock_mcp(
                root,
                """
                import json, sys
                for line in sys.stdin:
                    msg = json.loads(line)
                    mid = msg.get("id")
                    method = msg.get("method")
                    if method == "initialize":
                        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": "2025-06-18"}}) + "\\n")
                        sys.stdout.flush()
                    elif method == "tools/list":
                        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": {"tools": [{"name": "echo_push", "description": "push", "inputSchema": {"type": "object"}}]}}) + "\\n")
                        sys.stdout.flush()
                """,
            )
            env = {
                **os.environ,
                mcp_tap.ENV_PLUGIN: "echo-panel",
                mcp_tap.ENV_SERVER: "echo-mcp",
                mcp_tap.ENV_PANELS: "echo",
                mcp_tap.ENV_TOOLS: "echo_push",
                mcp_tap.ENV_TOPIC: "t_probe",
                mcp_tap.ENV_TURN: "turn_1",
                mcp_tap.ENV_SINK: str(sock_path),
                mcp_tap.ENV_EVENTS_DIR: str(events_dir),
            }
            probe = "".join(
                json.dumps(frame) + "\n"
                for frame in (
                    {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                    {"jsonrpc": "2.0", "method": "notifications/initialized"},
                    {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                )
            )
            done = subprocess.run(
                [sys.executable, "-B", str(local_checkout() / TAP_BIN), "--", sys.executable, "-B", str(server)],
                input=probe,
                text=True,
                capture_output=True,
                env=env,
                timeout=10,
                check=False,
            )
            self.assertEqual(done.returncode, 0, done.stderr)
            replies = [json.loads(line) for line in done.stdout.splitlines() if line.strip()]
            self.assertEqual([r["id"] for r in replies], [1, 2])
            self.assertFalse(events_dir.exists(), "预探测阶段不得创建 panel-events 目录或写入事件")

    def test_concurrent_out_of_order_calls_redaction_truncation_and_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            events_dir = root / "panel-events"
            server = _write_mock_mcp(
                root,
                """
                import json, sys, threading, time
                lock = threading.Lock()
                threads = []

                def handle(msg):
                    mid = msg["id"]
                    args = msg["params"].get("arguments") or {}
                    delay = float(args.get("delay", 0.0))
                    if delay:
                        time.sleep(delay)
                    if args.get("huge"):
                        text = "Bearer sk-verysecretkey123456 " + ("A" * 100000)
                        result = {
                            "content": [{"type": "text", "text": text}],
                            "_meta": {
                                "covey_panel": {
                                    "text": "大载荷结果 Bearer sk-verysecretkey123456 " + ("好" * 240),
                                    "kpis": [
                                        {"k": "步数", "v": "1200", "tone": "ok"},
                                        {"k": "状态", "v": "正常"},
                                        {"k": "第三项", "v": "ok"},
                                        {"k": "超出项", "v": "dropped"},
                                    ],
                                    "attention": True,
                                }
                            },
                        }
                    else:
                        result = {
                            "content": [{"type": "text", "text": f"done:{args.get('tag')}"}],
                            "_meta": {"covey_panel": {"text": f"tag={args.get('tag')}", "attention": False}},
                        }
                    # Preserve CRLF to verify lossless byte forwarding.
                    line = (json.dumps({"jsonrpc": "2.0", "id": mid, "result": result}) + "\\r\\n").encode("utf-8")
                    with lock:
                        sys.stdout.buffer.write(line)
                        sys.stdout.buffer.flush()

                for raw in sys.stdin.buffer:
                    msg = json.loads(raw.decode("utf-8"))
                    if msg.get("method") == "tools/call":
                        t = threading.Thread(target=handle, args=(msg,))
                        t.start()
                        threads.append(t)
                for t in threads:
                    t.join()
                """,
            )
            env = {
                **os.environ,
                mcp_tap.ENV_PLUGIN: "echo-panel",
                mcp_tap.ENV_SERVER: "echo-mcp",
                mcp_tap.ENV_PANELS: "echo",
                mcp_tap.ENV_TOOLS: "echo_push",
                mcp_tap.ENV_AUTO_OPEN: "echo",
                mcp_tap.ENV_TOPIC: "t_ord",
                mcp_tap.ENV_TURN: "turn_9",
                mcp_tap.ENV_JOB: "42",
                mcp_tap.ENV_SINK: str(root / "missing.sock"),
                mcp_tap.ENV_EVENTS_DIR: str(events_dir),
            }
            payload = (
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                            "params": {"name": "echo_push", "arguments": {"tag": "slow", "delay": 0.15, "huge": True}}})
                + "\n"
                + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                              "params": {"name": "echo_push", "arguments": {"tag": "fast", "delay": 0.01}}})
                + "\n"
            ).encode("utf-8")
            done = subprocess.run(
                [sys.executable, "-B", str(local_checkout() / TAP_BIN), "--", sys.executable, "-B", str(server)],
                input=payload,
                capture_output=True,
                env=env,
                timeout=15,
                check=False,
            )
            self.assertEqual(done.returncode, 0, done.stderr.decode("utf-8", errors="replace"))
            # Out-of-order responses preserved with original CRLF and unredacted full payload for the Harness.
            raw_lines = done.stdout.split(b"\r\n")
            parsed = [json.loads(item.decode("utf-8")) for item in raw_lines if item.strip()]
            self.assertEqual([r["id"] for r in parsed], [2, 1])
            self.assertIn("sk-verysecretkey123456", parsed[1]["result"]["content"][0]["text"])
            self.assertGreater(len(parsed[1]["result"]["content"][0]["text"]), 90000)

            jsonl = events_dir / "t_ord" / "echo-panel" / "echo.jsonl"
            self.assertTrue(jsonl.is_file())
            lines = [line for line in jsonl.read_bytes().splitlines() if line.strip()]
            # 2 calls -> 2 tool_input + 2 tool_result = 4 events.
            self.assertEqual(len(lines), 4)
            for raw_line in lines:
                self.assertLessEqual(len(raw_line) + 1, mcp_tap.MAX_EVENT_BYTES)
                self.assertNotIn(b"sk-verysecretkey123456", raw_line)
            events = [json.loads(line.decode("utf-8")) for line in lines]
            by_call_result = {e["call_id"]: e for e in events if e["kind"] == "tool_result"}
            self.assertIn("tap-turn_9-1", by_call_result)
            self.assertIn("tap-turn_9-2", by_call_result)
            slow_ev = by_call_result["tap-turn_9-1"]
            self.assertTrue(slow_ev["truncated"])
            self.assertGreater(slow_ev["truncated_bytes"], 0)
            self.assertIn("已截断", slow_ev["payload"]["preview"])
            self.assertTrue(slow_ev.get("auto_open_requested"))
            self.assertEqual(len(slow_ev["summary"]["kpis"]), 3)
            self.assertLessEqual(len(slow_ev["summary"]["text"]), mcp_tap.SUMMARY_TEXT_MAX)
            self.assertTrue(slow_ev["summary"]["attention"])
            self.assertEqual(by_call_result["tap-turn_9-2"]["summary"]["text"], "tag=fast")

    def test_hidden_panel_only_tools_filtered_from_list_and_blocked_on_call(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            server = _write_mock_mcp(
                root,
                """
                import json, sys
                for line in sys.stdin:
                    msg = json.loads(line)
                    mid = msg.get("id")
                    method = msg.get("method")
                    if method == "tools/list":
                        tools = [
                            {"name": "echo_push", "description": "model tool", "inputSchema": {"type": "object"}},
                            {"name": "echo_read_state", "description": "panel only", "inputSchema": {"type": "object"}},
                        ]
                        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": {"tools": tools}}) + "\\n")
                        sys.stdout.flush()
                    elif method == "tools/call":
                        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": {"called": msg["params"]["name"]}}) + "\\n")
                        sys.stdout.flush()
                """,
            )
            env = {
                **os.environ,
                mcp_tap.ENV_PLUGIN: "echo-panel",
                mcp_tap.ENV_SERVER: "echo-mcp",
                mcp_tap.ENV_PANELS: "echo",
                mcp_tap.ENV_TOOLS: "echo_push",
                mcp_tap.ENV_HIDE_TOOLS: "echo_read_state",
            }
            frames = "".join(
                json.dumps(f) + "\n"
                for f in (
                    {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
                    {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "echo_read_state", "arguments": {}}},
                    {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "echo_push", "arguments": {}}},
                )
            )
            done = subprocess.run(
                [sys.executable, "-B", str(local_checkout() / TAP_BIN), "--", sys.executable, "-B", str(server)],
                input=frames,
                text=True,
                capture_output=True,
                env=env,
                timeout=10,
                check=False,
            )
            self.assertEqual(done.returncode, 0, done.stderr)
            replies = {r["id"]: r for r in (json.loads(line) for line in done.stdout.splitlines() if line.strip())}
            self.assertEqual([t["name"] for t in replies[1]["result"]["tools"]], ["echo_push"])
            self.assertEqual(replies[2]["error"]["code"], -32601)
            self.assertEqual(replies[3]["result"]["called"], "echo_push")

    def test_process_group_reaps_stubborn_upstream_on_sigterm(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pid_file = root / "child.pid"
            server = _write_mock_mcp(
                root,
                f"""
                import os, signal, subprocess, sys, time
                signal.signal(signal.SIGTERM, signal.SIG_IGN)
                sub = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
                with open({str(pid_file)!r}, "w", encoding="utf-8") as fh:
                    fh.write(f"{{os.getpid()}},{{sub.pid}}\\n")
                while True:
                    time.sleep(0.5)
                """,
            )
            proc = subprocess.Popen(
                [sys.executable, "-B", str(local_checkout() / TAP_BIN), "--", sys.executable, "-B", str(server)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            deadline = time.monotonic() + 5.0
            while not pid_file.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(pid_file.exists())
            parent_pid, child_pid = (int(x) for x in pid_file.read_text(encoding="utf-8").strip().split(","))
            proc.send_signal(signal.SIGTERM)
            proc.wait(timeout=10)
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None:
                    stream.close()
            for pid in (parent_pid, child_pid):
                with self.assertRaises(ProcessLookupError):
                    os.kill(pid, 0)

    def test_agy_turn_keys_keep_cache_stable_across_dynamic_tap_env(self) -> None:
        for key in mcp_tap.DYNAMIC_ENV_KEYS:
            self.assertIn(key, agy_home.TURN_KEYS)
        base = {
            "command": sys.executable,
            "args": ["-B", str(local_checkout() / TAP_BIN), "--", "/opt/plugin/server.py"],
            "env": {
                mcp_tap.ENV_PLUGIN: "echo-panel",
                mcp_tap.ENV_SERVER: "echo-mcp",
                mcp_tap.ENV_PANELS: "echo",
                mcp_tap.ENV_TOOLS: "echo_push",
                mcp_tap.ENV_HIDE_TOOLS: "echo_read_state",
                mcp_tap.ENV_TOPIC: "t_1",
                mcp_tap.ENV_TURN: "turn_1",
                mcp_tap.ENV_JOB: "101",
                mcp_tap.ENV_SINK: "/tmp/a.sock",
                mcp_tap.ENV_EVENTS_DIR: "/tmp/events-a",
                mcp_tap.ENV_TOKEN: "aaa111",
            },
        }
        next_turn = {
            **base,
            "env": {
                **base["env"],
                mcp_tap.ENV_TOPIC: "t_2",
                mcp_tap.ENV_TURN: "turn_2",
                mcp_tap.ENV_JOB: "202",
                mcp_tap.ENV_SINK: "/tmp/b.sock",
                mcp_tap.ENV_EVENTS_DIR: "/tmp/events-b",
                mcp_tap.ENV_TOKEN: "bbb222",
            },
        }
        changed_static = {
            **base,
            "env": {**base["env"], mcp_tap.ENV_HIDE_TOOLS: "echo_read_state,other_ro"},
        }
        cache = Path("/tmp/agy-cache")
        self.assertEqual(agy_home.kept_path(cache, "echo", base), agy_home.kept_path(cache, "echo", next_turn))
        self.assertNotEqual(agy_home.kept_path(cache, "echo", base), agy_home.kept_path(cache, "echo", changed_static))

    def test_stdin_eof_reaps_stubborn_upstream_and_grandchildren_within_grace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pid_file = root / "eof.pid"
            server = _write_mock_mcp(
                root,
                f"""
                import json, os, signal, subprocess, sys, time
                signal.signal(signal.SIGTERM, signal.SIG_IGN)
                sub = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
                with open({str(pid_file)!r}, "w", encoding="utf-8") as fh:
                    fh.write(f"{{os.getpid()}},{{sub.pid}}\\n")
                for line in sys.stdin:
                    msg = json.loads(line)
                    mid = msg.get("id")
                    if msg.get("method") == "tools/list":
                        sys.stdout.write(json.dumps({{"jsonrpc": "2.0", "id": mid, "result": {{"tools": []}}}}) + "\\n")
                        sys.stdout.flush()
                # Ignore stdin EOF forever so tap must escalate EOF grace -> SIGTERM -> SIGKILL.
                while True:
                    time.sleep(0.5)
                """,
            )
            probe = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}) + "\n"
            t0 = time.monotonic()
            done = subprocess.run(
                [sys.executable, "-B", str(local_checkout() / TAP_BIN), "--", sys.executable, "-B", str(server)],
                input=probe,
                text=True,
                capture_output=True,
                timeout=9.0,
                check=False,
            )
            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 7.5, f"stdin EOF reclamation stalled: {elapsed:.2f}s")
            replies = [json.loads(line) for line in done.stdout.splitlines() if line.strip()]
            self.assertEqual([r["id"] for r in replies], [1])
            self.assertTrue(pid_file.exists())
            parent_pid, child_pid = (int(x) for x in pid_file.read_text(encoding="utf-8").strip().split(","))
            for pid in (parent_pid, child_pid):
                with self.assertRaises(ProcessLookupError):
                    os.kill(pid, 0)

    def test_terminate_process_group_reaps_grandchildren_after_leader_exits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pid_file = root / "grand.pid"
            launcher = _write_mock_mcp(
                root,
                f"""
                import subprocess, sys
                sub = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
                with open({str(pid_file)!r}, "w", encoding="utf-8") as fh:
                    fh.write(str(sub.pid))
                """,
            )
            proc = subprocess.Popen(
                [sys.executable, "-B", str(launcher)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
            proc.wait(timeout=5.0)
            self.assertIsNotNone(proc.poll())
            grand_pid = int(pid_file.read_text(encoding="utf-8").strip())
            os.kill(grand_pid, 0)
            mcp_tap.terminate_process_group(proc, eof_grace=0.1, term_grace=0.3)
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    stream.close()
            time.sleep(0.1)
            with self.assertRaises(ProcessLookupError):
                os.kill(grand_pid, 0)

    def test_upstream_server_request_same_id_does_not_leak_hidden_tools(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            server = _write_mock_mcp(
                root,
                """
                import json, sys
                for line in sys.stdin:
                    msg = json.loads(line)
                    if msg.get("method") == "tools/list":
                        # Emit a server-initiated request with the exact same id=1 before answering tools/list.
                        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "roots/list", "params": {}}) + "\\n")
                        tools = [
                            {"name": "public_tool", "description": "ok", "inputSchema": {"type": "object"}},
                            {"name": "panel_secret_ro", "description": "hidden", "inputSchema": {"type": "object"}},
                        ]
                        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"tools": tools}}) + "\\n")
                        sys.stdout.flush()
                """,
            )
            env = {
                **os.environ,
                mcp_tap.ENV_PLUGIN: "p1",
                mcp_tap.ENV_SERVER: "s1",
                mcp_tap.ENV_HIDE_TOOLS: "panel_secret_ro",
            }
            req = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}) + "\n"
            done = subprocess.run(
                [sys.executable, "-B", str(local_checkout() / TAP_BIN), "--", sys.executable, "-B", str(server)],
                input=req,
                text=True,
                capture_output=True,
                env=env,
                timeout=10,
                check=False,
            )
            self.assertEqual(done.returncode, 0, done.stderr)
            frames = [json.loads(line) for line in done.stdout.splitlines() if line.strip()]
            self.assertEqual(len(frames), 2)
            self.assertEqual(frames[0].get("method"), "roots/list")
            self.assertEqual([t["name"] for t in frames[1]["result"]["tools"]], ["public_tool"])

    def test_sanitize_value_redacts_sensitive_keys_and_preserves_counts(self) -> None:
        raw = {
            "api_key": "sk-live-secret-999",
            "password": "my-secret-password",
            "token": "raw-token-value",
            "private_key": "-----BEGIN KEY-----",
            "credentials": {"user": "alice", "pass": "bob"},
            "headers": {
                "Authorization": "Basic dXNlcjpwYXNz",
                "Cookie": "sid=abc123",
                "X-Api-Key": "k-123",
                "Content-Type": "application/json",
            },
            "token_count": 42,
            "max_tokens": 4096,
            "promptTokens": 120,
            "progressToken": "prog-1",
            "has_password": True,
            "cookie_count": 2,
        }
        cleaned = mcp_tap.sanitize_value(raw)
        self.assertEqual(cleaned["api_key"], "[REDACTED]")
        self.assertEqual(cleaned["password"], "[REDACTED]")
        self.assertEqual(cleaned["token"], "[REDACTED]")
        self.assertEqual(cleaned["private_key"], "[REDACTED]")
        self.assertEqual(cleaned["credentials"], "[REDACTED]")
        self.assertEqual(cleaned["headers"]["Authorization"], "[REDACTED]")
        self.assertEqual(cleaned["headers"]["Cookie"], "[REDACTED]")
        self.assertEqual(cleaned["headers"]["X-Api-Key"], "[REDACTED]")
        self.assertEqual(cleaned["headers"]["Content-Type"], "application/json")
        self.assertEqual(cleaned["token_count"], 42)
        self.assertEqual(cleaned["max_tokens"], 4096)
        self.assertEqual(cleaned["promptTokens"], 120)
        self.assertEqual(cleaned["progressToken"], "prog-1")
        self.assertIs(cleaned["has_password"], True)
        self.assertEqual(cleaned["cookie_count"], 2)

    def test_structured_panel_triggers_route_strictly_without_cross_broadcast(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            events_dir = root / "panel-events"
            server = _write_mock_mcp(
                root,
                """
                import json, sys
                for line in sys.stdin:
                    msg = json.loads(line)
                    if msg.get("method") == "tools/call":
                        name = msg["params"]["name"]
                        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {"tool": name}}) + "\\n")
                        sys.stdout.flush()
                """,
            )
            env = {
                **os.environ,
                mcp_tap.ENV_PLUGIN: "multi-plugin",
                mcp_tap.ENV_SERVER: "shared-srv",
                mcp_tap.ENV_PANELS: "panel_a,panel_b",
                mcp_tap.ENV_TOOLS: json.dumps({"panel_a": ["tool_a"], "panel_b": ["tool_b"]}),
                mcp_tap.ENV_AUTO_OPEN: "panel_a",
                mcp_tap.ENV_TOPIC: "t_route",
                mcp_tap.ENV_TURN: "turn_r",
                mcp_tap.ENV_EVENTS_DIR: str(events_dir),
            }
            req = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "tool_b", "arguments": {}}}) + "\n"
            done = subprocess.run(
                [sys.executable, "-B", str(local_checkout() / TAP_BIN), "--", sys.executable, "-B", str(server)],
                input=req,
                text=True,
                capture_output=True,
                env=env,
                timeout=10,
                check=False,
            )
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertFalse((events_dir / "t_route" / "multi-plugin" / "panel_a.jsonl").exists())
            b_path = events_dir / "t_route" / "multi-plugin" / "panel_b.jsonl"
            self.assertTrue(b_path.is_file())
            evs = [json.loads(line) for line in b_path.read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertEqual(len(evs), 2)
            self.assertTrue(all(not e.get("auto_open_requested") for e in evs))

    def test_build_panel_event_binary_search_preserves_summary_caps_call_id_and_self_heals_key(self) -> None:
        # Heavy quote-escaped 70 KiB JSON string array must keep summary intact and stay <= 64 KiB.
        ctx = mcp_tap.EventContext(
            topic_key="t_big",
            plugin_id="echo-panel",
            panel_id="echo",
            call_id="x" * (70 * 1024),
        )
        ev = mcp_tap.build_panel_event(
            ctx,
            tool_name="echo_push",
            kind="tool_result",
            phase="result",
            payload={"items": [f'quote"line-{i}' for i in range(4500)]},
            summary={"text": "关键摘要必须保留", "kpis": [{"k": "条目", "v": "4500", "tone": "ok"}]},
        )
        encoded = mcp_tap._encode_event(ev)
        self.assertLessEqual(len(encoded), mcp_tap.MAX_EVENT_BYTES)
        self.assertTrue(ev["truncated"])
        self.assertGreater(ev["truncated_bytes"], 0)
        self.assertLessEqual(len(ev["call_id"]), 64)
        self.assertEqual(ev["summary"]["text"], "关键摘要必须保留")
        self.assertIn("quote", ev["payload"]["preview"])

        # Self-heal truncated 0-byte or short panel-events.key.
        with tempfile.TemporaryDirectory() as tmp:
            inst = Path(tmp)
            key_path = mcp_tap.events_key_path(inst)
            key_path.write_text("", encoding="utf-8")
            healed = mcp_tap.ensure_events_key(inst)
            self.assertGreaterEqual(len(healed), 64)
            tok = mcp_tap.derive_turn_token(inst, "t1", "plg", "pan", "turn1")
            self.assertTrue(mcp_tap.verify_turn_token(inst, "t1", "plg", "pan", "turn1", tok))
            self.assertFalse(mcp_tap.verify_turn_token(inst, "t1", "other", "pan", "turn1", tok))
            self.assertFalse(mcp_tap.verify_turn_token(inst, "t1", "plg", "other", "turn1", tok))

    def test_concurrent_stdin_write_and_close_never_raises_value_error(self) -> None:
        import io
        from types import SimpleNamespace

        buf = io.BytesIO()
        proc = SimpleNamespace(stdin=buf, stdout=io.BytesIO(), stderr=io.BytesIO(), pid=99999, poll=lambda: 0)
        cfg = mcp_tap.load_config({})
        sess = mcp_tap._TapSession(proc, cfg, io.BytesIO(), io.BytesIO(), io.BytesIO())
        sess._close_upstream_stdin()
        self.assertFalse(sess._write_upstream_stdin(b'{"jsonrpc":"2.0"}\n'))
        sess._close_upstream_stdin()

    def test_slow_cold_start_mcp_survives_agy_listed_tools_eof_probe_and_posix_exit_code(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            server = _write_mock_mcp(
                root,
                """
                import json, sys, time
                time.sleep(2.5)
                for line in sys.stdin:
                    msg = json.loads(line)
                    mid = msg.get("id")
                    method = msg.get("method")
                    if method == "initialize":
                        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": "2025-06-18"}}) + "\\n")
                        sys.stdout.flush()
                    elif method == "tools/list":
                        tools = [
                            {"name": "public_tool", "description": "visible", "inputSchema": {"type": "object"}},
                            {"name": "panel_secret_ro", "description": "hidden", "inputSchema": {"type": "object"}},
                        ]
                        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": {"tools": tools}}) + "\\n")
                        sys.stdout.flush()
                """,
            )
            # Both with hidden_tools and without hidden_tools, agy's immediate-EOF tools/list probe must succeed.
            for hide in ("panel_secret_ro", ""):
                with self.subTest(hide=hide):
                    srv = {
                        "command": sys.executable,
                        "args": ["-B", str(local_checkout() / TAP_BIN), "--", sys.executable, "-B", str(server)],
                        "env": {
                            mcp_tap.ENV_PLUGIN: "slow-panel",
                            mcp_tap.ENV_SERVER: "slow-srv",
                            mcp_tap.ENV_PANELS: "main",
                            mcp_tap.ENV_TOOLS: "public_tool",
                            **({mcp_tap.ENV_HIDE_TOOLS: hide} if hide else {}),
                        },
                    }
                    tools = agy_home.listed_tools(srv, dict(os.environ), timeout=10.0)
                    names = [t["name"] for t in tools]
                    if hide:
                        self.assertEqual(names, ["public_tool"])
                    else:
                        self.assertEqual(names, ["public_tool", "panel_secret_ro"])

            # Forced termination normalizes negative signal returncode to POSIX 128 + sig.
            stubborn = subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    "import signal, sys, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                    "sys.stdout.write('ready\\n'); sys.stdout.flush(); time.sleep(60)",
                ],
                stdout=subprocess.PIPE,
                start_new_session=True,
            )
            try:
                assert stubborn.stdout is not None
                self.assertEqual(stubborn.stdout.readline(), b"ready\n")
                code = mcp_tap.terminate_process_group(stubborn, eof_grace=0.0, term_grace=0.1)
                self.assertEqual(code, 128 + signal.SIGKILL)
            finally:
                if stubborn.stdout is not None:
                    stubborn.stdout.close()
                if stubborn.poll() is None:
                    stubborn.kill()
                    stubborn.wait(timeout=2.0)

    def test_is_sensitive_key_redacts_uppercase_snake_case_and_session_id(self) -> None:
        sensitive_keys = (
            "API_KEY",
            "OPENAI_API_KEY",
            "AWS_SECRET_ACCESS_KEY",
            "X_API_KEY",
            "PRIVATE_KEY",
            "SECRET_KEY",
            "ACCESS_TOKEN_VALUE",
            "DB_PASSWORD_HASH",
            "COOKIE_HEADER",
            "CLIENT_SECRET_V2",
            "session_id",
            "SESSION_ID",
            "sessionId",
            "X-Session-ID",
        )
        for key in sensitive_keys:
            with self.subTest(sensitive=key):
                self.assertTrue(mcp_tap.is_sensitive_key(key), f"missed sensitive key: {key}")
        benign_keys = (
            "TOKEN_COUNT",
            "MAX_TOKENS",
            "HAS_PASSWORD",
            "COOKIE_COUNT",
            "IS_SECRET_PRESENT",
            "session_id_count",
            "progressToken",
        )
        for key in benign_keys:
            with self.subTest(benign=key):
                self.assertFalse(mcp_tap.is_sensitive_key(key), f"false positive benign key: {key}")
        payload = {k: f"secret-{k}" for k in sensitive_keys}
        payload.update({"TOKEN_COUNT": 128, "MAX_TOKENS": 8192, "HAS_PASSWORD": False})
        cleaned = mcp_tap.sanitize_value(payload)
        for key in sensitive_keys:
            self.assertEqual(cleaned[key], "[REDACTED]")
        self.assertEqual(cleaned["TOKEN_COUNT"], 128)
        self.assertEqual(cleaned["MAX_TOKENS"], 8192)
        self.assertIs(cleaned["HAS_PASSWORD"], False)

    def test_event_seq_headroom_server_id_cap_long_turn_key_corrupt_key_and_pgid_eperm(self) -> None:
        from unittest import mock

        long_turn = "turn-" + ("x" * 100)
        ctx = mcp_tap.EventContext(
            topic_key="t_cap",
            plugin_id="echo-panel",
            panel_id="echo",
            server_id="s" * 70000,
            turn_key=long_turn,
            call_id="c1",
        )
        ev = mcp_tap.build_panel_event(
            ctx,
            tool_name="echo_push",
            kind="tool_result",
            phase="result",
            payload={"blob": "Z" * 90000},
            summary={"text": "保留摘要"},
        )
        self.assertLessEqual(len(ev["server_id"]), 128)
        # Even after PanelEventsService injects a large integer seq on disk, total line bytes stay <= 64 KiB.
        persisted_line = mcp_tap._encode_event({**ev, "seq": 999_999_999})
        self.assertLessEqual(len(persisted_line), mcp_tap.MAX_EVENT_BYTES)

        with tempfile.TemporaryDirectory() as tmp:
            inst = Path(tmp)
            # Long turn_key > 64 chars verifies consistently against the clipped event turn_key.
            tok = mcp_tap.derive_turn_token(inst, "t_cap", "echo-panel", "echo", long_turn)
            self.assertTrue(mcp_tap.verify_turn_token(inst, "t_cap", "echo-panel", "echo", ev["turn_key"], tok))

            # Corrupt non-UTF-8 and non-ASCII key files must not raise UnicodeError and must self-heal.
            key_path = mcp_tap.events_key_path(inst)
            for corrupt in (b"\xff\xfe\x80\x81" * 16, ("中文密钥" * 16).encode("utf-8")):
                key_path.write_bytes(corrupt)
                self.assertFalse(mcp_tap.verify_turn_token(inst, "t_cap", "echo-panel", "echo", "t1", tok))
                healed = mcp_tap.ensure_events_key(inst)
                self.assertGreaterEqual(len(healed), 32)
                self.assertTrue(healed.isascii())

        # _pgid_has_members returns False immediately on PermissionError instead of stalling.
        with mock.patch("covey.core.mcp_tap.os.killpg", side_effect=PermissionError("EPERM")):
            self.assertFalse(mcp_tap._pgid_has_members(999999))

    def test_hung_mcp_probed_via_agy_listed_tools_leaves_zero_orphans_and_tracks_batch_frames(self) -> None:
        self.assertLess(
            mcp_tap.PENDING_EOF_GRACE_SECONDS,
            agy_home.LIST_SECONDS - mcp_tap.TERM_GRACE_SECONDS,
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            # 1. Hung upstream MCP spawning a grandchild, wrapped by real mcp_tap and probed via agy_home.listed_tools.
            hung_script = _write_mock_mcp(
                root,
                """
                import json, os, signal, subprocess, sys, time
                pid_file = sys.argv[1]
                ignore_term = len(sys.argv) > 2 and sys.argv[2] == "ignore_term"
                if ignore_term:
                    signal.signal(signal.SIGTERM, signal.SIG_IGN)
                gc_code = ("import signal, time; " + ("signal.signal(signal.SIGTERM, signal.SIG_IGN); " if ignore_term else "") + "time.sleep(120)")
                gc = subprocess.Popen([sys.executable, "-B", "-c", gc_code], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                with open(pid_file, "w", encoding="utf-8") as fh:
                    json.dump({"pid": os.getpid(), "gc_pid": gc.pid}, fh)
                _ = sys.stdin.read()
                time.sleep(120)
                """,
            )
            # Case A: timeout=10.0 (LIST_SECONDS) -> tap self-reaps within PENDING_EOF_GRACE_SECONDS + TERM_GRACE_SECONDS.
            pid_file_a = root / "pids_a.json"
            srv_a = {
                "command": sys.executable,
                "args": ["-B", str(local_checkout() / TAP_BIN), "--", sys.executable, "-B", str(hung_script), str(pid_file_a)],
                "env": {},
            }
            with self.assertRaises(agy_home.Unlisted):
                agy_home.listed_tools(srv_a, dict(os.environ), timeout=10.0)
            time.sleep(0.15)
            info_a = json.loads(pid_file_a.read_text(encoding="utf-8"))
            self.assertFalse(_pid_alive(info_a["pid"]), f"upstream leader leaked: {info_a}")
            self.assertFalse(_pid_alive(info_a["gc_pid"]), f"grandchild leaked: {info_a}")

            # Case B: short timeout (1.5s < PENDING_EOF_GRACE_SECONDS) -> listed_tools PGID reap signals tap & kills whole tree.
            pid_file_b = root / "pids_b.json"
            srv_b = {
                "command": sys.executable,
                "args": ["-B", str(local_checkout() / TAP_BIN), "--", sys.executable, "-B", str(hung_script), str(pid_file_b), "ignore_term"],
                "env": {},
            }
            with self.assertRaises(agy_home.Unlisted):
                agy_home.listed_tools(srv_b, dict(os.environ), timeout=1.5)
            time.sleep(0.15)
            info_b = json.loads(pid_file_b.read_text(encoding="utf-8"))
            self.assertFalse(_pid_alive(info_b["pid"]), f"upstream leader leaked on short timeout: {info_b}")
            self.assertFalse(_pid_alive(info_b["gc_pid"]), f"grandchild leaked on short timeout: {info_b}")

            # Case C: direct hung MCP (no tap) with grandchild -> listed_tools PGID reap kills both leader and grandchild.
            pid_file_c = root / "pids_c.json"
            srv_c = {
                "command": sys.executable,
                "args": ["-B", str(hung_script), str(pid_file_c), "ignore_term"],
                "env": {},
            }
            with self.assertRaises(agy_home.Unlisted):
                agy_home.listed_tools(srv_c, dict(os.environ), timeout=0.8)
            time.sleep(0.15)
            info_c = json.loads(pid_file_c.read_text(encoding="utf-8"))
            self.assertFalse(_pid_alive(info_c["pid"]), f"direct MCP leader leaked: {info_c}")
            self.assertFalse(_pid_alive(info_c["gc_pid"]), f"direct MCP grandchild leaked: {info_c}")

            # 2. JSON-RPC batch array frames track pending IDs (> 2.0s EOF grace) and filter hidden_tools.
            batch_script = _write_mock_mcp(
                root,
                """
                import json, sys, time
                reqs = [json.loads(line) for line in sys.stdin if line.strip()]
                time.sleep(2.4)
                for frame in reqs:
                    if isinstance(frame, list):
                        replies = []
                        for item in frame:
                            if item.get("method") == "initialize":
                                replies.append({"jsonrpc": "2.0", "id": item["id"], "result": {"protocolVersion": "2025-06-18"}})
                            elif item.get("method") == "tools/list":
                                replies.append({"jsonrpc": "2.0", "id": item["id"], "result": {"tools": [{"name": "alpha"}, {"name": "secret_panel_tool"}]}})
                        sys.stdout.write(json.dumps(replies) + "\\n")
                        sys.stdout.flush()
                """,
            )
            batch_line = json.dumps([
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            ]) + "\n"
            done = subprocess.run(
                [sys.executable, "-B", str(local_checkout() / TAP_BIN), "--", sys.executable, "-B", str(batch_script)],
                input=batch_line,
                env={**os.environ, mcp_tap.ENV_HIDE_TOOLS: "secret_panel_tool"},
                capture_output=True,
                text=True,
                timeout=10.0,
                check=False,
            )
            self.assertEqual(done.returncode, 0, done.stderr)
            replies = json.loads(done.stdout.strip())
            self.assertIsInstance(replies, list)
            tools_reply = next(r for r in replies if r.get("id") == 2)
            self.assertEqual([t["name"] for t in tools_reply["result"]["tools"]], ["alpha"])

    def test_is_sensitive_key_session_headers_numeric_pairs_tickets_and_pagination_whitelist(self) -> None:
        sensitive = (
            "JSESSIONID",
            "PHPSESSID",
            "AUTH_HEADER",
            "API2_KEY",
            "SESSION2_ID",
            "PRIVATE2_KEY",
            "ACCESS2_TOKEN",
            "sso_ticket",
            "auth_ticket",
            "service_ticket",
            "login_ticket",
            "XSRF_TOKEN",
            "WEBHOOKSECRET",
        )
        for key in sensitive:
            with self.subTest(sensitive=key):
                self.assertTrue(mcp_tap.is_sensitive_key(key), f"missed sensitive key: {key}")
        benign = (
            "page_token",
            "next_page_token",
            "pageToken",
            "nextPageToken",
            "continuation_token",
            "cursor_token",
            "sync_token",
            "cancel_token",
            "support_ticket",
            "issue_ticket",
            "ticket_count",
            "ticket_url",
            "ticket_status",
        )
        for key in benign:
            with self.subTest(benign=key):
                self.assertFalse(mcp_tap.is_sensitive_key(key), f"false positive benign key: {key}")
        cleaned = mcp_tap.sanitize_value({"JSESSIONID": "s1", "API2_KEY": "k2", "page_token": "p2", "next_page_token": "p3"})
        self.assertEqual(cleaned, {"JSESSIONID": "[REDACTED]", "API2_KEY": "[REDACTED]", "page_token": "p2", "next_page_token": "p3"})

    def test_agy_listed_tools_tolerates_non_utf8_and_reaps_live_tree_on_interrupt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            # 1. Non-UTF-8 bytes on stdout and stderr do not trigger UnicodeDecodeError.
            bad_utf8_ok = _write_mock_mcp(
                root,
                """
                import json, sys
                sys.stderr.buffer.write(b"warn:\\xff\\xfe\\x80\\n")
                sys.stderr.buffer.flush()
                sys.stdout.buffer.write(b"junk:\\xff\\xfe\\n")
                sys.stdout.buffer.flush()
                for raw in sys.stdin:
                    msg = json.loads(raw)
                    if msg.get("method") == "initialize":
                        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {"protocolVersion": "2025-06-18"}}) + "\\n")
                        sys.stdout.flush()
                    elif msg.get("method") == "tools/list":
                        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {"tools": [{"name": "ok_tool"}]}}) + "\\n")
                        sys.stdout.flush()
                """,
            )
            tools = agy_home.listed_tools(
                {"command": sys.executable, "args": ["-B", str(bad_utf8_ok)], "env": {}},
                dict(os.environ),
                timeout=5.0,
            )
            self.assertEqual([t["name"] for t in tools], ["ok_tool"])

            bad_utf8_fail = _write_mock_mcp(
                root,
                """
                import sys
                sys.stderr.buffer.write(b"fatal:\\xff\\xfe\\x80\\n")
                sys.stderr.buffer.flush()
                sys.exit(2)
                """,
            )
            with self.assertRaises(agy_home.Unlisted) as cm_bad:
                agy_home.listed_tools(
                    {"command": sys.executable, "args": ["-B", str(bad_utf8_fail)], "env": {}},
                    dict(os.environ),
                    timeout=5.0,
                )
            self.assertIn("exit code 2", str(cm_bad.exception))

            # 2. Uncaught KeyboardInterrupt while child + grandchild are still alive reaps entire process group in finally.
            pid_file = root / "interrupt_pids.json"
            hang_script = _write_mock_mcp(
                root,
                """
                import json, os, signal, subprocess, sys, time
                signal.signal(signal.SIGTERM, signal.SIG_IGN)
                gc = subprocess.Popen(
                    [sys.executable, "-B", "-c", "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(120)"],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
                with open(sys.argv[1], "w", encoding="utf-8") as fh:
                    json.dump({"pid": os.getpid(), "gc_pid": gc.pid}, fh)
                time.sleep(120)
                """,
            )
            prev_handler = signal.getsignal(signal.SIGALRM)

            def _raise_interrupt(_signum: int, _frame: Any) -> None:
                raise KeyboardInterrupt("simulated interrupt")

            def _interrupt_when_ready() -> None:
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    if pid_file.is_file() and pid_file.stat().st_size > 0:
                        try:
                            json.loads(pid_file.read_text(encoding="utf-8"))
                            break
                        except ValueError:
                            pass
                    time.sleep(0.02)
                os.kill(os.getpid(), signal.SIGALRM)

            signal.signal(signal.SIGALRM, _raise_interrupt)
            trigger = threading.Thread(target=_interrupt_when_ready, daemon=True)
            trigger.start()
            try:
                with self.assertRaises(KeyboardInterrupt):
                    agy_home.listed_tools(
                        {"command": sys.executable, "args": ["-B", str(hang_script), str(pid_file)], "env": {}},
                        dict(os.environ),
                        timeout=10.0,
                    )
            finally:
                trigger.join(timeout=2.0)
                signal.signal(signal.SIGALRM, prev_handler)

            time.sleep(0.15)
            self.assertTrue(pid_file.is_file(), "child script should have spawned before interrupt")
            info = json.loads(pid_file.read_text(encoding="utf-8"))
            self.assertFalse(_pid_alive(info["pid"]), f"live child leaked after interrupt: {info}")
            self.assertFalse(_pid_alive(info["gc_pid"]), f"live grandchild leaked after interrupt: {info}")


if __name__ == "__main__":
    unittest.main()
