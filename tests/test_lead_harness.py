"""A project's lead and its Harness (T700, T982): what a new lead runs on (app/project/lead_harness.py binding: the butler's call, else
the butler's: one setting for both), how a lead follows the butler's setting (``follow``), the 专项卡's 换配置 (app/launch/harness_switch.py with the project named: only models a lead
can run on, no workspace rows, a reply to the 专项卡), the card's input box after it (app/project/project_facts.py), and the web page's
side (data contract v36: the lead's ``config``, its ``switch``, a failed lead turn's 换个模型, the models' ``bridge_tools``)."""
from __future__ import annotations

import io
import functools
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support.fake_lark import FakeCardKit
from test_dispatch_cards import CHAT
from test_project_upgrade import UpCase

from covey.app import binding_switch, target_resolver
from covey.app.binding import PENDING_SWITCH
from covey.app.launch import harness_switch as hs
from covey.app.web import web_switch, web_turns
from covey.app.project import lead_harness, project_facts
from covey.app.web.web_ops import Ops
from covey.cards import switch_form
from covey.core import butler, butler_settings, model_config_scope, projects
from covey.core.harness import HarnessCapabilities
from covey.core.jobs import job_path, upsert_job_record
from covey.core.roster import CORE_HARNESSES
from covey.core.state import write_json
from covey.core.topics import load_topic, routed_topic, topic_file


def without_tools(module="covey.backends.dsh.bridge.DshBackend"):
    """The Harness ``module`` names as one that cannot take the Bridge's tools (every core Harness can since T700, so a
    test of one that cannot makes one)."""
    return mock.patch(module + ".capabilities", lambda self, ctx: HarnessCapabilities(rate_limit_retry=True))


def app(name, *, tools=True):
    backend = SimpleNamespace(capabilities=lambda ctx: HarnessCapabilities(bridge_tools=tools))
    return SimpleNamespace(backend=backend, harness=SimpleNamespace(backend=backend, context=SimpleNamespace(device=None)))


class BindingTest(unittest.TestCase):
    """Which Harness, model and budget a new lead takes, by rule alone."""

    def setUp(self):
        self.apps = {"claude": app("claude"), "codex": app("codex"), "dsh": app("dsh", tools=False)}
        self.root = {"harness_id": "claude", "model": "opus-x", "effort": "max"}

    def test_the_calls_choice_then_the_butlers(self):
        call = {"harness": "codex", "model": "gpt-x", "effort": "high"}
        self.assertEqual(lead_harness.binding(self.apps, self.root, call),
                         {"harness_id": "codex", "model": "gpt-x", "effort": "high", "source": "call"})
        self.assertEqual(lead_harness.binding(self.apps, self.root, {}),
                         {"harness_id": "claude", "model": "opus-x", "effort": "max", "source": "butler"})

    def test_a_harness_that_cannot_run_a_lead_here_gives_way(self):
        for name in ("dsh", "agy"):  # No Bridge tools; not enabled.
            with self.subTest(name=name):
                found = lead_harness.binding(self.apps, self.root, {"harness": name})
                self.assertEqual((found["harness_id"], found["source"]), ("claude", "butler"))
        # 敏感词脱敏 is retired (T947): a butler topic.json that still has the flag does not narrow the lead's Harness.
        found = lead_harness.binding(self.apps, {**self.root, "redaction": True}, {"harness": "codex"})
        self.assertEqual((found["harness_id"], found["source"]), ("codex", "call"))

    def test_why_a_harness_cannot_run_a_lead(self):
        self.assertEqual(lead_harness.refusal(self.apps, "codex"), "")
        self.assertEqual(lead_harness.refusal(self.apps, "dsh"), lead_harness.CANNOT_LEAD)
        self.assertIn("没有启用 agy", lead_harness.refusal(self.apps, "agy"))

    def test_the_menus_models_a_lead_can_run_on(self):
        menu = {"claude:a": {"bridge_tools": True}, "codex:b": {"bridge_tools": True}, "dsh:c": {}}
        self.assertEqual(list(lead_harness.lead_choices(menu)), ["claude:a", "codex:b"])
        self.assertFalse(lead_harness.can_lead(None))

    def test_the_calls_choice_is_read_stripped(self):
        self.assertEqual(lead_harness.wanted_of({"harness": " codex ", "model": "m"}),
                         {"harness": "codex", "model": "m", "effort": ""})
        self.assertEqual(lead_harness.wanted_of({"harness": "", "model": "m"}), {})
        self.assertEqual(lead_harness.wanted_of("codex"), {})

    def test_a_lead_given_its_own_keeps_it_and_an_older_mark_only_while_the_butlers_is_what_it_was(self):
        butler_now = {"harness": "claude", "model": "opus-x", "effort": "max"}
        self.assertTrue(model_config_scope.explicit({model_config_scope.OVERRIDE: {"at": 1, "by": "web"}}, butler_now))
        self.assertTrue(model_config_scope.explicit({"lead_own": dict(butler_now)}, butler_now))
        self.assertFalse(model_config_scope.explicit({"lead_own": {**butler_now, "effort": "low"}}, butler_now))
        self.assertFalse(model_config_scope.explicit({}, butler_now))


class SettingsFileTest(unittest.TestCase):
    def test_the_retired_lead_setting_is_not_read_and_a_write_keeps_it_for_an_older_release(self):
        with tempfile.TemporaryDirectory() as tmp:
            old = {"harness": "codex", "model": "gpt-x", "effort": "high"}
            write_json(Path(tmp) / butler_settings.FILE, {"lead": old, "model": "opus-x"})
            loaded = butler_settings.load(tmp)
            self.assertFalse(hasattr(loaded, "lead"))
            butler_settings.update(tmp, effort="max")
            saved = json.loads((Path(tmp) / butler_settings.FILE).read_text())
            self.assertEqual((saved["lead"], saved["model"], saved["effort"]), (old, "opus-x", "max"))


class StartTest(UpCase):
    """A project opened directly (topic_start with ``project``): its lead's Harness."""

    def lead_of(self, answer):
        self.assertTrue(answer["ok"], answer)
        project = projects.read_record(self.state, answer["data"]["project_id"])
        return project, load_topic(self.state, project["lead_topic_id"])

    def test_the_new_lead_runs_on_the_butlers_and_an_old_lead_setting_is_not_read(self):
        write_json(self.state / butler_settings.FILE, {"lead": {"harness": "codex", "model": "codex-model", "effort": "high"}})
        project, lead = self.lead_of(self.start("p1", project=True, title="迁移订单库", prompt="把订单库迁到新集群"))
        self.assertEqual((lead["harness_id"], lead["model"], lead["effort"]), ("claude", "claude-opus-x", "medium"))
        self.assertEqual((lead["workspace_name"], lead["binding_revision"]), ("project", 1))  # Where it reads: unchanged.
        self.assertNotIn("lead", project["origin"])
        self.assertNotIn(model_config_scope.OVERRIDE, lead)
        self.assertTrue(any("harness=claude from=butler" in line for line in self.logs), self.logs[-5:])

    def test_a_harness_the_call_names_is_the_leads_own_and_one_that_cannot_lead_opens_nothing(self):
        project, lead = self.lead_of(self.start("p1", project=True, title="迁移订单库", prompt="x", harness="codex"))
        self.assertEqual(lead["harness_id"], "codex")
        self.assertEqual(project["origin"]["lead"]["harness"], "codex")
        # Its own while the butler's setting stays as it is now (app/project/lead_harness.py follow).
        self.assertEqual(lead[model_config_scope.OVERRIDE]["by"], "call")
        with without_tools():
            refused = self.start("p2", project=True, title="另一个", prompt="x", harness="dsh")
        self.assertFalse(refused["ok"])
        self.assertIn(lead_harness.CANNOT_LEAD, refused["text"])
        self.assertEqual(len(projects.records(self.state)), 1)


