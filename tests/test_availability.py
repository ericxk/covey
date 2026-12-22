"""app/availability.py ``evaluate``: the one rule of whether a (Harness, model) may take work now, for every kind of
caller (a task's dispatch and start, the 辅助模型, the 备用池 and the scheduler's failover, the 换配置 hint, the switch
handoff, a lead's wake). Each case names the caller it is about; the route comes from core/model_route.py."""
from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import make_context
from support.assist import harness_app, topics_with
from covey.app import assist, availability, launch_models
from covey.app.launch import harness_switch
from covey.app.project import project_tools
from covey.app.turns import scheduler_failover, turn_settle, worker_failover
from covey.app.web import web_switch
from covey.backends.agy import accounts as agy_accounts
from covey.backends.agy.bridge import AntigravityBackend
from covey.core import (butler_settings, devices, failure, gates, gateways, model_route, plugin_cache, plugin_gateways,
                        quota_hold, same_account)
from covey.core.harness import RunResult
from covey.core.result import ExecutionOutcome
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
        same_account.forget()
        self.addCleanup(same_account.forget)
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
        topics = SimpleNamespace(runtime=watched(), apps={})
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

    def test_a_plugins_resolve_answers_dropped_are_seen_on_the_hot_path_at_once(self):
        """A key written or cleared, a login or settings changed, a ``gateways.dirty``: each drops the plugin's resolve
        answers (core/plugin_gateways.py ``invalidate_resolve_cache``, ``resolve_generation`` moves), and the readiness
        the hot path kept from them is not known any more at once (counted as ready), not GATEWAY_READY_SECONDS later,
        though nothing dropped this module's own kept answer."""
        relay = adapter_gateway(self.state)
        self.gateways_are(FLUX, relay)
        with mock.patch.object(plugin_gateways, "run_adapter", return_value={"ready": False, "error": "no key"}):
            availability.evaluate(self.state, "codex", "relaypl/gpt-x", mode="preflight", caller="backup", now=NOW)
            self.assertFalse(availability.evaluate(self.state, "codex", "relaypl/gpt-x", caller="assist", now=NOW).usable)
            before = plugin_gateways.resolve_generation()
            plugin_gateways.invalidate_resolve_cache("another-plugin")  # Any plugin's: what it said may have moved.
            self.assertGreater(plugin_gateways.resolve_generation(), before)
            self.assertTrue(availability.evaluate(self.state, "codex", "relaypl/gpt-x", caller="assist", now=NOW).usable)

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

    def test_a_plugins_change_leaves_no_kept_refusal_not_even_one_still_being_worked_out(self):
        """A key written or a plugin switched on may be the very thing a backend refused for: the hot path asks it again at
        once (``invalidate_gateway_cache``), and an answer it was still giving when the plugin changed is not kept either."""
        ctx = make_context(self.state, state_dir=self.state, model="gpt-x")

        def ask(backend):
            return availability.evaluate(self.state, "codex", "gpt-x", ctx=ctx, backend=backend, caller="assist", now=NOW)
        said = [("authentication_error", "没有密钥", 0.0), None]
        backend = SimpleNamespace(start_refusal=mock.Mock(side_effect=said))
        self.assertFalse(ask(backend).usable)
        self.assertFalse(ask(backend).usable)
        availability.invalidate_gateway_cache("relaypl")
        self.assertTrue(ask(backend).usable)
        self.assertEqual(backend.start_refusal.call_count, 2)

        def changed_meanwhile(_ctx, quick=False):
            if slow.start_refusal.call_count == 1:
                launch_models.on_gateway_plugins_changed(self.state, "relaypl")
                return said[0]
            return None
        availability.forget()
        slow = SimpleNamespace(start_refusal=mock.Mock(side_effect=changed_meanwhile))
        self.assertFalse(ask(slow).usable)
        self.assertTrue(ask(slow).usable)

    def test_the_switch_hint_passes_over_antigravity_whose_quota_group_is_spent(self):
        """Antigravity's own account says its quota is spent itself (``start_refusal``), in no recent outcome nor gateway: 换个
        Harness must ask it, else it offers the very Harness that would refuse the next turn. Its other group is offered."""
        self.gateways_are(FLUX)
        agy = AntigravityBackend()
        ctx = make_context(self.state, state_dir=self.state, model="gemini-4-neon")
        topics = SimpleNamespace(runtime=watched(), apps={"agy": harness_app(agy, ctx)})
        rows = {f"{name}:{model}": {"harness_id": name, "model": model} for name, model in (
            ("agy", "gemini-4-neon"), ("agy", "claude-sonnet-5"), ("codex", "gpt-6"))}
        agy_accounts.hold(self.state, "gemini-4-neon", time.time() + 3600)
        with mock.patch.object(agy_accounts, "configured", return_value=False), \
                mock.patch("covey.core.agy_home.signed_in", return_value=True):
            for shown, picked in ((("agy:gemini-4-neon", "codex:gpt-6"), "codex:gpt-6"),
                                  (("agy:gemini-4-neon", "agy:claude-sonnet-5"), "agy:claude-sonnet-5"),
                                  (("agy:gemini-4-neon",), "")):
                with self.subTest(shown=shown):
                    sel = SimpleNamespace(choices={key: rows[key] for key in shown})
                    self.assertEqual(harness_switch.other_harness_key(topics, self.state, sel, {"harness_id": "claude"}), picked)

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


