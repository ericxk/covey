"""Developer workflow for Covey v1 plugins: scaffold templates, manifest/AST/round-trip validation, isolated tests and local dev-install."""
from __future__ import annotations

import ast
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import textwrap
import time
from pathlib import Path
from typing import Any

from covey.core import extensions, gateways, plugin_manifest, plugin_market, plugin_store

TEMPLATES = ("tool", "channel", "acp-agent", "connector")
SKIP_DIR_NAMES = frozenset({".git", "__pycache__", ".venv", "venv", "node_modules", ".pytest_cache", ".mypy_cache"})
SKIP_FILE_SUFFIXES = frozenset({".pyc", ".pyo"})
# What a plugin's own folder keeps for its repository and never ships: its isolated tests and the market's listing data
# (the market index is built from it). Only at the plugin's top level: a ``tests`` folder deeper down is the plugin's own.
SKIP_ROOT_DIRS = frozenset({"tests"})
SKIP_ROOT_FILES = frozenset({"market-meta.json"})
FORBIDDEN_IMPORT_ROOTS = frozenset({"covey", "extensions"})
_FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", re.S)


def _display_name(plugin_id: str, custom_name: str) -> str:
    clean = str(custom_name or "").strip()
    if clean:
        return clean
    return " ".join(part.capitalize() for part in plugin_id.split("-") if part)


def _template_tool(plugin_id: str, display: str) -> dict[str, str]:
    manifest = {
        "manifest_version": 1,
        "id": plugin_id,
        "name": display,
        "version": "0.1.0",
        "description": f"{display}：声明式工具与技能插件模板，按需提供对话技能与本机命令。",
        "publisher": "Community",
        "homepage": "",
        "license": "MIT",
        "official_protocol": True,
        "risk_notice": "",
        "engines": {"covey": ">=0.3.0", "plugin_protocol": 1},
        "runtime": None,
        "contributes": {
            "declarative": {
                "skills": [
                    {
                        "name": plugin_id,
                        "path": f"skills/{plugin_id}",
                        "scopes": ["topic"],
                        "description_bytes_max": 1024,
                    }
                ]
            }
        },
        "settings_check": {
            "enabled": True,
            "timeout_seconds": 5,
            "command": "src/tool_cli.py",
            "args": ["--check", "--json"],
        },
        "permissions": {
            "network_hosts": [],
            "local_data": True,
            "connections": [],
            "write_confirmation": "confirm_external",
            "risk_level": "low",
            "summary": [
                "纯声明式技能与本地辅助脚本，不常驻后台进程",
                "仅读写插件自身数据目录，不发起外部网络请求",
            ],
        },
    }
    skill_md = textwrap.dedent(f"""\
        ---
        name: {plugin_id}
        description: 使用 {display} 提供的本地命令完成指定任务。
        ---

        # {display}

        在需要本工具能力时，调用插件目录里的 `src/tool_cli.py`：

        ```bash
        python3 src/tool_cli.py --check --json
        ```
        """)
    tool_cli = textwrap.dedent(f"""\
        #!/usr/bin/env python3
        \"\"\"Standalone CLI helper for the {plugin_id} Covey plugin (standard library only).\"\"\"
        from __future__ import annotations

        import argparse
        import json
        import sys


        def main(argv: list[str] | None = None) -> int:
            parser = argparse.ArgumentParser(prog="{plugin_id}")
            parser.add_argument("--check", action="store_true", help="Run readiness check")
            parser.add_argument("--json", action="store_true", help="Emit JSON output")
            args = parser.parse_args(argv)
            payload = {{"ok": True, "plugin": "{plugin_id}", "message": "ready"}}
            if args.json:
                print(json.dumps(payload, ensure_ascii=False))
            else:
                print(payload["message"])
            return 0


        if __name__ == "__main__":
            raise SystemExit(main())
        """)
    smoke = textwrap.dedent(f"""\
        \"\"\"Self-contained smoke tests for the {plugin_id} tool plugin.\"\"\"
        from __future__ import annotations

        import json
        import subprocess
        import sys
        import unittest
        from pathlib import Path

        PLUGIN_DIR = Path(__file__).resolve().parents[1]


        class ToolPluginSmokeTest(unittest.TestCase):
            def test_manifest_and_skill_exist(self) -> None:
                manifest = json.loads((PLUGIN_DIR / "covey-plugin.json").read_text(encoding="utf-8"))
                self.assertEqual(manifest["id"], "{plugin_id}")
                self.assertTrue((PLUGIN_DIR / "skills" / "{plugin_id}" / "SKILL.md").is_file())

            def test_cli_check_passes(self) -> None:
                done = subprocess.run(
                    [sys.executable, "-B", "-I", str(PLUGIN_DIR / "src" / "tool_cli.py"), "--check", "--json"],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                self.assertEqual(done.returncode, 0, done.stderr)
                payload = json.loads(done.stdout)
                self.assertTrue(payload["ok"])


        if __name__ == "__main__":
            unittest.main()
        """)
    return {
        "covey-plugin.json": json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        f"skills/{plugin_id}/SKILL.md": skill_md,
        "src/tool_cli.py": tool_cli,
        "tests/test_smoke.py": smoke,
    }


