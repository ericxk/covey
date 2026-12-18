"""管家、负责人和普通话题三种角色对照：能力表的每一行（core/butler.py Traits）、网页上能做的操作（core/web_sync.py
topic_ops）、配置分三层（core/model_config_scope.py）、备用池接住单独换过配置的负责人（core/worker_failover.py unfit），
以及普通话题运行中换配置（app/binding_switch.py）：不强制时同一引擎下一句话起生效、换引擎等手上的任务都做完再换，
强制时先停再换；负责人恢复跟随管家的设置。"""
from __future__ import annotations

import unittest
from unittest import mock

from covey.app import binding_switch
from covey.app.binding import PENDING_SWITCH, pending_switch_of
from covey.app.project import lead_harness
from covey.app.web import web_switch
from covey.app.web.web_ops import Ops
from covey.core import butler, butler_settings, model_config_scope, projects, web_sync, worker_failover
from covey.core.jobs import job_key, topic_job_records, upsert_job_record
from covey.core.topics import load_topic
from test_project_upgrade import UpCase

CHAT = "oc_owner_dm"


class RowsTest(unittest.TestCase):
    def test_each_role_row_says_how_it_switches_where_its_binding_comes_from_and_which_backup_takes_it(self):
        rows = {
            # row: (role, switch_mode, config_layer, failover_scope, requires_bridge_tools, supports_work_mode, bridge_compaction)
            butler.BUTLER: ("butler", "global_sync", "global", "scheduler", True, False, True),
            butler.BUTLER_TRACK: ("butler_track", "none", "global", "scheduler", True, False, False),
            butler.LEAD: ("lead", "defer_or_force", "project_override", "scheduler_or_topic", True, False, False),
            butler.TOPIC: ("topic", "defer_or_force", "topic", "topic", False, True, False),
            butler.CHANNEL: ("channel", "none", "none", "none", False, False, False),
        }
        for row, want in rows.items():
            with self.subTest(row=row.name):
                self.assertEqual((row.role, row.switch_mode, row.config_layer, row.failover_scope, row.requires_bridge_tools,
                                  row.supports_work_mode, row.bridge_compaction), want)
        for row in (butler.BUTLER, butler.BUTLER_TRACK, butler.LEAD, butler.BUTLER_OFF, butler.LEAD_OFF):
            self.assertTrue(row.coordinator, row.name)
        for row in (butler.TOPIC, butler.CHANNEL):
            self.assertFalse(row.coordinator, row.name)
        # With the butler off neither backup moves its topics, and none of them compacts.
        for row in (butler.BUTLER_OFF, butler.BUTLER_TRACK_OFF, butler.LEAD_OFF):
            self.assertEqual((row.failover_scope, row.bridge_compaction), ("none", False), row.name)


class OpsTest(unittest.TestCase):
    PAGE_CHECKS = ("answer", "bg_stop", "browser_op", "note_op", "owner_send_act", "queue_edit", "recover", "revisit_cancel",
                   "say", "seen", "share_doc", "stop", "switch", "topic_autonomy", "topic_move", "topic_pin", "topic_rename")

    def test_every_role_has_its_ops_and_an_ordinary_topic_keeps_all_the_page_asks_about(self):
        self.assertEqual(set(self.PAGE_CHECKS) - set(web_sync.topic_ops("topic")), set())
        butler_ops = web_sync.topic_ops("butler")
        self.assertIn("stop", butler_ops)
        for kind in ("bg_stop", "browser_op", "topic_pin", "topic_rename", "topic_move", "topic_autonomy", "seen"):
            self.assertNotIn(kind, butler_ops)
        lead_ops = web_sync.topic_ops("lead")
        self.assertTrue({"seen", "revisit_cancel", "switch"} <= set(lead_ops))
        self.assertNotIn("topic_move", lead_ops)
        self.assertEqual(web_sync.topic_ops("channel"), [])
        for role in ("butler", "butler_track", "lead", "topic", "channel"):
            self.assertEqual(set(web_sync.topic_ops(role)) - set(web_sync.KINDS), set(), role)

    def test_a_group_an_outside_chat_and_a_frozen_topic_narrow_them(self):
        self.assertFalse(set(web_sync.topic_ops("topic", group=True)) & set(web_sync.GROUP_OFF))
        self.assertEqual(web_sync.topic_ops("topic", group=True, left=True), list(web_sync.LEFT_GROUP_OPS))
        outside = web_sync.topic_ops("topic", outside=True)
        self.assertNotIn("topic_autonomy", outside)
        self.assertNotIn("topic_move", outside)
        self.assertNotIn("topic_move", web_sync.topic_ops("topic", movable=False))
        self.assertNotIn("topic_autonomy", web_sync.topic_ops("topic", autonomy=False))
        off_harness = web_sync.topic_ops("topic", retired="harness")
        self.assertIn("switch", off_harness)
        self.assertNotIn("say", off_harness)
        self.assertNotIn("switch", web_sync.topic_ops("topic", retired="desk"))


