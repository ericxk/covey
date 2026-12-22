"""Tests for real Claude model version display, Codex semantic & 5-Harness fingerprints,
service restart env scrubbing, and stale model override warnings in doctor and web settings."""
from __future__ import annotations

import json
import os
import shlex
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import local_dirs, make_context

from covey.app import launch_models
from covey.backends.acp.bridge import AcpBackend
from covey.backends.agy.bridge import AntigravityBackend
from covey.backends.claude import models as claude_models
from covey.backends.claude.bridge import ClaudeBackend
from covey.backends.codex.bridge import CodexBackend
from covey.backends.dsh.bridge import DshBackend
from covey.core import acp_agents, local_paths, model_names, model_settings
from covey.core.state import write_json
from covey.service import doctor, doctor_words, manager


class RealVersionDisplayTest(unittest.TestCase):
    """Unoverridden Claude tier aliases show real version numbers from description/resolvedModel."""

    def test_normalize_catalog_enriches_unversioned_display_names(self):
        info = {
            "models": [
                {
                    "value": "default",
                    "resolvedModel": "claude-opus-5-6",
                    "displayName": "Default (recommended)",
                    "description": "Use the default model (currently Opus 5.6) · $4/$20 per Mtok",
                    "supportsEffort": True,
                    "supportedEffortLevels": ["low", "high", "xhigh", "max"],
                },
                {
                    "value": "opus",
                    "resolvedModel": "claude-opus-5-6",
                    "displayName": "Opus",
                    "description": "Opus 5.6 · Most capable for complex work",
                    "supportsEffort": True,
                    "supportedEffortLevels": ["low", "high", "xhigh", "max"],
                },
                {
                    "value": "sonnet",
                    "resolvedModel": "claude-sonnet-5-6",
                    "displayName": "Sonnet",
                    "description": "Sonnet 5.6 · Best for everyday tasks",
                    "supportsEffort": True,
                    "supportedEffortLevels": ["low", "high", "xhigh", "max"],
                },
                {
                    "value": "claude-fable-5-1[1m]",
                    "resolvedModel": "claude-fable-5-1",
                    "displayName": "Fable",
                    "description": "Fable 5.1 · Most capable for your hardest tasks",
                    "supportsEffort": True,
                    "supportedEffortLevels": ["low", "high"],
                },
                {
                    "value": "haiku",
                    "resolvedModel": "claude-haiku-5-10",
                    "displayName": "Haiku",
                    "description": "Fastest model for quick tasks",
                    "supportsEffort": False,
                    "supportedEffortLevels": [],
                },
                {
                    "value": "opus-1m",
                    "resolvedModel": "claude-opus-5-6[1m]",
                    "displayName": "Opus (1M context)",
                    "description": "Opus 5.6 (1M context) · Long context work",
                    "supportsEffort": True,
                    "supportedEffortLevels": ["high"],
                },
                {
                    "value": "fable",
                    "resolvedModel": "claude-fable-5-2",
                    "displayName": "Fable 5.2",
                    "description": "Custom Fable model (claude-fable-5-2)",
                    "supportsEffort": True,
                    "supportedEffortLevels": ["high"],
                },
            ]
        }
        catalog = claude_models.normalize_catalog(info)
        self.assertEqual(catalog["default"]["display_name"], "Default (recommended)")
        self.assertEqual(catalog["opus"]["display_name"], "Opus 5.6")
        self.assertEqual(catalog["opus"]["resolved_model"], "claude-opus-5-6")
        self.assertFalse(catalog["opus"].get("override_pinned", False))
        self.assertEqual(catalog["sonnet"]["display_name"], "Sonnet 5.6")
        self.assertEqual(catalog["claude-fable-5-1[1m]"]["display_name"], "Fable 5.1")
        self.assertEqual(catalog["haiku"]["display_name"], "Haiku 5.10")
        self.assertEqual(catalog["opus-1m"]["display_name"], "Opus 5.6 (1M context)")
        self.assertEqual(catalog["fable"]["display_name"], "Fable 5.2")
        self.assertTrue(catalog["fable"].get("override_pinned"))

    def test_model_name_handles_two_digit_minor_and_eight_digit_date(self):
        self.assertEqual(model_names.model_name("claude-opus-5-10"), "Opus 5.10")
        self.assertEqual(model_names.model_name("claude-haiku-4-5-20251001"), "Haiku 4.5")
        self.assertEqual(model_names.model_name("claude-fable-5-2"), "Fable 5.2")

    def test_launch_models_refresh_and_available_models_preserve_real_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ctx = make_context(root, backend_cmd=["claude"])
            catalog = claude_models.normalize_catalog({
                "models": [
                    {
                        "value": "opus",
                        "resolvedModel": "claude-opus-5-6",
                        "displayName": "Opus",
                        "description": "Opus 5.6 · Complex work",
                        "supportsEffort": True,
                        "supportedEffortLevels": ["low", "high"],
                    },
                    {
                        "value": "fable",
                        "resolvedModel": "claude-fable-5-2",
                        "displayName": "Fable 5.2",
                        "description": "Custom Fable model (claude-fable-5-2)",
                        "supportsEffort": True,
                        "supportedEffortLevels": ["high"],
                    },
                ]
            })
            backend = SimpleNamespace(
                refresh_model_catalog=lambda _ctx: catalog,
                model_catalog=lambda _ctx, refresh=False: catalog,
                available_models=lambda _ctx: catalog,
                default_model="",
                work_modes=(),
            )
            spec = SimpleNamespace(name="claude", title="Claude Code")
            app = SimpleNamespace(
                spec=spec,
                backend=backend,
                models=SimpleNamespace(backend_model_catalog=lambda _ctx: catalog),
                harness=SimpleNamespace(context=ctx),
                default_model="",
                default_effort="high",
            )
            launch_models.refresh_catalog(app, ctx)
            saved = json.loads(local_paths.state_cache_file(ctx.state_dir, "launch-models", "claude.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["models"]["opus"]["display_name"], "Opus 5.6")
            self.assertEqual(saved["models"]["opus"]["resolved_model"], "claude-opus-5-6")
            self.assertTrue(saved["models"]["fable"]["override_pinned"])
            topics = SimpleNamespace(apps={"claude": app})
            available = launch_models.available_models(topics, ctx)
            self.assertEqual(available["claude:opus"]["display_name"], "Opus 5.6")
            self.assertEqual(available["claude:opus"]["label"], "Claude Code · Opus 5.6")
            self.assertEqual(launch_models.shown_model(ctx.state_dir, "claude", "claude-opus-5-10"), "Opus 5.10")


class FingerprintConsistencyTest(unittest.TestCase):
    """Codex semantic fingerprint ignores fetched_at churn; all 5 Harnesses track real commands."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=os.environ.get("BRIDGE_TEST_EXEC_TMPDIR") or None)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_codex_semantic_fingerprint_ignores_fetched_at_and_tracks_models(self):
        cache = self.root / "models_cache.json"
        base = {
            "client_version": "0.172.0",
            "fetched_at": "2026-12-22T08:00:00Z",
            "etag": "etag-1",
            "models": [
                {
                    "slug": "gpt-6",
                    "visibility": "list",
                    "display_name": "GPT-6",
                    "default_reasoning_level": "high",
                    "supported_reasoning_levels": [{"effort": "low"}, {"effort": "high"}],
                },
                {
                    "slug": "internal-hidden",
                    "visibility": "hide",
                    "display_name": "Hidden",
                },
            ],
        }
        write_json(cache, base)
        fp1 = model_settings.codex_cache_fingerprint(self.root)
        self.assertIsNotNone(fp1)

        # Rewrite fetched_at + etag + hidden model with a different file size & mtime: semantic fp stays identical.
        churned = {
            **base,
            "fetched_at": "2026-12-22T08:05:12.999999Z",
            "etag": "etag-2-longer",
            "models": [base["models"][0], {**base["models"][1], "display_name": "Hidden Updated"}],
        }
        write_json(cache, churned)
        os.utime(cache, ns=(time.time_ns() + 5_000_000_000, time.time_ns() + 5_000_000_000))
        fp2 = model_settings.codex_cache_fingerprint(self.root)
        self.assertEqual(fp1, fp2, "fetched_at churn must not trigger early refresh")

        # Adding a visible model or new reasoning level changes semantic fp immediately.
        added = {
            **churned,
            "models": [
                base["models"][0],
                {
                    "slug": "gpt-6.5",
                    "visibility": "list",
                    "display_name": "GPT-6.5",
                    "default_reasoning_level": "max",
                    "supported_reasoning_levels": [{"effort": "high"}, {"effort": "max"}],
                },
            ],
        }
        write_json(cache, added)
        os.utime(cache, ns=(time.time_ns() + 10_000_000_000, time.time_ns() + 10_000_000_000))
        fp3 = model_settings.codex_cache_fingerprint(self.root)
        self.assertNotEqual(fp2, fp3)

    def test_command_fingerprint_tracks_custom_binary_and_interpreter_script_across_harnesses(self):
        script = self.root / "agent_entry.py"
        models_script = self.root / "models_entry.py"
        wrapper = self.root / "custom-cli"
        script.write_text("# v1\n", encoding="utf-8")
        models_script.write_text("# m1\n", encoding="utf-8")
        wrapper.write_text("#!/bin/sh\necho v1\n", encoding="utf-8")
        wrapper.chmod(0o755)

        fp_before = model_settings.command_fingerprint(["python3", str(script)])
        self.assertIsNotNone(fp_before)
        script.write_text("# v2 with newer models\n", encoding="utf-8")
        os.utime(script, ns=(time.time_ns() + 2_000_000_000, time.time_ns() + 2_000_000_000))
        fp_after = model_settings.command_fingerprint(["python3", str(script)])
        self.assertNotEqual(fp_before, fp_after)

        # Claude, Codex, AGY respect ctx.backend_cmd (not hardcoded binary names).
        ctx = make_context(self.root, backend_cmd=[str(wrapper)])
        claude_fp1 = ClaudeBackend().catalog_fingerprint(ctx)
        codex_fp1 = CodexBackend().catalog_fingerprint(ctx)
        agy_fp1 = AntigravityBackend().catalog_fingerprint(ctx)
        wrapper.write_text("#!/bin/sh\necho v2 upgraded binary\n", encoding="utf-8")
        os.utime(wrapper, ns=(time.time_ns() + 4_000_000_000, time.time_ns() + 4_000_000_000))
        self.assertNotEqual(claude_fp1, ClaudeBackend().catalog_fingerprint(ctx))
        self.assertNotEqual(codex_fp1, CodexBackend().catalog_fingerprint(ctx))
        self.assertNotEqual(agy_fp1, AntigravityBackend().catalog_fingerprint(ctx))

        # ACP tracks script & models_command script changes.
        acp_agents.configure({
            "demo": {
                "display": "Demo",
                "command": ["python3", str(script)],
                "models_command": ["python3", str(models_script)],
            }
        })
        self.addCleanup(acp_agents.configure, None)
        acp_backend = AcpBackend()
        acp_fp1 = acp_backend.catalog_fingerprint(ctx)
        models_script.write_text("# m2 updated catalog script\n", encoding="utf-8")
        os.utime(models_script, ns=(time.time_ns() + 6_000_000_000, time.time_ns() + 6_000_000_000))
        acp_fp2 = acp_backend.catalog_fingerprint(ctx)
        self.assertNotEqual(acp_fp1, acp_fp2)

        # Dsh also exposes catalog_fingerprint cleanly.
        self.assertIsNotNone(DshBackend().catalog_fingerprint(ctx))

    def test_acp_refresh_model_catalog_invalidates_when_models_command_changes(self):
        from covey.backends.acp import bridge as acp_bridge

        script = self.root / "acp_agent.py"
        models_script = self.root / "acp_models.py"
        script.write_text("# agent v1\n", encoding="utf-8")
        models_script.write_text("# models v1\n", encoding="utf-8")
        acp_agents.configure({
            "demo": {
                "display": "Demo",
                "command": ["python3", str(script)],
                "models_command": ["python3", str(models_script)],
            }
        })
        self.addCleanup(acp_agents.configure, None)
        ctx = make_context(self.root, backend_cmd=["python3", str(script)])
        acp_backend = AcpBackend()
        responses = [
            {"m1": {"display_name": "Demo 1", "levels": [], "default": ""}},
            {"m2": {"display_name": "Demo 2", "levels": [], "default": ""}},
        ]
        calls = []

        def fake_probe(agent, _ctx):
            calls.append(agent.name)
            return responses[len(calls) - 1]

        with mock.patch.object(acp_bridge, "probe", side_effect=fake_probe):
            first = acp_backend.refresh_model_catalog(ctx)
            second = acp_backend.refresh_model_catalog(ctx)
            self.assertEqual(len(calls), 1)
            self.assertIn("demo/m1", first)
            self.assertIn("demo/m1", second)

            models_script.write_text("# models v2 with new model\n", encoding="utf-8")
            os.utime(models_script, ns=(time.time_ns() + 8_000_000_000, time.time_ns() + 8_000_000_000))
            third = acp_backend.refresh_model_catalog(ctx)
            self.assertEqual(len(calls), 2)
            self.assertIn("demo/m2", third)


class RestartScrubModelOverridesTest(unittest.TestCase):
    """Manager startup and Bridge restart scrub stale ANTHROPIC_* model override variables."""

    def test_outside_turn_and_service_environment_strip_model_overrides(self):
        dirty = {
            "PATH": "/usr/bin",
            "KEEP_ME": "yes",
            "ANTHROPIC_BASE_URL": "https://upstream.example",
            "ANTHROPIC_AUTH_TOKEN": "dummy-upstream-auth-keep",
            "ANTHROPIC_MODEL": "claude-sonnet-5-5",
            "ANTHROPIC_SMALL_FAST_MODEL": "claude-haiku-4-5-20251001",
            "ANTHROPIC_DEFAULT_OPUS_MODEL": "claude-opus-5-5",
            "ANTHROPIC_DEFAULT_SONNET_MODEL": "claude-sonnet-5-5",
            "ANTHROPIC_DEFAULT_HAIKU_MODEL": "claude-haiku-5-5",
            "ANTHROPIC_DEFAULT_FABLE_MODEL": "claude-fable-5-1",
            "ANTHROPIC_DEFAULT_FUTURE_MODEL": "claude-future-1",
        }
        # Outside a turn: model override vars are still stripped, while upstream URL/token stay.
        cleaned_shell = manager.outside_turn(dirty)
        for var in (
            "ANTHROPIC_MODEL",
            "ANTHROPIC_SMALL_FAST_MODEL",
            "ANTHROPIC_DEFAULT_OPUS_MODEL",
            "ANTHROPIC_DEFAULT_SONNET_MODEL",
            "ANTHROPIC_DEFAULT_HAIKU_MODEL",
            "ANTHROPIC_DEFAULT_FABLE_MODEL",
            "ANTHROPIC_DEFAULT_FUTURE_MODEL",
        ):
            self.assertNotIn(var, cleaned_shell)
        self.assertEqual(cleaned_shell["ANTHROPIC_BASE_URL"], "https://upstream.example")
        self.assertEqual(cleaned_shell["KEEP_ME"], "yes")

        # Inside a turn: loopback relay AND model override vars are all stripped.
        turn_dirty = {**dirty, "COVEY_TASK_DIR": "/absolute/runs/t1", "ANTHROPIC_BASE_URL": "http://127.0.0.1:41234"}
        cleaned_turn = manager.outside_turn(turn_dirty)
        self.assertNotIn("ANTHROPIC_BASE_URL", cleaned_turn)
        self.assertNotIn("ANTHROPIC_DEFAULT_OPUS_MODEL", cleaned_turn)
        self.assertNotIn("ANTHROPIC_MODEL", cleaned_turn)

        # Bridge restart via service_environment strips inherited model overrides from Manager's base env.
        bridge_env = manager.service_environment(dirty, {"PATH": "/usr/local/bin:/usr/bin"})
        self.assertNotIn("ANTHROPIC_MODEL", bridge_env)
        self.assertNotIn("ANTHROPIC_DEFAULT_OPUS_MODEL", bridge_env)
        self.assertNotIn("ANTHROPIC_DEFAULT_SONNET_MODEL", bridge_env)
        self.assertNotIn("ANTHROPIC_SMALL_FAST_MODEL", bridge_env)
        self.assertEqual(bridge_env["ANTHROPIC_BASE_URL"], "https://upstream.example")
        self.assertEqual(bridge_env["COVEY_MANAGED"], "1")

    def test_manager_run_and_boot_launch_strip_model_overrides(self):
        from covey.service import boot

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "svc-root"
            mgr = manager.Manager(root, interval=0.1)
            mgr.stop.set()
            env_dirty = {
                "ANTHROPIC_MODEL": "claude-sonnet-5-5",
                "ANTHROPIC_DEFAULT_OPUS_MODEL": "claude-opus-5-5",
                "ANTHROPIC_BASE_URL": "https://upstream.example",
            }
            with (
                mock.patch.dict(os.environ, env_dirty, clear=False),
                mock.patch.object(manager, "instance_lock", return_value=SimpleNamespace(close=lambda: None)),
                mock.patch.object(manager, "adopt_service_lock_root"),
                mock.patch.object(mgr, "record", return_value=True),
                mock.patch.object(mgr, "health_server"),
                mock.patch.object(manager.signal, "signal"),
            ):
                rc = mgr.run()
                self.assertEqual(rc, 0)
                self.assertFalse("ANTHROPIC_MODEL" in os.environ, "ANTHROPIC_MODEL must be stripped")
                self.assertFalse("ANTHROPIC_DEFAULT_OPUS_MODEL" in os.environ, "ANTHROPIC_DEFAULT_OPUS_MODEL must be stripped")
                self.assertEqual(os.environ.get("ANTHROPIC_BASE_URL"), "https://upstream.example")

        # Boot watchdog fallback env filter excludes model overrides when /proc/1/environ is unreadable.
        self.assertIn("ANTHROPIC_MODEL", boot.LAUNCH)
        self.assertIn("ANTHROPIC_DEFAULT_", boot.LAUNCH)


class ModelOverrideDetectionDoctorAndWebTest(unittest.TestCase):
    """Stale external model overrides surface in doctor and web settings without mutating external files."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=os.environ.get("BRIDGE_TEST_EXEC_TMPDIR") or None)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state = self.root / "state"
        self.state.mkdir(parents=True)
        self.claude_dir = self.root / "claude-cfg"
        self.claude_dir.mkdir(parents=True)
        from covey.core import model_overrides

        # One environment for the whole test. The machine's caches follow HOME and XDG_CACHE_HOME: a model list saved before
        # a test set HOME was looked for elsewhere after it, wherever the temporary directory is on a local disk. And none
        # of the shell's own model pins, which tests/support keeps for the real-model smoke.
        kept = {name: value for name, value in os.environ.items()
                if not model_overrides.is_model_override_env(name) and not name.startswith("XDG_")}
        env = mock.patch.dict(os.environ, {**kept, **local_dirs.own, "HOME": str(self.root),
                                           "CLAUDE_CONFIG_DIR": str(self.claude_dir)}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def test_detects_stale_override_in_settings_json_without_mutating_file(self):
        from covey.core import model_overrides

        settings_file = self.claude_dir / "settings.json"
        original = {
            "env": {
                "ANTHROPIC_DEFAULT_OPUS_MODEL": "claude-opus-5-5",
                "ANTHROPIC_AUTH_TOKEN": "dummy-secret-must-never-leak",
            }
        }
        write_json(settings_file, original)
        before_bytes = settings_file.read_bytes()

        # Saved catalog knows claude-opus-5-6 exists (newer than pinned 5.5).
        write_json(
            local_paths.state_cache_file(self.state, "launch-models", "claude.json", for_write=True),
            {
                "updated_at": time.time(),
                "models": {
                    "opus": {"display_name": "Opus 5.5", "resolved_model": "claude-opus-5-5", "override_pinned": True, "levels": ["high"]},
                    "claude-opus-5-6": {"display_name": "Opus 5.6", "levels": ["high"]},
                },
            },
        )
        found = model_overrides.report(self.state, environ={"HOME": str(self.root), "CLAUDE_CONFIG_DIR": str(self.claude_dir)})
        self.assertIsNotNone(found)
        self.assertEqual(found["status"], "stale")
        self.assertEqual(len(found["items"]), 1)
        item = found["items"][0]
        self.assertEqual(item["tier"], "opus")
        self.assertEqual(item["var"], "ANTHROPIC_DEFAULT_OPUS_MODEL")
        self.assertEqual(item["source"], "claude_settings")
        self.assertEqual(item["pinned_display"], "Opus 5.5")
        self.assertEqual(item["native_display"], "Opus 5.6")
        self.assertTrue(item["stale"])
        self.assertTrue(found["steps"])
        # External file untouched and secrets never leaked.
        self.assertEqual(settings_file.read_bytes(), before_bytes)
        self.assertNotIn("dummy-secret-must-never-leak", json.dumps(found, ensure_ascii=False))

    def test_doctor_row_and_words_report_override_without_degrading_service(self):
        settings_file = self.claude_dir / "settings.json"
        write_json(settings_file, {"env": {"ANTHROPIC_DEFAULT_OPUS_MODEL": "claude-opus-5-5"}})
        write_json(
            local_paths.state_cache_file(self.state, "launch-models", "claude.json", for_write=True),
            {
                "updated_at": time.time(),
                "models": {
                    "opus": {"display_name": "Opus 5.5", "resolved_model": "claude-opus-5-5", "override_pinned": True, "levels": ["high"]},
                    "claude-opus-5-6": {"display_name": "Opus 5.6", "levels": ["high"]},
                },
            },
        )
        manifest = {
            "id": "svc1",
            "state_dir": str(self.state),
            "command": ["python3", "-B", "bin/covey_bridge.py"],
            "environment": {"CLAUDE_CONFIG_DIR": str(self.claude_dir), "HOME": str(self.root)},
            "desired_state": "running",
            "generation": 1,
        }
        row = doctor.model_overrides_row(manifest)
        self.assertIsNotNone(row)
        self.assertEqual(row["status"], "stale")
        rendered = doctor_words.model_overrides_rows(row)
        self.assertEqual(len(rendered), 1)
        mark, what, next_step = rendered[0]
        self.assertEqual(mark, doctor_words.NOTE)
        self.assertIn("Opus 5.5", what)
        self.assertIn("Opus 5.6", what)
        self.assertIn("settings.json", next_step)

    def test_web_settings_config_includes_model_overrides_when_present(self):
        from covey.app.web import web_settings

        settings_file = self.claude_dir / "settings.json"
        write_json(settings_file, {"env": {"ANTHROPIC_DEFAULT_SONNET_MODEL": "claude-sonnet-5-5"}})
        write_json(
            local_paths.state_cache_file(self.state, "launch-models", "claude.json", for_write=True),
            {
                "updated_at": time.time(),
                "models": {
                    "sonnet": {"display_name": "Sonnet 5.5", "resolved_model": "claude-sonnet-5-5", "override_pinned": True, "levels": ["high"]},
                    "claude-sonnet-5-6": {"display_name": "Sonnet 5.6", "levels": ["high"]},
                },
            },
        )
        ws = web_settings.WebSettings(SimpleNamespace(
            state_dir=str(self.state),
            profile="",
            settings=None,
            topics=SimpleNamespace(apps={"claude": SimpleNamespace(spec=SimpleNamespace(name="claude", title="Claude Code"))}, default="claude"),
            runtime=SimpleNamespace(log=lambda *a, **k: None),
            features=(),
        ))
        ctx = SimpleNamespace(state_dir=self.state, default_workdir=self.root)
        with mock.patch.dict(os.environ, {"HOME": str(self.root), "CLAUDE_CONFIG_DIR": str(self.claude_dir)}, clear=False):
            found = ws.model_overrides_view(ctx)
            sources = ws.tab_sources(ctx)[web_settings.CONFIG]
        self.assertIsNotNone(found)
        self.assertEqual(found["status"], "stale")
        self.assertEqual(found["items"][0]["var"], "ANTHROPIC_DEFAULT_SONNET_MODEL")
        self.assertIn(local_paths.state_cache_file(self.state, "native-models", "claude-overrides.json"), sources)
        self.assertIn(settings_file, sources)

    def test_claude_refresh_records_clean_env_baseline_and_reuses_cache(self):
        from covey.core import model_overrides

        cli = self.root / "fake-claude"
        cli.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
        cli.chmod(0o755)
        ctx = make_context(self.root, backend_cmd=[str(cli)])
        backend = ClaudeBackend()
        seen_envs = []

        class FakeProc:
            def __init__(self, argv, probe_ctx, env):
                self.env = dict(env)
                seen_envs.append(dict(env))

            def initialize(self):
                if "ANTHROPIC_DEFAULT_OPUS_MODEL" in self.env:
                    return {
                        "models": [{
                            "value": "opus",
                            "resolvedModel": "claude-opus-5-5",
                            "displayName": "Opus 5.5",
                            "description": "Custom Opus model (claude-opus-5-5)",
                            "supportsEffort": True,
                            "supportedEffortLevels": ["high"],
                        }]
                    }
                return {
                    "models": [{
                        "value": "opus",
                        "resolvedModel": "claude-opus-5-6",
                        "displayName": "Opus",
                        "description": "Opus 5.6 · Complex work",
                        "supportsEffort": True,
                        "supportedEffortLevels": ["high"],
                    }]
                }

            def close(self):
                return True

        dirty_env = {"PATH": "/usr/bin", "ANTHROPIC_DEFAULT_OPUS_MODEL": "claude-opus-5-5"}
        with mock.patch.object(claude_models, "ClaudeProcess", FakeProc):
            claude_models.model_catalog(backend, ctx, dirty_env, refresh=True)
            self.assertEqual(len(seen_envs), 2)
            self.assertIn("ANTHROPIC_DEFAULT_OPUS_MODEL", seen_envs[0])
            self.assertNotIn("ANTHROPIC_DEFAULT_OPUS_MODEL", seen_envs[1])

            # Second refresh with same binary & env reuses cached clean-env baseline (1 process, not 2).
            claude_models.model_catalog(backend, ctx, dirty_env, refresh=True)
            self.assertEqual(len(seen_envs), 3)

        found = model_overrides.report(
            ctx.state_dir,
            environ={"HOME": str(self.root), "CLAUDE_CONFIG_DIR": str(self.claude_dir)},
            bridge_env=dirty_env,
        )
        self.assertIsNotNone(found)
        self.assertEqual(found["status"], "stale")
        self.assertEqual(found["items"][0]["source"], "bridge_env")
        self.assertEqual(found["items"][0]["pinned_display"], "Opus 5.5")
        self.assertEqual(found["items"][0]["native_display"], "Opus 5.6")
        self.assertTrue(any("covey_service.py restart" in step for step in found["steps"]))

    def test_wrapper_only_pin_detected_and_deduplicated_against_settings(self):
        from covey.core import model_overrides

        model_overrides.write_refresh_cache(self.state, {
            "checked_at": time.time(),
            "native_defaults": {"opus": "claude-opus-5-6"},
            "wrapper_pins": {"opus": "claude-opus-5-5"},
        })
        env_clean = {"HOME": str(self.root), "CLAUDE_CONFIG_DIR": str(self.claude_dir)}
        only_wrapper = model_overrides.report(self.state, environ=env_clean)
        self.assertIsNotNone(only_wrapper)
        self.assertEqual(only_wrapper["status"], "stale")
        self.assertEqual(len(only_wrapper["items"]), 1)
        self.assertEqual(only_wrapper["items"][0]["source"], "wrapper")
        self.assertTrue(any("包装脚本" in step for step in only_wrapper["steps"]))

        # Once settings.json explains the opus tier, wrapper entry for opus is deduplicated.
        write_json(self.claude_dir / "settings.json", {"env": {"ANTHROPIC_DEFAULT_OPUS_MODEL": "claude-opus-5-5"}})
        deduped = model_overrides.report(self.state, environ=env_clean)
        self.assertIsNotNone(deduped)
        self.assertEqual(len(deduped["items"]), 1)
        self.assertEqual(deduped["items"][0]["source"], "claude_settings")

    def test_clean_state_returns_none_and_doctor_diagnose_never_degrades_service(self):
        from covey.app.web import web_settings
        from covey.core import model_overrides

        env_clean = {"HOME": str(self.root), "CLAUDE_CONFIG_DIR": str(self.claude_dir)}
        self.assertIsNone(model_overrides.report(self.state, environ=env_clean))
        self.assertEqual(doctor_words.model_overrides_rows(None), [])

        manifest = {
            "id": "svc1",
            "state_dir": str(self.state),
            "command": ["python3", "-B", "bin/covey_bridge.py"],
            "environment": env_clean,
            "desired_state": "stopped",
            "generation": 1,
        }
        self.assertIsNone(doctor.model_overrides_row(manifest))

        ws = web_settings.WebSettings(SimpleNamespace(
            state_dir=str(self.state),
            profile="",
            settings=None,
            topics=SimpleNamespace(apps={"claude": SimpleNamespace(spec=SimpleNamespace(name="claude", title="Claude Code"))}, default="claude"),
            runtime=SimpleNamespace(log=lambda *a, **k: None),
            features=(),
        ))
        ctx = SimpleNamespace(state_dir=self.state, default_workdir=self.root)
        with mock.patch.dict(os.environ, env_clean, clear=False):
            self.assertIsNone(ws.model_overrides_view(ctx))

        # Now add a stale settings.json pin and run full doctor.diagnose() on the service root:
        # model_overrides attaches without flipping status/runtime_status.
        svc_root = self.root / "bridge-services"
        write_json(svc_root / "services" / "svc1.json", manifest)
        write_json(self.claude_dir / "settings.json", {"env": {"ANTHROPIC_DEFAULT_OPUS_MODEL": "claude-opus-5-5"}})
        write_json(
            local_paths.state_cache_file(self.state, "launch-models", "claude.json", for_write=True),
            {
                "updated_at": time.time(),
                "models": {
                    "opus": {"display_name": "Opus 5.5", "resolved_model": "claude-opus-5-5", "override_pinned": True, "levels": ["high"]},
                    "claude-opus-5-6": {"display_name": "Opus 5.6", "levels": ["high"]},
                },
            },
        )
        diag = doctor.diagnose(svc_root, check_events=False)
        self.assertEqual(len(diag["services"]), 1)
        svc_row = diag["services"][0]
        self.assertEqual(svc_row["status"], "stopped")
        self.assertEqual(svc_row["model_overrides"]["status"], "stale")
        rows = doctor_words.service_rows(svc_row, str(self.state), "")
        self.assertTrue(any(mark == doctor_words.NOTE and "Opus 5.5" in what for mark, what, _ in rows))

    def test_real_os_environ_detected_in_extract_doctor_and_web_settings(self):
        from covey.app.web import web_settings
        from covey.core import model_overrides

        write_json(
            local_paths.state_cache_file(self.state, "launch-models", "claude.json", for_write=True),
            {
                "updated_at": time.time(),
                "models": {
                    "opus": {"display_name": "Opus 5.5", "resolved_model": "claude-opus-5-5", "override_pinned": True, "levels": ["high"]},
                    "claude-opus-5-6": {"display_name": "Opus 5.6", "levels": ["high"]},
                },
            },
        )
        manifest = {
            "id": "svc1",
            "state_dir": str(self.state),
            "command": ["python3", "-B", "bin/covey_bridge.py"],
            "environment": {"CLAUDE_CONFIG_DIR": str(self.claude_dir), "HOME": str(self.root)},
            "desired_state": "stopped",
            "generation": 1,
        }
        ws = web_settings.WebSettings(SimpleNamespace(
            state_dir=str(self.state),
            profile="",
            settings=None,
            topics=SimpleNamespace(apps={"claude": SimpleNamespace(spec=SimpleNamespace(name="claude", title="Claude Code"))}, default="claude"),
            runtime=SimpleNamespace(log=lambda *a, **k: None),
            features=(),
        ))
        ctx = SimpleNamespace(state_dir=self.state, default_workdir=self.root)
        env_patch = {
            "HOME": str(self.root),
            "CLAUDE_CONFIG_DIR": str(self.claude_dir),
            "ANTHROPIC_DEFAULT_OPUS_MODEL": "claude-opus-5-5",
        }
        with mock.patch.dict(os.environ, env_patch, clear=False):
            # os.environ is os._Environ (a Mapping, not a dict subclass).
            self.assertFalse(isinstance(os.environ, dict))
            self.assertEqual(
                model_overrides.extract_model_override_env(os.environ),
                {"ANTHROPIC_DEFAULT_OPUS_MODEL": "claude-opus-5-5"},
            )
            self.assertEqual(
                model_overrides._short_path(self.root / ".claude" / "settings.json", os.environ),
                "~/.claude/settings.json",
            )
            row = doctor.model_overrides_row(manifest)
            self.assertIsNotNone(row)
            self.assertEqual(row["status"], "stale")
            self.assertEqual(row["items"][0]["source"], "shell_env")
            self.assertEqual(row["items"][0]["var"], "ANTHROPIC_DEFAULT_OPUS_MODEL")
            self.assertTrue(any("~/.bashrc" in step for step in row["steps"]))

            web_found = ws.model_overrides_view(ctx)
            self.assertIsNotNone(web_found)
            self.assertEqual(web_found["status"], "stale")
            self.assertEqual(web_found["items"][0]["source"], "bridge_env")
            self.assertEqual(web_found["items"][0]["var"], "ANTHROPIC_DEFAULT_OPUS_MODEL")

    def test_shell_os_environ_and_wrapper_cache_coexist_without_mislabeling_wrapper(self):
        from covey.core import model_overrides

        model_overrides.write_refresh_cache(self.state, {
            "checked_at": time.time(),
            "native_defaults": {"opus": "claude-opus-5-6"},
            "wrapper_pins": {"opus": "claude-opus-5-5"},
        })
        write_json(
            local_paths.state_cache_file(self.state, "launch-models", "claude.json", for_write=True),
            {
                "updated_at": time.time(),
                "models": {
                    "opus": {"display_name": "Opus 5.5", "resolved_model": "claude-opus-5-5", "override_pinned": True, "levels": ["high"]},
                    "claude-opus-5-6": {"display_name": "Opus 5.6", "levels": ["high"]},
                },
            },
        )
        manifest = {
            "id": "svc1",
            "state_dir": str(self.state),
            "command": ["python3", "-B", "bin/covey_bridge.py"],
            "environment": {"CLAUDE_CONFIG_DIR": str(self.claude_dir), "HOME": str(self.root)},
            "desired_state": "stopped",
            "generation": 1,
        }
        env_patch = {
            "HOME": str(self.root),
            "CLAUDE_CONFIG_DIR": str(self.claude_dir),
            "ANTHROPIC_DEFAULT_OPUS_MODEL": "claude-opus-5-5",
        }
        with mock.patch.dict(os.environ, env_patch, clear=False):
            direct = model_overrides.report(self.state, environ=os.environ, shell_env=os.environ)
            doc_row = doctor.model_overrides_row(manifest)
        for found in (direct, doc_row):
            self.assertIsNotNone(found)
            self.assertEqual(found["status"], "stale")
            self.assertEqual(len(found["items"]), 1)
            self.assertEqual(found["items"][0]["source"], "shell_env")
            self.assertEqual(found["items"][0]["var"], "ANTHROPIC_DEFAULT_OPUS_MODEL")
            self.assertTrue(any("~/.bashrc" in step for step in found["steps"]))
            self.assertFalse(any("包装脚本" in step for step in found["steps"]))

    def test_web_and_doctor_restart_steps_fill_real_state_dir_with_no_placeholder(self):
        from covey.app.web import web_settings
        from covey.core import model_overrides

        spaced_state = self.root / "my state"
        spaced_state.mkdir(parents=True)
        write_json(
            local_paths.state_cache_file(spaced_state, "launch-models", "claude.json", for_write=True),
            {
                "updated_at": time.time(),
                "models": {
                    "opus": {"display_name": "Opus 5.5", "resolved_model": "claude-opus-5-5", "override_pinned": True, "levels": ["high"]},
                    "claude-opus-5-6": {"display_name": "Opus 5.6", "levels": ["high"]},
                },
            },
        )
        ws = web_settings.WebSettings(SimpleNamespace(
            state_dir=str(spaced_state),
            profile="",
            settings=None,
            topics=SimpleNamespace(apps={"claude": SimpleNamespace(spec=SimpleNamespace(name="claude", title="Claude Code"))}, default="claude"),
            runtime=SimpleNamespace(log=lambda *a, **k: None),
            features=(),
        ))
        ctx = SimpleNamespace(state_dir=spaced_state, default_workdir=self.root)
        env_patch = {
            "HOME": str(self.root),
            "CLAUDE_CONFIG_DIR": str(self.claude_dir),
            "ANTHROPIC_DEFAULT_OPUS_MODEL": "claude-opus-5-5",
        }
        expected_cmd = f"python3 -B bin/covey_service.py restart --state-dir {shlex.quote(str(spaced_state))}"
        with mock.patch.dict(os.environ, env_patch, clear=False):
            web_found = ws.model_overrides_view(ctx)
        self.assertIsNotNone(web_found)
        self.assertFalse(any("<状态目录>" in step for step in web_found["steps"]), web_found["steps"])
        self.assertTrue(any(expected_cmd in step for step in web_found["steps"]), web_found["steps"])

        manifest = {
            "id": "svc1",
            "state_dir": str(spaced_state),
            "command": ["python3", "-B", "bin/covey_bridge.py"],
            "environment": {"CLAUDE_CONFIG_DIR": str(self.claude_dir), "HOME": str(self.root)},
            "desired_state": "running",
            "generation": 1,
        }
        with (
            mock.patch.object(doctor, "is_owned", return_value=True),
            mock.patch.object(
                model_overrides,
                "read_proc_model_overrides",
                side_effect=lambda pid: {"ANTHROPIC_DEFAULT_OPUS_MODEL": "claude-opus-5-5"} if pid == 4242 else {},
            ),
        ):
            doc_row = doctor.model_overrides_row(manifest, identity={"pid": 4242})
        self.assertIsNotNone(doc_row)
        self.assertFalse(any("<状态目录>" in step for step in doc_row["steps"]), doc_row["steps"])
        self.assertTrue(any(expected_cmd in step for step in doc_row["steps"]), doc_row["steps"])
        rendered = doctor_words.model_overrides_rows(doc_row)
        self.assertEqual(len(rendered), 1)
        self.assertNotIn("<状态目录>", rendered[0][2])
        self.assertIn(expected_cmd, rendered[0][2])

        # Even without state_dir, never emit an unreplaced <状态目录> placeholder.
        no_state = model_overrides.report(
            None,
            environ={"HOME": str(self.root), "CLAUDE_CONFIG_DIR": str(self.claude_dir)},
            bridge_env={"ANTHROPIC_MODEL": "claude-opus-5-5"},
        )
        self.assertIsNotNone(no_state)
        self.assertFalse(any("<状态目录>" in step for step in no_state["steps"]), no_state["steps"])


if __name__ == "__main__":
    unittest.main()