def _rpc_server_source(plugin_id: str, include_channel: bool) -> str:
    template = textwrap.dedent(f"""\
        #!/usr/bin/env python3
        \"\"\"Standalone NDJSON JSON-RPC 2.0 server for the {plugin_id} Covey plugin (stdlib only).\"\"\"
        from __future__ import annotations

        import json
        import sys
        from typing import Any

        ERR_PARSE = -32700
        ERR_INVALID_REQUEST = -32600
        ERR_METHOD_NOT_FOUND = -32601


        def _write(out: Any, frame: dict[str, Any]) -> None:
            out.write(json.dumps(frame, ensure_ascii=False, separators=(",", ":")) + "\\n")
            out.flush()


        class PluginServer:
            def __init__(self) -> None:
                self.initialized = False
                self.stopped = False

            def dispatch(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
                if method == "initialize":
                    self.initialized = True
                    return {{"ok": True, "plugin_id": "{plugin_id}", "auth_state": "none"}}
                if method == "ping":
                    return {{"ok": True}}
                if method == "connector.status":
                    return {{"status": "running", "auth_state": "none", "summary": "ready"}}
                if method == "settings.check":
                    return {{"ok": True, "message": "配置检查通过"}}
                # __CHANNEL_BRANCH__
                raise KeyError(f"unsupported method: {{method}}")

            def serve(self, in_stream: Any, out_stream: Any) -> int:
                for raw in in_stream:
                    if self.stopped:
                        break
                    text = raw.strip()
                    if not text:
                        continue
                    try:
                        frame = json.loads(text)
                    except ValueError:
                        _write(out_stream, {{"jsonrpc": "2.0", "id": None, "error": {{"code": ERR_PARSE, "message": "invalid json"}}}})
                        continue
                    if not isinstance(frame, dict) or not isinstance(frame.get("method"), str):
                        _write(out_stream, {{"jsonrpc": "2.0", "id": None, "error": {{"code": ERR_INVALID_REQUEST, "message": "invalid request"}}}})
                        continue
                    method = frame["method"]
                    params = frame.get("params") if isinstance(frame.get("params"), dict) else {{}}
                    if "id" not in frame or frame["id"] is None:
                        if method == "shutdown":
                            self.stopped = True
                        continue
                    rid = frame["id"]
                    try:
                        result = self.dispatch(method, params)
                    except KeyError as exc:
                        _write(out_stream, {{"jsonrpc": "2.0", "id": rid, "error": {{"code": ERR_METHOD_NOT_FOUND, "message": str(exc)}}}})
                    else:
                        _write(out_stream, {{"jsonrpc": "2.0", "id": rid, "result": result}})
                return 0


        def main(argv: list[str] | None = None) -> int:
            args = list(sys.argv[1:] if argv is None else argv)
            if args and args[0] in ("-h", "--help"):
                sys.stdout.write("usage: plugin_main.py\\nNDJSON JSON-RPC 2.0 plugin server.\\n")
                return 0
            return PluginServer().serve(sys.stdin, sys.stdout)


        if __name__ == "__main__":
            raise SystemExit(main())
        """)
    channel_branch = (
        '        if method == "channel.send":\n'
        '            return {"ok": True, "message_id": "msg-demo"}\n'
        '        if method == "channel.typing":\n'
        '            return {"ok": True}\n'
        if include_channel
        else ""
    )
    return template.replace("        # __CHANNEL_BRANCH__\n", channel_branch)


def _rpc_smoke_source(plugin_id: str, entry_rel: str) -> str:
    return textwrap.dedent(f"""\
        \"\"\"Self-contained NDJSON RPC smoke tests for the {plugin_id} plugin.\"\"\"
        from __future__ import annotations

        import json
        import subprocess
        import sys
        import unittest
        from pathlib import Path

        PLUGIN_DIR = Path(__file__).resolve().parents[1]


        class RpcPluginSmokeTest(unittest.TestCase):
            def test_initialize_ping_status_and_shutdown(self) -> None:
                requests = [
                    {{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {{"protocol": 1, "plugin_id": "{plugin_id}", "version": "0.1.0"}}}},
                    {{"jsonrpc": "2.0", "id": 2, "method": "ping", "params": {{}}}},
                    {{"jsonrpc": "2.0", "id": 3, "method": "connector.status", "params": {{}}}},
                    {{"jsonrpc": "2.0", "id": 4, "method": "settings.check", "params": {{}}}},
                    {{"jsonrpc": "2.0", "method": "shutdown", "params": {{}}}},
                ]
                payload = "\\n".join(json.dumps(item) for item in requests) + "\\n"
                done = subprocess.run(
                    [sys.executable, "-B", "-I", str(PLUGIN_DIR / "{entry_rel}")],
                    input=payload,
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                self.assertEqual(done.returncode, 0, done.stderr)
                replies = [json.loads(line) for line in done.stdout.splitlines() if line.strip()]
                self.assertEqual(len(replies), 4)
                self.assertTrue(replies[0]["result"]["ok"])
                self.assertTrue(replies[1]["result"]["ok"])
                self.assertEqual(replies[2]["result"]["status"], "running")
                self.assertTrue(replies[3]["result"]["ok"])


        if __name__ == "__main__":
            unittest.main()
        """)


