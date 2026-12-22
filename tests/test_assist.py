"""辅助模型 (app/assist.py, core/assist.py; docs/configuration.md 辅助模型): one way out for the background model calls, and
"说了不用就不用": a matrix of the enabled Harnesses × the setting (自动, Codex, Claude Code, 不用模型) × every feature (A1 to
A10), counting each process a Harness would start, then the cases around it: a timeout that never goes to another Harness,
a break kept across a restart, an official refusal's cooling, Antigravity's accounts, a 整理 whose setting changes halfway, the last check before a process,
Claude Code's error envelope read as a turn's result, and its one-shot inside an extension's relay (E2)."""
from __future__ import annotations

import contextlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import make_context
from support.assist import harness_app, topics_with
from covey.app import assist, availability
from covey.app.butler import track_judge
from covey.app.project import project_sorter
from covey.app.butler.track_judge import Failed
from covey.core import assist as records
from covey.core import butler_settings, gateways, plugin_gateways
from covey.core.harness import AskFailed, HarnessCapabilities
from covey.core.track_route import LiveJob, Message, Quote

NOW = 1_800_000_000.0
ANSWER = '{"route":"merge","target":1,"confidence":0.9}'
SETTINGS = {"auto": butler_settings.AssistChoice(), "codex": butler_settings.AssistChoice(harness="codex"),
            "claude": butler_settings.AssistChoice(harness="claude"), "none": butler_settings.AssistChoice(off=True)}
APPS = (("claude", "codex", "agy"), ("claude", "codex"), ("claude",))


class Spawns:
    """Every process a Harness would start: Claude Code's one-shots, a native Harness's ask_once."""

    def __init__(self):
        self.calls = []

    def count(self, name):
        return sum(1 for call in self.calls if call == name)


def native_app(name, spawns, *, answer=ANSWER, state):
    def ask_once(ctx, system, data, *, limit, cwd=None, **kw):
        spawns.calls.append(name)
        if isinstance(answer, BaseException):
            raise answer
        return answer
    backend = SimpleNamespace(capabilities=lambda ctx: HarnessCapabilities(ask_once=True), ask_once=ask_once,
                              ask_model=lambda ctx, follow="": follow or f"{name}-own")
    ctx = SimpleNamespace(backend_cmd=[name], state_dir=state, options={"harness_id": name}, device=None)
    return harness_app(backend, ctx)


def claude_app(state):
    # Claude Code answers through the Bridge's own one-shot of its CLI, which its capabilities declare (core/gates.py ONE_SHOT).
    backend = SimpleNamespace(wrap_argv=lambda argv, ctx: argv, child_env=lambda ctx: {}, name="claude",
                              capabilities=lambda ctx: HarnessCapabilities(provides=frozenset({"one_shot"})))
    return harness_app(backend, SimpleNamespace(backend_cmd=["claude"], state_dir=state, options={}, device=None))


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.spawns = Spawns()
        patches = [mock.patch.object(track_judge, "claude_once", side_effect=self.claude_once),
                   mock.patch("covey.core.butler.available", return_value=True)]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        for name in ("COVEY_TRACK_JUDGE", "COVEY_TRACK_JUDGE_MS"):
            os.environ.pop(name, None)
        self.claude_answer = json.dumps({"type": "result", "is_error": False, "result": ANSWER})
        self.logs = []

    def claude_once(self, backend, ctx, data, cwd, limit, **kw):
        self.spawns.calls.append("claude")
        self.claude_asked = {"model": kw.get("model"), "effort": kw.get("effort", "")}
        if isinstance(self.claude_answer, BaseException):
            raise self.claude_answer
        return self.claude_answer

    def topics(self, names=("claude", "codex", "agy"), *, default="claude", answers=None):
        answers = answers or {}
        apps = {}
        for name in names:
            apps[name] = claude_app(self.state) if name == "claude" else \
                native_app(name, self.spawns, answer=answers.get(name, ANSWER), state=self.state)
        topics = topics_with(self.state, apps, default=default)
        topics.runtime.log = self.logs.append
        return topics

    def setting(self, choice, butler=None, **more):
        """辅助模型 set to ``choice`` and the other settings ``more``; ``butler``: the butler on or off from now (setUp has it on)."""
        if butler is not None:
            patch = mock.patch("covey.core.butler.available", return_value=butler)
            patch.start()
            self.addCleanup(patch.stop)
        butler_settings.update(self.state, assist=choice, **more)

    def message(self):
        return Message("这个也一起改了", (LiveJob(1, "j1", "running", "整理对比表", NOW - 300, NOW - 200),), Quote(), now=NOW)

    def call(self, topics, feature, manual=False):
        """One call of ``feature`` the way its caller makes it (分流's judge; the others' ask)."""
        if feature == assist.TRACK:
            return assist.judge(self.message(), topics=topics, log=self.logs.append)
        try:
            return assist.ask(feature, "系统", "{}", topics=topics, limit=5, cwd=self.state / "judge", manual=manual)
        except Failed as exc:
            return exc


class MatrixTest(Case):
    def test_a_named_codex_and_none_start_no_claude_code_on_any_feature(self):
        for names in APPS:
            for key, choice in SETTINGS.items():
                for feature in assist.FEATURES:
                    with self.subTest(apps=names, setting=key, feature=feature):
                        self.spawns.calls.clear()
                        topics = self.topics(names)
                        self.setting(choice)
                        self.call(topics, feature)
                        if key in ("codex", "none"):
                            self.assertEqual(self.spawns.count("claude"), 0)
                        if key == "none":
                            self.assertEqual(self.spawns.calls, [])
                        if key == "codex":
                            self.assertEqual(self.spawns.count("codex"), 1 if "codex" in names else 0)
                        if key in ("claude", "auto"):  # 自动 with the butler off follows the Bridge's default: Claude Code.
                            self.assertEqual(self.spawns.count("codex") + self.spawns.count("agy"), 0)
                            self.assertGreaterEqual(self.spawns.count("claude"), 1)

    def test_automatic_follows_the_butler_then_the_named_harnesses(self):
        topics = self.topics()
        self.setting(SETTINGS["auto"], butler=True, harness="agy")
        self.assertEqual(assist.route(topics).harness, "agy")
        self.setting(SETTINGS["auto"], butler=False,
                     topic_defaults=butler_settings.TopicDefaults(harness="codex"))
        self.assertEqual(assist.route(topics).harness, "codex")  # The butler off: it is not followed.
        self.setting(SETTINGS["auto"], butler=False, topic_defaults=butler_settings.TopicDefaults())
        self.assertEqual(assist.route(topics).harness, "claude")  # Nothing named anywhere: the Bridge's default.
        self.setting(SETTINGS["auto"], butler=True, harness="codex")
        found = assist.route(topics)
        self.assertEqual((found.harness, found.rest), ("codex", ()))  # Only the Harnesses the settings name, no others.

    def test_the_followed_settings_model_goes_with_it(self):
        topics = self.topics()
        self.setting(SETTINGS["auto"], butler=True, harness="codex", model="acme/gpt-6-astra")
        with mock.patch.dict(os.environ, {"ACME_API_KEY": "fake-acme-key"}):
            self.assertEqual(assist.route(topics).first.follow, "acme/gpt-6-astra")
        # A gateway with no key yet, or one the Bridge no longer has (its plugin off): refused in its own words, never
        # asked on Codex's own account.
        found = assist.route(topics)
        self.assertEqual((found.first, found.why, found.detail), (None, "unusable", "authentication_error"))
        self.setting(SETTINGS["auto"], butler=True, harness="codex", model="gonegw/gpt-6-astra")
        found = assist.route(topics)
        self.assertEqual((found.first, found.why, found.about, found.detail), (None, "unusable", "codex", "model_unavailable"))
        self.assertEqual(self.spawns.calls, [])
        self.setting(SETTINGS["codex"])
        self.assertEqual(assist.route(topics).first.follow, "")  # Named: its own provider.

    def test_a_named_harness_that_is_not_enabled_or_retired_stays_named(self):
        topics = self.topics(("claude",))
        self.setting(butler_settings.AssistChoice(harness="pi"))
        self.assertEqual(butler_settings.load(self.state).assist.harness, "pi")  # Not emptied into 自动.
        found = assist.route(topics)
        self.assertEqual((found.first, found.why, found.about), (None, "not_enabled", "pi"))


