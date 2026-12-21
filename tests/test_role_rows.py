"""管家、负责人和普通话题三种角色对照：能力表的每一行（core/butler.py Traits）、网页上能做的操作（core/web_sync.py
topic_ops）、配置分三层（core/model_config_scope.py）、备用池接住单独换过配置的负责人（core/worker_failover.py unfit），
以及普通话题运行中换配置（app/binding_switch.py）：不强制时同一引擎下一句话起生效、换引擎等手上的任务都做完再换，
强制时先停再换；负责人恢复跟随管家的设置。"""
from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app import binding_switch
from covey.app.binding import PENDING_SWITCH, PENDING_SWITCH_TTL, pending_switch_of
from covey.app.project import lead_harness
from covey.app.web import web_switch
from covey.app.web.web_ops import Ops
from covey.core import butler, butler_settings, model_config_scope, projects, web_sync, worker_failover
from covey.core.jobs import find_job_record, job_key, saved_job, topic_job_records, upsert_job_record
from covey.core.state import write_json
from covey.core.topics import load_topic, topic_file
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
        # With the butler off neither backup moves its topics, none of them compacts or takes part in a 协作, and only a
        # lead has a configuration of its own to switch.
        for row in (butler.BUTLER_OFF, butler.BUTLER_TRACK_OFF, butler.LEAD_OFF):
            self.assertEqual((row.failover_scope, row.bridge_compaction, row.can_collab), ("none", False, False), row.name)
        self.assertEqual([row.switch_mode for row in (butler.BUTLER_OFF, butler.BUTLER_TRACK_OFF, butler.LEAD_OFF)],
                         ["none", "none", "defer_or_force"])
        # A 咨询通道's turn keeps no checkpoint and holds no input box: no topic of the owner's.
        self.assertEqual((butler.CHANNEL.writes_checkpoint, butler.CHANNEL.question_blocks_input), (False, False))

    def test_the_process_state_reached_through_a_link_reads_its_leads_as_the_process_does(self):
        with tempfile.TemporaryDirectory() as tmp:
            real, link = Path(tmp) / "data", Path(tmp) / "link"
            real.mkdir()
            link.symlink_to(real)
            previous = butler.configure_state(real)
            try:
                lead = projects.lead_topic_id(CHAT, "a1b2c3d4e5f6")
                write_json(topic_file(real, lead), {"topic_id": lead, "chat_id": CHAT,
                                                    "project": projects.project_field("a1b2c3d4e5f6", projects.LEAD)})
                with mock.patch.object(projects, "enabled", return_value=True):
                    self.assertIs(butler.traits_at(link, lead, CHAT).role, butler.ROLE_LEAD)
                    self.assertIs(butler.traits_at(Path(tmp), lead, CHAT).role, butler.ROLE_TOPIC)  # Another one.
            finally:
                butler.configure_state(previous)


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
        # Off a Harness gone from here: 换配置, and ``say`` still, whose input box carries it on the page of today.
        for role in ("topic", "lead"):
            self.assertTrue({"switch", "say"} <= set(web_sync.topic_ops(role, retired="harness")), role)
            self.assertTrue({"switch", "say"} <= set(web_sync.topic_ops(role, retired="provider")), role)
        desk = web_sync.topic_ops("topic", retired="desk")
        self.assertFalse({"switch", "say"} & set(desk))


class ScopeTest(unittest.TestCase):
    def test_a_lead_set_on_its_own_is_the_project_layer_until_it_follows_again(self):
        data = {"harness_id": "claude", "model": "m", "effort": "high"}
        self.assertEqual(model_config_scope.source("project_override", data), model_config_scope.GLOBAL)
        model_config_scope.mark(data, by="web", now=5.0)
        self.assertEqual(data[model_config_scope.OVERRIDE], {"at": 5.0, "by": "web"})
        self.assertTrue(model_config_scope.explicit(data))
        self.assertEqual(model_config_scope.source("project_override", data), model_config_scope.PROJECT)
        self.assertTrue(model_config_scope.clear(data))
        self.assertFalse(model_config_scope.clear(data))
        self.assertEqual(model_config_scope.source("global", data), model_config_scope.GLOBAL)
        self.assertEqual(model_config_scope.source("topic", data), model_config_scope.TOPIC)
        # An older release's mark: its own while the setting is what it was then, or is not at hand; not once it moved.
        older = {"lead_own": {"harness": "claude", "model": "m", "effort": "high"}}
        self.assertTrue(model_config_scope.explicit(older))
        self.assertTrue(model_config_scope.explicit(older, {"harness": "claude", "model": "m", "effort": "high"}))
        self.assertFalse(model_config_scope.explicit(older, {"harness": "claude", "model": "m2", "effort": "high"}))
        self.assertEqual(model_config_scope.source("project_override", older, {"harness": "codex"}), model_config_scope.GLOBAL)
        model_config_scope.mark(older, by="legacy")
        self.assertNotIn("lead_own", older)