class ScopeTest(unittest.TestCase):
    def test_a_lead_set_on_its_own_is_the_project_layer_until_it_follows_again(self):
        data = {"harness_id": "claude", "model": "m", "effort": "high"}
        self.assertEqual(model_config_scope.source("project_override", data), model_config_scope.GLOBAL)
        model_config_scope.mark(data, by="web", now=5.0)
        self.assertEqual(data[model_config_scope.OVERRIDE], {"at": 5.0, "by": "web"})
        self.assertTrue(model_config_scope.overridden(data))
        self.assertEqual(model_config_scope.source("project_override", data), model_config_scope.PROJECT)
        self.assertTrue(model_config_scope.clear(data))
        self.assertFalse(model_config_scope.clear(data))
        self.assertEqual(model_config_scope.source("global", data), model_config_scope.GLOBAL)
        self.assertEqual(model_config_scope.source("topic", data), model_config_scope.TOPIC)
        older = {"lead_own": {"harness": "claude", "model": "m", "effort": "high"}}
        self.assertTrue(model_config_scope.overridden(older))
        model_config_scope.mark(older, by="legacy")
        self.assertNotIn("lead_own", older)


class PoolTest(unittest.TestCase):
    """The 备用池 takes a lead given its own (the scheduler's backups leave it alone) and no lead on the butler's setting."""

    def unfit(self, row, topic):
        record = {"topic_id": "a" * 32, "chat_id": CHAT, "backend": "claude", "binding_revision": 1}
        with mock.patch.object(worker_failover.butler, "traits", return_value=row), \
                mock.patch.object(worker_failover.turn_source, "behavior", return_value=mock.Mock(own_delivery=True)):
            return worker_failover.unfit(record, {"harness_id": "claude", "binding_revision": 1, **topic})

    def test_a_lead_given_its_own_is_moved_as_a_topic_and_one_that_follows_is_not(self):
        self.assertEqual(self.unfit(butler.TOPIC, {}), "")
        self.assertEqual(self.unfit(butler.LEAD, {model_config_scope.OVERRIDE: {"at": 1, "by": "web"}}), "")
        self.assertEqual(self.unfit(butler.LEAD, {}), "a lead on the butler's setting")
        self.assertEqual(self.unfit(butler.BUTLER, {}), "not an ordinary topic")
        self.assertEqual(self.unfit(butler.CHANNEL, {}), "not an ordinary topic")