class FollowedBudgetTest(Case):
    """T924, the owner (11-28): 辅助模型 is one setting for every background call (这块不用分开), 自动 the butler's Harness,
    model and budget, a named Harness with its own model and budget as the sections above; no light model put in for 分流
    and 记忆自己长, no lower budget for 整理专项."""

    def native(self, name):
        asked = []

        def ask_once(ctx, system, data, *, limit, cwd=None, **kw):
            asked.append(kw)
            return ANSWER
        backend = SimpleNamespace(capabilities=lambda ctx: HarnessCapabilities(ask_once=True), ask_once=ask_once,
                                  ask_model=lambda ctx, follow="": follow or name)
        ctx = SimpleNamespace(backend_cmd=[name], state_dir=self.state, options={"harness_id": name}, device=None)
        return harness_app(backend, ctx), asked

    def test_the_route_carries_the_model_and_budget_of_the_setting(self):
        topics = self.topics()
        self.setting(SETTINGS["auto"], butler=True, harness="agy", model="gemini-4-neon", effort="xhigh",
                     topic_defaults=butler_settings.TopicDefaults(harness="claude", model="opus", effort="ultracode"))
        found = assist.route(topics, assist.TIDY)
        self.assertEqual((found.first.name, found.first.follow, found.first.effort), ("agy", "gemini-4-neon", "xhigh"))
        self.assertEqual((found.rest[0].follow, found.rest[0].effort), ("opus", "xhigh"))  # Its budget, not the orchestration.
        self.setting(SETTINGS["auto"], butler=True, harness="agy", model="", effort="xhigh")
        self.assertEqual(assist.route(topics, assist.TIDY).first.effort, "")  # No model named: the Harness's own.
        self.setting(butler_settings.AssistChoice(harness="codex", model="gpt-big", effort="high"))
        found = assist.route(topics, assist.TRACK)
        self.assertEqual((found.first.name, found.first.follow, found.first.effort, found.first.named),
                         ("codex", "gpt-big", "high", True))
        self.setting(SETTINGS["codex"])
        self.assertEqual((assist.route(topics).first.follow, assist.route(topics).first.effort), ("", ""))

    def test_every_feature_is_asked_on_the_same_model_and_budget(self):
        app, asked = self.native("agy")
        topics = topics_with(self.state, {"claude": claude_app(self.state), "agy": app}, default="claude")
        topics.runtime.log = self.logs.append
        self.setting(SETTINGS["auto"], butler=True, harness="agy", model="gemini-4-neon", effort="xhigh")
        for feature in (assist.TIDY, assist.BACKFILL, assist.LEARN):
            self.call(topics, feature)
        assist.judge(self.message(), topics=topics, log=self.logs.append)
        self.assertEqual(asked, [{"follow": "gemini-4-neon", "effort": "xhigh"}] * 4)

    def test_claude_code_runs_on_the_settings_model_and_budget_else_the_variable_else_its_own(self):
        topics = self.topics()
        self.setting(SETTINGS["auto"], butler=True, harness="claude", model="opus", effort="xhigh")
        for feature in (assist.TIDY, assist.LEARN):
            self.call(topics, feature)
            self.assertEqual(self.claude_asked, {"model": "opus", "effort": "xhigh"})
        with mock.patch.dict(os.environ, {"COVEY_PROJECT_TIDY_MODEL": "sonnet"}):
            self.call(topics, assist.TIDY)
            self.assertEqual(self.claude_asked, {"model": "opus", "effort": "xhigh"})  # The setting's comes first.
            self.setting(SETTINGS["claude"])
            self.call(topics, assist.TIDY)
            self.assertEqual(self.claude_asked, {"model": "", "effort": ""})  # Retired env is ignored; uses Claude Code's own.
        self.call(topics, assist.TIDY)
        self.assertEqual(self.claude_asked, {"model": "", "effort": ""})  # Nothing: Claude Code's own.
        self.setting(butler_settings.AssistChoice(harness="claude", model="haiku", effort="low"))
        self.call(topics, assist.LEARN)
        self.assertEqual(self.claude_asked, {"model": "haiku", "effort": "low"})
        self.assertEqual(assist.describe(topics)["model"], "haiku")

    def test_the_claude_one_shot_takes_the_model_and_budget_on_its_command_line_or_none(self):
        backend = SimpleNamespace(wrap_argv=lambda argv, ctx: argv)
        ctx = SimpleNamespace(backend_cmd=["claude"])
        argv = track_judge.claude_argv(backend, ctx, False, model="opus", effort="xhigh")
        self.assertEqual((argv[argv.index("--model") + 1], argv[argv.index("--effort") + 1]), ("opus", "xhigh"))
        argv = track_judge.claude_argv(backend, ctx, False, model="")
        self.assertNotIn("--model", argv)
        self.assertNotIn("--effort", argv)

    def test_an_old_settings_file_reads_as_before_and_a_named_harness_keeps_its_model(self):
        path = butler_settings.path(self.state)
        path.write_text(json.dumps({"assist": {"harness": "codex"}}))
        self.assertEqual(butler_settings.load(self.state).assist, butler_settings.AssistChoice(harness="codex"))
        path.write_text(json.dumps({"assist": {"harness": "agy", "model": "gemini-4-neon", "effort": "xhigh"}}))
        self.assertEqual(butler_settings.load(self.state).assist,
                         butler_settings.AssistChoice(harness="agy", model="gemini-4-neon", effort="xhigh"))
        path.write_text(json.dumps({"assist": {"off": True, "model": "x"}}))
        self.assertEqual(butler_settings.load(self.state).assist, butler_settings.AssistChoice(off=True))


class NoStandbyTest(Case):
    """分流 keeps no process between questions (T898): each judgment through Claude Code is one one-shot, none before it."""

    def test_each_judgment_starts_one_one_shot_and_nothing_else(self):
        topics = self.topics()
        self.setting(SETTINGS["claude"])
        for _ in range(2):
            verdict = assist.judge(self.message(), topics=topics, log=self.logs.append)
            self.assertEqual(verdict.route, "merge")
        self.assertEqual(self.spawns.calls, ["claude", "claude"])
        self.assertFalse(hasattr(assist, "warm"))

    def test_a_settings_change_still_clears_the_breaks_and_coolings(self):
        topics = self.topics(answers={"codex": AskFailed("authentication_error")})
        self.setting(SETTINGS["codex"])
        self.call(topics, assist.TIDY)
        self.assertIsNotNone(records.broken(records.read(self.state, fresh=True), "codex"))
        self.setting(SETTINGS["auto"])  # core/butler_settings.py listen: app/assist.py on_settings_changed.
        self.assertIsNone(records.broken(records.read(self.state, fresh=True), "codex"))


class FallbackTest(Case):
    def test_a_timeout_never_goes_to_another_harness(self):
        topics = self.topics(answers={"codex": AskFailed("timeout")})
        self.setting(SETTINGS["auto"], butler=True, harness="codex")
        for feature in (assist.TIDY, assist.LEARN, assist.TRACK):
            with self.subTest(feature=feature):
                self.spawns.calls.clear()
                outcome = self.call(topics, feature)
                self.assertEqual(self.spawns.calls, ["codex"])
                self.assertEqual(getattr(outcome, "reason", getattr(outcome, "why", "")), "timeout")

    def test_an_environment_failure_goes_to_the_next_but_for_the_track_judge(self):
        topics = self.topics(answers={"codex": AskFailed("quota_exhausted", "quota exceeded")})
        self.setting(SETTINGS["auto"], butler=True, harness="codex",
                     topic_defaults=butler_settings.TopicDefaults(harness="claude"))
        verdict = assist.judge(self.message(), topics=topics, log=self.logs.append)
        self.assertEqual((verdict.route, verdict.why), ("new", "quota_exhausted"))
        self.assertEqual(self.spawns.calls, ["codex"])  # 分流 asks once: no second Harness on the message's path.
        records.clear(self.state)
        self.spawns.calls.clear()
        raw = self.call(topics, assist.TIDY)
        self.assertEqual(self.spawns.calls, ["codex", "claude"])
        self.assertEqual(track_judge.answer_text(raw, "claude"), ANSWER)
        self.spawns.calls.clear()
        self.call(topics, assist.TIDY)
        self.assertEqual(self.spawns.calls, ["claude"])  # Codex is broken for 15 minutes: not tried first again.

    def test_a_named_harness_that_fails_is_never_replaced(self):
        topics = self.topics(answers={"codex": AskFailed("authentication_error")})
        self.setting(SETTINGS["codex"])
        outcome = self.call(topics, assist.TIDY)
        self.assertEqual((outcome.reason, outcome.via, self.spawns.calls), ("authentication_error", "codex", ["codex"]))

    def test_a_break_holds_across_a_restart_for_the_automatic_calls_and_not_for_the_owners(self):
        topics = self.topics(answers={"codex": AskFailed("authentication_error")})
        self.setting(SETTINGS["codex"])
        self.call(topics, assist.LEARN)
        assist.forget()  # A restart: nothing in memory.
        records.forget()
        self.assertEqual(records.broken(records.read(self.state, fresh=True), "codex")["code"], "authentication_error")
        self.spawns.calls.clear()
        self.assertEqual(self.call(topics, assist.LEARN).reason, "broken")
        self.assertEqual(self.spawns.calls, [])
        ok = self.topics()
        self.assertEqual(self.call(ok, assist.TIDY).reason, "broken")  # One setting for every feature: the same lane (T924).
        self.assertEqual(self.spawns.calls, [])
        self.assertEqual(records.broken(records.read(self.state, fresh=True), "codex")["model"], "codex-own")
        self.call(ok, assist.LEARN, manual=True)  # The owner's call on the broken lane: tried once, and it clears the break.
        self.assertEqual(self.spawns.calls, ["codex"])
        self.assertIsNone(records.broken(records.read(self.state, fresh=True), "codex"))

    def test_the_last_check_refuses_a_harness_the_settings_no_longer_allow(self):
        topics = self.topics()
        self.setting(SETTINGS["codex"])
        stale = assist.Route(assist.Choice("claude", topics.apps["claude"].harness.backend,
                                           topics.apps["claude"].harness.context))
        with mock.patch.object(assist, "route", return_value=stale):
            outcome = self.call(topics, assist.TIDY)
        self.assertEqual((outcome.reason, self.spawns.calls), ("not_allowed", []))
        self.assertIn("assist refused harness=claude feature=tidy", self.logs)