def _template_channel(plugin_id: str, display: str) -> dict[str, str]:
    provider = plugin_id.replace("-", "_")
    manifest = {
        "manifest_version": 1,
        "id": plugin_id,
        "name": display,
        "version": "0.1.0",
        "description": f"{display}：独立子进程消息渠道插件模板，通过 NDJSON JSON-RPC 2.0 收发消息。",
        "publisher": "Community",
        "homepage": "",
        "license": "MIT",
        "official_protocol": True,
        "risk_notice": "",
        "engines": {"covey": ">=0.3.0", "plugin_protocol": 1},
        "runtime": {
            "kind": "python_venv",
            "entry": ["python", "-I", "src/plugin_main.py"],
            "python_requires": ">=3.10",
            "activation": "on_startup",
            "idle_timeout_seconds": 600,
            "ready_timeout_seconds": 30,
            "rpc_timeout_seconds": 60,
        },
        "contributes": {
            "connector": {
                "id": plugin_id,
                "capabilities": ["status", "auth"],
                "connection_provider": provider,
                "read_tools": [],
                "write_actions": [],
            },
            "channel": {
                "id": plugin_id,
                "display_name": display,
                "connection_provider": provider,
                "capabilities": {
                    "direct_chat": True,
                    "format": "plain",
                    "max_text": 3000,
                    "asks": "text",
                    "rich_cards": False,
                    "threads": False,
                },
                "yields": [],
            },
        },
        "auth": {
            "connection_provider": provider,
            "mode": "fields",
            "supported_steps": ["fields"],
            "requires_login_after_install": False,
        },
        "settings_check": {"enabled": True, "timeout_seconds": 10},
        "permissions": {
            "network_hosts": [],
            "local_data": True,
            "connections": [provider],
            "write_confirmation": "confirm_external",
            "risk_level": "low",
            "summary": [
                "以独立子进程运行，经标准输入输出与宿主通信",
                "仅在本机数据目录保存渠道状态，按需填写外联域名白名单",
            ],
        },
    }
    return {
        "covey-plugin.json": json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        "src/plugin_main.py": _rpc_server_source(plugin_id, include_channel=True),
        "tests/test_smoke.py": _rpc_smoke_source(plugin_id, "src/plugin_main.py"),
    }


def _template_acp_agent(plugin_id: str, display: str) -> dict[str, str]:
    raw_agent = plugin_id if plugin_manifest.ACP_AGENT_ID_RE.fullmatch(plugin_id) else f"a-{plugin_id}"
    agent_id = raw_agent[:31] if len(raw_agent) > 31 else raw_agent
    short_display = display[:59] + "…" if len(display) > 60 else display
    manifest = {
        "manifest_version": 1,
        "id": plugin_id,
        "name": display,
        "version": "0.1.0",
        "description": f"{display}：按轮拉起的 ACP Agent 插件模板，无常驻后台进程。",
        "publisher": "Community",
        "homepage": "",
        "license": "MIT",
        "official_protocol": True,
        "risk_notice": "",
        "engines": {"covey": ">=0.3.0", "plugin_protocol": 1},
        "runtime": None,
        "contributes": {
            "acp_agent": {
                "id": agent_id,
                "display": short_display,
                "entry": "src/acp_agent.py",
                "args": ["--stdio"],
                "models_command": ["src/acp_agent.py", "--models", "--json"],
                "verified": [],
            }
        },
        "settings_check": {
            "enabled": True,
            "timeout_seconds": 6,
            "command": "src/acp_agent.py",
            "args": ["--check", "--json"],
        },
        "permissions": {
            "network_hosts": [],
            "local_data": False,
            "connections": [],
            "write_confirmation": "confirm_external",
            "risk_level": "low",
            "summary": [
                "纯标准库按轮拉起 ACP 进程，不常驻后台",
                "仅响应模型列举、配置探活与 ACP stdio 对话协议",
            ],
        },
    }
    acp_src = textwrap.dedent(f"""\
        #!/usr/bin/env python3
        \"\"\"Minimal standalone ACP agent bridge template for {plugin_id} (stdlib only).\"\"\"
        from __future__ import annotations

        import argparse
        import json
        import sys


        def _serve_stdio() -> int:
            for raw in sys.stdin:
                text = raw.strip()
                if not text:
                    continue
                try:
                    req = json.loads(text)
                except ValueError:
                    continue
                if not isinstance(req, dict):
                    continue
                rid = req.get("id")
                method = req.get("method")
                if rid is None:
                    continue
                if method == "initialize":
                    reply = {{
                        "jsonrpc": "2.0",
                        "id": rid,
                        "result": {{"protocolVersion": 1, "agentInfo": {{"name": "{agent_id}", "version": "0.1.0"}}}},
                    }}
                else:
                    reply = {{
                        "jsonrpc": "2.0",
                        "id": rid,
                        "error": {{"code": -32601, "message": f"method not implemented: {{method}}"}},
                    }}
                sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\\n")
                sys.stdout.flush()
            return 0


        def main(argv: list[str] | None = None) -> int:
            parser = argparse.ArgumentParser(prog="{plugin_id}")
            parser.add_argument("--stdio", action="store_true", help="Run ACP JSON-RPC over stdio")
            parser.add_argument("--models", action="store_true", help="Print available models")
            parser.add_argument("--check", action="store_true", help="Run settings check")
            parser.add_argument("--json", action="store_true", help="Emit JSON output")
            args = parser.parse_args(argv)
            if args.check:
                print(json.dumps({{"ok": True, "message": "{display} 就绪"}}, ensure_ascii=False))
                return 0
            if args.models:
                models = [{{"id": "demo-model", "name": "Demo Model"}}]
                print(json.dumps({{"models": models}}, ensure_ascii=False))
                return 0
            if args.stdio:
                return _serve_stdio()
            parser.print_help()
            return 0


        if __name__ == "__main__":
            raise SystemExit(main())
        """)
    smoke = textwrap.dedent(f"""\
        \"\"\"Self-contained smoke tests for the {plugin_id} ACP agent plugin.\"\"\"
        from __future__ import annotations

        import json
        import subprocess
        import sys
        import unittest
        from pathlib import Path

        PLUGIN_DIR = Path(__file__).resolve().parents[1]


        class AcpPluginSmokeTest(unittest.TestCase):
            def test_check_and_models_commands(self) -> None:
                entry = str(PLUGIN_DIR / "src" / "acp_agent.py")
                check_run = subprocess.run([sys.executable, "-B", "-I", entry, "--check", "--json"],
                                           capture_output=True, text=True, timeout=15, check=False)
                self.assertEqual(check_run.returncode, 0, check_run.stderr)
                self.assertTrue(json.loads(check_run.stdout)["ok"])

                models_run = subprocess.run([sys.executable, "-B", "-I", entry, "--models", "--json"],
                                            capture_output=True, text=True, timeout=15, check=False)
                self.assertEqual(models_run.returncode, 0, models_run.stderr)
                self.assertTrue(json.loads(models_run.stdout)["models"])

            def test_stdio_initialize(self) -> None:
                entry = str(PLUGIN_DIR / "src" / "acp_agent.py")
                req = json.dumps({{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {{}}}}) + "\\n"
                done = subprocess.run([sys.executable, "-B", "-I", entry, "--stdio"],
                                      input=req, capture_output=True, text=True, timeout=15, check=False)
                self.assertEqual(done.returncode, 0, done.stderr)
                reply = json.loads(done.stdout.splitlines()[0])
                self.assertEqual(reply["result"]["protocolVersion"], 1)


        if __name__ == "__main__":
            unittest.main()
        """)
    return {
        "covey-plugin.json": json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        "src/acp_agent.py": acp_src,
        "tests/test_smoke.py": smoke,
    }


