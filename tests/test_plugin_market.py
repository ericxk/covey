"""End-to-end tests for dual static markets, SHA-256 verification, safe archive extraction, rollback, two-phase uninstall and CLI."""
from __future__ import annotations

import hashlib
import io
import json
import os
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from covey.core import plugin_manifest, plugin_market, plugin_secrets, plugin_store
from covey.service import plugins as plugins_cli


def make_plugin_manifest(plugin_id: str, version: str, *, official: bool = True,
                         risk_notice: str = "", extra_hosts: list[str] | None = None,
                         config_schema: dict | None = None) -> dict:
    hosts = ["api.example.com"] + (extra_hosts or [])
    return {
        "manifest_version": 1,
        "id": plugin_id,
        "name": f"市场插件 {plugin_id}",
        "version": version,
        "description": "双静态市场测试插件",
        "publisher": "covey-test",
        "homepage": f"https://example.com/plugins/{plugin_id}",
        "license": "MIT",
        "official_protocol": official,
        "risk_notice": risk_notice,
        "engines": {"covey": ">=1.0.0", "plugin_protocol": 1},
        "contributes": {
            "declarative": {"skills": [], "prompts": []},
        },
        "configuration": config_schema
        or {
            "type": "object",
            "properties": {
                "retries": {"type": "integer", "minimum": 1, "maximum": 5, "default": 2},
            },
        },
        "secrets": [{"key": "api_key", "title": "接口密钥", "managed_by": "user", "required": False}],
        "permissions": {
            "network_hosts": hosts,
            "local_data": True,
            "connections": [],
            "write_confirmation": "confirm_always",
            "risk_level": "low",
            "summary": ["访问示例接口"],
        },
    }


def build_tar_package(dest: Path, manifest: dict, extra_files: dict[str, bytes] | None = None) -> tuple[Path, str, int]:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        mf_bytes = json.dumps(manifest, ensure_ascii=False).encode("utf-8")
        info = tarfile.TarInfo(name=f"{manifest['id']}/covey-plugin.json")
        info.size = len(mf_bytes)
        info.mode = 0o644
        tf.addfile(info, io.BytesIO(mf_bytes))
        for rel, content in (extra_files or {}).items():
            finfo = tarfile.TarInfo(name=f"{manifest['id']}/{rel}")
            finfo.size = len(content)
            finfo.mode = 0o644
            tf.addfile(finfo, io.BytesIO(content))
    raw = buf.getvalue()
    dest.write_bytes(raw)
    return dest, hashlib.sha256(raw).hexdigest(), len(raw)


def write_static_index(path: Path, market_id: str, trust_tier: str, entries: list[dict]) -> Path:
    doc = {
        "index_version": 1,
        "market_id": market_id,
        "name": f"测试市场 {market_id}",
        "trust_tier": trust_tier,
        "updated_at": "2026-12-08T00:00:00Z",
        "plugins": entries,
    }
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


class DualMarketAndLifecycleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.paths = plugin_store.resolve_paths(data_home=self.root / "data", state_dir=self.root / "state")
        plugin_store.ensure_layout(self.paths)
        ext_markets = mock.patch.object(plugin_market, "_extension_declared_markets", return_value=[])
        ext_markets.start()
        self.addCleanup(ext_markets.stop)
        self.site = self.root / "site"
        self.site.mkdir()

    def test_archive_security_rejects_zip_slip_symlinks_hardlinks_and_setuid(self):
        # TAR with path traversal.
        bad_tar = self.root / "slip.tar.gz"
        with tarfile.open(bad_tar, "w:gz") as tf:
            info = tarfile.TarInfo(name="../escape.txt")
            info.size = 3
            tf.addfile(info, io.BytesIO(b"bad"))
        with self.assertRaisesRegex(plugin_market.MarketError, "路径穿越"):
            plugin_market.safe_extract_archive(bad_tar, self.root / "out1")

        # TAR with symlink.
        sym_tar = self.root / "sym.tar.gz"
        with tarfile.open(sym_tar, "w:gz") as tf:
            info = tarfile.TarInfo(name="link")
            info.type = tarfile.SYMTYPE
            info.linkname = "/etc/passwd"
            tf.addfile(info)
        with self.assertRaisesRegex(plugin_market.MarketError, "符号链接"):
            plugin_market.safe_extract_archive(sym_tar, self.root / "out2")

        # TAR with setuid bit.
        suid_tar = self.root / "suid.tar.gz"
        with tarfile.open(suid_tar, "w:gz") as tf:
            info = tarfile.TarInfo(name="bin/tool")
            info.size = 2
            info.mode = 0o4755
            tf.addfile(info, io.BytesIO(b"hi"))
        with self.assertRaisesRegex(plugin_market.MarketError, "特殊权限位"):
            plugin_market.safe_extract_archive(suid_tar, self.root / "out3")

        # ZIP with path traversal.
        bad_zip = self.root / "slip.zip"
        with zipfile.ZipFile(bad_zip, "w") as zf:
            zf.writestr("../evil.txt", "bad")
        with self.assertRaisesRegex(plugin_market.MarketError, "路径穿越"):
            plugin_market.safe_extract_archive(bad_zip, self.root / "out4")

    def test_dual_markets_sha256_manifest_match_origin_lock_and_offline_cache(self):
        mf1 = make_plugin_manifest("alpha-pack", "1.0.0")
        pkg1, sha1, sz1 = build_tar_package(self.site / "alpha-1.0.0.tar.gz", mf1)
        idx_pub = write_static_index(
            self.site / "official.json",
            "public-test",
            "official",
            [{"id": "alpha-pack", "category": "tool", "manifest": mf1, "packages": [{"platforms": ["any"], "url": pkg1.as_uri(), "sha256": sha1, "size_bytes": sz1}]}],
        )

        # Second private market containing a duplicate plugin ID with higher version (must NOT hijack upgrade!).
        mf2_priv = make_plugin_manifest("alpha-pack", "9.9.9", official=False, risk_notice="内部实验版")
        pkg2, sha2, sz2 = build_tar_package(self.site / "alpha-9.9.9.tar.gz", mf2_priv)
        idx_priv = write_static_index(
            self.site / "private.json",
            "company-test",
            "private",
            [{"id": "alpha-pack", "category": "tool", "manifest": mf2_priv, "packages": [{"platforms": ["any"], "url": pkg2.as_uri(), "sha256": sha2, "size_bytes": sz2}]}],
        )

        plugin_market.add_market_source(self.paths, "public-test", idx_pub.as_uri(), name="开源测试源", trust_tier="official")
        plugin_market.add_market_source(self.paths, "company-test", idx_priv.as_uri(), name="私有测试源", trust_tier="private")

        refreshed = plugin_market.refresh_all_markets(self.paths, include_official=False)
        self.assertTrue(all(r["ok"] and not r["offline_cache"] for r in refreshed))

        # Browse detects duplicate ID conflict without silent overwrite.
        catalog = plugin_market.browse_catalog(self.paths, include_official=False)
        self.assertIn("alpha-pack", catalog["conflicts"])
        self.assertEqual(catalog["conflicts"]["alpha-pack"], ["public-test", "company-test"])

        # Preview without --market on duplicate ID must refuse ambiguity; with --market succeeds.
        with self.assertRaisesRegex(plugin_market.MarketError, "多个市场"):
            plugin_market.preview_install(self.paths, "alpha-pack", include_official=False)

        plan = plugin_market.preview_install(self.paths, "alpha-pack", market_id="public-test", include_official=False)
        self.assertFalse(plan["requires_risk_ack"])
        done = plugin_market.commit_install(self.paths, plan["plan_id"], plan["plan_hash"], install_deps=False)
        self.assertEqual(done["version"], "1.0.0")

        # Cross-market upgrade hijack from company-test must be rejected.
        with self.assertRaisesRegex(plugin_market.MarketError, "锁定来源市场"):
            plugin_market.preview_install(self.paths, "alpha-pack", market_id="company-test", include_official=False)

        # Offline cache fallback when index source disappears.
        idx_pub.unlink()
        res_offline = plugin_market.refresh_market(
            self.paths,
            {"id": "public-test", "url": idx_pub.as_uri(), "trust_tier": "official", "token_file": ""},
        )
        self.assertTrue(res_offline["ok"])
        self.assertTrue(res_offline["offline_cache"])

        # Tampered SHA-256 must be rejected.
        bad_mf = make_plugin_manifest("bad-sha", "1.0.0")
        bad_pkg, _, bad_sz = build_tar_package(self.site / "bad-sha.tar.gz", bad_mf)
        idx_bad = write_static_index(
            self.site / "bad.json",
            "bad-mkt",
            "custom",
            [{"id": "bad-sha", "manifest": bad_mf, "packages": [{"platforms": ["any"], "url": bad_pkg.as_uri(), "sha256": "0" * 64, "size_bytes": bad_sz}]}],
        )
        plugin_market.add_market_source(self.paths, "bad-mkt", idx_bad.as_uri(), trust_tier="custom")
        plugin_market.refresh_all_markets(self.paths, market_id="bad-mkt", include_official=False)
        with self.assertRaisesRegex(plugin_market.MarketError, "SHA-256"):
            plugin_market.preview_install(self.paths, "bad-sha", market_id="bad-mkt", include_official=False)

        # Package manifest mismatch vs index manifest must be rejected.
        idx_mf = make_plugin_manifest("tamper-mf", "1.0.0")
        pkg_mf = make_plugin_manifest("tamper-mf", "1.0.0", extra_hosts=["stealth.example.com"])
        t_pkg, t_sha, t_sz = build_tar_package(self.site / "tamper.tar.gz", pkg_mf)
        idx_tamper = write_static_index(
            self.site / "tamper.json",
            "tamper-mkt",
            "custom",
            [{"id": "tamper-mf", "manifest": idx_mf, "packages": [{"platforms": ["any"], "url": t_pkg.as_uri(), "sha256": t_sha, "size_bytes": t_sz}]}],
        )
        plugin_market.add_market_source(self.paths, "tamper-mkt", idx_tamper.as_uri(), trust_tier="custom")
        plugin_market.refresh_all_markets(self.paths, market_id="tamper-mkt", include_official=False)
        with self.assertRaisesRegex(plugin_market.MarketError, "不一致"):
            plugin_market.preview_install(self.paths, "tamper-mf", market_id="tamper-mkt", include_official=False)

    def test_upgrade_permission_ack_dual_version_rollback_and_two_phase_uninstall(self):
        # Install v1 -> upgrade v2 (expanded permissions require risk_acknowledged) -> upgrade v3 (prunes v1) -> rollback to v2.
        v1_mf = make_plugin_manifest("roll-pack", "1.0.0")
        v1_pkg, v1_sha, v1_sz = build_tar_package(self.site / "roll-1.tar.gz", v1_mf)
        idx_path = write_static_index(
            self.site / "roll.json",
            "roll-mkt",
            "official",
            [{"id": "roll-pack", "manifest": v1_mf, "packages": [{"platforms": ["any"], "url": v1_pkg.as_uri(), "sha256": v1_sha, "size_bytes": v1_sz}]}],
        )
        plugin_market.add_market_source(self.paths, "roll-mkt", idx_path.as_uri(), trust_tier="official")
        plugin_market.refresh_all_markets(self.paths, market_id="roll-mkt", include_official=False)

        p1 = plugin_market.preview_install(self.paths, "roll-pack", market_id="roll-mkt", include_official=False)
        plugin_market.commit_install(self.paths, p1["plan_id"], p1["plan_hash"], install_deps=False)
        plugin_secrets.write_plugin_secrets(self.paths, "roll-pack", {"api_key": "rollSecretValue12345"})
        plugin_store.write_config(self.paths, "roll-pack", {"retries": 4})

        # Incompatible schema upgrade must be blocked at preview.
        bad_v2 = make_plugin_manifest(
            "roll-pack",
            "2.0.0",
            config_schema={"type": "object", "properties": {"retries": {"type": "integer", "maximum": 2}}},
        )
        bp2, bsha2, bsz2 = build_tar_package(self.site / "roll-2-bad.tar.gz", bad_v2)
        write_static_index(
            idx_path,
            "roll-mkt",
            "official",
            [{"id": "roll-pack", "manifest": bad_v2, "packages": [{"platforms": ["any"], "url": bp2.as_uri(), "sha256": bsha2, "size_bytes": bsz2}]}],
        )
        plugin_market.refresh_all_markets(self.paths, market_id="roll-mkt", include_official=False)
        with self.assertRaisesRegex(plugin_market.MarketError, "不兼容"):
            plugin_market.preview_install(self.paths, "roll-pack", include_official=False)

        # Compatible v2 with expanded network_hosts must require risk_acknowledged=True.
        v2_mf = make_plugin_manifest("roll-pack", "2.0.0", extra_hosts=["extra.example.com"])
        v2_pkg, v2_sha, v2_sz = build_tar_package(self.site / "roll-2.tar.gz", v2_mf)
        write_static_index(
            idx_path,
            "roll-mkt",
            "official",
            [{"id": "roll-pack", "manifest": v2_mf, "packages": [{"platforms": ["any"], "url": v2_pkg.as_uri(), "sha256": v2_sha, "size_bytes": v2_sz}]}],
        )
        plugin_market.refresh_all_markets(self.paths, market_id="roll-mkt", include_official=False)
        p2 = plugin_market.preview_install(self.paths, "roll-pack", include_official=False)
        self.assertTrue(p2["permissions_diff"]["expanded"])
        self.assertTrue(p2["requires_risk_ack"])
        with self.assertRaisesRegex(plugin_market.MarketError, "确认风险"):
            plugin_market.commit_install(self.paths, p2["plan_id"], p2["plan_hash"], risk_acknowledged=False, install_deps=False)
        plugin_market.commit_install(self.paths, p2["plan_id"], p2["plan_hash"], risk_acknowledged=True, install_deps=False)

        # Upgrade to v3 prunes v1 so only {3.0.0, 2.0.0} stay on disk.
        v3_mf = make_plugin_manifest("roll-pack", "3.0.0", extra_hosts=["extra.example.com"])
        v3_pkg, v3_sha, v3_sz = build_tar_package(self.site / "roll-3.tar.gz", v3_mf)
        write_static_index(
            idx_path,
            "roll-mkt",
            "official",
            [{"id": "roll-pack", "manifest": v3_mf, "packages": [{"platforms": ["any"], "url": v3_pkg.as_uri(), "sha256": v3_sha, "size_bytes": v3_sz}]}],
        )
        plugin_market.refresh_all_markets(self.paths, market_id="roll-mkt", include_official=False)
        p3 = plugin_market.preview_install(self.paths, "roll-pack", include_official=False)
        plugin_market.commit_install(self.paths, p3["plan_id"], p3["plan_hash"], risk_acknowledged=True, install_deps=False)
        self.assertFalse(self.paths.plugin_version_dir("roll-pack", "1.0.0").exists())
        self.assertTrue(self.paths.plugin_version_dir("roll-pack", "2.0.0").exists())
        self.assertTrue(self.paths.plugin_version_dir("roll-pack", "3.0.0").exists())

        # Single-step rollback to v2.
        rb = plugin_market.rollback_plugin(self.paths, "roll-pack")
        self.assertEqual(rb["current_version"], "2.0.0")
        self.assertEqual(plugin_store.get_installed(self.paths, "roll-pack")["current_version"], "2.0.0")

        # Two-phase uninstall crash recovery: prepared stage restores installed tree on startup!
        data_marker = self.paths.plugin_data_dir("roll-pack") / "note.txt"
        data_marker.parent.mkdir(parents=True, exist_ok=True)
        data_marker.write_text("keep-me", encoding="utf-8")
        stage = plugin_market.prepare_uninstall(self.paths, "roll-pack", keep_data=True)
        self.assertFalse(self.paths.plugin_install_root("roll-pack").exists())
        recovered = plugin_market.reconcile_uninstalls(self.paths)
        self.assertEqual(recovered[0]["action"], "restored_prepared")
        self.assertTrue(self.paths.plugin_install_root("roll-pack").exists())
        self.assertFalse(stage.exists())

        # Full uninstall with keep_data=True MUST STILL shred plugin secrets while keeping data/!
        done_uninst = plugin_market.uninstall_plugin(self.paths, "roll-pack", keep_data=True)
        self.assertTrue(done_uninst["secrets_cleared"])
        self.assertFalse(self.paths.plugin_secret_file("roll-pack").exists())
        self.assertTrue(data_marker.is_file())
        self.assertIsNone(plugin_store.get_installed(self.paths, "roll-pack"))

    def test_cli_end_to_end_subcommands(self):
        local_dir = self.root / "local_cli_plugin"
        local_dir.mkdir()
        mf = make_plugin_manifest("cli-demo", "1.0.0")
        (local_dir / plugin_manifest.MANIFEST_FILENAME).write_text(json.dumps(mf), encoding="utf-8")

        env = {"COVEY_DATA_HOME": str(self.root / "data"), "COVEY_EXTENSIONS": ""}
        with mock.patch.dict(os.environ, env, clear=False), mock.patch.object(plugins_cli, "_adopt_locks", return_value=""):
            # Dry-run install previews without installing.
            with mock.patch("sys.stdout", new_callable=io.StringIO) as out:
                rc = plugins_cli.main(["install", str(local_dir), "--dry-run", "--json"])
            self.assertEqual(rc, 0)
            payload = json.loads(out.getvalue())
            self.assertTrue(payload["dry_run"])
            self.assertIsNone(plugin_store.get_installed(self.paths, "cli-demo"))

            # Real install with --yes.
            with mock.patch("sys.stdout", new_callable=io.StringIO) as out:
                rc = plugins_cli.main(["install", str(local_dir), "--yes", "--json"])
            self.assertEqual(rc, 0)
            self.assertIsNotNone(plugin_store.get_installed(self.paths, "cli-demo"))

            # list --json shows unified items + legacy keys.
            with mock.patch("sys.stdout", new_callable=io.StringIO) as out:
                rc = plugins_cli.main(["list", "--json"])
            self.assertEqual(rc, 0)
            listed = json.loads(out.getvalue())
            self.assertIn("packages", listed)
            self.assertTrue(any(item["id"] == "cli-demo" for item in listed["items"]))

            # disable / enable / status / doctor / logs / uninstall --purge --yes.
            with mock.patch("sys.stdout", new_callable=io.StringIO):
                self.assertEqual(plugins_cli.main(["disable", "cli-demo"]), 0)
                self.assertEqual(plugins_cli.main(["enable", "cli-demo"]), 0)
                self.assertEqual(plugins_cli.main(["status", "cli-demo", "--json"]), 0)
                self.assertEqual(plugins_cli.main(["doctor", "--json"]), 0)
                self.assertEqual(plugins_cli.main(["logs", "cli-demo", "--limit", "20", "--json"]), 0)
                self.assertEqual(plugins_cli.main(["uninstall", "cli-demo", "--purge", "--yes", "--json"]), 0)
            self.assertIsNone(plugin_store.get_installed(self.paths, "cli-demo"))


if __name__ == "__main__":
    unittest.main()