class DeviceTest(Case):
    """A device's Harness is judged by what the device said alone: none of this machine's routes, recent outcomes, held
    quotas, gateways or backend refusals, and nothing either side keeps answers for the other."""

    def test_nothing_of_this_machine_stops_a_device(self):
        self.gateways_are(FLUX)
        quota_hold.note(self.state, FLUX, "quota exceeded. Resets at 2030-01-01T00:00:00Z", now=NOW - 10)
        self.seen(row("claude", "claude-opus-4-6", "quota_exhausted"))
        said = {"status": "configured", "scope": "device_preflight"}
        with mock.patch.object(availability, "device_check", return_value=said), \
                mock.patch.object(model_route, "resolve_route", side_effect=AssertionError("this machine's route")):
            for harness, model, caller, mode in (("codex", "remotegw/m1", "task", "preflight"),
                                                 ("codex", "flux/m1", "task", "preflight"),
                                                 ("claude", "claude-opus-4-6", "failover", "preflight"),
                                                 ("claude", "claude-opus-4-6", "handoff", "fast"),
                                                 ("claude", "claude-opus-4-6", "switch_hint", "fast")):
                with self.subTest(model=model, caller=caller):
                    ctx = make_context(self.state, state_dir=self.state, model=model, device="gpu1")
                    self.assertTrue(availability.evaluate(self.state, harness, model, ctx=ctx, mode=mode, caller=caller,
                                                          now=NOW).usable)

    def test_how_a_turn_on_a_device_ended_says_nothing_of_this_machines_account(self):
        self.gateways_are(FLUX)
        here, there = (make_context(self.state, state_dir=self.state, device=device) for device in ("", "gpu1"))
        availability.observe(here, "claude", "claude-opus-5-5", status="failed", error="quota_exhausted")
        availability.observe(there, "claude", "claude-opus-5-5", status="responded")
        availability.observe(there, "codex", "gpt-6", status="failed", error="quota_exhausted")
        self.assertEqual(availability.evaluate(self.state, "claude", "claude-opus-5-5", caller="failover").code, "quota_exhausted")
        self.assertTrue(availability.evaluate(self.state, "codex", "gpt-6", caller="failover").usable)

    def test_the_switch_hint_of_a_topic_on_a_device_goes_by_what_the_device_said(self):
        self.gateways_are(FLUX)
        self.seen(row("codex", "gpt-6", "quota_exhausted", ago=0))
        said = {"claude": {"status": "unavailable", "reason": "authentication", "scope": "device_preflight"}}
        sel = SimpleNamespace(choices={"claude:opus": {"harness_id": "claude", "model": "opus"},
                                       "codex:gpt-6": {"harness_id": "codex", "model": "gpt-6"}})
        with mock.patch.object(availability, "device_check", side_effect=lambda name, ctx: said.get(
                name, {"status": "configured", "scope": "device_preflight"})):
            self.assertEqual(harness_switch.other_harness_key(
                SimpleNamespace(runtime=watched(), apps={}), self.state, sel,
                {"harness_id": "agy", "workdir": "gpu1:/data/proj"}), "codex:gpt-6")

    def test_whose_machine_the_switch_hint_asks_does_not_hang_on_devices_json(self):
        """The device switch off, a devices.json that cannot be read or no longer lists the device: the card still opens,
        and still goes by what the device last said, never by this machine's records."""
        self.gateways_are(FLUX)
        self.seen(row("codex", "gpt-6", "quota_exhausted", ago=0))
        quota_hold.note(self.state, FLUX, "quota exceeded. Resets at 2099-01-01T00:00:00Z")
        devices.write_hello(self.state, "gpu1", {"tools": {"claude": {"found": False}, "codex": {"found": True}}})
        sel = SimpleNamespace(choices={"claude:opus": {"harness_id": "claude", "model": "opus"},
                                       "codex:gpt-6": {"harness_id": "codex", "model": "gpt-6"}})
        topics = SimpleNamespace(runtime=watched(), apps={})
        path = self.state / "devices.json"
        for switch, text in (("1", "{broken json"), ("1", '{"schema": 1, "devices": {}}'), ("0", "")):
            path.write_text(text)
            devices._CACHE.clear()
            self.addCleanup(devices._CACHE.clear)
            with self.subTest(switch=switch, text=text), \
                    mock.patch.dict(os.environ, {"COVEY_DEVICES": switch, "COVEY_DEVICES_FILE": str(path)}):
                self.assertEqual(harness_switch.other_harness_key(
                    topics, self.state, sel, {"harness_id": "agy", "workdir": "gpu1:/data/proj"}), "codex:gpt-6")
                env = SimpleNamespace(state_dir=self.state)
                self.assertEqual(project_tools.spent_quota(env, "t" * 32, {"harness_id": "codex", "model": "flux/gpt-6",
                                                                           "workdir": "gpu1:/data/proj"}), "")
                self.assertEqual(web_switch.topic_config({"harness_id": "codex", "workdir": "gpu1:/data/proj"})["device"], "gpu1")

    def test_a_devices_answer_is_never_kept_for_this_machine_nor_this_machines_for_a_device(self):
        backend = AntigravityBackend()
        here = make_context(self.state, state_dir=self.state, model="gemini-4-neon")
        there = make_context(self.state, state_dir=self.state, model="gemini-4-neon", device="gpu1")
        with mock.patch.object(agy_accounts, "configured", return_value=False), \
                mock.patch.object(agy_accounts, "holding", return_value=None), \
                mock.patch("covey.core.agy_home.signed_in", return_value=False):
            self.assertTrue(availability.evaluate(self.state, "agy", "gemini-4-neon", ctx=there, backend=backend,
                                                  mode="preflight", caller="task", now=NOW).usable)
            found = availability.evaluate(self.state, "agy", "gemini-4-neon", ctx=here, backend=backend, caller="assist",
                                          now=NOW)
            self.assertEqual((found.usable, found.code), (False, "authentication_error"))
            self.assertTrue(availability.evaluate(self.state, "agy", "gemini-4-neon", ctx=there, backend=backend,
                                                  caller="assist", now=NOW).usable)