def _template_connector(plugin_id: str, display: str) -> dict[str, str]:
    provider = plugin_id.replace("-", "_")
    manifest = {
        "manifest_version": 1,
        "id": plugin_id,
        "name": display,
        "version": "0.1.0",
        "description": f"{display}：按需启动的数据与工具连接器模板，提供状态探活与只读查询接口。",
        "publisher": "Community",
        "homepage": "",
        "license": "MIT",
        "official_protocol": True,
        "risk_notice": "",
        "engines": {"covey": ">=0.3.0", "plugin_protocol": 1},
        "runtime": {
            "kind": "python_venv",
            "entry": ["python", "-I", "src/connector_main.py"],
            "python_requires": ">=3.10",
            "activation": "on_call",
            "idle_timeout_seconds": 600,
            "ready_timeout_seconds": 30,
            "rpc_timeout_seconds": 60,
        },
        "contributes": {
            "connector": {
                "id": plugin_id,
                "capabilities": ["status", "read_tools"],
                "connection_provider": provider,
                "read_tools": [f"{plugin_id}.ping"],
                "write_actions": [],
            }
        },
        "settings_check": {"enabled": True, "timeout_seconds": 10},
        "permissions": {
            "network_hosts": [],
            "local_data": True,
            "connections": [provider],
            "write_confirmation": "confirm_external",
            "risk_level": "low",
            "summary": [
                "按需拉起独立子进程，闲置后自动回收",
                "仅提供只读查询与状态探活，修改类动作需显式确认",
            ],
        },
    }
    return {
        "covey-plugin.json": json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        "src/connector_main.py": _rpc_server_source(plugin_id, include_channel=False),
        "tests/test_smoke.py": _rpc_smoke_source(plugin_id, "src/connector_main.py"),
    }


def _readme_text(plugin_id: str, display: str, template: str) -> str:
    return textwrap.dedent(f"""\
        # {display}（`{plugin_id}`）

        模板类型：`{template}`。本目录完全自包含，不导入任何 Covey 核心模块，可独立运行测试与打包分发。

        ## 本地开发命令

        ```bash
        # 1. 校验清单、零核心依赖隔离与打包回环
        python3 -B bin/covey_plugins.py validate plugins/{plugin_id}

        # 2. 运行插件自带隔离单测
        python3 -B bin/covey_plugins.py test plugins/{plugin_id}

        # 3. 安装到本地数据根试跑（不改动仓库）
        python3 -B bin/covey_plugins.py dev-install plugins/{plugin_id}
        ```
        """)


