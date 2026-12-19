"""分组 (core/projects.py MODE_GROUP, docs/projects.md 分组): a group is the owner's folder of topics with no lead, kept in the
projects folder beside the projects. Every reader of the leads' side sees only the projects with a lead (``is_managed``):
a group's topic is an ordinary topic in Feishu, on the board, in the butler's lists and in the feeds. The page makes a
group (``group_create``), gives it a lead and takes it away (``group_upgrade``, ``group_downgrade``), dissolves it
(``group_dissolve``) and keeps the sidebar's order across devices (``sidebar_prefs``, core/sidebar_store.py)."""
from __future__ import annotations

import os
from types import SimpleNamespace
from unittest import mock

from support.records import write_topic

from covey.app.butler import butler_tools
from covey.app.project import project_loop, project_members
from covey.app.web import web_group_ops
from covey.app.web.web_settings import page_ops
from covey.core import butler, placement, projects, sidebar_store, topics, web_sync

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

    def send(self, kind, *, topic="", project="", **payload):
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
        self.assertAlmostEqual(record["undo"]["until"] - record["undo"]["at"], 7 * 86400, delta=1)
        self.assertFalse(projects.is_member_topic(self.state, web.TOPIC))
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
        self.assertNotIn("undo", record)
        self.assertTrue(projects.is_member_topic(self.state, web.TOPIC))

    def test_no_room_for_a_lead_leaves_the_group_as_it_was(self):
        self.topic()
        self.send("group_create", name="读书", topic_keys=[web.TOPIC])
        gid = web_group_ops.group_id(f"op-group-{self.seq}")
        self.env.topics.apps = {"claude": self.app}
        with mock.patch.object(web_group_ops.binding_switch, "runs_lead", return_value=True), \
                mock.patch.object(project_loop, "make_room", return_value=SimpleNamespace(ok=False, words="同时在做的专项满了")):
            self.assertEqual(self.send("group_upgrade", project=gid), ("failed", "同时在做的专项满了；这次没开负责人，分组照旧"))
        self.assertTrue(projects.is_group(projects.read_record(self.state, gid)))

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
