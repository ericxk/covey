"""Unit tests for plugin manifests, restricted config schemas, locked storage, sealed secrets, logs, catalog and ops."""
from __future__ import annotations

import base64
import contextlib
import errno
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from support import REPO

from covey.core import (
    plugin_catalog,
    plugin_logs,
    plugin_manifest,
    plugin_ops,
    plugin_schema,
    plugin_secrets,
    plugin_store,
)
from covey.core.state import Unreadable


def sample_manifest_dict(**overrides) -> dict:
    base = {
        "manifest_version": 1,
        "id": "demo-channel",
        "name": "示例渠道助手",
        "version": "1.2.0",
        "description": "用于测试插件底座的示例渠道插件",
        "publisher": "covey-test",
        "homepage": "https://example.com/plugins/demo-channel",
        "license": "MIT",
        "official_protocol": True,
        "risk_notice": "",
        "engines": {"covey": ">=0.3.0", "plugin_protocol": 1},
        "runtime": {
            "kind": "python_venv",
            "entry": ["python", "-I", "plugin_main.py"],
            "python_requires": ">=3.10",
            "activation": "on_startup",
            "idle_timeout_seconds": 600,
            "ready_timeout_seconds": 30,
            "rpc_timeout_seconds": 60,
        },
        "contributes": {
            "channel": {
                "id": "demo",
                "display_name": "示例",
                "connection_provider": "demo_proto",
                "capabilities": {"format": "plain", "max_text": 3500},
                "yields": [],
            },
            "connector": {
                "id": "demo-auth",
                "capabilities": ["status", "auth"],
                "connection_provider": "demo_proto",
                "read_tools": [],
                "write_actions": [],
            },
            "declarative": {"skills": [], "prompts": []},
            "mcp_servers": [],
        },
        "auth": {
            "connection_provider": "demo_proto",
            "mode": "multi_step",
            "supported_steps": ["qr", "scanned", "pin", "external_verify"],
            "requires_login_after_install": True,
        },
        "configuration": {
            "type": "object",
            "properties": {
                "base_url": {
                    "type": "string",
                    "format": "uri",
                    "title": "接口地址",
                    "default": "https://api.example.com",
                    "clears_secrets": ["api_key"],
                },
                "reply_prefix": {
                    "type": "string",
                    "title": "回复前缀",
                    "maxLength": 32,
                    "default": "",
                },
            },
        },
        "secrets": [
            {"key": "api_key", "title": "接口密钥", "managed_by": "user", "required": False},
        ],
        "settings_check": {"enabled": True, "timeout_seconds": 10},
        "permissions": {
            "network_hosts": ["api.example.com"],
            "local_data": True,
            "connections": ["demo_proto:owner"],
            "write_confirmation": "confirm_always",
            "risk_level": "low",
            "summary": ["连接示例接口收发消息"],
        },
    }
    base.update(overrides)
    return base