def scaffold_plugin(
    plugin_id: str,
    template: str = "tool",
    target_parent: Path | None = None,
    name: str = "",
    force: bool = False,
) -> dict[str, Any]:
    """Create a self-contained Covey v1 plugin skeleton from one of the four built-in templates."""
    pid = str(plugin_id or "").strip()
    if not plugin_manifest.HYPHEN_PLUGIN_ID_RE.fullmatch(pid):
        raise ValueError(f"插件 ID 不合法（须为 2–32 位小写字母、数字和连字符，以字母或数字开头）: {plugin_id!r}")
    if template not in TEMPLATES:
        raise ValueError(f"不支持的模板类型 {template!r}，可选：{' / '.join(TEMPLATES)}")

    parent = (Path.cwd() / "plugins") if target_parent is None else Path(target_parent).expanduser().resolve()
    dest = parent / pid
    if dest.exists() and any(dest.iterdir()) and not force:
        raise ValueError(f"目标目录已存在且非空: {dest}（如需覆盖请加 --force）")

    display = _display_name(pid, name)
    if template == "tool":
        files = _template_tool(pid, display)
    elif template == "channel":
        files = _template_channel(pid, display)
    elif template == "acp-agent":
        files = _template_acp_agent(pid, display)
    else:
        files = _template_connector(pid, display)
    files["README.md"] = _readme_text(pid, display, template)

    dest.mkdir(parents=True, exist_ok=True)
    for rel, content in sorted(files.items()):
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        if content.startswith("#!"):
            os.chmod(target, 0o755)
    return {
        "ok": True,
        "plugin_id": pid,
        "template": template,
        "path": str(dest),
        "files": sorted(files),
        "message": f"已按 {template} 模板创建插件 {pid}：{dest}（共 {len(files)} 个文件）",
    }


def _collect_pack_files(root: Path) -> list[tuple[Path, Path]]:
    collected: list[tuple[Path, Path]] = []
    total_bytes = 0
    for dirpath, dirnames, filenames in os.walk(root):
        current = Path(dirpath)
        at_top = current == root
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIR_NAMES and not d.startswith(".")
                             and not (at_top and d in SKIP_ROOT_DIRS))
        for dname in dirnames:
            if (current / dname).is_symlink():
                raise ValueError(f"插件目录禁止包含符号链接目录: {(current / dname).relative_to(root).as_posix()}")
        for fname in sorted(filenames):
            if fname.startswith(".") or Path(fname).suffix.lower() in SKIP_FILE_SUFFIXES or (at_top and fname in SKIP_ROOT_FILES):
                continue
            fpath = current / fname
            if fpath.is_symlink():
                raise ValueError(f"插件目录禁止包含符号链接文件: {fpath.relative_to(root).as_posix()}")
            if not fpath.is_file():
                raise ValueError(f"插件目录包含非法特殊节点: {fpath.relative_to(root).as_posix()}")
            size = fpath.stat().st_size
            total_bytes += size
            if total_bytes > plugin_market.MAX_UNPACKED_BYTES:
                raise ValueError(f"插件文件总大小超过上限 {plugin_market.MAX_UNPACKED_BYTES} 字节")
            collected.append((fpath, fpath.relative_to(root)))
            if len(collected) > plugin_market.MAX_ARCHIVE_MEMBERS:
                raise ValueError(f"插件文件数超过上限 {plugin_market.MAX_ARCHIVE_MEMBERS}")
    collected.sort(key=lambda pair: pair[1].as_posix())
    return collected


def _check_referenced_files(root: Path, manifest: plugin_manifest.Manifest) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []

    def require_rel_file(raw: str, label: str) -> None:
        if raw.startswith("${plugin_venv}/"):
            return
        rel = raw[len("${plugin_dir}/"):] if raw.startswith("${plugin_dir}/") else raw
        candidate = (root / rel).resolve()
        if not candidate.is_relative_to(root) or not candidate.is_file():
            errors.append(f"{label} 指向的文件不存在: {raw}")

    if manifest.runtime is not None:
        rt = manifest.runtime
        if rt.requirements:
            require_rel_file(rt.requirements, "runtime.requirements")
        if rt.kind == "binary":
            require_rel_file(rt.entry[0], "runtime.entry")
        elif rt.kind in ("python_venv", "node_cli"):
            script_arg = next((part for part in rt.entry[1:] if not part.startswith("-")), "") if rt.entry[0] in (
                "python", "python3", "node",
            ) else rt.entry[0]
            if script_arg and not script_arg.startswith("-"):
                require_rel_file(script_arg, "runtime.entry")

    contributes = manifest.contributes()
    decl = contributes.get("declarative") if isinstance(contributes.get("declarative"), dict) else {}
    for skill in decl.get("skills") or ():
        rel_path = str(skill.get("path", ""))
        skill_dir = (root / rel_path).resolve()
        skill_md = skill_dir / "SKILL.md"
        if not skill_dir.is_relative_to(root) or not skill_md.is_file():
            errors.append(f"技能 {skill.get('name')} 缺少 SKILL.md: {rel_path}")
            continue
        desc_limit = int(skill.get("description_bytes_max", plugin_manifest.MAX_SKILL_DESCRIPTION_BYTES))
        text = skill_md.read_text(encoding="utf-8", errors="replace")
        match = _FRONTMATTER_RE.match(text)
        if not match:
            warnings.append(f"技能 {skill.get('name')} 的 SKILL.md 缺少 YAML frontmatter")
        else:
            for line in match.group(1).splitlines():
                if line.strip().lower().startswith("description:"):
                    desc_bytes = len(line.split(":", 1)[1].strip().encode("utf-8"))
                    if desc_bytes > desc_limit:
                        errors.append(f"技能 {skill.get('name')} 描述达 {desc_bytes} B，超过上限 {desc_limit} B")
                    break

    if manifest.acp_agent is not None:
        require_rel_file(manifest.acp_agent.entry, "contributes.acp_agent.entry")
        if manifest.acp_agent.models_command:
            require_rel_file(manifest.acp_agent.models_command[0], "contributes.acp_agent.models_command[0]")
    if manifest.quota_source is not None:
        require_rel_file(manifest.quota_source.command, "contributes.quota_source.command")
    if manifest.settings_check.command:
        require_rel_file(manifest.settings_check.command, "settings_check.command")
    for idx, server in enumerate(contributes.get("mcp_servers") or ()):
        if isinstance(server, dict) and server.get("command"):
            require_rel_file(str(server["command"]), f"contributes.mcp_servers[{idx}].command")

    if not (root / "README.md").is_file():
        warnings.append("建议补充 README.md 说明插件用途、配置与排障方法")
    tests_dir = root / "tests"
    if not tests_dir.is_dir() or not list(tests_dir.glob("test_*.py")):
        warnings.append("建议在 tests/ 目录补充自包含单测（test_*.py）")
    return errors, warnings


