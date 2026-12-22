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
from covey.app.questions.native_questions import NativeQuestions
from covey.backends.acp import bridge, client, control as acp_control, errors, events, offer as offers
from covey.backends.acp.bridge import AcpBackend, ERROR_REPLY, permission_outcome
from covey.backends.acp.events import AcpEventAdapter
from covey.core import acp_agents, providers
from covey.core.harness import CONSULT, READ, TOOL_LIMIT, RunCallbacks, RunInputs, RunRequest
from covey.core.steer import SteerRefused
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


class ConnectionCloseTests(unittest.TestCase):
    def test_closing_an_agent_that_exited_still_kills_what_its_commands_left_in_its_group(self):
        # end() returned at once for an agent that had exited, and the SIGKILL to its group after it signalled
        # nothing (signal_group does nothing once the leader is gone): a daemon or build it started stayed for good.
        from support.processes import wait_gone
        with tempfile.TemporaryDirectory() as tmp:
            pid_file = Path(tmp) / "left-pid"
            child_code = (f"import os, pathlib, time; pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid())); "
                          "time.sleep(60)")
            agent_code = ("import pathlib, subprocess, sys, time\n"
                          f"subprocess.Popen([sys.executable, '-c', {child_code!r}], stdin=subprocess.DEVNULL, "
                          "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
                          f"f=pathlib.Path({str(pid_file)!r})\n"
                          "while not (f.exists() and f.read_text()): time.sleep(.01)\n")
            connection = client.Connection([sys.executable, "-c", agent_code], cwd=tmp, env=dict(os.environ))
            connection.process.wait(timeout=10)  # The agent itself is gone; what it started is not.
            self.assertTrue(connection.close())
            self.assertTrue(wait_gone(pid_file, timeout=5))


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

    def test_the_dialect_and_the_verified_holds_are_checked_and_off_by_default(self):
        plain = acp_agents.parse("a", {"command": ["x"]})
        self.assertEqual((plain.quota_notice, plain.drops_images, plain.session_lost, plain.question_requests, plain.verified),
                         ((), False, (), (), ()))
        self.assertIsNone(plain.quota("quota exhausted"))
        self.assertFalse(plain.lost("session not found") or plain.asks({"kind": "other", "title": "ask"}))
        for fields in ({"quota_notice": "quota"}, {"session_lost": ["("]}, {"question_requests": [1]},
                       {"drops_images": "yes"}, {"verified": ["unknown_hold"]}, {"verified": "read_only"}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                acp_agents.parse("a", {"command": ["x"], **fields})
        agent = acp_agents.parse("a", {"command": ["x"], "quota_notice": [r"quota.*reset after (?P<reset>\w+)"],
                                       "session_lost": ["conversation .* not found"], "question_requests": ["^interaction_"],
                                       "drops_images": True, "verified": ["read_only", "read_only", "consult", "ask_once", "bridge_tools"]})
        self.assertEqual(agent.quota("Your quota will reset after 2h31m10s").group("reset"), "2h31m10s")
        self.assertTrue(agent.lost("conversation abc not found"))
        self.assertTrue(agent.asks({"kind": "other", "toolCallId": "interaction_7", "title": "Pick"}))
        self.assertFalse(agent.asks({"kind": "execute", "toolCallId": "call-1", "title": "ls"}))
        self.assertEqual(agent.verified, ("read_only", "consult", "ask_once", "bridge_tools"))
        self.assertTrue(agent.drops_images and agent.verifies("consult"))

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
        # No file system or terminal of Covey's; compactions, notices, subagents and form elicitation are declared.
        self.assertEqual(init["clientCapabilities"], {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False,
                                                      "session": {"compaction": {}, "notices": {}}, "subagents": {},
                                                      "elicitation": {"form": {}}})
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
        self.assertEqual(result.outcome.error_code, "model_unavailable")  # Its card says to switch: a retry never gets it.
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

    def test_non_auth_rate_limit_and_server_fault_trigger_auto_retry(self):
        from covey.app.turns import auto_retry
        from covey.core import gates
        from covey.core.result import ExecutionOutcome
        from support import make_job
        from types import SimpleNamespace

        agent = acp_agents.agents()["fake"]
        for rpc_code in (-32001, -32603, None):
            with self.subTest(rpc_code=rpc_code):
                self.assertEqual(
                    errors.classify(agent, "Upstream rate limit reached (HTTP 429).", rpc_code),
                    "rate_limited",
                )
                self.assertEqual(
                    errors.classify(agent, "HTTP 502 Bad Gateway", rpc_code),
                    "server_fault",
                )
        # Known -32000 remains strictly authentication_error (never retried).
        self.assertEqual(
            errors.classify(agent, "Authentication required (HTTP 401)", errors.AUTH_REQUIRED),
            "authentication_error",
        )

        caps = self.backend.capabilities(self.ctx)
        self.assertEqual(caps.retry, frozenset({gates.RATE_LIMITED, gates.SERVER_FAULT}))
        fake_app = SimpleNamespace(backend=self.backend, harness=SimpleNamespace(context=self.ctx, backend=self.backend))
        self.assertTrue(auto_retry.applies(fake_app, self.ctx, auto_retry.RATE_LIMITED))
        self.assertTrue(auto_retry.applies(fake_app, self.ctx, auto_retry.SERVER_FAULT))

        job = make_job(job_id=7, message_id="om_acp_retry", topic_id="t" * 32, chat_id="oc_chat",
                       harness_capabilities=caps)
        rate_turn = SimpleNamespace(outcome=ExecutionOutcome("failed", "rate_limited"),
                                    verified_delivery=None, limit=None)
        fault_turn = SimpleNamespace(outcome=ExecutionOutcome("failed", "server_fault"),
                                     verified_delivery=None, limit=None)
        auth_turn = SimpleNamespace(outcome=ExecutionOutcome("failed", "authentication_error"),
                                    verified_delivery=None, limit=None)
        rate_plan = auto_retry.plan(fake_app, self.ctx, job, rate_turn)
        fault_plan = auto_retry.plan(fake_app, self.ctx, job, fault_turn)
        auth_plan = auto_retry.plan(fake_app, self.ctx, job, auth_turn)
        self.assertIsNotNone(rate_plan)
        self.assertEqual(rate_plan.kind, auto_retry.RATE_LIMITED)
        self.assertIsNotNone(fault_plan)
        self.assertEqual(fault_plan.kind, auto_retry.SERVER_FAULT)
        self.assertIsNone(auth_plan)


EVERYTHING = "resume,image,system,steering,fork,mcp"
PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000")


class NegotiationTests(AcpCase):
    """What ``initialize`` offered lights the next turn's capabilities (backends/acp/offer.py), and each lit item does what
    it says in the turn that negotiated it; ``read_only`` and ``consult`` never light up by an offer."""

    def caps(self, ctx=None):
        return self.backend.capabilities(ctx or self.ctx)

    def turn(self, ctx=None, **kwargs):
        """One turn observed whole: (result, [(kind, data, control)], controls, sessions)."""
        events, controls, sessions = [], [], []
        result = self.backend.run(RunRequest(ctx or self.ctx, kwargs.pop("prompt", "做个任务"), session_id=kwargs.pop("session", None),
                                             instructions=kwargs.pop("instructions", ""), callbacks=RunCallbacks(
            event=lambda kind, data, control: (events.append((kind, data, control)), kwargs.get("on_event", lambda *a: None)(kind, data, control)),
            control=controls.append, session=sessions.append), inputs=RunInputs(threading.Event(), run_id=RUN,
                                                                                 attachments=tuple(kwargs.pop("attachments", ())))))
        return result, events, controls, sessions

    def test_nothing_is_lit_before_the_agents_first_turn_and_a_turn_keeps_its_offer(self):
        expected_base = offers.lit(acp_agents.agents()["fake"], None, live_questions=True)
        self.assertEqual(self.caps(), expected_base)
        self.assertTrue(expected_base.questions and expected_base.rate_limit_retry and expected_base.fault_retry)
        self.scenario("ok", FAKE_ACP_CAPS=EVERYTHING)
        self.turn()
        saved = offers.saved(self.ctx, acp_agents.agents()["fake"])
        self.assertEqual(saved, offers.Offer(load=True, resume=True, image=True, mcp=True, mcp_http=True, system_prompt=True,
                                             steering=True, fork=True))
        acp_agents.configure({"fake": fake(command=[sys.executable, "-I", str(FAKE), "--other"])})
        self.assertIsNone(offers.saved(self.ctx, acp_agents.agents()["fake"]), "a changed command forgets the old offer")

    def test_what_an_agent_offered_lights_its_next_turns_capabilities_and_nothing_else(self):
        self.scenario("ok", FAKE_ACP_CAPS=EVERYTHING)
        self.turn()
        caps = self.caps()
        self.assertEqual((caps.steering, caps.native_fork, caps.system_instructions, caps.system_refresh, caps.image_bytes > 0),
                         (True, True, True, "compaction", True))
        # Live questions and rate-limit/server-fault retry stay on; no question_tool for butler, no Bridge tools or rewind.
        self.assertEqual((caps.questions, caps.question_tool, caps.rate_limit_retry, caps.fault_retry,
                          caps.bridge_tools, caps.compaction, caps.rewind),
                         (True, "", True, True, False, False, False))
        self.scenario("ok", FAKE_ACP_CAPS="")
        self.turn()
        expected_base = offers.lit(acp_agents.agents()["fake"], None, live_questions=True)
        self.assertEqual(self.caps(), expected_base, "an agent that offers less lights less from its next turn")

    def test_read_only_and_consult_are_never_lit_by_an_offer_only_by_verified(self):
        self.scenario("ok", FAKE_ACP_CAPS=EVERYTHING)
        self.turn()
        self.assertEqual((self.caps().read_only, self.caps().collab), (False, False))
        full = offers.Offer(**{name: True for name in offers.Offer.__dataclass_fields__})
        for verified, lit in (([], (False, False)), (["read_only"], (True, False)), (["consult"], (False, False)),
                              (["read_only", "consult"], (True, True))):
            with self.subTest(verified=verified):
                agent = acp_agents.parse("fake", fake(verified=verified))
                caps = offers.lit(agent, full, live_questions=True)
                self.assertEqual((caps.read_only, caps.collab), lit)
                self.assertEqual((offers.lit(agent, None).read_only, offers.lit(agent, None).collab), lit)

    def test_a_held_turn_runs_only_on_a_verified_agent_and_lets_only_reading_through(self):
        for limit in (READ, CONSULT):
            with self.subTest(limit=limit):
                ctx = dataclasses.replace(self.ctx, options={**self.ctx.options, TOOL_LIMIT: limit})
                result, *_ = self.turn(ctx)
                self.assertEqual(result.outcome.error_code, "read_only_refused")
                self.assertIn("verified", result.failure_detail)
        self.assertEqual(self.record(), [], "no agent was started")
        acp_agents.configure({"fake": fake(verified=["read_only", "consult"], approve_args=["--yolo"])})
        ctx = dataclasses.replace(self.ctx, skip_permissions=True, options={**self.ctx.options, TOOL_LIMIT: READ})
        for scenario, chosen in (("ok", "reject-once"), ("permission-fetch", "reject-once"), ("permission-read", "allow-once")):
            with self.subTest(scenario=scenario):
                self.scenario(scenario)
                with mock.patch.object(bridge.client, "Connection", wraps=bridge.client.Connection) as started:
                    result, events, *_ = self.turn(ctx)
                self.assertIn(f"[permission={chosen}]", result.text)
                self.assertNotIn("--yolo", started.call_args.args[0], "a held turn never runs full automatic")
        refusals = [d["text"] for k, d, _ in events if k == "progress_note" and d["id"].startswith("acp-refused-")]
        self.assertEqual(refusals, [], "reading went through")
        self.scenario("ok")
        _result, events, *_ = self.turn(ctx)
        refusals = [d["text"] for k, d, _ in events if k == "progress_note" and d["id"].startswith("acp-refused-")]
        self.assertTrue(refusals and refusals[0].startswith("只读限制拒绝了"), refusals)

    def test_a_topics_session_is_resumed_without_its_history_when_the_agent_offers_resume(self):
        self.scenario("ok", FAKE_ACP_CAPS="resume")
        result, events, _c, sessions = self.turn(session="fake:sess-fake-1")
        self.assertFalse(result.is_error, result.text)
        resume = self.requests("session/resume")[0]["params"]
        self.assertEqual((resume["sessionId"], resume["cwd"]), ("sess-fake-1", str(self.ctx.workdir)))
        self.assertEqual((self.requests("session/load"), self.requests("session/new")), ([], []))
        self.assertEqual(sessions, ["fake:sess-fake-1"])

    def test_a_session_the_agent_says_it_lost_goes_on_in_a_new_one_that_says_so(self):
        acp_agents.configure({"fake": fake(session_lost=[r"Session not found: \S+"])})
        for scenario, caps in (("lost-load", "resume"), ("lost-load", ""), ("not-found", "resume"), ("lost-exit", "resume")):
            with self.subTest(scenario=scenario, caps=caps):
                (self.root / "record.jsonl").unlink(missing_ok=True)
                self.scenario(scenario, FAKE_ACP_CAPS=caps)
                result, events, _c, sessions = self.turn(session="fake:old-session")
                self.assertFalse(result.is_error, result.text)
                self.assertEqual(sessions[-1], "fake:sess-fake-1")
                said = [d["text"] for k, d, _ in events if k == "progress_note" and d["id"] == "acp-session"]
                self.assertEqual(len(said), 1)
                self.assertIn("找不到", said[0])
                self.assertIn("没有带过来", said[0])
        self.assertEqual(len(self.requests("initialize")), 2, "lost-exit: the agent was started once more")

    def test_a_prompt_refused_for_a_lost_session_goes_once_more_in_a_new_session(self):
        acp_agents.configure({"fake": fake(session_lost=[r"^Session not found: "])})
        self.scenario("lost-prompt")
        result, events, _c, sessions = self.turn(session="fake:old-1")
        self.assertFalse(result.is_error, result.text)
        self.assertEqual([r["params"]["sessionId"] for r in self.requests("session/prompt")], ["old-1", "sess-fake-1"])
        self.assertEqual(sessions, ["fake:old-1", "fake:sess-fake-1"])
        self.assertEqual(result.session_id, "fake:sess-fake-1")
        self.assertTrue(any(d["id"] == "acp-session-lost" for k, d, _ in events if k == "progress_note"))
        acp_agents.configure({"fake": fake()})  # Without the dialect: the error is the turn's.
        self.scenario("lost-prompt")
        result, *_ = self.turn(session="fake:old-1")
        self.assertTrue(result.is_error)

    def test_the_rules_go_at_the_system_level_when_offered_else_ahead_of_the_prompt(self):
        rules = "RULES: be brief"
        for caps, scenario, system in (("system", "ok", True), ("", "ok", False), ("system", "system-refused", False)):
            with self.subTest(caps=caps, scenario=scenario):
                (self.root / "record.jsonl").unlink(missing_ok=True)
                self.scenario(scenario, FAKE_ACP_CAPS=caps)
                result, *_ = self.turn(instructions=rules)
                self.assertFalse(result.is_error, result.text)
                new = self.requests("session/new")[-1]["params"]
                words = self.requests("session/prompt")[0]["params"]["prompt"][0]["text"]
                if system:
                    self.assertEqual(new["systemPrompt"], {"mode": "append", "content": [{"type": "text", "text": rules}]})
                    self.assertEqual(words, "做个任务")
                else:
                    self.assertNotIn("systemPrompt", new)
                    self.assertEqual(words, rules + "\n\n做个任务")

    def test_images_go_with_the_prompt_when_offered_and_not_dropped(self):
        image = self.root / "a.png"
        image.write_bytes(PNG)
        item = {"path": str(image), "mime": "image/png"}
        for fields, caps, sent in (({}, "image", True), ({}, "", False), ({"drops_images": True}, "image", False)):
            with self.subTest(fields=fields, caps=caps):
                acp_agents.configure({"fake": fake(**fields)})
                (self.root / "record.jsonl").unlink(missing_ok=True)
                self.scenario("ok", FAKE_ACP_CAPS=caps)
                self.turn(attachments=[item])
                blocks = self.requests("session/prompt")[0]["params"]["prompt"]
                images = [b for b in blocks if b["type"] == "image"]
                self.assertEqual(bool(images), sent)
                if sent:
                    self.assertEqual(images[0]["mimeType"], "image/png")
                self.assertEqual(self.caps().image_bytes > 0, sent)

    def test_a_supplement_goes_into_the_running_turn_over_steering_when_offered(self):
        self.scenario("steer", FAKE_ACP_CAPS="steering")
        taken = {}

        def send(controls):
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                if controls and controls[-1].ready:
                    taken["outcome"] = controls[-1].steer("再加一句", "steer-1")
                    return
                time.sleep(0.05)

        controls = []
        with mock.patch.object(bridge, "AcpControl", side_effect=lambda *a, **k: controls.append(acp_control.AcpControl(*a, **k)) or controls[-1]):
            thread = threading.Thread(target=send, args=(controls,))
            thread.start()
            result, *_ = self.turn()
            thread.join(10)
        self.assertEqual(taken.get("outcome"), {"outcome": "injected"})
        self.assertIn("收到补充：再加一句", result.text)
        steering = self.requests("_session/steering")[0]["params"]
        self.assertEqual((steering["sessionId"], steering["_meta"]), ("sess-fake-1", {"steering": {"idleBehavior": "promptRequired"}}))
        with self.assertRaises(SteerRefused):
            controls[-1].steer("晚了", "steer-2")  # The turn ended.

    def test_without_steering_or_live_questions_no_control_is_handed_and_nothing_is_steered(self):
        self.scenario("ok")
        with mock.patch.object(bridge, "live_questions", return_value=False):
            _result, _events, controls, _s = self.turn()
        self.assertEqual(controls, [], "the Bridge queues a supplement for the next turn when neither steering nor live questions apply")
        quiet = acp_control.AcpControl(None, None, lambda *a: None, steering=False, label="Fake")
        with self.assertRaises(SteerRefused):
            quiet.steer("补充", "steer-1")
        self.scenario("ok", FAKE_ACP_CAPS="steering")
        _result, _events, controls, _s = self.turn()
        self.assertEqual((len(controls), controls[-1]), (2, None), "handed while it runs, None once it ended")
        self.assertEqual(self.requests("_session/steering"), [])

    def answer_live(self, answers):
        """on_event answering the turn's first question with ``answers`` from another thread; what it saw."""
        seen = {}

        def on_event(kind, data, control):
            if kind == "question" and "data" not in seen:
                seen["data"], seen["control"] = data, control
                seen["verified"] = control.verify_question_request(data["live_question_proof"])
                threading.Thread(target=control.answer, args=(data["request_id"], answers)).start()
        return on_event, seen

    def test_a_form_question_is_asked_live_and_its_answer_goes_back_as_the_form_once_the_roster_allows(self):
        self.scenario("elicit")
        on_event, seen = self.answer_live({"0": {"answers": ["Postgres"]}, "1": {"answers": ["A", "B"]},
                                           "2": {"answers": ["是"]}, "3": {"answers": ["3"]}})
        result, events, *_ = self.turn(on_event=on_event)
        self.assertTrue(self.caps().questions)
        self.assertEqual(self.requests("initialize")[0]["params"]["clientCapabilities"]["elicitation"], {"form": {}})
        questions = seen["data"]["questions"]
        self.assertEqual([(q["header"], q["multiple"], [o["label"] for o in q.get("options", [])]) for q in questions],
                         [("DB", False, ["Postgres", "MySQL"]), ("Parts", True, ["A", "B"]), ("Go", False, ["是", "否"]),
                          ("N", False, [])])
        self.assertTrue(seen["verified"])
        keys = {"version", "backend", "run_id", "generation", "session_id", "request_id", "request_session_id", "message_id",
                "call_id", "questions_sha256"}
        self.assertEqual(set(seen["data"]["live_question_proof"]), keys)  # What NativeQuestions.live_control checks.
        self.assertIn("live_control", NativeQuestions.__dict__)
        self.assertIn('表单回答：{"action": "accept", "content": {"db": "pg", "go": true, "n": 3, "parts": ["a", "b"]}}', result.text)
        self.assertIn(("question_resolved", {"requestId": seen["data"]["request_id"]}), [(k, d) for k, d, _ in events])

    def test_without_live_questions_a_form_is_declined_and_the_turn_says_so(self):
        self.scenario("elicit")
        with mock.patch.object(bridge, "live_questions", return_value=False):
            result, events, *_ = self.turn()
        self.assertNotIn("elicitation", self.requests("initialize")[0]["params"]["clientCapabilities"])
        self.assertIn('"action": "decline"', result.text)
        self.assertNotIn("question", [k for k, _d, _c in events])
        self.assertTrue(any(d["id"].startswith("acp-question-") for k, d, _ in events if k == "progress_note"))

    def test_a_permission_request_the_dialect_names_a_question_is_asked_with_its_options(self):
        acp_agents.configure({"fake": fake(question_requests=["^interaction_"])})
        self.scenario("ask")
        on_event, seen = self.answer_live({"0": {"answers": ["Blue"]}})
        result, *_ = self.turn(on_event=on_event)
        self.assertEqual([o["label"] for o in seen["data"]["questions"][0]["options"]], ["Red", "Blue"])
        self.assertIn("选的是：opt-blue", result.text)
        self.scenario("ask")  # Not live: never approved as a permission, cancelled.
        with mock.patch.object(bridge, "live_questions", return_value=False):
            result, *_ = self.turn(ctx=dataclasses.replace(self.ctx, skip_permissions=True))
        self.assertIn("选的是：cancelled", result.text)

    def test_elicitation_form_end_to_end_through_native_questions_card_and_answer(self):
        from covey.core import roster
        from support import make_job, quiet
        from support.world import harness_app

        self.assertEqual(roster.HARNESSES["acp"].question_mode, roster.LIVE)
        self.assertIn("acp", roster.LIVE_QUESTIONS)

        app = harness_app(bridge.ACP_SPEC, self.backend, bridge.AcpSessionStore())
        quiet(app)
        topic_id = "e" * 32
        ctx = dataclasses.replace(self.ctx, topic_id=topic_id)
        cp_path = self.root / "checkpoint.json"
        cp_path.write_text("{}", encoding="utf-8")
        job = make_job(job_id=9, message_id="om_acp_q", topic_id=topic_id, chat_id="oc_chat",
                       bridge_run_id=RUN, checkpoint_path=str(cp_path),
                       harness_capabilities=self.backend.capabilities(ctx))
        app.runtime.jobs.by_id[job.job_id] = job
        published_cards = []
        answer_errors = []

        def fake_publish(call_ctx, record, visible=None):
            published_cards.append(dict(record))
            answers = {"0": {"answers": ["Postgres"]}, "1": {"answers": ["A", "B"]},
                       "2": {"answers": ["是"]}, "3": {"answers": ["3"]}}

            def submit():
                try:
                    control = app.questions.native.live_control(call_ctx, job, record)
                    control.answer(record["request_id"], answers)
                except Exception as exc:  # noqa: BLE001
                    answer_errors.append(exc)

            threading.Thread(target=submit, daemon=True).start()
            return True

        self.scenario("elicit")
        with mock.patch.object(app.runtime.access, "feishu_deliverable", return_value=True), \
                mock.patch.object(app.questions, "publish_question_card", side_effect=fake_publish), \
                mock.patch.object(app.questions.native, "mirror"):
            result = self.backend.run(RunRequest(
                ctx,
                "请帮我确认配置",
                callbacks=RunCallbacks(
                    event=lambda kind, data, control: (
                        app.questions.dispatch_question_event(ctx, job, kind, data, control)
                        if kind == "question" else None
                    ),
                    control=lambda ctrl: setattr(job, "backend_control", ctrl),
                ),
                inputs=RunInputs(threading.Event(), run_id=RUN),
            ))

        self.assertEqual(answer_errors, [])
        self.assertFalse(result.is_error, result.text)
        self.assertEqual(len(published_cards), 1)
        self.assertTrue(published_cards[0]["native_live_question"])
        self.assertEqual(published_cards[0]["live_question_proof"]["backend"], "acp")
        self.assertIn('表单回答：{"action": "accept", "content": {"db": "pg", "go": true, "n": 3, "parts": ["a", "b"]}}', result.text)

    def test_agys_own_form_asks_the_fields_title_and_takes_the_chosen_option(self):
        # agy 1.5.22's ask_question as it came over ACP (the client had said elicitation.form): the message only says a
        # question is coming, the question is the field's title, a free answer beside it.
        params = {"sessionId": "s", "toolCallId": "call_1", "mode": "form", "message": "The agent has a question.",
                  "requestedSchema": {"type": "object", "properties": {
                      "q1": {"type": "string", "title": "Choose a color:", "oneOf": [{"const": "1", "title": "RED"},
                                                                                       {"const": "2", "title": "BLUE"}]},
                      "q1_other": {"type": "string", "title": "Other", "description": "Optional free-form answer to: Choose a color:"}}}}
        questions, fields = acp_control.form_questions(params)
        self.assertEqual([(q["question"], [o["label"] for o in q["options"]]) for q in questions], [("Choose a color:", ["RED", "BLUE"])])
        self.assertEqual(acp_control.form_content(fields, {"0": {"answers": ["BLUE"]}}), {"q1": "2"})
        self.assertEqual(acp_control.form_content(fields, {"0": {"answers": ["GREEN"]}}), {"q1_other": "GREEN"})

    def test_a_form_answer_is_checked_against_what_the_form_takes(self):
        params = {"mode": "form", "message": "m", "requestedSchema": {"type": "object", "required": ["a"], "properties": {
            "a": {"type": "string", "enum": ["x", "y"]}, "b": {"type": "number"}}}}
        questions, fields = acp_control.form_questions(params)
        self.assertEqual([q["question"] for q in questions], ["a", "b"])  # Two fields: the form's message is not either's.
        for answers in ({}, {"0": {"answers": ["z"]}}, {"0": {"answers": ["x"]}, "1": {"answers": ["many"]}}):
            with self.subTest(answers=answers), self.assertRaises(ValueError):
                acp_control.form_content(fields, answers)
        self.assertEqual(acp_control.form_content(fields, {"0": {"answers": ["y"]}, "1": {"answers": ["2.5"]}}), {"a": "y", "b": 2.5})
        for bad in ({"mode": "url"}, {"mode": "form", "requestedSchema": {"properties": {}}},
                    {"mode": "form", "requestedSchema": {"properties": {str(i): {"type": "string"} for i in range(5)}}}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                acp_control.form_questions(bad)

    def test_form_default_maps_to_recommended_option_and_submits_raw_schema_value(self):
        long_title = "选项标题很长" * 20
        params = {
            "mode": "form",
            "message": "请选择配置",
            "requestedSchema": {
                "type": "object",
                "required": ["engine", "mode", "confirm", "tags"],
                "properties": {
                    "engine": {
                        "type": "string",
                        "title": "引擎",
                        "enum": ["sqlite", "postgres"],
                        "enumNames": ["SQLite", "PostgreSQL"],
                        "default": "postgres",
                    },
                    "mode": {
                        "type": "string",
                        "title": "模式",
                        "oneOf": [
                            {"const": "fast", "title": "快速", "description": "跳过全量扫描"},
                            {"const": "safe", "title": long_title, "description": "不选可能漏掉边角用例"},
                        ],
                        "default": "safe",
                    },
                    "confirm": {
                        "type": "boolean",
                        "title": "继续吗",
                        "default": False,
                    },
                    "tags": {
                        "type": "array",
                        "title": "附带项",
                        "items": {
                            "anyOf": [
                                {"const": "a", "title": "指标"},
                                {"const": "b", "title": "日志（推荐）"},
                                {"const": "c", "title": "快照"},
                            ]
                        },
                        "default": ["b", "c"],
                    },
                },
            },
        }
        questions, fields = acp_control.form_questions(params)
        # 单选 default 映射到首位并带“（推荐）”，超长标题截断后仍 <= 100 字
        self.assertEqual([o["label"] for o in questions[0]["options"]], ["PostgreSQL（推荐）", "SQLite"])
        self.assertEqual(questions[1]["options"][0]["description"], "不选可能漏掉边角用例")
        self.assertTrue(questions[1]["options"][0]["label"].endswith("（推荐）"))
        self.assertLessEqual(len(questions[1]["options"][0]["label"]), 100)
        # boolean default=False 把“否（推荐）”放首位，回传布尔值 False
        self.assertEqual([o["label"] for o in questions[2]["options"]], ["否（推荐）", "是"])
        # 多选不重复叠加“（推荐）”，匹配项前置
        self.assertEqual([o["label"] for o in questions[3]["options"]], ["日志（推荐）", "快照（推荐）", "指标"])
        # 回传 ACP 时还原原始 schema value，绝不带回“（推荐）”
        content = acp_control.form_content(fields, {
            "0": {"answers": [questions[0]["options"][0]["label"]]},
            "1": {"answers": [questions[1]["options"][0]["label"]]},
            "2": {"answers": ["否（推荐）"]},
            "3": {"answers": ["日志（推荐）", "快照（推荐）"]},
        })
        self.assertEqual(content, {"engine": "postgres", "mode": "safe", "confirm": False, "tags": ["b", "c"]})
        # boolean 遇到整数 0/1 不误认成 bool default
        bool_int_q, _ = acp_control.form_questions({
            "mode": "form",
            "message": "m",
            "requestedSchema": {"type": "object", "properties": {"flag": {"type": "boolean", "default": 0}}},
        })
        self.assertEqual([o["label"] for o in bool_int_q[0]["options"]], ["是", "否"])

    def test_form_options_disambiguate_label_collisions_and_roundtrip_raw_values(self):
        from covey.core import look

        cases = [
            ("default_collides_with_existing_rec_title", {
                "type": "string",
                "oneOf": [{"const": "a", "title": "A"}, {"const": "b", "title": "A（推荐）"}],
                "default": "a",
            }, {"a", "b"}, "a"),
            ("long_prefix_96_truncation_collision", {
                "type": "string",
                "oneOf": [{"const": "a", "title": "长" * 96 + "AAAA"}, {"const": "b", "title": "长" * 96 + "（推荐）"}],
                "default": "a",
            }, {"a", "b"}, "a"),
            ("long_prefix_120_share", {
                "type": "string",
                "oneOf": [{"const": "a", "title": "长" * 120 + "A"}, {"const": "b", "title": "长" * 120 + "B"}],
                "default": "a",
            }, {"a", "b"}, "a"),
            ("duplicate_enum_names_no_default", {
                "type": "string",
                "enum": ["a", "b"],
                "enumNames": ["同名", "同名"],
            }, {"a", "b"}, None),
        ]
        for name, prop, expected_values, default_val in cases:
            with self.subTest(case=name):
                qs, fields = acp_control.form_questions({
                    "mode": "form",
                    "message": "请选择",
                    "requestedSchema": {"type": "object", "required": ["f"], "properties": {"f": prop}},
                })
                labels = [o["label"] for o in qs[0]["options"]]
                self.assertEqual(len(labels), 2)
                self.assertEqual(len(set(labels)), 2)
                self.assertTrue(all(len(label) <= acp_control.OPTION_MAX_CHARS for label in labels))
                roundtrip = {acp_control.form_content(fields, {"0": {"answers": [label]}})["f"] for label in labels}
                self.assertEqual(roundtrip, expected_values)
                if default_val is not None:
                    self.assertEqual(acp_control.form_content(fields, {"0": {"answers": [labels[0]]}})["f"], default_val)
                    self.assertTrue(look.RECOMMENDED_MARK.search(labels[0]))

        # 多选两项均在 default 且标题撞名：两项都保留推荐标记且分别回传原值
        multi_qs, multi_fields = acp_control.form_questions({
            "mode": "form",
            "message": "多选",
            "requestedSchema": {"type": "object", "required": ["tags"], "properties": {
                "tags": {
                    "type": "array",
                    "items": {"anyOf": [{"const": "a", "title": "A"}, {"const": "b", "title": "A（推荐）"}]},
                    "default": ["a", "b"],
                },
            }},
        })
        multi_labels = [o["label"] for o in multi_qs[0]["options"]]
        self.assertEqual(len(multi_labels), 2)
        self.assertEqual(len(set(multi_labels)), 2)
        self.assertTrue(all(look.RECOMMENDED_MARK.search(label) for label in multi_labels))
        self.assertEqual(acp_control.form_content(multi_fields, {"0": {"answers": multi_labels}})["tags"], ["a", "b"])

    def test_acp_choice_form_with_supplement_delivers_accept_and_card_omits_supplement_hint(self):
        from types import SimpleNamespace
        from covey.app import answers
        from covey.cards import question_cards

        qs, acp_fields = acp_control.form_questions({
            "mode": "form",
            "message": "请选择配置",
            "requestedSchema": {"type": "object", "required": ["engine", "mode"], "properties": {
                "engine": {"type": "string", "title": "引擎", "enum": ["sqlite", "postgres"], "default": "postgres"},
                "mode": {"type": "string", "title": "模式", "oneOf": [{"const": "fast", "title": "快速"},
                                                                     {"const": "safe", "title": "安全"}],
                         "default": "safe"},
            }},
        })
        conn = mock.Mock()
        conn.process = None
        rpc = acp_control.AcpControl(conn, SimpleNamespace(run_id="r1", generation=1), lambda *_: None,
                                     steering=False, label="acp")
        rpc.ready, rpc.session_id = True, "s1"
        req_id = rpc.ask(7, "form", qs, {"fields": acp_fields})
        record = {
            "token": "0" * 16,
            "topic_id": "t1",
            "chat_id": "c1",
            "harness_id": "acp",
            "blocking": True,
            "live_question_proof": rpc.questions[req_id]["proof"],
            "questions": qs,
            "status": "pending",
        }
        # ACP 选项题的卡片帮助文案不再误导用户顺手写补充说明
        self.assertNotIn("可顺手写补充说明", question_cards.how_to_answer(record))
        rec_fields = answers.recommend_all_fields(record, {answers.SUPPLEMENT: "顺手补一句"})
        ans, response = answers.submitted_answer(record, rec_fields)
        shown, text, delivered = answers.answer_message({**record, **response}, ans, "", [])
        self.assertIn("顺手补一句", shown)
        self.assertIn("顺手补一句", text)
        self.assertEqual(delivered["1"]["answers"], ["安全（推荐）"])
        rpc.answer(req_id, delivered)
        self.assertEqual(conn.reply.call_args[0], (7, {"action": "accept", "content": {"engine": "postgres", "mode": "safe"}}))
        self.assertNotIn(req_id, rpc.user_requests)

        # 即使上游记录缺少 harness_id 标记，form_content 在已有有效选项时也不会因附带补充说明崩成 uncertain
        bare_record = {"token": "1" * 16, "topic_id": "t1", "chat_id": "c1", "questions": qs, "status": "pending"}
        _, _, bare_delivered = answers.answer_message({**bare_record, **response}, ans, "", [])
        self.assertEqual(acp_control.form_content(acp_fields, bare_delivered), {"engine": "postgres", "mode": "safe"})
        # 纯手写非选项文字仍必须拒绝
        with self.assertRaises(ValueError):
            acp_control.form_content(acp_fields, {"0": {"answers": ["postgres（推荐）"]}, "1": {"answers": ["自定义值"]}})

    def test_acp_form_with_default_is_not_bounced_by_native_question_gate(self):
        # JSON Schema enum 映射出推荐项但没有“不选代价”描述时，ACP 无法把退回理由带回给 agent，
        # question_dedup.in_turn 必须一并拦住 sent_back 与 dedup，绝不静默 decline。
        from types import SimpleNamespace
        from support import make_job, quiet
        from support.world import harness_app
        from covey.app.questions import question_dedup
        from covey.core import question_gate

        app = harness_app(bridge.ACP_SPEC, self.backend, bridge.AcpSessionStore())
        quiet(app)
        ctx = dataclasses.replace(self.ctx, topic_id="topic-acp-default")
        job = make_job(job_id=21, message_id="om_acp_default", chat_id="oc_owner", topic_id=ctx.topic_id,
                       user_text="帮我确认输出格式", fresh_session=True,
                       harness_capabilities=self.backend.capabilities(ctx))
        questions, fields = acp_control.form_questions({
            "mode": "form",
            "message": "选哪个输出格式？",
            "requestedSchema": {"type": "object", "properties": {
                "fmt": {"type": "string", "title": "输出格式", "enum": ["json", "yaml"], "default": "yaml"},
            }},
        })
        # 先验证映射出的题目确实带推荐标且无代价描述（若不拦截会被 question_gate 退回）
        self.assertIsNotNone(question_gate.check(questions, reply="", request=job.user_text, first_turn=True))
        conn = mock.Mock()
        rpc = acp_control.AcpControl(conn, SimpleNamespace(run_id="r1", generation=1), lambda *_: None,
                                     steering=False, label="acp")
        rpc.ready = True
        rpc.session_id = "s1"
        req_id = rpc.ask(1, "form", questions, {"fields": fields})
        data = {"request_id": req_id, "questions": questions, "isBlocking": True,
                "live_question_proof": rpc.questions[req_id]["proof"]}
        # in_turn 直接返回 False，同时保护 sent_back 与 dedup
        self.assertFalse(question_dedup.in_turn(app.harness, rpc))
        explicit_rec_data = {
            **data,
            "questions": [{
                "id": "0",
                "header": "输出格式",
                "question": "选哪个输出格式？",
                "multiple": False,
                "options": [{"label": "yaml（推荐）", "description": ""}, {"label": "json", "description": ""}],
            }],
        }
        self.assertFalse(app.questions.native.sent_back(ctx, job, explicit_rec_data, rpc))
        conn.reply.assert_not_called()
        self.assertIn(req_id, rpc.questions)

        # 去重命中历史答案时，ACP 同样只留灰字标记、绝不静默 decline
        hit = SimpleNamespace(ref="mem:1", code="M1", answer="yaml", question="选哪个输出格式？",
                              topic_number=1, at=1700000000.0, mutual=1.0, risky=False, status="active")
        with mock.patch.object(question_dedup, "engine", return_value=object()), \
                mock.patch.object(question_dedup, "check", return_value={"0": hit}), \
                mock.patch.object(question_dedup, "class3", return_value=[]):
            marks = app.questions.native.dedup(ctx, job, explicit_rec_data, rpc, defer_question=False)
        self.assertIsInstance(marks, dict)
        self.assertIn(question_dedup.MARK_KEY, marks)
        conn.reply.assert_not_called()
        self.assertIn(req_id, rpc.questions)

    def test_a_spent_quota_the_agent_says_in_words_is_quota_exhausted_with_its_reset(self):
        acp_agents.configure({"fake": fake(quota_notice=[r"^⚠ Individual quota reached\b", r"exhausted your quota"])})
        for scenario, hours in (("quota-reply", 2.5), ("quota-error", 1.0)):
            with self.subTest(scenario=scenario):
                self.scenario(scenario)
                before = time.time()
                result, *_ = self.turn()
                self.assertEqual(result.outcome.error_code, "quota_exhausted")
                self.assertAlmostEqual(result.limit["reset_at"] - before, hours * 3600, delta=30)
                self.assertFalse(result.public_reply)
        acp_agents.configure({"fake": fake()})  # Without it: the words most agents use say quota, with no reset known.
        self.scenario("quota-error")
        result, *_ = self.turn()
        self.assertEqual((result.outcome.error_code, (result.limit or {}).get("reset_at")), ("quota_exhausted", None))
        self.scenario("quota-reply")
        self.assertFalse(self.turn()[0].is_error, "a reply about a quota is an answer to an agent without the dialect")

    def test_a_fork_copies_the_source_session_when_offered_else_starts_afresh_and_says_so(self):
        ctx = dataclasses.replace(self.ctx, options={**self.ctx.options, "fork_session": "fake:sess-src"})
        self.scenario("ok", FAKE_ACP_CAPS="fork")
        result, events, _c, sessions = self.turn(ctx)
        self.assertFalse(result.is_error, result.text)
        self.assertEqual(self.requests("session/fork")[0]["params"]["sessionId"], "sess-src")
        self.assertEqual((sessions, self.requests("session/new")), (["fake:sess-fork-1"], []))
        (self.root / "record.jsonl").unlink()
        self.scenario("ok", FAKE_ACP_CAPS="")
        result, events, _c, sessions = self.turn(ctx)
        self.assertEqual((self.requests("session/fork"), sessions), ([], ["fake:sess-fake-1"]))
        self.assertIn("不支持分叉", [d["text"] for k, d, _ in events if k == "progress_note" and d["id"] == "acp-session"][0])

    def test_the_turns_mcp_servers_go_to_an_agent_that_offered_mcp_never_to_a_consult(self):
        config = {"mcpServers": {"bridge": {"command": "/absolute/python", "args": ["-B", "tools.py"], "env": {"K": "v"}},
                                 "web": {"type": "http", "url": "https://example.invalid/mcp", "headers": {"A": "b"}},
                                 "events": {"type": "sse", "url": "https://example.invalid/sse"}}}
        ctx = dataclasses.replace(self.ctx, options={**self.ctx.options, "mcp_config": config})
        self.scenario("ok", FAKE_ACP_CAPS="mcp")
        self.turn(ctx)
        self.assertEqual(self.requests("session/new")[0]["params"]["mcpServers"], [
            {"name": "bridge", "command": "/absolute/python", "args": ["-B", "tools.py"], "env": [{"name": "K", "value": "v"}]},
            {"type": "http", "name": "web", "url": "https://example.invalid/mcp", "headers": [{"name": "A", "value": "b"}]}])
        self.assertEqual(bridge.mcp_servers(dataclasses.replace(ctx, options={**ctx.options, TOOL_LIMIT: CONSULT}),
                                            offers.Offer(mcp=True, mcp_http=True)), [])
        self.assertEqual(bridge.mcp_servers(ctx, offers.Offer()), [])
        self.assertFalse(self.caps(ctx).bridge_tools, "the butler and a lead never move onto an agent by what it offers")

    def test_the_agents_compactions_subagents_and_notices_show_in_the_trace(self):
        self.scenario("extras")
        result, events, *_ = self.turn()
        self.assertFalse(result.is_error, result.text)
        steps = [d for k, d, _ in events if k == "tool" and d["id"].startswith("acp-compact-")]
        self.assertEqual([(s["name"], s["status"]) for s in steps], [("context_compaction", "running"), ("context_compaction", "done")])
        agents = [d for k, d, _ in events if k == "agent_state"]
        self.assertEqual([(a["name"], a["status"]) for a in agents], [("Explorer", "running"), ("Explorer", "completed")])
        self.assertIn("MCP server unavailable — Continuing without it.", [d["text"] for k, d, _ in events if k == "progress_note"])
        usage = [d for k, d, _ in events if k == "token_usage"][-1]
        self.assertEqual((usage["context_tokens"], usage["context_window"]), (5000, 100000))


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

    def shown(self, *updates):
        """The name and detail of the step of one call after ``updates``, the first of which announces it."""
        adapter = self.adapter()
        for n, update in enumerate(updates):
            adapter.accept({"sessionUpdate": "tool_call_update" if n else "tool_call", "toolCallId": "t", **update})
        step = [data for kind, data in self.events if kind == "tool"][-1]
        return step["name"], step["detail"]

    def test_a_step_shows_its_command_or_its_file_whatever_shape_the_agent_gives_its_parameters(self):
        run = {"command": "python3 -m pytest tests -q"}
        for kind, raw, shown in (
                ("execute", run, "python3 -m pytest tests -q"),
                ("execute", json.dumps(run), "python3 -m pytest tests -q"),  # JSON as text.
                ("execute", json.dumps(json.dumps(run)), "python3 -m pytest tests -q"),
                ("execute", "python3 -m pytest tests -q", "python3 -m pytest tests -q"),  # Bare words, by the kind.
                ("execute", '[ -f a.py ] && ls "a b"', '[ -f a.py ] && ls "a b"'),
                ("execute", "true", "true"),
                ("execute", {"cmd": "ls -la", "workdir": "/repo"}, "ls -la"),
                ("execute", {"cmd": ["bash", "-lc", "pytest -q"]}, "bash -lc 'pytest -q'"),
                ("execute", ["git", "status"], "git status"),
                ("execute", {"arguments": json.dumps(run)}, "python3 -m pytest tests -q"),  # One level down.
                ("execute", {"input": {"args": run}}, "python3 -m pytest tests -q"),
                ("execute", {"command": "ls", "description": "列目录"}, "列目录 · ls"),
                ("read", '{"file_path": "src/a.py", "limit": 5}', "src/a.py"),
                ("read", "src/a.py", "src/a.py"),
                ("edit", {"target_file": "src/b.py"}, "src/b.py"),
                ("search", "[a-z]+_id", "[a-z]+_id"),
                ("search", {"query": "怎么部署"}, "怎么部署"),
                ("search", {"workdir": "/repo"}, "/repo")):
            with self.subTest(kind=kind, raw=raw):
                self.assertEqual(self.shown({"kind": kind, "title": "工具名", "rawInput": raw})[1], shown)

    def test_parameters_cut_short_still_say_the_command_or_the_file(self):
        for kind, raw, shown in (
                ("execute", '{"command": "cd /repo\\npython3 -m pytest tes', "cd /repo\npython3 -m pytest tes…"),
                ("edit", '{"path": "src/a.py", "content": "见 \\"path\\": \\"no.py\\" 和 \\u4e', "src/a.py"),
                ("edit", {"raw": '{"path": "src/a.py", "content": "' + "x" * 9000}, "src/a.py"),
                ("edit", '{"content": "没有路径', "write_file")):
            with self.subTest(kind=kind, shown=shown):
                self.assertEqual(self.shown({"kind": kind, "title": "write_file", "rawInput": raw})[1], shown)

    def test_a_call_without_parameters_shows_its_title_or_its_file(self):
        gone = {"rawInput": {"truncated": True}, "locations": {"truncated": True}}
        self.assertEqual(self.shown({"kind": "execute", "title": "run_command: python3 -m pytest…", **gone})[1],
                         "run_command: python3 -m pytest…")
        at = {"rawInput": {"truncated": True}, "locations": [{"path": "docs/a.md"}]}
        self.assertEqual(self.shown({"kind": "edit", "title": "edit_file", **at})[1], "docs/a.md")
        self.assertEqual(self.shown({"kind": "execute", "title": "exec: run_command, read_file", **at})[1],
                         "exec: run_command, read_file")  # A command is not the file it reads.
        self.assertEqual(self.shown({"kind": "execute", **at})[1], "docs/a.md")
        for raw in (None, "", 7, [], {}, {"limit": 3}):
            with self.subTest(raw=raw):
                self.assertEqual(self.shown({"kind": "read", "title": "read_file", "rawInput": raw})[1], "read_file")
        self.shown({"kind": "read", "title": "read_file", "rawInput": "[" * 100000})  # Too deep to parse: no failure.

    def test_parameters_that_come_after_the_call_are_shown_and_what_comes_after_them_does_not_hide_them(self):
        """An agent may announce a call before it knows its parameters, and say a title or a file of it later."""
        call = {"kind": "execute", "title": "run_command", "rawInput": {}}
        self.assertEqual(self.shown(call), ("bash", "run_command"))
        late = {"rawInput": json.dumps({"command": "make test"}), "status": "in_progress"}
        self.assertEqual(self.shown(call, late), ("bash", "make test"))
        self.assertEqual(self.shown(call, {"rawInput": "make test"}), ("bash", "make test"))  # The kind is the call's.
        for after in ({"status": "completed"}, {"title": "跑完了", "status": "completed"}, {"locations": [{"path": "Makefile"}]}):
            with self.subTest(after=after):
                self.assertEqual(self.shown(call, late, after)[1], "make test")

    def test_a_web_address_loses_what_may_carry_a_token_wherever_the_agent_puts_it(self):
        address, bare = "https://user:pw@example.com/a/b?ticket=PRIVATE#frag", "https://example.com/a/b"
        for update in ({"rawInput": {"url": address}}, {"rawInput": json.dumps({"url": address})}, {"rawInput": address},
                       {"rawInput": {"path": address}}, {"rawInput": '{"url": "' + address}, {"title": address},
                       {"locations": [{"path": address}]}):
            for kind in ("fetch", "read", "other"):
                with self.subTest(update=update, kind=kind):
                    shown = self.shown({"kind": kind, "title": "web_fetch: " + address, **update})[1]
                    self.assertIn(bare, shown)
                    self.assertNotIn("PRIVATE", shown)
                    self.assertNotIn("pw", shown)
        self.assertEqual(self.shown({"kind": "fetch", "title": f"打开 {address}，再看"})[1][:len("打开 " + bare)], "打开 " + bare)

    def test_a_long_command_is_kept_to_its_tests_and_a_cut_one_says_so(self):
        script = "\n".join(f"export V{n}=1" for n in range(60)) + "\npython3 -m pytest tests -q"
        self.assertGreater(len(script), 500)
        self.assertEqual(self.shown({"kind": "execute", "rawInput": {"command": script}})[1], script)
        cut = self.shown({"kind": "execute", "rawInput": {"command": "x" * 9000}})[1]
        self.assertEqual((len(cut), cut[-1]), (events.TOOL_CHARS, "…"))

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