class FollowTest(UpCase):
    """A lead that is there follows the butler's setting (T982: one setting for both)."""

    def setUp(self):
        super().setUp()
        butler_settings.update(self.state, harness="claude", model="claude-opus-x", effort="medium")
        answer = self.start("p1", project=True, title="迁移订单库", prompt="把订单库迁到新集群")
        self.assertTrue(answer["ok"], answer)
        self.pid = answer["data"]["project_id"]
        self.lead = projects.read_record(self.state, self.pid)["lead_topic_id"]
        idle = mock.patch.object(self.app.topics.runtime.jobs, "in_topic", return_value=False)
        idle.start()
        self.addCleanup(idle.stop)

    def follow(self):
        return lead_harness.follow(self.app.topics, self.state, projects.read_record(self.state, self.pid))

    def topic(self):
        return load_topic(self.state, self.lead)

    def test_the_same_setting_changes_nothing(self):
        before = self.topic()
        self.assertEqual(self.follow(), "")
        self.assertEqual(self.topic(), before)

    def test_a_look_that_changes_nothing_opens_topic_json_only_when_it_was_replaced(self):
        path = topic_file(self.state, self.lead)
        self.assertEqual(self.follow(), "")
        opened = []
        real = io.open

        def counting(file, *args, **kwargs):
            if isinstance(file, (str, os.PathLike)) and os.fspath(file) == str(path):
                opened.append(file)
            return real(file, *args, **kwargs)
        with mock.patch("io.open", counting), mock.patch("builtins.open", counting):
            for _ in range(3):
                self.assertEqual(self.follow(), "")
        self.assertEqual(opened, [])  # Was two opens a look: the read for a write and the pending switch's.
        # Another process writes a switch the owner asked for: the next look sees it and leaves the lead's model alone.
        data = json.loads(path.read_text(encoding="utf-8"))
        data[PENDING_SWITCH] = {"harness_id": "codex", "model": "codex-model", "effort": "high", "at": time.time()}
        spare = path.parent / ".topic.json.elsewhere"
        spare.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(spare, path)
        butler_settings.update(self.state, model="claude-model", effort="high")
        self.assertEqual(self.follow(), "wait")
        self.assertEqual(self.topic()["model"], "claude-opus-x")

    def test_a_new_model_or_budget_is_written_for_the_next_turn_on_the_same_session(self):
        butler_settings.update(self.state, model="claude-model", effort="high")
        self.assertEqual(self.follow(), "model")
        topic = self.topic()
        self.assertEqual((topic["harness_id"], topic["model"], topic["effort"], topic["binding_revision"]),
                         ("claude", "claude-model", "high", 1))
        self.assertEqual(self.follow(), "")

    def test_a_new_harness_rebinds_the_lead_as_a_switch_does_once_it_is_idle(self):
        butler_settings.update(self.state, harness="codex", model="codex-model", effort="high")
        upsert_job_record(self.state, "lead-busy", topic_id=self.lead, chat_id=CHAT, job_id=9, status="running",
                          harness_id="claude")
        self.assertEqual(self.follow(), "wait")
        self.assertEqual(self.topic()["harness_id"], "claude")
        upsert_job_record(self.state, "lead-busy", status="done")
        self.assertEqual(self.follow(), "harness", self.logs[-3:])
        topic = self.topic()
        self.assertEqual((topic["harness_id"], topic["model"], topic["effort"], topic["binding_revision"]),
                         ("codex", "codex-model", "high", 2))
        self.assertEqual([each["to"]["harness_id"] for each in topic["switches"]], ["codex"])
        self.assertNotIn(model_config_scope.OVERRIDE, topic)  # It follows on.
        self.assertTrue(projects.is_lead_topic(self.state, self.lead, CHAT))

    def test_a_question_the_owner_has_not_answered_holds_a_new_harness(self):
        folder = self.state / "questions"
        folder.mkdir(parents=True, exist_ok=True)
        write_json(folder / "q1.json", {"topic_id": self.lead, "chat_id": CHAT, "status": "pending"})
        butler_settings.update(self.state, harness="codex", model="codex-model", effort="high")
        self.assertEqual(self.follow(), "wait")
        self.assertEqual(self.topic()["harness_id"], "claude")

    def test_a_lead_switched_by_hand_keeps_its_own_until_the_setting_changes(self):
        from covey.app.binding import switch_topic
        found = lead_harness.target(self.app.topics, self.state, self.lead, CHAT)
        self.assertIsNotNone(found)
        _, context, topic, _ = found
        form = {"harness_id": topic["harness_id"], "binding_revision": topic["binding_revision"], "job_id": None}
        switch_topic(self.app.topics, context, CHAT, form, "codex", "codex-model", "high")
        self.assertEqual(self.topic()[model_config_scope.OVERRIDE]["by"], "switch")
        self.assertEqual(self.follow(), "")
        self.assertEqual(self.topic()["harness_id"], "codex")
        # A change of the butler's setting never writes over it (the project layer over the global one).
        butler_settings.update(self.state, harness="agy", model="agy-model", effort="")
        self.assertEqual(self.follow(), "")
        self.assertEqual(self.topic()["harness_id"], "codex")
        # 恢复跟随 drops its own: the next look brings it to the setting.
        lead_harness.rewrite(topic_file(self.state, self.lead), model_config_scope.clear)
        self.assertEqual(self.follow(), "harness")
        topic = self.topic()
        self.assertEqual((topic["harness_id"], topic["model"]), ("agy", "agy-model"))
        self.assertNotIn(model_config_scope.OVERRIDE, topic)

    def test_an_older_mark_is_kept_as_its_own_while_the_setting_is_what_it_was_and_dropped_once_it_moved(self):
        primary = {"harness": "claude", "model": "claude-opus-x", "effort": "medium"}
        lead_harness.rewrite(topic_file(self.state, self.lead),
                             lambda data: data.update(model="claude-own", lead_own=dict(primary)) or True)
        self.assertEqual(self.follow(), "")
        topic = self.topic()
        self.assertNotIn("lead_own", topic)
        self.assertEqual((topic["model"], topic[model_config_scope.OVERRIDE]["by"]), ("claude-own", "legacy"))
        lead_harness.rewrite(topic_file(self.state, self.lead),
                             lambda data: (data.pop(model_config_scope.OVERRIDE), data.update(lead_own={**primary, "effort": "low"})) and True)
        self.assertEqual(self.follow(), "model")
        topic = self.topic()
        self.assertNotIn("lead_own", topic)
        self.assertEqual(topic["model"], "claude-opus-x")

    def test_an_older_mark_stays_while_the_setting_it_is_judged_against_cannot_be_read(self):
        """旧版本的单设标记要跟管家设置比对：管家正用着备用、自己的设置读不到时，不拿备用去比，标记原样留着，也不跟去备用。"""
        lead_harness.rewrite(topic_file(self.state, self.lead), lambda data: data.update(
            model="claude-own", lead_own={"harness": "claude", "model": "claude-old", "effort": "low"}) or True)
        backup = {"harness": "claude", "model": "claude-backup", "effort": "low", "backup": True}
        with mock.patch.object(lead_harness.butler_harness, "configured", return_value={}), \
                mock.patch.object(lead_harness.butler_harness, "effective", return_value=backup):
            self.assertEqual(self.follow(), "")
        topic = self.topic()
        self.assertEqual((topic["model"], topic["lead_own"]["model"]), ("claude-own", "claude-old"))
        self.assertNotIn(model_config_scope.OVERRIDE, topic)

    def test_a_lead_taken_onto_the_butlers_backup_is_marked_on_it_by_every_way_it_gets_there(self):
        """管家正用着备用调度模型：负责人同 Harness 跟过去、本来就在备用模型上、换 Harness 跟过去，都记下 failover_active
        （网页的备用提示条、管家切回原模型时一起切回都看它）；管家回到自己的模型，负责人跟回来，标记也去掉。"""
        backup = {"harness": "claude", "model": "claude-backup", "effort": "low", "backup": True}
        with mock.patch.object(lead_harness.butler_harness, "effective", return_value=backup):
            self.assertEqual(self.follow(), "model")
            self.assertIs(self.topic().get("failover_active"), True)
            lead_harness.rewrite(topic_file(self.state, self.lead), lambda data: data.pop("failover_active") and True)
            self.assertEqual(self.follow(), "")  # On it already, with no mark (an older release moved it): marked now.
            self.assertIs(self.topic().get("failover_active"), True)
        self.assertEqual(self.follow(), "model")
        self.assertNotIn("failover_active", self.topic())
        across = {"harness": "codex", "model": "codex-model", "effort": "high", "backup": True}
        with mock.patch.object(lead_harness.butler_harness, "effective", return_value=across):
            self.assertEqual(self.follow(), "harness", self.logs[-3:])
        topic = self.topic()
        self.assertEqual((topic["harness_id"], topic.get("failover_active")), ("codex", True))

    def test_dropping_an_older_mark_keeps_a_choice_the_owner_made_meanwhile(self):
        """旧标记过期要清掉时在锁里再读一次：这期间用户刚在网页上给负责人单设的配置留着，不被清掉，也不被管家设置盖掉。"""
        path = topic_file(self.state, self.lead)
        lead_harness.rewrite(path, lambda data: data.update(
            model="claude-own", lead_own={"harness": "claude", "model": "claude-old", "effort": "low"}) or True)
        real, owner = lead_harness.rewrite, []

        def owner_first(where, change):
            if not owner:  # The owner's 换配置 lands once, between the look's read and its first write.
                owner.append(real(where, lambda data: model_config_scope.mark(data, by="web") or data.update(model="claude-new") or True))
            return real(where, change)
        with mock.patch.object(lead_harness, "rewrite", side_effect=owner_first):
            self.assertEqual(self.follow(), "")
        topic = self.topic()
        self.assertEqual((topic["model"], topic[model_config_scope.OVERRIDE]["by"]), ("claude-new", "web"))
        self.assertNotIn("lead_own", topic)

    def test_the_loop_brings_active_and_paused_leads_along(self):
        from covey.app.project import project_loop
        butler_settings.update(self.state, model="claude-model")
        projects.update(self.state, self.pid, lambda data: data.update(state=projects.PAUSED))
        loop = project_loop.ProjectLoop(self.app.runtime, self.env)
        with mock.patch.object(project_loop.ProjectLoop, "look") as look:
            loop.tick(now=1_900_000_000.0)
        self.assertEqual(self.topic()["model"], "claude-model")
        look.assert_not_called()  # A paused project is not looked at; its lead follows all the same.

    def test_claude_lead_omitted_model_resolves_explicit_default_on_binding_and_follow(self):
        # 1. Calling lead_harness.binding with harness="claude" and omitted model/effort resolves explicitly.
        chosen = lead_harness.binding(self.app.topics.apps, {"harness_id": "claude", "model": "", "effort": ""},
                                      {"harness": "claude"}, state_dir=self.state)
        self.assertEqual((chosen["harness_id"], chosen["model"], chosen["effort"]), ("claude", "claude-model", "xhigh"))
        # 2. Inheriting from a legacy empty butler topic.json resolves explicitly instead of writing ("", "").
        inherited = lead_harness.binding(self.app.topics.apps, {"harness_id": "claude", "model": "", "effort": ""},
                                         None, state_dir=self.state)
        self.assertEqual((inherited["harness_id"], inherited["model"], inherited["effort"]),
                         ("claude", "claude-model", "xhigh"))
        # 3. follow() upgrades a legacy lead with empty model/effort to Claude's resolved default.
        butler_settings.update(self.state, harness="", model="", effort="")
        lead_harness.rewrite(topic_file(self.state, self.lead), lambda d: d.update(model="", effort="") or True)
        self.assertEqual(self.follow(), "model")
        self.assertEqual((self.topic()["model"], self.topic()["effort"]), ("claude-model", "xhigh"))