def _discover_local_and_sibling_packages(root: Path) -> tuple[set[str], set[str]]:
    local: set[str] = set()
    for base in (root, root / "src"):
        if not base.is_dir():
            continue
        for child in base.iterdir():
            if child.name.startswith(".") or child.name in SKIP_DIR_NAMES:
                continue
            if child.is_file() and child.suffix == ".py":
                local.add(child.stem)
            elif child.is_dir() and (child / "__init__.py").is_file():
                local.add(child.name)

    siblings: set[str] = set()
    candidate_roots: list[Path] = []
    if root.parent.name == "plugins":
        repo_guess = root.parent.parent
        candidate_roots.extend([repo_guess / "extensions", repo_guess])
    for ext_dir in extensions.search_path():
        candidate_roots.append(Path(ext_dir))
    for folder in candidate_roots:
        if not folder.is_dir():
            continue
        try:
            children = list(folder.iterdir())
        except OSError:
            continue
        for child in children:
            if child.is_dir() and (child / "manifest.py").is_file() and extensions.PACKAGE_NAME.fullmatch(child.name):
                siblings.add(child.name)
    return local, siblings - local


def _check_ast_isolation(root: Path) -> list[str]:
    """Scan every Python file under ``root`` and forbid importing core, extensions or sibling plugins."""
    local_modules, sibling_extensions = _discover_local_and_sibling_packages(root)
    errors: list[str] = []

    def is_forbidden(mod: str) -> str:
        top = mod.split(".", 1)[0]
        if top in FORBIDDEN_IMPORT_ROOTS:
            return f"禁止导入核心或宿主模块 {mod!r}"
        if top == "plugins" and "plugins" not in local_modules:
            return f"禁止跨插件导入 {mod!r}"
        if top in sibling_extensions:
            return f"禁止导入传统扩展包 {mod!r}"
        return ""

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIR_NAMES and not d.startswith("."))
        current = Path(dirpath)
        for fname in sorted(filenames):
            if not fname.endswith(".py") or fname.startswith("."):
                continue
            fpath = current / fname
            rel = fpath.relative_to(root).as_posix()
            depth = len(fpath.relative_to(root).parts) - 1
            try:
                source = fpath.read_text(encoding="utf-8")
                tree = ast.parse(source, filename=rel)
            except (OSError, UnicodeDecodeError, SyntaxError) as exc:
                errors.append(f"{rel}: Python 语法或读取错误（{exc}）")
                continue

            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        reason = is_forbidden(alias.name)
                        if reason:
                            errors.append(f"{rel}:{node.lineno}: {reason}")
                elif isinstance(node, ast.ImportFrom):
                    if node.level > 0 and node.level > depth + 1:
                        errors.append(f"{rel}:{node.lineno}: 相对导入越出插件根目录")
                    if node.module and node.level == 0:
                        reason = is_forbidden(node.module)
                        if reason:
                            errors.append(f"{rel}:{node.lineno}: {reason}")
                elif isinstance(node, ast.Call) and node.args:
                    first = node.args[0]
                    if not (isinstance(first, ast.Constant) and isinstance(first.value, str)):
                        continue
                    func = node.func
                    is_dyn = (
                        (isinstance(func, ast.Name) and func.id == "__import__")
                        or (isinstance(func, ast.Attribute) and func.attr == "import_module")
                    )
                    if is_dyn:
                        reason = is_forbidden(first.value)
                        if reason:
                            errors.append(f"{rel}:{node.lineno}: 动态导入{reason}")
    return errors