class RefusalTest(Case):
    def test_a_batch_features_refusal_cools_it_on_that_harness_and_a_settings_change_clears_it(self):
        topics = self.topics(answers={"codex": AskFailed("policy_refusal", "Invalid prompt")})
        self.setting(SETTINGS["auto"], butler=True, harness="codex",
                     topic_defaults=butler_settings.TopicDefaults(harness="claude"))
        self.assertEqual(self.call(topics, assist.TIDY).reason, "policy_refusal")
        self.assertEqual(self.spawns.calls, ["codex"])  # Not sent to the next Harness.
        self.spawns.calls.clear()
        self.assertEqual(assist.route(topics, assist.TIDY).harness, "claude")  # 自动: cooled on Codex only.
        self.setting(SETTINGS["codex"])
        self.assertIsNone(records.cooling(records.read(self.state, fresh=True), "codex", assist.TIDY))  # The owner chose again.

    def test_an_items_refusal_marks_only_that_item(self):
        topics = self.topics(answers={"codex": AskFailed("policy_refusal")})
        self.setting(SETTINGS["codex"])
        self.call(topics, assist.BACKFILL)
        self.assertIsNone(records.cooling(records.read(self.state, fresh=True), "codex", assist.TIDY))
        self.assertIsNone(records.cooling(records.read(self.state, fresh=True), "codex", assist.BACKFILL))
        self.assertEqual(assist.route(topics, assist.BACKFILL).harness, "codex")
        self.assertEqual(assist.route(topics, assist.TIDY).harness, "codex")  # Kept under 整理专项's row, not cooling it.

    def test_the_days_refusals_gate_a_harness(self):
        topics = self.topics(answers={"codex": AskFailed("policy_refusal")})
        self.setting(SETTINGS["codex"])
        for _ in range(records.DAILY_REFUSALS):
            self.call(topics, assist.LEARN)
        self.spawns.calls.clear()
        self.assertEqual(self.call(topics, assist.LEARN).reason, "refusal_gate")
        self.assertEqual(self.spawns.calls, [])


class OtherCasesTest(Case):
    def test_antigravity_with_its_accounts_held_is_not_asked(self):
        topics = self.topics()
        self.setting(butler_settings.AssistChoice(harness="agy"))
        with mock.patch.object(availability, "backend_refusal", return_value=("quota_exhausted", "额度用完了", 0.0)):
            found = assist.route(topics)
            outcome = self.call(topics, assist.LEARN)
        self.assertEqual((found.why, found.detail), ("unusable", "quota_exhausted"))
        self.assertEqual((outcome.reason, self.spawns.calls), ("unusable", []))

    def test_a_tidy_whose_setting_changes_halfway_asks_the_new_one_from_the_next_call(self):
        topics = self.topics()
        where = project_sorter.Where(topics, assist.BACKFILL)
        self.setting(SETTINGS["codex"])
        project_sorter.ask("系统", "{}", where, 5)
        self.setting(SETTINGS["claude"])
        project_sorter.ask("系统", "{}", where, 5)
        self.assertEqual(self.spawns.calls, ["codex", "claude"])

    def test_a_backfill_is_kept_under_the_tidy_row(self):
        topics = self.topics()
        self.setting(SETTINGS["codex"])
        self.call(topics, assist.BACKFILL)
        rows = assist.recent(topics, state=self.state)
        self.assertEqual([(row["feature"], row["label"], row["ok"]) for row in rows], [("tidy", "整理专项", True)])
        self.assertNotIn("backfill", records.read(self.state, fresh=True)["recent"])

    def test_old_rows_of_features_taken_out_are_not_listed(self):
        records.settle(self.state, feature="tidy_realtime", harness="codex", code="timeout")
        records.settle(self.state, feature="patrol", harness="codex")
        records.settle(self.state, feature="learn", harness="codex")
        self.assertEqual([row["feature"] for row in assist.recent(self.topics(), state=self.state)], ["learn"])

    def test_the_recent_row_of_each_feature_for_the_web_page(self):
        topics = self.topics(answers={"codex": AskFailed("authentication_error", "401")})
        self.setting(SETTINGS["codex"])
        self.call(topics, assist.TIDY)
        rows = assist.recent(topics, state=self.state)
        self.assertEqual([(row["feature"], row["name"], row["ok"], row["code"], row["current"]) for row in rows],
                         [("tidy", "Codex", False, "authentication_error", True)])
        self.assertEqual(assist.SHOWN, ("track", "tidy", "learn"))
        self.assertEqual(rows[0]["words"], "登录失效或没有权限")
        self.assertNotIn("401", json.dumps(records.read(self.state, fresh=True)))  # No words of the CLI kept.

    def test_a_row_an_earlier_setting_left_is_marked_and_the_lane_now_is_listed_whatever_its_feature(self):
        """后台活最近一次 after the setting moved from Antigravity on a gateway to Claude Code on another: the old lane's
        failures stay listed, marked not current; the new lane's failure of a feature outside SHOWN (白话精修) is listed
        with its break, so the page never shows the old lane's quota as the trouble of the new one."""
        old_gw = gateways.parse("flux", {"display": "Flux", "prefix": "flux/", "base_url": "https://flux.invalid",
                                         "key_env": "FLUX_KEY", "protocols": ["genai"]}, "")
        new_gw = gateways.parse("relaygw", {"display": "RelayGW", "prefix": "relaygw/", "base_url": "https://relay.invalid",
                                            "key_env": "RELAYGW_KEY", "protocols": ["anthropic-messages"]}, "")
        topics = self.topics()
        records.settle(self.state, feature="track", harness="agy", model="flux/gemini-4-neon", gateway="flux",
                       code="unusable", now=NOW - 86400)  # Asked no model: the lane its setting named then.
        records.settle(self.state, feature="tidy", harness="agy", model="flux/gemini-4-neon", gateway="flux",
                       code="quota_exhausted", ms=1180, now=NOW - 1200)
        records.settle(self.state, feature="report_quip", harness="agy", model="flux/gemini-4-neon", gateway="flux",
                       code="unusable", now=NOW - 900)
        self.setting(butler_settings.AssistChoice(harness="claude", model="relaygw/kimi", effort="high"))
        records.settle(self.state, feature="reply_polish", harness="claude", model="relaygw/kimi", gateway="relaygw",
                       code="model_unavailable", ms=3784, now=NOW - 60)
        with mock.patch.object(gateways, "all_gateways", return_value=(old_gw, new_gw)):
            rows = assist.recent(topics, state=self.state, now=NOW)
        shown = [(row["feature"], row["current"], row["via"], row["code"]) for row in rows]
        self.assertEqual(shown, [("track", False, "Antigravity · Flux · gemini-4-neon", "unusable"),
                                 ("tidy", False, "Antigravity · Flux · gemini-4-neon", "quota_exhausted"),
                                 ("reply_polish", True, "Claude Code · RelayGW · kimi", "model_unavailable")])
        polish = rows[-1]
        self.assertEqual((polish["label"], polish["words"]), ("白话精修", "所选模型在账号里用不了"))
        self.assertEqual(polish["until"], NOW - 60 + records.BREAK_SECONDS)
        self.assertEqual([row["until"] for row in rows[:2]], [0, 0])  # An old lane's break is never the setting's now.
        # Back on the old lane: its rows are the setting's again, the other lane's row of an extra feature is not listed.
        self.setting(butler_settings.AssistChoice(harness="agy", model="flux/gemini-4-neon"))
        with mock.patch.object(gateways, "all_gateways", return_value=(old_gw, new_gw)):
            rows = assist.recent(topics, state=self.state, now=NOW)
        self.assertEqual([(row["feature"], row["current"]) for row in rows],
                         [("track", True), ("tidy", True), ("report_quip", True)])
        # 不用模型: a row that asked nobody because of it is the setting's, an asked one is not.
        records.settle(self.state, feature="learn", harness="", code="none", now=NOW)
        self.setting(SETTINGS["none"])
        rows = {row["feature"]: row["current"] for row in assist.recent(topics, state=self.state, now=NOW)}
        self.assertEqual(rows, {"track": False, "tidy": False, "learn": True})

    def test_the_description_names_the_models(self):
        topics = self.topics()
        self.setting(SETTINGS["codex"])
        self.assertEqual(assist.describe(topics)["words"], "现在：Codex · codex-own。")
        self.setting(butler_settings.AssistChoice(harness="codex", model="gpt-big", effort="high"))
        self.assertEqual(assist.describe(topics)["words"], "现在：Codex · gpt-big · high。")
        self.setting(SETTINGS["auto"], butler=True, harness="codex", model="gpt-big", effort="xhigh")
        self.assertEqual(assist.describe(topics)["words"],
                         "现在：跟随管家，Codex · gpt-big · xhigh。")
        self.setting(SETTINGS["none"])
        self.assertEqual(assist.describe(topics)["words"], "不调模型，只按规则做。")
        self.assertEqual(assist.available(topics)[0], False)