class CardSwitchTest(UpCase):
    """换配置 on the 专项卡: the lead's Harness, model and budget."""

    def setUp(self):
        super().setUp()
        answer = self.start("p1", project=True, title="迁移订单库", prompt="把订单库迁到新集群")
        self.assertTrue(answer["ok"], answer)
        self.pid = answer["data"]["project_id"]
        self.project = projects.read_record(self.state, self.pid)
        self.lead = self.project["lead_topic_id"]
        self.card = projects.card_message(self.project)
        self.switch = self.app.harness_switch
        self.owner = self.app.runtime.owner_open_id
        self.sent.reset_mock()

    def topic(self):
        return load_topic(self.state, self.lead)

    def open(self, operator=None, click="click-open", **raw):
        value = {"kind": hs.OPEN, "topic_id": self.lead, "project_id": self.pid, **raw}
        event = {"chat_id": CHAT, "event_id": click, "message_id": self.card,
                 "operator_id": self.owner if operator is None else operator}
        with FakeCardKit({"data": {"card_id": "card_sw"}}, sent=("om_switch", False)):
            self.switch.open(self.ctx, event, value)
        forms = sorted((self.state / "switch-forms").glob("*.json"), key=lambda p: p.stat().st_mtime)
        return (json.loads(forms[-1].read_text()), forms[-1]) if forms else (None, None)

    def click(self, form, kind, option=None, tag=""):
        event = {"chat_id": CHAT, "event_id": "ev-" + kind + str(option) + tag, "message_id": form["message_id"],
                 "action_value": {"kind": kind, "token": form["token"]}, "option": option}
        with mock.patch.object(self.switch, "submit", side_effect=lambda busy, handler, *args: handler(*args) or True), \
                FakeCardKit({"data": {}}):
            self.switch.dispatch(self.ctx, event)

    def test_the_card_lists_only_models_a_lead_can_run_on_and_no_workspace(self):
        with without_tools():  # DeepSeek Harness as one without the Bridge's tools.
            form, _ = self.open()
        # The core's (an enabled extension's Harness that takes the Bridge's tools is listed too).
        self.assertEqual({key for key in form["models"] if key.partition(":")[0] in CORE_HARNESSES},
                         {"claude:claude-model", "codex:codex-model", "agy:agy-model"})
        self.assertNotIn("dsh:dsh-model", form["models"])
        self.assertEqual(form["lead"], {"project_id": self.pid, "name": "迁移订单库"})
        self.assertEqual(form["current"]["workspace"], "project")
        card = json.dumps(switch_form.build_switch_card(form), ensure_ascii=False)
        self.assertIn("专项「迁移订单库」的负责人", card)
        self.assertIn(switch_form.LEAD_GIST, card)
        labels = [setting.label for setting in switch_form.switch_settings(form)]
        self.assertNotIn("工作区", labels)
        self.assertNotIn("运行方式", labels)
        # A reply to the 专项卡 at the chat's top level, and a quote of it is the lead's.
        (profile, chat, built, key), kwargs = self.sent.call_args
        self.assertEqual((chat, kwargs.get("reply_to_message_id")), (CHAT, self.card))
        self.assertEqual(routed_topic(self.state, CHAT, form["message_id"]), self.lead)

    def test_confirm_rebinds_the_lead_and_the_project_card_shows_it(self):
        form, path = self.open()
        self.click(form, hs.MODEL, "codex:codex-model")
        self.click(json.loads(path.read_text()), hs.CONFIRM)
        done = json.loads(path.read_text())
        self.assertEqual(done["status"], "done", done.get("notice"))
        topic = self.topic()
        self.assertEqual((topic["harness_id"], topic["model"], topic["binding_revision"]), ("codex", "codex-model", 2))
        self.assertEqual((topic["project"]["role"], topic["workspace_name"]), ("lead", "project"))
        self.assertEqual([s["to"]["harness_id"] for s in topic["switches"]], ["codex"])
        self.assertTrue(projects.is_lead_topic(self.state, self.lead, CHAT))
        # Its own while the butler's setting stays as it is (app/project/lead_harness.py follow).
        self.assertIn(model_config_scope.OVERRIDE, topic)
        words = hs.done_text(done, done["models"]["codex:codex-model"], topic["effort"], "", None,
                             (done["switched"]["from"], done["switched"]["to"]))
        self.assertIn("专项「迁移订单库」的负责人", words)
        self.assertIn(hs.LEAD_NEXT, words)
        self.assertNotIn("工作区", words)
        # The lead's next wake-up goes to its new Harness (app/project/project_loop.py lead_app reads its topic.json).
        from covey.app.project import project_loop
        self.assertIs(project_loop.lead_app(self.env, self.state, topic), self.app.apps["codex"])
        # The 专项卡's input box: the new binding, though the lead's newest job ran on the old one.
        upsert_job_record(self.state, "lead-old", topic_id=self.lead, chat_id=CHAT, job_id=7, status="done",
                          harness_id="claude", model="claude-opus-x", effort="medium", binding_revision=1)
        facts = project_facts.facts(self.state, projects.read_record(self.state, self.pid), 1_900_000_000.0,
                                    titles={"codex": "Codex", "claude": "Claude Code"})
        self.assertEqual(facts.inputs[:2], ("Codex", "codex-model"))
        upsert_job_record(self.state, "lead-new", topic_id=self.lead, chat_id=CHAT, job_id=8, status="done",
                          harness_id="codex", model="codex-model", effort="high", binding_revision=2)
        facts = project_facts.facts(self.state, projects.read_record(self.state, self.pid), 1_900_000_000.0,
                                    titles={"codex": "Codex", "claude": "Claude Code"})
        self.assertEqual(facts.inputs, ("Codex", "codex-model", "思考 high"))

    def test_only_the_owner_opens_a_leads_card(self):
        """A busy lead's card is switched, not waited for: test_a_card_drawn_while_idle_and_confirmed_while_busy_waits_for_the_turn."""
        form, _ = self.open()
        self.click(form, hs.MODEL, "agy:agy-model")
        self.sent.reset_mock()
        self.assertEqual(self.open(operator="ou_someone_else", click="click-other")[0]["token"], form["token"])  # No new form.
        self.assertFalse(self.sent.called)

    def test_cancel_and_a_lead_switched_elsewhere_meanwhile_are_worded_for_the_lead(self):
        form, path = self.open()
        self.click(form, hs.MODEL, "codex:codex-model")
        topic = self.topic()  # Switched elsewhere (the web page) since the card was drawn.
        write_json(topic_file(self.state, self.lead), {**topic, "binding_revision": 5}, ensure_ascii=False, indent=2)
        self.click(json.loads(path.read_text()), hs.CONFIRM)
        refused = json.loads(path.read_text())
        self.assertIn("请在专项卡上重新点「换配置」", refused["notice"])
        self.assertNotIn("任务卡", refused["notice"])
        with mock.patch.object(hs, "notice_card", wraps=hs.notice_card) as drawn:
            self.click(refused, hs.CANCEL)
        self.assertEqual(json.loads(path.read_text())["status"], "cancelled")
        self.assertTrue(drawn.call_args.args[0].startswith("已取消换配置，负责人继续使用 "), drawn.call_args.args[0])

    def test_a_card_that_names_another_project_or_topic_opens_nothing(self):
        for raw in ({"project_id": "f" * 12}, {"topic_id": "e" * 32}):
            with self.subTest(raw=raw):
                self.assertEqual(self.open(click="click-" + json.dumps(raw), **raw), (None, None))
        with mock.patch.dict(os.environ, {projects.ENV: "0"}):
            self.assertEqual(self.open(click="click-off"), (None, None))

    def test_the_web_pages_switch_changes_the_lead_and_keeps_its_workspace(self):
        from covey.app.web import web_launch
        ops = Ops(self.env)
        models = {model["key"]: model for model in
                  web_launch.catalog(self.env, self.app.apps["claude"].harness.context, CHAT)["models"]}
        config = {**web_switch.topic_config(self.topic()), "model": "claude:claude-model",
                  "effort": models["claude:claude-model"]["start_budget"]}
        replies = []
        for each in self.app.topics.apps.values():
            each.messenger.reply = mock.Mock(side_effect=lambda *a, **k: replies.append((a[0], a[2])))

        def run(op_id, **payload):
            with mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT), \
                    mock.patch.object(self.app.topics.runtime.jobs, "in_topic", return_value=False):
                return ops.run({"kind": "switch", "op_id": op_id, "topic_key": self.lead, "payload": payload})
        moved = {**config, "workspace": "docs"}
        self.assertEqual(run("op-w1", **moved), ("failed", web_switch.LEAD_PLACE))
        # A lead's repositories are the project's, read only (T870): a payload that changes them is refused.
        self.assertEqual(run("op-w0", **{**config, "repos": [{"name": "covey", "mode": "write"}]}), ("failed", web_switch.LEAD_REPOS))
        with without_tools():
            self.assertEqual(run("op-w2", **{**config, "model": "dsh:dsh-model", "effort": models["dsh:dsh-model"]["start_budget"]}),
                             ("failed", lead_harness.CANNOT_LEAD))
        state, words = run("op-w3", **{**config, "model": "codex:codex-model",
                                       "effort": models["codex:codex-model"]["start_budget"]})
        self.assertEqual(state, "done", words)
        self.assertTrue(words.endswith("负责人下一轮起由新会话接着做"), words)
        self.assertEqual((self.topic()["harness_id"], self.topic()["workspace_name"]), ("codex", "project"))
        (target, text), = replies
        self.assertEqual(target.reply_to_message_id, self.card)  # Said in Feishu as a reply to the 专项卡.
        self.assertIn("专项「迁移订单库」的负责人", text)
        # The butler page's switch writes main-thread.json (shared with Settings) and syncs the butler topic.json.
        butler_id = butler.butler_topic_id(CHAT)
        write_json(topic_file(self.state, butler_id), {
            "topic_id": butler_id, "chat_id": CHAT, "main_thread": True,
            "harness_id": "claude", "model": "claude-model", "effort": "high",
            "binding_revision": 1, "workspace_name": "project", "workdir": self.topic()["workdir"],
        }, ensure_ascii=False, indent=2)
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT), \
                mock.patch.object(self.app.topics.runtime.jobs, "in_topic", return_value=False):
            b_state, b_words = ops.run({"kind": "switch", "op_id": "op-w4", "topic_key": butler_id,
                                        "payload": {"model": "codex:codex-model",
                                                    "effort": models["codex:codex-model"]["start_budget"],
                                                    "work_mode": ""}})
        self.assertEqual(b_state, "done", b_words)
        self.assertIn("已同步到设置页", b_words)
        saved_settings = butler_settings.load(self.state)
        self.assertEqual((saved_settings.harness, saved_settings.model), ("codex", "codex-model"))
        butler_topic = json.loads(topic_file(self.state, butler_id).read_text())
        self.assertEqual((butler_topic["harness_id"], butler_topic["model"], butler_topic["binding_revision"]),
                         ("codex", "codex-model", 2))

    def test_butler_page_switch_and_settings_stay_in_lockstep(self):
        """管家页换配置与设置页共用 main-thread.json：互相写入、即时同步空闲 topic.json、运行中不打断当前轮，且自动清掉激活的备用故障切换。"""
        from covey.app import butler_harness
        from covey.app.web import web_launch, web_settings
        from covey.cards import settings_rows
        from covey.core import scheduler_failover as core_failover

        ops = Ops(self.env)
        butler_id = butler.butler_topic_id(CHAT)
        write_json(topic_file(self.state, butler_id), {
            "topic_id": butler_id, "chat_id": CHAT, "main_thread": True,
            "harness_id": "claude", "model": "claude-model", "effort": "high",
            "binding_revision": 1, "workspace_name": "project", "workdir": self.topic()["workdir"],
        }, ensure_ascii=False, indent=2)
        butler_settings.save(self.state, butler_settings.Settings(harness="", model_harness="claude", model="claude-model", effort="high"))
        models = {m["key"]: m for m in web_launch.catalog(self.env, self.app.apps["claude"].harness.context, CHAT)["models"]}

        # 1. 不支持内置工具的模型被拒绝
        with without_tools(), mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT):
            bad_state, bad_words = ops.run({"kind": "switch", "op_id": "op-b-bad", "topic_key": butler_id,
                                            "payload": {"model": "dsh:dsh-model", "effort": models["dsh:dsh-model"]["start_budget"]}})
        self.assertEqual((bad_state, bad_words), ("failed", web_switch.BUTLER_CANNOT))

        # 2. 管家运行中跨引擎切换：main-thread.json 立刻更新，butler_config 立即与设置页对齐，当前运行中的 topic.json 不被抢改
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT), \
                mock.patch.object(self.app.topics.runtime.jobs, "in_topic", return_value=True):
            state, words = ops.run({"kind": "switch", "op_id": "op-b-busy", "topic_key": butler_id,
                                    "payload": {"model": "codex:codex-model",
                                                "effort": models["codex:codex-model"]["start_budget"]}})
        self.assertEqual(state, "done", words)
        self.assertIn("当前轮结束后", words)
        self.assertEqual(butler_settings.load(self.state).harness, "codex")
        self.assertEqual(json.loads(topic_file(self.state, butler_id).read_text())["harness_id"], "claude")
        cfg_now = web_switch.butler_config(self.state, self.app.topics.apps,
                                           json.loads(topic_file(self.state, butler_id).read_text()),
                                           {k: v for k, v in models.items()})
        self.assertEqual(cfg_now["model"], "codex:codex-model")

        # 3. 设置页改回 Claude Code：空闲时同步改写 main-thread.json 和 butler topic.json
        ws = web_settings.WebSettings(self.app.butler_env)
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT), \
                mock.patch.object(self.app.topics.runtime.jobs, "in_topic", return_value=False):
            receipt = ws.change({"what": "row", "kind": settings_rows.HARNESS, "option": "claude"}, owner=True)
        self.assertIn("已保存", receipt)
        self.assertEqual(butler_harness.configured(self.state, self.app.topics.apps)["harness"], "claude")
        self.assertEqual(json.loads(topic_file(self.state, butler_id).read_text())["harness_id"], "claude")

        # 4. 调度故障切换真正激活时（配置了匹配的主备模型），在管家页点选主模型可清除故障切换并切回
        primary = butler_harness.configured(self.state, self.app.topics.apps)
        backup = {"harness": "codex", "model": "codex-model", "effort": models["codex:codex-model"]["start_budget"]}
        butler_settings.revise(self.state, lambda _s: {
            "fallback": butler_settings.FallbackChoice(harness="codex", model="codex-model", effort=backup["effort"]),
        })
        core_failover.activate(self.state, primary=primary, backup=backup, reason_code="rate_limited")
        self.assertTrue(core_failover.active(self.state, primary, backup=backup))
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT), \
                mock.patch.object(self.app.topics.runtime.jobs, "in_topic", return_value=False):
            f_state, f_words = ops.run({"kind": "switch", "op_id": "op-b-failover", "topic_key": butler_id,
                                        "payload": {"model": f"claude:{primary['model']}",
                                                    "effort": primary["effort"] or models[f"claude:{primary['model']}"]["start_budget"]}})
        self.assertEqual(f_state, "done", f_words)
        self.assertFalse(core_failover.read(self.state).get("active"))

        # 5. 过期/不匹配当前主备的故障切换文件不会放行无变化提交
        core_failover.activate(self.state, primary={"harness": "agy", "model": "agy-model", "effort": "high"},
                               backup=backup, reason_code="rate_limited")
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT), \
                mock.patch.object(self.app.topics.runtime.jobs, "in_topic", return_value=False):
            same_state, same_words = ops.run({"kind": "switch", "op_id": "op-b-stale-fo", "topic_key": butler_id,
                                              "payload": {"model": f"claude:{primary['model']}",
                                                          "effort": primary["effort"] or models[f"claude:{primary['model']}"]["start_budget"]}})
        self.assertEqual((same_state, same_words), ("failed", "配置没有变化"))

        # 6. 并行分叉轨在跑时，跨引擎切管家回执准确提示“当前轮结束后”
        from covey.core import butler_tracks
        track1 = butler_tracks.track_topic_id(CHAT, 1)
        with mock.patch.dict("os.environ", {"COVEY_BUTLER_TRACKS": "1"}), \
                mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT), \
                mock.patch.object(self.app.topics.runtime.jobs, "in_topic", side_effect=lambda tid: tid == track1):
            t_state, t_words = ops.run({"kind": "switch", "op_id": "op-b-track-busy", "topic_key": butler_id,
                                        "payload": {"model": "codex:codex-model",
                                                    "effort": models["codex:codex-model"]["start_budget"]}})
        self.assertEqual(t_state, "done", t_words)
        self.assertIn("当前轮结束后", t_words)

    def test_butler_config_edge_cases_presets_empty_defaults_and_same_harness_failover(self):
        """回归独立审查发现的 4 类边界：presets 显式 effort 不被反覆盖、空 model/effort 与无档位模型对齐、同引擎故障切换运行中保 failover_active。"""
        from covey.app import butler_harness

        butler_id = butler.butler_topic_id(CHAT)
        # 1. presets 模型显式保存 effort="max" 时，topic_config / butler_config 保留 "max" 不被 preset_choice 覆盖成 "high"
        preset_menu = {
            "claude:default": {"harness": "claude", "model": "default", "levels": ("low", "high", "max"), "recommended": "high"},
            "claude:opus-x": {"harness": "claude", "model": "opus-x", "levels": ("low", "high", "max"), "recommended": "high",
                              "presets": {"high": "opus-x", "max": "opus-max"}},
            "codex:plain": {"harness": "codex", "model": "plain", "levels": ()},
        }
        butler_settings.save(self.state, butler_settings.Settings(harness="", model_harness="claude", model="opus-x", effort="max"))
        cfg_preset = web_switch.butler_config(self.state, self.app.topics.apps, {}, preset_menu)
        self.assertEqual((cfg_preset["model"], cfg_preset["effort"]), ("claude:opus-x", "max"))
        # 普通话题存 preset 展开后的 model id 且 effort 为空时，仍照旧反推出 preset 对应档位
        self.assertEqual(web_switch.topic_config({"harness_id": "claude", "model": "opus-max"}, preset_menu)["effort"], "max")

        # 2. 空 model（default_entry 指向 NATIVE）回退到 explicit 首项；空 effort 补成模型默认档位
        butler_settings.save(self.state, butler_settings.Settings(harness="codex", model="", effort=""))
        cfg_empty = web_switch.butler_config(self.state, self.app.topics.apps, {}, preset_menu)
        self.assertEqual((cfg_empty["model"], cfg_empty["effort"]), ("codex:plain", "default"))

        # 3. 同引擎故障切换恢复：运行中必须保留 topic.json 的 failover_active 与旧模型，空闲时同步清会话指针
        tpath = topic_file(self.state, butler_id)
        write_json(tpath, {
            "topic_id": butler_id, "chat_id": CHAT, "main_thread": True,
            "harness_id": "claude", "model": "sonnet-backup", "effort": "high",
            "failover_active": True, "binding_revision": 1, "workspace_name": "project",
            "workdir": self.topic()["workdir"],
        }, ensure_ascii=False, indent=2)
        butler_settings.save(self.state, butler_settings.Settings(harness="", model_harness="claude", model="claude-model", effort="high"))
        claude_app = self.app.topics.apps["claude"]
        session_file = tpath.parent / claude_app.spec.session_filename
        session_file.write_text("11111111-1111-4111-8111-111111111111\n", encoding="utf-8")

        with mock.patch.object(self.app.topics.runtime.jobs, "in_topic", return_value=True):
            butler_harness.sync_topic_binding(self.state, self.app.topics.apps, CHAT, runtime=self.app.topics.runtime)
        during_busy = json.loads(tpath.read_text())
        self.assertTrue(during_busy.get("failover_active"), "同引擎故障切换恢复遇到运行中时不得提前抹掉 failover_active")
        self.assertEqual(during_busy["model"], "sonnet-backup")
        self.assertTrue(session_file.read_text(encoding="utf-8").strip())

        with mock.patch.object(self.app.topics.runtime.jobs, "in_topic", return_value=False):
            butler_harness.sync_topic_binding(self.state, self.app.topics.apps, CHAT, runtime=self.app.topics.runtime)
        after_idle = json.loads(tpath.read_text())
        self.assertNotIn("failover_active", after_idle)
        self.assertEqual(after_idle["model"], "claude-model")
        self.assertFalse(session_file.exists(), "空闲恢复时应清掉备用模型的旧会话指针")

    def test_the_butler_waiting_for_an_answer_keeps_its_harness_until_answered(self):
        """No task runs the butler while it waits for the owner's answer, so a Harness picked in the settings rebound it at once: the
        answer then went on on the new Harness with the old model (its question stuck in uncertain). It waits as a running turn
        does: the same Harness's model moves, another Harness's comes once the question is answered."""
        from covey.app import butler_harness

        butler_id = butler.butler_topic_id(CHAT)
        tpath = topic_file(self.state, butler_id)
        write_json(tpath, {"topic_id": butler_id, "chat_id": CHAT, "main_thread": True, "harness_id": "claude", "model": "claude-model",
                           "effort": "high", "binding_revision": 1, "workspace_name": "project", "workdir": self.topic()["workdir"]},
                   ensure_ascii=False, indent=2)
        butler_settings.save(self.state, butler_settings.Settings(harness="codex", model="codex-model", effort="high"))
        sync = functools.partial(butler_harness.sync_topic_binding, self.state, self.app.topics.apps, CHAT, runtime=self.app.topics.runtime)
        for waits in ({"job": "waiting_user"}, {"question": "pending"}):
            with self.subTest(**waits):
                if "job" in waits:
                    upsert_job_record(self.state, "butler-wait", topic_id=butler_id, chat_id=CHAT, job_id=31, status="waiting_user")
                else:
                    upsert_job_record(self.state, "butler-wait", topic_id=butler_id, chat_id=CHAT, job_id=31, status="continued")
                    write_json(self.state / "questions" / "tok-butler-wait1.json", {
                        "token": "tok-butler-wait1", "chat_id": CHAT, "topic_id": butler_id, "status": "pending", "created_at": time.time(),
                        "job_id": 31, "questions": [{"id": "q1", "question": "先做哪个？"}]})
                with mock.patch.object(self.app.topics.runtime.jobs, "in_topic", return_value=False):
                    self.assertFalse(sync())
                self.assertEqual(json.loads(tpath.read_text())["harness_id"], "claude")
        write_json(self.state / "questions" / "tok-butler-wait1.json", {
            "token": "tok-butler-wait1", "chat_id": CHAT, "topic_id": butler_id, "status": "answered", "created_at": time.time(),
            "job_id": 31, "questions": [{"id": "q1", "question": "先做哪个？"}]})
        with mock.patch.object(self.app.topics.runtime.jobs, "in_topic", return_value=False):
            self.assertTrue(sync())
        self.assertEqual(json.loads(tpath.read_text())["harness_id"], "codex")

    def test_opening_a_parallel_track_while_main_thread_waits_for_answer_keeps_main_harness(self):
        """Opening a parallel track calls ``Butler.keep_track_topic`` -> ``keep_topic`` -> ``write_topic``: while slot 0 waits
        for the owner's answer (``waiting_user`` or an open question), its ``harness_id``, ``binding_revision`` and session
        pointer must remain untouched so answering the card never fails with binding mismatch."""
        from covey.core import butler_tracks

        butler_id = butler.butler_topic_id(CHAT)
        tpath = topic_file(self.state, butler_id)
        codex_app = self.app.topics.apps["codex"]
        ctx = self.app.topics.apps["claude"].harness.context
        write_json(tpath, {"topic_id": butler_id, "chat_id": CHAT, "main_thread": True, "harness_id": "claude", "model": "claude-model",
                           "effort": "high", "binding_revision": 1, "workspace_name": "project", "workdir": self.topic()["workdir"]},
                   ensure_ascii=False, indent=2)
        codex_session = tpath.parent / codex_app.spec.session_filename
        codex_session.write_text("22222222-2222-4222-8222-222222222222\n", encoding="utf-8")
        butler_settings.save(self.state, butler_settings.Settings(harness="codex", model="codex-model", effort="high"))
        upsert_job_record(self.state, "butler-wait-track", topic_id=butler_id, chat_id=CHAT, job_id=41, status="waiting_user")

        with mock.patch.object(self.app.topics.runtime.jobs, "in_topic", return_value=False):
            kept_harness = self.app.butler.keep_topic(ctx, codex_app, CHAT)
            track_id = self.app.butler.keep_track_topic(ctx, codex_app, CHAT, 1)
        self.assertEqual(kept_harness, "claude")
        self.assertEqual(track_id, butler_tracks.track_topic_id(CHAT, 1))
        root_after = json.loads(tpath.read_text())
        self.assertEqual((root_after["harness_id"], root_after["model"], root_after["binding_revision"]),
                         ("claude", "claude-model", 1))
        self.assertTrue(codex_session.read_text(encoding="utf-8").strip())
        track_after = json.loads(topic_file(self.state, track_id).read_text())
        self.assertEqual((track_after["harness_id"], track_after["model"]), ("claude", "claude-model"))

    def test_sync_topic_binding_checks_in_topic_before_waits_and_rechecks_waits_inside_lock(self):
        """A turn entering ``waiting_user`` clears ``in_topic`` only after flushing the waiting record: checking ``in_topic``
        before ``waits`` and rechecking ``waits`` inside the lock prevents a TOCTOU window from rebinding mid-transition."""
        from covey.app import butler_harness

        butler_id = butler.butler_topic_id(CHAT)
        tpath = topic_file(self.state, butler_id)
        write_json(tpath, {"topic_id": butler_id, "chat_id": CHAT, "main_thread": True, "harness_id": "claude", "model": "claude-model",
                           "effort": "high", "binding_revision": 1, "workspace_name": "project", "workdir": self.topic()["workdir"]},
                   ensure_ascii=False, indent=2)
        butler_settings.save(self.state, butler_settings.Settings(harness="codex", model="codex-model", effort="high"))
        order = []

        def fake_in_topic(tid):
            order.append(("in_topic", tid))
            return False

        def fake_waits(state, tid, chat_id):
            order.append(("waits", tid))
            # First call (pre-lock) sees False; second call (inside lock) sees True after the turn entered waiting_user.
            return len([e for e in order if e[0] == "waits"]) >= 2

        with mock.patch.object(self.app.topics.runtime.jobs, "in_topic", side_effect=fake_in_topic), \
                mock.patch.object(butler_harness, "waits", side_effect=fake_waits):
            changed = butler_harness.sync_topic_binding(self.state, self.app.topics.apps, CHAT, runtime=self.app.topics.runtime)
        self.assertFalse(changed)
        self.assertEqual(json.loads(tpath.read_text())["harness_id"], "claude")
        self.assertEqual([kind for kind, tid in order if tid == butler_id][:4], ["in_topic", "waits", "in_topic", "waits"])

    def test_rebind_failover_topics_skips_topic_waiting_for_answer(self):
        """Restoring the primary scheduler model skips topics waiting for the owner's answer until the question settles."""
        from covey.app.turns import scheduler_failover as turn_failover

        butler_id = butler.butler_topic_id(CHAT)
        tpath = topic_file(self.state, butler_id)
        write_json(tpath, {"topic_id": butler_id, "chat_id": CHAT, "main_thread": True, "harness_id": "codex",
                           "model": "codex-model", "effort": "high", "failover_active": True, "binding_revision": 2,
                           "workspace_name": "project", "workdir": self.topic()["workdir"]},
                   ensure_ascii=False, indent=2)
        primary = {"harness": "claude", "model": "claude-model", "effort": "high"}
        upsert_job_record(self.state, "butler-fo-wait", topic_id=butler_id, chat_id=CHAT, job_id=51, status="waiting_user")
        with mock.patch.object(self.app.topics.runtime.jobs, "in_topic", return_value=False):
            count = turn_failover.rebind_failover_topics(self.state, self.app.topics.apps, primary, runtime=self.app.topics.runtime)
        self.assertEqual(count, 0)
        still_waiting = json.loads(tpath.read_text())
        self.assertEqual((still_waiting["harness_id"], still_waiting["failover_active"]), ("codex", True))
        # Legal transition waiting_user -> continued while a pending question still holds the topic.
        upsert_job_record(self.state, "butler-fo-wait", topic_id=butler_id, chat_id=CHAT, job_id=51, status="continued")
        write_json(self.state / "questions" / "tok-fo-wait.json", {
            "token": "tok-fo-wait", "chat_id": CHAT, "topic_id": butler_id, "status": "pending",
            "created_at": time.time(), "job_id": 51, "questions": [{"id": "q1", "question": "继续吗？"}],
        })
        with mock.patch.object(self.app.topics.runtime.jobs, "in_topic", return_value=False):
            self.assertEqual(turn_failover.rebind_failover_topics(self.state, self.app.topics.apps, primary,
                                                                  runtime=self.app.topics.runtime), 0)
        write_json(self.state / "questions" / "tok-fo-wait.json", {
            "token": "tok-fo-wait", "chat_id": CHAT, "topic_id": butler_id, "status": "answered",
            "created_at": time.time(), "job_id": 51, "questions": [{"id": "q1", "question": "继续吗？"}],
        })
        with mock.patch.object(self.app.topics.runtime.jobs, "in_topic", return_value=False):
            count_after = turn_failover.rebind_failover_topics(self.state, self.app.topics.apps, primary, runtime=self.app.topics.runtime)
        self.assertEqual(count_after, 1)
        rebound = json.loads(tpath.read_text())
        self.assertEqual(rebound["harness_id"], "claude")
        self.assertNotIn("failover_active", rebound)

    def busy(self, number=19, harness="claude"):
        """The lead with a turn running (its job record): what makes a switch now not a plain rebind."""
        upsert_job_record(self.state, f"lead-busy-{number}", topic_id=self.lead, chat_id=CHAT, job_id=number,
                          status="running", harness_id=harness)

    def page_switch(self, op_id, model, **extra):
        from covey.app.web import web_launch
        models = {entry["key"]: entry for entry in
                  web_launch.catalog(self.env, self.app.apps["claude"].harness.context, CHAT)["models"]}
        payload = {**web_switch.topic_config(self.topic()), "model": model, "effort": models[model]["start_budget"], **extra}
        payload.pop("pending_switch", None)
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT):
            return Ops(self.env).run({"kind": "switch", "op_id": op_id, "topic_key": self.lead, "payload": payload})

    def test_a_busy_lead_takes_a_new_model_of_its_harness_at_its_next_turn_without_a_stop(self):
        """负责人运行中只换同一引擎的模型或思考预算：不停这一轮、不留待切，直接写进 topic.json，下一轮起生效
        （和跟随管家设置的热写一样）；绑定版本不变，算用户自己选的（``OWN``），选择记进用量。"""
        from covey.app.binding import PENDING_SWITCH
        from covey.app.launch import model_usage
        self.busy()
        with mock.patch.object(binding_switch, "stop_jobs") as stopped, \
                mock.patch.object(model_usage, "record") as used:
            state, words = self.page_switch("op-hot", "claude:claude-model")
        self.assertEqual(state, "done", words)
        self.assertIn("下一轮起改用", words)
        stopped.assert_not_called()
        topic = self.topic()
        self.assertEqual((topic["harness_id"], topic["model"], topic["binding_revision"]), ("claude", "claude-model", 1))
        self.assertNotIn(PENDING_SWITCH, topic)
        self.assertIn(model_config_scope.OVERRIDE, topic)
        self.assertEqual(used.call_args.args[2], "claude:claude-model")
        self.assertEqual(json.loads(job_path(self.state, "lead-busy-19").read_text())["status"], "running")

    def test_a_busy_lead_moved_to_another_harness_switches_once_its_turn_ends(self):
        """负责人运行中换引擎、不强制：记下待切（不带 force），不停这一轮；页面的 config 带出待切，巡检不唤醒、
        跟随管家不覆盖；这一轮结束后自动换过去。"""
        from covey.app.binding import PENDING_SWITCH, pending_switch_of
        self.busy()
        with mock.patch.object(binding_switch, "stop_jobs") as stopped:
            state, words = self.page_switch("op-later", "codex:codex-model")
        self.assertEqual(state, "done", words)
        self.assertIn("这一轮做完后将自动切换为", words)
        stopped.assert_not_called()
        self.assertFalse(pending_switch_of(self.state, self.lead)["force"])
        self.assertIs(web_switch.topic_config(self.topic())["pending_switch"]["force"], False)
        self.assertEqual(self.topic()["harness_id"], "claude")
        self.assertEqual(lead_harness.follow(self.app.topics, self.state, self.project), "wait")
        upsert_job_record(self.state, "lead-busy-19", topic_id=self.lead, chat_id=CHAT, job_id=19, status="done",
                          harness_id="claude")
        self.assertIsNotNone(binding_switch.consume_pending(self.env, self.state, self.lead, CHAT, notify=False))
        self.assertEqual(self.topic()["harness_id"], "codex")
        self.assertNotIn(PENDING_SWITCH, self.topic())

    def test_a_card_drawn_while_idle_and_confirmed_while_busy_waits_for_the_turn(self):
        """专项卡的换配置卡在负责人空闲时打开（确认更换不带 force），点确认时负责人已在跑：不再拒绝，换引擎的
        等这一轮做完；卡换成“已安排换配置”。"""
        from covey.app.binding import pending_switch_of
        form, path = self.open(click="click-idle")
        self.assertFalse(form["active_task"])
        self.click(form, hs.MODEL, "codex:codex-model")
        self.busy(number=23)
        with mock.patch.object(binding_switch, "stop_jobs") as stopped, \
                mock.patch.object(hs, "notice_card", wraps=hs.notice_card) as drawn:
            self.click(json.loads(path.read_text()), hs.CONFIRM)
        stopped.assert_not_called()
        self.assertEqual(json.loads(path.read_text())["status"], "done")
        self.assertEqual(drawn.call_args.args[1], "已安排换配置")
        self.assertIn("这一轮做完后将自动切换为", drawn.call_args.args[0])
        self.assertFalse(pending_switch_of(self.state, self.lead)["force"])
        self.assertEqual(self.topic()["harness_id"], "claude")

    def test_a_force_on_a_card_whose_lead_went_idle_is_a_plain_switch_kept_in_the_usage(self):
        """卡在负责人运行时画出（停止并更换带 force），点的时候这一轮已经结束：照普通换配置换，用户选的模型照样记进用量。"""
        from covey.app.launch import model_usage
        self.busy(number=24)
        form, path = self.open(click="click-busy")
        self.assertTrue(form["active_task"])
        self.click(form, hs.MODEL, "codex:codex-model")
        upsert_job_record(self.state, "lead-busy-24", topic_id=self.lead, chat_id=CHAT, job_id=24, status="done",
                          harness_id="claude")
        updated = json.loads(path.read_text())
        event = {"chat_id": CHAT, "event_id": "ev-force-idle", "message_id": updated["message_id"],
                 "action_value": {"kind": hs.CONFIRM, "token": updated["token"], "force": "1"}}
        with mock.patch.object(model_usage, "record") as used, \
                mock.patch.object(self.switch, "submit", side_effect=lambda busy, handler, *args: handler(*args) or True), \
                FakeCardKit({"data": {}}):
            self.switch.dispatch(self.ctx, event)
        self.assertEqual(json.loads(path.read_text())["status"], "done")
        self.assertEqual(self.topic()["harness_id"], "codex")
        self.assertEqual(used.call_args.args[2], "codex:codex-model")

    def test_a_force_switch_takes_back_queued_turns_through_the_stop_the_buttons_use(self):
        """强制切换撤掉排着的轮，走的是停止按钮那个 ``cancel_reply_job_from_card``：按它真实的签名调（不多带参数），
        只撤没开跑的（``queued_only``），记成用户在网页上停的。"""
        from covey.app.clicks.task_controls import TaskControls
        app, ctx, _, _ = lead_harness.target(self.app.topics, self.state, self.lead, CHAT)
        queued = SimpleNamespace(job_id=31, message_id="lead-queued-31", execution_started=False, cancelled_before_start=False)
        with mock.patch.object(self.app.runtime.jobs, "topic_jobs", return_value=[queued]), \
                mock.patch.object(TaskControls, "cancel_reply_job_from_card", autospec=True, return_value=True) as cancel:
            binding_switch.stop_jobs(self.env, app, ctx, CHAT, "op-q", "web")
        cancel.assert_called_once()
        self.assertTrue(cancel.call_args.kwargs["queued_only"])
        action = cancel.call_args.args[2]
        self.assertEqual((action["job_id"], action["by"]), ("31", "web"))

    def test_a_waiting_switch_does_not_void_a_question_the_lead_just_asked(self):
        """不强制的待切，碰上负责人这一轮最后问了用户、还没答的问题：先不换（换了会把那张卡作废，而说好了不打断这一轮），
        答完再换；和跟随管家设置时一样等。"""
        from covey.app.binding import pending_switch_of
        self.busy()
        self.page_switch("op-asked", "codex:codex-model")
        upsert_job_record(self.state, "lead-busy-19", topic_id=self.lead, chat_id=CHAT, job_id=19, status="done",
                          harness_id="claude")
        folder = self.state / "questions"
        folder.mkdir(parents=True, exist_ok=True)
        write_json(folder / "q1.json", {"topic_id": self.lead, "chat_id": CHAT, "status": "pending"})
        self.assertIsNone(binding_switch.consume_pending(self.env, self.state, self.lead, CHAT, notify=False))
        self.assertEqual(self.topic()["harness_id"], "claude")
        self.assertIsNotNone(pending_switch_of(self.state, self.lead))
        write_json(folder / "q1.json", {"topic_id": self.lead, "chat_id": CHAT, "status": "answered"})
        self.assertIsNotNone(binding_switch.consume_pending(self.env, self.state, self.lead, CHAT, notify=False))
        self.assertEqual(self.topic()["harness_id"], "codex")

    def test_a_switch_that_never_came_is_dropped_and_said_once(self):
        """待切 30 分钟没能生效：作废，在专项卡上说一句没换成（只说一次，结束回调和巡检都会看到它），负责人还用原来的配置。"""
        from covey.app.binding import PENDING_SWITCH, PENDING_SWITCH_TTL
        self.busy()
        self.page_switch("op-old", "codex:codex-model")
        topic = self.topic()
        topic[PENDING_SWITCH]["at"] -= PENDING_SWITCH_TTL + 5
        write_json(topic_file(self.state, self.lead), topic, ensure_ascii=False, indent=2)
        said = []
        for each in self.app.topics.apps.values():
            each.messenger.reply = mock.Mock(side_effect=lambda *a, **k: said.append(a[2]))
        self.assertIsNone(binding_switch.consume_pending(self.env, self.state, self.lead, CHAT))
        self.assertIsNone(binding_switch.consume_pending(self.env, self.state, self.lead, CHAT))
        self.assertNotIn(PENDING_SWITCH, self.topic())
        self.assertEqual(len(said), 1, said)
        self.assertIn("一直没能生效", said[0])
        self.assertEqual(self.topic()["harness_id"], "claude")

    def test_with_no_feishu_a_pending_switch_made_or_dropped_says_nothing_to_feishu(self):
        """A chat no Feishu message reaches (the web page alone): the lead's switch waiting for its turn to end, made or dropped
        after PENDING_SWITCH_TTL, said so on the 专项卡's thread all the same, a lark-cli call that failed after up to 30 s in the
        project loop's thread. The page's 换配置 shows it: nothing goes to Feishu."""
        from covey.app.binding import PENDING_SWITCH, PENDING_SWITCH_TTL
        said = []
        for each in self.app.topics.apps.values():
            each.messenger.reply = mock.Mock(side_effect=lambda *a, **k: said.append(a[2]))
        self.enterContext(mock.patch.object(self.app.runtime.access, "feishu_deliverable", return_value=False))
        self.busy()
        self.page_switch("op-old", "codex:codex-model")
        topic = self.topic()
        topic[PENDING_SWITCH]["at"] -= PENDING_SWITCH_TTL + 5
        write_json(topic_file(self.state, self.lead), topic, ensure_ascii=False, indent=2)
        self.assertIsNone(binding_switch.consume_pending(self.env, self.state, self.lead, CHAT))
        self.assertNotIn(PENDING_SWITCH, self.topic())
        self.page_switch("op-new", "codex:codex-model")
        upsert_job_record(self.state, "lead-busy-19", topic_id=self.lead, chat_id=CHAT, job_id=19, status="done",
                          harness_id="claude")
        self.assertIsNotNone(binding_switch.consume_pending(self.env, self.state, self.lead, CHAT))
        self.assertEqual(self.topic()["harness_id"], "codex")
        self.assertEqual(said, [])

    def test_a_project_with_no_card_is_reached_by_its_alias_written_once(self):
        """A project with no 专项卡 is reached by the lead's alias (``target``): the project loop asks every few seconds, and each
        call wrote the same alias file again under its lock on the network disk. Written when it names another topic only."""
        from covey.core import topics as core_topics
        record = {**self.project}
        record.pop("card", None)
        with mock.patch.object(target_resolver.projects, "lead_record", return_value=record), \
                mock.patch.object(target_resolver, "move_topic_message", wraps=core_topics.move_topic_message) as moved:
            for _ in range(3):
                found = lead_harness.target(self.app.topics, self.state, self.lead, CHAT)
                self.assertEqual(found[1].topic_id, self.lead)
        self.assertEqual(moved.call_count, 1)

    def test_a_switch_replaced_meanwhile_is_not_made_from_the_old_read(self):
        """几处同时去换：读到旧那条待切的一方，换的时候核对它还是不是那一条，不是就不换，留给最新的那条。"""
        from covey.app.binding import PENDING_MOVED, pending_switch_of, switch_topic
        self.busy()
        self.page_switch("op-p1", "codex:codex-model")
        old = pending_switch_of(self.state, self.lead)
        _, context, topic, _ = lead_harness.target(self.app.topics, self.state, self.lead, CHAT)
        time.sleep(0.01)
        self.page_switch("op-p2", "agy:agy-model")
        upsert_job_record(self.state, "lead-busy-19", topic_id=self.lead, chat_id=CHAT, job_id=19, status="done",
                          harness_id="claude")
        form = {"harness_id": topic["harness_id"], "binding_revision": topic["binding_revision"], "job_id": None,
                "pending_at": old["at"]}
        with self.assertRaisesRegex(ValueError, PENDING_MOVED):
            switch_topic(self.app.topics, context, CHAT, form, "codex", old["model"], old["effort"])
        self.assertEqual(pending_switch_of(self.state, self.lead)["harness_id"], "agy")

    def test_a_busy_leads_switch_to_what_it_runs_already_is_no_change(self):
        """负责人运行中点确认、选的就是它现在的配置：和空闲时一样回“先改一项”，不写成用户自己选的、不记用量。"""
        _, context, topic, _ = lead_harness.target(self.app.topics, self.state, self.lead, CHAT)
        plan = binding_switch.SwitchPlan(harness=topic["harness_id"], model=topic["model"], effort=topic["effort"])
        with self.assertRaisesRegex(ValueError, switch_form.UNCHANGED):
            binding_switch.defer(self.env, context, CHAT, plan, lead=True)
        self.assertNotIn(model_config_scope.OVERRIDE, self.topic())

    def on_the_catalogs_model(self):
        """The lead moved onto the catalog's claude model at its start budget, which ``page_switch`` asks for: a payload of
        that model is then its configuration as it is."""
        from covey.app.web import web_launch
        models = {entry["key"]: entry for entry in
                  web_launch.catalog(self.env, self.app.apps["claude"].harness.context, CHAT)["models"]}
        budget = models["claude:claude-model"]["start_budget"]
        lead_harness.rewrite(topic_file(self.state, self.lead),
                             lambda data: data.update(harness_id="claude", model="claude-model", effort=budget) or True)

    def test_a_work_mode_sent_for_a_lead_is_not_read_and_a_force_to_its_configuration_stops_nothing(self):
        """负责人没有工作模式：旧页面带上 work_mode 再点“停止本轮并切换”、其余都和现在一样，回“配置没有变化”，不停在跑的这一轮。"""
        from covey.app import launch_models
        self.on_the_catalogs_model()
        self.busy()
        real = launch_models.available_models

        def with_a_mode(*args, **kwargs):
            return {key: {**entry, "work_modes": ("focus",)} for key, entry in real(*args, **kwargs).items()}
        with mock.patch.object(binding_switch, "stop_jobs") as stopped, \
                mock.patch.object(launch_models, "available_models", side_effect=with_a_mode):
            state, words = self.page_switch("op-mode", "claude:claude-model", work_mode="focus", force=True)
        self.assertEqual((state, words), ("failed", "配置没有变化"))
        stopped.assert_not_called()
        self.assertNotIn(PENDING_SWITCH, self.topic())
        self.assertEqual(self.topic()["binding_revision"], 1)

    def test_a_force_switch_not_made_by_the_time_the_turn_settled_is_not_said_done(self):
        """强制只换思考预算，旧轮停下后待切却没换成（被别处清掉）：不报“已停止并切换”，也不说停稳后会换，如实说没生效。"""
        self.busy()
        _, context, topic, _ = lead_harness.target(self.app.topics, self.state, self.lead, CHAT)
        wanted = "low" if topic.get("effort") != "low" else "medium"
        plan = binding_switch.SwitchPlan(harness="claude", model=topic.get("model", ""), effort=wanted, label="Claude")

        def stopped_and_dropped(*_args, **_kwargs):
            upsert_job_record(self.state, "lead-busy-19", status="done")
            binding_switch.clear_pending_switch(context)
        with mock.patch.object(binding_switch, "stop_jobs", side_effect=stopped_and_dropped), \
                self.assertRaisesRegex(ValueError, binding_switch.FORCE_MISSED):
            binding_switch.force(self.env, self.app.apps["claude"], context, CHAT, plan, lead=True)
        self.assertNotEqual(self.topic().get("effort"), wanted)

    def test_a_lead_frozen_off_a_harness_gone_from_here_is_switched_on_the_page(self):
        """负责人原来的引擎已停用（话题冻结）：网页上照样能给它换配置，换完解冻。"""
        lead_harness.rewrite(topic_file(self.state, self.lead), lambda data: data.update(retired="harness") or True)
        self.assertIsNone(lead_harness.target(self.app.topics, self.state, self.lead, CHAT))
        self.assertIsNotNone(lead_harness.target(self.app.topics, self.state, self.lead, CHAT, switch=True))
        state, words = self.page_switch("op-retired", "claude:claude-model")
        self.assertEqual(state, "done", words)
        topic = self.topic()
        self.assertEqual(topic["model"], "claude-model")
        self.assertFalse(topic.get("retired"))

    def test_a_card_message_that_routes_to_another_topic_is_not_the_leads(self):
        """专项卡那条消息的别名指到了别的话题：负责人改走自己的别名进入，不借那个话题的上下文。"""
        from covey.core.topics import message_topic, move_topic_message
        other = "f" * 32
        move_topic_message(self.state, other, CHAT, self.card)
        self.assertEqual(message_topic(self.state, CHAT, self.card), other)
        found = lead_harness.target(self.app.topics, self.state, self.lead, CHAT)
        self.assertIsNotNone(found)
        self.assertEqual(found[1].topic_id, self.lead)
        self.assertEqual(message_topic(self.state, CHAT, self.card), other)  # Not taken back from that topic.

    def test_a_force_switch_made_first_by_the_turns_end_says_it_is_done(self):
        """强制切换短等的时候旧轮退出了、它的结束回调先换好：回执说已停下并切换，不说“停稳后将自动切换”。"""
        self.busy()

        def turn_ends(*_args, **_kwargs):
            upsert_job_record(self.state, "lead-busy-19", topic_id=self.lead, chat_id=CHAT, job_id=19,
                              status="cancelled", harness_id="claude")
            self.assertIsNotNone(binding_switch.consume_pending(self.env, self.state, self.lead, CHAT, notify=False))
        with mock.patch.object(binding_switch, "stop_jobs", side_effect=turn_ends):
            state, words = self.page_switch("op-race", "codex:codex-model", force=True)
        self.assertEqual(state, "done", words)
        self.assertIn("已停止负责人当前轮并切换为", words)
        self.assertEqual(self.topic()["harness_id"], "codex")

    def test_web_and_card_force_switch_stop_busy_lead_and_defer_when_runner_exits_slowly(self):
        from covey.app.binding import PENDING_SWITCH, pending_switch_of
        from covey.app.project import project_loop
        from covey.app.web import web_launch
        ops = Ops(self.env)
        models = {model["key"]: model for model in
                  web_launch.catalog(self.env, self.app.apps["claude"].harness.context, CHAT)["models"]}
        base_cfg = {**web_switch.topic_config(self.topic()), "model": "codex:codex-model",
                    "effort": models["codex:codex-model"]["start_budget"]}
        upsert_job_record(self.state, "lead-stuck", topic_id=self.lead, chat_id=CHAT, job_id=19, status="running",
                          harness_id="claude")
        # 1. Without force, a busy lead moved to another Harness waits for its turn to end (not refused, not stopped).
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT):
            state_no_force, msg_no_force = ops.run(
                {"kind": "switch", "op_id": "op-f0", "topic_key": self.lead, "payload": base_cfg}
            )
        self.assertEqual(state_no_force, "done", msg_no_force)
        self.assertFalse(pending_switch_of(self.state, self.lead)["force"])
        # 2. With force=True when runner hasn't exited yet: persists pending_switch, exposes it in topic_config,
        # blocks ProjectLoop wake-ups and butler follow, then applies automatically once the job finishes.
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT), \
                mock.patch.object(binding_switch, "FORCE_SWITCH_WAIT", 0.05), \
                mock.patch.object(binding_switch, "FORCE_SWITCH_POLL", 0.01):
            state_pending, msg_pending = ops.run(
                {"kind": "switch", "op_id": "op-f1", "topic_key": self.lead, "payload": {**base_cfg, "force": True}}
            )
        self.assertEqual(state_pending, "done", msg_pending)
        self.assertIn("停稳后将自动切换为", msg_pending)
        self.assertIsNotNone(pending_switch_of(self.state, self.lead))
        self.assertIn("pending_switch", web_switch.topic_config(self.topic()))
        self.assertEqual(lead_harness.follow(self.app.topics, self.state, self.project), "wait")
        # Once the stuck job finishes, consume_pending completes the switch and clears pending_switch.
        upsert_job_record(self.state, "lead-stuck", topic_id=self.lead, chat_id=CHAT, job_id=19, status="cancelled",
                          harness_id="claude")
        switched = binding_switch.consume_pending(self.env, self.state, self.lead, CHAT, notify=False)
        self.assertIsNotNone(switched)
        self.assertEqual(self.topic()["harness_id"], "codex")
        self.assertNotIn(PENDING_SWITCH, self.topic())
        # 3. Card drawn while lead is busy labels confirm as 停止并更换 with force=1 and switches inline once stopped.
        upsert_job_record(self.state, "lead-card-busy", topic_id=self.lead, chat_id=CHAT, job_id=20, status="running",
                          harness_id="codex")
        form, path = self.open(click="click-busy-force")
        self.assertTrue(form["active_task"])
        self.click(form, hs.MODEL, "agy:agy-model")
        updated = json.loads(path.read_text())
        card_json = json.dumps(switch_form.build_switch_card(updated), ensure_ascii=False)
        self.assertIn("停止并更换", card_json)
        self.assertIn('"force": "1"', card_json)
        # Simulate stop_jobs releasing the running job record so inline force_switch completes immediately.
        def release_job(*_a, **_kw):
            upsert_job_record(self.state, "lead-card-busy", topic_id=self.lead, chat_id=CHAT, job_id=20,
                              status="cancelled", harness_id="codex")
        ev = {"chat_id": CHAT, "event_id": "ev-force-confirm", "message_id": updated["message_id"],
              "action_value": {"kind": hs.CONFIRM, "token": updated["token"], "force": "1"}}
        with mock.patch.object(binding_switch, "stop_jobs", side_effect=release_job), \
                mock.patch.object(self.switch, "submit", side_effect=lambda busy, handler, *args: handler(*args) or True), \
                FakeCardKit({"data": {}}):
            self.switch.dispatch(self.ctx, ev)
        self.assertEqual(json.loads(path.read_text())["status"], "done")
        self.assertEqual(self.topic()["harness_id"], "agy")
        # Verify project_loop.limit_wait cools down after consecutive unexplained failures with tokens.
        now = time.time()
        upsert_job_record(self.state, "lead-f1", topic_id=self.lead, chat_id=CHAT, job_id=21, status="failed",
                          failure_code="root_failed", harness_id="agy", model="agy-model", input_tokens=100,
                          updated_at=now - 20)
        upsert_job_record(self.state, "lead-f2", topic_id=self.lead, chat_id=CHAT, job_id=22, status="failed",
                          failure_code="root_failed", harness_id="agy", model="agy-model", input_tokens=120,
                          updated_at=now - 5)
        why, until = project_loop.limit_wait(self.state, self.project, [], now)
        self.assertEqual(why, "down")
        self.assertGreater(until, now)

    def test_a_failed_lead_turns_other_model_is_the_pages_switch(self):
        record = {"topic_id": self.lead, "chat_id": CHAT, "status": "failed", "execution_status": "failed",
                  "failure_code": "quota_exhausted", "harness_id": "claude", "binding_revision": 1, "job_id": 3}
        self.assertEqual(web_turns.failure_of(record)["how"], {"switch_model": web_turns.SWITCH})
        # The butler's model is changed on the web settings page.
        butler_turn = {**record, "topic_id": butler.butler_topic_id(CHAT)}
        self.assertEqual(web_turns.failure_of(butler_turn)["how"], {"switch_model": web_turns.SETTINGS})


class CatalogTest(UpCase):
    def test_each_model_on_the_page_says_whether_a_lead_can_run_on_it(self):
        from covey.app.web import web_launch
        base = self.app.apps["claude"].harness.context
        found = {model["key"]: model["bridge_tools"] for model in web_launch.catalog(self.env, base, CHAT)["models"]}
        # Every core Harness takes the Bridge's tools (DeepSeek Harness since T700's second round).
        core = {"claude:claude-model": True, "codex:codex-model": True, "agy:agy-model": True,
                "dsh:dsh-model": True}
        # An enabled extension adds its own Harnesses' models (with or without the Bridge's tools): only the core's are named.
        self.assertEqual({key: found.get(key) for key in core}, core)
        self.assertTrue(all(isinstance(value, bool) for value in found.values()), found)


if __name__ == "__main__":
    unittest.main()