def _pack_roundtrip_check(root: Path, manifest: plugin_manifest.Manifest) -> dict[str, Any]:
    """Pack ``root`` into a deterministic tar.gz in a temp directory, extract safely and verify 10-field match."""
    files = _collect_pack_files(root)
    top_folder = f"{manifest.id}-{manifest.version}"
    with tempfile.TemporaryDirectory(prefix="covey-validate-pack-") as tmp:
        archive_path = Path(tmp) / f"{top_folder}.tar.gz"
        tar_buf = io.BytesIO()
        with tarfile.open(fileobj=tar_buf, mode="w", format=tarfile.PAX_FORMAT) as tf:
            for fpath, rel in files:
                raw = fpath.read_bytes()
                info = tarfile.TarInfo(name=f"{top_folder}/{rel.as_posix()}")
                info.size = len(raw)
                info.mtime = 0
                info.uid = 0
                info.gid = 0
                info.uname = ""
                info.gname = ""
                info.mode = 0o755 if os.access(fpath, os.X_OK) else 0o644
                tf.addfile(info, io.BytesIO(raw))

        gz_buf = io.BytesIO()
        with gzip.GzipFile(filename="", mode="wb", fileobj=gz_buf, compresslevel=9, mtime=0) as gz:
            gz.write(tar_buf.getvalue())
        archive_bytes = gz_buf.getvalue()
        if len(archive_bytes) > plugin_market.MAX_PACKAGE_BYTES:
            raise ValueError(f"打包后压缩包大小超过上限 {plugin_market.MAX_PACKAGE_BYTES} 字节")
        archive_path.write_bytes(archive_bytes)

        unpacked_dir = plugin_market.safe_extract_archive(archive_path, Path(tmp) / "unpacked")
        unpacked_manifest = plugin_manifest.load_manifest(unpacked_dir, allow_core_hook=False)
        mismatches = plugin_manifest.manifest_matches_index(unpacked_manifest, manifest)
        if mismatches:
            raise ValueError("打包回环清单不一致: " + "；".join(mismatches))
        return {
            "sha256": hashlib.sha256(archive_bytes).hexdigest(),
            "size_bytes": len(archive_bytes),
            "file_count": len(files),
        }


def validate_plugin(plugin_dir: Path, covey_version: str = plugin_manifest.DEFAULT_COVEY_VERSION) -> dict[str, Any]:
    """Validate a v1 plugin directory: manifest schema, file layout, Python AST isolation and pack round-trip."""
    root = Path(plugin_dir).expanduser().resolve()
    checks: list[dict[str, Any]] = []
    errors: list[str] = []
    warnings: list[str] = []

    if not root.is_dir():
        msg = f"插件目录不存在: {plugin_dir}"
        return {
            "ok": False,
            "plugin_id": "",
            "version": "",
            "path": str(root),
            "checks": [{"name": "manifest", "ok": False, "detail": msg}],
            "errors": [msg],
            "warnings": [],
            "package": None,
            "message": msg,
        }

    manifest: plugin_manifest.Manifest | None = None
    try:
        manifest = plugin_manifest.load_manifest(root, allow_core_hook=False)
        compat_issues = [*plugin_manifest.check_compatibility(manifest, covey_version=covey_version),
                         *gateways.manifest_problems(manifest)]
        warnings.extend(manifest.warnings)
        if compat_issues:
            errors.extend(compat_issues)
            checks.append({"name": "manifest", "ok": False, "detail": "；".join(compat_issues)})
        else:
            checks.append({"name": "manifest", "ok": True, "detail": f"{manifest.id} v{manifest.version}"})
    except plugin_manifest.ManifestError as exc:
        errors.append(f"清单校验未通过: {exc}")
        checks.append({"name": "manifest", "ok": False, "detail": str(exc)})

    if manifest is not None:
        file_errors, file_warnings = _check_referenced_files(root, manifest)
        errors.extend(file_errors)
        warnings.extend(file_warnings)
        checks.append({
            "name": "files",
            "ok": not file_errors,
            "detail": "引用文件完整" if not file_errors else f"发现 {len(file_errors)} 处缺失或超限",
        })

    ast_errors = _check_ast_isolation(root)
    errors.extend(ast_errors)
    checks.append({
        "name": "ast_isolation",
        "ok": not ast_errors,
        "detail": "未发现核心/扩展反向导入" if not ast_errors else f"发现 {len(ast_errors)} 处隔离违规",
    })

    package_info: dict[str, Any] | None = None
    if manifest is not None:
        try:
            package_info = _pack_roundtrip_check(root, manifest)
            checks.append({
                "name": "pack_roundtrip",
                "ok": True,
                "detail": f"{package_info['file_count']} 文件，{package_info['size_bytes']} B，sha256={package_info['sha256'][:12]}…",
            })
        except (ValueError, OSError, plugin_market.MarketError, plugin_manifest.ManifestError) as exc:
            errors.append(f"打包回环自检未通过: {exc}")
            checks.append({"name": "pack_roundtrip", "ok": False, "detail": str(exc)})

    ok = not errors
    pid = manifest.id if manifest is not None else root.name
    version = manifest.version if manifest is not None else ""
    lines = [
        f"校验{'通过' if ok else '未通过'}：{pid}" + (f" v{version}" if version else "") + f" ({root})",
        *[f"  [{'PASS' if c['ok'] else 'FAIL'}] {c['name']}: {c['detail']}" for c in checks],
    ]
    if errors:
        lines.append("错误：")
        lines.extend(f"  - {err}" for err in errors)
    if warnings:
        lines.append("提示：")
        lines.extend(f"  - {warn}" for warn in warnings)
    return {
        "ok": ok,
        "plugin_id": pid,
        "version": version,
        "path": str(root),
        "checks": checks,
        "errors": errors,
        "warnings": warnings,
        "package": package_info,
        "message": "\n".join(lines),
    }