class ManifestTests(unittest.TestCase):
    def test_valid_manifest_and_semver_ranges(self):
        mf = plugin_manifest.parse_manifest_dict(sample_manifest_dict())
        self.assertEqual(mf.id, "demo-channel")
        self.assertFalse(mf.is_declarative_only)
        self.assertEqual(mf.slots, ("channel", "connector"))
        self.assertEqual(plugin_manifest.check_compatibility(mf, "1.5.0"), [])
        self.assertTrue(plugin_manifest.satisfies_range("1.2.3", ">=1.0.0, <2.0.0"))
        self.assertTrue(plugin_manifest.satisfies_range("1.9.0", "^1.2.0"))
        self.assertFalse(plugin_manifest.satisfies_range("2.0.0", "^1.2.0"))
        self.assertTrue(plugin_manifest.satisfies_range("1.2.9", "~1.2.3"))
        self.assertFalse(plugin_manifest.satisfies_range("1.3.0", "~1.2.3"))
        with self.assertRaises(ValueError):
            plugin_manifest.parse_semver("1.0.0+build.1")

    def test_plugin_id_regex_and_underscore_warning(self):
        self.assertTrue(plugin_manifest.validate_plugin_id("ab"))
        self.assertTrue(plugin_manifest.validate_plugin_id("covey_internal"))
        self.assertTrue(plugin_manifest.validate_plugin_id("wechat-ilink-1"))
        self.assertFalse(plugin_manifest.validate_plugin_id("a"))
        self.assertFalse(plugin_manifest.validate_plugin_id("a" * 33))
        self.assertFalse(plugin_manifest.validate_plugin_id("BadCase"))
        self.assertFalse(plugin_manifest.validate_plugin_id("../evil"))
        mf = plugin_manifest.parse_manifest_dict(sample_manifest_dict(id="legacy_name"))
        self.assertTrue(any("连字符" in w for w in mf.warnings))

    def test_size_bom_unknown_keys_and_forward_contributes(self):
        raw = json.dumps(sample_manifest_dict()).encode("utf-8")
        with self.assertRaisesRegex(plugin_manifest.ManifestError, "BOM"):
            plugin_manifest.parse_manifest_bytes(b"\xef\xbb\xbf" + raw)
        with self.assertRaisesRegex(plugin_manifest.ManifestError, "上限"):
            plugin_manifest.parse_manifest_bytes(b" " * (plugin_manifest.MAX_MANIFEST_BYTES + 1))

        bad_top = sample_manifest_dict(extra_typo=123)
        with self.assertRaisesRegex(plugin_manifest.ManifestError, "未知字段"):
            plugin_manifest.parse_manifest_dict(bad_top)

        future = sample_manifest_dict()
        future["contributes"]["future_slot_v2"] = {"enabled": True}
        mf = plugin_manifest.parse_manifest_dict(future)
        self.assertTrue(any("future_slot_v2" in w for w in mf.warnings))

    def test_unofficial_requires_risk_notice_and_pin_step_name(self):
        with self.assertRaisesRegex(plugin_manifest.ManifestError, "risk_notice"):
            plugin_manifest.parse_manifest_dict(sample_manifest_dict(official_protocol=False, risk_notice=""))
        ok = plugin_manifest.parse_manifest_dict(sample_manifest_dict(official_protocol=False, risk_notice="存在接口失效风险"))
        self.assertFalse(ok.official_protocol)

        bad_auth = sample_manifest_dict()
        bad_auth["auth"]["supported_steps"] = ["qr", "verify_code"]
        with self.assertRaisesRegex(plugin_manifest.ManifestError, "pin"):
            plugin_manifest.parse_manifest_dict(bad_auth)

    def test_pure_declarative_and_mcp_shell_rejection(self):
        decl = sample_manifest_dict()
        decl.pop("runtime")
        decl["contributes"] = {"declarative": {"skills": [], "prompts": []}}
        mf = plugin_manifest.parse_manifest_dict(decl)
        self.assertTrue(mf.is_declarative_only)
        self.assertEqual(mf.slots, ("declarative",))

        bad_mcp = sample_manifest_dict()
        bad_mcp["contributes"]["mcp_servers"] = [
            {"id": "bad-shell", "transport": "stdio", "command": "/bin/sh", "args": ["-c", "echo hi"]}
        ]
        with self.assertRaisesRegex(plugin_manifest.ManifestError, "裸 shell"):
            plugin_manifest.parse_manifest_dict(bad_mcp)

    def test_permissions_diff_and_index_matching(self):
        old_mf = plugin_manifest.parse_manifest_dict(sample_manifest_dict())
        new_data = sample_manifest_dict(version="1.3.0")
        new_data["permissions"]["network_hosts"] = ["api.example.com", "cdn.example.com"]
        new_mf = plugin_manifest.parse_manifest_dict(new_data)
        diff = plugin_manifest.diff_permissions(old_mf.permissions.to_dict(), new_mf.permissions.to_dict())
        self.assertTrue(diff["expanded"])
        self.assertEqual(diff["added_hosts"], ["cdn.example.com"])
        self.assertNotEqual(old_mf.permissions_digest, new_mf.permissions_digest)
        mismatches = plugin_manifest.manifest_matches_index(old_mf, new_mf)
        self.assertTrue(any("version" in m for m in mismatches))
        self.assertTrue(any("permissions" in m for m in mismatches))

    def test_configuration_preserves_declared_property_order_and_channel_caps_allowlist(self):
        ordered = sample_manifest_dict()
        ordered["configuration"] = {
            "type": "object",
            "properties": {
                "zeta_first": {"type": "string", "default": "1"},
                "alpha_second": {"type": "boolean", "default": True},
                "middle_third": {
                    "type": "object",
                    "properties": {
                        "z_inner": {"type": "string", "default": "z"},
                        "a_inner": {"type": "string", "default": "a"},
                    },
                },
            },
        }
        mf = plugin_manifest.parse_manifest_dict(ordered)
        cfg = mf.configuration()
        self.assertEqual(list(cfg["properties"].keys()), ["zeta_first", "alpha_second", "middle_third"])
        self.assertEqual(list(cfg["properties"]["middle_third"]["properties"].keys()), ["z_inner", "a_inner"])

        for bad_caps in (
            {"direct_chat": True},
            {"max_text_chars": 3500},
            {"24h_window": True},
            {"format": "html"},
            {"asks": "popup"},
            {"max_text": 0},
            {"typing": "yes"},
        ):
            bad = sample_manifest_dict()
            bad["contributes"]["channel"]["capabilities"] = bad_caps
            with self.subTest(bad_caps=bad_caps):
                with self.assertRaises(plugin_manifest.ManifestError):
                    plugin_manifest.parse_manifest_dict(bad)


