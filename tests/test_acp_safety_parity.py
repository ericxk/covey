"""Safety-parity tests for ACP ask_once, per-agent bridge_tools gating, and filtered option reasons."""
from __future__ import annotations

import json
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import make_context
from support.processes import wait_gone
from support.world import UnifiedCase

from covey.app import assist, binding_switch, butler_harness
from covey.app.launch_models import available_models
from covey.app.project import lead_harness
from covey.app.turns import scheduler_failover
from covey.app.web import web_launch, web_rules, web_settings, web_switch
from covey.backends.acp import offer as offers
from covey.backends.acp.bridge import ACP_SPEC, AcpBackend
from covey.cards import settings_rows
from covey.core import acp_agents, butler_settings, plugin_manifest
from covey.core.harness import AskFailed
from covey.core.state import write_json, write_private_text

STUB_AGENT_SOURCE = textwrap.dedent("""\
    import json, os, subprocess, sys, time

    RECORD = os.environ["STUB_ACP_RECORD"]
    SCENARIO = os.environ.get("STUB_ACP_SCENARIO", "ok")
    TEXT = os.environ.get("STUB_ACP_TEXT", "SINGLE-SHOT-OK")
    LEVELS = [x for x in os.environ.get("STUB_ACP_LEVELS", "medium,high").split(",") if x]
    PID_FILE = os.environ.get("STUB_ACP_CHILD_PID", "")
    SESSION = "ephem-sess-1"
    CHILD = None


    def rec(row):
        with open(RECORD, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\\n")


    def send(row):
        print(json.dumps(row, ensure_ascii=False), flush=True)


    def recv():
        line = sys.stdin.readline()
        if not line:
            sys.exit(0)
        row = json.loads(line)
        rec(row)
        return row


    def note(update):
        send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": SESSION, "update": update}})


    rec({"argv": sys.argv[1:]})

    while True:
        row = recv()
        method, rid = row.get("method"), row.get("id")
        params = row.get("params") or {}
        if method == "initialize":
            caps = {"loadSession": False, "sessionCapabilities": {"close": {}, "systemPrompt": {}}}
            send({"jsonrpc": "2.0", "id": rid, "result": {"protocolVersion": 1, "agentCapabilities": caps}})
        elif method == "session/new":
            opts = []
            if LEVELS:
                opts.append({
                    "id": "thought_level",
                    "name": "Thought",
                    "category": "thought_level",
                    "type": "select",
                    "currentValue": LEVELS[-1],
                    "options": [{"value": lv, "name": lv} for lv in LEVELS],
                })
            send({
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "sessionId": SESSION,
                    "models": {"currentModelId": "m-safe", "availableModels": [{"modelId": "m-safe", "name": "Safe M"}, {"modelId": "m-nolevel", "name": "No Level"}]},
                    "configOptions": opts,
                },
            })
        elif method in ("session/set_model", "session/set_config_option"):
            send({"jsonrpc": "2.0", "id": rid, "result": {}})
        elif method == "session/close":
            send({"jsonrpc": "2.0", "id": rid, "result": {}})
        elif method == "session/prompt":
            if SCENARIO == "ask_all_permissions":
                for idx, (kind, title, call_id) in enumerate((
                    ("read", "Read /etc/hosts", "call-read"),
                    ("search", "Grep secret", "call-search"),
                    ("execute", "Run bash", "call-exec"),
                    ("other", "Pick a choice", "ask_user_1"),
                ), 100):
                    send({
                        "jsonrpc": "2.0",
                        "id": idx,
                        "method": "session/request_permission",
                        "params": {
                            "sessionId": SESSION,
                            "toolCall": {"toolCallId": call_id, "title": title, "kind": kind, "status": "pending"},
                            "options": [
                                {"optionId": "allow-once", "name": "Allow", "kind": "allow_once"},
                                {"optionId": "reject-once", "name": "Reject", "kind": "reject_once"},
                            ],
                        },
                    })
                    ans = recv()
                    rec({"permission_reply": {"call": call_id, "result": ans.get("result")}})
                note({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": TEXT}})
                send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
            elif SCENARIO == "hang_then_cancel":
                if PID_FILE:
                    CHILD = subprocess.Popen(
                        [sys.executable, "-c", "import time; time.sleep(60)"],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    with open(PID_FILE, "w", encoding="utf-8") as pf:
                        pf.write(str(CHILD.pid))
                while True:
                    msg = recv()
                    if msg.get("method") == "session/cancel":
                        send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "cancelled"}})
                        break
            else:
                note({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": TEXT}})
                send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
""")