def run_plugin_tests(plugin_dir: Path, timeout: int = 120) -> dict[str, Any]:
    """Discover and execute a plugin's self-contained ``tests/test_*.py`` suite under ``python -I``."""
    root = Path(plugin_dir).expanduser().resolve()
    if not root.is_dir():
        msg = f"插件目录不存在: {plugin_dir}"
        return {"ok": False, "plugin_id": "", "path": str(root), "returncode": 1, "output": "", "message": msg}
    manifest_file = root / plugin_manifest.MANIFEST_FILENAME
    plugin_id = root.name
    if manifest_file.is_file():
        manifest = plugin_manifest.load_manifest(root, allow_core_hook=False)
        plugin_id = manifest.id

    tests_dir = root / "tests"
    test_files = sorted(p.relative_to(root).as_posix() for p in tests_dir.glob("test_*.py")) if tests_dir.is_dir() else []
    if not test_files:
        msg = f"插件 {plugin_id} 未找到可执行的单测文件（期望 {tests_dir}/test_*.py）"
        return {
            "ok": False,
            "plugin_id": plugin_id,
            "path": str(root),
            "tests_dir": str(tests_dir),
            "test_files": [],
            "returncode": 1,
            "duration_ms": 0,
            "output": "",
            "message": msg,
        }

    # Isolate from host PYTHONPATH and COVEY_* env so plugin tests stay genuinely self-contained.
    clean_env: dict[str, str] = {}
    path_val = os.environ.get("PATH")
    if path_val is not None:
        clean_env["PATH"] = path_val
    home_val = os.environ.get("HOME")
    if home_val is not None:
        clean_env["HOME"] = home_val
    started = time.monotonic()
    try:
        done = subprocess.run(
            [sys.executable, "-B", "-I", "-m", "unittest", "discover", "-s", str(tests_dir), "-p", "test_*.py", "-v"],
            cwd=str(root),
            env=clean_env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        elapsed = int((time.monotonic() - started) * 1000)
        msg = f"插件 {plugin_id} 单测超时（>{timeout}s）"
        return {
            "ok": False,
            "plugin_id": plugin_id,
            "path": str(root),
            "tests_dir": str(tests_dir),
            "test_files": test_files,
            "returncode": 124,
            "duration_ms": elapsed,
            "output": str(exc.stdout or "") + str(exc.stderr or ""),
            "message": msg,
        }

    elapsed = int((time.monotonic() - started) * 1000)
    combined = ((done.stdout or "") + ("\n" if done.stdout and done.stderr else "") + (done.stderr or "")).strip()
    ok = done.returncode == 0
    header = f"插件 {plugin_id} 单测{'通过' if ok else '未通过'}（{len(test_files)} 个文件，耗时 {elapsed} ms）"
    return {
        "ok": ok,
        "plugin_id": plugin_id,
        "path": str(root),
        "tests_dir": str(tests_dir),
        "test_files": test_files,
        "returncode": done.returncode,
        "duration_ms": elapsed,
        "output": combined,
        "message": f"{header}\n{combined}" if combined else header,
    }


def dev_install_plugin(
    paths: plugin_store.PluginPaths,
    plugin_dir: Path,
    dry_run: bool = False,
    install_deps: bool = True,
) -> dict[str, Any]:
    """Validate a local plugin directory and install it into the local data home without mutating the source repo."""
    root = Path(plugin_dir).expanduser().resolve()
    validation = validate_plugin(root)
    if not validation["ok"]:
        return {
            "ok": False,
            "plugin_id": validation["plugin_id"],
            "path": str(root),
            "validation": validation,
            "message": f"本地安装前校验未通过，未改动数据根：\n{validation['message']}",
        }

    plan = plugin_market.preview_install(paths, str(root))
    if dry_run:
        shutil.rmtree(paths.staging_dir / plan["plan_id"], ignore_errors=True)
        return {
            "ok": True,
            "dry_run": True,
            "plugin_id": plan["plugin_id"],
            "version": plan["version"],
            "validation": validation,
            "plan": plan,
            "message": f"预览本地安装：{plan['name']} ({plan['plugin_id']}) v{plan['version']}（校验通过，未落盘）",
        }

    done = plugin_market.commit_install(
        paths,
        plan["plan_id"],
        plan["plan_hash"],
        risk_acknowledged=True,
        enable_after=True,
        install_deps=install_deps,
    )
    installed_dir = paths.plugin_version_dir(done["plugin_id"], done["version"])
    next_hint = "（请运行 login 完成账号登录）" if done.get("next_action") == "auth" else "（已启用，源仓库未改动）"
    return {
        "ok": True,
        "plugin_id": done["plugin_id"],
        "version": done["version"],
        "installed_dir": str(installed_dir),
        "source": "local",
        "validation": validation,
        "record": done["record"],
        "next_action": done.get("next_action", ""),
        "message": f"已本地安装 {done['plugin_id']} v{done['version']} 到 {installed_dir}{next_hint}",
    }