class AntigravityDefaultModelTest(Case):
    """Antigravity's own default model ('') is held as a named one: the accounts' refusal, a single login's held quota,
    accounts none of which can sign a turn; the context the check reads names the model asked, never the one the
    Harness's context had."""

    def test_the_default_model_meets_the_accounts_refusal_and_a_held_quota(self):
        self.gateways_are(FLUX)
        backend = AntigravityBackend()
        refusal = {"detail": "Antigravity 的 2 个号的 Gemini 额度都用完了", "reset_at": NOW + 3600, "group": "gemini"}
        for had in ("", "flux/gemini-4-neon"):
            ctx = make_context(self.state, state_dir=self.state, model=had)
            with self.subTest(had=had):
                assist.forget()
                with mock.patch.object(agy_accounts, "configured", return_value=True), \
                        mock.patch.object(agy_accounts, "refusal", return_value=refusal):
                    found = availability.evaluate(self.state, "agy", "", ctx=ctx, backend=backend, caller="assist",
                                                  now=NOW)
                self.assertEqual((found.usable, found.code, found.reset_at), (False, "quota_exhausted", NOW + 3600))
                assist.forget()
                with mock.patch.object(agy_accounts, "configured", return_value=False), \
                        mock.patch("covey.core.agy_home.signed_in", return_value=True), \
                        mock.patch.object(agy_accounts, "holding", return_value={"reset_at": NOW + 3600}):
                    found = availability.evaluate(self.state, "agy", "", ctx=ctx, backend=backend, caller="assist",
                                                  now=NOW)
                self.assertEqual((found.usable, found.code), (False, "quota_exhausted"))

    def test_accounts_none_of_which_is_signed_in_refuse_a_turn(self):
        backend = AntigravityBackend()
        ctx = make_context(self.state, state_dir=self.state, model="")
        signed_out = agy_accounts.Account(name="acc1", home=self.state / "acc1")
        paused = agy_accounts.Account(name="acc2", home=self.state / "acc2")
        records = agy_accounts.Records(ctx.state_dir).folder / "state.json"
        write_json(records, {"paused": {"acc2": NOW - 60}})
        with mock.patch.object(agy_accounts, "load", return_value=agy_accounts.Accounts([signed_out, paused])), \
                mock.patch.object(agy_accounts, "signed_in", side_effect=lambda home: home.name == "acc2"):
            for model in ("", "gemini-4-neon"):
                with self.subTest(model=model):
                    assist.forget()
                    found = availability.evaluate(self.state, "agy", model, ctx=ctx, backend=backend, caller="assist",
                                                  now=NOW)
                    self.assertEqual((found.usable, found.code, found.reason),
                                     (False, "authentication_error", "backend_refusal"))
                    self.assertIn("登录", found.detail)
            # The paused one taken back: the turn starts.
            write_json(records, {})
            assist.forget()
            self.assertTrue(availability.evaluate(self.state, "agy", "", ctx=ctx, backend=backend, caller="assist",
                                                  now=NOW).usable)