class PoolTest(unittest.TestCase):
    """The 备用池 takes a lead given its own (the scheduler's backups leave it alone) and no lead on the butler's setting."""

    def unfit(self, row, topic):
        record = {"topic_id": "a" * 32, "chat_id": CHAT, "backend": "claude", "binding_revision": 1}
        with mock.patch.object(worker_failover.butler, "traits_at", return_value=row), \
                mock.patch.object(worker_failover.turn_source, "behavior", return_value=mock.Mock(own_delivery=True)):
            return worker_failover.unfit(Path("/state"), record, {"harness_id": "claude", "binding_revision": 1, **topic})

    def test_a_lead_given_its_own_is_moved_as_a_topic_and_one_that_follows_is_not(self):
        self.assertEqual(self.unfit(butler.TOPIC, {}), "")
        self.assertEqual(self.unfit(butler.LEAD, {model_config_scope.OVERRIDE: {"at": 1, "by": "web"}}), "")
        self.assertEqual(self.unfit(butler.LEAD, {}), worker_failover.LEAD_FOLLOWS)
        self.assertEqual(self.unfit(butler.BUTLER, {}), worker_failover.NOT_ORDINARY)
        self.assertEqual(self.unfit(butler.CHANNEL, {}), worker_failover.NOT_ORDINARY)

    def test_a_lead_is_read_in_the_state_its_turn_ran_in(self):
        """进程配置的是另一个状态目录时，备用池按任务所在的状态目录认负责人：跟随管家设置的照样不挪。"""
        with tempfile.TemporaryDirectory() as there, tempfile.TemporaryDirectory() as here:
            state, pid = Path(there), "p1234567890ab"
            lead = projects.lead_topic_id(CHAT, pid)
            topic = {"topic_id": lead, "chat_id": CHAT, "harness_id": "claude", "binding_revision": 1,
                     "project": {"id": pid, "role": projects.LEAD}}
            write_json(topic_file(state, lead), topic)
            record = {"topic_id": lead, "chat_id": CHAT, "backend": "claude", "binding_revision": 1}
            previous = butler.configure_state(Path(here))
            try:
                with mock.patch.object(projects, "enabled", return_value=True), \
                        mock.patch.object(butler, "enabled", return_value=True), \
                        mock.patch.object(worker_failover.turn_source, "behavior", return_value=mock.Mock(own_delivery=True)):
                    self.assertIs(butler.traits(lead, CHAT), butler.TOPIC)
                    self.assertEqual(worker_failover.unfit(state, record, topic), worker_failover.LEAD_FOLLOWS)
            finally:
                butler.configure_state(previous)