class TopicBusySwitchTest(UpCase):
    """An ordinary topic with a task running is switched on the page as a lead is (app/binding_switch.py)."""

    def setUp(self):
        super().setUp()
        answer = self.start("t1", title="整理日志", prompt="把上周的日志整理一下")
        self.assertTrue(answer["ok"], answer)
        self.key = answer["data"]["topic_id"]
        self.assertEqual(butler.traits_at(self.state, self.key, CHAT).role, butler.ROLE_TOPIC)
        for job in list(self.app.runtime.jobs.topic_jobs(self.key, CHAT)):  # Its first turn, queued by the start: over.
            self.app.runtime.unregister_reply_job(job)
        for record in topic_job_records(self.state, self.key):
            upsert_job_record(self.state, job_key(record["message_id"], record["job_id"]), status="done")
        upsert_job_record(self.state, "topic-busy-29", topic_id=self.key, chat_id=CHAT, job_id=29, status="running",
                          harness_id=self.topic()["harness_id"])

    def topic(self):
        return load_topic(self.state, self.key)

    def models(self):
        from covey.app.web import web_launch
        return {entry["key"]: entry for entry in
                web_launch.catalog(self.env, self.app.apps["claude"].harness.context, CHAT)["models"]}

    def page_switch(self, op_id, model, **extra):
        payload = {**web_switch.topic_config(self.topic()), "model": model, "effort": self.models()[model]["start_budget"], **extra}
        payload.pop("pending_switch", None)
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT):
            return Ops(self.env).run({"kind": "switch", "op_id": op_id, "topic_key": self.key, "payload": payload})

    def done(self):
        upsert_job_record(self.state, "topic-busy-29", status="done")

    def test_a_new_budget_of_its_harness_is_for_its_next_message_and_no_override_is_marked(self):
        self.assertEqual(self.topic()["harness_id"], "codex")
        now = web_switch.topic_config(self.topic())["effort"]
        budget = next(each["value"] for each in self.models()["codex:codex-model"]["budgets"] if each["value"] != now)
        with mock.patch.object(binding_switch, "stop_jobs") as stopped:
            state, words = self.page_switch("op-t-hot", "codex:codex-model", effort=budget)
        self.assertEqual(state, "done", words)
        self.assertIn("下一句话起改用", words)
        stopped.assert_not_called()
        topic = self.topic()
        self.assertEqual((topic["harness_id"], web_switch.topic_config(topic)["effort"], topic["binding_revision"]),
                         ("codex", budget, 1))
        self.assertNotIn(PENDING_SWITCH, topic)
        self.assertNotIn(model_config_scope.OVERRIDE, topic)
        self.assertEqual(web_switch.topic_config(topic)["source"], "topic")

    def test_another_harness_waits_for_what_runs_and_is_made_at_its_end(self):
        with mock.patch.object(binding_switch, "stop_jobs") as stopped:
            state, words = self.page_switch("op-t-later", "claude:claude-model")
        self.assertEqual(state, "done", words)
        self.assertIn("都做完后将自动切换为", words)
        stopped.assert_not_called()
        self.assertFalse(pending_switch_of(self.state, self.key)["force"])
        self.assertEqual(self.topic()["harness_id"], "codex")
        self.assertIsNone(binding_switch.consume_pending(self.env, self.state, self.key, CHAT, notify=False))  # Still busy.
        self.done()
        self.assertIsNotNone(binding_switch.consume_pending(self.env, self.state, self.key, CHAT, notify=False))
        topic = self.topic()
        self.assertEqual((topic["harness_id"], topic["binding_revision"]), ("claude", 2))
        self.assertNotIn(PENDING_SWITCH, topic)

    def test_force_stops_what_runs_and_switches_once_it_settled(self):
        with mock.patch.object(binding_switch, "stop_jobs", side_effect=lambda *args: self.done()) as stopped:
            state, words = self.page_switch("op-t-force", "claude:claude-model", force=True)
        self.assertEqual(state, "done", words)
        stopped.assert_called_once()
        self.assertTrue(words.startswith("已停止当前轮并换配置"), words)
        self.assertEqual(self.topic()["harness_id"], "claude")

    def test_a_new_place_of_a_busy_topic_is_refused_as_before(self):
        with mock.patch.object(binding_switch, "stop_jobs") as stopped:
            state, words = self.page_switch("op-t-place", "claude:claude-model", repos=[])
        self.assertEqual(state, "failed", words)
        self.assertIn("停止", words)
        stopped.assert_not_called()
        self.assertNotIn(PENDING_SWITCH, self.topic())


class LeadFollowTest(UpCase):
    """A lead the owner set on its own stays so whatever the butler's setting does, until 恢复跟随 on the page."""

    def setUp(self):
        super().setUp()
        answer = self.start("p1", project=True, title="迁移订单库", prompt="把订单库迁到新集群")
        self.assertTrue(answer["ok"], answer)
        self.project = projects.read_record(self.state, answer["data"]["project_id"])
        self.lead = self.project["lead_topic_id"]

    def run_op(self, op_id, payload):
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT):
            return Ops(self.env).run({"kind": "switch", "op_id": op_id, "topic_key": self.lead, "payload": payload})

    def test_follow_drops_its_own_and_takes_the_setting_and_a_topic_has_none(self):
        self.assertEqual(self.run_op("op-f0", {"follow": True}), ("failed", web_switch.FOLLOWS_ALREADY))
        lead_harness.rewrite(lead_harness.topic_file(self.state, self.lead),
                             lambda data: model_config_scope.mark(data, by="web") or data.update(model="claude-own") or True)
        butler_settings.update(self.state, model="claude-model", effort="high")
        self.assertEqual(lead_harness.follow(self.app.topics, self.state, self.project), "")
        self.assertEqual(web_switch.topic_config(load_topic(self.state, self.lead))["source"], "project")
        state, words = self.run_op("op-f1", {"follow": True})
        self.assertEqual((state, words), ("done", "已恢复跟随管家的设置"))
        topic = load_topic(self.state, self.lead)
        self.assertNotIn(model_config_scope.OVERRIDE, topic)
        self.assertEqual((topic["model"], topic["effort"]), ("claude-model", "high"))
        self.assertEqual(web_switch.topic_config(topic)["source"], "global")
        self.assertNotIn("work_mode", topic)


if __name__ == "__main__":
    unittest.main()