class RecentLaneTest(Case):
    """后台活最近一次 tells the setting's rows from an earlier setting's by lane (Harness, model, gateway), the same
    way when no model was asked: such a row keeps the lane the setting named then, so a move to another model within one
    Harness (its own account's, a gateway's, a plugin relay's; named or 自动 following the butler) leaves the old row
    marked instead of lighting the page's red pill. A row of an old record without its model stands for the Harness's
    own default only."""

    RELAY = gateways.parse("relaygw", {"display": "RelayGW", "prefix": "relaygw/", "base_url": "https://relay.invalid",
                                       "key_env": "RELAYGW_KEY", "protocols": ["anthropic-messages"]}, "")

    def setUp(self):
        super().setUp()
        plug = plugin_gateways.TurnRelay(name="plug", plugin_id="plug", display="Plug", base_url="https://up.invalid",
                                         prefix="plug/")
        for patch in (mock.patch.object(gateways, "all_gateways", return_value=(self.RELAY,)),
                      mock.patch.object(plugin_gateways, "turn_relays", return_value=(plug,)),
                      mock.patch.object(availability, "evaluate",
                                        return_value=availability.Verdict(False, "hard", "quota_exhausted"))):
            patch.start()
            self.addCleanup(patch.stop)

    def unrouted(self, topics, choice, **butler):
        """分流 under ``choice`` (``butler``: the butler's own settings) while every Harness is out of quota: no model is
        asked; the row it kept."""
        self.setting(choice, **butler)
        self.assertEqual(self.call(topics, assist.TRACK).why, "unusable")
        return records.read(self.state, fresh=True)["recent"]["track"]

    def current(self, topics, choice, **butler):
        """{feature: current} of 后台活最近一次 once the setting is ``choice``."""
        self.setting(choice, **butler)
        return {row["feature"]: row["current"] for row in assist.recent(topics, state=self.state, now=NOW)}

    def test_a_call_that_asked_no_model_keeps_the_lane_its_setting_named(self):
        topics = self.topics()
        for choice, butler, lane in (
                (butler_settings.AssistChoice(harness="claude", model="relaygw/kimi"), {}, ("claude", "relaygw/kimi", "relaygw")),
                (butler_settings.AssistChoice(harness="claude", model="plug/claude-opus-5"), {},
                 ("claude", "plug/claude-opus-5", "")),
                (SETTINGS["codex"], {}, ("codex", "codex-own", "")),  # The model its own default runs on, as a call's lane.
                (SETTINGS["auto"], {"butler": True, "harness": "codex", "model": "gpt-big"}, ("codex", "gpt-big", ""))):
            with self.subTest(choice=choice, butler=butler):
                row = self.unrouted(topics, choice, **butler)
                self.assertEqual((row["harness"], row["model"], row["gateway"]), lane)
                self.assertEqual(self.spawns.calls, [])

    def test_a_row_that_asked_no_model_is_the_setting_s_now_only_on_the_lane_it_named(self):
        topics = self.topics()

        def claude(model=""):
            return butler_settings.AssistChoice(harness="claude", model=model)

        for old, new in ((claude(), claude("claude-opus-5")), (claude("claude-opus-5"), claude()),
                         (claude(), claude("relaygw/kimi")), (claude(), claude("plug/claude-opus-5")),
                         (claude("relaygw/kimi"), claude("plug/claude-opus-5"))):
            with self.subTest(old=old.model, new=new.model):
                self.unrouted(topics, old)
                self.assertTrue(self.current(topics, old)["track"])
                self.assertFalse(self.current(topics, new)["track"])
        # 自动: the butler moved to another model of Claude Code.
        self.unrouted(topics, SETTINGS["auto"], butler=True, harness="claude", model="relaygw/kimi")
        self.assertTrue(self.current(topics, SETTINGS["auto"], harness="claude", model="relaygw/kimi")["track"])
        self.assertFalse(self.current(topics, SETTINGS["auto"], harness="claude", model="plug/claude-opus-5")["track"])
        self.assertFalse(self.current(topics, SETTINGS["auto"], harness="claude", model="")["track"])

    def test_an_old_record_s_row_without_its_model_stands_for_the_harness_s_own_default_only(self):
        topics = self.topics()
        records.path(self.state).write_text(json.dumps({"version": 2, "recent": {
            "track": {"harness": "claude", "ok": False, "code": "unusable", "at": NOW - 60},
            "tidy": {"harness": "codex", "ok": False, "code": "unusable", "at": NOW - 60}}}))
        records.forget()
        for choice, butler, expected in (
                (SETTINGS["claude"], {}, {"track": True, "tidy": False}),
                (butler_settings.AssistChoice(harness="claude", model="claude-opus-5"), {}, {"track": False, "tidy": False}),
                (butler_settings.AssistChoice(harness="claude", model="relaygw/kimi"), {}, {"track": False, "tidy": False}),
                (butler_settings.AssistChoice(harness="claude", model="plug/claude-opus-5"), {}, {"track": False, "tidy": False}),
                (SETTINGS["codex"], {}, {"track": False, "tidy": True}),  # Its own default, though the lane names its model.
                (butler_settings.AssistChoice(harness="codex", model="gpt-big"), {}, {"track": False, "tidy": False}),
                (SETTINGS["auto"], {"butler": True, "harness": "claude", "model": ""}, {"track": True, "tidy": False}),
                (SETTINGS["auto"], {"butler": True, "harness": "claude", "model": "relaygw/kimi"}, {"track": False, "tidy": False})):
            with self.subTest(choice=choice, butler=butler):
                self.assertEqual(self.current(topics, choice, **butler), expected)