class TurnEndTest(unittest.TestCase):
    """A turn's end (app/turns/detached.py after_job) looks at the 换配置 that waits for it before any backup."""

    def end(self, waiting):
        from covey.app.turns import detached
        parts = ("settle_plain_turn", "knowledge_collect", "memory_collect", "path_notes", "memory_learn", "owner_send",
                 "member_asks", "butler_asks", "collab_after", "promote_after", "butler_relay", "scheduler_failover",
                 "worker_failover")
        gateway = SimpleNamespace(runtime=SimpleNamespace(in_runner=False, log=lambda *_: None))
        job = SimpleNamespace(topic_id="a" * 32, chat_id=CHAT, message_id="om_end", job_id=1)
        with mock.patch.multiple(detached, **{name: mock.DEFAULT for name in parts}) as patched, \
                mock.patch.object(detached, "find_job_record", return_value=None), \
                mock.patch.object(binding_switch, "after_turn", return_value=waiting) as looked:
            detached.after_job(gateway, SimpleNamespace(), job, SimpleNamespace(state_dir=Path("/state")))
        looked.assert_called_once_with(gateway, Path("/state"), "a" * 32, CHAT)
        return patched

    def test_no_backup_moves_a_topic_whose_switch_waits_and_both_look_when_none_does(self):
        waits = self.end(True)
        waits["scheduler_failover"].after_turn.assert_not_called()
        waits["worker_failover"].after_turn.assert_not_called()
        none = self.end(False)
        none["scheduler_failover"].after_turn.assert_called_once()
        none["worker_failover"].after_turn.assert_called_once()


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

    def delegated_member(self) -> str:
        """这个话题成了负责人托管的专项子话题（负责人开的）：它所在专项的编号。"""
        from covey.core import desk_state

        pid = "f0rce5w1tch0"
        projects.create(self.state, projects.new_record(chat_id=CHAT, name="停止本轮并换配置", project_id=pid))
        projects.update(self.state, pid, lambda rec: rec.update(threads=[self.key]))
        topic = self.topic()
        topic["project"] = projects.project_field(pid, projects.MEMBER)
        write_json(topic_file(self.state, self.key), topic)
        desk_state.set_initial(self.state, self.key, custody=desk_state.CUSTODY_DELEGATED, custody_by="lead_open", now=1)
        return pid

    def left_with_the_lead(self, pid):
        """换完配置还归负责人：托管态没变、没写接手回执；负责人醒来的一轮（用户不在场）照样能往里派活，协作也照常问它。"""
        from covey.app.collab import collab_checks
        from covey.app.project import custody, project_lead, project_tools
        from covey.core import desk_state

        self.assertEqual(desk_state.effective_custody(self.state, self.key), desk_state.CUSTODY_DELEGATED)
        self.assertEqual([it for it in project_lead.inbox_items(self.state, pid) if it.get("kind") == custody.RECEIPT_TAKEN_OVER], [])
        wake = SimpleNamespace(job_key="lead-wake-1", args={})
        held, _ = project_tools.owner_held(self.env, wake, projects.read_record(self.state, pid), self.key, CHAT)
        self.assertEqual(held, "")
        self.assertNotEqual(collab_checks.receiver_now(None, self.state, CHAT, self.key), collab_checks.STOPPED)

    def running_turn(self):
        """#29 running in a task runner: (what that runner does with the stop click forwarded to it, the stops it made). It
        handles the click as its card's 停止 (app/runner_ipc.py take_inbox), and its turn ends cancelled, by whoever its
        stop names (app/turns/worker.py)."""
        live = saved_job({"job_id": 29, "key": "topic-busy-29", "message_id": "topic-busy-29", "topic_id": self.key,
                          "chat_id": CHAT, "model": "codex-model"}, CHAT, self.key, "")
        live.execution_started = True
        self.app.runtime.jobs.register(live)
        stopped = []

        def runner_takes(runtime, target, event, raw):
            app = self.env.topics.target(self.state, self.key, CHAT)[0]
            with mock.patch("covey.app.clicks.task_controls.hard_stop_later"):
                stopped.append(app.controls.stop_action(target, event))
            upsert_job_record(self.state, "topic-busy-29", status="cancelled", cancel_requested_by=live.cancel_requested_by,
                              cancel_requested_at=live.cancel_requested_at)
            self.app.runtime.jobs.unregister(live)
            return True

        return runner_takes, stopped

    def test_force_on_a_member_its_lead_runs_leaves_it_with_the_lead(self):
        """停止本轮并换配置真的走一遍（网页换配置、binding_switch 和任务卡「停止」都不替换）：停任务的点击照任务进程收到时那样交给
        任务卡的「停止」处理，这一轮照任务进程那样以停下收尾。负责人托管的子话题只是换了配置：不切成你亲自跟进、不把问题卡还给你，
        停下的那一轮记成换配置停的（不是你亲手停了这个话题），负责人接着能派活。"""
        from covey.app import runner_ipc
        from covey.app.project import custody
        from covey.app.project import triage as triage_flow

        pid = self.delegated_member()
        runner_takes, stopped = self.running_turn()
        with mock.patch.object(runner_ipc, "forward_card_action", side_effect=runner_takes), \
                mock.patch.object(custody, "on_owner_engage", wraps=custody.on_owner_engage) as engaged, \
                mock.patch.object(triage_flow, "owner_spoke") as spoke:
            state, words = self.page_switch("op-t-force-member", "claude:claude-model", force=True)
        self.assertEqual(state, "done", words)
        self.assertEqual(stopped, [True])
        self.assertTrue(words.startswith("已停止当前轮并换配置"), words)
        self.assertEqual(self.topic()["harness_id"], "claude")
        engaged.assert_not_called()
        spoke.assert_not_called()
        self.assertEqual(find_job_record(self.state, "topic-busy-29")["cancel_requested_by"], "switch")
        self.left_with_the_lead(pid)

    def test_force_keeps_the_topics_revisit(self):
        """停止本轮并换配置只是换配置，不是你停了这个话题：它约好的到点回来看留着，到点照常回来看。"""
        from covey.app import runner_ipc
        from covey.core import revisits as revisit_records

        armed = revisit_records.armed(self.key, CHAT, {"minutes": 30, "look": "看训练结果"}, by="topic-busy-28", round_=1,
                                      now=time.time())
        revisit_records.change(self.state, self.key, lambda _current: armed)
        runner_takes, stopped = self.running_turn()
        with mock.patch.dict(os.environ, {revisit_records.SWITCH: "1"}), \
                mock.patch.object(runner_ipc, "forward_card_action", side_effect=runner_takes):
            state, words = self.page_switch("op-t-force-revisit", "claude:claude-model", force=True)
        self.assertEqual(state, "done", words)
        self.assertEqual(stopped, [True])
        kept = revisit_records.read(self.state, self.key)
        self.assertEqual((kept.get("state"), kept.get("look")), (revisit_records.PENDING, "看训练结果"))

    def test_force_on_a_member_takes_its_queued_turn_out_and_leaves_it_with_the_lead(self):
        """排着队的那一轮由 Bridge 自己撤下（不经任务进程）：同样记成换配置停的，话题仍归负责人、负责人接着能派活。"""
        pid = self.delegated_member()
        self.done()
        queued = saved_job({"job_id": 30, "key": "topic-queued-30", "message_id": "topic-queued-30", "topic_id": self.key,
                            "chat_id": CHAT, "model": "codex-model"}, CHAT, self.key, "")
        upsert_job_record(self.state, "topic-queued-30", topic_id=self.key, chat_id=CHAT, job_id=30, status="queued",
                          harness_id=self.topic()["harness_id"])
        self.app.runtime.jobs.register(queued)
        state, words = self.page_switch("op-t-force-queued", "claude:claude-model", force=True)
        self.assertEqual(state, "done", words)
        self.assertEqual(self.topic()["harness_id"], "claude")
        record = find_job_record(self.state, "topic-queued-30")
        self.assertEqual((record["status"], record["cancel_requested_by"]), ("cancelled", "switch"))
        self.left_with_the_lead(pid)

    def test_a_new_place_of_a_busy_topic_is_refused_as_before(self):
        with mock.patch.object(binding_switch, "stop_jobs") as stopped:
            state, words = self.page_switch("op-t-place", "claude:claude-model", repos=[])
        self.assertEqual(state, "failed", words)
        self.assertIn("停止", words)
        stopped.assert_not_called()
        self.assertNotIn(PENDING_SWITCH, self.topic())

    def as_it_is(self, op_id):
        """换配置 with what the topic runs with now, as the page shows it."""
        payload = dict(web_switch.topic_config(self.topic()))
        payload.pop("pending_switch", None)
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT):
            return Ops(self.env).run({"kind": "switch", "op_id": op_id, "topic_key": self.key, "payload": payload})

    def test_choosing_what_it_runs_with_again_takes_back_a_switch_that_waits(self):
        """换引擎在等手上的任务时，再选回现在的配置：取消那次换配置，话题照旧；没有在等的时候选回来就是“配置没有变化”。"""
        self.assertEqual(self.as_it_is("op-t-same")[0], "failed")
        self.assertEqual(self.page_switch("op-t-wait", "claude:claude-model")[0], "done")
        self.assertIsNotNone(pending_switch_of(self.state, self.key))
        with mock.patch.object(binding_switch, "stop_jobs") as stopped:
            state, words = self.as_it_is("op-t-back")
        self.assertEqual((state, words), ("done", binding_switch.busy_words("cancelled", "", False, lead=False)))
        stopped.assert_not_called()
        self.assertNotIn(PENDING_SWITCH, self.topic())
        self.done()
        self.assertFalse(binding_switch.after_turn(self.env, self.state, self.key, CHAT))
        self.assertEqual(self.topic()["harness_id"], "codex")

    def test_the_turns_end_makes_a_switch_that_waits_and_drops_one_past_its_time(self):
        """普通话题只在任务结束时看待切：还在时限里就换（返回 True，备用不动它）；过了时限的清掉并告诉用户，返回 False。"""
        self.assertEqual(self.page_switch("op-t-end", "claude:claude-model")[0], "done")
        self.assertTrue(binding_switch.after_turn(self.env, self.state, self.key, CHAT))  # Still busy: it waits on.
        self.assertIsNotNone(pending_switch_of(self.state, self.key))
        lead_harness.rewrite(lead_harness.topic_file(self.state, self.key), lambda data: data[PENDING_SWITCH].update(
            at=time.time() - PENDING_SWITCH_TTL - 10) or True)
        self.done()
        with mock.patch.object(binding_switch, "lapsed", wraps=binding_switch.lapsed) as told:
            self.assertFalse(binding_switch.after_turn(self.env, self.state, self.key, CHAT))
        told.assert_called_once()
        topic = self.topic()
        self.assertNotIn(PENDING_SWITCH, topic)
        self.assertEqual(topic["harness_id"], "codex")

    def test_a_topic_whose_root_message_routes_elsewhere_is_not_reached(self):
        """普通话题的根消息别名漂到了别的话题：按它的编号找不到它，不借别的话题的上下文（会话和历史）。"""
        from covey.app import target_resolver
        from covey.core.topics import move_topic_message
        found = target_resolver.resolve(self.app.topics, self.state, CHAT, self.key)
        self.assertEqual(found.ctx.topic_id, self.key)
        move_topic_message(self.state, "f" * 32, CHAT, self.topic()["root_id"])
        self.assertIsNone(target_resolver.resolve(self.app.topics, self.state, CHAT, self.key))

    def test_a_topic_whose_root_message_no_alias_names_is_entered_by_its_topic_json(self):
        """普通话题根消息的别名丢了（它的编号也不是由这条消息算出来的，比如按飞书话题串算的）：按它自己的 topic.json
        进入，不拿那条没人认的消息去新建一个话题。"""
        from covey.app import target_resolver
        lead_harness.rewrite(topic_file(self.state, self.key), lambda data: data.update(root_id="om_lost_root") or True)
        before = sorted(path.name for path in (self.state / "topics").iterdir())
        found = target_resolver.resolve(self.app.topics, self.state, CHAT, self.key)
        self.assertEqual((found.ctx.topic_id, found.ctx.history_path.parent.name), (self.key, self.key))
        self.assertEqual(sorted(path.name for path in (self.state / "topics").iterdir()), before)


    def test_a_topic_json_without_its_place_is_no_target(self):
        """普通话题根消息的别名丢了，topic.json 又缺工作目录：按“记录不可用”找不到它，不抛错。"""
        from covey.app import target_resolver
        lead_harness.rewrite(topic_file(self.state, self.key),
                             lambda data: data.update(root_id="om_lost_root") or data.pop("workdir") or True)
        self.assertIsNone(target_resolver.resolve(self.app.topics, self.state, CHAT, self.key))

    def test_a_topic_json_whose_place_is_empty_is_no_target(self):
        """工作目录写成 None 或空串（不是缺这个键）：同样找不到它，不拿 ``Path("None")`` 或当前目录当它的位置。"""
        from covey.app import target_resolver
        for empty in (None, ""):
            with self.subTest(empty):
                lead_harness.rewrite(topic_file(self.state, self.key),
                                     lambda data: data.update(root_id="om_lost_root", workdir=empty) or True)
                self.assertIsNone(target_resolver.resolve(self.app.topics, self.state, CHAT, self.key))

    def test_choosing_what_it_runs_with_over_a_switch_past_its_time_is_no_change(self):
        """卡片上换配置选回现在的配置，而之前排的换配置已经过了时限：清掉它，但说“配置没有变化”，不说“已取消”。"""
        from covey.cards.switch_form import UNCHANGED
        self.assertEqual(self.page_switch("op-t-stale", "claude:claude-model")[0], "done")
        lead_harness.rewrite(topic_file(self.state, self.key), lambda data: data[PENDING_SWITCH].update(
            at=time.time() - PENDING_SWITCH_TTL - 10) or True)
        found = binding_switch.target(self.app.topics, self.state, self.key, CHAT)
        plan = binding_switch.SwitchPlan(*binding_switch.bound(self.topic()))
        with self.assertRaisesRegex(ValueError, UNCHANGED):
            binding_switch.kept(found.ctx, plan, lead=False)
        self.assertNotIn(PENDING_SWITCH, self.topic())

    def test_choosing_what_it_runs_with_takes_back_only_the_switch_it_read_not_one_asked_since(self):
        """卡片上换配置选回现在的配置时只撤回读到的那次换配置：读完之后又排进来的一次（``at`` 更新）留着。"""
        from covey.cards.switch_form import UNCHANGED
        self.assertEqual(self.page_switch("op-t-read", "claude:claude-model")[0], "done")
        found = binding_switch.target(self.app.topics, self.state, self.key, CHAT)
        plan = binding_switch.SwitchPlan(*binding_switch.bound(self.topic()))
        read = self.topic()
        read[PENDING_SWITCH] = {**read[PENDING_SWITCH], "at": read[PENDING_SWITCH]["at"] - 30}  # What it read: an older one.
        with mock.patch.object(binding_switch, "load_topic", return_value=read), self.assertRaisesRegex(ValueError, UNCHANGED):
            binding_switch.kept(found.ctx, plan, lead=False)
        self.assertIn(PENDING_SWITCH, self.topic(), "the one asked since stays")

    def test_force_makes_the_switch_itself_and_a_queued_task_taken_back_on_its_card_tells_the_page(self):
        """强切停下的排队任务不在撤回那一步抢先换配置（强切自己在回网页之后换）；在卡片上撤回最后一条排队任务时，
        换完顺带叫网页刷新。"""
        answer = self.start("t2", title="清理缓存", prompt="把缓存清一下")
        self.assertTrue(answer["ok"], answer)
        key = answer["data"]["topic_id"]
        jobs = list(self.app.runtime.jobs.topic_jobs(key, CHAT))
        self.assertEqual(len(jobs), 1)
        found = binding_switch.target(self.app.topics, self.state, key, CHAT)
        with mock.patch.object(found.app.controls, "cancel_reply_job_from_card") as cancel, \
                mock.patch.object(binding_switch, "put_off", return_value=0):
            binding_switch.stop_jobs(self.env, found.app, found.ctx, CHAT, "op-q", "web")
        self.assertIs(cancel.call_args.kwargs["make_switch"], False)
        self.app.topics.web_sync = sync = mock.Mock()
        self.addCleanup(setattr, self.app.topics, "web_sync", None)
        with mock.patch.object(binding_switch, "consume_pending") as made:
            found.app.controls.cancel_reply_job_from_card(found.ctx, {"job_id": str(jobs[0].job_id),
                                                                      "message_id": jobs[0].message_id},
                                                          CHAT, "om_card_stop", queued_only=True)
        made.assert_called_once()
        self.assertIs(made.call_args.args[0].web_sync, sync)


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

    def test_follow_drops_a_work_mode_kept_and_a_move_to_the_backup_model(self):
        """恢复跟随时把旧记录留下的工作模式和备用池的挪动记录一起清掉：配置跟管家一样也清，“切回原模型”不会再把单设带回来。"""
        butler_settings.update(self.state, model="claude-model", effort="high")
        path = lead_harness.topic_file(self.state, self.lead)
        lead_harness.rewrite(path, lambda data: model_config_scope.mark(data, by="web") or data.update(
            harness_id="claude", model="claude-model", effort="high", work_mode="focus") or True)
        self.assertEqual(self.run_op("op-f-mode", {"follow": True})[0], "done")
        self.assertNotIn("work_mode", load_topic(self.state, self.lead))
        moved = worker_failover.mark({"harness_id": "claude", "model": "claude-own", "effort": "high", "work_mode": ""},
                                     {"harness_id": "claude", "model": "claude-backup", "effort": "low", "work_mode": ""},
                                     "rate_limited", automatic=True, job_id=7)
        lead_harness.rewrite(path, lambda data: model_config_scope.mark(data, by="web") or data.update(
            model="claude-backup", effort="low", **{worker_failover.FIELD: moved}) or True)
        self.assertEqual(self.run_op("op-f-moved", {"follow": True})[0], "done")
        topic = load_topic(self.state, self.lead)
        self.assertNotIn(worker_failover.FIELD, topic)
        self.assertEqual((topic["model"], topic["effort"]), ("claude-model", "high"))

    def test_a_failed_turn_of_a_lead_that_follows_is_left_to_the_butlers_backup_unmarked(self):
        """跟随管家设置的负责人这一轮失败：备用池不接，也不在任务记录上记“跳过”，留给管家那条备用。"""
        from covey.app.turns import worker_failover as pool
        butler_settings.update(self.state, worker_failover=butler_settings.WorkerFailover(
            enabled=True, chain=(butler_settings.WorkerRoute("codex", "codex-model", ""),)))
        upsert_job_record(self.state, "lead-fail-1", topic_id=self.lead, chat_id=CHAT, job_id=77, status="failed",
                          backend="claude", model="claude-model", binding_revision=1, failure_code="rate_limited")
        job = SimpleNamespace(message_id="lead-fail-1", job_id=77, topic_id=self.lead, chat_id=CHAT)
        self.assertFalse(pool.after_turn(self.app, self.app.apps["claude"], job, SimpleNamespace(state_dir=self.state)))
        record = find_job_record(self.state, "lead-fail-1")
        self.assertNotIn(worker_failover.STATE, record)
        self.assertNotIn(worker_failover.NOTE, record)

    def test_with_projects_off_a_lead_is_still_refused_what_a_lead_is(self):
        """专项开关关着时，按记录仍认得出历史负责人（封存着）：网页上照样不能置顶、改名。"""
        with mock.patch.object(projects, "enabled", return_value=False):
            self.assertIs(butler.traits_at(self.state, self.lead, CHAT), butler.LEAD_SEALED)
            self.assertEqual(butler.kept_role(self.state, self.lead, CHAT), butler.ROLE_LEAD)
            with mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT):
                state, words = Ops(self.env).run({"kind": "topic_pin", "op_id": "op-pin", "topic_key": self.lead,
                                                  "payload": {"pinned": True}})
        self.assertEqual((state, words), ("failed", "管家和负责人的对话不用置顶，在侧栏顶上和专项里"))

    def test_with_projects_off_a_leads_question_still_has_no_set_aside(self):
        """专项开关关着时，历史负责人问的题在网页上照样不能点不处理。"""
        record = {"token": "q-lead-off", "topic_id": self.lead, "status": "pending"}
        with mock.patch.object(projects, "enabled", return_value=False):
            with self.assertRaisesRegex(ValueError, "不能点不处理"):
                Ops(self.env).aside(self.state, CHAT, {}, record)


class TrackSwitchTest(UpCase):
    def test_with_tracks_off_a_kept_track_has_no_switch_of_its_own(self):
        """并行支线开关关着时，历史支线（管家的第 2 路起）在网页上照样没有自己的配置可换。"""
        from covey.core import butler_tracks
        slot = butler_tracks.track_topic_id(CHAT, 1)
        with mock.patch.object(butler_tracks, "enabled", return_value=False), \
                mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT):
            self.assertEqual(butler.kept_role(self.state, slot, CHAT), butler.ROLE_TRACK)
            state, words = Ops(self.env).run({"kind": "switch", "op_id": "op-track", "topic_key": slot,
                                              "payload": {"harness_id": "claude"}})
        self.assertEqual((state, words), ("failed", "这个对话没有自己的配置可换"))


if __name__ == "__main__":
    unittest.main()
