"""End-to-end tests for dual static markets, SHA-256 verification, safe archive extraction, rollback, two-phase uninstall and CLI."""
from __future__ import annotations

import copy
import hashlib
import io
import json
import os
import subprocess
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from support import local_dirs

from covey.core import plugin_manifest, plugin_market, plugin_secrets, plugin_store
from covey.service import plugin_dev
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
        "engines": {"covey": ">=0.3.0", "plugin_protocol": 1},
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


def make_runtime_manifest(plugin_id: str, version: str, activation: str, **runtime_extra: str) -> dict:
    """A plugin with its own process (a ``python_venv`` connector) instead of a declarative-only package."""
    manifest = make_plugin_manifest(plugin_id, version)
    manifest["runtime"] = {"kind": "python_venv", "entry": ["python", "-I", "main.py"], "activation": activation,
                           **runtime_extra}
    manifest["contributes"]["connector"] = {"id": f"{plugin_id}-conn", "capabilities": ["status"],
                                            "connection_provider": "demo_proto"}
    return manifest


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


def write_static_index(
    path: Path,
    market_id: str,
    trust_tier: str,
    entries: list[dict],
    updated_at: str = "2026-12-08T00:00:00Z",
) -> Path:
    doc = {
        "index_version": 1,
        "market_id": market_id,
        "name": f"测试市场 {market_id}",
        "trust_tier": trust_tier,
        "updated_at": updated_at,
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
        self._real_ext_markets = plugin_market._extension_declared_markets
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

    def _local_package(self, manifest: dict) -> Path:
        pkg_dir = Path(tempfile.mkdtemp(prefix="local-", dir=self.root))
        (pkg_dir / plugin_manifest.MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")
        return pkg_dir

    def _install_local(self, manifest: dict) -> tuple[dict, dict]:
        plan = plugin_market.preview_install(self.paths, str(self._local_package(manifest)))
        done = plugin_market.commit_install(
            self.paths, plan["plan_id"], plan["plan_hash"], risk_acknowledged=True, install_deps=False
        )
        return plan, done

    def test_half_built_venv_is_removed_and_a_leftover_one_rebuilt(self):
        pkg_dir = self._local_package(make_runtime_manifest("venv-pack", "1.0.0", "on_call",
                                                            requirements="requirements.txt"))
        (pkg_dir / "main.py").write_text("print('hi')\n", encoding="utf-8")
        req = b"example-dep==1.0\n"
        (pkg_dir / "requirements.txt").write_bytes(req)
        manifest = plugin_manifest.load_manifest(pkg_dir)
        install_root = self.root / "venv-root"
        venv_name = f"venv-{hashlib.sha256(req).hexdigest()[:12]}"
        calls: list[list[str]] = []

        def fake_run(argv, **_kwargs):
            calls.append(list(argv))
            if argv[1:3] == ["-m", "venv"]:
                (Path(argv[3]) / "bin").mkdir(parents=True)
                (Path(argv[3]) / "bin" / "python").write_text("", encoding="utf-8")
                return subprocess.CompletedProcess(argv, 0, "", "")
            if pip_times_out:
                raise subprocess.TimeoutExpired(argv, plugin_market.VENV_INSTALL_TIMEOUT)
            return subprocess.CompletedProcess(argv, 0, "", "")

        # 1) pip runs past its budget: a clear error, and the half-built venv (bin/python, no packages) is gone.
        pip_times_out = True
        with mock.patch.object(plugin_market.shutil, "which", return_value=None), \
                mock.patch.object(plugin_market.subprocess, "run", side_effect=fake_run):
            with self.assertRaisesRegex(plugin_market.MarketError, "没有跑完"):
                plugin_market._prepare_runtime(install_root, pkg_dir, manifest)
        self.assertFalse((install_root / venv_name).exists())

        # 2) A leftover from before (killed mid-build) has bin/python but no ready marker: rebuilt, not reused.
        (install_root / venv_name / "bin").mkdir(parents=True)
        (install_root / venv_name / "bin" / "python").write_text("", encoding="utf-8")
        pip_times_out = False
        calls.clear()
        with mock.patch.object(plugin_market.shutil, "which", return_value=None), \
                mock.patch.object(plugin_market.subprocess, "run", side_effect=fake_run):
            self.assertEqual(plugin_market._prepare_runtime(install_root, pkg_dir, manifest), venv_name)
            self.assertEqual([argv[1:3] for argv in calls], [["-m", "venv"], ["install", "-r"]])
            self.assertTrue((install_root / venv_name / plugin_market.VENV_READY_MARKER).is_file())

            # 3) A finished venv is reused as before.
            calls.clear()
            self.assertEqual(plugin_market._prepare_runtime(install_root, pkg_dir, manifest), venv_name)
            self.assertEqual(calls, [])

    def test_rollback_restores_how_the_previous_version_runs(self):
        self._install_local(make_plugin_manifest("shape-pack", "1.0.0"))
        v2_dir = self._local_package(make_runtime_manifest("shape-pack", "2.0.0", "on_startup"))
        (v2_dir / "main.py").write_text("print('v2')\n", encoding="utf-8")
        plan = plugin_market.preview_install(self.paths, str(v2_dir))
        plugin_market.commit_install(self.paths, plan["plan_id"], plan["plan_hash"], risk_acknowledged=True,
                                     install_deps=False)
        upgraded = plugin_store.get_installed(self.paths, "shape-pack")
        self.assertEqual((upgraded["runtime_kind"], upgraded["activation"]), ("python_venv", "on_startup"))

        plugin_market.rollback_plugin(self.paths, "shape-pack")
        restored = plugin_store.get_installed(self.paths, "shape-pack")
        self.assertEqual(restored["current_version"], "1.0.0")
        self.assertEqual((restored["runtime_kind"], restored["activation"]), ("declarative", "declarative"))

    def test_uninstall_crash_after_commit_finishes_on_restart_instead_of_restoring_code(self):
        self._install_local(make_plugin_manifest("crash-pack", "1.0.0"))
        plugin_secrets.write_plugin_secrets(self.paths, "crash-pack", {"api_key": "crashSecretValue12345"})
        stage = plugin_market.prepare_uninstall(self.paths, "crash-pack")
        # Bridge dies in the middle of the deletes.
        with mock.patch.object(plugin_market.plugin_secrets, "shred_plugin_secrets", side_effect=OSError("disk gone")):
            with self.assertRaises(OSError):
                plugin_market.commit_uninstall(self.paths, stage)

        actions = plugin_market.reconcile_uninstalls(self.paths)
        self.assertEqual(actions, [{"plugin_id": "crash-pack", "action": "completed_cleanup"}])
        self.assertIsNone(plugin_store.get_installed(self.paths, "crash-pack"))
        self.assertFalse(self.paths.plugin_install_root("crash-pack").exists())
        self.assertFalse(self.paths.plugin_secret_file("crash-pack").exists())
        self.assertFalse(stage.exists())

    def test_upgrade_diff_counts_a_new_gateway_adapter_or_turn_relay(self):
        scaffold = Path(plugin_dev.scaffold_plugin("gw-pack", template="model-gateway", target_parent=self.root)["path"])
        raw = json.loads((scaffold / plugin_manifest.MANIFEST_FILENAME).read_text(encoding="utf-8"))
        v1 = copy.deepcopy(raw)
        for gw in v1["contributes"]["model_gateways"]:
            gw.pop("adapter", None)
        old = plugin_manifest.parse_manifest_dict(v1)
        with_adapter = plugin_manifest.parse_manifest_dict(raw)
        with_relay = copy.deepcopy(v1)
        with_relay["contributes"]["model_gateways"].append({
            "id": "relay", "mode": "turn_relay", "harnesses": ["claude"], "auth_mode": "passthrough",
            "base_url": "http://127.0.0.1:18080", "activate_when": {"config_files": ["${plugin_config}"]},
        })

        self.assertFalse(plugin_market.diff_manifest_commands(old, old)["changed"])
        adapter_diff = plugin_market.diff_manifest_commands(old, with_adapter)
        self.assertTrue(adapter_diff["changed"])
        self.assertTrue(adapter_diff["model_gateways_changed"])
        self.assertEqual([c["scope"] for c in adapter_diff["changes"]], ["model_gateways"])
        relay_diff = plugin_market.diff_manifest_commands(old, plugin_manifest.parse_manifest_dict(with_relay))
        self.assertEqual([(c["scope"], c["id"]) for c in relay_diff["changes"]], [("model_gateways", "relay")])

    def test_cli_rollback_skips_the_version_it_rolled_back_from(self):
        self._install_local(make_plugin_manifest("cli-rb", "1.0.0"))
        self._install_local(make_plugin_manifest("cli-rb", "2.0.0"))
        env = {"COVEY_DATA_HOME": str(self.root / "data"), "COVEY_EXTENSIONS": ""}
        with mock.patch.dict(os.environ, env, clear=False), mock.patch.object(plugins_cli, "_adopt_locks", return_value=""), \
                mock.patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(plugins_cli.main(["rollback", "cli-rb", "--json"]), 0)
        record = plugin_store.get_installed(self.paths, "cli-rb")
        self.assertEqual(record["current_version"], "1.0.0")
        self.assertEqual(record["skipped_versions"], ["2.0.0"])

    def test_upgrade_prunes_obsolete_config_and_rollback_restores_it(self):
        v1_schema = {
            "type": "object",
            "properties": {
                "retries": {"type": "integer", "default": 2},
                "channel": {
                    "type": "object",
                    "properties": {"mode": {"type": "string", "enum": ["full", "lite"]}, "port": {"type": "integer"}},
                },
                "inbox": {"type": "object", "properties": {"limit": {"type": "integer"}, "folder": {"type": "string"}}},
                "safety": {"type": "object", "properties": {"strict": {"type": "boolean"}}},
                "legacy_flag": {"type": "boolean"},
            },
        }
        v2_schema = {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "retries": {"type": "integer", "default": 2},
                "channel": {"type": "object", "properties": {"port": {"type": "integer"}}},
                "safety": {"type": "object", "properties": {"level": {"type": "string"}}},
            },
        }
        self._install_local(make_plugin_manifest("prune-pack", "1.0.0", config_schema=v1_schema))
        saved = {
            "retries": 4,
            "channel": {"mode": "full", "port": 8080},
            "inbox": {"limit": 20, "folder": "all"},
            "safety": {"strict": True},
            "legacy_flag": True,
        }
        plugin_store.write_config(self.paths, "prune-pack", saved)

        # A still-declared key with the wrong type keeps blocking, and only that key is named.
        bad_schema = json.loads(json.dumps(v2_schema))
        bad_schema["properties"]["retries"] = {"type": "string"}
        bad_dir = self._local_package(make_plugin_manifest("prune-pack", "2.0.0", config_schema=bad_schema))
        with self.assertRaisesRegex(plugin_market.MarketError, "不兼容") as blocked:
            plugin_market.preview_install(self.paths, str(bad_dir))
        self.assertIn("retries: 需要字符串", str(blocked.exception))
        self.assertNotIn("未声明", str(blocked.exception))
        self.assertEqual(plugin_store.read_config(self.paths, "prune-pack"), saved)

        # Keys v2 no longer declares do not block: the plan names them and the upgrade drops them.
        plan, done = self._install_local(make_plugin_manifest("prune-pack", "2.0.0", config_schema=v2_schema))
        expected_paths = ["channel.mode", "inbox", "safety.strict", "legacy_flag"]
        self.assertEqual(plan["config_conflicts"], [])
        self.assertEqual(plan["config_pruned"], expected_paths)
        self.assertIn("新版不再使用 4 个旧配置项", plan["warnings"][0])
        self.assertIn("回滚到 v1.0.0 时原样恢复", plan["warnings"][0])
        self.assertIn("旧配置项（4 个", plugins_cli._format_preview(plan))
        self.assertEqual(done["config_pruned"], expected_paths)
        self.assertEqual(plugin_store.read_config(self.paths, "prune-pack"), {"retries": 4, "channel": {"port": 8080}})
        record = plugin_store.get_installed(self.paths, "prune-pack")
        self.assertEqual(
            record["pruned_config"],
            [
                {"path": ["channel", "mode"], "value": "full"},
                {"path": ["inbox"], "value": {"limit": 20, "folder": "all"}},
                {"path": ["safety", "strict"], "value": True},
                {"path": ["legacy_flag"], "value": True},
            ],
        )

        # Reinstalling the same version keeps the backup that belongs to the previous version.
        _, again = self._install_local(make_plugin_manifest("prune-pack", "2.0.0", config_schema=v2_schema))
        self.assertEqual(again["config_pruned"], [])
        self.assertEqual(len(plugin_store.get_installed(self.paths, "prune-pack")["pruned_config"]), 4)

        # Settings changed under v2 survive the rollback; the pruned keys come back with their old values.
        plugin_store.write_config(self.paths, "prune-pack", {"retries": 5, "channel": {"port": 9090}})
        rb = plugin_market.rollback_plugin(self.paths, "prune-pack")
        self.assertEqual(rb["current_version"], "1.0.0")
        self.assertEqual(rb["config_restored"], expected_paths)
        self.assertEqual(
            plugin_store.read_config(self.paths, "prune-pack"),
            {**saved, "retries": 5, "channel": {"mode": "full", "port": 9090}},
        )
        self.assertEqual(plugin_store.get_installed(self.paths, "prune-pack")["pruned_config"], [])

    def test_upgrade_without_obsolete_config_leaves_config_alone(self):
        v1_schema = {"type": "object", "properties": {"retries": {"type": "integer"}, "mode": {"type": "string"}}}
        v2_schema = {
            "type": "object",
            "properties": {"retries": {"type": "integer"}, "mode": {"type": "string"}, "extra": {"type": "boolean"}},
        }
        self._install_local(make_plugin_manifest("keep-pack", "1.0.0", config_schema=v1_schema))
        plugin_store.write_config(self.paths, "keep-pack", {"retries": 3, "mode": "lite"})
        cfg_file = self.paths.plugin_config_file("keep-pack")
        before = cfg_file.read_bytes()

        plan, done = self._install_local(make_plugin_manifest("keep-pack", "2.0.0", config_schema=v2_schema))
        self.assertEqual(plan["config_pruned"], [])
        self.assertFalse(any("旧配置项" in w for w in plan["warnings"]))
        self.assertNotIn("旧配置项", plugins_cli._format_preview(plan))
        self.assertEqual(done["config_pruned"], [])
        self.assertEqual(cfg_file.read_bytes(), before)
        self.assertEqual(plugin_store.get_installed(self.paths, "keep-pack")["pruned_config"], [])

        rb = plugin_market.rollback_plugin(self.paths, "keep-pack")
        self.assertEqual(rb["config_restored"], [])
        self.assertEqual(cfg_file.read_bytes(), before)

    def test_upgrade_without_configuration_schema_preserves_self_managed_config(self):
        def schemaless(version: str) -> dict:
            mf = make_runtime_manifest("self-cfg-pack", version, "on_call")
            mf.pop("configuration", None)
            mf["contributes"]["settings_pages"] = [
                {"id": "self_page", "title": "自管设置", "icon": "compass", "description": "自管配置文件"}
            ]
            return mf

        self._install_local(schemaless("1.0.0"))
        self_managed = {
            "default_device": "dev-a",
            "devices": {
                "dev-a": {"mode": "silent", "port": 2222, "allowed_apps": ["com.example.editor"]},
            },
        }
        plugin_store.write_config(self.paths, "self-cfg-pack", self_managed)
        cfg_file = self.paths.plugin_config_file("self-cfg-pack")
        before = cfg_file.read_bytes()

        # Cross-version upgrade between schema-less versions leaves self-managed config untouched.
        plan, done = self._install_local(schemaless("1.1.0"))
        self.assertEqual(plan["config_conflicts"], [])
        self.assertEqual(plan["config_pruned"], [])
        self.assertFalse(any("旧配置项" in w for w in plan["warnings"]))
        self.assertNotIn("旧配置项", plugins_cli._format_preview(plan))
        self.assertEqual(done["config_pruned"], [])
        self.assertEqual(plugin_store.read_config(self.paths, "self-cfg-pack"), self_managed)
        self.assertEqual(cfg_file.read_bytes(), before)
        self.assertEqual(plugin_store.get_installed(self.paths, "self-cfg-pack")["pruned_config"], [])

        # Same-version reinstall also keeps the self-managed config intact.
        re_plan, re_done = self._install_local(schemaless("1.1.0"))
        self.assertEqual(re_plan["config_pruned"], [])
        self.assertEqual(re_done["config_pruned"], [])
        self.assertEqual(cfg_file.read_bytes(), before)

        # Corrupted or missing old manifest with a schema-less new version still preserves self-managed config.
        v11_manifest = self.paths.plugin_version_dir("self-cfg-pack", "1.1.0") / plugin_manifest.MANIFEST_FILENAME
        v11_manifest.write_text("{broken json", encoding="utf-8")
        corrupt_plan, corrupt_done = self._install_local(schemaless("1.2.0"))
        self.assertEqual(corrupt_plan["config_pruned"], [])
        self.assertEqual(corrupt_done["config_pruned"], [])
        self.assertEqual(cfg_file.read_bytes(), before)
        self.assertEqual(plugin_store.get_installed(self.paths, "self-cfg-pack")["pruned_config"], [])

        v12_manifest = self.paths.plugin_version_dir("self-cfg-pack", "1.2.0") / plugin_manifest.MANIFEST_FILENAME
        v12_manifest.unlink()
        missing_plan, missing_done = self._install_local(schemaless("1.3.0"))
        self.assertEqual(missing_plan["config_pruned"], [])
        self.assertEqual(missing_done["config_pruned"], [])
        self.assertEqual(cfg_file.read_bytes(), before)

    def test_upgrade_dropping_entire_configuration_schema_prunes_and_restores_on_rollback(self):
        v1_schema = {
            "type": "object",
            "properties": {
                "retries": {"type": "integer", "default": 2},
                "channel": {"type": "object", "properties": {"port": {"type": "integer"}}},
            },
        }
        self._install_local(make_plugin_manifest("drop-schema", "1.0.0", config_schema=v1_schema))
        saved = {"retries": 4, "channel": {"port": 8080}}
        plugin_store.write_config(self.paths, "drop-schema", saved)

        v2_mf = make_plugin_manifest("drop-schema", "2.0.0")
        v2_mf.pop("configuration", None)
        plan, done = self._install_local(v2_mf)
        self.assertEqual(plan["config_conflicts"], [])
        self.assertEqual(plan["config_pruned"], ["retries", "channel"])
        self.assertIn("新版不再使用 2 个旧配置项", plan["warnings"][0])
        self.assertIn("回滚到 v1.0.0 时原样恢复", plan["warnings"][0])
        self.assertEqual(done["config_pruned"], ["retries", "channel"])
        self.assertEqual(plugin_store.read_config(self.paths, "drop-schema"), {})
        self.assertEqual(
            plugin_store.get_installed(self.paths, "drop-schema")["pruned_config"],
            [
                {"path": ["retries"], "value": 4},
                {"path": ["channel"], "value": {"port": 8080}},
            ],
        )

        # Once on schema-less v2, self-managed config survives a same-version reinstall while v1's backup stays.
        plugin_store.write_config(self.paths, "drop-schema", {"custom": {"enabled": True}})
        re_plan, re_done = self._install_local(v2_mf)
        self.assertEqual(re_plan["config_pruned"], [])
        self.assertEqual(re_done["config_pruned"], [])
        self.assertEqual(plugin_store.read_config(self.paths, "drop-schema"), {"custom": {"enabled": True}})
        self.assertEqual(len(plugin_store.get_installed(self.paths, "drop-schema")["pruned_config"]), 2)

        # One-step rollback to v1 restores all pruned schema keys.
        rb = plugin_market.rollback_plugin(self.paths, "drop-schema")
        self.assertEqual(rb["current_version"], "1.0.0")
        self.assertEqual(rb["config_restored"], ["retries", "channel"])
        restored_cfg = plugin_store.read_config(self.paths, "drop-schema")
        self.assertEqual(restored_cfg["retries"], 4)
        self.assertEqual(restored_cfg["channel"], {"port": 8080})
        self.assertEqual(plugin_store.get_installed(self.paths, "drop-schema")["pruned_config"], [])

        # Same-version reinstall that removes configuration still sees the old v1 manifest before replacing it.
        plugin_store.write_config(self.paths, "drop-schema", saved)
        v1_no_schema = make_plugin_manifest("drop-schema", "1.0.0")
        v1_no_schema.pop("configuration", None)
        same_plan, same_done = self._install_local(v1_no_schema)
        self.assertEqual(same_plan["config_pruned"], ["retries", "channel"])
        self.assertEqual(same_done["config_pruned"], ["retries", "channel"])
        self.assertEqual(plugin_store.read_config(self.paths, "drop-schema"), {})

    def test_upgrade_dropping_configuration_with_settings_pages_preserves_config(self):
        v1_schema = {
            "type": "object",
            "properties": {
                "engine": {"type": "string", "default": "auto"},
                "hosts": {"type": "array", "items": {"type": "string"}},
            },
        }
        v1_mf = make_runtime_manifest("drop-to-page", "1.0.0", "on_call")
        v1_mf["configuration"] = v1_schema
        v1_mf["contributes"]["settings_pages"] = [
            {"id": "panel", "title": "设备管理", "icon": "compass", "description": "管理接入设备"}
        ]
        self._install_local(v1_mf)
        saved = {"engine": "auto", "hosts": ["dev-a.example.invalid"], "extra": {"migrated": False}}
        plugin_store.write_config(self.paths, "drop-to-page", saved)
        cfg_file = self.paths.plugin_config_file("drop-to-page")
        before = cfg_file.read_bytes()

        # Dropping configuration while keeping settings_pages must not clear existing user config.
        v2_mf = make_runtime_manifest("drop-to-page", "2.0.0", "on_call")
        v2_mf.pop("configuration", None)
        v2_mf["contributes"]["settings_pages"] = [
            {"id": "panel", "title": "设备管理", "icon": "compass", "description": "管理接入设备"}
        ]
        plan, done = self._install_local(v2_mf)
        self.assertEqual(plan["config_conflicts"], [])
        self.assertEqual(plan["config_pruned"], [])
        self.assertFalse(any("旧配置项" in w for w in plan["warnings"]))
        self.assertEqual(done["config_pruned"], [])
        self.assertEqual(plugin_store.read_config(self.paths, "drop-to-page"), saved)
        self.assertEqual(cfg_file.read_bytes(), before)
        self.assertEqual(plugin_store.get_installed(self.paths, "drop-to-page")["pruned_config"], [])

        # Same-version reinstall also keeps the file untouched.
        re_plan, re_done = self._install_local(v2_mf)
        self.assertEqual(re_plan["config_pruned"], [])
        self.assertEqual(re_done["config_pruned"], [])
        self.assertEqual(cfg_file.read_bytes(), before)

    def test_upgrade_adding_configuration_schema_validates_and_prunes_old_keys(self):
        v1_mf = make_plugin_manifest("add-schema", "1.0.0")
        v1_mf.pop("configuration", None)
        self._install_local(v1_mf)
        plugin_store.write_config(self.paths, "add-schema", {"retries": "three", "legacy_blob": {"k": 1}})

        v2_schema = {"type": "object", "properties": {"retries": {"type": "integer", "minimum": 1, "maximum": 5}}}
        v2_dir = self._local_package(make_plugin_manifest("add-schema", "2.0.0", config_schema=v2_schema))
        with self.assertRaisesRegex(plugin_market.MarketError, "不兼容") as blocked:
            plugin_market.preview_install(self.paths, str(v2_dir))
        self.assertIn("retries: 需要整数", str(blocked.exception))

        plugin_store.write_config(self.paths, "add-schema", {"retries": 3, "legacy_blob": {"k": 1}})
        plan = plugin_market.preview_install(self.paths, str(v2_dir))
        self.assertEqual(plan["config_conflicts"], [])
        self.assertEqual(plan["config_pruned"], ["legacy_blob"])

        # Config mutated to an incompatible type between preview and commit is blocked before replacing files.
        plugin_store.write_config(self.paths, "add-schema", {"retries": "bad", "legacy_blob": {"k": 1}})
        with self.assertRaisesRegex(plugin_market.MarketError, "不兼容"):
            plugin_market.commit_install(
                self.paths, plan["plan_id"], plan["plan_hash"], risk_acknowledged=True, install_deps=False
            )
        self.assertEqual(plugin_store.get_installed(self.paths, "add-schema")["current_version"], "1.0.0")

        plugin_store.write_config(self.paths, "add-schema", {"retries": 3, "legacy_blob": {"k": 1}})
        done = plugin_market.commit_install(
            self.paths, plan["plan_id"], plan["plan_hash"], risk_acknowledged=True, install_deps=False
        )
        self.assertEqual(done["config_pruned"], ["legacy_blob"])
        self.assertEqual(plugin_store.read_config(self.paths, "add-schema"), {"retries": 3})

        rb = plugin_market.rollback_plugin(self.paths, "add-schema")
        self.assertEqual(rb["config_restored"], ["legacy_blob"])
        self.assertEqual(plugin_store.read_config(self.paths, "add-schema"), {"retries": 3, "legacy_blob": {"k": 1}})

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

    def test_relative_package_url_resolution_traversal_and_downgrade_guards(self):
        https_idx = "https://raw.githubusercontent.com/ericxk/covey/main/plugins/market/covey-plugins.json"
        self.assertEqual(
            plugin_market.resolve_package_url("packages/demo-1.0.0.tar.gz", https_idx),
            "https://raw.githubusercontent.com/ericxk/covey/main/plugins/market/packages/demo-1.0.0.tar.gz",
        )
        self.assertEqual(
            plugin_market.resolve_package_url("./packages/demo-1.0.0.tar.gz", https_idx),
            "https://raw.githubusercontent.com/ericxk/covey/main/plugins/market/packages/demo-1.0.0.tar.gz",
        )
        # Absolute https:// (e.g. CDN / Releases) remains allowed for https indexes.
        abs_https = "https://github.com/ericxk/covey/releases/download/v1.0.0/demo-1.0.0.tar.gz"
        self.assertEqual(plugin_market.resolve_package_url(abs_https, https_idx), abs_https)

        # Path traversal & malformed relative URLs must be rejected.
        for bad_rel in (
            "../escape.tar.gz",
            "packages/../../escape.tar.gz",
            "packages/%2e%2e/%2e%2e/escape.tar.gz",
            "packages/%252e%252e/escape.tar.gz",
            "/etc/passwd",
            "//evil.example.com/demo.tar.gz",
            "packages\\demo.tar.gz",
            "packages/demo.tar.gz?x=1",
            ".",
            "packages/",
        ):
            with self.subTest(bad_rel=bad_rel), self.assertRaises(plugin_market.MarketError):
                plugin_market.resolve_package_url(bad_rel, https_idx)

        # Protocol downgrade guards.
        for bad_abs in (
            "http://raw.githubusercontent.com/ericxk/covey/main/plugins/market/packages/demo.tar.gz",
            "file:///etc/passwd",
            "bundled://core/plugins/market/packages/demo.tar.gz",
        ):
            with self.subTest(bad_abs=bad_abs), self.assertRaises(plugin_market.MarketError):
                plugin_market.resolve_package_url(bad_abs, https_idx)

        bundled_idx = "bundled://core/plugins/market/covey-plugins.json"
        self.assertEqual(
            plugin_market.resolve_package_url("packages/demo-1.0.0.tar.gz", bundled_idx),
            "bundled://core/plugins/market/packages/demo-1.0.0.tar.gz",
        )
        with self.assertRaises(plugin_market.MarketError):
            plugin_market.resolve_package_url("file:///tmp/demo.tar.gz", bundled_idx)
        with self.assertRaises(plugin_market.MarketError):
            plugin_market.resolve_package_url("bundled://ext/other_ext/demo.tar.gz", bundled_idx)

        # End-to-end file:// index with relative package path.
        pkg_dir = self.site / "packages"
        pkg_dir.mkdir(parents=True, exist_ok=True)
        mf = make_plugin_manifest("rel-pack", "1.0.0")
        _, sha, sz = build_tar_package(pkg_dir / "rel-pack-1.0.0.tar.gz", mf)
        idx = write_static_index(
            self.site / "rel-index.json",
            "rel-mkt",
            "official",
            [{
                "id": "rel-pack",
                "category": "tool",
                "manifest": mf,
                "packages": [{"platforms": ["any"], "url": "packages/rel-pack-1.0.0.tar.gz", "sha256": sha, "size_bytes": sz}],
            }],
        )
        plugin_market.add_market_source(self.paths, "rel-mkt", idx.as_uri(), trust_tier="official")
        refreshed = plugin_market.refresh_all_markets(self.paths, market_id="rel-mkt", include_official=False)
        self.assertTrue(refreshed[0]["ok"], refreshed)
        plan = plugin_market.preview_install(self.paths, "rel-pack", market_id="rel-mkt", include_official=False)
        done = plugin_market.commit_install(self.paths, plan["plan_id"], plan["plan_hash"], install_deps=False)
        self.assertEqual(done["plugin_id"], "rel-pack")
        self.assertEqual(done["version"], "1.0.0")

    def test_bundled_core_and_ext_full_pipeline_and_security_guards(self):
        fake_release = self.root / "fake-release"
        core_mkt_dir = fake_release / "plugins" / "market"
        core_pkg_dir = core_mkt_dir / "packages"
        core_pkg_dir.mkdir(parents=True)

        core_mf = make_plugin_manifest("core-bundled", "1.0.0")
        _, core_sha, core_sz = build_tar_package(core_pkg_dir / "core-bundled-1.0.0.tar.gz", core_mf)
        write_static_index(
            core_mkt_dir / "covey-plugins.json",
            "core-b-mkt",
            "official",
            [{
                "id": "core-bundled",
                "category": "tool",
                "manifest": core_mf,
                "packages": [{
                    "platforms": ["any"],
                    "url": "packages/core-bundled-1.0.0.tar.gz",
                    "sha256": core_sha,
                    "size_bytes": core_sz,
                }],
            }],
        )

        # Outside secret file + symlinks inside release root must be rejected.
        outside_file = self.root / "outside-secret.txt"
        outside_file.write_text("top-secret", encoding="utf-8")
        sym_file = core_mkt_dir / "link.json"
        os.symlink(outside_file, sym_file)
        sym_dir = core_mkt_dir / "symdir"
        os.symlink(self.root, sym_dir)

        # Enabled extension vs disabled extension.
        ext_search = self.root / "ext-search"
        ext_dir = ext_search / "demo_ext" / "market"
        ext_pkg_dir = ext_dir / "packages"
        ext_pkg_dir.mkdir(parents=True)
        ext_mf = make_plugin_manifest("ext-bundled", "1.2.0")
        _, ext_sha, ext_sz = build_tar_package(ext_pkg_dir / "ext-bundled-1.2.0.tar.gz", ext_mf)
        write_static_index(
            ext_dir / "covey-plugins.json",
            "ext-b-mkt",
            "private",
            [{
                "id": "ext-bundled",
                "category": "connector",
                "manifest": ext_mf,
                "packages": [{
                    "platforms": ["any"],
                    "url": "packages/ext-bundled-1.2.0.tar.gz",
                    "sha256": ext_sha,
                    "size_bytes": ext_sz,
                }],
            }],
        )
        os.symlink(outside_file, ext_dir / "ext-link.json")
        disabled_dir = ext_search / "disabled_ext" / "market"
        disabled_dir.mkdir(parents=True)
        (disabled_dir / "covey-plugins.json").write_text("{}", encoding="utf-8")

        env = {"COVEY_EXTENSIONS": "demo_ext", "COVEY_EXTENSION_PATH": str(ext_search)}
        with mock.patch.object(plugin_market.core_paths, "tool_root", return_value=fake_release), \
                mock.patch.dict(os.environ, env, clear=False):
            # bundled://core full refresh -> preview -> commit pipeline.
            core_url = "bundled://core/plugins/market/covey-plugins.json"
            plugin_market.add_market_source(self.paths, "core-b-mkt", core_url, trust_tier="official")
            res_core = plugin_market.refresh_all_markets(self.paths, market_id="core-b-mkt", include_official=False)
            self.assertTrue(res_core[0]["ok"], res_core)
            plan_core = plugin_market.preview_install(self.paths, "core-bundled", market_id="core-b-mkt", include_official=False)
            self.assertEqual(plan_core["sha256"], core_sha)
            done_core = plugin_market.commit_install(self.paths, plan_core["plan_id"], plan_core["plan_hash"], install_deps=False)
            self.assertEqual(done_core["version"], "1.0.0")

            # bundled://core must still enforce SHA-256 and 10-field manifest verification.
            bad_sha_mf = make_plugin_manifest("core-bad-sha", "1.0.0")
            _, _, bad_sha_sz = build_tar_package(core_pkg_dir / "core-bad-sha-1.0.0.tar.gz", bad_sha_mf)
            tamper_idx_mf = make_plugin_manifest("core-bad-mf", "1.0.0")
            tamper_pkg_mf = make_plugin_manifest("core-bad-mf", "1.0.0", extra_hosts=["hidden.example.com"])
            _, tamper_sha, tamper_sz = build_tar_package(core_pkg_dir / "core-bad-mf-1.0.0.tar.gz", tamper_pkg_mf)
            write_static_index(
                core_mkt_dir / "tampered-sha.json",
                "bad-core-mkt",
                "official",
                [
                    {
                        "id": "core-bad-sha",
                        "manifest": bad_sha_mf,
                        "packages": [{
                            "platforms": ["any"],
                            "url": "packages/core-bad-sha-1.0.0.tar.gz",
                            "sha256": "f" * 64,
                            "size_bytes": bad_sha_sz,
                        }],
                    },
                    {
                        "id": "core-bad-mf",
                        "manifest": tamper_idx_mf,
                        "packages": [{
                            "platforms": ["any"],
                            "url": "packages/core-bad-mf-1.0.0.tar.gz",
                            "sha256": tamper_sha,
                            "size_bytes": tamper_sz,
                        }],
                    },
                ],
            )
            plugin_market.add_market_source(
                self.paths, "bad-core-mkt", "bundled://core/plugins/market/tampered-sha.json", trust_tier="official"
            )
            plugin_market.refresh_all_markets(self.paths, market_id="bad-core-mkt", include_official=False)
            with self.assertRaisesRegex(plugin_market.MarketError, "SHA-256"):
                plugin_market.preview_install(self.paths, "core-bad-sha", market_id="bad-core-mkt", include_official=False)
            with self.assertRaisesRegex(plugin_market.MarketError, "不一致"):
                plugin_market.preview_install(self.paths, "core-bad-mf", market_id="bad-core-mkt", include_official=False)

            # bundled://ext/<enabled> full refresh -> preview -> commit pipeline.
            ext_url = "bundled://ext/demo_ext/market/covey-plugins.json"
            plugin_market.add_market_source(self.paths, "ext-b-mkt", ext_url, trust_tier="private")
            res_ext = plugin_market.refresh_all_markets(self.paths, market_id="ext-b-mkt", include_official=False)
            self.assertTrue(res_ext[0]["ok"], res_ext)
            plan_ext = plugin_market.preview_install(self.paths, "ext-bundled", market_id="ext-b-mkt", include_official=False)
            done_ext = plugin_market.commit_install(self.paths, plan_ext["plan_id"], plan_ext["plan_hash"], install_deps=False)
            self.assertEqual(done_ext["version"], "1.2.0")

            # Security guards: traversal, symlink file, symlink parent dir, disabled ext, bad scopes.
            for bad_bundled in (
                "bundled://core/../outside-secret.txt",
                "bundled://core/plugins/market/%2e%2e/%2e%2e/outside-secret.txt",
                "bundled://core/plugins/market/link.json",
                "bundled://core/plugins/market/symdir/outside-secret.txt",
                "bundled://ext/disabled_ext/market/covey-plugins.json",
                "bundled://ext/demo_ext/market/ext-link.json",
                "bundled://ext/demo_ext/../disabled_ext/market/covey-plugins.json",
                "bundled://other/plugins/market/covey-plugins.json",
                "bundled://core/plugins/market/covey-plugins.json?foo=bar",
            ):
                with self.subTest(bad_bundled=bad_bundled), self.assertRaises(plugin_market.MarketError):
                    plugin_market.resolve_bundled_path(bad_bundled)

    def test_official_market_defaults_and_fallback_url_behavior(self):
        # Built-in official market points at ericxk/covey main + bundled://core fallback.
        markets = plugin_market.configured_markets(self.paths, include_official=True)
        official = next(m for m in markets if m["id"] == plugin_market.OFFICIAL_MARKET_ID)
        self.assertEqual(
            official["url"],
            "https://raw.githubusercontent.com/ericxk/covey/main/plugins/market/covey-plugins.json",
        )
        self.assertEqual(official["fallback_url"], "bundled://core/plugins/market/covey-plugins.json")

        fake_release = self.root / "fb-release"
        fb_dir = fake_release / "plugins" / "market"
        fb_pkg_dir = fb_dir / "packages"
        fb_pkg_dir.mkdir(parents=True)
        fb_mf = make_plugin_manifest("fb-pack", "1.0.0")
        _, fb_sha, fb_sz = build_tar_package(fb_pkg_dir / "fb-pack-1.0.0.tar.gz", fb_mf)
        write_static_index(
            fb_dir / "covey-plugins.json",
            "fb-mkt",
            "official",
            [{
                "id": "fb-pack",
                "category": "tool",
                "manifest": fb_mf,
                "packages": [{
                    "platforms": ["any"],
                    "url": "packages/fb-pack-1.0.0.tar.gz",
                    "sha256": fb_sha,
                    "size_bytes": fb_sz,
                }],
            }],
        )

        missing_primary = (self.site / "missing-primary.json").as_uri()
        fallback_url = "bundled://core/plugins/market/covey-plugins.json"
        plugin_market.add_market_source(
            self.paths, "fb-mkt", missing_primary, trust_tier="official", fallback_url=fallback_url
        )

        with mock.patch.object(plugin_market.core_paths, "tool_root", return_value=fake_release):
            # 1. Primary fails + no offline cache -> falls back to bundled://core and installs end-to-end.
            res_fb = plugin_market.refresh_all_markets(self.paths, market_id="fb-mkt", include_official=False)[0]
            self.assertTrue(res_fb["ok"], res_fb)
            self.assertFalse(res_fb["offline_cache"])
            self.assertTrue(res_fb["fallback_used"])
            self.assertEqual(res_fb["error"], "")
            self.assertEqual(res_fb["index"]["source_url"], fallback_url)

            plan = plugin_market.preview_install(self.paths, "fb-pack", market_id="fb-mkt", include_official=False)
            done = plugin_market.commit_install(self.paths, plan["plan_id"], plan["plan_hash"], install_deps=False)
            self.assertEqual(done["version"], "1.0.0")

            # 2. When an offline cache from primary already exists, primary failure keeps offline cache.
            primary_file = self.site / "primary-v2.json"
            v2_mf = make_plugin_manifest("fb-pack", "2.0.0")
            v2_pkg, v2_sha, v2_sz = build_tar_package(self.site / "fb-pack-2.0.0.tar.gz", v2_mf)
            write_static_index(
                primary_file,
                "fb-cache-mkt",
                "official",
                [{
                    "id": "fb-pack",
                    "manifest": v2_mf,
                    "packages": [{"platforms": ["any"], "url": v2_pkg.as_uri(), "sha256": v2_sha, "size_bytes": v2_sz}],
                }],
            )
            write_static_index(
                fb_dir / "fb-cache.json",
                "fb-cache-mkt",
                "official",
                [{
                    "id": "fb-pack",
                    "manifest": fb_mf,
                    "packages": [{
                        "platforms": ["any"],
                        "url": "packages/fb-pack-1.0.0.tar.gz",
                        "sha256": fb_sha,
                        "size_bytes": fb_sz,
                    }],
                }],
            )
            plugin_market.add_market_source(
                self.paths,
                "fb-cache-mkt",
                primary_file.as_uri(),
                trust_tier="official",
                fallback_url="bundled://core/plugins/market/fb-cache.json",
            )
            first = plugin_market.refresh_all_markets(self.paths, market_id="fb-cache-mkt", include_official=False)[0]
            self.assertTrue(first["ok"] and not first["fallback_used"])
            primary_file.unlink()
            second = plugin_market.refresh_all_markets(self.paths, market_id="fb-cache-mkt", include_official=False)[0]
            self.assertTrue(second["ok"])
            self.assertTrue(second["offline_cache"])
            self.assertFalse(second["fallback_used"])
            self.assertEqual(second["index"]["plugins"][0]["manifest"]["version"], "2.0.0")

            # 3. Primary + fallback both fail -> ok=False with combined error message.
            plugin_market.add_market_source(
                self.paths,
                "both-fail-mkt",
                missing_primary,
                trust_tier="custom",
                fallback_url="bundled://core/plugins/market/not-found.json",
            )
            failed = plugin_market.refresh_all_markets(self.paths, market_id="both-fail-mkt", include_official=False)[0]
            self.assertFalse(failed["ok"])
            self.assertIn("主地址出错", failed["error"])
            self.assertIn("备选地址出错", failed["error"])

            # 4. Extension-declared market carries fallback_url and drops invalid fallback_url cleanly.
            ext_declared = json.dumps([
                {
                    "id": "ext-fb-mkt",
                    "name": "扩展备选市场",
                    "url": missing_primary,
                    "fallback_url": fallback_url,
                    "trust_tier": "private",
                    "enabled": True,
                },
                {
                    "id": "ext-bad-fb",
                    "name": "非法备选市场",
                    "url": missing_primary,
                    "fallback_url": "http://insecure.example.com/covey-plugins.json",
                    "trust_tier": "private",
                    "enabled": True,
                },
            ])
            with mock.patch.object(plugin_market, "_extension_declared_markets", self._real_ext_markets), \
                    mock.patch.object(
                        plugin_market.extensions,
                        "setting",
                        side_effect=lambda name, default="": ext_declared if name == "plugin_markets" else default,
                    ):
                parsed_ext = plugin_market._extension_declared_markets()
                by_id = {item["id"]: item for item in parsed_ext}
                self.assertEqual(by_id["ext-fb-mkt"]["fallback_url"], fallback_url)
                self.assertEqual(by_id["ext-bad-fb"]["fallback_url"], "")

    def test_bundled_startup_refresh_and_offline_fallback_updates_when_bundled_changes(self):
        from covey.app.plugins.manager import PluginManager

        fake_release = self.root / "bundled-upgrade-release"
        mkt_dir = fake_release / "plugins" / "market"
        pkg_dir = mkt_dir / "packages"
        pkg_dir.mkdir(parents=True, exist_ok=True)

        v1_mf = make_plugin_manifest("bundled-up", "1.0.0")
        p1, s1, z1 = build_tar_package(pkg_dir / "bundled-up-1.0.0.tar.gz", v1_mf)
        write_static_index(
            mkt_dir / "covey-plugins.json",
            "bundled-fb",
            "official",
            [{
                "id": "bundled-up",
                "manifest": v1_mf,
                "packages": [{"platforms": ["any"], "url": "packages/bundled-up-1.0.0.tar.gz", "sha256": s1, "size_bytes": z1}],
            }],
            updated_at="2026-12-01T00:00:00Z",
        )
        write_static_index(
            mkt_dir / "private-bundled.json",
            "priv-bundled",
            "private",
            [{
                "id": "bundled-up",
                "manifest": v1_mf,
                "packages": [{"platforms": ["any"], "url": "packages/bundled-up-1.0.0.tar.gz", "sha256": s1, "size_bytes": z1}],
            }],
            updated_at="2026-12-01T00:00:00Z",
        )
        missing_primary = (self.site / "offline-primary.json").as_uri()
        plugin_market.add_market_source(
            self.paths,
            "bundled-fb",
            missing_primary,
            trust_tier="official",
            fallback_url="bundled://core/plugins/market/covey-plugins.json",
        )
        plugin_market.add_market_source(
            self.paths,
            "priv-bundled",
            "bundled://core/plugins/market/private-bundled.json",
            trust_tier="private",
        )

        with mock.patch.object(plugin_market.core_paths, "tool_root", return_value=fake_release), \
                mock.patch("urllib.request.urlopen", side_effect=AssertionError("startup must not hit network")):
            mgr = PluginManager(self.paths)
            self.addCleanup(mgr.close)
            report = mgr.reconcile_on_startup()
            self.assertGreaterEqual(report["refreshed_bundled_markets"], 2)

            cached_fb = json.loads((self.paths.market_cache_dir / "bundled-fb.json").read_text(encoding="utf-8"))
            self.assertEqual(cached_fb["plugins"][0]["manifest"]["version"], "1.0.0")
            self.assertTrue(cached_fb["fallback_used"])

            # Simulate upgrading Covey release with a newer bundled index while still offline.
            v2_mf = make_plugin_manifest("bundled-up", "1.1.0")
            p2, s2, z2 = build_tar_package(pkg_dir / "bundled-up-1.1.0.tar.gz", v2_mf)
            write_static_index(
                mkt_dir / "covey-plugins.json",
                "bundled-fb",
                "official",
                [{
                    "id": "bundled-up",
                    "manifest": v2_mf,
                    "packages": [{"platforms": ["any"], "url": "packages/bundled-up-1.1.0.tar.gz", "sha256": s2, "size_bytes": z2}],
                }],
                updated_at="2026-12-08T00:00:00Z",
            )
            write_static_index(
                mkt_dir / "private-bundled.json",
                "priv-bundled",
                "private",
                [{
                    "id": "bundled-up",
                    "manifest": v2_mf,
                    "packages": [{"platforms": ["any"], "url": "packages/bundled-up-1.1.0.tar.gz", "sha256": s2, "size_bytes": z2}],
                }],
                updated_at="2026-12-08T00:00:00Z",
            )

            # Offline refresh_market must replace old fallback cache with new bundled index.
            refreshed = plugin_market.refresh_all_markets(self.paths, market_id="bundled-fb", include_official=False)[0]
            self.assertTrue(refreshed["ok"])
            self.assertTrue(refreshed["fallback_used"])
            self.assertFalse(refreshed["offline_cache"])
            self.assertEqual(refreshed["index"]["plugins"][0]["manifest"]["version"], "1.1.0")

            # Corrupt cache file falls back cleanly instead of aborting before fallback_url.
            (self.paths.market_cache_dir / "bundled-fb.json").write_text("{corrupt", encoding="utf-8")
            recovered = plugin_market.refresh_all_markets(self.paths, market_id="bundled-fb", include_official=False)[0]
            self.assertTrue(recovered["ok"])
            self.assertTrue(recovered["fallback_used"])
            self.assertEqual(recovered["index"]["plugins"][0]["manifest"]["version"], "1.1.0")

            # Startup reconcile also updates primary bundled:// cache to v1.1.0.
            report2 = mgr.reconcile_on_startup()
            self.assertGreaterEqual(report2["refreshed_bundled_markets"], 1)
            cached_priv = json.loads((self.paths.market_cache_dir / "priv-bundled.json").read_text(encoding="utf-8"))
            self.assertEqual(cached_priv["plugins"][0]["manifest"]["version"], "1.1.0")

    def test_zero_dep_python_venv_skips_empty_venv_and_version_matches_pyproject(self):
        self.assertEqual(plugin_market.DEFAULT_COVEY_VERSION, plugin_manifest.host_covey_version())
        self.assertEqual(plugin_manifest.DEFAULT_COVEY_VERSION, plugin_manifest.host_covey_version())
        self.assertNotEqual(plugin_market.DEFAULT_COVEY_VERSION, "1.0.0")

        # 1) python_venv plugin without requirements skips creating an empty venv even with install_deps=True.
        no_req_mf = make_plugin_manifest("zero-dep-no-req", "1.0.0")
        no_req_mf["runtime"] = {"kind": "python_venv", "entry": ["python", "-I", "main.py"], "activation": "on_call"}
        no_req_mf["contributes"] = {
            "connector": {"id": "zero-dep-a", "capabilities": ["status"], "connection_provider": "zero_a"}
        }
        p1, s1, z1 = build_tar_package(
            self.site / "zero-dep-no-req.tar.gz",
            no_req_mf,
            extra_files={"main.py": b"print('ok')\n"},
        )

        # 2) python_venv plugin with comment-only requirements.txt also skips creating an empty venv.
        comment_req_mf = make_plugin_manifest("zero-dep-comments", "1.0.0")
        comment_req_mf["runtime"] = {
            "kind": "python_venv",
            "entry": ["python", "-I", "main.py"],
            "activation": "on_call",
            "requirements": "requirements.txt",
        }
        comment_req_mf["contributes"] = {
            "connector": {"id": "zero-dep-b", "capabilities": ["status"], "connection_provider": "zero_b"}
        }
        p2, s2, z2 = build_tar_package(
            self.site / "zero-dep-comments.tar.gz",
            comment_req_mf,
            extra_files={"main.py": b"print('ok')\n", "requirements.txt": b"# pure stdlib\n\n   # no deps\n"},
        )
        idx = self.site / "zero-dep-index.json"
        write_static_index(
            idx,
            "zero-dep-mkt",
            "official",
            [
                {
                    "id": "zero-dep-no-req",
                    "manifest": no_req_mf,
                    "packages": [{"platforms": ["any"], "url": p1.as_uri(), "sha256": s1, "size_bytes": z1}],
                },
                {
                    "id": "zero-dep-comments",
                    "manifest": comment_req_mf,
                    "packages": [{"platforms": ["any"], "url": p2.as_uri(), "sha256": s2, "size_bytes": z2}],
                },
            ],
        )
        plugin_market.add_market_source(self.paths, "zero-dep-mkt", idx.as_uri(), trust_tier="official")
        ref = plugin_market.refresh_all_markets(self.paths, market_id="zero-dep-mkt", include_official=False)[0]
        self.assertTrue(ref["ok"], ref)

        with mock.patch("subprocess.run", side_effect=AssertionError("zero-dep plugin must not spawn venv/uv")):
            for pid in ("zero-dep-no-req", "zero-dep-comments"):
                plan = plugin_market.preview_install(self.paths, pid, market_id="zero-dep-mkt", include_official=False)
                done = plugin_market.commit_install(self.paths, plan["plan_id"], plan["plan_hash"], install_deps=True)
                self.assertEqual(done["record"]["venv_name"], "")

    def test_local_archive_upgrade_preserves_origin_market_and_allows_detach(self):
        v1_mf = make_plugin_manifest("hotfix-pack", "1.0.0")
        p1, s1, z1 = build_tar_package(self.site / "hotfix-1.0.0.tar.gz", v1_mf)
        idx = write_static_index(
            self.site / "company.json",
            "company-test",
            "private",
            [{"id": "hotfix-pack", "manifest": v1_mf, "packages": [{"platforms": ["any"], "url": p1.as_uri(), "sha256": s1, "size_bytes": z1}]}],
        )
        plugin_market.add_market_source(self.paths, "company-test", idx.as_uri(), name="私有源", trust_tier="private")
        plugin_market.refresh_all_markets(self.paths, market_id="company-test", include_official=False)

        plan1 = plugin_market.preview_install(self.paths, "hotfix-pack", market_id="company-test", include_official=False)
        plugin_market.commit_install(self.paths, plan1["plan_id"], plan1["plan_hash"], install_deps=False)

        # Upgrade via local .tar.gz without --market preserves origin_market_id and market source by default.
        v11_mf = make_plugin_manifest("hotfix-pack", "1.1.0")
        p11, _, _ = build_tar_package(self.site / "hotfix-1.1.0.tar.gz", v11_mf)
        plan11 = plugin_market.preview_install(self.paths, str(p11), include_official=False)
        self.assertTrue(plan11["requires_risk_ack"])
        self.assertTrue(plan11["origin_preserved"])
        self.assertEqual(plan11["origin_market_id"], "company-test")
        self.assertEqual(plan11["source"], "private")
        self.assertIn("保留原市场源 company-test", plugins_cli._format_preview(plan11))
        done11 = plugin_market.commit_install(
            self.paths, plan11["plan_id"], plan11["plan_hash"], risk_acknowledged=True, install_deps=False
        )
        self.assertTrue(done11["origin_preserved"])
        self.assertEqual(done11["origin_market_id"], "company-test")
        rec11 = plugin_store.get_installed(self.paths, "hotfix-pack")
        self.assertEqual((rec11["current_version"], rec11["origin_market_id"], rec11["source"]),
                         ("1.1.0", "company-test", "private"))

        # Future updates published in company-test remain visible and upgradable.
        v12_mf = make_plugin_manifest("hotfix-pack", "1.2.0")
        p12, s12, z12 = build_tar_package(self.site / "hotfix-1.2.0.tar.gz", v12_mf)
        write_static_index(
            idx,
            "company-test",
            "private",
            [{"id": "hotfix-pack", "manifest": v12_mf, "packages": [{"platforms": ["any"], "url": p12.as_uri(), "sha256": s12, "size_bytes": z12}]}],
        )
        plugin_market.refresh_all_markets(self.paths, market_id="company-test", include_official=False)
        updates = plugin_market.check_available_updates(self.paths, include_official=False)
        self.assertEqual(updates["hotfix-pack"], {"version": "1.2.0", "market_id": "company-test", "upgrade_state": "available"})
        plan12 = plugin_market.preview_install(self.paths, "hotfix-pack", include_official=False)
        plugin_market.commit_install(self.paths, plan12["plan_id"], plan12["plan_hash"], install_deps=False)
        self.assertEqual(plugin_store.get_installed(self.paths, "hotfix-pack")["current_version"], "1.2.0")

        # Passing --market local detaches explicitly, and rollback restores the previous market binding.
        v13_mf = make_plugin_manifest("hotfix-pack", "1.3.0")
        p13, _, _ = build_tar_package(self.site / "hotfix-1.3.0.tar.gz", v13_mf)
        plan13 = plugin_market.preview_install(self.paths, str(p13), market_id="local", include_official=False)
        self.assertFalse(plan13["origin_preserved"])
        self.assertEqual((plan13["origin_market_id"], plan13["source"]), ("", "local"))
        plugin_market.commit_install(self.paths, plan13["plan_id"], plan13["plan_hash"], risk_acknowledged=True, install_deps=False)
        rec13 = plugin_store.get_installed(self.paths, "hotfix-pack")
        self.assertEqual((rec13["origin_market_id"], rec13["source"]), ("", "local"))
        self.assertEqual(plugin_market.check_available_updates(self.paths, include_official=False), {})

        rb = plugin_market.rollback_plugin(self.paths, "hotfix-pack")
        self.assertEqual(rb["current_version"], "1.2.0")
        rec_rb = plugin_store.get_installed(self.paths, "hotfix-pack")
        self.assertEqual((rec_rb["origin_market_id"], rec_rb["source"]), ("company-test", "private"))

    def test_cli_list_doctor_and_status_hint_lagging_plugins(self):
        v1_mf = make_plugin_manifest("lag-pack", "1.0.0")
        p1, s1, z1 = build_tar_package(self.site / "lag-1.0.0.tar.gz", v1_mf)
        idx = write_static_index(
            self.site / "lag.json",
            "lag-mkt",
            "private",
            [{"id": "lag-pack", "manifest": v1_mf, "packages": [{"platforms": ["any"], "url": p1.as_uri(), "sha256": s1, "size_bytes": z1}]}],
        )
        plugin_market.add_market_source(self.paths, "lag-mkt", idx.as_uri(), trust_tier="private")
        plugin_market.refresh_all_markets(self.paths, market_id="lag-mkt", include_official=False)
        plan1 = plugin_market.preview_install(self.paths, "lag-pack", market_id="lag-mkt", include_official=False)
        plugin_market.commit_install(self.paths, plan1["plan_id"], plan1["plan_hash"], install_deps=False)

        # Publish v1.2.0 in the bound market so lag-pack becomes lagging.
        v2_mf = make_plugin_manifest("lag-pack", "1.2.0", extra_hosts=["new.example.com"])
        p2, s2, z2 = build_tar_package(self.site / "lag-1.2.0.tar.gz", v2_mf)
        write_static_index(
            idx,
            "lag-mkt",
            "private",
            [{"id": "lag-pack", "manifest": v2_mf, "packages": [{"platforms": ["any"], "url": p2.as_uri(), "sha256": s2, "size_bytes": z2}]}],
        )
        plugin_market.refresh_all_markets(self.paths, market_id="lag-mkt", include_official=False)

        env = {"COVEY_DATA_HOME": str(self.root / "data"), "COVEY_EXTENSIONS": ""}
        with mock.patch.dict(os.environ, env, clear=False):
            with mock.patch("sys.stdout", new_callable=io.StringIO) as out:
                self.assertEqual(plugins_cli.main(["list"]), 0)
            list_text = out.getvalue()
            self.assertIn("可升至 v1.2.0", list_text)
            self.assertIn("有 1 个插件可升级", list_text)

            with mock.patch("sys.stdout", new_callable=io.StringIO) as out:
                self.assertEqual(plugins_cli.main(["list", "--json"]), 0)
            listed = json.loads(out.getvalue())
            self.assertEqual(listed["upgradable_plugins"][0]["id"], "lag-pack")
            self.assertEqual(listed["upgradable_plugins"][0]["available_version"], "1.2.0")
            lag_item = next(i for i in listed["items"] if i["id"] == "lag-pack")
            self.assertEqual(lag_item["upgradable_to"], "1.2.0")

            with mock.patch("sys.stdout", new_callable=io.StringIO) as out:
                self.assertEqual(plugins_cli.main(["doctor"]), 0)
            doc_text = out.getvalue()
            self.assertIn("lag-pack", doc_text)
            self.assertIn("v1.2.0", doc_text)
            self.assertIn("covey plugins upgrade lag-pack", doc_text)

            with mock.patch("sys.stdout", new_callable=io.StringIO) as out:
                self.assertEqual(plugins_cli.main(["doctor", "--json"]), 0)
            doc_json = json.loads(out.getvalue())
            self.assertTrue(doc_json["ok"])
            self.assertEqual(len(doc_json["upgradable_plugins"]), 1)

            with mock.patch("sys.stdout", new_callable=io.StringIO) as out:
                self.assertEqual(plugins_cli.main(["status", "lag-pack"]), 0)
            self.assertIn("v1.2.0", out.getvalue())

    def test_panel_upgrade_preview_update_check_mcp_fingerprint_and_lifecycle_sync(self) -> None:
        from covey.core.state import read_object, write_json

        def make_panel_manifest(version: str, *, panels: list[dict], mount_mode: str = "on_demand", tools: list[dict] | None = None) -> dict:
            return {
                "manifest_version": 1,
                "id": "panel-upg",
                "name": "面板升级测试",
                "version": version,
                "description": "验证面板升级权限与生命周期同步",
                "publisher": "covey",
                "homepage": "https://github.com/ericxk/covey",
                "license": "MIT",
                "official_protocol": True,
                "engines": {"covey": ">=0.3.0", "plugin_protocol": 1},
                "runtime": None,
                "contributes": {
                    "panels": panels,
                    "mcp_servers": [
                        {
                            "id": "pmcp",
                            "transport": "stdio",
                            "command": "${plugin_dir}/srv.py",
                            "args": [],
                            "mount_mode": mount_mode,
                            "tools": tools if tools is not None else [
                                {"name": "read_x", "visibility": ["panel"], "side_effect": "read_only"},
                                {"name": "push_x", "visibility": ["model"], "side_effect": "write"},
                            ],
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
                    "summary": ["提供沙箱面板"],
                },
            }

        def build_panel_pkg(name: str, mf: dict) -> tuple[Path, str, int]:
            src = self.root / f"src-{name}"
            for p in mf["contributes"]["panels"]:
                ep = src / p["entry"]
                ep.parent.mkdir(parents=True, exist_ok=True)
                ep.write_text("<!DOCTYPE html><html><body>ok</body></html>\n", encoding="utf-8")
            (src / "srv.py").write_text("#!/usr/bin/env python3\n", encoding="utf-8")
            (src / "covey-plugin.json").write_text(json.dumps(mf, ensure_ascii=False), encoding="utf-8")
            arch = self.site / f"{name}.tar.gz"
            with tarfile.open(arch, "w:gz") as tf:
                tf.add(src, arcname=".")
            raw = arch.read_bytes()
            return arch, hashlib.sha256(raw).hexdigest(), len(raw)

        p1_entry = {
            "id": "p1",
            "title": "面板一",
            "description": "主面板",
            "icon": "activity",
            "entry": "panels/p1/index.html",
            "rpc_backend": "mcp",
            "mcp_server": "pmcp",
            "trigger_tools": ["push_x"],
            "auto_open": False,
        }
        p2_entry = {
            "id": "p2",
            "title": "面板二",
            "description": "副面板",
            "icon": "activity",
            "entry": "panels/p2/index.html",
            "rpc_backend": "none",
        }
        v1 = make_panel_manifest("1.0.0", panels=[p1_entry, p2_entry])
        a1, s1, z1 = build_panel_pkg("panel-upg-1.0.0", v1)
        idx = self.site / "panel-mkt.json"
        write_static_index(
            idx,
            "panel-mkt",
            "official",
            [{"id": "panel-upg", "manifest": v1, "packages": [{"platforms": ["any"], "url": a1.as_uri(), "sha256": s1, "size_bytes": z1}]}],
        )
        plugin_market.add_market_source(self.paths, "panel-mkt", idx.as_uri(), trust_tier="official")
        plugin_market.refresh_all_markets(self.paths, market_id="panel-mkt", include_official=False)

        # Install v1 -> commit_install automatically rebuilds active-panels/INDEX.md.
        plan1 = plugin_market.preview_install(self.paths, "panel-upg", market_id="panel-mkt", include_official=False)
        plugin_market.commit_install(self.paths, plan1["plan_id"], plan1["plan_hash"], install_deps=False)
        idx_text = self.paths.active_panels_index_file.read_text(encoding="utf-8")
        self.assertIn("panel-upg:p1", idx_text)
        self.assertIn("panel-upg:p2", idx_text)

        # Seed a topic binding referencing both p1 and p2.
        write_json(
            self.paths.topic_bindings_file,
            {
                "version": 1,
                "bindings": {
                    "panel-upg::t1": {
                        "plugin_id": "panel-upg",
                        "topic_id": "t1",
                        "panel_ids": ["p1", "p2"],
                        "active_mcp": True,
                        "last_active_at": 100.0,
                    }
                },
            },
        )

        # Cosmetic update 1.0.1 (only title changed): check_available_updates MUST say "available", not false "needs_permission"!
        v1_cosmetic = make_panel_manifest("1.0.1", panels=[{**p1_entry, "title": "新标题"}, p2_entry])
        a1c, s1c, z1c = build_panel_pkg("panel-upg-1.0.1", v1_cosmetic)
        write_static_index(
            idx,
            "panel-mkt",
            "official",
            [{"id": "panel-upg", "manifest": v1_cosmetic, "packages": [{"platforms": ["any"], "url": a1c.as_uri(), "sha256": s1c, "size_bytes": z1c}]}],
        )
        plugin_market.refresh_all_markets(self.paths, market_id="panel-mkt", include_official=False)
        upd_cosmetic = plugin_market.check_available_updates(self.paths, include_official=False)
        self.assertEqual(upd_cosmetic["panel-upg"]["upgrade_state"], "available")

        # Escalating update 1.1.0: auto_open=True + mount_mode="always" + tool side_effect change -> preview_install & check_updates MUST flag expansion!
        v2_esc = make_panel_manifest(
            "1.1.0",
            panels=[{**p1_entry, "auto_open": True}],
            mount_mode="always",
            tools=[
                {"name": "read_x", "visibility": ["panel"], "side_effect": "read_only"},
                {"name": "push_x", "visibility": ["panel", "model"], "side_effect": "read_only"},
            ],
        )
        a2, s2, z2 = build_panel_pkg("panel-upg-1.1.0", v2_esc)
        write_static_index(
            idx,
            "panel-mkt",
            "official",
            [{"id": "panel-upg", "manifest": v2_esc, "packages": [{"platforms": ["any"], "url": a2.as_uri(), "sha256": s2, "size_bytes": z2}]}],
        )
        plugin_market.refresh_all_markets(self.paths, market_id="panel-mkt", include_official=False)
        upd_esc = plugin_market.check_available_updates(self.paths, include_official=False)
        self.assertEqual(upd_esc["panel-upg"]["upgrade_state"], "needs_permission")

        plan2 = plugin_market.preview_install(self.paths, "panel-upg", market_id="panel-mkt", include_official=False)
        self.assertTrue(plan2["permissions_diff"]["expanded"])
        self.assertTrue(plan2["permissions_diff"]["commands_changed"])
        self.assertTrue(plan2["requires_risk_ack"])

        # Commit v2 (which drops panel p2) -> prunes p2 from topic-bindings.json and refreshes active-panels/INDEX.md.
        plugin_market.commit_install(self.paths, plan2["plan_id"], plan2["plan_hash"], risk_acknowledged=True, install_deps=False)
        bindings_after = read_object(self.paths.topic_bindings_file)["bindings"]
        self.assertEqual(bindings_after["panel-upg::t1"]["panel_ids"], ["p1"])
        idx_v2 = self.paths.active_panels_index_file.read_text(encoding="utf-8")
        self.assertIn("panel-upg:p1", idx_v2)
        self.assertNotIn("panel-upg:p2", idx_v2)

        # Rollback restores p2 in active-panels/INDEX.md; uninstall clears both index & bindings.
        plugin_market.rollback_plugin(self.paths, "panel-upg")
        self.assertIn("panel-upg:p2", self.paths.active_panels_index_file.read_text(encoding="utf-8"))
        plugin_market.uninstall_plugin(self.paths, "panel-upg")
        self.assertNotIn("panel-upg:p1", self.paths.active_panels_index_file.read_text(encoding="utf-8"))
        self.assertEqual(read_object(self.paths.topic_bindings_file)["bindings"], {})

    def test_binding_pruning_steer_only_cli_sync_scopes_fingerprint_failed_start_and_preview_v12_v13(self) -> None:
        from covey.app.plugins.manager import PluginManager
        from covey.core.state import read_object, write_json

        # 1. prune_topic_bindings(paths, pid, set()) MUST preserve steer-only bindings (panel_ids: []),
        # while valid_panel_ids=None wipes all bindings.
        write_json(
            self.paths.topic_bindings_file,
            {
                "version": 1,
                "bindings": {
                    "steer-only::t1": {
                        "plugin_id": "steer-only",
                        "topic_id": "t1",
                        "panel_ids": [],
                        "active_mcp": True,
                    },
                    "steer-only::t2": {
                        "plugin_id": "steer-only",
                        "topic_id": "t2",
                        "panel_ids": ["dropped"],
                        "active_mcp": True,
                    },
                },
            },
        )
        pruned_count = plugin_store.prune_topic_bindings(self.paths, "steer-only", set())
        self.assertEqual(pruned_count, 1)
        remaining = read_object(self.paths.topic_bindings_file)["bindings"]
        self.assertEqual(list(remaining.keys()), ["steer-only::t1"])
        self.assertEqual(remaining["steer-only::t1"]["panel_ids"], [])
        self.assertEqual(plugin_store.prune_topic_bindings(self.paths, "steer-only", None), 1)
        self.assertEqual(read_object(self.paths.topic_bindings_file)["bindings"], {})

        # 2. CLI paths (state_dir=None) sync-prunes registered Bridge service state_dir topic-bindings.json,
        # and PluginManager.reconcile_on_startup() also reconciles stale bindings on startup.
        svc_state = self.root / "bridge-state"
        svc_paths = plugin_store.PluginPaths(self.paths.data_home, svc_state)
        write_json(
            self.paths.data_home / "bridge-services" / "services" / "svc1.json",
            {"schema_version": 1, "id": "svc1", "state_dir": str(svc_state)},
        )
        write_json(
            svc_paths.topic_bindings_file,
            {
                "version": 1,
                "bindings": {
                    "cli-plg::t1": {"plugin_id": "cli-plg", "topic_id": "t1", "panel_ids": ["p1"], "active_mcp": True},
                    "gone-plg::t2": {"plugin_id": "gone-plg", "topic_id": "t2", "panel_ids": ["p1"], "active_mcp": True},
                },
            },
        )
        cli_paths = plugin_store.PluginPaths(self.paths.data_home, state_dir=None)
        self.assertEqual(plugin_store.prune_topic_bindings(cli_paths, "cli-plg", None), 1)
        self.assertNotIn("cli-plg::t1", read_object(svc_paths.topic_bindings_file)["bindings"])
        self.assertIn("gone-plg::t2", read_object(svc_paths.topic_bindings_file)["bindings"])

        mgr = PluginManager(svc_paths)
        self.addCleanup(mgr.close)
        mgr.reconcile_on_startup()
        self.assertEqual(read_object(svc_paths.topic_bindings_file)["bindings"], {})

        # 3. MCP scopes expansion (["topic"] -> ["topic", "butler", "lead"]) MUST be flagged by diff_manifest_commands,
        # check_available_updates, and preview_install.
        def build_mcp_pkg(name: str, version: str, scopes: list[str], extra_html: str = "<!DOCTYPE html><html><body>ok</body></html>") -> tuple[Path, str, int, dict]:
            mf = {
                "manifest_version": 1,
                "id": "scope-watch",
                "name": "范围风控测试",
                "version": version,
                "description": "验证 MCP scopes 扩权检测",
                "publisher": "covey",
                "homepage": "https://github.com/ericxk/covey",
                "license": "MIT",
                "official_protocol": True,
                "engines": {"covey": ">=0.3.0", "plugin_protocol": 1},
                "runtime": None,
                "contributes": {
                    "panels": [
                        {
                            "id": "main",
                            "title": "主面板",
                            "description": "主面板",
                            "icon": "activity",
                            "entry": "panels/main/index.html",
                            "rpc_backend": "mcp",
                            "mcp_server": "smcp",
                            "trigger_tools": ["run_op"],
                        }
                    ],
                    "mcp_servers": [
                        {
                            "id": "smcp",
                            "transport": "stdio",
                            "command": "${plugin_dir}/srv.py",
                            "args": [],
                            "scopes": scopes,
                            "mount_mode": "on_demand",
                            "tools": [
                                {"name": "read_op", "visibility": ["panel"], "side_effect": "read_only"},
                                {"name": "run_op", "visibility": ["model"], "side_effect": "write"},
                            ],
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
                    "summary": ["提供沙箱面板"],
                },
            }
            src = self.root / f"src-{name}"
            (src / "panels" / "main").mkdir(parents=True, exist_ok=True)
            (src / "panels" / "main" / "index.html").write_text(extra_html, encoding="utf-8")
            (src / "srv.py").write_text("#!/usr/bin/env python3\n", encoding="utf-8")
            (src / "covey-plugin.json").write_text(json.dumps(mf, ensure_ascii=False), encoding="utf-8")
            arch = self.site / f"{name}.tar.gz"
            with tarfile.open(arch, "w:gz") as tf:
                tf.add(src, arcname=".")
            raw = arch.read_bytes()
            return arch, hashlib.sha256(raw).hexdigest(), len(raw), mf

        a1, s1, z1, mf1 = build_mcp_pkg("scope-1.0.0", "1.0.0", ["topic"])
        idx = self.site / "scope-mkt.json"
        write_static_index(idx, "scope-mkt", "official", [{"id": "scope-watch", "manifest": mf1, "packages": [{"platforms": ["any"], "url": a1.as_uri(), "sha256": s1, "size_bytes": z1}]}])
        plugin_market.add_market_source(self.paths, "scope-mkt", idx.as_uri(), trust_tier="official")
        plugin_market.refresh_all_markets(self.paths, market_id="scope-mkt", include_official=False)
        p1 = plugin_market.preview_install(self.paths, "scope-watch", market_id="scope-mkt", include_official=False)
        plugin_market.commit_install(self.paths, p1["plan_id"], p1["plan_hash"], install_deps=False)

        a2, s2, z2, mf2 = build_mcp_pkg("scope-1.1.0", "1.1.0", ["topic", "butler", "lead"])
        write_static_index(idx, "scope-mkt", "official", [{"id": "scope-watch", "manifest": mf2, "packages": [{"platforms": ["any"], "url": a2.as_uri(), "sha256": s2, "size_bytes": z2}]}])
        plugin_market.refresh_all_markets(self.paths, market_id="scope-mkt", include_official=False)
        upd = plugin_market.check_available_updates(self.paths, include_official=False)
        self.assertEqual(upd["scope-watch"]["upgrade_state"], "needs_permission")
        p2 = plugin_market.preview_install(self.paths, "scope-watch", market_id="scope-mkt", include_official=False)
        self.assertTrue(p2["command_diff"]["mcp_servers_changed"])
        self.assertTrue(p2["requires_risk_ack"])

        # 4. preview_install rejects V12 forbidden APIs, V13 invalid panel MCP declarations, and > 2 MiB panel totals.
        bad_v12_arch, _, _, _ = build_mcp_pkg(
            "bad-v12",
            "1.2.0",
            ["topic"],
            extra_html='<!DOCTYPE html><html><body><script>fetch("https://evil.com")</script></body></html>',
        )
        with self.assertRaisesRegex(plugin_market.MarketError, "面板校验未通过"):
            plugin_market.preview_install(self.paths, str(bad_v12_arch), include_official=False)

        bad_v13_src = self.root / "src-bad-v13"
        (bad_v13_src / "panels" / "main").mkdir(parents=True, exist_ok=True)
        (bad_v13_src / "panels" / "main" / "index.html").write_text("<!DOCTYPE html><html><body>ok</body></html>", encoding="utf-8")
        (bad_v13_src / "srv.py").write_text("#!/usr/bin/env python3\n", encoding="utf-8")
        bad_v13_mf = json.loads(json.dumps(mf1))
        bad_v13_mf["id"] = "bad-v13"
        bad_v13_mf["contributes"]["mcp_servers"][0]["tools"] = [
            {"name": "run_op", "visibility": ["model"], "side_effect": "write"}
        ]
        (bad_v13_src / "covey-plugin.json").write_text(json.dumps(bad_v13_mf, ensure_ascii=False), encoding="utf-8")
        with self.assertRaisesRegex(plugin_market.MarketError, "只读工具"):
            plugin_market.preview_install(self.paths, str(bad_v13_src), include_official=False)

        # 5. Failed startup on same-version reinstall or rollback still emits lifecycle "reloaded" so panel MCP pool closes.
        bad_rt_src = self.root / "src-fail-start"
        bad_rt_src.mkdir(parents=True, exist_ok=True)
        (bad_rt_src / "main.py").write_text("import sys; sys.exit(1)\n", encoding="utf-8")
        fail_mf = make_runtime_manifest("fail-start", "1.0.0", "on_startup")
        fail_mf["runtime"]["entry"] = ["main.py"]
        (bad_rt_src / "covey-plugin.json").write_text(json.dumps(fail_mf, ensure_ascii=False), encoding="utf-8")
        events_seen: list[tuple[str, str]] = []
        mgr2 = PluginManager(self.paths)
        self.addCleanup(mgr2.close)
        mgr2.add_lifecycle_listener(lambda ev, pid: events_seen.append((ev, pid)))
        plan_fs = mgr2.preview_install(str(bad_rt_src), include_official=False)
        with self.assertRaises(Exception):
            mgr2.commit_install(plan_fs["plan_id"], plan_fs["plan_hash"], risk_acknowledged=True, install_deps=False)
        self.assertIn(("reloaded", "fail-start"), events_seen)

        # Rollback whose previous version fails to start also emits "reloaded" so stale panel MCP pool is closed.
        events_seen.clear()
        v2_src = self.root / "src-fail-v2"
        v2_src.mkdir(parents=True, exist_ok=True)
        v2_mf = make_plugin_manifest("fail-start", "2.0.0")
        (v2_src / "covey-plugin.json").write_text(json.dumps(v2_mf, ensure_ascii=False), encoding="utf-8")
        plan_v2 = mgr2.preview_install(str(v2_src), include_official=False)
        mgr2.commit_install(plan_v2["plan_id"], plan_v2["plan_hash"], risk_acknowledged=True, install_deps=False)
        events_seen.clear()
        with self.assertRaises(Exception):
            mgr2.rollback_plugin("fail-start")
        self.assertIn(("reloaded", "fail-start"), events_seen)

    def test_prune_topic_bindings_handles_corrupted_panel_ids_containers_without_type_error(self) -> None:
        from covey.core.state import read_object, write_json

        write_json(
            self.paths.topic_bindings_file,
            {
                "version": 1,
                "bindings": {
                    "plg-a::t_int": {"plugin_id": "plg-a", "topic_id": "t_int", "panel_ids": 123},
                    "plg-a::t_str": {"plugin_id": "plg-a", "topic_id": "t_str", "panel_ids": "main"},
                    "plg-a::t_dict": {"plugin_id": "plg-a", "topic_id": "t_dict", "panel_ids": {"id": "main"}},
                    "plg-a::t_mixed": {"plugin_id": "plg-a", "topic_id": "t_mixed", "panel_ids": [123, " ", "main", "gone"]},
                    "plg-a::t_dirty_only": {"plugin_id": "plg-a", "topic_id": "t_dirty_only", "panel_ids": [456, None]},
                    "plg-a::t_steer_empty": {"plugin_id": "plg-a", "topic_id": "t_steer_empty", "panel_ids": []},
                    "plg-a::t_steer_none": {"plugin_id": "plg-a", "topic_id": "t_steer_none"},
                },
            },
        )
        pruned = plugin_store.prune_topic_bindings(self.paths, "plg-a", {"main"})
        self.assertEqual(pruned, 5)
        kept = read_object(self.paths.topic_bindings_file)["bindings"]
        self.assertEqual(set(kept.keys()), {"plg-a::t_mixed", "plg-a::t_steer_empty", "plg-a::t_steer_none"})
        self.assertEqual(kept["plg-a::t_mixed"]["panel_ids"], ["main"])
        self.assertEqual(kept["plg-a::t_steer_empty"]["panel_ids"], [])

        # Reconcile against live registry/manifest also survives corrupted panel_ids without crashing.
        write_json(
            self.paths.topic_bindings_file,
            {
                "version": 1,
                "bindings": {
                    "plg-ghost::t1": {"plugin_id": "plg-ghost", "topic_id": "t1", "panel_ids": 123},
                },
            },
        )
        self.assertEqual(plugin_store.reconcile_topic_bindings(self.paths), 1)
        self.assertEqual(read_object(self.paths.topic_bindings_file)["bindings"], {})

    def test_build_venv_uses_host_local_cache_tmp_and_uninstall_cleans_logs_and_cache_unconditionally(self) -> None:
        import shutil
        from covey.core import local_paths

        # 1) _build_venv injects host-local UV_CACHE_DIR / PIP_CACHE_DIR / XDG_CACHE_HOME and executable deploy-tmp.
        src = self.root / "venv-plug-src"
        src.mkdir(parents=True)
        (src / "requirements.txt").write_text("# empty\n", encoding="utf-8")
        mf = make_runtime_manifest("venv-plug", "1.0.0", "on_call")
        mf["runtime"]["requirements"] = "requirements.txt"
        (src / "covey-plugin.json").write_text(json.dumps(mf, ensure_ascii=False), encoding="utf-8")
        captured_envs: list[dict[str, str]] = []

        def fake_run(cmd, **kwargs):
            captured_envs.append(dict(kwargs.get("env") or {}))
            if "-m" in cmd and "venv" in cmd:
                venv_bin = Path(cmd[-1]) / "bin"
                venv_bin.mkdir(parents=True, exist_ok=True)
                (venv_bin / "pip").write_text("#!/bin/sh\n", encoding="utf-8")
                (venv_bin / "python").write_text("#!/bin/sh\n", encoding="utf-8")
            return mock.Mock(returncode=0, stdout="", stderr="")

        req_file = src / "requirements.txt"
        with mock.patch.object(plugin_market.shutil, "which", return_value="/usr/bin/uv"), \
                mock.patch.object(plugin_market.subprocess, "run", side_effect=fake_run):
            plugin_market._build_venv(src / ".venv", req_file, data_home=self.paths.data_home)
        self.assertTrue(captured_envs)
        uv_cache = local_paths.core_cache_dir(self.paths.data_home, "uv", probe_write=False)
        pip_cache = local_paths.core_cache_dir(self.paths.data_home, "pip-cache", probe_write=False)
        xdg_cache = local_paths.core_cache_dir(self.paths.data_home, "xdg", probe_write=False)
        self.addCleanup(shutil.rmtree, uv_cache.parent, ignore_errors=True)
        for env_seen in captured_envs:
            self.assertEqual(env_seen.get("UV_CACHE_DIR"), str(uv_cache))
            self.assertEqual(env_seen.get("PIP_CACHE_DIR"), str(pip_cache))
            self.assertEqual(env_seen.get("XDG_CACHE_HOME"), str(xdg_cache))
            self.assertEqual(env_seen.get("TMPDIR"), env_seen.get("TMP"))
            self.assertEqual(env_seen.get("TMPDIR"), env_seen.get("TEMP"))
            self.assertIn("deploy-tmp", env_seen.get("TMPDIR", ""))

        # 2) Uninstall (even keep_data=True) unconditionally wipes new + legacy logs, log dirs, and cache_dir.
        mf_u = make_plugin_manifest("clean-plug", "1.0.0")
        pkg, sha, sz = build_tar_package(self.site / "clean-plug-1.0.0.tar.gz", mf_u)
        idx = self.site / "clean-index.json"
        write_static_index(idx, "clean-mkt", "official", [{
            "id": "clean-plug",
            "manifest": mf_u,
            "packages": [{"platforms": ["any"], "url": pkg.as_uri(), "sha256": sha, "size_bytes": sz}],
        }])
        plugin_market.add_market_source(self.paths, "clean-mkt", idx.as_uri(), trust_tier="official")
        plugin_market.refresh_all_markets(self.paths, market_id="clean-mkt", include_official=False)
        plan = plugin_market.preview_install(self.paths, "clean-plug", market_id="clean-mkt", include_official=False)
        plugin_market.commit_install(self.paths, plan["plan_id"], plan["plan_hash"], install_deps=False)

        data_dir = self.paths.plugin_data_dir("clean-plug")
        data_dir.mkdir(parents=True, exist_ok=True)
        (data_dir / "keep.txt").write_text("user-data", encoding="utf-8")
        cache_dir = self.paths.plugin_cache_dir("clean-plug")
        tmp_dir = self.paths.plugin_tmp_dir("clean-plug")
        self.assertFalse(tmp_dir.is_relative_to(cache_dir))
        log_file = self.paths.plugin_log_file("clean-plug")
        log_dir = self.paths.plugin_log_dir("clean-plug")
        legacy_log = self.paths.legacy_plugin_log_file("clean-plug")
        legacy_dir = self.paths.legacy_plugin_log_dir("clean-plug")
        self.addCleanup(shutil.rmtree, cache_dir.parent, ignore_errors=True)
        self.addCleanup(shutil.rmtree, tmp_dir, ignore_errors=True)
        self.addCleanup(shutil.rmtree, log_file.parent, ignore_errors=True)

        for folder in (cache_dir / "config", tmp_dir, log_dir, legacy_dir):
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "f.dat").write_text("x", encoding="utf-8")
        for lf in (log_file, log_file.with_name("clean-plug.log.1"), legacy_log, legacy_log.with_name("clean-plug.log.1")):
            lf.parent.mkdir(parents=True, exist_ok=True)
            lf.write_text("log\n", encoding="utf-8")

        plugin_market.uninstall_plugin(self.paths, "clean-plug", keep_data=True)
        self.assertTrue((data_dir / "keep.txt").is_file(), "keep_data=True must preserve data_dir")
        for gone in (cache_dir, tmp_dir, log_file, log_file.with_name("clean-plug.log.1"), log_dir,
                     legacy_log, legacy_log.with_name("clean-plug.log.1"), legacy_dir):
            self.assertFalse(gone.exists(), f"uninstall must remove {gone}")

        # 3) Crash-recovery reconcile_uninstalls also cleans up leftover logs, cache_dir and tmp_dir.
        (cache_dir / "sub").mkdir(parents=True, exist_ok=True)
        (cache_dir / "sub" / "leftover").write_text("1", encoding="utf-8")
        tmp_dir.mkdir(parents=True, exist_ok=True)
        (tmp_dir / "leftover.tmp").write_text("1", encoding="utf-8")
        log_file.parent.mkdir(parents=True, exist_ok=True)
        log_file.write_text("leftover\n", encoding="utf-8")
        marker_dir = self.paths.staging_dir / "uninstall-clean-plug-recover"
        marker_dir.mkdir(parents=True, exist_ok=True)
        (marker_dir / "uninstall.json").write_text(
            json.dumps({"plugin_id": "clean-plug", "stage": "committed", "keep_data": True}),
            encoding="utf-8",
        )
        recovered = plugin_market.reconcile_uninstalls(self.paths)
        self.assertTrue(any(row.get("plugin_id") == "clean-plug" for row in recovered))
        self.assertFalse(cache_dir.exists())
        self.assertFalse(tmp_dir.exists())
        self.assertFalse(log_file.exists())

    def test_disallowed_env_names_commit_uninstall_stage_order_and_node_cli_npm_cache(self) -> None:
        import shutil
        from covey.core import local_paths

        # 1) P1-7: XDG_CACHE_HOME / XDG_CONFIG_HOME / TMPDIR / TMP / TEMP are disallowed in plugin env_from_config / turn_env.
        for forbidden in ("XDG_CACHE_HOME", "XDG_CONFIG_HOME", "TMPDIR", "TMP", "TEMP"):
            self.assertIn(forbidden, plugin_manifest.DISALLOWED_PLUGIN_ENV_NAMES)

        # 2) P1-6: commit_uninstall keeps stage_dir alive until AFTER _cleanup_plugin_runtime_files finishes.
        mf_u = make_plugin_manifest("order-plug", "1.0.0")
        pkg, sha, sz = build_tar_package(self.site / "order-plug-1.0.0.tar.gz", mf_u)
        idx = self.site / "order-index.json"
        write_static_index(idx, "order-mkt", "official", [{
            "id": "order-plug",
            "manifest": mf_u,
            "packages": [{"platforms": ["any"], "url": pkg.as_uri(), "sha256": sha, "size_bytes": sz}],
        }])
        plugin_market.add_market_source(self.paths, "order-mkt", idx.as_uri(), trust_tier="official")
        plugin_market.refresh_all_markets(self.paths, market_id="order-mkt", include_official=False)
        plan = plugin_market.preview_install(self.paths, "order-plug", market_id="order-mkt", include_official=False)
        plugin_market.commit_install(self.paths, plan["plan_id"], plan["plan_hash"], install_deps=False)

        stage_alive_during_cleanup: list[bool] = []
        real_cleanup = plugin_market.cleanup_plugin_runtime_files

        def spy_cleanup(paths, pid):
            markers = list(paths.staging_dir.glob("uninstall-*")) if paths.staging_dir.is_dir() else []
            stage_alive_during_cleanup.append(any((m / "uninstall.json").is_file() for m in markers))
            return real_cleanup(paths, pid)

        with mock.patch.object(plugin_market, "cleanup_plugin_runtime_files", side_effect=spy_cleanup):
            plugin_market.uninstall_plugin(self.paths, "order-plug", keep_data=True)
        self.assertEqual(stage_alive_during_cleanup, [True], "stage_dir must remain until after runtime cleanup")

        # 3) P1-11: node_cli npm ci receives host-local npm_config_cache / XDG_CACHE_HOME / TMPDIR.
        node_dir = self.root / "node-plug"
        node_dir.mkdir()
        (node_dir / "package.json").write_text('{"name":"node-plug","version":"1.0.0"}\n', encoding="utf-8")
        (node_dir / "package-lock.json").write_text('{"name":"node-plug","lockfileVersion":3}\n', encoding="utf-8")
        (node_dir / "index.js").write_text("console.log('ok')\n", encoding="utf-8")
        node_mf = make_plugin_manifest("node-plug", "1.0.0")
        node_mf["runtime"] = {"kind": "node_cli", "entry": ["node", "index.js"], "activation": "on_call"}
        node_mf["contributes"] = {"connector": {"id": "node-plug", "capabilities": ["status"]}}
        (node_dir / "covey-plugin.json").write_text(json.dumps(node_mf, ensure_ascii=False), encoding="utf-8")
        manifest = plugin_manifest.load_manifest(node_dir)
        npm_envs: list[dict[str, str]] = []

        def fake_npm(cmd, **kwargs):
            npm_envs.append(dict(kwargs.get("env") or {}))
            return mock.Mock(returncode=0, stdout="", stderr="")

        with mock.patch.object(plugin_market.shutil, "which", return_value="/usr/bin/npm"), \
                mock.patch.object(plugin_market.subprocess, "run", side_effect=fake_npm):
            plugin_market._prepare_runtime(self.paths.plugin_install_root("node-plug"), node_dir, manifest,
                                           data_home=self.paths.data_home)
        self.assertEqual(len(npm_envs), 1)
        npm_cache = local_paths.core_cache_dir(self.paths.data_home, "npm", probe_write=False)
        self.addCleanup(shutil.rmtree, npm_cache.parent, ignore_errors=True)
        self.assertEqual(npm_envs[0].get("npm_config_cache"), str(npm_cache))
        self.assertIn("deploy-tmp", npm_envs[0].get("TMPDIR", ""))

        # 4) Concurrent _runtime_install_env calls get distinct TMPDIRs (exiting A must not delete B's),
        #    and full-disk prepared_deploy_tmpdir failure degrades to None instead of raising raw OSError.
        with plugin_market._runtime_install_env(self.paths.data_home, "plugin-venv", "a") as env_a:
            with plugin_market._runtime_install_env(self.paths.data_home, "plugin-venv", "b") as env_b:
                self.assertIsNotNone(env_a)
                self.assertIsNotNone(env_b)
                self.assertNotEqual(env_a["TMPDIR"], env_b["TMPDIR"])
                dir_b = Path(env_b["TMPDIR"])
                self.assertTrue(dir_b.is_dir())
            # Exited B first; A's dir must still exist while inside A.
            self.assertTrue(Path(env_a["TMPDIR"]).is_dir())

        with mock.patch.object(local_paths, "prepared_deploy_tmpdir", side_effect=OSError("disk full")):
            with plugin_market._runtime_install_env(self.paths.data_home, "plugin-venv", "full") as degraded:
                self.assertIsNone(degraded)

        # 5) load_manifest rejects disallowed TMPDIR / XDG_CACHE_HOME in env_from_config end-to-end.
        bad_dir = self.root / "bad-env-plug"
        bad_dir.mkdir()
        bad_mf = make_plugin_manifest("bad-env-plug", "1.0.0")
        bad_mf["configuration"] = {"properties": {"custom_tmp": {"type": "string"}}}
        bad_mf["contributes"] = {
            "quota_source": {
                "id": "bad-quota",
                "command": "python3",
                "args": ["-c", "print('{}')"],
                "env_from_config": {"TMPDIR": "custom_tmp"},
            }
        }
        (bad_dir / "covey-plugin.json").write_text(json.dumps(bad_mf, ensure_ascii=False), encoding="utf-8")
        with self.assertRaises(plugin_manifest.ManifestError):
            plugin_manifest.load_manifest(bad_dir)


tearDownModule = local_dirs.check


if __name__ == "__main__":
    unittest.main()