class SchemaTests(unittest.TestCase):
    def test_restricted_subset_rejects_forbidden_and_deep_nesting(self):
        for bad in (
            {"type": "object", "properties": {}, "$ref": "#/defs/a"},
            {"type": "object", "properties": {}, "additionalProperties": True},
            {"type": "object", "properties": {"a": {"type": "array", "items": {"type": "object"}}}},
            {
                "type": "object",
                "properties": {
                    "g1": {
                        "type": "object",
                        "properties": {"g2": {"type": "object", "properties": {"x": {"type": "string"}}}},
                    }
                },
            },
        ):
            with self.assertRaises(plugin_schema.SchemaError):
                plugin_schema.validate_schema(bad)

    def test_value_validation_bool_vs_int_uri_and_check_saved(self):
        schema = plugin_schema.validate_schema(
            {
                "type": "object",
                "required": ["endpoint"],
                "properties": {
                    "endpoint": {"type": "string", "format": "uri", "clears_secrets": ["token"]},
                    "retries": {"type": "integer", "minimum": 1, "maximum": 5, "default": 2},
                    "tags": {"type": "array", "items": {"type": "string", "enum": ["a", "b"]}},
                    "group": {
                        "type": "object",
                        "properties": {"model": {"type": "string", "format": "model_picker"}},
                    },
                },
            },
            secret_keys=("token",),
        )
        norm, errs = plugin_schema.validate_config(
            schema,
            {"endpoint": "https://api.example.com", "retries": 3, "tags": ["a"], "group": {"model": "codex/gpt"}},
        )
        self.assertEqual(errs, [])
        self.assertEqual(norm["retries"], 3)

        _, bad_bool = plugin_schema.validate_config(schema, {"endpoint": "https://api.example.com", "retries": True})
        self.assertTrue(bad_bool)
        _, bad_uri = plugin_schema.validate_config(schema, {"endpoint": "http://evil.example.com"})
        self.assertTrue(bad_uri)

        cleared = plugin_schema.clears_secrets_for_change(
            schema, {"endpoint": "https://a.example.com"}, {"endpoint": "https://b.example.com"}
        )
        self.assertEqual(cleared, ["token"])

        new_schema = plugin_schema.validate_schema(
            {"type": "object", "properties": {"endpoint": {"type": "string", "format": "uri"}, "retries": {"type": "integer", "maximum": 2}}}
        )
        conflicts = plugin_schema.check_saved({"endpoint": "https://api.example.com", "retries": 5}, new_schema)
        self.assertTrue(conflicts)

    def test_prune_undeclared_nested_groups_and_restore_round_trip(self):
        new_schema = plugin_schema.validate_schema(
            {
                "type": "object",
                "properties": {
                    "retries": {"type": "integer"},
                    "channel": {"type": "object", "properties": {"port": {"type": "integer"}}},
                    "safety": {"type": "object", "properties": {"level": {"type": "string"}}},
                    "empty": {"type": "object", "properties": {"note": {"type": "string"}}},
                    "binding": {"type": "object", "format": "model_binding"},
                },
            }
        )
        saved = {
            "retries": "not-a-number",
            "channel": {"mode": "full", "port": 8080},
            "inbox": {"limit": 20, "folder": "all"},
            "safety": {"strict": True},
            "empty": {},
            "binding": {"harness": "codex", "model": "m1"},
            "legacy_flag": False,
        }
        kept, pruned = plugin_schema.prune_undeclared(saved, new_schema)
        # Declared keys stay as they are (even with the wrong type), the group emptied by pruning goes away,
        # a group that was already empty stays.
        self.assertEqual(
            kept,
            {
                "retries": "not-a-number",
                "channel": {"port": 8080},
                "empty": {},
                "binding": {"harness": "codex", "model": "m1"},
            },
        )
        self.assertEqual(
            pruned,
            [
                {"path": ["channel", "mode"], "value": "full"},
                {"path": ["inbox"], "value": {"limit": 20, "folder": "all"}},
                {"path": ["safety", "strict"], "value": True},
                {"path": ["legacy_flag"], "value": False},
            ],
        )
        self.assertEqual(plugin_schema.restore_pruned(kept, pruned), saved)
        self.assertEqual(kept["channel"], {"port": 8080}, "restore must not edit the config it was given")

        # A schema that dropped every field prunes everything; nothing to prune leaves the config whole.
        self.assertEqual(plugin_schema.prune_undeclared({"a": 1, "b": {"c": 2}}, None), ({}, [
            {"path": ["a"], "value": 1},
            {"path": ["b"], "value": {"c": 2}},
        ]))
        self.assertEqual(plugin_schema.prune_undeclared({"retries": 3}, new_schema), ({"retries": 3}, []))

    def test_check_saved_skips_obsolete_keys_but_blocks_type_conflicts(self):
        new_schema = plugin_schema.validate_schema(
            {
                "type": "object",
                "properties": {
                    "retries": {"type": "integer", "maximum": 5},
                    "channel": {"type": "object", "properties": {"port": {"type": "integer"}}},
                },
            }
        )
        self.assertEqual(
            plugin_schema.check_saved(
                {"retries": 3, "channel": {"mode": "full", "port": 1}, "inbox": {"limit": 20}, "web_mode": "full"},
                new_schema,
            ),
            [],
        )
        self.assertEqual(plugin_schema.check_saved({"inbox": {"limit": 20}}, None), [])

        conflicts = plugin_schema.check_saved({"retries": "three", "inbox": {"limit": 20}}, new_schema)
        self.assertEqual(conflicts, ["retries: 需要整数"])
        nested = plugin_schema.check_saved({"channel": {"port": "8080", "mode": "full"}}, new_schema)
        self.assertEqual(nested, ["channel.port: 需要整数"])
        not_a_group = plugin_schema.check_saved({"channel": "full"}, new_schema)
        self.assertEqual(not_a_group, ["channel: 配置值必须是对象"])


class StoreSecretsLogsOpsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.paths = plugin_store.resolve_paths(data_home=self.root / "data", state_dir=self.root / "state")
        plugin_store.ensure_layout(self.paths)

    def test_store_unreadable_guard_and_single_owner_connections(self):
        plugin_store.upsert_installed(self.paths, "demo-a", {"current_version": "1.0.0", "enabled": True})
        self.assertEqual(plugin_store.get_installed(self.paths, "demo-a")["current_version"], "1.0.0")

        # Corrupt JSON on disk must refuse overwrite with Unreadable (G1).
        self.paths.registry_file.write_text("{corrupt", encoding="utf-8")
        with self.assertRaises(Unreadable):
            plugin_store.upsert_installed(self.paths, "demo-b", {"current_version": "1.0.0"})
        self.assertEqual(self.paths.registry_file.read_text(encoding="utf-8"), "{corrupt")

        conn = plugin_store.upsert_connection(
            self.paths, "demo:default", {"owner_plugin_id": "demo-a", "provider": "demo", "auth_state": "signed_in"}
        )
        self.assertEqual(conn["owner_plugin_id"], "demo-a")
        with self.assertRaisesRegex(ValueError, "已归属"):
            plugin_store.upsert_connection(
                self.paths, "demo:default", {"owner_plugin_id": "demo-b", "provider": "demo", "auth_state": "signed_in"}
            )
        shared = plugin_store.share_connection(self.paths, "demo:default", "demo-b")
        self.assertEqual(shared["shared_with"], ["demo-b"])

    def test_secrets_permissions_aad_fail_closed_and_missing_crypto(self):
        # Permission checks: 0o644, symlink and hardlink must all be refused.
        bad_mode = self.root / "loose.key"
        bad_mode.write_text("secret", encoding="utf-8")
        os.chmod(bad_mode, 0o644)
        with self.assertRaises(plugin_secrets.CredentialPermissionError):
            plugin_secrets.open_private_file_read(bad_mode)

        good_file = self.root / "tight.key"
        good_file.write_text("secret", encoding="utf-8")
        os.chmod(good_file, 0o600)
        sym = self.root / "sym.key"
        sym.symlink_to(good_file)
        with self.assertRaises(plugin_secrets.CredentialPermissionError):
            plugin_secrets.open_private_file_read(sym)

        hard = self.root / "hard.key"
        os.link(good_file, hard)
        with self.assertRaises(plugin_secrets.CredentialPermissionError):
            plugin_secrets.open_private_file_read(good_file)

        # Missing cryptography must fail closed (never write plaintext).
        with mock.patch.object(plugin_secrets, "_load_aesgcm", side_effect=plugin_secrets.CryptoUnavailableError("no crypto")):
            with self.assertRaises(plugin_secrets.CryptoUnavailableError):
                plugin_secrets.write_plugin_secrets(self.paths, "demo-channel", {"api_key": "abcdefghijklmnop"})
        self.assertFalse(self.paths.plugin_secret_file("demo-channel").exists())

        # Sealed round-trip + hint masking + cross-scope AAD rejection.
        meta = plugin_secrets.write_plugin_secrets(
            self.paths,
            "demo-channel",
            {"api_key": "abcdefghijklmnop", "short_key": "123456"},
        )
        self.assertEqual(meta["api_key"], {"set": True, "hint": "…mnop"})
        self.assertEqual(meta["short_key"], {"set": True, "hint": ""})
        enc_path = self.paths.plugin_secret_file("demo-channel")
        self.assertEqual(stat.S_IMODE(enc_path.stat().st_mode), 0o600)
        self.assertNotIn("abcdefghijklmnop", enc_path.read_text(encoding="utf-8"))
        self.assertEqual(plugin_secrets.read_plugin_secrets(self.paths, "demo-channel")["api_key"], "abcdefghijklmnop")

        # Swapping encrypted envelope to another plugin ID must fail AAD check.
        other_enc = self.paths.plugin_secret_file("other-plugin")
        other_enc.write_bytes(enc_path.read_bytes())
        os.chmod(other_enc, 0o600)
        with self.assertRaises(plugin_secrets.SecretEnvelopeError):
            plugin_secrets.read_plugin_secrets(self.paths, "other-plugin")

        # Fail-Closed SetConfigClearing: changing base_url clears api_key FIRST.
        mf = plugin_manifest.parse_manifest_dict(sample_manifest_dict())
        plugin_store.write_config(self.paths, "demo-channel", {"base_url": "https://old.example.com", "reply_prefix": ""})
        with mock.patch.object(plugin_secrets, "clear_plugin_secret_keys", side_effect=OSError("disk error")):
            with self.assertRaises(OSError):
                plugin_secrets.save_config_with_clearing(
                    self.paths, "demo-channel", mf, {"base_url": "https://new.example.com", "reply_prefix": ""}
                )
        # Config must remain unchanged on clear failure.
        self.assertEqual(plugin_store.read_config(self.paths, "demo-channel")["base_url"], "https://old.example.com")

        saved, cleared = plugin_secrets.save_config_with_clearing(
            self.paths, "demo-channel", mf, {"base_url": "https://new.example.com", "reply_prefix": "hi"}
        )
        self.assertEqual(cleared, ["api_key"])
        self.assertEqual(saved["base_url"], "https://new.example.com")
        self.assertNotIn("api_key", plugin_secrets.read_plugin_secrets(self.paths, "demo-channel"))

        self.assertTrue(plugin_secrets.shred_plugin_secrets(self.paths, "demo-channel"))
        self.assertFalse(enc_path.exists())

    def test_log_ring_dual_redaction_truncation_and_rotation(self):
        log_file = self.paths.plugin_log_file("demo-channel")
        ring = plugin_logs.PluginLogRing("demo-channel", log_path=log_file, max_lines=5, max_file_bytes=4096)
        raw_secret = "mySuperSecretVal99"
        ring.set_secrets([raw_secret])
        b64_secret = base64.b64encode(raw_secret.encode("utf-8")).decode("ascii")
        ring.append(f"Cookie: sid=abc123; raw={raw_secret} b64={b64_secret} Authorization: Bearer tok_xyz123456")
        tail = ring.tail()
        line = tail["lines"][0]["text"]
        self.assertNotIn(raw_secret, line)
        self.assertNotIn(b64_secret, line)
        self.assertNotIn("tok_xyz123456", line)
        self.assertIn("[已隐藏]", line)

        # Oversized UTF-8 line must explicitly mark truncation.
        big = "中" * 2000
        entry = ring.append(big)
        self.assertIn("[已截断，原长", entry["text"])
        self.assertLessEqual(len(entry["text"].encode("utf-8")), plugin_logs.MAX_LINE_BYTES + 64)

        # Ring caps at max_lines and paginates by after_seq.
        for i in range(6):
            ring.append(f"line-{i}")
        page = ring.tail(after_seq=5, limit=10)
        self.assertEqual(len(page["lines"]), 3)
        self.assertTrue(plugin_logs.flush())
        self.assertEqual(stat.S_IMODE(log_file.stat().st_mode), 0o600)

    def test_ops_restart_reconciliation_settles_dead_owner(self):
        op = plugin_ops.start_op(self.paths, "demo-channel", "install", ("download", "install"))
        plugin_ops.update_step(self.paths, op["op_run_id"], "download", "done")
        plugin_ops.update_step(self.paths, op["op_run_id"], "install", "running")
        # Simulate a dead owner PID from a previous Bridge process.
        raw = json.loads(self.paths.ops_file.read_text(encoding="utf-8"))
        raw["ops"][0]["owner"] = {"pid": 99999999, "start_ticks": "1", "boot_id": "dead-boot"}
        self.paths.ops_file.write_text(json.dumps(raw), encoding="utf-8")

        settled = plugin_ops.reconcile_ops_on_startup(self.paths)
        self.assertEqual(len(settled), 1)
        self.assertEqual(settled[0]["state"], "failed")
        self.assertTrue(settled[0]["retryable"])
        install_step = next(s for s in settled[0]["steps"] if s["key"] == "install")
        self.assertEqual(install_step["state"], "failed")

    def test_core_hook_projection_and_active_skills(self):
        ext_root = self.root / "exts"
        pkg = ext_root / "sample_ext"
        pkg.mkdir(parents=True)
        (pkg / "__init__.py").write_text("", encoding="utf-8")
        (pkg / "manifest.py").write_text("HARNESSES = {}\nPROVIDERS = []\nSETTINGS = {}\n", encoding="utf-8")
        (pkg / "README.md").write_text("# 示例传统扩展\n", encoding="utf-8")

        env_map = {"COVEY_EXTENSION_PATH": str(ext_root), "COVEY_EXTENSIONS": "sample_ext", "COVEY_DATA_HOME": str(self.root / "data")}
        hooks = plugin_catalog.project_core_hooks(env_map=env_map, root=self.root)
        self.assertEqual(len(hooks), 1)
        self.assertEqual(hooks[0]["runtime_kind"], "core_hook")
        self.assertTrue(hooks[0]["requires_restart"])
        self.assertFalse(hooks[0]["capabilities_ui"]["can_uninstall"])
        self.assertIn("无法单独卸载", hooks[0]["capabilities_ui"]["disabled_reasons"]["uninstall"])

        # Declarative skill atomic projection.
        vdir = self.paths.plugin_version_dir("demo-skill", "1.0.0")
        skill_dir = vdir / "skills" / "review"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text("---\nname: review\ndescription: 代码走读技能\n---\n# Review\n", encoding="utf-8")
        mf = sample_manifest_dict(id="demo-skill", version="1.0.0")
        mf.pop("runtime")
        mf["contributes"] = {"declarative": {"skills": [{"name": "review", "path": "skills/review", "scopes": ["topic"]}], "prompts": []}}
        (vdir / plugin_manifest.MANIFEST_FILENAME).write_text(json.dumps(mf), encoding="utf-8")
        plugin_store.upsert_installed(self.paths, "demo-skill", {"current_version": "1.0.0", "enabled": True, "runtime_kind": "declarative"})
        proj = plugin_store.rebuild_active_skills(self.paths)
        self.assertEqual(len(proj["skills"]), 1)
        self.assertTrue((self.paths.active_skills_dir / "demo-skill-review" / "SKILL.md").is_file())

    def test_load_manifest_caches_by_path_and_mtime(self):
        from unittest import mock

        pdir = self.root / "cached-plugin"
        pdir.mkdir(parents=True)
        mpath = pdir / plugin_manifest.MANIFEST_FILENAME
        mf1 = sample_manifest_dict(id="cached-plugin", version="1.0.0")
        mpath.write_text(json.dumps(mf1), encoding="utf-8")

        with mock.patch.object(
            plugin_manifest, "parse_manifest_bytes", wraps=plugin_manifest.parse_manifest_bytes
        ) as spy_parse:
            first = plugin_manifest.load_manifest(pdir)
            second = plugin_manifest.load_manifest(mpath)
            self.assertIs(first, second)
            self.assertEqual(spy_parse.call_count, 1)

            # Updating file content & mtime invalidates cache automatically.
            mf2 = sample_manifest_dict(id="cached-plugin", version="1.0.1")
            mpath.write_text(json.dumps(mf2), encoding="utf-8")
            st = mpath.stat()
            os.utime(mpath, ns=(st.st_atime_ns, st.st_mtime_ns + 10_000_000))
            third = plugin_manifest.load_manifest(pdir)
            self.assertEqual(third.version, "1.0.1")
            self.assertEqual(spy_parse.call_count, 2)


