"""分组 (core/projects.py MODE_GROUP, docs/projects.md 分组): a group is the owner's folder of topics with no lead, kept in the
projects folder beside the projects. Every reader of the leads' side sees only the projects with a lead (``is_managed``):
a group's topic is an ordinary topic in Feishu, on the board, in the butler's lists and in the feeds. The page makes a
group (``group_create``), gives it a lead and takes it away (``group_upgrade``, ``group_downgrade``), dissolves it
(``group_dissolve``) and keeps the sidebar's order across devices (``sidebar_prefs``, core/sidebar_store.py)."""
from __future__ import annotations

import os
import threading
import time
from types import SimpleNamespace
from unittest import mock

from support.records import write_job, write_topic

from covey.app import prompts, target_resolver
from covey.app.butler import butler_knowledge, butler_tools, butler_topics
from covey.app.collab import collab_checks
from covey.app.launch import workspace_gists
from covey.app.memory import memory_collect, memory_turn
from covey.app.project import (project_context, project_facts, project_lead, project_loop, project_members, project_tools,
                               projects as upgrades)
from covey.app.questions import question_dedup
from covey.app.turns import scheduler_failover
from covey.app.turns.runs import Runs
from covey.app.web import web_group_ops, web_launch, web_memory
from covey.app.web.web_settings import page_ops
from covey.core import (autonomy_scope, avatars, butler, butler_tracks, memory as core_memory, memory_search, memstore, placement, projects,
                        sidebar_store, topic_wake, topics, web_sync)
from covey.core.jobs import job_key

import test_projects as base
import test_web_sync as web
from test_project_upgrade import UpCase
from test_dispatch_cards import CHAT as UP_CHAT

CHAT = base.CHAT
GID = "9a8b7c6d5e4f"
GROUPED = "cd" * 16


class IsolationTest(base.Case):
    """A project with its lead and member (``base.PID``, ``base.THREAD``) beside a group with one topic (``GROUPED``)."""

    def setUp(self):
        super().setUp()
        self.lead_id = self.lead()
        self.thread()
        projects.create(self.state, {**projects.new_record(chat_id=CHAT, name="专项", project_id=base.PID), "threads": [base.THREAD]})
        made, _ = projects.create(self.state, projects.new_record(chat_id=CHAT, name="读书", project_id=GID, mode=projects.MODE_GROUP))
        self.assertEqual((made["mode"], made["lead_topic_id"], made["revision"]), ("group", "", 1))
        self.topic(GROUPED)
        topics.set_topic_project(self.state, GROUPED, GID, projects.MEMBER)
        projects.add_member(self.state, GID, GROUPED)

    def test_the_leads_side_sees_only_the_projects_with_a_lead(self):
        self.assertEqual([record["id"] for record in projects.records(self.state, CHAT)], [base.PID])
        self.assertEqual({record["id"] for record in projects.containers(self.state, CHAT)}, {base.PID, GID})
        self.assertEqual(projects.active_count(self.state), 1)
        self.assertEqual(projects.cells(self.state, CHAT), {base.THREAD: self.lead_id})
        self.assertEqual(projects.topic_container(self.state, GROUPED)["id"], GID)

    def test_a_groups_topic_is_an_ordinary_topic(self):
        self.assertFalse(projects.is_member_topic(self.state, GROUPED))
        self.assertEqual(projects.active_member(self.state, GROUPED, CHAT), {})
        self.assertIs(butler.traits(GROUPED, CHAT), butler.TOPIC)
        self.assertEqual(placement.plan(self.state, {"topic_id": GROUPED, "chat_id": CHAT}).role, placement.TOPIC_ROLE)
        self.assertTrue(projects.is_member_topic(self.state, base.THREAD), "the project's member is still one")
        self.assertNotIn(GROUPED, butler_tools.hidden_topics(self.state, CHAT, base.PID))

    def test_a_record_with_no_lead_is_no_project_and_no_lead_id_is_made_up_for_it(self):
        projects.update(self.state, base.PID, lambda record: record.update(lead_topic_id=""))
        self.assertEqual(projects.records(self.state, CHAT), [])
        self.assertEqual(projects.lead_record(self.state, self.lead_id, CHAT), {})
        self.assertFalse(projects.is_member_topic(self.state, base.THREAD))
        self.assertEqual(projects.cells(self.state, CHAT), {})

    def test_a_turned_groups_former_lead_is_no_lead_of_any_record_and_stays_out_of_the_butlers_lists(self):
        def turn(record):
            record.update(mode=projects.MODE_GROUP, former_lead_topic_id=record["lead_topic_id"], lead_topic_id="")
        projects.update(self.state, base.PID, turn)
        self.assertEqual(projects.lead_record(self.state, self.lead_id, CHAT), {})
        self.assertFalse(projects.is_member_topic(self.state, base.THREAD))
        self.assertEqual(projects.active_count(self.state), 0)
        self.assertIn(self.lead_id, butler_tools.hidden_topics(self.state, CHAT))

    def test_revision_moves_with_each_write_of_the_project_and_not_with_bookkeeping(self):
        before = projects.read_record(self.state, GID)["revision"]
        projects.update(self.state, GID, lambda record: record.update(name="读书笔记"))
        self.assertEqual(projects.read_record(self.state, GID)["revision"], before + 1)
        projects.update_card(self.state, GID, sequence=4)
        self.assertEqual(projects.read_record(self.state, GID)["revision"], before + 1)

    def test_joining_and_leaving_a_group_is_its_record_and_topic_json_alone(self):
        other = "ef" * 16
        self.topic(other)
        with mock.patch.object(projects, "log_join") as joined, mock.patch.object(projects, "log_leave") as left:
            self.assertTrue(project_members.move_topic(self.state, other, GID)[0])
            self.assertIn(other, projects.read_record(self.state, GID)["threads"])
            self.assertTrue(project_members.move_topic(self.state, other, None)[0])
        joined.assert_not_called()
        left.assert_not_called()
        self.assertNotIn(other, projects.read_record(self.state, GID)["threads"])
        self.assertIsNone(topics.topic_project(self.state, other))