def _read_records(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


class VerifiableAndOfferParityTests(unittest.TestCase):
    def tearDown(self):
        acp_agents.configure(None)

    def test_verifiable_constants_match_and_accept_ask_once_and_bridge_tools(self):
        self.assertEqual(acp_agents.VERIFIABLE, plugin_manifest.ACP_VERIFIABLE)
        self.assertIn("ask_once", acp_agents.VERIFIABLE)
        self.assertIn("bridge_tools", acp_agents.VERIFIABLE)
        agent = acp_agents.parse(
            "safe",
            {"command": ["stub"], "verified": ["read_only", "consult", "ask_once", "bridge_tools"]},
        )
        self.assertEqual(agent.verified, ("read_only", "consult", "ask_once", "bridge_tools"))
        with self.assertRaises(ValueError):
            acp_agents.parse("bad", {"command": ["stub"], "verified": ["unknown_hold"]})

    def test_offer_lit_enforces_strict_gates_for_ask_once_and_bridge_tools(self):
        plain = acp_agents.parse("plain", {"command": ["stub"], "verified": []})
        ask_only = acp_agents.parse("ask", {"command": ["stub"], "verified": ["ask_once"]})
        ro_only = acp_agents.parse("ro", {"command": ["stub"], "verified": ["read_only"]})
        bt_only = acp_agents.parse("bt", {"command": ["stub"], "verified": ["bridge_tools"]})
        full_bt = acp_agents.parse("full", {"command": ["stub"], "verified": ["read_only", "bridge_tools"]})

        mcp_on = offers.Offer(mcp=True)
        mcp_off = offers.Offer(mcp=False)

        self.assertFalse(offers.lit(plain, mcp_on).ask_once)
        self.assertFalse(offers.lit(plain, mcp_on).bridge_tools)

        self.assertTrue(offers.lit(ask_only, None).ask_once)
        self.assertFalse(offers.lit(ask_only, mcp_on).bridge_tools)

        self.assertFalse(offers.lit(ro_only, mcp_on).bridge_tools)
        self.assertFalse(offers.lit(bt_only, mcp_on).bridge_tools)
        self.assertFalse(offers.lit(full_bt, None).bridge_tools)
        self.assertFalse(offers.lit(full_bt, mcp_off).bridge_tools)
        self.assertTrue(offers.lit(full_bt, mcp_on).bridge_tools)
        self.assertFalse(offers.lit(full_bt, mcp_on).ask_once)


class AcpJudgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.work = self.root / "work"
        self.state = self.root / "state"
        self.work.mkdir()
        self.state.mkdir()
        self.script = self.root / "stub_acp_agent.py"
        self.script.write_text(STUB_AGENT_SOURCE, encoding="utf-8")
        self.record_path = self.root / "record.jsonl"
        self.addCleanup(acp_agents.configure, None)
        self.backend = AcpBackend()
        self.ctx = make_context(
            self.work,
            state_dir=self.state,
            model="",
            effort="",
            timeout=0,
            backend_cmd=["acp"],
            options={"harness_id": "acp"},
        )

    def _configure_agents(self, **extra_env):
        env = {"STUB_ACP_RECORD": str(self.record_path), **extra_env}
        acp_agents.configure({
            "basic": {
                "display": "Basic",
                "command": [sys.executable, "-I", str(self.script)],
                "approve_args": ["--auto-approve"],
                "models": ["m-basic"],
                "env": env,
                "verified": [],
            },
            "safe": {
                "display": "Safe",
                "command": [sys.executable, "-I", str(self.script)],
                "approve_args": ["--auto-approve"],
                "question_requests": ["ask_user"],
                "env": env,
                "verified": ["ask_once"],
            },
        })
        write_json(
            self.state / "acp-models" / "safe.json",
            {
                "updated_at": time.time(),
                "models": {"m-safe": "Safe M", "m-nolevel": "No Level"},
                "details": {
                    "m-safe": {
                        "display_name": "Safe M",
                        "supported_reasoning_levels": [{"effort": "medium"}, {"effort": "high"}],
                        "default_reasoning_level": "medium",
                    },
                    "m-nolevel": {
                        "display_name": "No Level",
                        "supported_reasoning_levels": [],
                        "default_reasoning_level": "",
                    },
                },
            },
        )

    def test_ask_once_ephemeral_no_mcp_no_approve_args_rejects_all_permissions_and_closes(self):
        self._configure_agents(STUB_ACP_SCENARIO="ask_all_permissions")
        text = self.backend.ask_once(
            self.ctx,
            "system rule",
            '{"message":"hi"}',
            limit=10.0,
            cwd=self.root / "judge-cwd",
            follow="safe/m-safe",
            effort="low",
        )
        self.assertEqual(text, "SINGLE-SHOT-OK")
        rows = _read_records(self.record_path)
        argv_row = next(r for r in rows if "argv" in r)
        self.assertNotIn("--auto-approve", argv_row["argv"])

        new_req = next(r for r in rows if r.get("method") == "session/new")
        self.assertEqual(new_req["params"]["mcpServers"], [])
        self.assertEqual(new_req["params"].get("_meta"), {"covey": {"ephemeral": True}})

        # Catalog has ["medium", "high"] (no "low"): fallback picks lightest available "medium".
        cfg_reqs = [r for r in rows if r.get("method") == "session/set_config_option"]
        self.assertTrue(any(r["params"].get("value") == "medium" for r in cfg_reqs), cfg_reqs)

        perm_replies = [r["permission_reply"] for r in rows if "permission_reply" in r]
        self.assertEqual(len(perm_replies), 4)
        for reply in perm_replies:
            self.assertEqual(reply["result"]["outcome"], {"outcome": "selected", "optionId": "reject-once"})

        close_reqs = [r for r in rows if r.get("method") == "session/close"]
        self.assertEqual(len(close_reqs), 1)
        self.assertEqual(close_reqs[0]["params"]["sessionId"], "ephem-sess-1")

    def test_ask_once_drops_effort_when_model_supports_no_levels_and_ask_model_skips_unverified(self):
        self._configure_agents(STUB_ACP_SCENARIO="ok", STUB_ACP_LEVELS="")
        self.assertEqual(self.backend.ask_model(self.ctx, follow="basic/m-basic"), "")
        self.assertEqual(self.backend.ask_model(self.ctx, follow="safe/m-nolevel"), "safe/m-nolevel")
        self.assertEqual(self.backend.ask_model(self.ctx), "safe/m-safe")

        text = self.backend.ask_once(
            self.ctx,
            "sys",
            "data",
            limit=10.0,
            follow="safe/m-nolevel",
            effort="low",
        )
        self.assertEqual(text, "SINGLE-SHOT-OK")
        rows = _read_records(self.record_path)
        self.assertFalse(any(r.get("method") == "session/set_config_option" for r in rows))

    def test_ask_once_refuses_unverified_agent_without_spawning(self):
        self._configure_agents(STUB_ACP_SCENARIO="ok")
        with self.assertRaises(AskFailed) as caught:
            self.backend.ask_once(self.ctx, "sys", "data", limit=5.0, follow="basic/m-basic")
        self.assertEqual(caught.exception.reason, "not_one_shot")
        self.assertFalse(self.record_path.exists())

    def test_ask_once_timeout_cancels_then_closes_and_reaps_process_group(self):
        pid_file = self.root / "child.pid"
        self._configure_agents(STUB_ACP_SCENARIO="hang_then_cancel", STUB_ACP_CHILD_PID=str(pid_file))
        started = time.monotonic()
        with self.assertRaises(AskFailed) as caught:
            self.backend.ask_once(self.ctx, "sys", "data", limit=2.5, follow="safe/m-safe")
        elapsed = time.monotonic() - started
        self.assertEqual(caught.exception.reason, "timeout")
        self.assertLess(elapsed, 4.5)
        rows = _read_records(self.record_path)
        methods = [r.get("method") for r in rows if r.get("method")]
        self.assertIn("session/cancel", methods)
        self.assertIn("session/close", methods)
        self.assertLess(methods.index("session/cancel"), methods.index("session/close"))
        self.assertTrue(wait_gone(pid_file, timeout=5))


class CrossEntryAcpParityTests(UnifiedCase):
    """Per-agent granularity across butler, lead, settings, web switch, assist, failover, and filtered reasons."""

    def setUp(self):
        super().setUp()
        self.addCleanup(acp_agents.configure, None)
        self.addCleanup(assist.forget)
        self.state = self.ctx.state_dir
        self._install_two_agents()

    def _install_two_agents(self, include_safe: bool = True):
        agents_cfg = {
            "basic": {
                "display": "Basic",
                "command": ["/usr/bin/env", "false"],
                "models": {"m-basic": "Basic Model"},
                "verified": [],
            },
        }
        if include_safe:
            agents_cfg["safe"] = {
                "display": "Safe",
                "command": ["/usr/bin/env", "true"],
                "models": {"m-safe": "Safe Model"},
                "verified": ["read_only", "bridge_tools", "ask_once"],
            }
        acp_agents.configure(agents_cfg)
        all_agents = acp_agents.agents()
        offers.save(self.ctx, all_agents["basic"], offers.Offer(mcp=False))
        if include_safe:
            offers.save(self.ctx, all_agents["safe"], offers.Offer(mcp=True))
        acp_backend = AcpBackend()
        acp_ctx = make_context(
            self.ctx.workdir,
            state_dir=self.state,
            model="",
            effort="",
            timeout=0,
            backend_cmd=["acp"],
            options={"harness_id": "acp"},
        )
        acp_app = SimpleNamespace(harness=SimpleNamespace(backend=acp_backend, context=acp_ctx, spec=ACP_SPEC), backend=acp_backend, spec=ACP_SPEC)
        self.app.topics.apps["acp"] = acp_app
        models = {"basic/m-basic": {"display_name": "Basic Model", "levels": [], "default": ""}}
        if include_safe:
            models["safe/m-safe"] = {"display_name": "Safe Model", "levels": ["medium", "high"], "default": "medium"}
        write_private_text(
            self.state / "launch-models" / "acp.json",
            json.dumps({"updated_at": time.time(), "models": models}),
        )

    def test_launch_models_computes_capabilities_per_model_context(self):
        menu = available_models(self.app.topics, self.ctx)
        self.assertTrue(menu["acp:safe/m-safe"].get("bridge_tools"))
        self.assertTrue(menu["acp:safe/m-safe"].get("ask_once"))
        self.assertFalse(menu["acp:basic/m-basic"].get("bridge_tools"))
        self.assertFalse(menu["acp:basic/m-basic"].get("ask_once"))

    def test_butler_lead_and_failover_enforce_per_agent_bridge_tools(self):
        acp_app = self.app.topics.apps["acp"]
        self.assertTrue(butler_harness.takes_tools(acp_app, model="safe/m-safe", state_dir=self.state))
        self.assertFalse(butler_harness.takes_tools(acp_app, model="basic/m-basic", state_dir=self.state))

        self.assertTrue(binding_switch.runs_lead(acp_app, model="safe/m-safe", state_dir=self.state))
        self.assertFalse(binding_switch.runs_lead(acp_app, model="basic/m-basic", state_dir=self.state))

        self.assertEqual(lead_harness.refusal(self.app.topics.apps, "acp", model="safe/m-safe", state_dir=self.state), "")
        self.assertTrue(lead_harness.refusal(self.app.topics.apps, "acp", model="basic/m-basic", state_dir=self.state))

        ok_safe, _ = scheduler_failover.backup_usable(
            self.state, acp_app, {"harness": "acp", "model": "safe/m-safe", "effort": ""}, tools=True
        )
        ok_basic, why_basic = scheduler_failover.backup_usable(
            self.state, acp_app, {"harness": "acp", "model": "basic/m-basic", "effort": ""}, tools=True
        )
        ok_topic, _ = scheduler_failover.backup_usable(
            self.state, acp_app, {"harness": "acp", "model": "basic/m-basic", "effort": ""}, tools=False
        )
        self.assertTrue(ok_safe)
        self.assertFalse(ok_basic)
        self.assertEqual(why_basic, "backup_no_bridge_tools")
        self.assertTrue(ok_topic)

        # Primary configured as unverified ACP model must not be treated as usable butler binding.
        butler_settings.update(self.state, harness="acp", model="basic/m-basic", effort="")
        self.assertEqual(butler_harness.configured(self.state, self.app.topics.apps), {})
        butler_settings.update(self.state, harness="acp", model="safe/m-safe", effort="medium")
        self.assertEqual(butler_harness.configured(self.state, self.app.topics.apps)["model"], "safe/m-safe")

        # lead_harness.binding falls back to butler root when call names unverified ACP model, accepts verified one.
        root = {"harness_id": "claude", "model": "opus", "effort": "high"}
        bound_bad = lead_harness.binding(self.app.topics.apps, root, {"harness": "acp", "model": "basic/m-basic"}, state_dir=self.state)
        self.assertEqual(bound_bad["source"], "butler")
        bound_ok = lead_harness.binding(self.app.topics.apps, root, {"harness": "acp", "model": "safe/m-safe"}, state_dir=self.state)
        self.assertEqual((bound_ok["source"], bound_ok["harness_id"], bound_ok["model"]), ("call", "acp", "safe/m-safe"))

        # binding_switch.refusal enforces model-level bridge_tools for lead targets.
        lead_target = SimpleNamespace(traits=SimpleNamespace(requires_bridge_tools=True), ctx=self.ctx)
        self.assertEqual(binding_switch.refusal(self.app.topics, lead_target, "acp", model="safe/m-safe"), "")
        self.assertEqual(binding_switch.refusal(self.app.topics, lead_target, "acp", model="basic/m-basic"), binding_switch.CANNOT_LEAD)

        # _legacy_fallback_for skips unverified ACP route and selects first bridge_tools-capable route.
        env = SimpleNamespace(state_dir=self.state, profile=self.ctx.profile, topics=self.app.topics, runtime=self.app.runtime, settings=None)
        ws = web_settings.WebSettings(env)
        chain = (
            butler_settings.WorkerRoute(harness="acp", model="basic/m-basic", effort=""),
            butler_settings.WorkerRoute(harness="acp", model="safe/m-safe", effort="medium"),
        )
        mirrored = ws._legacy_fallback_for(True, chain)
        self.assertEqual((mirrored.harness, mirrored.model), ("acp", "safe/m-safe"))

    def test_assist_uses_registry_titles_and_filters_by_agent_ask_once(self):
        self.assertFalse(hasattr(assist, "NAMES"))
        self.assertEqual(assist.name_of("acp"), "ACP")
        self.assertEqual(assist.name_of("dsh"), "DeepSeek Harness")

        butler_settings.update(self.state, assist=butler_settings.AssistChoice(harness="acp", model="basic/m-basic"))
        bad_route = assist.route(self.app.topics, assist.TRACK, state=self.state)
        self.assertIsNone(bad_route.first)
        self.assertEqual(bad_route.why, "not_one_shot")

        butler_settings.update(self.state, assist=butler_settings.AssistChoice(harness="acp", model="safe/m-safe"))
        ok_route = assist.route(self.app.topics, assist.TRACK, state=self.state)
        self.assertIsNotNone(ok_route.first)
        self.assertEqual(ok_route.first.name, "acp")
        self.assertEqual(ok_route.first.follow, "safe/m-safe")

        # When only unverified agent exists (and settings are auto), ACP disappears from assist.offered.
        butler_settings.update(self.state, assist=butler_settings.AssistChoice())
        self._install_two_agents(include_safe=False)
        offered_values = [value for value, _ in assist.offered(self.app.topics, state=self.state)]
        self.assertNotIn("acp", offered_values)

    def test_assist_ask_goes_to_the_verified_agent_s_ask_once_never_the_claude_one_shot(self):
        """The Harness's own ACP context names no model (its first agent, unverified): a call named on, or 自动 to, the
        verified agent is asked through that agent's ask_once, on the context the check passed, never started as the
        Bridge's Claude Code one-shot with the ACP command."""
        from covey.app.butler import track_judge
        backend = self.app.topics.apps["acp"].harness.backend
        for setting in (butler_settings.AssistChoice(harness="acp", model="safe/m-safe"),
                        butler_settings.AssistChoice(harness="acp")):
            butler_settings.update(self.state, assist=setting)
            assist.forget()
            found = assist.route(self.app.topics, assist.LEARN, state=self.state)
            self.assertIsNotNone(found.first)
            self.assertTrue(track_judge.native(found.first.backend, found.first.ctx))
            asked = []

            def ask_once(ctx, system, data, *, limit, cwd=None, follow="", effort=""):
                asked.append((ctx.model, follow))
                return "ok"
            with mock.patch.object(backend, "ask_once", side_effect=ask_once), \
                    mock.patch.object(track_judge, "claude_once", side_effect=AssertionError("claude one-shot")):
                assist.ask(assist.LEARN, "s", "{}", topics=self.app.topics, limit=5, cwd=self.state / "assist-acp",
                           state=self.state)
            self.assertEqual(len(asked), 1)
            self.assertTrue(asked[0][0].startswith("safe/"))

    def test_settings_rows_and_web_rules_filter_unverified_acp_models_for_butler_and_assist(self):
        menu = available_models(self.app.topics, self.ctx)
        butler_settings.update(
            self.state,
            harness="acp",
            model="safe/m-safe",
            assist=butler_settings.AssistChoice(harness="acp", model="safe/m-safe"),
        )
        drawn = butler_harness.drawn(butler_settings.load(self.state), self.app.topics.apps)
        b_rows = {r.key: r for r in settings_rows.butler_setting_list(drawn, menu, 50)}
        self.assertEqual(dict(b_rows["provider"].options), {"safe": "Safe"})
        self.assertEqual(dict(b_rows["model"].options), {"safe/m-safe": "Safe Model"})

        a_meta = {"options": assist.offered(self.app.topics, state=self.state), "current": "acp", "words": ""}
        a_rows = {r.key: r for r in settings_rows.assist_setting_list(drawn, menu, 50, a_meta)}
        self.assertEqual(dict(a_rows["a_provider"].options), {"safe": "Safe"})
        self.assertEqual(dict(a_rows["a_model"].options), {"safe/m-safe": "Safe Model"})

        rules = web_rules.SettingsRules(self.app.topics)
        self.assertIsNone(
            rules.changes(self.ctx, {}, {"kind": settings_rows.MODEL, "option": "basic/m-basic"}, choices=menu)
        )
        self.assertIsNone(
            rules.changes(self.ctx, {}, {"kind": settings_rows.ASSIST_MODEL, "option": "basic/m-basic"}, choices=menu)
        )

    def test_web_settings_and_launch_emit_structured_filtered_reasons(self):
        env = SimpleNamespace(
            state_dir=self.state,
            profile=self.ctx.profile,
            topics=self.app.topics,
            runtime=self.app.runtime,
            settings=SimpleNamespace(rules=web_rules.SettingsRules(self.app.topics), proxy=None),
        )
        ws = web_settings.WebSettings(env)
        ctx = ws.context()
        menu = available_models(self.app.topics, ctx)
        drawn = butler_harness.drawn(butler_settings.load(self.state), self.app.topics.apps)
        with mock.patch("covey.core.butler.enabled", return_value=True), mock.patch("covey.core.projects.enabled", return_value=True):
            cfg = ws.config(ctx, drawn, menu, "chat-1")
            launch = web_launch.catalog(env, ctx, "chat-1", choices=menu)

        main_filtered = cfg["main"].get("filtered_options") or []
        assist_filtered = cfg["assist"].get("filtered_options") or []
        launch_filtered = launch.get("role_filtered") or []

        self.assertEqual([item["agent"] for item in main_filtered], ["basic"])
        self.assertEqual(main_filtered[0]["title"], "Basic")
        self.assertEqual(set(main_filtered[0]["missing"]), {"mcp", "read_only", "bridge_tools"})
        self.assertIn("普通话题", main_filtered[0]["reason"])

        self.assertEqual([item["agent"] for item in assist_filtered], ["basic"])
        self.assertEqual(assist_filtered[0]["missing"], ["ask_once"])
        self.assertIn("普通话题", assist_filtered[0]["reason"])

        self.assertEqual(launch_filtered, main_filtered)

        # switch_butler refuses unverified ACP model even when ACP has another verified agent.
        with self.assertRaisesRegex(ValueError, "Bridge 工具"):
            web_switch.switch_butler(
                env, "op-1", "chat-1", {"model": "acp:basic/m-basic", "effort": "default", "work_mode": ""}
            )


if __name__ == "__main__":
    unittest.main()