class LogFileWrittenBesideTheOperation(unittest.TestCase):
    """core/plugin_logs.py: a plugin's log file is written by the writer thread, never by the thread that appends (the
    plugin's reader, right after each RPC) under the ring's lock, which every reply of the plugin takes to hide its secrets.
    A write the network disk holds for seconds holds no operation of the plugin."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.log_file = Path(tmp.name).resolve() / "logs" / "slow-disk.log"
        self.ring = plugin_logs.PluginLogRing("slow-disk", log_path=self.log_file)
        self.addCleanup(plugin_logs.flush)  # Before the folder goes.

    def held(self, entered: threading.Event, released: threading.Event):
        """The ring's log file opens only once ``released`` (the disk holds it); ``entered`` once the writer is waiting."""
        real, ring = plugin_logs.PluginLogRing._open, self.ring

        def opened(this):
            if this is ring:
                entered.set()
                released.wait(10)
            return real(this)
        return mock.patch.object(plugin_logs.PluginLogRing, "_open", opened)

    def texts(self) -> list:
        return [line.split("] ", 1)[1] for line in self.log_file.read_text(encoding="utf-8").splitlines()]

    @contextlib.contextmanager
    def trace_ring_io(self, ring: plugin_logs.PluginLogRing, *, fail_closes: int = 0, fail_writes: int = 0):
        """Track open/close counts for ``ring`` on the writer thread and inject ``EDQUOT`` like NFSv4."""
        real_open = plugin_logs.PluginLogRing._open
        real_write = os.write
        real_close = os.close
        active_fds: set[int] = set()
        closed_fds: set[int] = set()
        stats: dict[str, object] = {
            "opens": 0,
            "closes": 0,
            "double_closes": [],
            "fail_closes": fail_closes,
            "fail_writes": fail_writes,
        }

        def opened(this):
            fd = real_open(this)
            if this is ring:
                stats["opens"] = int(stats["opens"]) + 1
                active_fds.add(fd)
                closed_fds.discard(fd)
            return fd

        def fake_write(fd, data):
            if threading.current_thread().name == "plugin-log-writer" and fd in active_fds:
                if int(stats["fail_writes"]) > 0:
                    stats["fail_writes"] = int(stats["fail_writes"]) - 1
                    raise OSError(errno.EDQUOT, "Disk quota exceeded")
            return real_write(fd, data)

        def fake_close(fd):
            if threading.current_thread().name == "plugin-log-writer":
                if fd in active_fds:
                    active_fds.remove(fd)
                    closed_fds.add(fd)
                    stats["closes"] = int(stats["closes"]) + 1
                    real_close(fd)  # Linux/NFSv4 releases the fd even when close() reports EDQUOT.
                    if int(stats["fail_closes"]) > 0:
                        stats["fail_closes"] = int(stats["fail_closes"]) - 1
                        raise OSError(errno.EDQUOT, "Disk quota exceeded")
                    return
                if fd in closed_fds:
                    stats["closes"] = int(stats["closes"]) + 1
                    stats["double_closes"].append(fd)
                    real_close(fd)
                    return
            return real_close(fd)

        with mock.patch.object(plugin_logs.PluginLogRing, "_open", opened), \
                mock.patch.object(plugin_logs.os, "write", fake_write), \
                mock.patch.object(plugin_logs.os, "close", fake_close):
            yield stats

    def test_appends_go_on_while_the_disk_holds_the_write_and_reach_the_file_in_order_after_it(self):
        entered, released = threading.Event(), threading.Event()
        self.addCleanup(released.set)
        with self.held(entered, released):
            self.ring.append("line-0")
            self.assertTrue(entered.wait(5))
            started = time.monotonic()
            for i in range(1, 50):
                self.ring.append(f"line-{i}")
            self.assertEqual(self.ring.sanitize("Cookie: sid=abc"), "Cookie: [已隐藏]", "the ring's lock is free")
            self.assertLess(time.monotonic() - started, 0.5)
            self.assertFalse(plugin_logs.flush(0.2), "the disk still holds them")
            self.assertEqual(len(self.ring.tail()["lines"]), 50)
            released.set()
            self.assertTrue(plugin_logs.flush(5))
        self.assertEqual(self.texts(), [f"line-{i}" for i in range(50)])
        self.assertEqual(stat.S_IMODE(self.log_file.stat().st_mode), 0o600)

    def test_a_full_queue_keeps_the_lines_in_memory_only_and_the_file_says_how_many_it_lacks(self):
        entered, released = threading.Event(), threading.Event()
        self.addCleanup(released.set)
        with self.held(entered, released), mock.patch.object(plugin_logs, "QUEUE_LINES", 5), \
                self.assertLogs("covey.core.plugin_logs", "WARNING") as logged:
            self.ring.append("first")
            self.assertTrue(entered.wait(5))  # The writer took it and the disk holds it.
            for i in range(20):
                self.ring.append(f"line-{i}")
            released.set()
            self.assertTrue(plugin_logs.flush(5))
        self.assertEqual(len(self.ring.tail()["lines"]), 21, "the ring has every line")
        self.assertEqual(self.texts(), ["first", *[f"line-{i}" for i in range(5)], "写盘跟不上，这里少记了 15 行"])
        self.assertEqual(len(logged.output), 1)
        self.assertIn("15 log lines not written", logged.output[0])

    def test_the_folder_is_made_once_and_again_when_it_is_gone(self):
        with mock.patch.object(plugin_logs, "ensure_private_dir", wraps=plugin_logs.ensure_private_dir) as made:
            for i in range(3):
                self.ring.append(f"line-{i}")
                self.assertTrue(plugin_logs.flush(5))
            self.assertEqual(made.call_count, 1)
            shutil.rmtree(self.log_file.parent)
            self.ring.append("again")
            self.assertTrue(plugin_logs.flush(5))
            self.assertEqual(made.call_count, 2)
        self.assertEqual(self.texts(), ["again"])

    def test_a_write_that_failed_is_logged_once_and_the_next_one_writes_again(self):
        real, failures = plugin_logs.PluginLogRing._open, [2]

        def opened(this):
            if this is self.ring and failures[0]:
                failures[0] -= 1
                raise OSError(5, "Input/output error")
            return real(this)

        with mock.patch.object(plugin_logs.PluginLogRing, "_open", opened), \
                self.assertLogs("covey.core.plugin_logs", "WARNING") as logged:
            for text in ("lost-1", "lost-2", "written"):
                self.ring.append(text)
                self.assertTrue(plugin_logs.flush(5))
        self.assertEqual(len(logged.output), 1, "said once a failure")
        self.assertIn("OSError", logged.output[0])
        self.assertEqual(self.texts(), ["written"])
        self.assertEqual([line["text"] for line in self.ring.tail()["lines"]], ["lost-1", "lost-2", "written"])

    def test_lines_still_waiting_reach_the_file_when_the_process_exits(self):
        script = textwrap.dedent("""
            import sys, time
            from pathlib import Path
            from unittest import mock
            from covey.core import plugin_logs

            real = plugin_logs.PluginLogRing._open

            def slow(ring):
                time.sleep(0.5)
                return real(ring)

            mock.patch.object(plugin_logs.PluginLogRing, "_open", slow).start()
            ring = plugin_logs.PluginLogRing("exiting", log_path=Path(sys.argv[1]))
            for i in range(200):
                ring.append(f"line-{i}")
        """)
        done = subprocess.run([sys.executable, "-B", "-c", script, str(self.log_file)], cwd=REPO, capture_output=True,
                              text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.texts(), [f"line-{i}" for i in range(200)])

    def test_close_quota_error_on_normal_write_closes_once_suppresses_and_recovers(self):
        with self.trace_ring_io(self.ring, fail_closes=3) as stats, \
                self.assertLogs("covey.core.plugin_logs", "WARNING") as logged:
            for i in range(3):
                self.ring.append(f"quota-fail-{i}")
                self.assertTrue(plugin_logs.flush(5))
            self.assertEqual(stats["opens"], 3)
            self.assertEqual(stats["closes"], 3)
            self.assertEqual(stats["double_closes"], [])
            self.assertEqual(len(logged.records), 1, "EDQUOT on close must be suppressed after one warning")
            self.assertEqual(logged.records[0].levelno, 30)  # logging.WARNING, not ERROR traceback
            self.assertIsNone(logged.records[0].exc_info)
            self.assertIn("OSError", logged.output[0])

            # Quota recovers: writes go through and reset _failing so a later outage warns once again.
            self.ring.append("recovered-1")
            self.assertTrue(plugin_logs.flush(5))
            stats["fail_closes"] = 1
            self.ring.append("quota-again")
            self.assertTrue(plugin_logs.flush(5))
            self.ring.append("recovered-2")
            self.assertTrue(plugin_logs.flush(5))

        self.assertEqual(stats["opens"], 6)
        self.assertEqual(stats["closes"], 6)
        self.assertEqual(stats["double_closes"], [])
        self.assertEqual(len(logged.records), 2)
        self.assertTrue(all(r.levelno == 30 and r.exc_info is None for r in logged.records))
        written = self.texts()
        self.assertIn("recovered-1", written)
        self.assertIn("recovered-2", written)

    def test_close_quota_error_on_rotation_never_double_closes_and_recovers_rotation(self):
        from covey.core import storage_watch

        storage_watch.reset()
        self.addCleanup(storage_watch.reset)
        rotate_log = self.log_file.with_name("rotate-2m.log")
        backup_log = rotate_log.with_name("rotate-2m.log.1")
        rotate_log.parent.mkdir(parents=True, exist_ok=True)
        rotate_log.write_bytes(b"a" * plugin_logs.MAX_FILE_BYTES)
        os.chmod(rotate_log, 0o600)
        old_ino = rotate_log.stat().st_ino
        ring = plugin_logs.PluginLogRing("rotate-2m", log_path=rotate_log)

        # Fail close() once on the poisoned 2 MiB file: rotation must still os.replace() to .1 and write to a fresh inode.
        with self.trace_ring_io(ring, fail_closes=1) as stats, \
                self.assertLogs("covey.core.plugin_logs", "WARNING") as logged:
            ring.append("rotate-on-poisoned-close")
            self.assertTrue(plugin_logs.flush(5))

            self.assertEqual(stats["opens"], 2)  # Old full inode + fresh rotated inode.
            self.assertEqual(stats["closes"], 2)
            self.assertEqual(stats["double_closes"], [], "fd must never be closed twice after rotation close error")
            self.assertEqual(len(logged.records), 1)
            self.assertEqual(logged.records[0].levelno, 30)
            self.assertIsNone(logged.records[0].exc_info)
            self.assertTrue(backup_log.is_file(), "rotation must still replace poisoned file onto .1")
            self.assertEqual(backup_log.stat().st_ino, old_ino)
            self.assertEqual(backup_log.stat().st_size, plugin_logs.MAX_FILE_BYTES)
            self.assertNotEqual(rotate_log.stat().st_ino, old_ino)
            self.assertEqual(stat.S_IMODE(rotate_log.stat().st_mode), 0o600)
            self.assertEqual(storage_watch.snapshot()["full"]["error"], "Disk quota exceeded")
            lines = [line.split("] ", 1)[1] for line in rotate_log.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(lines, ["rotate-on-poisoned-close"])

            # Subsequent growth past 2 MiB rotates cleanly again without extra warnings.
            with rotate_log.open("ab") as fh:
                fh.write(b"b" * plugin_logs.MAX_FILE_BYTES)
            ring.append("second-rotation")
            self.assertTrue(plugin_logs.flush(5))

        self.assertEqual(stats["double_closes"], [])
        self.assertEqual(stats["opens"], stats["closes"])
        self.assertEqual(len(logged.records), 1)
        self.assertIn("rotate-on-poisoned-close", backup_log.read_text(encoding="utf-8"))
        lines = [line.split("] ", 1)[1] for line in rotate_log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(lines, ["second-rotation"])

    def test_repeated_write_ok_close_quota_error_auto_rotates_with_cooldown(self):
        from covey.core import storage_watch

        storage_watch.reset()
        self.addCleanup(storage_watch.reset)
        log_path = self.log_file.with_name("poisoned-inode.log")
        backup_path = log_path.with_name("poisoned-inode.log.1")
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text("old-line\n", encoding="utf-8")
        os.chmod(log_path, 0o600)
        poisoned_ino = log_path.stat().st_ino
        ring = plugin_logs.PluginLogRing("poisoned", log_path=log_path)

        real_close = os.close
        poisoned_fds: set[int] = set()
        real_open = plugin_logs.PluginLogRing._open

        def tracked_open(this):
            fd = real_open(this)
            if this is ring and os.fstat(fd).st_ino == poisoned_ino:
                poisoned_fds.add(fd)
            return fd

        def inode_close(fd):
            if threading.current_thread().name == "plugin-log-writer" and fd in poisoned_fds:
                poisoned_fds.remove(fd)
                real_close(fd)
                raise OSError(errno.EDQUOT, "Disk quota exceeded")
            return real_close(fd)

        with mock.patch.object(plugin_logs.PluginLogRing, "_open", tracked_open), \
                mock.patch.object(plugin_logs.os, "close", inode_close), \
                self.assertLogs("covey.core.plugin_logs", "WARNING") as logged:
            ring.append("hit-1")
            self.assertTrue(plugin_logs.flush(5))
            self.assertFalse(backup_path.exists(), "single close error waits for streak threshold")
            ring.append("hit-2")
            self.assertTrue(plugin_logs.flush(5))
            self.assertTrue(backup_path.is_file(), "consecutive write-ok + close-EDQUOT rotates poisoned inode")
            self.assertEqual(backup_path.stat().st_ino, poisoned_ino)
            ring.append("healed-after-switch")
            self.assertTrue(plugin_logs.flush(5))

        self.assertEqual(len(logged.records), 1)
        self.assertNotEqual(log_path.stat().st_ino, poisoned_ino)
        self.assertIn("healed-after-switch", log_path.read_text(encoding="utf-8"))
        self.assertEqual(storage_watch.snapshot()["full"]["error"], "Disk quota exceeded")

        # Debounce check: when the disk is genuinely full across new inodes too, cooldown blocks repeated renames.
        debounce_log = self.log_file.with_name("debounce.log")
        debounce_ring = plugin_logs.PluginLogRing("debounce", log_path=debounce_log)
        replace_calls = []
        real_replace = os.replace

        def counted_replace(src, dst):
            if Path(src) == debounce_log:
                replace_calls.append((src, dst))
            return real_replace(src, dst)

        with self.trace_ring_io(debounce_ring, fail_closes=6), \
                mock.patch.object(plugin_logs.os, "replace", counted_replace), \
                self.assertLogs("covey.core.plugin_logs", "WARNING") as dlogged:
            for i in range(6):
                debounce_ring.append(f"still-full-{i}")
                self.assertTrue(plugin_logs.flush(5))
        self.assertEqual(len(replace_calls), 1, "cooldown must prevent renaming on every subsequent failure")
        self.assertEqual(len(dlogged.records), 1)

    def test_write_error_with_failing_cleanup_close_closes_once_and_does_not_leak_traceback(self):
        with self.trace_ring_io(self.ring, fail_closes=2, fail_writes=2) as stats, \
                self.assertLogs("covey.core.plugin_logs", "WARNING") as logged:
            for i in range(2):
                self.ring.append(f"write-fail-{i}")
                self.assertTrue(plugin_logs.flush(5))
            self.ring.append("after-write-recovery")
            self.assertTrue(plugin_logs.flush(5))

        self.assertEqual(stats["opens"], 3)
        self.assertEqual(stats["closes"], 3)
        self.assertEqual(stats["double_closes"], [])
        self.assertEqual(len(logged.records), 1)
        self.assertEqual(logged.records[0].levelno, 30)
        self.assertIsNone(logged.records[0].exc_info)
        self.assertEqual(self.texts(), ["after-write-recovery"])

    def test_rotation_replace_error_recovers_on_next_write(self):
        rotate_log = self.log_file.with_name("rotate-replace.log")
        backup_log = rotate_log.with_name("rotate-replace.log.1")
        ring = plugin_logs.PluginLogRing("rotate-replace", log_path=rotate_log, max_file_bytes=4096)
        rotate_log.parent.mkdir(parents=True, exist_ok=True)
        rotate_log.write_bytes(b"r" * 4096)
        os.chmod(rotate_log, 0o600)

        real_replace = os.replace
        fail_replace = [1]

        def flaky_replace(src, dst):
            if Path(src) == rotate_log and fail_replace[0]:
                fail_replace[0] -= 1
                raise OSError(errno.EDQUOT, "Disk quota exceeded")
            return real_replace(src, dst)

        with self.trace_ring_io(ring) as stats, \
                mock.patch.object(plugin_logs.os, "replace", flaky_replace), \
                self.assertLogs("covey.core.plugin_logs", "WARNING") as logged:
            ring.append("replace-fail")
            self.assertTrue(plugin_logs.flush(5))
            self.assertFalse(backup_log.exists())
            ring.append("replace-recovered")
            self.assertTrue(plugin_logs.flush(5))

        self.assertEqual(stats["opens"], 3)  # 1 failed rotate open + 2 opens (old + fresh) on recovery
        self.assertEqual(stats["closes"], 3)
        self.assertEqual(stats["double_closes"], [])
        self.assertEqual(len(logged.records), 1)
        self.assertEqual(logged.records[0].levelno, 30)
        self.assertIsNone(logged.records[0].exc_info)
        self.assertTrue(backup_log.is_file())
        self.assertEqual(backup_log.stat().st_size, 4096)
        lines = [line.split("] ", 1)[1] for line in rotate_log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(lines, ["replace-recovered"])

    def test_high_throughput_disable_disk_and_flush_never_resurrect_uninstalled_log(self):
        noisy_log = self.log_file.with_name("noisy-plug.log")
        ring = plugin_logs.PluginLogRing("noisy-plug", log_path=noisy_log)
        entered_open = threading.Event()
        release_open = threading.Event()
        real_open = plugin_logs.PluginLogRing._open
        blocked_once = [False]

        def slow_first_open(this):
            if this is ring and not blocked_once[0]:
                blocked_once[0] = True
                entered_open.set()
                release_open.wait(timeout=5.0)
            return real_open(this)

        with mock.patch.object(plugin_logs.PluginLogRing, "_open", slow_first_open):
            # Enqueue a burst so the writer thread enters _write()/_open() while more lines stay queued.
            for idx in range(50):
                ring.append(f"burst-{idx}")
            self.assertTrue(entered_open.wait(timeout=5.0), "writer thread should enter in-flight write")
            for idx in range(50, 120):
                ring.append(f"more-{idx}")

            # Uninstall sequence: disable_disk() while a write is in flight, then flush(plugin_id=...).
            ring.disable_disk()
            flush_done = threading.Event()
            flush_ok = [False]

            def wait_flush():
                flush_ok[0] = plugin_logs.flush(5.0, plugin_id="noisy-plug")
                flush_done.set()

            waiter = threading.Thread(target=wait_flush, daemon=True)
            waiter.start()
            # Must not claim flushed while the in-flight write is still blocked inside _open().
            time.sleep(0.05)
            self.assertFalse(flush_done.is_set(), "flush(plugin_id=...) must wait for in-flight write to finish")

            release_open.set()
            waiter.join(timeout=5.0)
            self.assertTrue(flush_done.is_set())
            self.assertTrue(flush_ok[0])

        # Delete the log file and rotated siblings as uninstall does.
        for candidate in list(noisy_log.parent.glob("noisy-plug.log*")):
            candidate.unlink(missing_ok=True)

        # Late appends after disable_disk() stay in memory only and never resurrect the disk file.
        for idx in range(20):
            ring.append(f"late-{idx}")
        self.assertTrue(plugin_logs.flush(5.0, plugin_id="noisy-plug"))
        self.assertFalse(noisy_log.exists(), "uninstalled plugin log file must never resurrect after disable_disk")
        self.assertEqual(list(noisy_log.parent.glob("noisy-plug.log*")), [])
        self.assertIn("late-19", [row["text"] for row in ring.tail(limit=5)["lines"]])

    def test_plugin_paths_use_host_local_logs_cache_tmp_and_read_disk_tail_falls_back(self):
        import shutil
        from covey.core import local_paths, plugin_store

        data_home = self.log_file.parent / "data-home"
        data_home.mkdir(parents=True, exist_ok=True)
        paths = plugin_store.PluginPaths(data_home)
        self.addCleanup(shutil.rmtree, paths.logs_dir, ignore_errors=True)
        self.addCleanup(shutil.rmtree, paths.plugin_cache_dir("demo-plug").parent, ignore_errors=True)
        self.addCleanup(shutil.rmtree, paths.market_cache_dir.parent, ignore_errors=True)
        self.assertEqual(paths.plugin_cache_dir("demo-plug"), local_paths.plugin_cache_dir(data_home, "demo-plug"))
        self.assertEqual(paths.plugin_tmp_dir("demo-plug"), local_paths.plugin_tmp_dir(data_home, "demo-plug"))
        self.assertEqual(paths.plugin_log_dir("demo-plug"), local_paths.plugin_log_dir(data_home, "demo-plug"))
        self.assertEqual(paths.logs_dir, local_paths.plugin_logs_root(data_home))
        self.assertEqual(paths.plugin_log_file("demo-plug"), local_paths.plugin_log_file(data_home, "demo-plug"))
        self.assertEqual(paths.market_cache_dir, local_paths.core_cache_dir(data_home, "market-cache"))

        legacy = paths.legacy_plugin_log_file("demo-plug")
        legacy.parent.mkdir(parents=True, exist_ok=True)
        legacy.write_text("[2026-12-21T00:00:00Z] legacy-line\n", encoding="utf-8")
        new_log = paths.plugin_log_file("demo-plug")
        if new_log.exists():
            new_log.unlink()
        self.assertEqual(
            plugin_logs.read_disk_tail(new_log, limit=10, fallback_path=legacy),
            ["[2026-12-21T00:00:00Z] legacy-line"],
        )


if __name__ == "__main__":
    unittest.main()