class GroupOpsTest(web.WebCase):
    """The page's operations on groups and on the sidebar (app/web/web_group_ops.py), through the inbox as the page sends them."""

    def setUp(self):
        super().setUp()
        self.web.contract = web_sync.CONTRACT_VERSION
        self.env.topics.apps = {}  # No Harness reaches a lead here: a downgrade turns the record alone.
        self.seq = 0

    def send(self, kind, topic="", project="", **payload):
        self.seq += 1
        self.web.op(kind, self.seq, f"op-group-{self.seq}", topic, project, **payload)
        self.assertEqual(self.sync.inbox_once(), 1)
        return self.web.acks[-1]["state"], self.web.acks[-1]["message"]

    def pushed(self, kind, key):
        return next(item["data"] for item in reversed(self.web.items(kind)) if item["key"] == key)

    def project_with_lead(self, pid=base.PID):
        lead = projects.lead_topic_id(web.CHAT, pid)
        write_topic(self.state, topic_id=lead, chat_id=web.CHAT, harness_id="claude", project=projects.project_field(pid, projects.LEAD))
        projects.create(self.state, projects.new_record(chat_id=web.CHAT, name="迁移账单", project_id=pid))
        project_members.join_topic(self.state, pid, web.TOPIC, by="owner")
        return lead

    def test_a_group_is_made_with_its_topics_and_pushed_with_its_mode(self):
        self.topic()
        self.sync.push_once(web.T0)
        self.assertEqual(self.send("group_create", name="读书", topic_keys=[web.TOPIC]), ("done", "已建分组「读书」，放进 1 个话题"))
        gid = web_group_ops.group_id(f"op-group-{self.seq}")
        record = projects.read_record(self.state, gid)
        self.assertEqual((record["mode"], record["lead_topic_id"], record["threads"]), ("group", "", [web.TOPIC]))
        self.assertEqual(topics.topic_project(self.state, web.TOPIC).id, gid)
        item = self.pushed("project", gid)
        self.assertEqual((item["mode"], item["has_former_lead"], item["lead_topic_key"]), ("group", False, ""))
        self.assertGreater(self.sync.touch_once(), 0)  # The topics it filed are built again beside the ack.
        self.assertEqual(self.pushed("topic", web.TOPIC)["project_key"], gid)
        self.assertEqual(self.send("group_create", name=" "), ("failed", "分组名字不能为空"))

    def test_with_projects_off_groups_and_the_sidebar_are_offered_and_a_lead_is_not(self):
        with mock.patch.dict(os.environ, {projects.ENV: "0"}):
            offered = page_ops(self.state)
            self.assertTrue({"group_create", "group_dissolve", "sidebar_prefs"} <= set(offered))
            self.assertFalse({"group_upgrade", "group_downgrade"} & set(offered))
            self.topic()
            self.assertEqual(self.send("group_create", name="读书", topic_keys=[web.TOPIC])[0], "done")

    def test_only_the_owner_makes_or_changes_a_group(self):
        self.runtime.owner_open_id = "ou_someone"
        state, said = self.send("group_create", name="读书")
        self.assertEqual(state, "failed")
        self.assertIn("只有机器人的使用者", said)

    def test_a_dissolved_group_frees_its_topics_and_keeps_their_talk(self):
        self.topic()
        self.send("group_create", name="读书", topic_keys=[web.TOPIC])
        gid = web_group_ops.group_id(f"op-group-{self.seq}")
        self.assertEqual(self.send("group_dissolve", project=gid), ("done", "已解散分组「读书」：1 个话题回到独立话题，对话都在"))
        record = projects.read_record(self.state, gid)
        self.assertEqual((record["state"], record["state_reason"], record["threads"], record["dissolved"]["topics"]),
                         (projects.CANCELLED, projects.DISSOLVED, [], [web.TOPIC]))
        self.assertIsNone(topics.topic_project(self.state, web.TOPIC))
        self.assertTrue((self.state / "topics" / web.TOPIC / "history.jsonl").exists())
        item = self.pushed("project", gid)
        self.assertEqual((item["status"], item["status_reason"], item["mode"]), ("已取消", "已解散", "group"))
        self.assertEqual(self.send("group_dissolve", project=gid), ("failed", "分组「读书」已经解散了"))

    def test_a_project_with_a_lead_is_turned_into_a_group_first_and_a_group_has_no_stop_or_finish(self):
        self.topic()
        self.project_with_lead()
        state, said = self.send("group_dissolve", project=base.PID)
        self.assertEqual(state, "failed")
        self.assertIn("先降为普通分组", said)
        self.send("group_downgrade", project=base.PID)
        for kind in ("project_stop", "project_finish", "reopen"):
            state, said = self.send(kind, project=base.PID)
            self.assertEqual(state, "failed", kind)
            self.assertIn("普通分组", said, kind)

    def test_downgrade_keeps_the_topics_and_the_leads_talk_and_upgrade_takes_it_up_again_without_a_turn(self):
        self.topic()
        lead = self.project_with_lead()
        state, said = self.send("group_downgrade", project=base.PID)
        self.assertEqual(state, "done", said)
        self.assertIn("已降为普通分组", said)
        record = projects.read_record(self.state, base.PID)
        self.assertEqual((record["mode"], record["lead_topic_id"], record["former_lead_topic_id"], record["threads"]),
                         ("group", "", lead, [web.TOPIC]))
        self.assertNotIn("undo", record)  # No 7 days: opened again any time later, it takes the lead up.
        self.assertGreater(record["downgraded_at"], 0)
        self.assertFalse(projects.is_member_topic(self.state, web.TOPIC))
        self.assertFalse(projects.is_lead_topic(self.state, lead), "the lead it had leads none now")
        self.assertEqual(topics.topic_project(self.state, web.TOPIC).id, base.PID, "it stays in the group")
        self.assertTrue(self.pushed("project", base.PID)["has_former_lead"])
        advance = mock.Mock(return_value=True)
        self.env.projects = SimpleNamespace(advance=advance)
        self.env.topics.apps = {"claude": self.app}
        with mock.patch.object(web_group_ops.binding_switch, "runs_lead", return_value=True), \
                mock.patch.object(project_loop, "make_room", return_value=SimpleNamespace(ok=True, words="")):
            self.assertEqual(self.send("group_upgrade", project=base.PID), ("done", "分组「迁移账单」已开启负责人：负责人已就绪，等你发第一句话"))
        advance.assert_called_once_with(base.PID)
        record = projects.read_record(self.state, base.PID)
        self.assertEqual((record["mode"], record["lead_topic_id"], record["former_lead_topic_id"], record["origin"]["wake"]),
                         ("project", lead, "", False))
        self.assertTrue(projects.is_member_topic(self.state, web.TOPIC))
        self.assertTrue(projects.is_lead_topic(self.state, lead))

    def test_no_room_for_a_lead_leaves_the_group_as_it_was(self):
        self.topic()
        self.send("group_create", name="读书", topic_keys=[web.TOPIC])
        gid = web_group_ops.group_id(f"op-group-{self.seq}")
        self.env.topics.apps = {"claude": self.app}
        with mock.patch.object(web_group_ops.binding_switch, "runs_lead", return_value=True), \
                mock.patch.object(project_loop, "make_room", return_value=SimpleNamespace(ok=False, words="同时在做的专项满了")):
            self.assertEqual(self.send("group_upgrade", project=gid), ("failed", "同时在做的专项满了；这次没开负责人，分组照旧"))
        self.assertTrue(projects.is_group(projects.read_record(self.state, gid)))

    def test_with_projects_off_a_group_is_kept_up_and_a_project_with_a_lead_is_neither_shown_nor_changed(self):
        self.topic()
        self.topic(web.OTHER, number=8)
        self.project_with_lead()  # Left from when 专项 was on, web.TOPIC in it.
        with mock.patch.dict(os.environ, {projects.ENV: "0"}):
            self.assertEqual(self.send("group_create", name="读书")[0], "done")
            gid = web_group_ops.group_id(f"op-group-{self.seq}")
            self.assertEqual(self.send("project_rename", project=gid, title="读书笔记")[0], "done")
            self.assertEqual(self.send("project_avatar", project=gid, avatar=avatars.POOL[2])[0], "done")
            self.assertEqual(self.send("topic_move", topic=web.OTHER, project_key=gid)[0], "done")
            self.assertEqual(topics.topic_project(self.state, web.OTHER).id, gid)
            self.assertEqual(self.send("topic_move", topic=web.OTHER, project_key=None)[0], "done")
            self.assertEqual(web_launch._target_project(self.state, web.CHAT, {"project_key": gid}), (gid, "读书笔记"))
            for kind, payload in (("project_rename", {"title": "改名"}), ("project_stop", {}), ("project_autonomy", {"mode": "manual"})):
                state, said = self.send(kind, project=base.PID, **payload)
                self.assertEqual(state, "failed", kind)
                self.assertIn("专项功能未开启", said, kind)
            state, said = self.send("topic_move", topic=web.TOPIC, project_key=gid)
            self.assertEqual(state, "failed")
            self.assertIn("专项功能未开启", said)
            with self.assertRaisesRegex(ValueError, "普通分组"):
                web_launch._target_project(self.state, web.CHAT, {"project_key": base.PID})
            self.sync.push_once(web.T0 + 50)
            self.assertNotIn(base.PID, {item["key"] for item in self.web.items("project")})
            self.assertIn("topic_move", self.pushed("topic", web.OTHER)["ops"])
            self.assertNotIn("topic_move", self.pushed("topic", web.TOPIC)["ops"], "a project's topic stays where it is")

    def test_a_track_of_the_butler_goes_into_no_group(self):
        track = butler_tracks.track_topic_id(web.CHAT, 1)
        write_topic(self.state, topic_id=track, chat_id=web.CHAT, harness_id="claude", workdir="/w", workspace_name="ws", track=1)
        self.topic()
        state, said = self.send("group_create", name="支线组", topic_keys=[track, web.TOPIC])
        self.assertEqual(state, "done", said)
        self.assertEqual(projects.read_record(self.state, web_group_ops.group_id(f"op-group-{self.seq}"))["threads"], [web.TOPIC])
        self.assertIsNone(topics.topic_project(self.state, track))

    def test_a_dissolve_that_could_not_free_a_topic_keeps_the_group_to_try_again(self):
        self.topic()
        self.topic(web.OTHER, number=8)
        self.send("group_create", name="读书", topic_keys=[web.TOPIC, web.OTHER])
        gid = web_group_ops.group_id(f"op-group-{self.seq}")
        real = project_members.project_clicks.release
        with mock.patch.object(project_members.project_clicks, "release",
                               side_effect=lambda state, topic, pid: False if topic == web.TOPIC else real(state, topic, pid)):
            state, said = self.send("group_dissolve", project=gid)
        self.assertEqual(state, "failed")
        self.assertIn("1 个话题这次没能移出", said)
        self.assertEqual(projects.state_of(projects.read_record(self.state, gid)), projects.ACTIVE)
        self.assertEqual(self.send("group_dissolve", project=gid)[0], "done")
        self.assertIsNone(topics.topic_project(self.state, web.TOPIC))

    def test_a_replayed_create_of_a_dissolved_group_says_so(self):
        self.send("group_create", name="读书")
        gid = web_group_ops.group_id(f"op-group-{self.seq}")
        self.send("group_dissolve", project=gid)
        before = projects.read_record(self.state, gid)
        with mock.patch.object(self.runtime.access, "is_owner", return_value=True), \
                self.assertRaisesRegex(ValueError, "分组「读书」已经解散了"):  # Its first run's ack lost: the page sends it again.
            self.sync.ops.group_create(self.state, web.CHAT, {"op_id": f"op-group-{self.seq - 1}"},
                                       {"name": "读书", "avatar": avatars.POOL[3]})
        self.assertEqual(projects.read_record(self.state, gid), before)

    def test_the_lead_a_group_had_cannot_be_switched_and_a_lead_kept_with_projects_off_neither(self):
        self.topic()
        lead = self.project_with_lead()
        with mock.patch.dict(os.environ, {projects.ENV: "0"}):
            state, said = self.send("switch", topic=lead, model="claude:opus")
            self.assertEqual(state, "failed")
            self.assertIn("没在带专项", said)
        self.send("group_downgrade", project=base.PID)
        state, said = self.send("switch", topic=lead, model="claude:opus")
        self.assertEqual(state, "failed")
        self.assertIn("没在带专项", said)

    def test_a_downgrade_settles_the_leads_unread_receipts_and_keeps_an_open_pause_card_to_close(self):
        self.topic()
        self.project_with_lead()
        project_lead.add_receipt(self.state, base.PID, "note", "还没读的回执")
        projects.update(self.state, base.PID, lambda record: record.update(
            pause_ask={"reason": "budget", "at": 1.0, "card": {"card_id": "card-p", "message_id": "om_p"}}))
        self.sync.push_once(web.T0)
        self.assertEqual(self.send("group_downgrade", project=base.PID)[0], "done")
        self.assertEqual(list(project_lead.peek_receipts(self.state, base.PID)), [])
        self.assertEqual(projects.read_record(self.state, base.PID)["pause_ask"]["card"]["message_id"], "om_p", "left to close")
        self.assertGreater(self.sync.touch_once(), 0, "the lead and the topics are built again beside the ack")

    def sidebars(self):
        """(revision, ver) of each sidebar item pushed, in order."""
        return [(item["data"]["revision"], item["ver"]) for item in self.web.items("settings") if item["key"] == web_sync.SIDEBAR_KEY]

    def test_a_sidebar_file_that_cannot_be_read_pushes_nothing_and_is_tried_again(self):
        self.send("sidebar_prefs", op="set_sort", sort="recent")
        before = self.sidebars()
        sidebar_store.path(self.state).write_text("{not json", encoding="utf-8")
        self.assertEqual(self.sync.push_sidebar(full=True), 0)
        self.assertEqual(self.sidebars(), before, "an empty one would clear every device's order")
        self.assertTrue(self.sync.sidebar_due)
        sidebar_store.path(self.state).unlink()
        sidebar_store.apply(self.state, sidebar_store.parse({"op": "set_sort", "sort": "number_desc"}))
        self.assertEqual(self.sync.push_sidebar(), 1)
        self.assertEqual(self.sidebars()[-1][0], 1)

    def test_a_push_of_what_was_read_earlier_never_goes_over_a_later_ones(self):
        self.send("sidebar_prefs", op="set_sort", sort="recent")  # revision 1, pushed with the ack
        read, go = threading.Event(), threading.Event()
        real, slow = sidebar_store.read, []

        def held(state, **how):
            found = real(state, **how)
            if threading.get_ident() in slow:
                read.set()
                go.wait(5)
            return found

        with mock.patch.object(sidebar_store, "read", side_effect=held):
            first = threading.Thread(target=lambda: (slow.append(threading.get_ident()), self.sync.push_sidebar(full=True)))
            first.start()
            self.assertTrue(read.wait(5))
            sidebar_store.apply(self.state, sidebar_store.parse({"op": "set_sort", "sort": "number_desc"}))  # revision 2
            self.sync.push_sidebar(full=True)
            go.set()
            first.join(5)
            self.sync.push_sidebar()
        pushed = self.sidebars()
        self.assertEqual(max(pushed, key=lambda row: row[1])[0], 2, pushed)

    def test_a_batch_that_never_got_there_pushes_the_sidebar_again(self):
        self.send("sidebar_prefs", op="set_sort", sort="recent")
        self.sync.sidebar_due = False
        (item,) = [item for item in self.web.items("settings") if item["key"] == web_sync.SIDEBAR_KEY]
        self.sync.unbundle([item])
        self.assertTrue(self.sync.sidebar_due)

    def test_the_sidebar_preferences_are_written_and_go_to_the_page_with_the_ack(self):
        self.assertEqual(self.send("sidebar_prefs", op="set_sort", sort="recent"), ("done", "侧栏话题改按最近活动排"))
        self.assertEqual(self.send("sidebar_prefs", op="set_sort", sort="recent"), ("done", "侧栏顺序没变"))
        self.assertEqual(self.send("sidebar_prefs", op="reorder_pins", keys=[web.OTHER, web.TOPIC]),
                         ("done", "已记下手排顺序，换设备也一样"))
        item = self.pushed("settings", web_sync.SIDEBAR_KEY)
        self.assertEqual((item["topic_sort"], item["pin_order"], item["revision"]), ("recent", [web.OTHER, web.TOPIC], 2))
        self.assertEqual(sidebar_store.read(self.state)["revision"], 2)
        self.assertEqual(self.send("sidebar_prefs", op="set_sort", sort="alpha")[0], "failed")

    def test_an_older_page_is_not_sent_the_sidebar(self):
        self.web.contract = web_sync.SIDEBAR_FROM - 1
        self.sync.inbox_once()
        sidebar_store.apply(self.state, sidebar_store.parse({"op": "set_sort", "sort": "recent"}))
        self.sync.push_once(web.T0)
        self.assertEqual([item for item in self.web.items("settings") if item["key"] == web_sync.SIDEBAR_KEY], [])


