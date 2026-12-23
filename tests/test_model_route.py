"""模型路由单一入口（core/model_route.py）与插件密钥同号折叠（core/same_account.py）及全仓路由替换点回归测试。"""
from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import make_context  # Takes the shell's own login out of the environment too.
from covey.app import availability, launch_models
from covey.app.turns import answer_cards, quota_failure
from covey.app.web import web_rules, web_settings
from covey.backends.agy import accounts as agy_accounts
from covey.backends.agy.bridge import AntigravityBackend
from covey.backends.claude import turn_relay
from covey.backends.claude.bridge import ClaudeBackend
from covey.backends.codex.bridge import CodexBackend
from covey.core import (
    acp_agents,
    butler_settings,
    gateways,
    plugin_gateways,
    providers,
    same_account,
    scheduler_failover,
)
from covey.core.harness import RunInputs, RunRequest
from covey.core.model_route import ModelRoute, agy_account_group, resolve_route

NOW = 1_760_000_000.0


def _plugin_gateway(data_home: Path, name: str = "sealedgw", url: str = "https://sealed.example/v1") -> gateways.Gateway:
    link = plugin_gateways.PluginLink(plugin_id=name, secret_key="api_key", data_home=str(data_home))
    return gateways.parse(
        name,
        {
            "display": "SealedGW",
            "prefix": f"{name}/",
            "base_url": url,
            "protocols": ["anthropic-messages", "openai-responses"],
            "auth_mode": "relay_lazy",
        },
        "",
        plugin=link,
    )


class ModelRouteKindsTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        gateways.configure(None)
        acp_agents.configure(None)
        same_account.forget()
        self.addCleanup(gateways.configure, None)
        self.addCleanup(acp_agents.configure, None)
        self.addCleanup(same_account.forget)

    def test_native_models_and_empty_default_across_harnesses(self):
        claude_default = resolve_route("claude", "")
        self.assertIsInstance(claude_default, ModelRoute)
        self.assertEqual(
            (claude_default.kind, claude_default.bare_model, claude_default.provider_key,
             claude_default.shares_native_account, claude_default.account_group, claude_default.notice),
            ("native", "", "anthropic", True, "", ""),
        )
        codex_native = resolve_route("codex", "gpt-5.4")
        self.assertEqual((codex_native.kind, codex_native.provider_key, codex_native.shares_native_account),
                         ("native", "openai", True))

        # Native catalog entries that happen to contain a slash stay native when listed in native_models.
        slashed = resolve_route("claude", "claude/claude-opus-5", native_models={"claude/claude-opus-5"})
        self.assertEqual((slashed.kind, slashed.provider_key, slashed.shares_native_account),
                         ("native", "anthropic", True))

        # Antigravity native models resolve account_group from state.json overrides, else 3p/gemini heuristic.
        agy_gem = resolve_route("agy", "gemini-4-neon", state_dir=self.root)
        agy_3p = resolve_route("agy", "claude-sonnet-4", state_dir=self.root)
        self.assertEqual((agy_gem.kind, agy_gem.provider_key, agy_gem.account_group, agy_gem.shares_native_account),
                         ("native", "google", "gemini", True))
        self.assertEqual((agy_3p.kind, agy_3p.account_group), ("native", "3p"))

        agy_state = self.root / "agy-accounts" / "state.json"
        agy_state.parent.mkdir(parents=True, exist_ok=True)
        agy_state.write_text(json.dumps({"groups": {"custom-model": "3p"}}), encoding="utf-8")
        custom = resolve_route("agy", "custom-model", state_dir=self.root)
        self.assertEqual(custom.account_group, "3p")

    def test_unified_gateway_and_extension_provider(self):
        ext_gw = gateways.parse(
            "acme",
            {
                "display": "Acme",
                "prefix": "acme/",
                "base_url": "https://acme.example",
                "key_env": "ACME_KEY",
                "protocols": ["openai-responses", "anthropic-messages", "genai"],
            },
            "",
        )
        own_ext = providers.Provider("aster", "claude", "Aster", "aster/", "包装命令", own_login=True)
        ext_only = providers.Provider("extagy", "agy", "ExtAgy", "extagy/", "扩展密钥", own_login=False)
        with mock.patch.object(gateways, "all_gateways", return_value=(ext_gw,)), \
                mock.patch.object(providers, "PROVIDERS", (*providers.PROVIDERS, own_ext, ext_only)):
            r_agy = resolve_route("agy", "acme/gemini-4-neon", state_dir=self.root)
            self.assertEqual(
                (r_agy.kind, r_agy.bare_model, r_agy.provider_key, r_agy.gateway,
                 r_agy.shares_native_account, r_agy.account_group, r_agy.prefix),
                ("gateway", "gemini-4-neon", "gateway:acme", ext_gw, False, "", "acme/"),
            )
            r_own = resolve_route("claude", "aster/claude-opus-4-6")
            self.assertEqual((r_own.kind, r_own.bare_model, r_own.shares_native_account, r_own.gateway),
                             ("gateway", "claude-opus-4-6", True, None))
            r_ext = resolve_route("agy", "extagy/claude-sonnet-4", state_dir=self.root)
            self.assertEqual((r_ext.kind, r_ext.bare_model, r_ext.shares_native_account, r_ext.account_group),
                             ("gateway", "claude-sonnet-4", False, ""))

    def test_dsh_gateway_and_missing_dsh_gateway(self):
        dsh_gw = gateways.parse(
            "dshgw",
            {
                "display": "DshGW",
                "base_url": "https://dsh.example",
                "key_env": "DSH_KEY",
                "harnesses": ["dsh"],
                "protocols": ["anthropic-messages"],
            },
            "",
        )
        with mock.patch.object(gateways, "all_gateways", return_value=(dsh_gw,)):
            r_ok = resolve_route("dsh", "deepseek-v3")
            self.assertEqual(
                (r_ok.kind, r_ok.bare_model, r_ok.gateway, r_ok.provider_key, r_ok.shares_native_account),
                ("dsh_gateway", "deepseek-v3", dsh_gw, "gateway:dshgw", False),
            )
        with mock.patch.object(gateways, "all_gateways", return_value=()):
            r_missing = resolve_route("dsh", "deepseek-v3")
            self.assertEqual((r_missing.kind, r_missing.gateway, r_missing.shares_native_account),
                             ("missing_gateway", None, False))
            self.assertTrue(r_missing.notice)

    def test_turn_relay_and_disabled_turn_relay(self):
        relay = plugin_gateways.TurnRelay(name="hex", plugin_id="hex", display="Hex", prefix="hex/")
        with mock.patch.object(plugin_gateways, "turn_relays", return_value=(relay,)):
            r_relay = resolve_route("claude", "hex/claude-opus-5")
            self.assertEqual(
                (r_relay.kind, r_relay.bare_model, r_relay.provider_key,
                 r_relay.shares_native_account, r_relay.prefix),
                ("turn_relay", "claude-opus-5", "relay:hex", True, "hex/"),
            )
        with mock.patch.object(plugin_gateways, "turn_relays", return_value=()):
            r_gone = resolve_route("claude", "hex/claude-opus-5")
            self.assertEqual((r_gone.kind, r_gone.shares_native_account, r_gone.provider_key),
                             ("missing_gateway", False, "missing:hex"))

    def test_acp_agent_and_unknown_acp_prefix(self):
        acp_agents.configure({"cursor": {"command": ["/bin/echo", "acp"], "display": "Cursor"}})
        r_ok = resolve_route("acp", "cursor/composer-2.5")
        self.assertEqual(
            (r_ok.kind, r_ok.bare_model, r_ok.provider_key, r_ok.shares_native_account, r_ok.prefix),
            ("acp_agent", "composer-2.5", "acp:cursor", False, "cursor/"),
        )
        r_missing = resolve_route("acp", "gone-agent/model-1")
        self.assertEqual((r_missing.kind, r_missing.shares_native_account, r_missing.provider_key),
                         ("missing_gateway", False, "missing:gone-agent"))

    def test_missing_gateway_never_falls_back_to_native(self):
        with mock.patch.object(gateways, "all_gateways", return_value=()):
            route = resolve_route("agy", "gonegw/gemini-4-neon", state_dir=self.root)
        self.assertEqual(
            (route.kind, route.bare_model, route.provider_key, route.gateway,
             route.shares_native_account, route.account_group),
            ("missing_gateway", "gonegw/gemini-4-neon", "missing:gonegw", None, False, ""),
        )
        self.assertIn("gonegw/gemini-4-neon", route.notice)
        self.assertIn("设置 → 插件", route.notice)

    def test_retired_provider_wins_over_everything(self):
        route = resolve_route("codex", "magpie/gpt-5", native_models={"magpie/gpt-5"})
        self.assertEqual(
            (route.kind, route.retired_name, route.shares_native_account, route.account_group),
            ("retired_provider", "Magpie", False, ""),
        )
        self.assertIn("Magpie", route.notice)


class SameAccountPluginSecretTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        same_account.forget()
        self.addCleanup(same_account.forget)

    def test_same_account_reads_plugin_sealed_secret_and_folds_shares_native_account(self):
        gw = _plugin_gateway(self.root)
        (self.root / "settings.json").write_text(
            json.dumps({"env": {
                "ANTHROPIC_BASE_URL": "https://sealed.example/v1/",
                "ANTHROPIC_AUTH_TOKEN": "fake-sealed-token",
            }}),
            encoding="utf-8",
        )
        env = {"CLAUDE_CONFIG_DIR": str(self.root)}
        with mock.patch.object(gateways, "all_gateways", return_value=(gw,)), \
                mock.patch.object(plugin_gateways, "plugin_secret", return_value="fake-sealed-token"):
            self.assertEqual(
                same_account.gateway_login(gw, environ=env, harness="claude"),
                ("https://sealed.example/v1", same_account.digest("fake-sealed-token")),
            )
            self.assertEqual(same_account.folded("claude", env), ("sealedgw",))
            folded_route = resolve_route("claude", "sealedgw/claude-opus-4-6", environ=env)
            self.assertEqual(folded_route.kind, "gateway")
            self.assertTrue(folded_route.shares_native_account)

        with mock.patch.object(gateways, "all_gateways", return_value=(gw,)), \
                mock.patch.object(plugin_gateways, "plugin_secret", return_value="fake-other-token"):
            other_route = resolve_route("claude", "sealedgw/claude-opus-4-6", environ=env)
            self.assertEqual(other_route.kind, "gateway")
            self.assertFalse(other_route.shares_native_account)

    def test_a_key_written_or_cleared_is_seen_by_the_next_full_read_at_once(self):
        """Which gateways are Claude Code's own account is kept FRESH seconds: a plugin's key written or cleared (its
        resolve answers dropped: core/plugin_gateways.py ``resolve_generation``) is seen by the next full read at once,
        no stale fold for the rest of that time."""
        gw = _plugin_gateway(self.root)
        (self.root / "settings.json").write_text(json.dumps({"env": {
            "ANTHROPIC_BASE_URL": "https://sealed.example/v1/", "ANTHROPIC_AUTH_TOKEN": "fake-sealed-token"}}),
            encoding="utf-8")
        env = {key: value for key, value in os.environ.items() if not key.startswith("ANTHROPIC_")}
        with mock.patch.dict(os.environ, {**env, "CLAUDE_CONFIG_DIR": str(self.root)}, clear=True), \
                mock.patch.object(gateways, "all_gateways", return_value=(gw,)), \
                mock.patch.object(plugin_gateways, "plugin_secret", return_value="fake-sealed-token") as secret:
            self.assertEqual(same_account.folded("claude"), ("sealedgw",))
            secret.return_value = "fake-new-token"  # The page wrote another key...
            plugin_gateways.invalidate_resolve_cache("sealedgw")  # ...and dropped what was kept of the plugin.
            self.assertEqual(same_account.folded("claude"), ())
            self.assertEqual(same_account.folded("claude", kept=True), ())

    def test_the_hot_path_drops_the_kept_fold_once_a_key_changed_without_a_full_read(self):
        """``kept`` (the hot path) reads the fold of the last full read at any age, but not across a plugin's key written
        or cleared (``resolve_generation``), a plugin file or a gateway changed: () until the next full read, which no
        hot-path caller makes."""
        gw = _plugin_gateway(self.root)
        (self.root / "settings.json").write_text(json.dumps({"env": {
            "ANTHROPIC_BASE_URL": "https://sealed.example/v1/", "ANTHROPIC_AUTH_TOKEN": "fake-sealed-token"}}),
            encoding="utf-8")
        env = {key: value for key, value in os.environ.items() if not key.startswith("ANTHROPIC_")}
        with mock.patch.dict(os.environ, {**env, "CLAUDE_CONFIG_DIR": str(self.root)}, clear=True), \
                mock.patch.object(gateways, "all_gateways", return_value=(gw,)), \
                mock.patch.object(plugin_gateways, "plugin_secret", return_value="fake-sealed-token"):
            self.assertEqual(same_account.folded("claude"), ("sealedgw",))
            self.assertEqual(same_account.folded("claude", kept=True), ("sealedgw",))
            self.assertTrue(resolve_route("claude", "sealedgw/claude-opus-4-6", kept=True).shares_native_account)
            plugin_gateways.invalidate_resolve_cache("sealedgw")
            with mock.patch.object(same_account, "own_login", side_effect=AssertionError("a full read")):
                self.assertEqual(same_account.folded("claude", kept=True), ())
                self.assertFalse(resolve_route("claude", "sealedgw/claude-opus-4-6", kept=True).shares_native_account)

    def test_same_account_logs_and_returns_none_on_bad_key_file_permissions(self):
        bad_key = self.root / "loose-key"
        bad_key.write_text("fake-key-value", encoding="utf-8")
        os.chmod(bad_key, 0o644)
        gw = gateways.parse(
            "loose",
            {
                "display": "Loose",
                "prefix": "loose/",
                "base_url": "https://loose.example",
                "key_file": str(bad_key),
                "auth_mode": "relay_lazy",
            },
            "",
        )
        with self.assertLogs("covey.core.same_account", "WARNING"):
            self.assertIsNone(same_account.gateway_login(gw, environ={}, harness="claude"))


class CrossEntryRouteConsistencyTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        gateways.configure(None)
        same_account.forget()
        self.addCleanup(gateways.configure, None)
        self.addCleanup(same_account.forget)

    def test_providers_quota_web_rules_and_failover_follow_folded_and_missing_gateway(self):
        gw = _plugin_gateway(self.root)
        own_ext = providers.Provider("aster", "claude", "Aster", "aster/", "包装命令", own_login=True)
        relay = plugin_gateways.TurnRelay(name="hex", plugin_id="hex", display="Hex", prefix="hex/")
        with mock.patch.object(gateways, "all_gateways", return_value=(gw,)), \
                mock.patch.object(same_account, "folded", return_value=("sealedgw",)), \
                mock.patch.object(providers, "PROVIDERS", (*providers.PROVIDERS, own_ext)), \
                mock.patch.object(plugin_gateways, "turn_relays", return_value=(relay,)):
            self.assertTrue(resolve_route("claude", "sealedgw/claude-opus-4-6").shares_native_account)
            self.assertTrue(quota_failure.own_login(SimpleNamespace(model="sealedgw/claude-opus-4-6"), "claude"))
            # Unified gateway pins subagent_model=bare_model in _gateway_turn, so Haiku Explore does not apply even when folded.
            self.assertFalse(web_rules._native_claude("sealedgw/claude-opus-4-6"))
            self.assertTrue(web_rules._native_claude("aster/claude-opus-4-6"))
            self.assertTrue(web_rules._native_claude("hex/claude-opus-4-6"))
            # Folded gateway shares the exact same canonical pool key as native login.
            claude_folded = scheduler_failover.pool_identity(self.root, "claude", "sealedgw/claude-opus-4-6")
            claude_native = scheduler_failover.pool_identity(self.root, "claude", "claude-opus-4-6")
            self.assertTrue(claude_folded["own_login"])
            self.assertEqual(claude_folded["key"], claude_native["key"])
            codex_folded = scheduler_failover.pool_identity(self.root, "codex", "sealedgw/gpt-6")
            codex_native = scheduler_failover.pool_identity(self.root, "codex", "gpt-6")
            self.assertTrue(codex_folded["own_login"])
            self.assertEqual(codex_folded["key"], codex_native["key"])

        with mock.patch.object(gateways, "all_gateways", return_value=()):
            self.assertFalse(quota_failure.own_login(SimpleNamespace(model="gonegw/claude-opus-4-6"), "claude"))
            self.assertFalse(web_rules._native_claude("gonegw/claude-opus-4-6"))
            self.assertFalse(web_rules._native_claude("traex/claude-opus-4-6"))
            missing_pool = scheduler_failover.pool_identity(self.root, "agy", "gonegw/gemini-4-neon")
            self.assertFalse(missing_pool["own_login"])
            self.assertEqual(missing_pool["key"], "missing:gonegw")
            retired_pool = scheduler_failover.pool_identity(self.root, "codex", "magpie/gpt-5")
            self.assertFalse(retired_pool["own_login"])
            self.assertTrue(retired_pool["key"].startswith("retired:"))

    def test_agy_missing_gateway_is_refused_before_its_account_pool_even_with_stale_catalog(self):
        folder = self.root / "launch-models"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "agy.json").write_text(
            json.dumps({"models": {"gonegw/gemini-4-neon": {"display_name": "Neon", "levels": ["high"]}}}),
            encoding="utf-8",
        )
        ctx = make_context(self.root, state_dir=self.root, model="gonegw/gemini-4-neon")
        refusal = {"detail": "Google 额度用完了", "reset_at": NOW + 3600, "group": "gemini"}
        with mock.patch.object(gateways, "all_gateways", return_value=()), \
                mock.patch.object(agy_accounts, "configured", return_value=True), \
                mock.patch.object(agy_accounts, "load", return_value=["主号"]), \
                mock.patch.object(agy_accounts, "held", return_value=True), \
                mock.patch.object(agy_accounts, "refusal", return_value=refusal) as pool:
            self.assertIsNone(AntigravityBackend().start_refusal(ctx))
            for caller, mode in (("task", "preflight"), ("assist", "fast"), ("failover", "preflight")):
                found = availability.evaluate(self.root, "agy", ctx.model, ctx=ctx, backend=AntigravityBackend(),
                                              mode=mode, caller=caller, now=NOW)
                self.assertEqual((found.usable, found.code, found.reason), (False, "model_unavailable", "missing_gateway"))
                self.assertIn("gonegw/gemini-4-neon", found.detail)
            pool.assert_not_called()  # Never Google's account pool for a gateway that is gone.

    def test_availability_isolates_missing_gateway_and_shares_folded_bucket(self):
        gw = _plugin_gateway(self.root)
        obs = [
            {"backend": "claude", "model": "claude-opus-4-6", "status": "failed",
             "error": "quota_exhausted", "checked_at": NOW - 20},
            {"backend": "agy", "model": "gemini-4-neon", "status": "failed",
             "error": "quota_exhausted", "checked_at": NOW - 20},
        ]

        def asked(harness, model, preflight):
            runtime = SimpleNamespace(availability_health={"preflight": preflight, "observations": obs})
            found = availability.evaluate(self.root, harness, model, runtime=runtime, caller="assist", now=NOW)
            return found.code if not found.usable else ""

        preflight = {"claude": {"status": "unavailable", "reason": "authentication"}}
        with mock.patch.object(gateways, "all_gateways", return_value=(gw,)), \
                mock.patch.object(same_account, "folded", return_value=("sealedgw",)):
            # Folded gateway shares native preflight auth and observation bucket.
            self.assertEqual(asked("claude", "sealedgw/claude-opus-4-6", preflight), "authentication_error")
            self.assertEqual(asked("claude", "sealedgw/claude-opus-4-6", {}), "quota_exhausted")
        with mock.patch.object(gateways, "all_gateways", return_value=()):
            # Missing gateway never matches native agy failure bucket: refused as the gateway that is gone.
            found = availability.evaluate(self.root, "agy", "gonegw/gemini-4-neon", caller="assist", now=NOW,
                                          runtime=SimpleNamespace(availability_health={"preflight": {}, "observations": obs}))
            self.assertEqual((found.code, found.reason), ("model_unavailable", "missing_gateway"))

    def test_web_settings_catalog_and_failover_chain_do_not_misclassify_missing_gateway_as_own(self):
        choices = {
            "agy:gonegw/gemini-4-neon": {
                "harness": "agy",
                "title": "Antigravity",
                "provider": "gonegw",
                "provider_title": "GoneGW",
                "display_name": "Neon",
                "levels": ["high"],
                "recommended": "high",
            }
        }
        with mock.patch.object(gateways, "all_gateways", return_value=()):
            cat = web_settings.build_model_catalog(choices)
            self.assertFalse(cat[0]["providers"][0]["own"])

            saved = butler_settings.Settings(
                worker_failover=butler_settings.WorkerFailover(
                    enabled=True,
                    chain=(butler_settings.WorkerRoute(harness="agy", model="gonegw/gemini-4-neon", effort="high"),),
                )
            )
            ws = web_settings.WebSettings(SimpleNamespace(settings=None))
            panel = ws.worker_failover(SimpleNamespace(state_dir=self.root), saved, choices={})
            self.assertEqual(panel["chain"][0]["provider"], "")

    def test_claude_turn_relay_uses_route_for_prefix_and_skips_other_gateways(self):
        cfg = self.root / "relay.json"
        cfg.write_text(json.dumps({"enabled": True, "url": "https://hex.example"}), encoding="utf-8")
        os.chmod(cfg, 0o600)
        relay = plugin_gateways.TurnRelay(
            name="hex",
            plugin_id="hex",
            display="Hex",
            base_url="https://hex.example",
            config_files=(str(cfg),),
            prefix="hex/",
        )
        other_gw = gateways.parse(
            "acme",
            {
                "display": "Acme",
                "prefix": "acme/",
                "base_url": "https://acme.example",
                "key_env": "ACME_KEY",
                "protocols": ["anthropic-messages"],
            },
            "",
        )

        @dataclasses.dataclass(frozen=True)
        class FakeCtx:
            state_dir: Path
            model: str
            options: dict
            device: str = ""

        class FakeServer:
            base_url = "http://127.0.0.1:19991"
            upstream = "https://hex.example"

            def __init__(self, target, **kwargs):
                self.upstream = target

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        @contextlib.contextmanager
        def enter_relay(model):
            ctx = FakeCtx(state_dir=self.root, model=model, options={})
            with mock.patch.object(plugin_gateways, "turn_relays", return_value=(relay,)), \
                    mock.patch.object(gateways, "all_gateways", return_value=(other_gw,)), \
                    mock.patch.object(turn_relay, "Relay", FakeServer):
                with turn_relay.plugin_turn(ctx, {}) as out:
                    yield out

        with enter_relay("hex/claude-opus-5") as (out_ctx, out_env):
            self.assertEqual(out_ctx.model, "claude-opus-5")
            self.assertEqual(out_env[turn_relay.RELAY_ENDPOINT_ENV], "http://127.0.0.1:19991")
        with enter_relay("claude-opus-5") as (out_ctx, out_env):
            self.assertEqual(out_ctx.model, "claude-opus-5")
            self.assertEqual(out_env[turn_relay.RELAY_ENDPOINT_ENV], "http://127.0.0.1:19991")
        with enter_relay("acme/claude-opus-5") as (out_ctx, out_env):
            self.assertEqual(out_ctx.model, "acme/claude-opus-5")
            self.assertNotIn(turn_relay.RELAY_ENDPOINT_ENV, out_env)
        with enter_relay("gonegw/claude-opus-5") as (out_ctx, out_env):
            self.assertEqual(out_ctx.model, "gonegw/claude-opus-5")
            self.assertNotIn(turn_relay.RELAY_ENDPOINT_ENV, out_env)