class HotPathTest(Case):
    """``mode="fast"`` starts nothing and waits on nothing: no adapter command (a gateway's readiness, the same-account
    fold of a route), no extension's model list, no file the caller does not show; a lead's wake reads the quota alone."""

    def test_a_leads_wake_reads_the_quota_alone(self):
        self.gateways_are(FLUX)
        with mock.patch.object(model_route, "resolve_route", side_effect=AssertionError("a route resolved")):
            self.assertTrue(availability.evaluate(self.state, "codex", "flux/gpt-x", caller="lead_wake", now=NOW).usable)

    def test_the_hot_path_reads_the_kept_same_account_fold_and_never_asks_a_gateway(self):
        self.gateways_are(FLUX)
        own = ("https://flux.invalid", "fake-digest")
        with mock.patch.object(same_account, "own_login", return_value=own), \
                mock.patch.object(same_account, "gateway_login", return_value=own) as asked:
            for caller in ("assist", "switch_hint", "handoff"):
                with self.subTest(caller=caller):
                    found = availability.evaluate(self.state, "claude", "flux/claude-opus-4-6", runtime=watched(),
                                                  caller=caller, now=NOW)
                    self.assertTrue(found.usable, found)
            self.assertEqual(asked.call_count, 0)
            found = availability.evaluate(self.state, "claude", "flux/claude-opus-4-6", mode="preflight", caller="task",
                                          now=NOW)
            self.assertTrue(found.route.shares_native_account)
            self.assertEqual(asked.call_count, 1)
            # What the start found is what the hot path reads now, at any age.
            with mock.patch("time.monotonic", return_value=availability.time.monotonic() + 3600):
                found = availability.evaluate(self.state, "claude", "flux/claude-opus-4-6", runtime=watched(),
                                              caller="assist", now=NOW)
            self.assertTrue(found.route.shares_native_account)
            self.assertEqual(asked.call_count, 1)

    def test_a_plugins_key_changed_drops_the_kept_same_account_fold_on_the_hot_path_at_once(self):
        """The fold kept from the last full read is of the keys then: once a plugin's key is written or cleared (its
        resolve answers dropped, app/launch_models.py ``on_gateway_plugins_changed``) the hot path takes no gateway for
        Claude Code's own account, so its own login's failures stop it no more, without waiting on the next full read."""
        self.gateways_are(FLUX)
        own = ("https://flux.invalid", "fake-digest")
        with mock.patch.object(same_account, "own_login", return_value=own), \
                mock.patch.object(same_account, "gateway_login", return_value=own) as asked:
            found = availability.evaluate(self.state, "claude", "flux/claude-opus-4-6", mode="preflight", caller="task",
                                          now=NOW)
            self.assertTrue(found.route.shares_native_account)
            plugin_gateways.invalidate_resolve_cache("flux")
            found = availability.evaluate(self.state, "claude", "flux/claude-opus-4-6", runtime=watched(),
                                          caller="assist", now=NOW)
            self.assertFalse(found.route.shares_native_account)
            self.assertEqual(asked.call_count, 1)  # Still no gateway asked on the hot path.

    def test_a_gateway_whose_adapter_only_lists_models_is_ready_by_its_key_at_once(self):
        link = plugin_gateways.PluginLink(plugin_id="boxpl", adapter=("/absolute/python3", "/absolute/adapter.py"),
                                          supports=("discover_models",), data_home=str(self.state))
        box = gateways.parse("boxpl", {"display": "BoxPl", "prefix": "boxpl/", "base_url": "https://box.invalid",
                                       "key_env": "BOXPL_KEY", "key_file": str(self.state / "no-key"),
                                       "harnesses": ["codex", "claude", "agy"]}, "", plugin=link)
        self.gateways_are(box)
        with mock.patch.object(plugin_gateways, "run_adapter", side_effect=AssertionError("an adapter run")):
            with mock.patch.dict(os.environ, {"BOXPL_KEY": ""}):
                found = availability.evaluate(self.state, "codex", "boxpl/gpt-x", caller="assist", now=NOW)
                self.assertEqual((found.usable, found.reason), (False, "gateway_not_ready"))
            with mock.patch.dict(os.environ, {"BOXPL_KEY": "fake-box-key"}):
                self.assertTrue(availability.evaluate(self.state, "codex", "boxpl/gpt-x", caller="assist",
                                                      now=NOW).usable)

    def test_the_watch_reads_every_adapter_gateway_from_its_first_round_and_its_answer_outlasts_a_late_round(self):
        relay = adapter_gateway(self.state)
        self.gateways_are(relay)
        watcher = SimpleNamespace(runtime=SimpleNamespace(availability_health=None), harnesses={})
        with mock.patch.object(plugin_gateways, "run_adapter", return_value={"ready": False, "error": "down"}) as run, \
                mock.patch.object(same_account, "folded", return_value=()), \
                mock.patch("time.monotonic", return_value=1000.0):
            availability.sample(watcher, make_context(self.state, state_dir=self.state))
        self.assertEqual(run.call_count, 1)
        # The next round comes a minute after this one ended, and takes its time itself.
        with mock.patch("time.monotonic", return_value=1000.0 + 60 + 30):
            found = availability.evaluate(self.state, "codex", "relaypl/gpt-x", caller="assist", now=NOW)
        self.assertEqual((found.usable, found.reason), (False, "gateway_not_ready"))

    def test_a_plugins_change_is_not_answered_from_what_was_kept(self):
        relay = adapter_gateway(self.state)
        self.gateways_are(relay)
        with mock.patch.object(plugin_gateways, "run_adapter", return_value={"ready": False, "error": "no key"}):
            availability.gateway_ready(relay, "preflight")
        self.assertIs(availability.gateway_ready(relay), False)
        plugin_cache.changed()  # A key written, the plugin switched on or off (app/web/web_plugins.py).
        self.assertIsNone(availability.gateway_ready(relay))
        self.assertTrue(availability.evaluate(self.state, "codex", "relaypl/gpt-x", caller="assist", now=NOW).usable)

    def test_the_watch_reads_the_same_account_fold_for_the_hot_path(self):
        watcher = SimpleNamespace(runtime=SimpleNamespace(availability_health=None), harnesses={})
        with mock.patch.object(same_account, "folded", return_value=()) as fold:
            availability.sample(watcher, make_context(self.state, state_dir=self.state))
        self.assertEqual(sorted(call.args[0] for call in fold.call_args_list), sorted(same_account.READERS))

    def test_the_hot_path_reads_the_watchs_memory_not_the_state_directory(self):
        runtime = self.seen(row("codex", "gpt-x", "quota_exhausted"))
        with mock.patch.object(availability, "snapshot", side_effect=AssertionError("the state directory read")):
            for caller in ("assist", "switch_hint"):
                with self.subTest(caller=caller):
                    found = availability.evaluate(self.state, "codex", "gpt-x", runtime=runtime, caller=caller, now=NOW)
                    self.assertEqual((found.usable, found.code), (False, "quota_exhausted"))

    def test_a_held_quota_reads_no_model_list_unless_a_turn_shows_its_words(self):
        self.gateways_are(FLUX)
        quota_hold.note(self.state, FLUX, "quota exceeded. Resets at 2030-01-01T00:00:00Z", now=NOW - 10)
        with mock.patch("covey.core.model_settings.model_catalog", return_value={}) as listed:
            for caller in ("lead_wake", "assist", "switch_hint"):
                with self.subTest(caller=caller):
                    found = availability.evaluate(self.state, "codex", "flux/gpt-x", runtime=watched(), caller=caller,
                                                  now=NOW)
                    self.assertEqual((found.usable, found.reason), (False, "gateway_quota_held"))
            self.assertEqual(listed.call_count, 0)
            found = availability.evaluate(self.state, "codex", "flux/gpt-x", mode="preflight", caller="task", now=NOW)
            self.assertIn("Flux 的每日额度用完了", found.detail)
            self.assertEqual(listed.call_count, 1)

    def test_the_hot_path_never_waits_on_antigravitys_extension_models(self):
        self.gateways_are(FLUX)
        backend = AntigravityBackend()
        ctx = make_context(self.state, state_dir=self.state, model="flux/gemini-4-neon")
        with mock.patch("covey.backends.agy.models.extension_models", return_value={}) as extra:
            self.assertTrue(availability.evaluate(self.state, "agy", "flux/gemini-4-neon", ctx=ctx, backend=backend,
                                                  caller="assist", now=NOW).usable)
            self.assertEqual(extra.call_count, 0)
            availability.evaluate(self.state, "agy", "flux/gemini-4-neon", ctx=ctx, backend=backend, mode="preflight",
                                  caller="task", now=NOW)
            self.assertEqual(extra.call_count, 1)

    def test_forget_drops_the_kept_logins_too(self):
        availability._logins["/absolute/claude"] = availability.time.monotonic()
        availability.forget()
        self.assertEqual(availability._logins, {})


