"""End-to-end integration tests for stage 1A-2 sandboxed panel runtime with a minimal Echo sample panel plugin."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from support import local_dirs

from covey.app.plugins import panel_events, plugin_topic_steer
from covey.app.plugins.manager import PluginManager
from covey.app.web import web_plugins
from covey.core import (
    plugin_cache,
    plugin_inject,
    plugin_manifest,
    plugin_market,
    plugin_store,
    spaces,
)
from covey.core.state import write_json
from covey.core.tool_limits_map import CONSULT, PROXY, READ
from covey.core.topics import topic_file
from covey.service import plugin_dev

REPO = Path(__file__).resolve().parent.parent


def build_echo_sample_plugin(
    plugin_root: Path,
    *,
    plugin_id: str = "echo-panel",
    mount_mode: str = "on_demand",
    panel_only_server: bool = False,
    panel_topic_read: bool = True,
) -> Path:
    """Create a minimal zero-external-network Echo sample panel plugin (ready for 1B host integration)."""
    panel_dir = plugin_root / "panels" / "echo"
    server_dir = plugin_root / "server"
    tests_dir = plugin_root / "tests"
    panel_dir.mkdir(parents=True, exist_ok=True)
    server_dir.mkdir(parents=True, exist_ok=True)
    tests_dir.mkdir(parents=True, exist_ok=True)

    (plugin_root / "README.md").write_text("# Echo 样板面板\n\n最小的不连外网沙箱面板联调样板。\n", encoding="utf-8")
    (tests_dir / "test_smoke.py").write_text(
        "import unittest\n\nclass SmokeTest(unittest.TestCase):\n    def test_ok(self):\n        self.assertTrue(True)\n",
        encoding="utf-8",
    )
    (panel_dir / "style.css").write_text(
        textwrap.dedent(
            """
            body { margin: 0; font-family: system-ui, sans-serif; background: var(--bg, #f7f5f0); color: var(--fg, #1f1f1f); }
            .echo-shell { padding: 12px; display: flex; flex-direction: column; gap: 10px; }
            .echo-card { border: 1px solid var(--line, #ddd); border-radius: 8px; padding: 10px; background: var(--surface, #fff); }
            """
        ).lstrip(),
        encoding="utf-8",
    )
    (panel_dir / "app.js").write_text(
        textwrap.dedent(
            """
            (function () {
              var boot = window.COVEY_PANEL_BOOT || {};
              var token = String(boot.token || "");
              var logEl = document.getElementById("echo-log");
              var btn = document.getElementById("echo-refresh");
              function post(msg) {
                if (window.parent && window.parent !== window) {
                  window.parent.postMessage(Object.assign({ __coveyPanel: 1, token: token }, msg), "*");
                }
              }
              window.addEventListener("message", function (ev) {
                var data = ev.data;
                if (!data || data.__coveyPanel !== 1 || data.token !== token) return;
                if (logEl) {
                  var row = document.createElement("div");
                  row.textContent = String(data.type || "msg") + ": " + JSON.stringify(data.event || data.data || data.context || {});
                  logEl.appendChild(row);
                }
              });
              if (btn) {
                btn.addEventListener("click", function () {
                  post({ type: "tool_call_read", reqId: "req-1", tool: "echo_read_state", args: { q: "panel" } });
                });
              }
              post({ type: "ready", sdkVersion: 1 });
            })();
            """
        ).lstrip(),
        encoding="utf-8",
    )
    (panel_dir / "index.html").write_text(
        textwrap.dedent(
            """
            <!doctype html>
            <html lang="zh-CN">
            <head>
              <meta charset="utf-8">
              <title>Echo 样板面板</title>
              <link rel="stylesheet" href="./style.css">
            </head>
            <body>
              <main class="echo-shell">
                <section class="echo-card">
                  <h3>Echo 样板面板</h3>
                  <button id="echo-refresh" type="button">刷新状态</button>
                  <div id="echo-log"></div>
                </section>
              </main>
              <script src="./app.js"></script>
            </body>
            </html>
            """
        ).lstrip(),
        encoding="utf-8",
    )

    (server_dir / "mcp_server.py").write_text(
        textwrap.dedent(
            """
            import json
            import os
            import sys

            TOOLS = [
                {
                    "name": "echo_read_state",
                    "description": "面板只读状态查询（不进模型工具列表）",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"q": {"type": "string"}},
                    },
                },
                {
                    "name": "echo_push_note",
                    "description": "向 Echo 面板推送一条摘要记录",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"note": {"type": "string"}},
                        "required": ["note"],
                    },
                },
            ]

            for raw in sys.stdin:
                text = raw.strip()
                if not text:
                    continue
                msg = json.loads(text)
                mid = msg.get("id")
                method = msg.get("method")
                if method == "initialize":
                    reply = {
                        "jsonrpc": "2.0",
                        "id": mid,
                        "result": {
                            "protocolVersion": "2025-06-18",
                            "capabilities": {"tools": {"listChanged": False}},
                            "serverInfo": {"name": "echo-mcp", "version": "1.0.0"},
                        },
                    }
                elif method == "tools/list":
                    reply = {"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}}
                elif method == "tools/call":
                    params = msg.get("params") or {}
                    name = params.get("name")
                    args = params.get("arguments") or {}
                    meta = params.get("_meta") or {}
                    covey_meta = meta.get("covey") or {}
                    if name == "echo_read_state":
                        reply = {
                            "jsonrpc": "2.0",
                            "id": mid,
                            "result": {
                                "pid": os.getpid(),
                                "topic_key": covey_meta.get("topic_key", ""),
                                "workdir": covey_meta.get("workdir", ""),
                                "caller": covey_meta.get("caller", ""),
                                "echo_args": args,
                            },
                        }
                    elif name == "echo_push_note":
                        note = str(args.get("note") or "")
                        reply = {
                            "jsonrpc": "2.0",
                            "id": mid,
                            "result": {
                                "content": [{"type": "text", "text": f"已记录：{note}"}],
                                "_meta": {
                                    "covey_panel": {
                                        "text": f"Echo 更新：{note}",
                                        "kpis": [{"k": "模式", "v": "Echo", "tone": "ok"}],
                                        "attention": True,
                                    }
                                },
                            },
                        }
                    else:
                        reply = {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"unknown tool: {name}"}}
                elif mid is None:
                    continue
                else:
                    reply = {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"unknown method: {method}"}}
                sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\\n")
                sys.stdout.flush()
            """
        ).lstrip(),
        encoding="utf-8",
    )

    tools_decl = (
        [{"name": "echo_read_state", "visibility": ["panel"], "side_effect": "read_only"}]
        if panel_only_server
        else [
            {"name": "echo_read_state", "visibility": ["panel"], "side_effect": "read_only"},
            {"name": "echo_push_note", "visibility": ["model"], "side_effect": "write"},
        ]
    )
    panel_entry = {
        "id": "echo",
        "title": "Echo 样板",
        "description": "最小沙箱面板样板，验证事件流、只读直调与不连外网的装配",
        "icon": "activity",
        "entry": "panels/echo/index.html",
        "assets_dir": "panels/echo",
        "placement": "topic_rail",
        "rpc_backend": "mcp",
        "mcp_server": "echo-mcp",
        "trigger_tools": [] if panel_only_server else ["echo_push_note"],
        "auto_open": False if panel_only_server else True,
        "scopes": ["topic"],
    }
    manifest = {
        "manifest_version": 1,
        "id": plugin_id,
        "name": f"Echo 样板 ({plugin_id})",
        "version": "1.0.0",
        "description": "严格沙箱面板阶段联调用最小 Echo 样板插件",
        "publisher": "covey-test",
        "homepage": "https://github.com/ericxk/covey",
        "license": "MIT",
        "official_protocol": True,
        "engines": {"covey": ">=0.3.0", "plugin_protocol": 1},
        "runtime": None,
        "contributes": {
            "panels": [panel_entry],
            "mcp_servers": [
                {
                    "id": "echo-mcp",
                    "transport": "stdio",
                    "command": "${plugin_dir}/server/mcp_server.py",
                    "args": [],
                    "scopes": ["topic"],
                    "mount_mode": mount_mode,
                    "eager_hint": "lazy",
                    "timeout_seconds": 20,
                    "env_keys": ["COVEY_PLUGIN_ID", "COVEY_PLUGIN_DIR"],
                    "tools": tools_decl,
                }
            ],
        },
        "permissions": {
            "network_hosts": [],
            "local_data": False,
            "connections": [],
            "write_confirmation": "confirm_always",
            "risk_level": "low",
            "panel_open": True,
            "panel_topic_read": panel_topic_read,
            "panel_confirm_steer": True,
            "summary": ["在右侧栏展示 Echo 样板面板并支持只读查询"],
        },
    }
    write_json(plugin_root / "covey-plugin.json", manifest)
    return plugin_root


def _register_installed(paths: plugin_store.PluginPaths, plugin_id: str, version_dir: Path, *, enabled: bool = True) -> None:
    plugin_store.ensure_layout(paths)
    reg = plugin_store.read_registry(paths)
    reg[plugin_id] = {
        "plugin_id": plugin_id,
        "enabled": enabled,
        "current_version": "1.0.0",
        "runtime_kind": "declarative",
        "activation": "declarative",
    }
    with plugin_cache.writing():
        write_json(paths.registry_file, {"schema_version": 1, "plugins": reg})


class _FakeAccess:
    def proxy_chat(self, chat_id: str) -> bool:
        return False

    def space_of(self, chat_id: str) -> str:
        return spaces.PERSONAL if chat_id == "oc_personal" else spaces.TEAM


class PanelRuntimeE2ETests(unittest.TestCase):
    def test_echo_sample_validate_conformance_inject_tap_events_bundle_and_panel_call(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_root = root / "data"
            state_dir = root / "state"
            workdir = root / "workspace"
            workdir.mkdir(parents=True, exist_ok=True)
            paths = plugin_store.PluginPaths(data_root, state_dir)

            # 1. Install Echo sample plugin and run static V12/V13 + black-box V10 conformance.
            echo_dir = paths.plugin_version_dir("echo-panel", "1.0.0")
            build_echo_sample_plugin(echo_dir, plugin_id="echo-panel")
            val = plugin_dev.validate_plugin(echo_dir)
            self.assertEqual(val["errors"], [], val)
            self.assertEqual(val["warnings"], [], val)
            conf = plugin_dev.run_conformance_checks(echo_dir, timeout=10.0)
            self.assertTrue(conf["ok"], conf)
            check_names = {c["name"] for c in conf["checks"]}
            self.assertIn("panel_echo_bundle", check_names)
            self.assertIn("panel_mcp_echo-mcp", check_names)

            _register_installed(paths, "echo-panel", echo_dir)
            rebuilt = plugin_store.rebuild_active_panels(paths)
            self.assertEqual(len(rebuilt["panels"]), 1)
            self.assertTrue(paths.active_panels_index_file.is_file())

            # Create ordinary topic record.
            topic_id = "t_echo_1"
            write_json(
                topic_file(state_dir, topic_id),
                {
                    "topic_id": topic_id,
                    "chat_id": "oc_personal",
                    "harness_id": "codex",
                    "title": "Echo 端到端测试话题",
                    "workdir": str(workdir),
                },
            )

            ctx_topic = SimpleNamespace(
                state_dir=state_dir,
                topic_id=topic_id,
                workdir=workdir,
                device="",
                options={},
            )

            # 2. Before binding: on_demand panel MCP is NOT mounted, while topic turn gets one-line active-panels/INDEX.md note.
            bundle_unbound = plugin_inject.prepare_turn(ctx_topic, paths=paths, topic_id=topic_id, turn_key="turn_0", job_id="1")
            self.assertEqual(bundle_unbound.mcp_servers, ())
            self.assertEqual(bundle_unbound.panels_index, paths.active_panels_index_file)
            note = plugin_inject.panels_prompt_note(bundle_unbound)
            self.assertIn("active-panels/INDEX.md", note)
            self.assertIn("echo-panel:echo", note)

            # Restricted turns & butler/lead turns receive neither panel MCP nor active-panels hint.
            for lim in (CONSULT, PROXY, READ):
                ctx_lim = SimpleNamespace(state_dir=state_dir, topic_id=topic_id, workdir=workdir, device="", options={"tool_limit": lim})
                b_lim = plugin_inject.prepare_turn(ctx_lim, paths=paths, topic_id=topic_id)
                self.assertEqual(b_lim.mcp_servers, ())
                self.assertIsNone(b_lim.panels_index)
                self.assertEqual(plugin_inject.panels_prompt_note(b_lim), "")
            for role_kwargs in ({"is_butler": True}, {"is_lead": True}):
                b_role = plugin_inject.prepare_turn(ctx_topic, paths=paths, topic_id=topic_id, **role_kwargs)
                self.assertEqual(b_role.mcp_servers, ())
                self.assertIsNone(b_role.panels_index)

            # 3. Bind topic -> on_demand mounts and wraps with covey_mcp_tap.py.
            runtime = SimpleNamespace(
                access=_FakeAccess(),
                jobs=None,
                plugins=PluginManager(paths),
                log=lambda _msg: None,
                shutdown=threading.Event(),
            )
            steer_svc = plugin_topic_steer.PluginTopicSteer(runtime, paths, SimpleNamespace(state_dir=state_dir))
            steer_svc.bind_topic("echo-panel", topic_id, ["echo"])

            events_svc = panel_events.PanelEventsService(paths, state_dir, runtime=runtime)
            got_event = threading.Event()
            seen_events: list[dict] = []

            def on_panel_ev(ev: dict) -> None:
                seen_events.append(ev)
                if ev.get("kind") == "tool_result":
                    got_event.set()

            events_svc.add_listener(on_panel_ev)
            events_svc.start()
            try:
                bundle_bound = plugin_inject.prepare_turn(
                    ctx_topic,
                    paths=paths,
                    topic_id=topic_id,
                    turn_key="turn_e2e",
                    job_id="77",
                )
                self.assertEqual(len(bundle_bound.mcp_servers), 1)
                srv = bundle_bound.mcp_servers[0]
                self.assertTrue(srv.tapped)
                self.assertEqual(srv.hidden_tools, ("echo_read_state",))
                self.assertIn("covey_mcp_tap.py", srv.args[1])

                # 4. Run the real tapped MCP server process end-to-end.
                cfg = srv.mcp_config_entry()
                frames = "".join(
                    json.dumps(f, ensure_ascii=False) + "\n"
                    for f in (
                        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                        {"jsonrpc": "2.0", "method": "notifications/initialized"},
                        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "echo_push_note", "arguments": {"note": "联调打通"}}},
                    )
                )
                done = subprocess.run(
                    [cfg["command"], *cfg["args"]],
                    input=frames,
                    text=True,
                    capture_output=True,
                    env={**os.environ, **cfg["env"]},
                    timeout=10,
                    check=False,
                )
                self.assertEqual(done.returncode, 0, done.stderr)
                replies = {r["id"]: r for r in (json.loads(line) for line in done.stdout.splitlines() if line.strip())}
                # Panel-only tool echo_read_state is hidden from model tools/list.
                self.assertEqual([t["name"] for t in replies[2]["result"]["tools"]], ["echo_push_note"])
                self.assertIn("已记录：联调打通", replies[3]["result"]["content"][0]["text"])

                # Bridge PanelEventsService received UDS wakeup and monotonic seq ring entries.
                self.assertTrue(got_event.wait(5.0), f"seen_events={seen_events!r}")
                ring = events_svc.recent(topic_id, "echo-panel", "echo", limit=16)
                self.assertGreaterEqual(len(ring), 2)
                result_ev = next(e for e in ring if e["kind"] == "tool_result")
                self.assertEqual(result_ev["tool"], "echo_push_note")
                self.assertTrue(result_ev.get("auto_open_requested"))
                self.assertEqual(result_ev["summary"]["text"], "Echo 更新：联调打通")
                self.assertEqual(result_ev["summary"]["kpis"][0]["v"], "Echo")
            finally:
                events_svc.close()

            # 5. WebPlugins.panel_bundle & WebPlugins.panel_call (with 300s idle-reaped stdio MCP pool).
            env_stub = SimpleNamespace(runtime=runtime, state_dir=state_dir, default_workdir=workdir)
            wp = web_plugins.WebPlugins(env_stub)
            try:
                bundle_resp = wp.panel_bundle("echo-panel", "echo")
                self.assertIn("sha256", bundle_resp)
                self.assertIn("html", bundle_resp)
                self.assertLessEqual(bundle_resp["bytes"], plugin_manifest.PANEL_MAX_TOTAL_BYTES)
                self.assertIn("Echo 样板面板", bundle_resp["html"])
                not_mod = wp.panel_bundle("echo-panel", "echo", if_none_match=bundle_resp["sha256"])
                self.assertTrue(not_mod["not_modified"])
                self.assertNotIn("html", not_mod)
                # Standard HTTP ETag formats ("sha", W/"sha", uppercase) also match.
                for etag in (f'"{bundle_resp["sha256"]}"', f'W/"{bundle_resp["sha256"].upper()}"'):
                    nm = wp.panel_bundle("echo-panel", "echo", if_none_match=etag)
                    self.assertTrue(nm["not_modified"])

                # Non-JSON float("nan") rejected cleanly with ValueError (allow_nan=False).
                with self.assertRaises(ValueError):
                    wp.panel_call("echo-panel", "echo", "echo_read_state", {"q": float("nan")}, topic_key=topic_id)

                # Unbound topic rejected by panel_call.
                write_json(
                    topic_file(state_dir, "t_unbound"),
                    {"topic_id": "t_unbound", "chat_id": "oc_personal", "harness_id": "codex", "workdir": str(workdir)},
                )
                with self.assertRaises(PermissionError):
                    wp.panel_call("echo-panel", "echo", "echo_read_state", {"q": "x"}, topic_key="t_unbound")

                # Read-only panel tool call: Bridge overwrites any spoofed _meta / topic_key / workdir.
                c1 = wp.panel_call(
                    "echo-panel",
                    "echo",
                    "echo_read_state",
                    {"q": "hello", "_meta": {"covey": {"topic_key": "fake", "workdir": "/etc"}}},
                    topic_key=topic_id,
                )
                self.assertTrue(c1["ok"])
                self.assertEqual(c1["backend"], "mcp")
                self.assertEqual(c1["data"]["topic_key"], topic_id)
                self.assertEqual(c1["data"]["workdir"], str(workdir.resolve()))
                self.assertEqual(c1["data"]["caller"], "panel")
                pid1 = c1["data"]["pid"]

                # Second call reuses the exact same pooled MCP process.
                c2 = wp.panel_call("echo-panel", "echo", "echo_read_state", {"q": "again"}, topic_key=topic_id)
                self.assertEqual(c2["data"]["pid"], pid1)

                # Write / model-only tool rejected by panel_call.
                with self.assertRaises(PermissionError):
                    wp.panel_call("echo-panel", "echo", "echo_push_note", {"note": "x"}, topic_key=topic_id)

                # > 32 KiB args rejected.
                with self.assertRaises(ValueError):
                    wp.panel_call("echo-panel", "echo", "echo_read_state", {"q": "x" * (33 * 1024)}, topic_key=topic_id)

                # Verify idle reaping closes the pooled process cleanly.
                wp._panel_mcp_pool.idle_seconds = 0.15
                wp.panel_call("echo-panel", "echo", "echo_read_state", {"q": "rearm"}, topic_key=topic_id)
                time.sleep(0.35)
                self.assertIsNone(wp._panel_mcp_pool.active_pid("echo-panel", "echo-mcp"))
            finally:
                wp.close_panel_mcps()
                runtime.plugins.close()

    def test_max_2_concurrent_panel_mcps_unhealthy_skip_and_panel_only_server_skip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = plugin_store.PluginPaths(root / "data", root / "state")
            topic_id = "t_cap"
            write_json(
                topic_file(root / "state", topic_id),
                {"topic_id": topic_id, "chat_id": "oc_personal", "harness_id": "codex", "workdir": str(root)},
            )
            # Install 3 panel plugins + 1 panel-only server plugin + 1 unhealthy plugin.
            for pid in ("pan-a", "pan-b", "pan-c", "pan-bad"):
                d = paths.plugin_version_dir(pid, "1.0.0")
                build_echo_sample_plugin(d, plugin_id=pid, mount_mode="on_demand")
                _register_installed(paths, pid, d)
            d_only = paths.plugin_version_dir("pan-ro", "1.0.0")
            build_echo_sample_plugin(d_only, plugin_id="pan-ro", mount_mode="on_demand", panel_only_server=True)
            _register_installed(paths, "pan-ro", d_only)

            # Mark pan-bad unhealthy in runtime.json.
            write_json(paths.runtime_file, {"plugins": {"pan-bad": {"status": "error_paused", "circuit_open": True}}})

            # Bind all 5 plugins with distinct last_active_at so pan-c and pan-b are the 2 most recent.
            bindings = {
                "pan-a::t_cap": {"plugin_id": "pan-a", "topic_id": topic_id, "panel_ids": ["echo"], "active_mcp": True, "last_active_at": 100.0},
                "pan-b::t_cap": {"plugin_id": "pan-b", "topic_id": topic_id, "panel_ids": ["echo"], "active_mcp": True, "last_active_at": 200.0},
                "pan-c::t_cap": {"plugin_id": "pan-c", "topic_id": topic_id, "panel_ids": ["echo"], "active_mcp": True, "last_active_at": 300.0},
                "pan-bad::t_cap": {"plugin_id": "pan-bad", "topic_id": topic_id, "panel_ids": ["echo"], "active_mcp": True, "last_active_at": 400.0},
                "pan-ro::t_cap": {"plugin_id": "pan-ro", "topic_id": topic_id, "panel_ids": ["echo"], "active_mcp": True, "last_active_at": 500.0},
            }
            write_json(paths.topic_bindings_file, {"version": 1, "bindings": bindings})

            ctx = SimpleNamespace(state_dir=root / "state", topic_id=topic_id, workdir=root, device="", options={})
            bundle = plugin_inject.prepare_turn(ctx, paths=paths, topic_id=topic_id, turn_key="turn_cap")
            mounted_plugins = {srv.plugin_id for srv in bundle.mcp_servers}
            self.assertEqual(mounted_plugins, {"pan-b", "pan-c"})
            self.assertTrue(any("pan-bad" in w for w in bundle.warnings))
            self.assertTrue(any("pan-a" in w for w in bundle.warnings))

            # Policy-based on_demand mounting works even without an explicit topic-bindings.json entry.
            ctx_policy = SimpleNamespace(
                state_dir=root / "state",
                topic_id="t_policy_only",
                workdir=root,
                device="",
                options={plugin_inject.PANEL_POLICY_OPTION: {"allow": ["pan-a:echo"]}},
            )
            bundle_policy = plugin_inject.prepare_turn(ctx_policy, paths=paths, topic_id="t_policy_only")
            self.assertEqual({srv.plugin_id for srv in bundle_policy.mcp_servers}, {"pan-a"})

    def test_plugin_rpc_panel_conformance_and_readonly_panel_call(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = plugin_store.PluginPaths(root / "data", root / "state")
            workdir = root / "ws"
            workdir.mkdir(parents=True, exist_ok=True)
            vdir = paths.plugin_version_dir("rpc-panel", "1.0.0")
            (vdir / "panels" / "main").mkdir(parents=True, exist_ok=True)
            (vdir / "server").mkdir(parents=True, exist_ok=True)
            (vdir / "panels" / "main" / "index.html").write_text("<div>rpc panel</div>\n", encoding="utf-8")
            (vdir / "server" / "main.py").write_text(
                textwrap.dedent(
                    """
                    import json, sys
                    initialized = False
                    for raw in sys.stdin:
                        raw = raw.strip()
                        if not raw:
                            continue
                        try:
                            msg = json.loads(raw)
                        except ValueError:
                            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse"}}) + "\\n")
                            sys.stdout.flush()
                            continue
                        mid = msg.get("id")
                        method = msg.get("method")
                        if method == "shutdown":
                            sys.exit(0)
                        if not initialized and method != "initialize":
                            if mid is not None:
                                sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "error": {"code": -32600, "message": "not init"}}) + "\\n")
                                sys.stdout.flush()
                            continue
                        if method == "initialize":
                            initialized = True
                            reply = {"jsonrpc": "2.0", "id": mid, "result": {"ok": True, "protocol": 1, "plugin_id": "rpc-panel", "version": "1.0.0", "capabilities": {}}}
                        elif method == "ping":
                            reply = {"jsonrpc": "2.0", "id": mid, "result": {"ok": True}}
                        elif method == "panel.call":
                            p = msg.get("params") or {}
                            if p.get("panel_id") != "main" or p.get("action") != "get_summary":
                                reply = {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "unknown panel action"}}
                            else:
                                raw_meta = p.get("_meta") or {}
                                meta = raw_meta.get("covey") or {}
                                reply = {"jsonrpc": "2.0", "id": mid, "result": {"mode": p.get("mode"), "topic_key": meta.get("topic_key"), "workdir": meta.get("workdir"), "has_covey": "covey" in raw_meta, "echo": p.get("params")}}
                        elif mid is not None:
                            reply = {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "method not found"}}
                        else:
                            continue
                        sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\\n")
                        sys.stdout.flush()
                    """
                ).lstrip(),
                encoding="utf-8",
            )
            write_json(
                vdir / "covey-plugin.json",
                {
                    "manifest_version": 1,
                    "id": "rpc-panel",
                    "name": "RPC 面板测试",
                    "version": "1.0.0",
                    "description": "验证 plugin_rpc 面板 conformance 与只读 panel_call",
                    "publisher": "covey-test",
                    "homepage": "https://github.com/ericxk/covey",
                    "license": "MIT",
                    "official_protocol": True,
                    "engines": {"covey": ">=0.3.0", "plugin_protocol": 1},
                    "runtime": {
                        "kind": "python_venv",
                        "entry": ["server/main.py"],
                        "python_requires": ">=3.10",
                        "activation": "on_call",
                    },
                    "contributes": {
                        "panels": [
                            {
                                "id": "main",
                                "title": "RPC 面板",
                                "description": "验证 plugin_rpc 只读动作",
                                "icon": "activity",
                                "entry": "panels/main/index.html",
                                "assets_dir": "panels/main",
                                "placement": "topic_rail",
                                "rpc_backend": "plugin_rpc",
                                "scopes": ["topic"],
                            }
                        ]
                    },
                    "permissions": {
                        "network_hosts": [],
                        "local_data": False,
                        "connections": [],
                        "write_confirmation": "confirm_always",
                        "risk_level": "low",
                        "panel_open": True,
                        "summary": ["提供只读 RPC 面板"],
                    },
                },
            )
            conf = plugin_dev.run_conformance_checks(vdir, timeout=10.0)
            self.assertTrue(conf["ok"], conf)
            self.assertIn("panel_call_error_codes", {c["name"] for c in conf["checks"]})
            self.assertIn("panel_main_bundle", {c["name"] for c in conf["checks"]})

            plugin_store.ensure_layout(paths)
            with plugin_cache.writing():
                write_json(
                    paths.registry_file,
                    {
                        "schema_version": 1,
                        "plugins": {
                            "rpc-panel": {
                                "plugin_id": "rpc-panel",
                                "enabled": True,
                                "current_version": "1.0.0",
                                "runtime_kind": "python_venv",
                                "activation": "on_call",
                            }
                        },
                    },
                )
            topic_id = "t_rpc_1"
            write_json(
                topic_file(root / "state", topic_id),
                {"topic_id": topic_id, "chat_id": "oc_personal", "harness_id": "codex", "workdir": str(workdir)},
            )
            runtime = SimpleNamespace(
                access=_FakeAccess(),
                jobs=None,
                plugins=PluginManager(paths),
                log=lambda _msg: None,
                shutdown=threading.Event(),
            )
            steer_svc = plugin_topic_steer.PluginTopicSteer(runtime, paths, SimpleNamespace(state_dir=root / "state"))
            wp = web_plugins.WebPlugins(SimpleNamespace(runtime=runtime, state_dir=root / "state", default_workdir=workdir))
            try:
                # Unbound panel_call is strictly rejected.
                with self.assertRaises(PermissionError):
                    wp.panel_call("rpc-panel", "main", "get_summary", {"k": "v"}, topic_key=topic_id)

                # Bind topic: without panel_topic_read, panel_call succeeds but omits host workdir/repos.
                steer_svc.bind_topic("rpc-panel", topic_id, ["main"])
                res = wp.panel_call("rpc-panel", "main", "get_summary", {"k": "v"}, topic_key=topic_id)
                self.assertTrue(res["ok"])
                self.assertEqual(res["backend"], "plugin_rpc")
                self.assertEqual(res["data"]["mode"], "read_only")
                self.assertEqual(res["data"]["topic_key"], topic_id)
                self.assertTrue(res["data"]["has_covey"])
                self.assertEqual(res["data"]["workdir"], None)
                self.assertEqual(res["data"]["echo"], {"k": "v"})
                # plugin_rpc errors map cleanly to RuntimeError (not internal PluginRpcError).
                with self.assertRaises(RuntimeError):
                    wp.panel_call("rpc-panel", "main", "unknown_act", {}, topic_key=topic_id)
            finally:
                wp.close_panel_mcps()
                runtime.plugins.close()

    def test_panel_bundle_and_call_contract_hardening_and_restart_closes_pool(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            data_home = root / "data"
            state_dir = root / "state"
            workdir = root / "ws"
            workdir.mkdir(parents=True)
            paths = plugin_store.PluginPaths(data_home, state_dir)

            # Build echo sample plugin with panel_topic_read enabled so workdir injection is exercised.
            src_dir = build_echo_sample_plugin(root / "src", panel_topic_read=True)

            plan = plugin_market.preview_install(paths, str(src_dir))
            plugin_market.commit_install(paths, plan["plan_id"], plan["plan_hash"], risk_acknowledged=True, install_deps=False)

            topic_id = "t_remote_1"
            write_json(
                topic_file(state_dir, topic_id),
                {
                    "topic_id": topic_id,
                    "chat_id": "oc_personal",
                    "harness_id": "codex",
                    "device": "gpu1",
                    "workdir": "gpu1:/home/me/proj",
                },
            )
            runtime = SimpleNamespace(
                access=_FakeAccess(),
                jobs=None,
                plugins=PluginManager(paths),
                log=lambda _msg: None,
                shutdown=threading.Event(),
            )
            wp = web_plugins.WebPlugins(SimpleNamespace(runtime=runtime, state_dir=state_dir, default_workdir=workdir))
            try:
                # 1. panel_bundle strips whitespace around panel_id and supports RFC 9110 ETag "*".
                b_strip = wp.panel_bundle(" echo-panel ", " echo ")
                self.assertEqual(b_strip["panel_id"], "echo")
                self.assertIn("html", b_strip)
                b_star = wp.panel_bundle("echo-panel", " echo ", if_none_match="*")
                self.assertTrue(b_star["not_modified"])
                self.assertEqual(b_star["panel_id"], "echo")

                # 2. panel_call rejects binding with empty panel_ids: [] (fail-closed).
                write_json(
                    paths.topic_bindings_file,
                    {
                        "version": 1,
                        "bindings": {
                            f"echo-panel::{topic_id}": {
                                "plugin_id": "echo-panel",
                                "topic_id": topic_id,
                                "panel_ids": [],
                                "active_mcp": True,
                            }
                        },
                    },
                )
                with self.assertRaises(PermissionError):
                    wp.panel_call("echo-panel", "echo", "echo_read_state", {"q": "x"}, topic_key=topic_id)

                # 3. Valid binding preserves remote device workdir verbatim without local Path.resolve() corruption.
                write_json(
                    paths.topic_bindings_file,
                    {
                        "version": 1,
                        "bindings": {
                            f"echo-panel::{topic_id}": {
                                "plugin_id": "echo-panel",
                                "topic_id": topic_id,
                                "panel_ids": ["echo"],
                                "active_mcp": True,
                            }
                        },
                    },
                )
                ok_call = wp.panel_call("echo-panel", "echo", "echo_read_state", {"q": "remote"}, topic_key=topic_id)
                self.assertTrue(ok_call["ok"])
                self.assertEqual(ok_call["data"]["workdir"], "gpu1:/home/me/proj")

                # 4. Invalid timeout types/values (including huge ints causing float OverflowError) map strictly to ValueError.
                for bad_timeout in (object(), float("nan"), float("inf"), float("-inf"), True, False, "5", 0, -1, 10**400, -(10**400)):
                    with self.subTest(bad_timeout=bad_timeout), self.assertRaises(ValueError):
                        wp.panel_call("echo-panel", "echo", "echo_read_state", {}, topic_key=topic_id, timeout=bad_timeout)  # type: ignore[arg-type]

                # 4b. Corrupted topic binding panel_ids type (int / str) raises PermissionError (never TypeError).
                for bad_pids in (123, "echo"):
                    with self.subTest(bad_pids=bad_pids):
                        write_json(
                            paths.topic_bindings_file,
                            {"version": 1, "bindings": {f"echo-panel::{topic_id}": {"plugin_id": "echo-panel", "topic_id": topic_id, "panel_ids": bad_pids}}},
                        )
                        with self.assertRaises(PermissionError):
                            wp.panel_call("echo-panel", "echo", "echo_read_state", {}, topic_key=topic_id)
                write_json(
                    paths.topic_bindings_file,
                    {"version": 1, "bindings": {f"echo-panel::{topic_id}": {"plugin_id": "echo-panel", "topic_id": topic_id, "panel_ids": ["echo"], "active_mcp": True}}},
                )

                # 4c. _sanitize_panel_payload handles nested tuples and pagination whitelist consistently.
                self.assertEqual(
                    web_plugins._sanitize_panel_payload(("raw", {"JSESSIONID": "abc", "next_page_token": "p2"}), None),
                    ["raw", {"JSESSIONID": "[REDACTED]", "next_page_token": "p2"}],
                )

                # 4d. Missing MCP script on disk maps to RuntimeError via panel_call, while symlink escape stays ValueError.
                vdir = paths.plugin_version_dir("echo-panel", "1.0.0")
                mcp_script = vdir / "server" / "mcp_server.py"
                saved_script = mcp_script.read_text(encoding="utf-8")
                wp.close_panel_mcp("echo-panel")
                mcp_script.unlink()
                try:
                    with self.assertRaises(RuntimeError) as cm_missing:
                        wp.panel_call("echo-panel", "echo", "echo_read_state", {}, topic_key=topic_id)
                    self.assertNotIsInstance(cm_missing.exception, ValueError)
                    os.symlink("/bin/sh", mcp_script)
                    with self.assertRaises(ValueError):
                        wp.panel_call("echo-panel", "echo", "echo_read_state", {}, topic_key=topic_id)
                finally:
                    mcp_script.unlink(missing_ok=True)
                    mcp_script.write_text(saved_script, encoding="utf-8")
                    os.chmod(mcp_script, 0o700)
                wp.panel_call("echo-panel", "echo", "echo_read_state", {"q": "restore"}, topic_key=topic_id)

                # 5. Web restart action closes the active panel MCP pool process.
                old_pid = wp._panel_mcp_pool.active_pid("echo-panel", "echo-mcp")
                self.assertIsNotNone(old_pid)
                msg, res_restart, _dirty = wp._act_restart({"plugin_id": "echo-panel"})
                self.assertTrue(res_restart["ok"], msg)
                self.assertIsNone(wp._panel_mcp_pool.active_pid("echo-panel", "echo-mcp"))
                assert old_pid is not None
                with self.assertRaises(ProcessLookupError):
                    os.kill(old_pid, 0)

                # 6. OS PermissionError / FileNotFoundError spawning MCP maps to RuntimeError (not auth PermissionError).
                vdir = paths.plugin_version_dir("echo-panel", "1.0.0")
                bad_bin = vdir / "server" / "noexec_bin"
                bad_bin.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
                os.chmod(bad_bin, 0o600)
                spec_noexec = web_plugins._PanelMcpSpec(
                    plugin_id="echo-panel",
                    server_id="bad-noexec",
                    signature=("noexec",),
                    command=str(bad_bin),
                    args=(),
                    env=(),
                    cwd=vdir,
                    log_ring=None,
                )
                with self.assertRaises(RuntimeError) as cm_noexec:
                    web_plugins._PanelMcpSession(spec_noexec)
                self.assertNotIsInstance(cm_noexec.exception, PermissionError)
                spec_missing = web_plugins._PanelMcpSpec(
                    plugin_id="echo-panel",
                    server_id="bad-missing",
                    signature=("missing",),
                    command=str(vdir / "server" / "does_not_exist"),
                    args=(),
                    env=(),
                    cwd=vdir,
                    log_ring=None,
                )
                with self.assertRaises(RuntimeError):
                    web_plugins._PanelMcpSession(spec_missing)
            finally:
                wp.close_panel_mcps()
                runtime.plugins.close()

    def test_panel_mcp_session_init_failure_and_pool_generation_prevent_process_leaks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pid_file = root / "bad_mcp.pid"
            bad_server = root / "bad_mcp.py"
            bad_server.write_text(
                textwrap.dedent(
                    f"""
                    import json, os, sys, time
                    with open({str(pid_file)!r}, "w", encoding="utf-8") as fh:
                        fh.write(str(os.getpid()))
                    for line in sys.stdin:
                        msg = json.loads(line)
                        if msg.get("method") == "initialize":
                            sys.stdout.write(json.dumps({{"jsonrpc": "2.0", "id": msg["id"], "error": {{"code": -32000, "message": "init boom"}}}}) + "\\n")
                            sys.stdout.flush()
                            time.sleep(60)
                    """
                ).lstrip(),
                encoding="utf-8",
            )
            spec = web_plugins._PanelMcpSpec(
                plugin_id="bad-plg",
                server_id="bad-srv",
                signature=("sig",),
                command=sys.executable,
                args=("-B", str(bad_server)),
                env=(),
                cwd=root,
                log_ring=None,
            )
            with self.assertRaises(RuntimeError):
                web_plugins._PanelMcpSession(spec)
            bad_pid = int(pid_file.read_text(encoding="utf-8").strip())
            time.sleep(0.1)
            with self.assertRaises(ProcessLookupError):
                os.kill(bad_pid, 0)

            # Slow initialize racing with close_plugin must close newly spawned session instead of leaking.
            slow_pid_file = root / "slow_mcp.pid"
            slow_server = root / "slow_mcp.py"
            slow_server.write_text(
                textwrap.dedent(
                    f"""
                    import json, os, sys, time
                    with open({str(slow_pid_file)!r}, "w", encoding="utf-8") as fh:
                        fh.write(str(os.getpid()))
                    for line in sys.stdin:
                        msg = json.loads(line)
                        mid = msg.get("id")
                        if msg.get("method") == "initialize":
                            time.sleep(0.35)
                            sys.stdout.write(json.dumps({{"jsonrpc": "2.0", "id": mid, "result": {{"protocolVersion": "2025-06-18"}}}}) + "\\n")
                            sys.stdout.flush()
                        elif msg.get("method") == "tools/call":
                            sys.stdout.write(json.dumps({{"jsonrpc": "2.0", "id": mid, "result": {{"ok": True}}}}) + "\\n")
                            sys.stdout.flush()
                    """
                ).lstrip(),
                encoding="utf-8",
            )
            pool = web_plugins._PanelMcpPool(idle_seconds=60.0)
            slow_spec = web_plugins._PanelMcpSpec(
                plugin_id="race-plg",
                server_id="race-srv",
                signature=("sig2",),
                command=sys.executable,
                args=("-B", str(slow_server)),
                env=(),
                cwd=root,
                log_ring=None,
            )
            errors: list[BaseException] = []

            def caller() -> None:
                try:
                    pool.call_tool(slow_spec, tool_name="ping", arguments={}, meta={}, timeout=5.0)
                except BaseException as exc:
                    errors.append(exc)

            t = threading.Thread(target=caller)
            t.start()
            deadline = time.monotonic() + 3.0
            while not slow_pid_file.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(slow_pid_file.exists())
            pool.close_plugin("race-plg")
            t.join(timeout=5.0)
            self.assertEqual(len(errors), 1)
            self.assertIsInstance(errors[0], RuntimeError)
            self.assertIsNone(pool.active_pid("race-plg", "race-srv"))
            slow_pid = int(slow_pid_file.read_text(encoding="utf-8").strip())
            time.sleep(0.1)
            with self.assertRaises(ProcessLookupError):
                os.kill(slow_pid, 0)

            # Oversized (> 4 MiB) stdout line is drained up to '\n' without corrupting subsequent frames.
            oversized_server = root / "big_line_mcp.py"
            oversized_server.write_text(
                textwrap.dedent(
                    """
                    import json, sys
                    for line in sys.stdin:
                        msg = json.loads(line)
                        mid = msg.get("id")
                        method = msg.get("method")
                        if method == "initialize":
                            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": "2025-06-18"}}) + "\\n")
                            sys.stdout.flush()
                        elif method == "tools/call":
                            # Emit one > 4 MiB junk frame followed by the real small response.
                            sys.stdout.write('{"junk":"' + ("A" * (4 * 1024 * 1024 + 512)) + '"}\\n')
                            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": {"after_oversized": True}}) + "\\n")
                            sys.stdout.flush()
                    """
                ).lstrip(),
                encoding="utf-8",
            )
            big_spec = web_plugins._PanelMcpSpec(
                plugin_id="big-plg",
                server_id="big-srv",
                signature=("sig3",),
                command=sys.executable,
                args=("-B", str(oversized_server)),
                env=(),
                cwd=root,
                log_ring=None,
            )
            sess_big = web_plugins._PanelMcpSession(big_spec)
            try:
                out = sess_big.call_tool("ping", {}, {}, timeout=10.0)
                self.assertEqual(out, {"after_oversized": True})
            finally:
                sess_big.close()


tearDownModule = local_dirs.check


if __name__ == "__main__":
    unittest.main()