class ReviewRegressionTest(unittest.TestCase):
    """覆盖独立审查检出的 P0 / P1 / P2 边界回归用例。"""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        gateways.configure(None)
        acp_agents.configure(None)
        same_account.forget()
        self.addCleanup(gateways.configure, None)
        self.addCleanup(acp_agents.configure, None)
        self.addCleanup(same_account.forget)

    def test_codex_handoff_summary_blocks_missing_gateway_and_keeps_native_slashed(self):
        ctx_missing = SimpleNamespace(state_dir=self.root, workdir=self.root, model="gonegw/gpt-5",
                                      effort="high", options={}, device=None)
        with mock.patch.object(gateways, "all_gateways", return_value=()), \
                mock.patch.object(CodexBackend, "account_models", return_value={"openai/gpt-5": {}}), \
                mock.patch("covey.backends.codex.handoff.summarize", return_value=("ok", "")) as summarize:
            text, why = CodexBackend().handoff_summary(ctx_missing, "sess-1", "hi")
            self.assertEqual(text, "")
            self.assertIn("网关已停用", why)
            summarize.assert_not_called()

            ctx_native = SimpleNamespace(state_dir=self.root, workdir=self.root, model="openai/gpt-5",
                                         effort="high", options={}, device=None)
            text2, why2 = CodexBackend().handoff_summary(ctx_native, "sess-1", "hi")
            self.assertEqual((text2, why2), ("ok", ""))
            summarize.assert_called_once()

    def test_a_codex_model_with_a_slash_this_machines_codex_account_lists_is_its_own_wherever_it_is_routed(self):
        """不传 ``native_models`` 时（设置页、换配置、后台目录清理、热路径），Codex 照本机 Codex 账号目录认自己的带斜杠
        模型：不当成缺网关的外部模型标失效或清掉；目录里没有、或藏起来的，照旧算缺网关。"""
        from covey.core import menu_choice

        home = self.root / "codex-home"
        home.mkdir()
        (home / "models_cache.json").write_text(json.dumps({"models": [
            {"slug": "openai/gpt-x", "visibility": "list"}, {"slug": "openai/gpt-hidden", "visibility": "hide"}]}))
        with mock.patch.dict(os.environ, {"CODEX_HOME": str(home)}), \
                mock.patch.object(gateways, "all_gateways", return_value=()):
            own = resolve_route("codex", "openai/gpt-x", kept=True)
            self.assertEqual((own.kind, own.unavailable), ("native", False))
            self.assertIsNone(menu_choice.gone_route("codex", "openai/gpt-x"))
            for model in ("openai/gpt-hidden", "gonegw/gpt-x"):
                with self.subTest(model=model):
                    self.assertEqual(resolve_route("codex", model).kind, "missing_gateway")

    def test_claude_retired_gateway_fails_closed_on_catalog_error_unless_whitelisted_or_active(self):
        whitelist = self.root / "native-models" / "claude-gateway.json"
        whitelist.parent.mkdir(parents=True, exist_ok=True)
        whitelist.write_text(json.dumps({"at": NOW, "models": {"claude/claude-opus-5": {}}}), encoding="utf-8")
        acme = gateways.parse(
            "acme",
            {"display": "Acme", "prefix": "acme/", "base_url": "https://acme.example",
             "key_env": "ACME_KEY", "protocols": ["anthropic-messages"]},
            "",
        )
        backend = ClaudeBackend()
        for err in (RuntimeError("cli timeout"), OSError("no claude"), ValueError("bad menu")):
            with self.subTest(err=type(err).__name__), \
                    mock.patch.object(gateways, "all_gateways", return_value=(acme,)), \
                    mock.patch.object(backend, "model_catalog", side_effect=err), \
                    mock.patch("covey.backends.claude.bridge.extension_stream", return_value="ran") as stream:
                gone = SimpleNamespace(state_dir=self.root, workdir=self.root, model="gonegw/claude-opus-4-6",
                                       effort="high", options={}, device=None)
                self.assertTrue(backend.retired_gateway(gone))
                with self.assertRaisesRegex(ValueError, "模型网关插件没有安装或已停用"):
                    backend.run(RunRequest(gone, "hi"))
                stream.assert_not_called()

                listed = SimpleNamespace(state_dir=self.root, workdir=self.root, model="claude/claude-opus-5",
                                         effort="high", options={}, device=None)
                self.assertFalse(backend.retired_gateway(listed))

                active = SimpleNamespace(state_dir=self.root, workdir=self.root, model="acme/claude-opus-5",
                                         effort="high", options={}, device=None)
                self.assertFalse(backend.retired_gateway(active))

    def test_gateways_api_key_and_same_account_handle_directory_and_read_oserror(self):
        key_dir = self.root / "key-as-dir"
        key_dir.mkdir()
        gw = gateways.parse(
            "dirgw",
            {"display": "DirGW", "prefix": "dirgw/", "base_url": "https://dir.example",
             "key_file": str(key_dir), "auth_mode": "relay_lazy"},
            "",
        )
        with self.assertRaises(ValueError):
            gateways.api_key(gw, environ={})
        self.assertFalse(gateways.ready(gw, environ={}))
        with self.assertLogs("covey.core.same_account", "WARNING"):
            self.assertIsNone(same_account.gateway_login(gw, environ={}, harness="claude"))

        with mock.patch.object(gateways, "api_key", side_effect=OSError("stale NFS handle")), \
                self.assertLogs("covey.core.same_account", "WARNING"):
            self.assertIsNone(same_account.gateway_login(gw, environ={}, harness="claude"))

    def test_agy_account_group_word_boundary_matches_accounts_and_uses_bare_model(self):
        for gem_model in ("gemini-2.5-pro1", "gemini-nano3", "gemini-audio4", "gemini-4-neon"):
            self.assertEqual(agy_account_group(self.root, gem_model), "gemini", gem_model)
            self.assertEqual(agy_accounts.group_of(self.root, gem_model), "gemini", gem_model)
        for third_party in ("claude-sonnet-4", "gpt-5.4", "o1-mini", "o3-pro", "o4-mini", "opus-4-6"):
            self.assertEqual(agy_account_group(self.root, third_party), "3p", third_party)
            self.assertEqual(agy_accounts.group_of(self.root, third_party), "3p", third_party)

        own_gptgw = providers.Provider("gptgw", "agy", "GptGW", "gptgw/", "包装命令", own_login=True)
        own_mygw = providers.Provider("mygw", "agy", "MyGW", "mygw/", "包装命令", own_login=True)
        agy_state = self.root / "agy-accounts" / "state.json"
        agy_state.parent.mkdir(parents=True, exist_ok=True)
        agy_state.write_text(json.dumps({"groups": {"custom-model": "3p", "mygw/override-gem": "gemini",
                                                    "override-gem": "3p"}}), encoding="utf-8")
        with mock.patch.object(providers, "PROVIDERS", (*providers.PROVIDERS, own_gptgw, own_mygw)):
            self.assertEqual(resolve_route("agy", "gptgw/gemini-4-neon", state_dir=self.root).account_group, "gemini")
            self.assertEqual(resolve_route("agy", "mygw/custom-model", state_dir=self.root).account_group, "3p")
            self.assertEqual(resolve_route("agy", "mygw/override-gem", state_dir=self.root).account_group, "gemini")

    def test_turn_relay_and_acp_empty_model_provider_id_and_availability_bucket(self):
        relay = plugin_gateways.TurnRelay(name="hex", plugin_id="hex", display="Hex", prefix="hex/")
        with mock.patch.object(plugin_gateways, "turn_relays", return_value=(relay,)):
            r_relay = resolve_route("claude", "hex/claude-opus-5")
            self.assertEqual(r_relay.provider_id, "anthropic")
            choices = {
                "claude:hex/claude-opus-5": {
                    "harness": "claude", "title": "Claude Code", "provider": "anthropic",
                    "provider_title": "Claude 自带", "display_name": "Opus 5", "levels": ["high"], "recommended": "high",
                }
            }
            cat = web_settings.build_model_catalog(choices, state_dir=self.root)
            self.assertTrue(cat[0]["providers"][0]["own"])
            saved = butler_settings.Settings(
                worker_failover=butler_settings.WorkerFailover(
                    enabled=True,
                    chain=(butler_settings.WorkerRoute(harness="claude", model="hex/claude-opus-5", effort="high"),),
                )
            )
            ws = web_settings.WebSettings(SimpleNamespace(settings=None))
            panel = ws.worker_failover(SimpleNamespace(state_dir=self.root), saved, choices={})
            self.assertEqual(panel["chain"][0]["provider"], "anthropic")

        r_acp_empty = resolve_route("acp", "")
        self.assertEqual((r_acp_empty.provider_key, r_acp_empty.provider_id, r_acp_empty.shares_native_account),
                         ("", "", False))
        r_unknown = resolve_route("nonexistent-harness", "m1")
        self.assertEqual((r_unknown.provider_key, r_unknown.provider_id), ("", ""))

        acp_agents.configure({"cursor": {"command": ["/bin/echo", "acp"], "display": "Cursor"}})
        obs = [{"backend": "acp", "model": "cursor/composer-2.5", "status": "failed",
                "error": "quota_exhausted", "checked_at": NOW - 10}]
        runtime = SimpleNamespace(availability_health={"preflight": {}, "observations": obs})
        found = availability.evaluate(self.root, "acp", "", runtime=runtime, caller="assist", now=NOW)
        self.assertEqual((found.usable, found.code), (False, "quota_exhausted"))  # An ACP default: every row of it.

    def test_slashed_native_claude_model_uses_persisted_whitelist_everywhere(self):
        import shutil
        from covey.core import local_paths

        local_state = self.root / "local-whitelist-state"
        local_state.mkdir()
        local_whitelist = local_paths.state_cache_file(
            local_state, "native-models", "claude-gateway.json", for_write=True
        )
        self.addCleanup(shutil.rmtree, local_whitelist.parent.parent, ignore_errors=True)
        local_whitelist.parent.mkdir(parents=True, exist_ok=True)
        local_whitelist.write_text(json.dumps({"at": NOW, "models": {"claude/claude-opus-5": {}}}), encoding="utf-8")
        self.assertFalse((local_state / "native-models" / "claude-gateway.json").exists())
        self.assertEqual(resolve_route("claude", "claude/claude-opus-5", state_dir=local_state).kind, "native")

        whitelist = self.root / "native-models" / "claude-gateway.json"
        whitelist.parent.mkdir(parents=True, exist_ok=True)
        whitelist.write_text(json.dumps({"at": NOW, "models": {"claude/claude-opus-5": {}}}), encoding="utf-8")

        cfg = self.root / "relay.json"
        cfg.write_text(json.dumps({"enabled": True, "url": "https://hex.example"}), encoding="utf-8")
        os.chmod(cfg, 0o600)
        relay = plugin_gateways.TurnRelay(
            name="hex", plugin_id="hex", display="Hex",
            base_url="https://hex.example", config_files=(str(cfg),), prefix="",
        )

        @dataclasses.dataclass(frozen=True)
        class FakeCtx:
            state_dir: Path
            model: str
            options: dict
            device: str = ""

        class FakeServer:
            base_url = "http://127.0.0.1:19992"
            upstream = "https://hex.example"

            def __init__(self, target, **kwargs):
                self.upstream = target

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        with mock.patch.object(plugin_gateways, "turn_relays", return_value=(relay,)), \
                mock.patch.object(gateways, "all_gateways", return_value=()), \
                mock.patch.object(turn_relay, "Relay", FakeServer):
            ctx = FakeCtx(state_dir=self.root, model="claude/claude-opus-5", options={})
            with turn_relay.plugin_turn(ctx, {}) as (out_ctx, out_env):
                self.assertEqual(out_ctx.model, "claude/claude-opus-5")
                self.assertEqual(out_env[turn_relay.RELAY_ENDPOINT_ENV], "http://127.0.0.1:19992")

        gw = _plugin_gateway(self.root)
        entries = {
            "claude:claude/claude-opus-5": {
                "harness": "claude", "model": "claude/claude-opus-5", "display_name": "Opus 5",
                "provider": "anthropic", "provider_title": "Claude 自带", "title": "Claude Code",
                "label": "Claude Code · Opus 5",
            },
            "claude:sealedgw/claude-opus-5": {
                "harness": "claude", "model": "sealedgw/claude-opus-5", "display_name": "Opus 5 (SealedGW)",
                "provider": "sealedgw", "provider_title": "SealedGW", "source": "SealedGW", "title": "Claude Code",
                "label": "Claude Code · SealedGW · Opus 5 (SealedGW)",
            },
        }
        with mock.patch.object(gateways, "all_gateways", return_value=(gw,)), \
                mock.patch.object(same_account, "folded", return_value=("sealedgw",)):
            folded = launch_models.fold_same_account(entries, state_dir=self.root)
            self.assertEqual(list(folded), ["claude:sealedgw/claude-opus-5"])

        saved = butler_settings.Settings(
            worker_failover=butler_settings.WorkerFailover(
                enabled=True,
                chain=(butler_settings.WorkerRoute(harness="claude", model="claude/claude-opus-5", effort="high"),),
            )
        )
        ws = web_settings.WebSettings(SimpleNamespace(settings=None))
        panel = ws.worker_failover(SimpleNamespace(state_dir=self.root), saved, choices={})
        self.assertEqual(panel["chain"][0]["provider"], "anthropic")

    def test_compact_session_and_agy_run_guard_missing_and_retired_gateway(self):
        agy_ctx = SimpleNamespace(state_dir=self.root, workdir=self.root, model="gonegw/gemini-4-neon",
                                  effort="minimal", options={}, device=None, backend_cmd=["agy"])
        agy_req = RunRequest(agy_ctx, "", session_id="sid-1", inputs=RunInputs(cancel_event=threading.Event(), run_id="r1"))
        with mock.patch.object(gateways, "all_gateways", return_value=()):
            self.assertFalse(AntigravityBackend().compact_session(agy_req))
            with self.assertRaisesRegex(ValueError, "模型网关插件没有安装或已停用"):
                AntigravityBackend().run(agy_req)

        claude_ctx = SimpleNamespace(state_dir=self.root, workdir=self.root, model="gonegw/claude-opus-4-6",
                                     effort="high", options={}, device=None, backend_cmd=["claude"])
        claude_req = RunRequest(claude_ctx, "", session_id="sid-2", inputs=RunInputs(cancel_event=threading.Event(), run_id="r2"))
        claude_retired = SimpleNamespace(state_dir=self.root, workdir=self.root, model="traex/claude-opus-4-6",
                                         effort="high", options={}, device=None, backend_cmd=["claude"])
        claude_retired_req = RunRequest(claude_retired, "", session_id="sid-3",
                                        inputs=RunInputs(cancel_event=threading.Event(), run_id="r3"))
        with mock.patch.object(gateways, "all_gateways", return_value=()), \
                mock.patch.object(ClaudeBackend, "model_catalog", side_effect=RuntimeError("offline")):
            self.assertFalse(ClaudeBackend().compact_session(claude_req))
            self.assertFalse(ClaudeBackend().compact_session(claude_retired_req))

    def test_dsh_gateways_among_filtering_non_standard_prefixes_and_forget_invalidation(self):
        codex_only = gateways.parse(
            "codexonly",
            {"display": "CodexOnly", "prefix": "codexonly/", "base_url": "https://c.example",
             "key_env": "C_KEY", "harnesses": ["codex"], "protocols": ["openai-responses"], "allow_bridge": False},
            "",
        )
        dsh_only = gateways.parse(
            "dshonly",
            {"display": "DshOnly", "base_url": "https://d.example",
             "key_env": "D_KEY", "harnesses": ["dsh"], "protocols": ["anthropic-messages"]},
            "",
        )
        r_dsh = resolve_route("dsh", "deepseek-v3", gateways_among=(codex_only, dsh_only))
        self.assertEqual((r_dsh.kind, r_dsh.gateway.name), ("dsh_gateway", "dshonly"))

        # Non-slash gateway prefix works identically with or without gateways_among.
        noslash = gateways.parse(
            "noslash",
            {"display": "NoSlash", "prefix": "noslash-", "base_url": "https://ns.example",
             "key_env": "NS_KEY", "harnesses": ["codex"], "protocols": ["openai-responses"], "allow_bridge": False},
            "",
        )
        with mock.patch.object(gateways, "all_gateways", return_value=(noslash,)):
            self.assertEqual(resolve_route("codex", "noslash-gpt5").kind, "gateway")
            self.assertEqual(resolve_route("codex", "noslash-gpt5", gateways_among=(noslash,)).kind, "gateway")

        # Non-NAME prefix segments (underscore, uppercase, dot, leading digit) still resolve as missing_gateway.
        with mock.patch.object(gateways, "all_gateways", return_value=()):
            for bad_model in ("under_gw/gpt-5", "UpperGW/gpt-5", "my.gw/gpt-5", "3p/gpt-5"):
                route = resolve_route("codex", bad_model)
                self.assertEqual((route.kind, route.shares_native_account), ("missing_gateway", False), bad_model)
            self.assertEqual(resolve_route("dsh", "deepseek-v3").notice, providers.MISSING_DSH_GATEWAY_NOTICE)
        with mock.patch.object(gateways, "all_gateways", return_value=(dsh_only,)):
            self.assertEqual((resolve_route("dsh", "gonegw/x").kind, resolve_route("dsh", "gonegw/x").notice), ("dsh_gateway", ""))

        # gateways.forget() immediately invalidates same_account.folded()'s 30s cache.
        (self.root / "settings.json").write_text(
            json.dumps({"env": {"ANTHROPIC_BASE_URL": "https://sealed.example/v1", "ANTHROPIC_AUTH_TOKEN": "tok-1"}}),
            encoding="utf-8",
        )
        gw = _plugin_gateway(self.root)
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.root)}, clear=False), \
                mock.patch.object(gateways, "all_gateways", return_value=(gw,)), \
                mock.patch.object(plugin_gateways, "plugin_secret", return_value="tok-1"):
            self.assertEqual(same_account.folded("claude"), ("sealedgw",))
            with mock.patch.object(plugin_gateways, "plugin_secret", return_value="tok-2"):
                gateways.forget()
                self.assertEqual(same_account.folded("claude"), ())

        # Missing gateway does not fall back to native provider name in answer_cards.inputs.
        harness = SimpleNamespace(spec=SimpleNamespace(name="agy", title="Antigravity"))
        job = SimpleNamespace(model="gonegw/gemini-4-neon", model_label="", effort="high",
                              workspace_label="", workspace_name="")
        with mock.patch.object(gateways, "all_gateways", return_value=()):
            parts = answer_cards.inputs(job, harness, ctx=SimpleNamespace(state_dir=self.root, effort=""))
            self.assertNotIn("Antigravity 自带", parts)


if __name__ == "__main__":
    unittest.main()