class NativeLoginTest(Case):
    """The native sign-in is asked only of a route that signs with it (native, a turn relay, a gateway on the native
    account): never of a gateway gone or a provider retired, nor of dsh's gateway, whose readiness every caller says in
    the gateway's words."""

    def test_a_missing_or_retired_route_is_never_taken_for_a_missing_login(self):
        self.gateways_are(FLUX)
        logged_out = SimpleNamespace(stdout='{"loggedIn": false}', returncode=0)
        with mock.patch("shutil.which", return_value="/absolute/claude"), \
                mock.patch("subprocess.run", return_value=logged_out) as run:
            for model in ("gonegw/claude-opus-4-6", "magpie/claude-opus-4-6"):
                with self.subTest(model=model):
                    ctx = make_context(self.state, state_dir=self.state, model=model, backend_cmd=["claude"])
                    availability.check_or_raise("claude", ctx)
                    found = availability.evaluate(self.state, "claude", model, ctx=ctx, mode="preflight", caller="task",
                                                  now=NOW)
                    self.assertEqual((found.usable, found.code), (False, "model_unavailable"))
        run.assert_not_called()

    def test_dshs_gateway_without_its_key_is_said_alike_by_every_caller(self):
        ctx = make_context(self.state, state_dir=self.state, model="", backend_cmd=["dsh"])
        with mock.patch.dict(os.environ, {"ACME_API_KEY": ""}), \
                mock.patch("shutil.which", return_value="/absolute/dsh"):
            availability.check_or_raise("dsh", ctx)  # The start's own check says it, below.
            runtime = watched(preflight={"dsh": availability.local_check("dsh", ctx)})
            said = set()
            for caller, mode in (("task", "preflight"), ("failover", "preflight"), ("backup", "preflight"),
                                 ("switch_hint", "fast"), ("assist", "fast")):
                with self.subTest(caller=caller):
                    found = availability.evaluate(self.state, "dsh", "", runtime=runtime, ctx=ctx, mode=mode,
                                                  caller=caller, now=NOW)
                    self.assertEqual((found.usable, found.code, found.reason),
                                     (False, "authentication_error", "gateway_not_ready"))
                    said.add(found.detail)
            self.assertEqual(len(said), 1, said)


