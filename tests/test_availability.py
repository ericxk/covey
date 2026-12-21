"""app/availability.py ``evaluate``: the one rule of whether a (Harness, model) may take work now, for every kind of
caller (a task's dispatch and start, the 辅助模型, the 备用池 and the scheduler's failover, the 换配置 hint, the switch
handoff, a lead's wake). Each case names the caller it is about; the route comes from core/model_route.py."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import make_context
from support.assist import harness_app, topics_with
from covey.app import assist, availability
from covey.app.launch import harness_switch
from covey.app.turns import scheduler_failover
from covey.backends.agy import accounts as agy_accounts
from covey.backends.agy.bridge import AntigravityBackend
from covey.core import butler_settings, gates, gateways, plugin_gateways, quota_hold
from covey.core.state import write_json

NOW = 1_800_000_000.0
FLUX = gateways.Gateway(name="flux", display="Flux", base_url="https://flux.invalid", key_env="FLUX_KEY",
                        prefix="flux/", harnesses=("agy", "claude", "codex"))


def row(harness, model, error, ago=10, status="failed"):
    """One backend-health observation (app/availability.py ``observe``) ``ago`` seconds before NOW."""
    return {"backend": harness, "model": model, "status": status, "error": error, "checked_at": NOW - ago}


def watched(preflight=None, observations=()):
    """A Bridge runtime whose availability watch last saw ``preflight`` and ``observations`` (in its memory, which the
    辅助模型 reads; the other callers read the state directory: ``Case.seen``)."""
    return SimpleNamespace(availability_health={"preflight": preflight or {}, "observations": list(observations)},
                           log=lambda line: None)


def adapter_gateway(state) -> gateways.Gateway:
    """A plugin's gateway whose readiness only its adapter command can say (no ``ready_files``): asking it runs it."""
    link = plugin_gateways.PluginLink(plugin_id="relaypl", adapter=("/absolute/adapter",), supports=("resolve",),
                                      data_home=str(state))
    return gateways.parse("relaypl", {"display": "RelayPl", "prefix": "relaypl/", "base_url": "https://relay.invalid",
                                      "protocols": ["anthropic-messages", "openai-responses"], "auth_mode": "relay_lazy",
                                      "harnesses": ["agy", "claude", "codex"]}, "", plugin=link)


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        assist.forget()  # The engine's kept answers too (app/availability.py forget).
        self.addCleanup(assist.forget)
        plugin_gateways.forget_resolved()
        self.addCleanup(plugin_gateways.forget_resolved)
        patcher = mock.patch.dict(os.environ, {"FLUX_KEY": "fake-flux-key"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def seen(self, *rows, preflight=None):
        """``rows`` observed: in the state directory and in the watch's memory alike."""
        for number, found in enumerate(rows):
            write_json(self.state / "backend-health" / f"row-{number}.json", found)
        return watched(preflight, rows)

    def gateways_are(self, *found):
        patcher = mock.patch.object(gateways, "all_gateways", return_value=found)
        patcher.start()
        self.addCleanup(patcher.stop)


class ObservedSeverityTest(Case):
    """A passing limit (TRANSIENT_OBSERVED) never stops the 辅助模型 (core/assist.py PASSING); every caller that picks a
    route among others (failover, the 换配置 hint) steers clear of it as of a hard one (HARD_OBSERVED)."""

    def test_a_passing_limit_or_server_fault_stops_failover_and_the_hint_but_never_the_assist(self):
        self.gateways_are(FLUX)
        for code in ("rate_limited", "server_fault"):
            with self.subTest(code=code):
                runtime = self.seen(row("agy", "flux/gemini-4-neon", code))
                found = availability.evaluate(self.state, "agy", "flux/gemini-4-neon", runtime=runtime,
                                              caller="assist", now=NOW)
                self.assertTrue(found.usable, found)
                for caller in ("failover", "switch_hint"):
                    found = availability.evaluate(self.state, "agy", "flux/gemini-4-neon", runtime=runtime,
                                                  caller=caller, now=NOW)
                    self.assertEqual((found.usable, found.severity, found.code, found.reason),
                                     (False, "transient", code, "observed_failure"), caller)
                # A quarter of an hour later it is over for every caller.
                later = NOW + availability.NOT_NOW_SECONDS + 1
                self.assertTrue(availability.evaluate(self.state, "agy", "flux/gemini-4-neon", runtime=runtime,
                                                      caller="failover", now=later).usable)

    def test_a_hard_observation_stops_every_caller_that_picks(self):
        for code in ("quota_exhausted", "authentication_error"):
            runtime = self.seen(row("codex", "gpt-x", code))
            for caller in ("assist", "failover", "switch_hint"):
                with self.subTest(code=code, caller=caller):
                    found = availability.evaluate(self.state, "codex", "gpt-x", runtime=runtime, caller=caller, now=NOW)
                    self.assertEqual((found.usable, found.severity, found.code), (False, "hard", code))

    def test_antigravitys_native_groups_do_not_share_a_spent_quota(self):
        runtime = self.seen(row("agy", "gemini-4-neon", "quota_exhausted"))
        self.assertFalse(availability.evaluate(self.state, "agy", "gemini-4-pro", runtime=runtime, caller="assist",
                                               now=NOW).usable)
        self.assertTrue(availability.evaluate(self.state, "agy", "claude-sonnet-4-6", runtime=runtime, caller="assist",
                                              now=NOW).usable)

    def test_a_model_gone_stops_that_model_alone(self):
        runtime = self.seen(row("codex", "gpt-old", "model_unavailable"))
        found = availability.evaluate(self.state, "codex", "gpt-old", runtime=runtime, caller="assist", now=NOW)
        self.assertEqual((found.usable, found.severity, found.code), (False, "hard", "model_unavailable"))
        self.assertTrue(availability.evaluate(self.state, "codex", "gpt-new", runtime=runtime, caller="assist",
                                              now=NOW).usable)

    def test_a_native_failure_never_stops_an_independent_gateway_and_back(self):
        self.gateways_are(FLUX)
        runtime = self.seen(row("claude", "claude-opus-4-6", "quota_exhausted"))
        self.assertEqual(availability.evaluate(self.state, "claude", "claude-opus-4-6", runtime=runtime,
                                               caller="failover", now=NOW).code, "quota_exhausted")
        self.assertTrue(availability.evaluate(self.state, "claude", "flux/claude-sonnet-4-6", runtime=runtime,
                                              caller="failover", now=NOW).usable)
        runtime = self.seen(row("claude", "claude-opus-4-6", "quota_exhausted"),
                            row("claude", "flux/claude-opus-4-6", "authentication_error", ago=5))
        self.assertEqual(availability.evaluate(self.state, "claude", "flux/claude-opus-4-6", runtime=runtime,
                                               caller="failover", now=NOW).code, "authentication_error")
        self.assertEqual(availability.evaluate(self.state, "claude", "claude-sonnet-4-6", runtime=runtime,
                                               caller="failover", now=NOW).code, "quota_exhausted")


class RouteTest(Case):
    """A retired provider or a gateway the Bridge no longer has: hard ``model_unavailable`` on every Harness, never a
    native account in its place."""

    def test_every_harness_refuses_a_retired_or_missing_route_before_it_starts(self):
        self.gateways_are(FLUX)
        for harness in ("claude", "codex", "agy"):
            for model, reason in (("gonegw/m1", "missing_gateway"), ("magpie/m1", "retired_provider")):
                for caller in ("task", "assist", "failover", "backup", "switch_hint", "handoff"):
                    with self.subTest(harness=harness, model=model, caller=caller):
                        found = availability.evaluate(self.state, harness, model, caller=caller, now=NOW)
                        self.assertEqual((found.usable, found.severity, found.code, found.reason),
                                         (False, "hard", "model_unavailable", reason))
                        self.assertIn(model if reason == "missing_gateway" else "Magpie", found.detail)
                        self.assertEqual(found.route.kind, reason)

    def test_the_scheduler_backup_check_skips_a_missing_gateway_on_any_harness(self):
        self.gateways_are(FLUX)
        app = harness_app(SimpleNamespace(), make_context(self.state, state_dir=self.state, model="gpt-x"))
        ok, why = scheduler_failover.backup_usable(self.state, app, {"harness": "codex", "model": "gonegw/gpt-x",
                                                                     "effort": ""}, tools=False)
        self.assertEqual((ok, why), (False, "backup_model_unavailable"))
        self.assertEqual(scheduler_failover.backup_usable(self.state, app, {"harness": "codex", "model": "flux/gpt-x",
                                                                            "effort": ""}, tools=False), (True, ""))

    def test_the_switch_hint_passes_over_a_missing_gateway_and_takes_the_next(self):
        self.gateways_are(FLUX)
        topics = SimpleNamespace(runtime=watched())
        sel = SimpleNamespace(choices={"codex:gonegw/gpt-x": {"harness_id": "codex", "model": "gonegw/gpt-x"},
                                       "codex:flux/gpt-x": {"harness_id": "codex", "model": "flux/gpt-x"}})
        self.assertEqual(harness_switch.other_harness_key(topics, self.state, sel, {"harness_id": "claude"}),
                         "codex:flux/gpt-x")


class LocalLoginTest(Case):
    """The Harness's own program and native sign-in: asked only for a route that uses the native account."""

    def claude_ctx(self, model):
        return make_context(self.state, state_dir=self.state, model=model, backend_cmd=["claude"])

    def test_a_native_claude_without_its_login_is_refused_though_a_gateway_is_ready(self):
        self.gateways_are(FLUX)
        logged_out = SimpleNamespace(stdout='{"loggedIn": false}', returncode=0)
        with mock.patch("shutil.which", return_value="/absolute/claude"), \
                mock.patch("subprocess.run", return_value=logged_out) as run:
            found = availability.evaluate(self.state, "claude", "claude-opus-4-6", ctx=self.claude_ctx("claude-opus-4-6"),
                                          mode="preflight", caller="dispatch", now=NOW)
            self.assertEqual((found.usable, found.severity, found.code, found.reason),
                             (False, "hard", "authentication_error", "not_signed_in"))
            self.assertEqual(found.detail, "模型后端尚未登录")
            self.assertEqual(run.call_count, 1)
            # A model on the gateway needs no Claude login: none is asked, only the program looked for.
            found = availability.evaluate(self.state, "claude", "flux/claude-opus-4-6",
                                          ctx=self.claude_ctx("flux/claude-opus-4-6"), mode="preflight",
                                          caller="dispatch", now=NOW)
            self.assertTrue(found.usable, found)
            self.assertEqual(run.call_count, 1)

    def test_the_watch_keeps_the_missing_login_beside_a_ready_gateway_for_the_hot_path(self):
        self.gateways_are(FLUX)
        logged_out = SimpleNamespace(stdout='{"loggedIn": false}', returncode=0)
        with mock.patch("shutil.which", return_value="/absolute/claude"), \
                mock.patch("subprocess.run", return_value=logged_out):
            check = availability.local_check("claude", self.claude_ctx(""))
        self.assertEqual((check["status"], check["login"]), ("configured", "no"))
        runtime = watched(preflight={"claude": check})
        found = availability.evaluate(self.state, "claude", "claude-opus-4-6", runtime=runtime, caller="assist", now=NOW)
        self.assertEqual((found.usable, found.code), (False, "authentication_error"))
        self.assertTrue(availability.evaluate(self.state, "claude", "flux/claude-opus-4-6", runtime=runtime,
                                              caller="assist", now=NOW).usable)

    def test_a_device_is_judged_by_what_it_said_never_by_this_machine(self):
        ctx = make_context(self.state, state_dir=self.state, model="claude-opus-4-6", backend_cmd=["claude"],
                           device="gpu1")
        with mock.patch("shutil.which", return_value=None), \
                mock.patch("subprocess.run") as run, \
                mock.patch.object(gateways, "ready") as ready, \
                mock.patch.object(availability, "device_check",
                                  return_value={"status": "configured", "scope": "device_preflight"}):
            self.assertTrue(availability.evaluate(self.state, "claude", "claude-opus-4-6", ctx=ctx, mode="preflight",
                                                  caller="dispatch", now=NOW).usable)
            availability.device_check.return_value = {"status": "unavailable", "reason": "authentication",
                                                      "scope": "device_preflight"}
            found = availability.evaluate(self.state, "claude", "claude-opus-4-6", ctx=ctx, mode="preflight",
                                          caller="dispatch", now=NOW)
            self.assertEqual((found.usable, found.code), (False, "authentication_error"))
        run.assert_not_called()
        ready.assert_not_called()


class GatewayReadyTest(Case):
    """A gateway's readiness: read each time for a key in the environment or a file; for a gateway only its adapter can
    tell, kept GATEWAY_READY_SECONDS, never asked on the hot path (``mode="fast"``) and dropped by
    ``invalidate_gateway_cache`` (a plugin enabled, disabled or given a new key)."""

    def test_fast_mode_never_runs_an_adapter_and_preflight_fills_what_it_reads(self):
        relay = adapter_gateway(self.state)
        self.gateways_are(FLUX, relay)
        with mock.patch.object(plugin_gateways, "run_adapter", return_value={"ready": False, "error": "down"}) as run:
            self.assertTrue(availability.evaluate(self.state, "codex", "relaypl/gpt-x", caller="assist", now=NOW).usable)
            self.assertEqual(run.call_count, 0)
            found = availability.evaluate(self.state, "codex", "relaypl/gpt-x", mode="preflight", caller="backup", now=NOW)
            self.assertEqual((found.usable, found.code, found.reason), (False, "authentication_error", "gateway_not_ready"))
            self.assertEqual(run.call_count, 1)
            found = availability.evaluate(self.state, "codex", "relaypl/gpt-x", caller="assist", now=NOW)
            self.assertEqual((found.usable, found.reason), (False, "gateway_not_ready"))
            self.assertEqual(run.call_count, 1)
            with mock.patch("time.monotonic", return_value=availability.time.monotonic()
                            + availability.GATEWAY_READY_SECONDS + 1):
                self.assertTrue(availability.evaluate(self.state, "codex", "relaypl/gpt-x", caller="assist",
                                                      now=NOW).usable)
            # Filled again (the plugin's own resolve answer is still kept: no second run), then dropped by its plugin.
            availability.evaluate(self.state, "codex", "relaypl/gpt-x", mode="preflight", caller="backup", now=NOW)
            self.assertFalse(availability.evaluate(self.state, "codex", "relaypl/gpt-x", caller="assist", now=NOW).usable)
            availability.invalidate_gateway_cache("relaypl")
            self.assertTrue(availability.evaluate(self.state, "codex", "relaypl/gpt-x", caller="assist", now=NOW).usable)
            self.assertEqual(run.call_count, 1)

    def test_a_key_gateway_is_read_each_time(self):
        self.gateways_are(FLUX)
        with mock.patch.dict(os.environ, {"FLUX_KEY": ""}):
            found = availability.evaluate(self.state, "codex", "flux/gpt-x", caller="assist", now=NOW)
            self.assertEqual((found.usable, found.code, found.reason), (False, "authentication_error", "gateway_not_ready"))
            self.assertIn("Flux", found.detail)
        self.assertTrue(availability.evaluate(self.state, "codex", "flux/gpt-x", caller="assist", now=NOW).usable)

    def test_a_held_gateway_quota_stops_its_routes_until_the_reset(self):
        self.gateways_are(FLUX)
        hold = {"reset_at": NOW + 600, "checked_at": NOW - 5}
        with mock.patch.object(quota_hold, "blocks",
                               side_effect=lambda state, harness, model, now=None:
                               (FLUX, hold) if model.startswith("flux/") else None):
            for caller in ("task", "assist", "failover", "backup", "switch_hint", "handoff", "lead_wake"):
                with self.subTest(caller=caller):
                    found = availability.evaluate(self.state, "codex", "flux/gpt-x", caller=caller, now=NOW)
                    self.assertEqual((found.usable, found.code, found.reason, found.reset_at),
                                     (False, "quota_exhausted", "gateway_quota_held", NOW + 600))
            self.assertTrue(availability.evaluate(self.state, "codex", "gpt-x", caller="task", now=NOW).usable)


class BackendRefusalTest(Case):
    """The backend's own knowledge that a turn would only fail (BackendRuntime.start_refusal), asked through the
    engine: kept a minute on the hot path, asked again before a turn or a backup."""

    def test_the_hot_path_asks_the_backend_once_a_minute_and_a_start_asks_it_again(self):
        refusal = mock.Mock(return_value=("quota_exhausted", "额度用完了", NOW + 60, {"group": "gemini"}))
        backend = SimpleNamespace(start_refusal=refusal)
        ctx = make_context(self.state, state_dir=self.state, model="gemini-4-neon")
        for _ in range(2):
            found = availability.evaluate(self.state, "agy", "gemini-4-neon", ctx=ctx, backend=backend,
                                          caller="assist", now=NOW)
            self.assertEqual((found.usable, found.code, found.reason, found.reset_at, found.meta),
                             (False, "quota_exhausted", "backend_refusal", NOW + 60, (("group", "gemini"),)))
        self.assertEqual(refusal.call_count, 1)
        availability.evaluate(self.state, "agy", "gemini-4-neon", ctx=ctx, backend=backend, mode="preflight",
                              caller="task", now=NOW)
        self.assertEqual(refusal.call_count, 2)

    def test_a_check_that_raises_refuses_nothing_and_is_logged(self):
        logs = []
        backend = SimpleNamespace(start_refusal=mock.Mock(side_effect=RuntimeError("boom")))
        ctx = make_context(self.state, state_dir=self.state, model="gpt-x")
        found = availability.evaluate(self.state, "codex", "gpt-x", runtime=SimpleNamespace(log=logs.append), ctx=ctx,
                                      backend=backend, mode="preflight", caller="task", now=NOW)
        self.assertTrue(found.usable)
        self.assertTrue(any("RuntimeError" in line for line in logs), logs)

    def test_antigravity_says_a_missing_sign_in_for_its_own_accounts_only(self):
        self.gateways_are(FLUX)
        backend = AntigravityBackend()
        native = make_context(self.state, state_dir=self.state, model="gemini-4-neon")
        with mock.patch.object(agy_accounts, "configured", return_value=False), \
                mock.patch.object(agy_accounts, "holding", return_value=None), \
                mock.patch("covey.core.agy_home.signed_in", return_value=False):
            code, words, _reset, *_ = backend.start_refusal(native)
            self.assertEqual(code, "authentication_error")
            self.assertIn("没有登录", words)
            self.assertIsNone(backend.start_refusal(make_context(self.state, state_dir=self.state,
                                                                 model="flux/gemini-4-neon")))


class AssistTest(Case):
    """app/assist.py ``check`` asks the engine alone: no copy of its rules and no reader of its own."""

    def test_the_assist_takes_a_gateway_that_only_hit_a_passing_limit(self):
        self.gateways_are(FLUX)
        ctx = SimpleNamespace(backend_cmd=["agy"], state_dir=self.state, options={"harness_id": "agy"}, device=None)
        topics = topics_with(self.state, {"agy": harness_app(AntigravityBackend(), ctx)}, default="agy",
                             health={"preflight": {}, "observations": [row("agy", "flux/gemini-4-neon", "rate_limited")]})
        butler_settings.update(self.state, assist=butler_settings.AssistChoice(harness="agy", model="flux/gemini-4-neon"))
        self.assertIsNotNone(assist.route(topics, assist.TRACK, now=NOW).first)

    def test_no_second_readiness_reader_is_left(self):
        self.assertFalse(hasattr(gates, "ASK_READY"))
        self.assertNotIn("ask_ready", gates.PROVIDABLE)
        self.assertFalse(hasattr(AntigravityBackend, "ask_ready"))
        for name in ("unusable", "ready"):
            self.assertFalse(hasattr(assist, name), name)
        for name in ("usable", "unusable_reason", "NOT_NOW"):
            self.assertFalse(hasattr(availability, name), name)


if __name__ == "__main__":
    unittest.main()
