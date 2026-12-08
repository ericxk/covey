"""Tests for plugin developer workflow (new/validate/test/dev-install) and legacy migration (migrate-legacy)."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from support import REPO
from covey.core import plugin_store
from covey.service import plugin_dev, plugin_migrate, plugins


class PluginDevWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.data_home = self.root / "data"
        self.paths = plugin_store.resolve_paths(data_home=self.data_home)

    def test_all_four_templates_scaffold_validate_and_pass_isolated_tests(self) -> None:
        for template in plugin_dev.TEMPLATES:
            pid = f"demo-{template}"
            with self.subTest(template=template):
                created = plugin_dev.scaffold_plugin(pid, template=template, target_parent=self.root / "plugins")
                self.assertTrue(created["ok"])
                plugin_dir = Path(created["path"])
                self.assertTrue((plugin_dir / "covey-plugin.json").is_file())
                self.assertTrue((plugin_dir / "README.md").is_file())
                self.assertTrue((plugin_dir / "tests" / "test_smoke.py").is_file())

                validated = plugin_dev.validate_plugin(plugin_dir)
                self.assertTrue(validated["ok"], validated)
                self.assertEqual(validated["errors"], [])
                self.assertIsNotNone(validated["package"])
                self.assertGreater(validated["package"]["size_bytes"], 0)

                tested = plugin_dev.run_plugin_tests(plugin_dir)
                self.assertTrue(tested["ok"], tested["output"])
                self.assertEqual(tested["returncode"], 0)

    def test_scaffold_rejects_bad_id_and_refuses_overwrite_without_force(self) -> None:
        with self.assertRaisesRegex(ValueError, "插件 ID 不合法"):
            plugin_dev.scaffold_plugin("Bad_ID", target_parent=self.root)
        with self.assertRaisesRegex(ValueError, "不支持的模板"):
            plugin_dev.scaffold_plugin("demo-ok", template="unknown", target_parent=self.root)

        created = plugin_dev.scaffold_plugin("demo-tool", template="tool", target_parent=self.root)
        with self.assertRaisesRegex(ValueError, "已存在且非空"):
            plugin_dev.scaffold_plugin("demo-tool", template="tool", target_parent=self.root)
        overwritten = plugin_dev.scaffold_plugin("demo-tool", template="connector", target_parent=self.root, force=True)
        self.assertTrue(overwritten["ok"])
        self.assertEqual(Path(overwritten["path"]), Path(created["path"]))

    def test_validate_catches_core_extension_and_cross_plugin_imports_and_symlinks(self) -> None:
        repo_sim = self.root / "repo"
        sibling_ext = repo_sim / "extensions" / "host_only_ext"
        sibling_ext.mkdir(parents=True)
        (sibling_ext / "manifest.py").write_text("HARNESSES = {}\n", encoding="utf-8")

        created = plugin_dev.scaffold_plugin("bad-imports", template="tool", target_parent=repo_sim / "plugins")
        pdir = Path(created["path"])
        # Same-named local helper must remain allowed.
        (pdir / "src" / "local_helper.py").write_text("VALUE = 1\n", encoding="utf-8")
        (pdir / "src" / "violations.py").write_text(
            "import covey\n"
            "from covey.core import paths\n"
            "import extensions\n"
            "import host_only_ext\n"
            "from plugins.other_plugin import helper\n"
            "import importlib\n"
            "importlib.import_module('covey.core.env')\n"
            "__import__('covey.service.plugins')\n"
            "from ...outside import secret\n"
            "import local_helper\n",
            encoding="utf-8",
        )
        res = plugin_dev.validate_plugin(pdir)
        self.assertFalse(res["ok"])
        joined = "\n".join(res["errors"])
        self.assertIn("covey", joined)
        self.assertIn("extensions", joined)
        self.assertIn("host_only_ext", joined)
        self.assertIn("plugins.other_plugin", joined)
        self.assertIn("动态导入", joined)
        self.assertIn("相对导入越出插件根目录", joined)
        self.assertNotIn("local_helper", joined)

        # Symlink inside plugin directory fails round-trip packaging check.
        (pdir / "src" / "violations.py").unlink()
        outside = self.root / "outside.txt"
        outside.write_text("hi", encoding="utf-8")
        (pdir / "src" / "link.txt").symlink_to(outside)
        res_sym = plugin_dev.validate_plugin(pdir)
        self.assertFalse(res_sym["ok"])
        self.assertIn("符号链接", "\n".join(res_sym["errors"]))

    def test_validate_official_wechat_plugin_passes(self) -> None:
        res = plugin_dev.validate_plugin(REPO / "plugins" / "wechat-ilink")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["plugin_id"], "wechat-ilink")
        self.assertIsNotNone(res["package"])

    def test_run_plugin_tests_fails_cleanly_when_missing_or_failing(self) -> None:
        created = plugin_dev.scaffold_plugin("demo-missing-tests", template="tool", target_parent=self.root)
        pdir = Path(created["path"])
        (pdir / "tests" / "test_smoke.py").unlink()
        missing = plugin_dev.run_plugin_tests(pdir)
        self.assertFalse(missing["ok"])
        self.assertIn("未找到可执行的单测文件", missing["message"])

        (pdir / "tests" / "test_fail.py").write_text(
            "import unittest\nclass F(unittest.TestCase):\n    def test_bad(self): self.fail('boom')\n",
            encoding="utf-8",
        )
        failed = plugin_dev.run_plugin_tests(pdir)
        self.assertFalse(failed["ok"])
        self.assertNotEqual(failed["returncode"], 0)
        self.assertIn("boom", failed["output"])

    def test_dev_install_validates_installs_locally_and_keeps_source_clean(self) -> None:
        created = plugin_dev.scaffold_plugin("local-demo", template="tool", target_parent=self.root / "src-plugins")
        pdir = Path(created["path"])
        before_files = sorted(p.relative_to(pdir).as_posix() for p in pdir.rglob("*"))

        dry = plugin_dev.dev_install_plugin(self.paths, pdir, dry_run=True)
        self.assertTrue(dry["ok"])
        self.assertTrue(dry["dry_run"])
        self.assertIsNone(plugin_store.get_installed(self.paths, "local-demo"))

        done = plugin_dev.dev_install_plugin(self.paths, pdir, dry_run=False)
        self.assertTrue(done["ok"], done)
        rec = plugin_store.get_installed(self.paths, "local-demo")
        self.assertIsNotNone(rec)
        self.assertEqual(rec["source"], "local")
        self.assertTrue(rec["enabled"])
        self.assertTrue((self.paths.active_skills_dir / "local-demo-local-demo").is_symlink())

        # Source repo remains untouched.
        after_files = sorted(p.relative_to(pdir).as_posix() for p in pdir.rglob("*"))
        self.assertEqual(before_files, after_files)

        # Validation failure blocks dev-install without altering registry.
        (pdir / "src" / "bad.py").write_text("import covey\n", encoding="utf-8")
        blocked = plugin_dev.dev_install_plugin(self.paths, pdir, dry_run=False)
        self.assertFalse(blocked["ok"])
        self.assertIn("校验未通过", blocked["message"])


class LegacyMigrationTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.data_home = self.root / "data"
        self.paths = plugin_store.resolve_paths(data_home=self.data_home)

    def _install_tool_plugin(self, plugin_id: str, extra_migration: dict | None = None) -> Path:
        created = plugin_dev.scaffold_plugin(plugin_id, template="tool", target_parent=self.root / "src")
        pdir = Path(created["path"])
        if extra_migration is not None:
            (pdir / plugin_migrate.PLUGIN_MIGRATION_FILE).write_text(
                json.dumps(extra_migration, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        done = plugin_dev.dev_install_plugin(self.paths, pdir)
        self.assertTrue(done["ok"], done)
        return Path(done["installed_dir"])

    def test_migrate_legacy_detects_duplicate_skills_and_declared_paths_with_reversible_backup(self) -> None:
        self._install_tool_plugin(
            "sample-tool",
            extra_migration={
                "schema_version": 1,
                "skills": ["legacy-only-skill"],
                "paths": [
                    {"path": "~/.local/share/legacy-tool", "label": "旧手工数据目录"},
                    {"path": "${data_home}/tools/legacy-tool", "label": "旧数据根工具目录"},
                ],
            },
        )
        # Create manual duplicates across Harness skill dirs and declared legacy paths.
        claude_dup = self.home / ".claude" / "skills" / "sample-tool"
        claude_dup.mkdir(parents=True)
        (claude_dup / "SKILL.md").write_text("old copy", encoding="utf-8")

        codex_dup = self.home / ".codex" / "skills" / "sample-tool"
        codex_dup.mkdir(parents=True)
        (codex_dup / "SKILL.md").write_text("old copy", encoding="utf-8")

        legacy_skill = self.home / ".claude" / "skills" / "legacy-only-skill"
        legacy_skill.mkdir(parents=True)
        (legacy_skill / "SKILL.md").write_text("legacy", encoding="utf-8")

        # Managed symlink pointing into <data_home>/plugins/ must NOT be flagged.
        managed_link = self.home / ".gemini" / "skills" / "sample-tool"
        managed_link.parent.mkdir(parents=True)
        managed_link.symlink_to(self.paths.active_skills_dir / "sample-tool-sample-tool")

        # External non-managed symlink should be unlinked without deleting its target.
        ext_target = self.root / "keep-me"
        ext_target.mkdir()
        (ext_target / "SKILL.md").write_text("external", encoding="utf-8")
        agents_link = self.home / ".agents" / "skills" / "sample-tool"
        agents_link.parent.mkdir(parents=True)
        agents_link.symlink_to(ext_target)

        old_share = self.home / ".local" / "share" / "legacy-tool"
        old_share.mkdir(parents=True)
        (old_share / "run.py").write_text("print(1)\n", encoding="utf-8")

        old_data_tool = self.data_home / "tools" / "legacy-tool"
        old_data_tool.mkdir(parents=True)
        (old_data_tool / "state.txt").write_text("keep", encoding="utf-8")

        # Dry-run lists all 6 items without touching disk.
        preview = plugin_migrate.plan_legacy_migration(
            self.paths, home_dir=self.home, environ={"COVEY_EXTENSIONS": ""},
        )
        self.assertTrue(preview["ok"])
        self.assertTrue(preview["has_changes"])
        found_paths = {item["path"] for item in preview["items"]}
        self.assertEqual(
            found_paths,
            {
                str(claude_dup),
                str(codex_dup),
                str(legacy_skill),
                str(agents_link),
                str(old_share),
                str(old_data_tool),
            },
        )
        self.assertNotIn(str(managed_link), found_paths)
        self.assertTrue(claude_dup.exists() and old_share.exists())

        # Apply moves real directories into reversible backup and removes non-managed symlink safely.
        applied = plugin_migrate.apply_legacy_migration(
            self.paths, home_dir=self.home, environ={"COVEY_EXTENSIONS": ""},
        )
        self.assertTrue(applied["ok"])
        self.assertTrue(applied["changed"])
        self.assertEqual(len(applied["moved"]), 6)
        self.assertEqual(applied["skipped"], [])
        self.assertFalse(claude_dup.exists() or codex_dup.exists() or legacy_skill.exists())
        self.assertFalse(old_share.exists() or old_data_tool.exists() or os.path.lexists(agents_link))
        self.assertTrue(managed_link.is_symlink())
        self.assertTrue((ext_target / "SKILL.md").is_file())

        backup_dir = Path(applied["backup_dir"])
        manifest = json.loads((backup_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(len(manifest["moved"]), 6)
        self.assertTrue((backup_dir / "home" / ".local" / "share" / "legacy-tool" / "run.py").is_file())
        self.assertTrue((backup_dir / "data" / "tools" / "legacy-tool" / "state.txt").is_file())

        # Running again is idempotent.
        again = plugin_migrate.apply_legacy_migration(
            self.paths, home_dir=self.home, environ={"COVEY_EXTENSIONS": ""},
        )
        self.assertFalse(again["changed"])

    def test_migrate_legacy_skips_in_use_paths_and_reports_process_hints_and_rejects_escape(self) -> None:
        bad_manifest = self.root / "bad.json"
        bad_manifest.write_text(json.dumps({"paths": ["/etc/passwd"]}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "仅允许以 ~/ 或"):
            plugin_migrate.plan_legacy_migration(
                self.paths, home_dir=self.home, manifests=[bad_manifest], environ={"COVEY_EXTENSIONS": ""},
            )

        escape_manifest = self.root / "escape.json"
        escape_manifest.write_text(json.dumps({"paths": ["~/../outside"]}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "禁止越界"):
            plugin_migrate.plan_legacy_migration(
                self.paths, home_dir=self.home, manifests=[escape_manifest], environ={"COVEY_EXTENSIONS": ""},
            )

        held_dir = self.home / ".local" / "share" / "busy-tool"
        held_dir.mkdir(parents=True)
        held_file = held_dir / "active.txt"
        held_file.write_text("busy", encoding="utf-8")

        marker_proc = subprocess.Popen(
            [sys.executable, "-B", "-c", "import time; time.sleep(30)", "unique-legacy-daemon-marker"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(lambda: (marker_proc.terminate(), marker_proc.wait(timeout=5)))

        good_manifest = self.root / "good.json"
        good_manifest.write_text(
            json.dumps({
                "id": "custom-rule",
                "paths": [{"path": "~/.local/share/busy-tool", "label": "运行中目录"}],
                "process_hints": [{"pattern": "unique-legacy-daemon-marker", "note": "旧守护进程仍在运行"}],
            }),
            encoding="utf-8",
        )
        with held_file.open("r", encoding="utf-8"):
            applied = plugin_migrate.apply_legacy_migration(
                self.paths, home_dir=self.home, manifests=[good_manifest], environ={"COVEY_EXTENSIONS": ""},
            )
        self.assertTrue(applied["ok"])
        self.assertFalse(applied["changed"])
        self.assertEqual(len(applied["skipped"]), 1)
        self.assertTrue(held_file.exists())
        self.assertTrue(any("旧守护进程仍在运行" in w for w in applied["warnings"]), applied["warnings"])

    def test_cli_end_to_end_subcommands(self) -> None:
        env = {"COVEY_DATA_HOME": str(self.data_home), "COVEY_EXTENSIONS": ""}

        def run_cli(*argv: str) -> tuple[int, str]:
            buf = io.StringIO()
            with mock.patch.dict(os.environ, env, clear=False), \
                    mock.patch.object(plugins, "_adopt_locks", return_value=""), \
                    redirect_stdout(buf):
                code = plugins.main(list(argv))
            return code, buf.getvalue()

        code, out = run_cli("new", "cli-tool", "--template", "tool", "--dir", str(self.root / "p"), "--json")
        self.assertEqual(code, 0, out)
        plugin_dir = Path(json.loads(out)["path"])

        code, out = run_cli("validate", str(plugin_dir), "--json")
        self.assertEqual(code, 0, out)
        self.assertTrue(json.loads(out)["ok"])

        code, out = run_cli("test", str(plugin_dir), "--json")
        self.assertEqual(code, 0, out)
        self.assertTrue(json.loads(out)["ok"])

        code, out = run_cli("dev-install", str(plugin_dir), "--json")
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out)["plugin_id"], "cli-tool")

        dup = self.home / ".claude" / "skills" / "cli-tool"
        dup.mkdir(parents=True)
        (dup / "SKILL.md").write_text("old", encoding="utf-8")

        code, out = run_cli("migrate-legacy", "--dry-run", "--apply", "--json")
        self.assertEqual(code, 2)

        code, out = run_cli("migrate-legacy", "--dry-run", "--home", str(self.home), "--json")
        self.assertEqual(code, 0, out)
        self.assertEqual(len(json.loads(out)["items"]), 1)
        self.assertTrue(dup.exists())

        code, out = run_cli("migrate-legacy", "--apply", "--home", str(self.home), "--json")
        self.assertEqual(code, 0, out)
        self.assertTrue(json.loads(out)["changed"])
        self.assertFalse(dup.exists())


if __name__ == "__main__":
    unittest.main()