class RefusalShownTest(Case):
    """A turn refused before it starts: the card says the route's own words and offers another model, its refusal is
    no outcome of the route (so it does not hold the route a quarter of an hour once the key is there), and a backup's
    refusal is said in words, never its code."""

    def test_the_card_says_where_to_fix_a_missing_key_or_sign_in_and_offers_another_model(self):
        for said in ("模型网关「Flux」还没准备好（缺密钥，或插件没有就绪）：到网页「设置 → 插件」补上，或换个模型",
                     "这台机器上的 Antigravity 没有登录（也没有配多账号），这一轮没有开始；先在终端里跑一次 agy 登录，或换个模型"):
            with self.subTest(said=said[:12]):
                view = failure.failure_view({"status": "failed", "failure_code": "authentication_error",
                                             "failure_detail": said, "topic_id": "t1"})
                self.assertEqual(view["title"], said.rstrip("。"))
                self.assertIn(failure.SWITCH_MODEL, view["actions"])
        view = failure.failure_view({"status": "failed", "failure_code": "authentication_error", "topic_id": "t1"})
        self.assertIn("重新登录", view["title"])

    def test_a_refusal_before_the_start_is_not_observed(self):
        outcome = ExecutionOutcome("failed", "authentication_error", cleanup_confirmed=True, protection_confirmed=True)
        for refused, observed in ((True, 0), (False, 1)):
            with self.subTest(refused=refused):
                result = RunResult("没有开始", None, True, None, outcome, failure_detail="网关还没准备好",
                                   refused_before_start=refused)
                job = SimpleNamespace(session_id="", result_backend="codex", model="flux/gpt-x", interrupted=False,
                                      cancel_event=threading.Event(), native_session_claims=set())
                with mock.patch.object(turn_settle, "observe") as observe:
                    turn_settle.settle_turn(turn_settle.TurnResult(), result, SimpleNamespace(), job, sessions=mock.Mock(),
                                            session_id=None, revision=0, runtime=SimpleNamespace(log=print), prefix="codex")
                self.assertEqual(observe.call_count, observed)

    def test_a_backups_refusal_is_said_in_words(self):
        for why in ("backup_refused:authentication_error", "backup_refused:quota_exhausted", "backup_no_bridge_tools",
                    "backup_gateway_not_ready", "backup_somewhere_new"):
            with self.subTest(why=why):
                words = worker_failover.trouble_words(why)
                self.assertTrue(words)
                self.assertNotRegex(words, r"[a-z]+_[a-z]+")


class ObservedClearTest(Case):
    """A hard failure on a bucket stands its quarter of an hour until a later turn there succeeds: a later passing limit
    or crash of another model on the same account does not wash it out."""

    def test_only_a_later_success_clears_a_hard_failure(self):
        for first, later in (("quota_exhausted", "rate_limited"), ("authentication_error", "process_exit")):
            with self.subTest(first=first, later=later):
                runtime = watched(observations=[row("claude", "claude-opus-4-6", first, ago=100),
                                                row("claude", "claude-sonnet-4-6", later, ago=10)])
                found = availability.evaluate(self.state, "claude", "claude-opus-4-6", runtime=runtime, caller="assist",
                                              now=NOW)
                self.assertEqual((found.usable, found.code), (False, first))
        runtime = watched(observations=[row("claude", "claude-opus-4-6", "quota_exhausted", ago=100),
                                        row("claude", "claude-sonnet-4-6", "", ago=10, status="responded")])
        self.assertTrue(availability.evaluate(self.state, "claude", "claude-opus-4-6", runtime=runtime, caller="assist",
                                              now=NOW).usable)


if __name__ == "__main__":
    unittest.main()
