"""The ACP Harness (any agent that speaks Agent Client Protocol v1) over a scripted agent: configuration, off by default,
the handshake, a session new and resumed, the model, the agent's permission requests, stopping, and the failures."""
from __future__ import annotations

import dataclasses
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from support import FIXTURES, REPO, make_context
from covey.app import availability
from covey.app.harnesses import enabled_names
from covey.app.unified import UnifiedBridgeApp
from covey.backends.acp import bridge, errors
from covey.backends.acp.bridge import AcpBackend, ERROR_REPLY, permission_outcome
from covey.backends.acp.events import AcpEventAdapter
from covey.core import acp_agents, providers
from covey.core.harness import RunCallbacks, RunInputs, RunRequest
from covey.core.roster import NAMES
from covey.core.state import write_json

FAKE = FIXTURES / "harness/acp_agent.py"
RUN = "44444444-4444-4444-8444-444444444444"


def fake(**fields):
    return {"display": "Fake", "command": [sys.executable, "-I", str(FAKE)], **fields}


class AcpCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        clean = {k: v for k, v in os.environ.items() if not k.startswith("FAKE_ACP")}
        patch = mock.patch.dict(os.environ, {**clean, "FAKE_ACP_RECORD": str(self.root / "record.jsonl")}, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(acp_agents.configure, None)
        acp_agents.configure({"fake": fake()})
        self.backend = AcpBackend()
        (self.root / "work").mkdir()
        self.ctx = make_context(self.root / "work", state_dir=self.root / "state", model="fake/m-a", effort="", timeout=0,
                                backend_cmd=["acp"], options={"harness_id": "acp"})

    def scenario(self, name, **env):
        os.environ["FAKE_ACP_SCENARIO"] = name
        os.environ.update(env)

    def run_acp(self, session=None, cancel=None, ctx=None, prompt="做个任务"):
        events, replies, sessions = [], [], []
        result = self.backend.run(RunRequest(ctx or self.ctx, prompt, session_id=session, callbacks=RunCallbacks(
            event=lambda kind, data, control: events.append((kind, data)), session=sessions.append,
            verified_reply=replies.append), inputs=RunInputs(cancel or threading.Event(), run_id=RUN)))
        return result, events, [r for r in replies if r is not None], sessions

    def record(self):
        path = self.root / "record.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def requests(self, method):
        return [row for row in self.record() if row.get("method") == method]


class ConfigTests(unittest.TestCase):
    def tearDown(self):
        acp_agents.configure(None)

    def test_nothing_is_configured_by_default(self):
        acp_agents.configure(None)
        self.assertEqual(acp_agents.agents(), {})
        self.assertEqual([p for p in providers.providers() if p.harness == "acp"], [])
        self.assertFalse(acp_agents.configured({}))
        # Omitted list: the whole roster but acp; an explicit list naming it: left out all the same.
        self.assertEqual(enabled_names({}), tuple(name for name in NAMES if name != "acp"))
        self.assertEqual(enabled_names({"enabled_harnesses": ["codex", "acp"]}), ("codex",))
        self.assertEqual(enabled_names({"enabled_harnesses": ["acp"]}), tuple(name for name in NAMES if name != "acp"))

    def test_an_agent_turns_the_harness_on_and_is_a_provider_of_it(self):
        config = {"acp_agents": {"cursor": {"display": "Cursor", "command": ["/absolute/bin/cursor-agent", "acp"]}}}
        acp_agents.configure(config["acp_agents"])
        self.assertIn("acp", enabled_names(config))
        self.assertEqual(enabled_names({**config, "enabled_harnesses": ["claude"]}), ("claude",))
        self.assertEqual(enabled_names({**config, "enabled_harnesses": ["claude", "acp"]}), ("claude", "acp"))
        found = [p for p in providers.providers() if p.harness == "acp"]
        self.assertEqual([(p.key, p.name, p.prefix) for p in found], [("cursor", "Cursor", "cursor/")])
        self.assertEqual(providers.provider_of("acp", "cursor/composer-2.5").key, "cursor")
        self.assertEqual(providers.menu_name(found[0], "ACP"), "Cursor")

    def test_the_fields_are_checked(self):
        for fields in ({}, {"command": []}, {"command": "cursor-agent acp"}, {"command": ["x"], "oops": 1},
                       {"command": ["x"], "env": {"A": 1}}, {"command": ["x"], "models": [1]},
                       {"command": ["x"], "permission": "yes"}, {"command": ["x"], "error_map": {"(": "rate_limited"}}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                acp_agents.parse("a", fields)
        for name in ("Cursor", "1x", "", "a b"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                acp_agents.parse(name, {"command": ["x"]})
        with self.assertRaises(ValueError):
            acp_agents.configure(["not", "an", "object"])

    def test_the_command_has_the_approval_and_model_arguments_where_it_says_or_on_the_end(self):
        agent = acp_agents.parse("c", {"command": ["prog", "{approve_args}", "{model_args}", "acp"], "approve_args": ["--force"],
                                       "model_args": ["--model", "{model}"]})
        self.assertEqual(agent.argv("m1", auto=True), ["prog", "--force", "--model", "m1", "acp"])
        self.assertEqual(agent.argv("", auto=False), ["prog", "acp"])
        plain = acp_agents.parse("c", {"command": ["prog", "acp"], "approve_args": ["-y"], "model_args": ["-m={model}"]})
        self.assertEqual(plain.argv("m1", auto=True), ["prog", "acp", "-y", "-m=m1"])

    def test_a_models_prefix_names_its_agent(self):
        acp_agents.configure({"cursor": {"command": ["x"]}, "gem": {"command": ["y"]}})
        self.assertEqual(acp_agents.for_model("gem/pro[a=b]")[1], "pro[a=b]")
        self.assertEqual(acp_agents.for_model("gem/pro")[0].name, "gem")
        self.assertEqual(acp_agents.for_model("other/x"), (None, "other/x"))
        self.assertEqual(acp_agents.for_model("")[0], None)

    def test_the_permission_of_an_agent_overrides_the_harnesss(self):
        agent = acp_agents.parse("a", {"command": ["x"], "permission": "safe"})
        self.assertFalse(agent.auto(True))
        self.assertTrue(acp_agents.parse("a", {"command": ["x"], "permission": "auto"}).auto(False))
        self.assertTrue(acp_agents.parse("a", {"command": ["x"]}).auto(True))


class UnifiedBridgeTests(unittest.TestCase):
    """The Bridge starts the Harness only with an agent configured."""

    def bridge(self, config):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        (root / "work").mkdir()
        path = root / "harnesses.json"
        write_json(path, config)
        app = UnifiedBridgeApp(script_path=REPO / "bin/covey_bridge.py")
        app.build_context(app.build_parser().parse_args(["--workdir", str(root / "work"), "--state-dir", str(root / "state"),
                                                         "--profile", "unit", "--harness-config", str(path)]))
        self.addCleanup(acp_agents.configure, None)
        return app

    def test_without_agents_the_bridge_has_no_acp(self):
        app = self.bridge({})
        self.assertNotIn("acp", app.apps)
        self.assertNotIn("acp", app.harnesses)

    def test_with_an_agent_the_bridge_has_it_and_its_context_is_the_harnesss(self):
        app = self.bridge({"acp_agents": {"fake": fake()}})
        self.assertIn("acp", app.apps)
        ctx = app.harnesses["acp"].context
        self.assertEqual((ctx.options["harness_id"], ctx.skip_permissions, ctx.timeout), ("acp", True, 0))
        self.assertEqual(app.apps["acp"].spec.session_filename, "acp_session_id")

    def test_the_options_of_the_harness_are_read_from_harnesses_json(self):
        app = self.bridge({"acp_agents": {"fake": fake()},
                           "harnesses": {"acp": {"args": ["--no-skip-permissions", "--acp-timeout", "90"]}}})
        ctx = app.harnesses["acp"].context
        self.assertEqual((ctx.skip_permissions, ctx.timeout), (False, 90))

    def test_readiness_asks_for_one_agents_program(self):
        acp_agents.configure({"fake": {"command": ["/absolute/does-not-exist/acp-agent"]}})
        self.addCleanup(acp_agents.configure, None)
        ctx = make_context(Path("/nonexistent"), backend_cmd=["acp"])
        self.assertEqual(availability.local_check("acp", ctx)["reason"], "executable_missing")
        acp_agents.configure({"fake": fake(), "gone": {"command": ["/absolute/does-not-exist/acp-agent"]}})
        self.assertEqual(availability.local_check("acp", ctx)["status"], "configured")


class TurnTests(AcpCase):
    def test_a_turn_is_verified_and_its_events_are_public_only(self):
        result, events, replies, sessions = self.run_acp()
        self.assertFalse(result.is_error, result.text)
        self.assertEqual(result.text, "完成：FAKE-ANSWER [permission=allow-once]")
        self.assertEqual((result.session_id, sessions), ("fake:sess-fake-1", ["fake:sess-fake-1"]))
        self.assertTrue(result.outcome.resume_allowed)
        self.assertEqual((replies[-1].backend, replies[-1].session_id), ("acp", "fake:sess-fake-1"))
        self.assertEqual(replies[-1].fingerprint, result.outcome.reply_fingerprint)
        self.assertNotIn("PRIVATE THOUGHT", json.dumps(events, ensure_ascii=False))
        notes = [d["text"] for k, d in events if k == "progress_note"]
        self.assertEqual(notes, ["先看一下目录"])
        steps = [d for k, d in events if k == "tool" and d["id"] != "acp-plan"]
        self.assertEqual([(s["name"], s["detail"], s["status"]) for s in steps],
                         [("bash", "Terminal", "running"), ("bash", "ls", "running"), ("bash", "ls", "done")])
        self.assertNotIn("\n", steps[0]["id"])  # The agent's tool call id has a line break in it.
        plan = [d for k, d in events if k == "tool" and d["id"] == "acp-plan"]
        self.assertEqual(plan[0]["detail"], "→ 列目录；· 回答")
        self.assertEqual(plan[-1]["status"], "done")
        usage = [d for k, d in events if k == "token_usage"][-1]
        usage.pop("generation_seconds")
        self.assertEqual(usage, {"output_tokens": 7, "input_tokens": 190, "cache_read_tokens": 90, "cache_write_tokens": 0,
                                 "measured_output_tokens": 0, "context_tokens": 1234, "context_window": 200000})
        self.assertEqual(events[-1][0], "trace_finished")
        self.assertEqual(events[[k for k, _ in events].index("answer_snapshot")][1], {"text": "先看一下目录"})

    def test_the_handshake_and_the_session_are_what_acp_v1_says(self):
        self.run_acp()
        methods = [row["method"] for row in self.record() if "method" in row]
        self.assertEqual(methods, ["initialize", "session/new", "session/prompt"])  # m-a is the session's own model already.
        init = self.requests("initialize")[0]["params"]
        self.assertEqual(init["protocolVersion"], 1)
        self.assertEqual(init["clientCapabilities"], {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False})
        new = self.requests("session/new")[0]["params"]
        self.assertEqual((new["cwd"], new["mcpServers"]), (str(self.ctx.workdir), []))
        prompt = self.requests("session/prompt")[0]["params"]
        self.assertEqual(prompt, {"sessionId": "sess-fake-1", "prompt": [{"type": "text", "text": "做个任务"}]})

    def test_a_session_of_the_agent_is_loaded_and_its_replayed_history_is_not_the_answer(self):
        result, events, _replies, sessions = self.run_acp(session="fake:sess-fake-1")
        self.assertFalse(result.is_error, result.text)
        self.assertNotIn("OLD HISTORY", result.text)
        self.assertNotIn("OLD HISTORY", json.dumps(events, ensure_ascii=False))
        load = self.requests("session/load")[0]["params"]
        self.assertEqual((load["sessionId"], load["cwd"], load["mcpServers"]), ("sess-fake-1", str(self.ctx.workdir), []))
        self.assertEqual(self.requests("session/new"), [])
        self.assertEqual(sessions, ["fake:sess-fake-1"])
        self.assertEqual([d for k, d in events if k == "progress_note" and d["id"] == "acp-session"], [])

    def test_an_agent_that_cannot_load_gets_a_new_session_and_the_turn_says_so(self):
        self.scenario("ok", FAKE_ACP_LOAD="0")
        result, events, _r, _s = self.run_acp(session="fake:old-session")
        self.assertFalse(result.is_error, result.text)
        self.assertEqual(self.requests("session/load"), [])
        self.assertEqual(len(self.requests("session/new")), 1)
        said = [d["text"] for k, d in events if k == "progress_note" and d["id"] == "acp-session"]
        self.assertIn("不支持续接", said[0])

    def test_a_load_the_agent_refuses_falls_back_to_a_new_session_and_says_so(self):
        self.scenario("load-fails")
        result, events, _r, _s = self.run_acp(session="fake:old-session")
        self.assertFalse(result.is_error, result.text)
        self.assertEqual((len(self.requests("session/load")), len(self.requests("session/new"))), (1, 1))
        said = [d["text"] for k, d in events if k == "progress_note" and d["id"] == "acp-session"]
        self.assertIn("续接失败", said[0])
        self.assertIn("Session not found", said[0])

    def test_a_session_of_another_agent_is_not_loaded(self):
        result, events, _r, _s = self.run_acp(session="gemini:sess-other")
        self.assertFalse(result.is_error, result.text)
        self.assertEqual(self.requests("session/load"), [])
        said = [d["text"] for k, d in events if k == "progress_note" and d["id"] == "acp-session"]
        self.assertIn("别的 agent", said[0])

    def test_an_agent_that_asks_for_authentication_is_authenticated_once(self):
        self.scenario("auth")
        result, _e, _r, _s = self.run_acp()
        self.assertFalse(result.is_error, result.text)
        self.assertEqual(self.requests("authenticate")[0]["params"], {"methodId": "fake_login"})
        self.assertEqual(len(self.requests("session/new")), 2)

    def test_the_stderr_of_the_agent_is_filtered_by_its_own_patterns(self):
        acp_agents.configure({"fake": fake(stderr_ignore=["^NOISE"])})
        self.scenario("exit")
        result, *_ = self.run_acp()
        self.assertEqual(result.outcome.error_code, "authentication_error")
        self.assertNotIn("NOISE", result.backend_said)
        self.assertIn("real warning", result.backend_said)


class ModelTests(AcpCase):
    def test_the_model_is_set_on_the_session_when_it_is_not_the_sessions_own(self):
        ctx = dataclasses.replace(self.ctx, model="fake/m-b[fast=true]")
        result, *_ = self.run_acp(ctx=ctx)
        self.assertFalse(result.is_error, result.text)
        self.assertEqual(self.requests("session/set_model")[0]["params"], {"sessionId": "sess-fake-1", "modelId": "m-b[fast=true]"})
        methods = [row["method"] for row in self.record() if "method" in row]
        self.assertLess(methods.index("session/set_model"), methods.index("session/prompt"))

    def test_a_model_config_option_is_set_the_way_acp_sets_options(self):
        self.scenario("ok", FAKE_ACP_MODELS="config")
        result, *_ = self.run_acp(ctx=dataclasses.replace(self.ctx, model="fake/c-b"))
        self.assertFalse(result.is_error, result.text)
        self.assertEqual(self.requests("session/set_config_option")[0]["params"],
                         {"sessionId": "sess-fake-1", "configId": "model", "value": "c-b"})

    def test_a_model_the_session_does_not_offer_fails_the_turn_before_the_prompt(self):
        result, *_ = self.run_acp(ctx=dataclasses.replace(self.ctx, model="fake/nope"))
        self.assertTrue(result.is_error)
        self.assertEqual(result.outcome.error_code, "root_failed")
        self.assertIn("没有模型 nope", result.failure_detail)
        self.assertEqual(self.requests("session/prompt"), [])

    def test_a_turn_on_a_model_of_no_configured_agent_is_refused(self):
        with self.assertRaises(ValueError):
            self.run_acp(ctx=dataclasses.replace(self.ctx, model="gone/x"))
        acp_agents.configure(None)
        with self.assertRaisesRegex(ValueError, "没有配置 ACP agent"):
            self.run_acp()

    def test_the_catalog_is_what_a_session_says_with_same_named_models_told_apart(self):
        catalog = self.backend.refresh_model_catalog(self.ctx)
        self.assertEqual({k: v["display_name"] for k, v in catalog.items()}, {
            "fake/m-a": "Model A", "fake/m-b[fast=true]": "Model B [fast=true]", "fake/m-b[fast=false]": "Model B [fast=false]"})
        self.assertEqual(self.backend.model_catalog(self.ctx).keys(), catalog.keys())
        self.assertEqual(len(self.requests("initialize")), 1)
        self.backend.refresh_model_catalog(self.ctx)  # Fresh: no process again.
        self.assertEqual(len(self.requests("initialize")), 1)

    def test_the_catalog_may_come_from_the_config_or_a_command(self):
        acp_agents.configure({"fake": fake(models={"a": "Alpha", "b": ""})})
        self.assertEqual(self.backend.refresh_model_catalog(self.ctx).keys(), {"fake/a", "fake/b"})
        listing = self.root / "list.py"
        listing.write_text("print('x-1  First one')\nprint('x-2')\n")
        acp_agents.configure({"fake": fake(models_command=[sys.executable, "-I", str(listing)])})
        catalog = self.backend.refresh_model_catalog(self.ctx)
        self.assertEqual({k: v["display_name"] for k, v in catalog.items()}, {"fake/x-1": "First one", "fake/x-2": "x-2"})
        self.assertEqual(self.requests("initialize"), [])

    def test_no_agent_or_no_models_is_a_catalog_that_says_so(self):
        acp_agents.configure(None)
        with self.assertRaisesRegex(ValueError, "没有配置 ACP agent"):
            self.backend.refresh_model_catalog(self.ctx)
        self.assertEqual(self.backend.model_catalog(self.ctx), {})
        acp_agents.configure({"fake": fake()})
        self.scenario("ok", FAKE_ACP_MODELS="none")
        with self.assertRaisesRegex(ValueError, "没有模型列表"):
            self.backend.refresh_model_catalog(self.ctx)

    def test_an_agent_that_never_answers_the_probe_is_given_up_on(self):
        self.scenario("hang-new")
        started = time.monotonic()
        with mock.patch.object(bridge, "PROBE_SECONDS", 0.6), self.assertRaisesRegex(ValueError, "没有给出模型"):
            self.backend.refresh_model_catalog(self.ctx)
        self.assertLess(time.monotonic() - started, 15)

    def test_an_empty_model_becomes_the_first_of_the_catalog(self):
        self.backend.refresh_model_catalog(self.ctx)
        self.assertEqual(self.backend.normalize_model_settings(self.ctx, "", "high"), ("fake/m-a", ""))
        self.assertEqual(self.backend.normalize_model_settings(self.ctx, "fake/m-b[fast=true]", "high")[0], "fake/m-b[fast=true]")
        with self.assertRaises(ValueError):
            self.backend.normalize_model_settings(self.ctx, "gone/x", "")


class PermissionTests(AcpCase):
    def chosen(self):
        outcomes = [row["result"]["outcome"] for row in self.record() if row.get("id") == 100 and "method" not in row]
        return outcomes[0]

    def test_a_full_auto_turn_approves_every_request(self):
        result, *_ = self.run_acp()
        self.assertEqual(self.chosen(), {"outcome": "selected", "optionId": "allow-once"})
        self.assertTrue(result.text.endswith("[permission=allow-once]"))

    def test_the_default_turn_refuses_a_change_and_says_so_without_waiting(self):
        ctx = dataclasses.replace(self.ctx, skip_permissions=False)
        result, events, *_ = self.run_acp(ctx=ctx)
        self.assertEqual(self.chosen(), {"outcome": "selected", "optionId": "reject-once"})
        self.assertTrue(result.text.endswith("[permission=reject-once]"))
        refused = [d["text"] for k, d in events if k == "progress_note" and d["id"].startswith("acp-refused")]
        self.assertEqual(refused, ["默认权限拒绝了：`ls`"])
        failed = [d for k, d in events if k == "tool" and d["id"] != "acp-plan"]
        self.assertEqual(failed[-1]["status"], "failed")

    def test_the_default_turn_lets_reading_through(self):
        self.scenario("permission-read")
        result, *_ = self.run_acp(ctx=dataclasses.replace(self.ctx, skip_permissions=False))
        self.assertEqual(self.chosen(), {"outcome": "selected", "optionId": "allow-once"})
        self.assertTrue(result.text.endswith("[permission=allow-once]"))

    def test_an_agents_own_permission_beats_the_harnesss(self):
        acp_agents.configure({"fake": fake(permission="safe")})
        self.run_acp()
        self.assertEqual(self.chosen()["optionId"], "reject-once")

    def test_the_choice_by_kind(self):
        options = [{"optionId": "a", "kind": "allow_always"}, {"optionId": "o", "kind": "allow_once"},
                   {"optionId": "r", "kind": "reject_always"}]
        self.assertEqual(permission_outcome(options, True, "edit", "")[0]["outcome"]["optionId"], "o")
        self.assertEqual(permission_outcome(options, False, "execute", ""), ({"outcome": {"outcome": "selected", "optionId": "r"}}, True))
        self.assertEqual(permission_outcome(options, False, "search", "")[1], False)
        self.assertEqual(permission_outcome([], True, "edit", "")[0], {"outcome": {"outcome": "cancelled"}})
        self.assertEqual(permission_outcome([{"optionId": "a", "kind": "allow_always"}], False, "edit", "")[0],
                         {"outcome": {"outcome": "cancelled"}})

    def test_a_request_the_client_does_not_implement_is_answered_with_an_error(self):
        # fs and terminal are not declared; an agent that sends one anyway gets -32601 and is not left waiting.
        self.run_acp()
        self.assertEqual([row for row in self.record() if row.get("error")], [])


class StopTests(AcpCase):
    def stop_after(self, seconds, event):
        timer = threading.Timer(seconds, event.set)
        timer.start()
        self.addCleanup(timer.cancel)

    def test_a_stop_is_session_cancel_and_the_turn_ends_cancelled(self):
        self.scenario("cancel")
        cancel = threading.Event()
        self.stop_after(1.0, cancel)
        started = time.monotonic()
        result, events, replies, _s = self.run_acp(cancel=cancel)
        self.assertLess(time.monotonic() - started, 6)
        self.assertEqual((result.is_error, result.outcome.status, result.outcome.error_code), (True, "cancelled", "cancelled"))
        self.assertEqual(self.requests("session/cancel")[0]["params"], {"sessionId": "sess-fake-1"})
        self.assertEqual(replies, [])  # No reply was authorized.
        self.assertEqual(events[-1][0], "trace_finished")

    def test_an_agent_that_does_not_answer_the_cancel_is_stopped_with_its_group(self):
        self.scenario("hang-cancel")
        cancel = threading.Event()
        self.stop_after(1.0, cancel)
        with mock.patch.object(bridge, "CANCEL_GRACE", 0.5):
            result, *_ = self.run_acp(cancel=cancel)
        self.assertEqual(result.outcome.error_code, "cancelled")
        self.assertTrue(result.outcome.cleanup_confirmed)

    def test_a_stop_before_the_start_never_starts_the_agent(self):
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(Exception):
            self.run_acp(cancel=cancel)
        self.assertEqual(self.record(), [])

    def test_a_timeout_cancels_the_turn_and_is_a_timeout(self):
        self.scenario("cancel")
        result, *_ = self.run_acp(ctx=dataclasses.replace(self.ctx, timeout=1))
        self.assertEqual((result.outcome.status, result.outcome.error_code), ("timed_out", "timeout"))
        self.assertEqual(len(self.requests("session/cancel")), 1)


class FailureTests(AcpCase):
    def failed(self, scenario, **env):
        self.scenario(scenario, **env)
        result, events, replies, _s = self.run_acp()
        self.assertTrue(result.is_error, result.text)
        self.assertEqual([r for r in replies if r is not None], [])
        return result

    def test_an_error_answer_is_classified_by_its_words(self):
        result = self.failed("error")
        self.assertEqual(result.outcome.error_code, "rate_limited")
        self.assertIn("429", result.backend_said)
        self.assertIn("Fake（ACP）", result.text)

    def test_an_exit_with_a_word_on_stderr_is_classified_by_it(self):
        self.assertEqual(self.failed("exit").outcome.error_code, "authentication_error")

    def test_an_agent_that_prints_its_error_as_its_reply_is_a_failure_not_an_answer(self):
        result = self.failed("error-text")
        self.assertEqual(result.outcome.error_code, "server_fault")
        self.assertIn("keepalive", result.backend_said)
        self.assertTrue(ERROR_REPLY.match("Error: RetriableError: x"))
        self.assertFalse(ERROR_REPLY.match("Error handling is done in the retry loop."))

    def test_an_answer_with_no_text_is_no_reply(self):
        self.assertEqual(self.failed("empty").outcome.error_code, "output_missing")

    def test_a_refusal_or_a_cut_off_turn_is_a_failure_with_its_stop_reason(self):
        result = self.failed("refusal")
        self.assertEqual(result.outcome.error_code, "root_failed")
        self.assertIn("stopReason=refusal", result.failure_detail)

    def test_a_protocol_version_the_client_does_not_speak_is_refused(self):
        result = self.failed("version")
        self.assertEqual(result.outcome.error_code, "root_failed")
        self.assertIn("协议版本", result.backend_said)

    def test_a_session_without_an_id_is_refused(self):
        self.assertTrue(self.failed("no-session-id").is_error)

    def test_lines_that_are_no_json_are_dropped_and_the_turn_goes_on(self):
        self.scenario("garbage")
        result, *_ = self.run_acp()
        self.assertFalse(result.is_error, result.text)

    def test_a_program_that_is_not_there_is_a_process_failure(self):
        acp_agents.configure({"fake": {"command": ["/absolute/does-not-exist/acp-agent"]}})
        result, *_ = self.run_acp()
        self.assertEqual(result.outcome.error_code, "process_exit")

    def test_an_agents_own_error_map_comes_before_the_built_in_words(self):
        acp_agents.configure({"fake": fake(error_map={"Too Many": "quota_exhausted", "x": "not-a-code"})})
        self.assertEqual(self.failed("error").outcome.error_code, "quota_exhausted")
        agent = acp_agents.agents()["fake"]
        self.assertEqual(errors.classify(agent, "x"), "root_failed")
        self.assertEqual(errors.classify(agent, "something", errors.AUTH_REQUIRED), "authentication_error")
        for words, code in (("Please log in", "authentication_error"), ("insufficient balance", "quota_exhausted"),
                            ("503 Service Unavailable", "server_fault"), ("whatever", "root_failed")):
            with self.subTest(words=words):
                self.assertEqual(errors.classify(agent, words), code)


class AdapterTests(unittest.TestCase):
    def adapter(self):
        self.events, self.clock = [], iter(range(1, 1000))
        return AcpEventAdapter(lambda kind, data: self.events.append((kind, dict(data))), lambda: float(next(self.clock)))

    def test_the_reply_is_what_the_agent_said_last(self):
        adapter = self.adapter()
        adapter.accept({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "before"}})
        adapter.accept({"sessionUpdate": "tool_call", "toolCallId": "t", "kind": "read", "title": "x", "locations": [{"path": "/a/b"}]})
        adapter.accept({"sessionUpdate": "tool_call_update", "toolCallId": "t", "status": "completed"})
        self.assertEqual(adapter.final(), "before")  # Nothing after the tool call: the last words there are.
        adapter.accept({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "after"}})
        self.assertEqual(adapter.final(), "after")
        tool = [d for k, d in self.events if k == "tool"]
        self.assertEqual((tool[0]["name"], tool[0]["detail"], tool[-1]["status"]), ("read", "/a/b", "done"))

    def test_what_is_not_text_or_not_known_is_not_shown(self):
        adapter = self.adapter()
        for update in ({"sessionUpdate": "agent_message_chunk", "content": {"type": "image", "data": "x"}},
                       {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "secret"}},
                       {"sessionUpdate": "user_message_chunk", "content": {"type": "text", "text": "mine"}},
                       {"sessionUpdate": "session_info_update", "title": "t"}, {"sessionUpdate": "plan", "entries": []},
                       {"sessionUpdate": "tool_call", "toolCallId": ""}, {"sessionUpdate": "tool_call_update"}, {}):
            adapter.accept(update)
        self.assertEqual((self.events, adapter.final()), ([], ""))

    def test_a_step_still_running_at_the_end_ends_with_the_turn(self):
        adapter = self.adapter()
        adapter.accept({"sessionUpdate": "tool_update_unknown"})
        adapter.accept({"sessionUpdate": "tool_call_update", "toolCallId": "u", "title": "late", "kind": "other"})
        adapter.finish(9.0, False)
        steps = [d for k, d in self.events if k == "tool"]
        self.assertEqual([(s["name"], s["status"]) for s in steps], [("tool", "running"), ("tool", "failed")])
        self.assertNotIn("token_usage", [k for k, _ in self.events])  # An agent that reports no use says none.


if __name__ == "__main__":
    unittest.main()