class GroupLeadTest(UpCase):
    """A group given a lead runs the real steps (app/project/projects.py GROUP_UPGRADE_STEPS): the lead and its card, and a
    first turn only when the owner gave a goal or asked for one."""

    def group(self, **payload):
        from covey.app.web import web_ops

        topic = "ef" * 16
        write_topic(self.state, topic_id=topic, chat_id=UP_CHAT, harness_id="claude", origin={"title": "读完第三章"})
        projects.create(self.state, projects.new_record(chat_id=UP_CHAT, name="读书", project_id=GID, mode=projects.MODE_GROUP))
        project_members.join_topic(self.state, GID, topic, by="owner")
        ops = web_ops.Ops(self.env)
        with mock.patch.object(self.app.runtime.access, "is_owner", return_value=True), \
                mock.patch.object(self.app.runtime.access, "owner_space", return_value=UP_CHAT):
            said = ops.group_upgrade(self.state, UP_CHAT, {"project_key": GID, "op_id": "op-up"}, payload)
        return said, projects.read_record(self.state, GID)

    def test_with_no_goal_the_lead_is_ready_and_nothing_runs(self):
        said, record = self.group()
        self.assertEqual(said, "分组「读书」已开启负责人：负责人已就绪，等你发第一句话")
        self.assertEqual(set(record["steps"]), set(("lead", "card", "receipt")))
        self.assertEqual(self.receipts(GID), [])
        lead = topics.load_topic(self.state, record["lead_topic_id"])
        self.assertEqual(lead["project"], projects.project_field(GID, projects.LEAD))
        self.assertTrue(projects.is_lead_topic(self.state, record["lead_topic_id"], UP_CHAT))

    def test_with_a_goal_the_lead_is_told_the_groups_topics(self):
        said, record = self.group(goal="这周读完", wake=False)
        self.assertEqual(said, "分组「读书」已开启负责人：负责人开始梳理")
        (receipt,) = self.receipts(GID)
        self.assertIn("用户在网页上给分组「读书」开了负责人", receipt["text"])
        self.assertIn("目标：这周读完", receipt["text"])
        self.assertIn("读完第三章", receipt["text"])