class ClaudeEnvelopeTest(unittest.TestCase):
    """Claude Code's one-shot error envelope read the way a turn's result row is (T883 P0-2)."""

    def test_its_errors_are_the_turns_reasons(self):
        cases = ((dict(is_error=True, api_error_status=401, result="Invalid API key"), "authentication_error"),
                 (dict(is_error=True, api_error_status=429, result="rate_limit_error"), "rate_limited"),
                 (dict(is_error=True, api_error_status=402, result="credit balance"), "quota_exhausted"),
                 (dict(is_error=False, stop_reason="refusal", result=""), "policy_refusal"),
                 (dict(is_error=True, result="Prompt is too long"), "too_long"),
                 (dict(is_error=True, result="something odd"), "model_error"))
        for envelope, want in cases:
            with self.subTest(want=want), self.assertRaises(Failed) as caught:
                track_judge.answer_text(json.dumps({"type": "result", "subtype": "success", **envelope}), "claude")
            self.assertEqual(caught.exception.reason, want)

    def test_a_non_zero_exit_with_its_envelope_on_stdout(self):
        envelope = json.dumps({"type": "result", "is_error": True, "api_error_status": 403,
                               "result": "OAuth token revoked " + "sk" + "-ant-" + "abcdef" * 4})
        script = f"import sys; sys.stdout.write({envelope!r}); sys.exit(1)"
        with self.assertRaises(Failed) as caught:
            track_judge.run(["python3", "-c", script], "", os.environ.copy(), None, 10)
        self.assertEqual(caught.exception.reason, "authentication_error")
        self.assertNotIn("abcdefabcdef", caught.exception.detail)  # core/failure.py said_of hides it.

    def test_a_bare_stderr_is_read_by_its_words(self):
        script = "import sys; sys.stderr.write('API Error: Connection error (ECONNREFUSED)'); sys.exit(1)"
        with self.assertRaises(Failed) as caught:
            track_judge.run(["python3", "-c", script], "", os.environ.copy(), None, 10)
        self.assertEqual(caught.exception.reason, "transport_error")

    def test_the_one_shot_runs_inside_the_backends_one_shot_with_its_settings(self):
        seen = {}

        @contextlib.contextmanager
        def one_shot(ctx, env, *, run_id=""):
            seen["inside"] = True
            yield ctx, {**env, "RELAY": "1"}, {"disableAllHooks": True, "env": {"ANTHROPIC_BASE_URL": "http://127.0.0.1:9"}}
            seen["inside"] = False
        backend = SimpleNamespace(wrap_argv=lambda argv, ctx: argv, child_env=lambda ctx: {}, one_shot=one_shot)
        ctx = make_context(Path("/absolute"), backend_cmd=["claude"])

        def run(argv, data, env, cwd, limit):
            seen.update(argv=argv, env=env, during=seen["inside"])
            return "{}"
        with mock.patch.object(track_judge, "run", side_effect=run):
            track_judge.claude_once(backend, ctx, "{}", Path("/absolute/state"), 5)
        settings = json.loads(seen["argv"][seen["argv"].index("--settings") + 1])
        self.assertEqual(settings["env"]["ANTHROPIC_BASE_URL"], "http://127.0.0.1:9")
        self.assertTrue(settings["disableAllHooks"])
        self.assertTrue(seen["during"])
        self.assertEqual(seen["env"]["RELAY"], "1")

    def one_shot_through(self, ctx, model, effort=""):
        """(relay calls, argv, env) of one claude_once on ``model`` at ``effort`` through the real ClaudeBackend's
        one_shot, a unified gateway "relaygw/" configured and its relay faked (nothing listens, nothing starts)."""
        from covey.backends.claude import bridge as claude_bridge
        gateway = gateways.parse("relaygw", {"display": "RelayGW", "prefix": "relaygw/", "base_url": "https://relay.invalid",
                                             "key_env": "RELAYGW_KEY", "protocols": ["anthropic-messages"]}, "")
        relays, seen = [], {}

        @contextlib.contextmanager
        def relay(request, gw, state_dir, harness, *, model, effort, env):
            relays.append({"gateway": gw.name, "harness": harness, "model": model, "effort": effort})
            yield SimpleNamespace(base_url="http://127.0.0.1:9"), ()

        def run(argv, data, env, cwd, limit):
            seen.update(argv=argv, env=env)
            return "{}"
        with mock.patch.object(gateways, "all_gateways", return_value=(gateway,)), \
                mock.patch.object(claude_bridge, "gateway_relay", side_effect=relay), \
                mock.patch.object(claude_bridge.extensions, "hooks", return_value=[]), \
                mock.patch.object(claude_bridge.ClaudeBackend, "child_env", return_value={"HOME": "/absolute"}), \
                mock.patch.object(track_judge, "run", side_effect=run):
            track_judge.claude_once(claude_bridge.ClaudeBackend(), ctx, "{}", Path("/absolute/state"), 5, model=model,
                                    effort=effort)
        return relays, seen["argv"], seen["env"]

    def test_a_model_no_route_takes_is_refused_before_claude_code_is_handed_it(self):
        """A retired provider's model, or one of a gateway whose plugin is gone (the 辅助模型 saved on it before): Failed
        model_unavailable in the route's words before the backend's one-shot or Claude Code starts, never the prefixed id
        handed to the account's own login; the 辅助模型's check (availability ``assist``) refuses it first, the same way."""
        started = []

        @contextlib.contextmanager
        def one_shot(ctx, env, run_id=""):
            started.append(ctx.model)
            yield ctx, env, {}
        backend = SimpleNamespace(wrap_argv=lambda argv, ctx: argv, child_env=lambda ctx: {}, one_shot=one_shot)
        ctx = make_context(Path("/absolute"), backend_cmd=["claude"])
        with mock.patch.object(gateways, "all_gateways", return_value=()), \
                mock.patch.object(plugin_gateways, "turn_relays", return_value=()), \
                mock.patch.object(track_judge, "run") as run:
            for model, words in (("traex/claude-opus-5-5", "已下线的供应商「TRAE」"),
                                 ("gonegw/claude-opus-5", "模型网关插件没有安装或已停用")):
                with self.subTest(model=model):
                    with self.assertRaises(Failed) as caught:
                        track_judge.claude_once(backend, ctx, "{}", Path("/absolute/state"), 5, model=model)
                    self.assertEqual(caught.exception.reason, "model_unavailable")
                    self.assertIn(words, caught.exception.detail)
                    verdict = availability.evaluate(ctx.state_dir, "claude", model, caller="assist")
                    self.assertEqual((verdict.usable, verdict.code), (False, "model_unavailable"))
        self.assertEqual(started, [])
        run.assert_not_called()

    def test_a_gateway_model_goes_through_its_relay_and_reaches_claude_code_bare(self):
        """The 辅助模型 named on a model gateway (relaygw/kimi): the one-shot starts that gateway's relay for the bare model
        and Claude Code is pointed at the relay with the bare model, though the Harness's own context names its own model;
        never the prefixed id straight to the account's own Claude Code (model_unavailable there)."""
        ctx = make_context(Path("/absolute"), backend_cmd=["claude"], model="claude-opus-4-6", effort="max")
        relays, argv, env = self.one_shot_through(ctx, "relaygw/kimi-k3.1-pro", "high")
        self.assertEqual(relays, [{"gateway": "relaygw", "harness": "claude", "model": "kimi-k3.1-pro", "effort": "high"}])
        self.assertEqual(argv[argv.index("--model") + 1], "kimi-k3.1-pro")
        self.assertEqual(argv[argv.index("--effort") + 1], "high")
        self.assertNotIn("relaygw/kimi-k3.1-pro", argv)
        self.assertEqual(env["ANTHROPIC_BASE_URL"], "http://127.0.0.1:9")
        # A budget only the gateway takes: the relay holds the requests to it, Claude Code's --effort (which rejects it) is left off.
        relays, argv, _ = self.one_shot_through(ctx, "relaygw/kimi-k3.1-pro", "minimal")
        self.assertEqual(relays[0]["effort"], "minimal")
        self.assertNotIn("--effort", argv)

    def test_a_model_of_the_account_never_rides_the_harness_s_gateway(self):
        """The Harness's own context on a gateway's model, the question on one of the account's own: no relay, the
        question's model on the command line and the account's own login (no relay address in the environment)."""
        ctx = make_context(Path("/absolute"), backend_cmd=["claude"], model="relaygw/kimi-k3.1-pro")
        relays, argv, env = self.one_shot_through(ctx, "claude-haiku-4-5", "low")
        self.assertEqual(relays, [])
        self.assertEqual(argv[argv.index("--model") + 1], "claude-haiku-4-5")
        self.assertEqual(env, {"HOME": "/absolute"})
        relays, argv, _ = self.one_shot_through(ctx, "", "")  # Claude Code's own model: no --model, no relay.
        self.assertEqual(relays, [])
        self.assertNotIn("--model", argv)


class LaneTest(Case):
    """Breaks, coolings and the day's gate are kept for a lane (core/assist.py Lane: Harness, model, gateway): one lane's
    trouble never stops another, an old record's Harness-wide rows still hold, and the owner's call goes past once a minute."""

    def test_a_lane_s_break_stops_that_lane_only(self):
        records.settle(self.state, feature="tidy", harness="codex", model="gw/big", gateway="gw", code="transport_error")
        data = records.read(self.state, fresh=True)
        self.assertEqual(records.broken(data, records.Lane("codex", "gw/big", "gw"))["code"], "transport_error")
        self.assertIsNone(records.broken(data, records.Lane("codex", "big", "")))  # The same Harness on its own login.
        self.assertIsNone(records.broken(data, records.Lane("claude", "gw/big", "gw")))
        self.assertEqual(records.broken(data, "codex")["model"], "gw/big")  # A Harness's name: any of its lanes.
        self.assertEqual(list(data["lanes"]), ["codex|gw/big|gw"])
        self.assertEqual(data["breakers"], {})  # The old Harness-wide rows are never written again.
        topics = self.topics(answers={"codex": AskFailed("authentication_error")})
        self.setting(SETTINGS["codex"])
        self.call(topics, assist.LEARN)  # codex-own breaks.
        self.spawns.calls.clear()
        ok = self.topics()
        self.assertEqual(self.call(ok, assist.LEARN).reason, "broken")
        self.assertEqual(self.call(ok, assist.TIDY).reason, "broken")  # One model for every feature (T924): its lane too.
        self.assertEqual(self.spawns.calls, [])
        self.assertEqual(records.broken(records.read(self.state, fresh=True), "codex")["model"], "codex-own")

    def test_a_refusal_cools_and_counts_for_its_lane_only(self):
        self.setting(SETTINGS["codex"])  # First: a change of the setting clears the coolings.
        for _ in range(records.DAILY_REFUSALS):
            records.settle(self.state, feature="tidy", harness="codex", model="codex-own", code="policy_refusal", batch=True)
        data = records.read(self.state, fresh=True)
        big, light = records.Lane("codex", "codex-own"), records.Lane("codex", "codex-light")
        self.assertTrue(records.gated(data, big))
        self.assertIsNotNone(records.cooling(data, big, "tidy"))
        self.assertFalse(records.gated(data, light))
        self.assertIsNone(records.cooling(data, light, "tidy"))
        self.assertEqual(records.refusals_today(data, "codex"), records.DAILY_REFUSALS)
        topics = self.topics()
        self.assertEqual(assist.route(topics, assist.TIDY).why, "cooling")
        self.assertEqual(assist.route(topics, assist.LEARN).why, "refusal_gate")  # The same lane: the day's gate holds it.

    def test_an_old_record_s_harness_wide_rows_hold_every_lane_until_they_run_out(self):
        now = NOW
        old = {"version": 1, "breakers": {"codex": {"code": "quota_exhausted", "model": "", "at": NOW, "until": NOW + 600}},
               "cooling": {"claude:tidy": {"at": NOW, "until": NOW + 600}},
               "refusals": {"day": records.day_of(NOW), "counts": {"agy": records.DAILY_REFUSALS - 1}},
               "recent": {"tidy": {"harness": "codex", "model": "", "ok": False, "code": "quota_exhausted", "ms": 9, "at": NOW}}}
        records.path(self.state).write_text(json.dumps(old))
        data = records.read(self.state, fresh=True)
        self.assertEqual(records.broken(data, records.Lane("codex", "any", "gw"), now)["code"], "quota_exhausted")
        self.assertIsNone(records.broken(data, records.Lane("codex", "any"), NOW + 601))
        self.assertIsNotNone(records.cooling(data, records.Lane("claude", "sonnet"), "tidy", now))
        self.assertEqual(records.refusals_today(data, records.Lane("agy", "g"), now), records.DAILY_REFUSALS - 1)
        records.settle(self.state, feature="learn", harness="agy", model="g", code="policy_refusal", now=now)
        data = records.read(self.state, fresh=True)
        self.assertTrue(records.gated(data, records.Lane("agy", "g"), now))  # The old count and the lane's together.
        self.assertFalse(records.gated(data, records.Lane("agy", "other"), now))
        self.assertEqual(data["recent"]["tidy"]["code"], "quota_exhausted")  # The old rows read as they were.
        records.settle(self.state, feature="tidy", harness="codex", model="codex-big", now=now)  # A success of a lane.
        self.assertEqual(records.read(self.state, fresh=True)["breakers"], {})  # Clears its Harness's old break.

    def test_the_owner_s_call_goes_past_a_break_a_cooling_or_the_gate_once_a_lane_a_minute(self):
        topics = self.topics()
        self.setting(SETTINGS["codex"])
        lane = records.Lane("codex", "codex-own")
        for kept in ({"broken": {"code": "authentication_error", "until": NOW * 2}},
                     {"cooling": {"tidy": {"until": NOW * 2}}},
                     {"refusals": {"day": records.day_of(time_now()), "count": records.DAILY_REFUSALS}}):
            with self.subTest(kept=sorted(kept)):
                records.forget()
                records.path(self.state).write_text(json.dumps({"lanes": {lane.key: {"harness": "codex",
                                                                                     "model": "codex-own", **kept}}}))
                self.spawns.calls.clear()
                why = {"broken": "broken", "cooling": "cooling", "refusals": "refusal_gate"}[next(iter(kept))]
                self.assertEqual(self.call(topics, assist.TIDY).reason, why)  # An automatic call: not asked.
                self.assertEqual(assist.route(topics, assist.TIDY, manual=True).first.bypass, why)
                self.call(topics, assist.TIDY, manual=True)  # ✨ 整理: goes, once.
                self.assertEqual(self.spawns.calls, ["codex"])
                again = self.call(topics, assist.TIDY, manual=True)
                if why != "broken":  # A break the answer cleared is no longer in the way; a cooling or the gate are.
                    self.assertEqual((again.reason, self.spawns.calls), (why, ["codex"]))
                self.assertTrue(any(f"assist past {why} harness=codex feature=tidy" in line for line in self.logs))
                records.change(self.state, lambda data: data["lanes"][lane.key].update(tried=time_now() - 61))
                self.call(topics, assist.TIDY, manual=True)  # A minute later: once more.
                self.assertEqual(self.spawns.calls.count("codex"), 2 if why != "broken" else 3)

    def test_two_calls_of_the_owner_at_once_take_the_one_try(self):
        lane = records.Lane("codex", "codex-big")
        self.assertTrue(records.take_try(self.state, lane, now=NOW))
        self.assertFalse(records.take_try(self.state, lane, now=NOW + 30))
        self.assertTrue(records.take_try(self.state, records.Lane("codex", "codex-light"), now=NOW + 30))
        self.assertTrue(records.take_try(self.state, lane, now=NOW + records.TRY_SECONDS))
        self.assertFalse(records.may_try(records.read(self.state, fresh=True), lane, now=NOW + records.TRY_SECONDS + 1))


