"""Unit tests for the thin stdio MCP tap shim (core/mcp_tap.py & bin/covey_mcp_tap.py) and agy cache compatibility."""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

from covey.backends.agy import home as agy_home
from covey.core import mcp_tap

REPO = Path(__file__).resolve().parent.parent
TAP_BIN = REPO / "bin" / "covey_mcp_tap.py"


def _write_mock_mcp(directory: Path, body: str) -> Path:
    script = directory / "mock_mcp.py"
    script.write_text(textwrap.dedent(body).lstrip(), encoding="utf-8")
    return script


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
                [sys.executable, "-B", str(TAP_BIN), "--", sys.executable, "-B", str(server)],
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
                [sys.executable, "-B", str(TAP_BIN), "--", sys.executable, "-B", str(server)],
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

            jsonl = events_dir / "t_ord" / "echo.jsonl"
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
                [sys.executable, "-B", str(TAP_BIN), "--", sys.executable, "-B", str(server)],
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
                [sys.executable, "-B", str(TAP_BIN), "--", sys.executable, "-B", str(server)],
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
            "args": ["-B", str(TAP_BIN), "--", "/opt/plugin/server.py"],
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


if __name__ == "__main__":
    unittest.main()