class ContainerTest(base.Case):
    """A group is a folder of the owner's topics and no more (core/projects.py managed_place): a project with a lead
    (``base.PID``: its lead and its member ``base.THREAD``, a skill scope and its own 托管) turned into a group keeps none of
    what its lead's side had, and a group's topic is an ordinary one for every reader of that side."""

    def setUp(self):
        super().setUp()
        self.lead_id = self.lead()
        self.thread()
        record = {**projects.new_record(chat_id=CHAT, name="专项", project_id=base.PID), "threads": [base.THREAD],
                  "skills_allow": ["special-skill"],
                  autonomy_scope.FIELD: autonomy_scope.field(autonomy_scope.EXEMPT, 100.0)}
        projects.create(self.state, record)
        projects.create(self.state, projects.new_record(chat_id=CHAT, name="读书", project_id=GID, mode=projects.MODE_GROUP))
        self.topic(GROUPED)
        topics.set_topic_project(self.state, GROUPED, GID, projects.MEMBER)
        projects.add_member(self.state, GID, GROUPED)

    def turn(self):
        """What app/web/web_group_ops.py group_downgrade writes: the project a group, its lead kept as former_lead_topic_id."""
        projects.update(self.state, base.PID, lambda record: record.update(
            mode=projects.MODE_GROUP, former_lead_topic_id=record["lead_topic_id"], lead_topic_id=""))

    def test_a_turn_in_a_group_leaves_no_receipt_library_or_tokens_there(self):
        self.turn()
        for n, (topic, pid) in enumerate(((GROUPED, GID), (base.THREAD, base.PID), (self.lead_id, base.PID)), 1):
            job = write_job(self.state, job_key(f"om_g{n}", n), chat_id=CHAT, topic_id=topic, job_id=n, message_id=f"om_g{n}",
                            status="done", reply_text="读完了第一章", final_reply="读完了第一章", input_tokens=100, output_tokens=50)
            project_loop.after_runner(lambda line: None, self.state, job)
            self.assertEqual(list(project_lead.inbox_dir(self.state, pid).glob("*.json")), [], topic)
            self.assertFalse(projects.read_record(self.state, pid).get("tokens_used"), topic)
            self.assertFalse((projects.folder(self.state) / pid / "result-files").exists(), topic)
        # A consult between a group's topic and the turned project's member spends no project's budget.
        with mock.patch.object(project_loop.turn_source, "of", return_value={"collab": "c1", "ask": "a1"}), \
                mock.patch.object(project_loop.collab_records, "read", return_value={"chat_id": CHAT, "integrator": {"key": GROUPED}}), \
                mock.patch.object(project_loop.collab_records, "ask_of", return_value={"to": base.THREAD}):
            self.assertEqual(project_loop.consult_project(self.state, {}), "")

    def test_a_groups_topic_keeps_its_memory_and_its_answers_as_its_own(self):
        self.turn()
        ctx = SimpleNamespace(state_dir=self.state, topic_id=GROUPED, chat_id=CHAT)
        for topic in (GROUPED, base.THREAD):
            job = SimpleNamespace(topic_id=topic, chat_id=CHAT)
            self.assertIsNone(project_context.member_record(SimpleNamespace(**{**vars(ctx), "topic_id": topic}), job), topic)
            self.assertEqual(memory_collect.place(self.state, topic, "project")[:2], ("topic", topic))
            self.assertEqual((memory_turn.lead_project(self.state, topic), question_dedup.project_of(self.state, topic),
                              memory_search._topic_project(self.state, topic)), ("", "", ""), topic)
        answer = {"token": "0123456789abcdef", "questions": [{"id": "q1", "question": "怎么排？"}],
                  "answers": {"q1": {"answers": ["按时间排"]}}}
        with mock.patch.dict(os.environ, {core_memory.ENV: "1", projects.MEMORY_ENV: "1"}):
            project_context.remember_answer(self.state, GROUPED, answer, owners=True)
        self.assertEqual([row.text for row in memstore.decisions(self.state, "topic", GROUPED, statuses=None)], ["怎么排？→按时间排"])
        self.assertEqual(memstore.decisions(self.state, "project", GID, statuses=None), [])

    def test_with_projects_off_a_members_answer_is_its_own_decision_not_dropped(self):
        answer = {"token": "0123456789abcdef", "questions": [{"id": "q1", "question": "先迁哪年？"}],
                  "answers": {"q1": {"answers": ["2023"]}}}
        with mock.patch.dict(os.environ, {projects.ENV: "0", core_memory.ENV: "1", projects.MEMORY_ENV: "1"}):
            project_context.remember_answer(self.state, base.THREAD, answer, owners=True)
            self.assertEqual(memory_search._topic_project(self.state, base.THREAD), "")
        self.assertEqual([row.text for row in memstore.decisions(self.state, "topic", base.THREAD, statuses=None)], ["先迁哪年？→2023"])
        self.assertEqual(memstore.decisions(self.state, "project", base.PID, statuses=None), [])

    def test_a_turned_group_keeps_no_autonomy_skill_scope_wake_rule_or_note_of_the_project(self):
        self.assertEqual(projects.bound_skills(self.state), ["special-skill"])
        self.turn()
        found = topics.topic_project(self.state, base.THREAD)
        self.assertEqual(autonomy_scope.project_mode(self.state, found), ("", autonomy_scope.INHERIT))
        self.assertEqual(projects.bound_skills(self.state), [])
        self.assertTrue(topic_wake.ordinary(self.state, base.THREAD, CHAT))
        self.assertTrue(topic_wake.ordinary(self.state, GROUPED, CHAT))
        with mock.patch.dict(os.environ, {"COVEY_TOPIC_FIRST": "0"}):  # No 告诉负责人: there is none to tell.
            self.assertNotEqual(Runs.waits_of(SimpleNamespace(state_dir=self.state, topic_id=base.THREAD),
                                              SimpleNamespace(topic_id=base.THREAD, chat_id=CHAT)), prompts.WAIT_LEAD)
        self.assertEqual(collab_checks.participant(self.state, CHAT, base.THREAD).project, "")
        self.assertIsNone(collab_checks.participant(self.state, CHAT, self.lead_id), "the lead it had is no one to ask")
        bound = {"feishu": {"doc_url": "https://example.invalid/docx/x", "doc_token": "x", "doc_title": "总记"}}
        with mock.patch.object(prompts.notes, "note_meta", side_effect=lambda state, scope, key: bound if scope == "project" else {}):
            self.assertEqual(prompts.note_docs_block(self.state, base.THREAD), "")
            self.assertEqual(prompts.note_docs_block(self.state, GROUPED), "")

    def test_a_group_has_no_progress_line_no_project_memory_to_write_and_no_workspace_of_its_own(self):
        write_job(self.state, job_key("om_run", 3), chat_id=CHAT, topic_id=GROUPED, job_id=3, message_id="om_run",
                  status="running")
        with mock.patch.dict(os.environ, {"COVEY_TOPIC_FIRST": "1"}):
            self.assertEqual(project_facts.progress_line(self.state, projects.read_record(self.state, GID), 1e10), {})
        with self.assertRaisesRegex(ValueError, "分组没有专项记忆"):
            web_memory._place(self.state, {"scope": "project", "project_key": GID}, 1)
        self.assertEqual(web_memory._place(self.state, {"scope": "project", "project_key": base.PID}, 1), ("project", base.PID))
        self.assertEqual((butler_knowledge._project_of(self.state, GID), butler_knowledge._project_of(self.state, "读书")), ("", ""))
        with mock.patch.dict(os.environ, {"COVEY_WORKSPACE_GISTS": "1"}):
            where, _ = workspace_gists.scope(self.state, GROUPED, "ws")
            self.assertNotIn("专项", where)

    def test_another_projects_lead_reads_a_groups_topic_whole(self):
        other = "0f9e8d7c6b5a"
        projects.create(self.state, projects.new_record(chat_id=CHAT, name="另一专项", project_id=other))
        records = [{"key": "k1"}]
        self.assertNotIn(GROUPED, butler_tools.hidden_topics(self.state, CHAT, other))
        self.assertEqual(butler_tools.lead_view(SimpleNamespace(state_dir=self.state), CHAT, other, GROUPED, records),
                         (records, None))
        self.turn()  # The lead the turned project had is no one's to ask: it is not sent to project_peer_send.
        with self.assertRaisesRegex(ValueError, "已降为普通分组"):
            butler_tools.lead_view(SimpleNamespace(state_dir=self.state), CHAT, other, self.lead_id, records, from_lead=True)

    def test_the_lead_a_group_had_leads_nothing_and_no_tool_or_message_reaches_it_as_one(self):
        self.turn()
        self.assertFalse(projects.is_lead_topic(self.state, self.lead_id, CHAT))
        self.assertIs(butler.traits_at(self.state, self.lead_id, CHAT).role, butler.ROLE_TOPIC)
        self.assertEqual(butler.kept_role(self.state, self.lead_id, CHAT), butler.ROLE_LEAD, "still sealed as one")
        key = job_key("om_lead", 1)
        write_job(self.state, key, chat_id=CHAT, topic_id=self.lead_id, job_id=1, message_id="om_lead", status="running")
        request = SimpleNamespace(job_key=key)
        env = SimpleNamespace(state_dir=self.state)
        with self.assertRaises(ValueError):
            project_tools.lead(env, request)
        self.assertIsNone(butler_topics.lead_of(env, request))
        self.assertEqual(scheduler_failover.is_scheduler_topic(self.state, self.lead_id, CHAT), (False, ""))
        apps = {"claude": SimpleNamespace(submission=SimpleNamespace(rootless_context=mock.Mock()), harness=SimpleNamespace(context=None))}
        self.assertIsNone(target_resolver.resolve(SimpleNamespace(apps=apps, default="claude"), self.state, CHAT, self.lead_id))
        self.assertEqual(avatars._active_counts(self.state, {base.PID: avatars.POOL[0]}), {}, "no avatar held by a group")