class ExternalGatewayIsolationTest(unittest.TestCase):
    """External prefixed gateways (such as Flux on Antigravity) stay isolated from native Google account-pool quota,
    native authentication preflight failures, native observations, and ready() cache entries on the same Harness."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        assist.forget()
        self.addCleanup(assist.forget)
        keys = mock.patch.dict(os.environ, {"FLUX_KEY": "fake-flux-key", "RELAY_KEY": "fake-relay-key"})
        keys.start()
        self.addCleanup(keys.stop)
        self.flux = gateways.Gateway(
            name="flux", display="Flux", base_url="https://flux.invalid", key_env="FLUX_KEY",
            prefix="flux/", harnesses=("agy", "claude", "codex"),
        )
        self.relay = gateways.Gateway(
            name="super-relay", display="SuperRelay", base_url="https://relay.invalid", key_env="RELAY_KEY",
            prefix="super-relay/", harnesses=("agy", "claude", "codex"),
        )

    def _agy_topics(self, *, health=None):
        from covey.backends.agy.bridge import AntigravityBackend

        ctx = SimpleNamespace(backend_cmd=["agy"], state_dir=self.state, options={"harness_id": "agy"}, device=None)
        app = harness_app(AntigravityBackend(), ctx)
        return topics_with(self.state, {"agy": app}, default="agy", health=health)

    def test_external_gateway_passes_route_check_and_describe_when_native_agy_is_exhausted_and_unauthed(self):
        from covey.backends.agy import accounts as agy_accounts

        health = {
            "preflight": {"agy": {"status": "unavailable", "reason": "authentication"}},
            "observations": [{
                "backend": "agy", "model": "gemini-4-neon", "status": "failed",
                "error": "quota_exhausted", "checked_at": NOW - 30,
            }],
        }
        topics = self._agy_topics(health=health)
        butler_settings.update(
            self.state,
            harness="agy",
            model="flux/gemini-4-neon-261118",
            effort="xhigh",
            assist=butler_settings.AssistChoice(harness="agy", model="flux/gemini-4-neon-261118", effort="medium"),
        )
        with mock.patch.object(gateways, "all_gateways", return_value=(self.flux, self.relay)), \
                mock.patch.object(agy_accounts, "configured", return_value=True), \
                mock.patch.object(agy_accounts, "load", return_value=["主号", "副号"]), \
                mock.patch.object(agy_accounts, "held", return_value=True), \
                mock.patch("covey.core.agy_home.signed_in", return_value=False), \
                mock.patch("covey.core.butler.available", return_value=True):
            # Named mode: Flux passes route(), check(), describe(), and available().
            found = assist.route(topics, assist.TRACK, now=NOW)
            self.assertIsNotNone(found.first)
            self.assertEqual((found.first.name, found.first.follow), ("agy", "flux/gemini-4-neon-261118"))
            self.assertEqual(
                assist.check(self.state, topics.runtime, topics.apps, "agy", assist.TIDY,
                             manual=False, data=records.empty(), now=NOW, follow="flux/gemini-4-neon-261118"),
                ("", "", None, ""),
            )
            desc = assist.describe(topics)
            self.assertEqual((desc["why"], desc["model"]), ("", "flux/gemini-4-neon-261118"))
            self.assertNotIn("现在用不了", desc["words"])
            self.assertIn("flux/gemini-4-neon-261118", desc["words"])
            self.assertEqual(assist.available(topics), (True, ""))

            # Auto mode following butler on Flux also passes.
            butler_settings.update(self.state, assist=butler_settings.AssistChoice())
            auto_route = assist.route(topics, assist.TRACK, now=NOW)
            self.assertIsNotNone(auto_route.first)
            self.assertEqual(auto_route.first.follow, "flux/gemini-4-neon-261118")

    def test_native_agy_still_reports_quota_exhausted_and_executable_missing_blocks_all_providers(self):
        from covey.app import availability
        from covey.backends.agy import accounts as agy_accounts

        topics = self._agy_topics()
        butler_settings.update(
            self.state,
            assist=butler_settings.AssistChoice(harness="agy", model="gemini-4-neon", effort="medium"),
        )
        refusal = {"detail": "Antigravity 的 1 个号的 Gemini 额度都用完了", "reset_at": NOW + 3600, "group": "gemini"}
        with mock.patch.object(gateways, "all_gateways", return_value=(self.flux,)), \
                mock.patch.object(agy_accounts, "configured", return_value=True), \
                mock.patch.object(agy_accounts, "refusal", return_value=refusal):
            found = assist.route(topics, assist.TRACK, now=NOW)
            self.assertIsNone(found.first)
            self.assertEqual((found.why, found.detail), ("unusable", "quota_exhausted"))
            self.assertIn("额度用完了", assist.describe(topics)["words"])

            # Missing executable still blocks external gateways (CLI binary itself is gone).
            missing_rt = SimpleNamespace(availability_health={
                "preflight": {"agy": {"status": "unavailable", "reason": "executable_missing"}},
                "observations": [],
            })
            for model in ("flux/gemini-4-neon-261118", "gemini-4-neon"):
                found = availability.evaluate(self.state, "agy", model, runtime=missing_rt, caller="assist", now=NOW)
                self.assertEqual((found.usable, found.code), (False, "spawn_failed"), model)

    def test_observations_and_auth_preflight_are_isolated_by_provider(self):
        from covey.app import availability
        from covey.core import providers

        runtime = SimpleNamespace(availability_health={
            "preflight": {"claude": {"status": "unavailable", "reason": "authentication"}},
            "observations": [{
                "backend": "agy", "model": "flux/gemini-4-neon-261118", "status": "failed",
                "error": "quota_exhausted", "checked_at": NOW - 10,
            }],
        })
        own_relay = providers.Provider("aster", "claude", "Aster", "aster/", "包装命令", own_login=True)

        def code(harness, model):
            return availability.evaluate(self.state, harness, model, runtime=runtime, caller="assist", now=NOW).code

        with mock.patch.object(gateways, "all_gateways", return_value=(self.flux, self.relay)):
            self.assertEqual(code("agy", "flux/gemini-4-neon-261118"), "quota_exhausted")
            self.assertEqual(code("agy", "super-relay/ssd"), "")
            self.assertEqual(code("agy", "gemini-4-neon"), "")
            self.assertEqual(code("agy", ""), "")
            self.assertEqual(code("claude", "flux/claude-opus-4-6"), "")
            self.assertEqual(code("claude", "claude-opus-4-6"), "authentication_error")
            with mock.patch.object(providers, "providers", return_value=(*providers.providers(), own_relay)):
                self.assertEqual(code("claude", "aster/opus"), "authentication_error")

    def test_the_backend_refusal_kept_for_the_hot_path_does_not_leak_between_native_and_gateways(self):
        from covey.app import availability
        from covey.backends.agy import accounts as agy_accounts
        from covey.backends.agy.bridge import AntigravityBackend

        backend = AntigravityBackend()
        ctx = SimpleNamespace(backend_cmd=["agy"], state_dir=self.state, options={"harness_id": "agy"}, device=None)
        refusal = {"detail": "Antigravity 的 1 个号的 Gemini 额度都用完了", "reset_at": NOW + 3600, "group": "gemini"}

        def code(model):
            return availability.evaluate(self.state, "agy", model, ctx=ctx, backend=backend, caller="assist", now=NOW).code

        with mock.patch.object(gateways, "all_gateways", return_value=(self.flux, self.relay)), \
                mock.patch.object(agy_accounts, "configured", return_value=True), \
                mock.patch.object(agy_accounts, "refusal", return_value=refusal):
            # Native first, then external gateway: a kept quota_exhausted must not bleed into Flux.
            self.assertEqual(code("gemini-4-neon"), "quota_exhausted")
            self.assertEqual(code("flux/gemini-4-neon-261118"), "")

            # Reverse order: a kept healthy Flux must not hide the native quota_exhausted.
            assist.forget()
            self.assertEqual(code("flux/gemini-4-neon-261118"), "")
            self.assertEqual(code("gemini-4-neon"), "quota_exhausted")

            # Kept per model: asked once for one model, again for another gateway.
            assist.forget()
            with mock.patch.object(backend, "start_refusal", wraps=backend.start_refusal) as spy:
                self.assertEqual(code("flux/gemini-4-neon-261118"), "")
                self.assertEqual(code("flux/gemini-4-neon-261118"), "")
                self.assertEqual(code("super-relay/ssd"), "")
                self.assertEqual(spy.call_count, 2)

    def test_agy_readiness_respects_gateway_quota_hold_missing_or_retired_gateway_and_native_groups(self):
        from covey.app import availability
        from covey.backends.agy import accounts as agy_accounts
        from covey.backends.agy.bridge import AntigravityBackend
        from covey.core import quota_hold

        backend = AntigravityBackend()
        ctx = SimpleNamespace(backend_cmd=["agy"], state_dir=self.state, options={"harness_id": "agy"}, device=None)

        def code(model):
            assist.forget()
            return availability.evaluate(self.state, "agy", model, ctx=ctx, backend=backend, caller="assist", now=NOW).code

        with mock.patch.object(gateways, "all_gateways", return_value=(self.flux, self.relay)):
            # Active quota_hold on Flux blocks Flux alone, leaving SuperRelay unaffected.
            with mock.patch.object(
                quota_hold, "blocks",
                side_effect=lambda state, harness, model, now=None: (self.flux, {"reset_at": NOW + 60, "checked_at": NOW})
                if model.startswith("flux/") else None,
            ):
                self.assertEqual(code("flux/gemini-4-neon-261118"), "quota_exhausted")
                self.assertEqual(code("super-relay/ssd"), "")

            self.assertEqual(code("magpie/old-model"), "model_unavailable")
            self.assertEqual(code("gonegw/some-model"), "model_unavailable")

            # A native 3p model is refused by the 3p group's own hold, never the Gemini one.
            with mock.patch.object(agy_accounts, "configured", return_value=True), \
                    mock.patch.object(agy_accounts, "refusal",
                                      side_effect=lambda state, model: {"detail": "Gemini 额度用完了", "reset_at": NOW + 60,
                                                                        "group": "gemini"}
                                      if agy_accounts.group_of(state, model) == "gemini" else None):
                self.assertEqual(code("gemini-4-neon"), "quota_exhausted")
                self.assertEqual(code("claude-sonnet-4"), "")

    def test_all_roles_and_settings_agree_on_external_gateway_vs_native_availability(self):
        from support import make_context
        from covey.app import availability
        from covey.app.launch import harness_switch
        from covey.app.web import web_rules
        from covey.backends.agy import accounts as agy_accounts
        from covey.backends.agy.bridge import AntigravityBackend
        from covey.core import scheduler_failover
        from covey.core.state import write_json

        flux_model = "flux/gemini-4-neon-261118"
        native_model = "gemini-4-neon"
        write_json(self.state / "backend-health" / "agy-native.json", {
            "backend": "agy", "model": native_model, "checked_at": NOW - 30,
            "status": "failed", "error": "quota_exhausted",
        })
        health = {
            "preflight": {"agy": {"status": "unavailable", "reason": "authentication"}},
            "observations": availability.snapshot(self.state),
        }
        topics = self._agy_topics(health=health)
        backend = AntigravityBackend()
        flux_ctx = make_context(self.state, state_dir=self.state, model=flux_model, effort="medium")
        native_ctx = make_context(self.state, state_dir=self.state, model=native_model, effort="medium")
        refusal_row = {"detail": "Antigravity 的 2 个号的 Gemini 额度都用完了", "reset_at": NOW + 3600, "group": "gemini"}
        sel = SimpleNamespace(choices={
            f"agy:{native_model}": {"harness_id": "agy", "model": native_model},
            f"agy:{flux_model}": {"harness_id": "agy", "model": flux_model},
        })

        with mock.patch.object(gateways, "all_gateways", return_value=(self.flux,)), \
                mock.patch.object(agy_accounts, "configured", return_value=True), \
                mock.patch.object(agy_accounts, "load", return_value=["主号"]), \
                mock.patch.object(agy_accounts, "held", return_value=True), \
                mock.patch.object(agy_accounts, "refusal", return_value=refusal_row), \
                mock.patch("covey.core.agy_home.signed_in", return_value=False):
            # Butler & lead failover pool identity and the failover's availability agree.
            self.assertFalse(scheduler_failover.pool_identity(self.state, "agy", flux_model)["own_login"])
            self.assertTrue(scheduler_failover.pool_identity(self.state, "agy", native_model)["own_login"])
            self.assertTrue(availability.evaluate(self.state, "agy", flux_model, runtime=topics.runtime,
                                                  caller="failover", now=NOW).usable)
            self.assertFalse(availability.evaluate(self.state, "agy", native_model, runtime=topics.runtime,
                                                   caller="failover", now=NOW).usable)

            # A topic's turn start and harness_switch preselection agree.
            self.assertTrue(availability.evaluate(self.state, "agy", flux_model, ctx=flux_ctx, backend=backend,
                                                  mode="preflight", caller="task", now=NOW).usable)
            self.assertEqual(availability.evaluate(self.state, "agy", native_model, ctx=native_ctx, backend=backend,
                                                   mode="preflight", caller="task", now=NOW).code, "quota_exhausted")
            with mock.patch("time.time", return_value=NOW):
                self.assertEqual(
                    harness_switch.other_harness_key(topics, self.state, sel, {"harness_id": "codex"}),
                    f"agy:{flux_model}",
                )

            # Assist routing and web settings display agree for both Flux and native.
            rules_panel = web_rules.SettingsRules(topics)
            butler_settings.update(
                self.state,
                assist=butler_settings.AssistChoice(harness="agy", model=flux_model, effort="medium"),
            )
            with mock.patch("time.time", return_value=NOW):
                self.assertIsNotNone(assist.route(topics, assist.TRACK, now=NOW).first)
                flux_words = rules_panel.assist_row(flux_ctx, butler_settings.load(self.state))["words"]
                self.assertNotIn("现在用不了", flux_words)
                self.assertIn(flux_model, flux_words)

                butler_settings.update(
                    self.state,
                    assist=butler_settings.AssistChoice(harness="agy", model=native_model, effort="medium"),
                )
                self.assertIsNone(assist.route(topics, assist.TRACK, now=NOW).first)
                native_words = rules_panel.assist_row(native_ctx, butler_settings.load(self.state))["words"]
                self.assertIn("现在用不了", native_words)


class RecentHealthContractTest(Case):
    """Structured health contract (``last_result``, ``current_gate``, ``attention``) on the single assist exit:
    aged hard errors retire from the red count as ``stale`` (never promoted to ``ok``), active breaks stay ``error``,
    single timeouts stay ``notice``, previous-setting rows drop '现在用不了', switching back restores current evaluation,
    one feature's success updates only itself, and reading health never spawns background probes."""

    RELAY = gateways.parse("super-relay", {"display": "SuperRelay", "prefix": "super-relay/",
                                           "base_url": "https://relay.invalid", "key_env": "SUPER_RELAY_KEY",
                                           "protocols": ["anthropic-messages"]}, "")
    FLUX = gateways.parse("flux", {"display": "Flux", "prefix": "flux/", "base_url": "https://flux.invalid",
                                   "key_env": "FLUX_KEY", "protocols": ["genai"]}, "")

    def _rows_by_feature(self, topics, now=NOW) -> dict:
        with mock.patch.object(gateways, "all_gateways", return_value=(self.RELAY, self.FLUX)), \
                mock.patch.dict(os.environ, {"SUPER_RELAY_KEY": "fake-key", "FLUX_KEY": "fake-key"}):
            return {row["feature"]: row for row in assist.recent(topics, state=self.state, now=now)}

    def test_aged_hard_error_active_break_switched_timeout_switch_back_and_single_feature_success(self):
        topics = self.topics()
        self.setting(butler_settings.AssistChoice(harness="claude", model="super-relay/kimi-k3.1-pro", effort="high"))

        # 1) Previous-setting row (switched away from Antigravity): marked non-current, attention=none, no "现在用不了".
        records.settle(self.state, feature="track", harness="agy", model="", code="unusable", now=NOW - 172800)
        # 2) Aged hard error on current lane (21 hours ago, break long expired): becomes stale, keeps original error in last_result.
        records.settle(self.state, feature="report_quip", harness="claude", model="super-relay/kimi-k3.1-pro",
                       gateway="super-relay", code="model_unavailable", ms=2770, now=NOW - 75600)
        # 3) Single timeout on current lane: attention=notice, never breaks the lane.
        records.settle(self.state, feature="reply_polish", harness="claude", model="super-relay/kimi-k3.1-pro",
                       gateway="super-relay", code="timeout", ms=60604, now=NOW - 120)
        # 4) Healthy feature on current lane.
        records.settle(self.state, feature="learn", harness="claude", model="super-relay/kimi-k3.1-pro",
                       gateway="super-relay", code="", ms=4200, now=NOW - 600)

        rows = self._rows_by_feature(topics, now=NOW)
        self.assertEqual(self.spawns.calls, [])  # Reading settings health never spawns background probes.

        # Previous-setting row
        self.assertFalse(rows["track"]["current"])
        self.assertEqual(rows["track"]["attention"], "none")
        self.assertEqual(rows["track"]["current_gate"]["kind"], "none")
        self.assertNotIn("现在用不了", rows["track"]["words"])
        self.assertNotIn("现在用不了", rows["track"]["last_result"]["words"])

        # Aged hard error -> stale (not error, not ok)
        self.assertTrue(rows["report_quip"]["current"])
        self.assertEqual(rows["report_quip"]["attention"], "stale")
        self.assertEqual(rows["report_quip"]["current_gate"]["kind"], "none")
        self.assertEqual(rows["report_quip"]["until"], 0)
        self.assertFalse(rows["report_quip"]["last_result"]["ok"])
        self.assertEqual(rows["report_quip"]["last_result"]["code"], "model_unavailable")
        self.assertEqual(rows["report_quip"]["last_result"]["words"], "所选模型在账号里用不了")

        # Single timeout -> notice
        self.assertEqual(rows["reply_polish"]["attention"], "notice")
        self.assertEqual(rows["reply_polish"]["current_gate"]["kind"], "none")
        self.assertEqual(rows["reply_polish"]["last_result"]["kind"], "passing")

        # Healthy feature -> none
        self.assertEqual(rows["learn"]["attention"], "none")
        self.assertTrue(rows["learn"]["last_result"]["ok"])

        # 5) Active break on current lane: hard error row is error+broken, while same-lane single timeout stays notice
        #    (never promoted into the red error count or rewritten to "出错：超时了").
        records.settle(self.state, feature="tidy", harness="claude", model="super-relay/kimi-k3.1-pro",
                       gateway="super-relay", code="authentication_error", ms=900, now=NOW - 60)
        rows = self._rows_by_feature(topics, now=NOW)
        self.assertEqual(rows["tidy"]["attention"], "error")
        self.assertEqual(rows["tidy"]["current_gate"]["kind"], "broken")
        self.assertEqual(rows["tidy"]["current_gate"]["until"], int(NOW - 60 + records.BREAK_SECONDS))
        self.assertEqual(rows["tidy"]["until"], int(NOW - 60 + records.BREAK_SECONDS))
        self.assertEqual(rows["reply_polish"]["attention"], "notice")
        self.assertEqual(rows["reply_polish"]["current_gate"]["kind"], "broken")

        # Half-second rounding boundary: a freshly failed hard error whose rounded ``at`` is up to 0.5s ahead of ``now``
        # must stay ``error``, not ``stale``.
        self.assertEqual(
            assist.attention_of(True, False, "bad_output", int(NOW) + 1, {"kind": "none"}, NOW + 0.6),
            "error",
        )

        # Past-tense wording for gate-only codes once stale or switched away (no "15 分钟内"/"今天"/"现在用不了").
        for gate_code, forbidden in (
            ("unusable", "现在用不了"),
            ("broken", "15 分钟内"),
            ("cooling", "6 小时内"),
            ("refusal_gate", "今天"),
        ):
            self.assertIn(gate_code, records.PAST_WORDS)
            self.assertNotIn(forbidden, records.PAST_WORDS[gate_code])
            records.settle(self.state, feature="report_quip", harness="claude", model="super-relay/kimi-k3.1-pro",
                           gateway="super-relay", code=gate_code, ms=0, now=NOW - 75600)
            past_rows = self._rows_by_feature(topics, now=NOW + records.BREAK_SECONDS + 60)
            self.assertEqual(past_rows["report_quip"]["attention"], "stale")
            self.assertEqual(past_rows["report_quip"]["words"], records.PAST_WORDS[gate_code])
            self.assertEqual(past_rows["report_quip"]["last_result"]["words"], records.PAST_WORDS[gate_code])
            self.assertNotIn(forbidden, past_rows["report_quip"]["words"])

        # Restore aged model_unavailable on report_quip and tidy's active break for step 6.
        records.settle(self.state, feature="report_quip", harness="claude", model="super-relay/kimi-k3.1-pro",
                       gateway="super-relay", code="model_unavailable", ms=2770, now=NOW - 75600)
        records.settle(self.state, feature="tidy", harness="claude", model="super-relay/kimi-k3.1-pro",
                       gateway="super-relay", code="authentication_error", ms=900, now=NOW - 60)

        # 6) Single feature success (learn succeeds on the same lane): clears lane break and marks learn ok,
        #    while tidy stays error within HARD_ERROR_SECONDS and report_quip stays stale (never promoted to ok).
        records.settle(self.state, feature="learn", harness="claude", model="super-relay/kimi-k3.1-pro",
                       gateway="super-relay", code="", ms=3500, now=NOW - 10)
        rows = self._rows_by_feature(topics, now=NOW)
        self.assertEqual(rows["learn"]["attention"], "none")
        self.assertTrue(rows["learn"]["last_result"]["ok"])
        self.assertEqual(rows["tidy"]["current_gate"]["kind"], "none")
        self.assertEqual(rows["tidy"]["attention"], "error")  # Still within 15-minute window, not promoted to ok.
        self.assertFalse(rows["tidy"]["last_result"]["ok"])
        self.assertEqual(rows["report_quip"]["attention"], "stale")  # Still stale, never promoted to ok.
        self.assertEqual(rows["reply_polish"]["attention"], "notice")  # Timeout stays notice, separate from error.

        # After 15-minute hard-error window passes with no new call, tidy retires from error -> stale.
        later = self._rows_by_feature(topics, now=NOW + records.HARD_ERROR_SECONDS + 10)
        self.assertEqual(later["tidy"]["attention"], "stale")
        self.assertFalse(later["tidy"]["last_result"]["ok"])

        # 7) Switch back to old Antigravity lane: track becomes current again; when Antigravity is usable now,
        #    the old unusable row is stale (not "现在用不了"), and when unavailable now it returns error.
        self.setting(butler_settings.AssistChoice(harness="agy", model=""))
        back_ok = self._rows_by_feature(topics, now=NOW)
        self.assertTrue(back_ok["track"]["current"])
        self.assertEqual(back_ok["track"]["attention"], "stale")
        self.assertNotIn("现在用不了", back_ok["track"]["words"])
        self.assertFalse(back_ok["tidy"]["current"])
        self.assertEqual(back_ok["tidy"]["attention"], "none")

        with mock.patch.object(availability, "evaluate",
                               return_value=availability.Verdict(False, "hard", "quota_exhausted")):
            back_bad = self._rows_by_feature(topics, now=NOW)
        self.assertTrue(back_bad["track"]["current"])
        self.assertEqual(back_bad["track"]["attention"], "error")
        self.assertEqual(back_bad["track"]["current_gate"]["kind"], "unavailable")
        self.assertEqual(back_bad["track"]["current_gate"]["code"], "quota_exhausted")
        self.assertEqual(self.spawns.calls, [])


def time_now():
    import time
    return time.time()


if __name__ == "__main__":
    unittest.main()