class GroupAgainTest(UpCase):
    """A project turned into a group and given a lead again: the lead it had is taken up with what the owner named this time,
    a goal wakes it with a start of its own (the first one's, read and never archived, is not taken for it), and its card is a
    new one under a key of its own."""

    group = GroupLeadTest.group

    def op(self, name, **payload):
        from covey.app.web import web_ops

        ops = web_ops.Ops(self.env)
        with mock.patch.object(self.app.runtime.access, "is_owner", return_value=True), \
                mock.patch.object(self.app.runtime.access, "owner_space", return_value=UP_CHAT):
            said = getattr(ops, name)(self.state, UP_CHAT, {"project_key": GID, "op_id": f"op-{name}-{time.time()}"}, payload)
        return said, projects.read_record(self.state, GID)

    def opened_and_turned(self):
        """Opened with a goal (its start read by the lead's first turn), its card drawn, then turned into a group and the
        card shrunk to its line: the lead's topic id."""
        said, record = self.group(goal="第一期", wake=True)
        lead = record["lead_topic_id"]
        project_lead.take_receipts(self.state, GID, job_key("om_first", 1))
        self.op("group_downgrade")
        self.writer.tick(self.ctx, time.time() + 5)
        self.assertTrue(projects.read_record(self.state, GID)["card"].get("closed"))
        return lead

    def test_opened_again_with_a_goal_the_lead_is_woken_by_a_new_start_on_the_model_now_named(self):
        lead = self.opened_and_turned()
        voice = type(self.app.voice)
        with mock.patch.object(voice, "key", autospec=True, side_effect=voice.key) as keyed:
            said, record = self.op("group_upgrade", goal="二期重构", wake=True,
                                   lead={"harness": "claude", "model": "claude-sonnet-x", "effort": "high"})
        self.assertEqual(said, "分组「读书」已开启负责人：负责人开始梳理")
        self.assertEqual(record["lead_topic_id"], lead)
        unread = list(project_lead.peek_receipts(self.state, GID))
        self.assertEqual([row["kind"] for row in unread], ["start"])
        self.assertIn("二期重构", unread[0]["text"])
        data = topics.load_topic(self.state, lead)
        self.assertEqual((data["harness_id"], data["model"], data["effort"]), ("claude", "claude-sonnet-x", "high"))
        self.assertEqual(record["card"]["generation"], 1)
        self.assertIn(("project-card", f"{GID}-1"), [call.args[1:] for call in keyed.call_args_list])

    def test_opened_again_on_another_harness_the_lead_is_switched_to_it(self):
        lead = self.opened_and_turned()
        self.env.topics.apps = {**self.env.topics.apps, "codex": self.env.topics.apps["claude"]}
        with mock.patch.object(upgrades.binding, "switch_topic") as switched, \
                mock.patch.object(web_group_ops.lead_harness, "refusal", return_value=""):
            self.op("group_upgrade", lead={"harness": "codex", "model": "gpt-x"})
        (call,) = switched.call_args_list
        self.assertEqual((call.args[1].topic_id, call.args[4], call.args[5]), (lead, "codex", "gpt-x"))
        self.assertFalse(call.kwargs["following"], "named by the owner: the lead's own")

    def test_a_group_opened_again_while_a_look_shrank_its_card_keeps_the_card_its_project_draws(self):
        said, record = self.group()
        self.op("group_downgrade")
        seen = projects.read_record(self.state, GID)  # The cards' look read it as a group ...
        self.op("group_upgrade")  # ... and the owner gave it a lead again before the look wrote the line.
        with mock.patch.object(self.writer, "write") as wrote:
            self.writer.close_group(self.ctx, seen, seen["card"], time.time() + 5)
        wrote.assert_not_called()
        card = projects.read_record(self.state, GID)["card"]
        self.assertFalse(card.get("closed"))
        self.assertEqual(card["card_id"], record["card"]["card_id"])
