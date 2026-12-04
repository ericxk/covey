"""讨论组 and the leads' profiles on the web page (docs/web.md 数据约定 v66, app/web/web_discussions.py): the list and a discussion's
timeline as the page reads them (the owner's and the members' messages merged in order, each person's message with its 认领 and the
接力 that answers it, each reply with its member's name, picture and leg), the project item's ``lead_profile``, the operations
(project_create, lead_profile_set, discuss_*) as Ops.run does them, which of them the page is offered, and the push of the items
(only to a page that says v66, a removed discussion's taken back)."""
from __future__ import annotations

import os
from types import SimpleNamespace
from unittest import mock

from covey.app.discussions import engine
from covey.app.project.projects import Projects
from covey.app.web import web_discussions, web_settings
from covey.app.web.web_collect import Collector
from covey.core import baton as chains
from covey.core import discussion_claim as claim
from covey.core import discussions, projects, web_sync

from test_web_sync import CHAT, T0, WebCase

ON = {discussions.SWITCH: "1"}


class Hub:
    """The Bridge's ``discussions`` part as the page's operations call it: what it was asked (app/discussions/engine.py has the rest)."""

    def __init__(self, case):
        self.case, self.calls, self.heard = case, [], engine.RULED

    def create(self, ctx, *, title, chat, members, host=""):
        self.calls.append(("create", title, chat, tuple(members), host))
        return discussions.create(self.case.state, title=title, chat_id=chat, members=members, host=host, now=T0)

    def rename(self, ctx, discussion_id, title):
        self.calls.append(("rename", discussion_id, title))

    def set_members(self, ctx, discussion_id, members):
        self.calls.append(("members", discussion_id, tuple(members)))

    def set_host(self, ctx, discussion_id, member):
        self.calls.append(("host", discussion_id, member))

    def stop(self, ctx, discussion_id):
        self.calls.append(("stop", discussion_id))

    def resume(self, ctx, discussion_id):
        self.calls.append(("resume", discussion_id))

    def remove(self, ctx, discussion_id):
        self.calls.append(("remove", discussion_id))

    def hear(self, ctx, discussion_id, message):
        self.calls.append(("hear", discussion_id, message))
        claim.keep(self.case.state, discussion_id, claim.Decision(message.message_id, message.mentions or (self.case.a,), claim.RULE,
                                                                   claim.MENTIONED if message.mentions else claim.ONLY_ONE, at=T0))
        return self.heard

    def reassign(self, ctx, discussion_id, message_id, member):
        self.calls.append(("reassign", discussion_id, message_id, member))
        if message_id == "missing":
            raise KeyError(message_id)

    def stop_chain(self, ctx, scope, chat=""):
        self.calls.append(("stop_chain", scope, chat))
        return 1


class Case(WebCase):
    def setUp(self):
        super().setUp()
        patch = mock.patch.dict(os.environ, {**ON, "COVEY_PROJECTS": "1"})
        patch.start()
        self.addCleanup(patch.stop)
        self.a = self.project("网关", profile={"name": "小网", "scope": "网关与部署", "avatar": "G-3", "standing": True})
        self.b = self.project("网页")
        self.hub = Hub(self)
        self.env.discussions = self.hub
        self.runtime.access.is_owner = lambda open_id: open_id == "ou_owner"
        self.sync.ops.collab_ctx = lambda state, chat, topic="": SimpleNamespace(state_dir=state)

    def project(self, name, profile=None):
        record = projects.new_record(chat_id=CHAT, name=name, goal=f"{name}的目标", now=T0)
        if profile is not None:
            record["leader"] = {"kind": "temp", "profile": profile}
        projects.create(self.state, record)
        return record["id"]

    def run_op(self, kind, op_id, project="", **payload):
        self.web.op(kind, len(self.web.outbox) + 1, op_id, "", project, **payload)
        self.sync.inbox_once()
        return self.web.acks[-1]["state"], self.web.acks[-1]["message"]


class ViewTest(Case):
    def test_the_timeline_merges_the_messages_with_each_one_s_claim_chain_and_leg(self):
        made = discussions.create(self.state, title="周会", chat_id=CHAT, members=[self.a, self.b, "butler"], now=T0)
        discussions.note(self.state, made.id, message_id="web-1", speaker=discussions.OWNER, who="ou_owner", name="用户",
                         text="网关和网页一起看看", now=T0 + 1)
        claim.keep(self.state, made.id, claim.Decision("web-1", (self.a, self.b), claim.RULE, claim.MENTIONED, at=T0 + 1))
        chain = chains.new(made.id, chat_id=CHAT, root="web-1", sender="ou_owner", words="x", order=(self.a, self.b), owner=True, now=T0)
        chain = chains.with_leg(chain, self.a, hop=False, now=T0 + 2)
        chains.change(self.state, made.id, lambda kept: [*kept, chain])
        leg = chain.legs[0].message_id
        discussions.note(self.state, made.id, message_id=f"{leg}-said", speaker=discussions.MEMBER, who=self.a, name="小网",
                         text="网关这边没问题", now=T0 + 3)
        discussions.note(self.state, made.id, message_id="web-2", speaker=discussions.OWNER, name="用户", text="谁来收个尾", now=T0 + 4)
        claim.keep(self.state, made.id, claim.Decision("web-2", (self.b,), claim.ROUTER, reason="网页的事", confidence=0.8, at=T0 + 4))
        claim.reassign(self.state, made.id, "web-2", "butler", now=T0 + 5)
        view = web_discussions.view(self.state, CHAT, made)
        lines = view["timeline"]
        self.assertEqual([line["seq"] for line in lines], [1, 2, 3])
        first, reply, second = lines
        self.assertEqual((first["claim"]["members"], first["claim"]["by"], first["chain"]), ([self.a, self.b], "rule", chain.id))
        self.assertEqual((reply["speaker"], reply["name"], reply["avatar"], reply["leg"]),
                         ("member", "小网", "G-3", {"chain": chain.id, "index": 0, "hop": False, "state": "queued"}))
        self.assertEqual((second["claim"]["by"], second["claim"]["members"], second["claim"]["previous"][0]["confidence"]),
                         ("reassigned", ["butler"], 0.8))
        self.assertEqual(second["claim"]["previous"][0]["by"], "router")
        self.assertEqual(view["chains"][0]["order"], [self.a, self.b])
        self.assertEqual(view["round"]["limits"], {"hops": 3, "per_member": 2, "per_round": 6})
        members = {row["key"]: row for row in view["discussion"]["members"]}
        self.assertEqual((members[self.a]["name"], members[self.a]["standing"], members[self.a]["project"]), ("小网", True, "网关"))
        self.assertEqual((members["butler"]["name"], members["butler"]["avatar"]), ("管家", "butler"))
        self.assertTrue(members[self.b]["avatar"])  # The project's own picture (core/avatars.py lead_name), as its cards have.

    def test_the_timeline_keeps_the_newest_within_its_bounds_and_counts_the_rest(self):
        made = discussions.create(self.state, title="周会", chat_id=CHAT, members=[self.a], now=T0)
        for n in range(5):
            discussions.note(self.state, made.id, message_id=f"web-{n}", speaker=discussions.OWNER, text="字" * 100, now=T0 + n)
        with mock.patch.object(web_discussions, "TIMELINE_ROWS", 3):
            view = web_discussions.view(self.state, CHAT, made)
        self.assertEqual(([line["seq"] for line in view["timeline"]], view["omitted"]), ([3, 4, 5], 2))
        with mock.patch.object(web_discussions, "TIMELINE_BYTES", 650):
            view = web_discussions.view(self.state, CHAT, made)
        self.assertEqual(([line["seq"] for line in view["timeline"]], view["omitted"]), ([4, 5], 3))

    def test_the_list_has_the_switches_the_members_to_pick_and_each_discussion(self):
        made = discussions.create(self.state, title="周会", chat_id=CHAT, members=[self.a], now=T0)
        discussions.note(self.state, made.id, message_id="web-1", speaker=discussions.OWNER, name="用户", text="早" * 100, now=T0)
        data = web_discussions.listing(self.state, CHAT)
        self.assertEqual((data["on"], data["baton"]), (True, False))
        keys = [row["key"] for row in data["candidates"]]
        self.assertEqual(keys[0], "butler")
        self.assertLessEqual({self.a, self.b}, set(keys))
        self.assertEqual([row["id"] for row in data["items"]], [made.id])
        self.assertEqual(len(data["items"][0]["last"]["text"]), web_discussions.LAST_CHARS)
        self.assertEqual(data["room"]["chains"], [])
        self.assertEqual(set(web_discussions.built(self.state, CHAT)), {web_sync.DISCUSSIONS_KEY, f"discussion:{made.id}"})

    def test_the_project_item_carries_the_lead_s_profile_and_its_chosen_picture(self):
        records = [projects.read_record(self.state, self.a), projects.read_record(self.state, self.b)]
        items = {item["key"]: item["data"] for item in Collector(self.env, None, self.logs.append).project_items(self.state, CHAT, records)}
        self.assertEqual(items[self.a]["lead_profile"], {"name": "小网", "avatar": "G-3", "persona": "", "scope": "网关与部署",
                                                         "standing": True})
        self.assertEqual(items[self.a]["avatar"], "G-3")
        self.assertEqual(items[self.b]["lead_profile"], {"name": "", "avatar": "", "persona": "", "scope": "", "standing": False})
        self.assertNotIn("avatar", items[self.b])  # The push gives it the one core/avatars.py keeps (app/web/web_sync.py).


class OpsTest(Case):
    def test_discuss_create_update_remove_go_to_the_engine_checked(self):
        state, message = self.run_op("discuss_create", "op-1", title="周会", members=[self.a, "butler"])
        self.assertEqual(state, "done")
        self.assertTrue(message.startswith("已建讨论组「周会」：小网、管家，牵头人 小网"), message)
        made = discussions.listed(self.state, CHAT)[0]
        self.assertEqual(self.run_op("discuss_update", "op-2", discussion=made.id, title="新名", members=[self.b, self.a],
                                     host=self.b, state="stopped"), ("done", "讨论组改了成员、换了牵头人、改了名、暂停了"))
        self.assertEqual([call[0] for call in self.hub.calls[1:]], ["members", "host", "rename", "stop"])
        self.assertEqual(self.run_op("discuss_update", "op-3", discussion=made.id), ("failed", "没有要改的"))
        before = len(self.hub.calls)  # Every field is checked before the first is done: a refusal changes nothing.
        self.assertEqual(self.run_op("discuss_update", "op-4", discussion=made.id, title="又一个名", state="paused"),
                         ("failed", "state 要是 active 或 stopped"))
        self.assertEqual(self.run_op("discuss_update", "op-4b", discussion=made.id, title="又一个名", host=self.b),
                         ("failed", "牵头人要是这个讨论组的成员"))
        self.assertEqual(len(self.hub.calls), before)
        self.assertEqual(self.run_op("discuss_remove", "op-5", discussion="f" * 16)[0], "failed")
        self.assertEqual(self.run_op("discuss_remove", "op-6", discussion=made.id)[0], "done")
        self.assertEqual(self.hub.calls[-1], ("remove", made.id))

    def test_discuss_say_hears_the_owner_s_words_with_mentions_a_quote_and_says_who_took_them(self):
        made = discussions.create(self.state, title="周会", chat_id=CHAT, members=[self.a, self.b], now=T0)
        discussions.note(self.state, made.id, message_id="baton-x-0-said", speaker=discussions.MEMBER, who=self.b, name="网页", text="好")
        self.assertEqual(self.run_op("discuss_say", "op-7", discussion=made.id, text="都看看", mentions=[self.b, self.a]),
                         ("done", "已交给 网页、小网，依次接手"))
        message = self.hub.calls[-1][2]
        self.assertEqual((message.message_id, message.speaker, message.sender, message.mentions, message.name),
                         ("web-op-7", discussions.OWNER, "ou_owner", (self.b, self.a), "用户"))
        self.assertEqual(self.run_op("discuss_say", "op-8", discussion=made.id, text="接着说", quote={"message_id": "baton-x-0-said"}),
                         ("done", "已交给 小网"))
        self.assertEqual(self.hub.calls[-1][2].quote_of, self.b)
        self.assertEqual(self.run_op("discuss_say", "op-9", discussion=made.id, text="x", mentions=["butler"])[0], "failed")
        self.assertEqual(self.run_op("discuss_say", "op-10", discussion=made.id, text="x", quote={"message_id": "nope"}),
                         ("failed", "找不到被引用的那条消息"))
        self.hub.heard = engine.ROUTING
        self.assertEqual(self.run_op("discuss_say", "op-11", discussion=made.id, text="谁来"), ("done", "在判断由谁接"))

    def test_discuss_reassign_and_stop(self):
        made = discussions.create(self.state, title="周会", chat_id=CHAT, members=[self.a, self.b], now=T0)
        self.assertEqual(self.run_op("discuss_reassign", "op-12", discussion=made.id, message_id="web-1", member=self.b),
                         ("done", "已改派给 网页"))
        self.assertEqual(self.run_op("discuss_reassign", "op-13", discussion=made.id, message_id="missing", member=self.b),
                         ("failed", "这条消息还没有认领记录，不能改派"))
        self.assertEqual(self.run_op("discuss_reassign", "op-14", discussion=made.id, message_id="web-1", member="butler")[0], "failed")
        self.assertEqual(self.run_op("discuss_stop", "op-15", discussion=made.id), ("done", "已停下 1 条接力"))
        self.assertEqual(self.hub.calls[-1], ("stop_chain", made.id, ""))
        self.assertEqual(self.run_op("discuss_stop", "op-16", room=True), ("done", "已停下 1 条接力"))
        self.assertEqual(self.hub.calls[-1][2], CHAT)

    def test_only_the_bot_s_user_may_make_a_project_or_use_a_discussion(self):
        made = discussions.create(self.state, title="周会", chat_id=CHAT, members=[self.a], now=T0)
        self.runtime.access.is_owner = lambda open_id: False
        self.assertEqual(self.run_op("discuss_stop", "op-30", discussion=made.id), ("failed", "只有机器人的使用者能用讨论组"))
        self.assertEqual(self.run_op("discuss_create", "op-31", members=[self.a]), ("failed", "只有机器人的使用者能建讨论组"))
        self.assertEqual(self.run_op("project_create", "op-32", name="x"), ("failed", "只有机器人的使用者能建专项"))
        self.assertEqual(self.hub.calls, [])

    def test_off_every_discussion_operation_fails_saying_so(self):
        with mock.patch.dict(os.environ, {discussions.SWITCH: ""}):
            state, message = self.run_op("discuss_create", "op-17", members=[self.a])
        self.assertEqual(state, "failed")
        self.assertIn("COVEY_DISCUSSIONS=1", message)
        other = discussions.create(self.state, title="别处", chat_id="oc_other", members=[self.a], now=T0)
        self.assertEqual(self.run_op("discuss_stop", "op-18", discussion=other.id),
                         ("failed", "找不到这个讨论组，或它不在你的私聊里"))

    def test_lead_profile_set_changes_the_profile_and_refuses_a_bad_one(self):
        self.assertEqual(self.run_op("lead_profile_set", "op-19", project=self.b, profile={"name": "小页", "standing": True}),
                         ("done", "已保存负责人资料"))
        self.assertEqual(projects.lead_profile(projects.read_record(self.state, self.b)).name, "小页")
        self.assertEqual(self.run_op("lead_profile_set", "op-20", project=self.b, profile={"avatar": "nope-not-a-picture"})[1],
                         "头像要是内置头像（G-1 这类名字）或飞书图片 key")
        self.assertEqual(self.run_op("lead_profile_set", "op-21", project=self.b, profile={"name": "「坏」"})[1], "名字里不能有「」或换行")
        self.assertEqual(self.run_op("lead_profile_set", "op-22", project=self.b, profile={})[1], "没有要改的负责人资料")

    def test_project_create_makes_a_project_with_its_profile_once_an_operation(self):
        made = []

        def open_custom(**fields):
            made.append(fields)
            return self.a
        self.env.projects = SimpleNamespace(open_custom=open_custom)
        state, message = self.run_op("project_create", "op-23", name="网关", goal="把网关做稳", profile={"name": "小网", "standing": True})
        self.assertEqual((state, message), ("done", "已建专项「网关」，负责人「小网」：专项卡发到私聊，负责人会接着办"))
        self.assertEqual(made, [{"chat": CHAT, "name": "网关", "goal": "把网关做稳", "profile": {"name": "小网", "standing": True},
                                 "key": "op-23"}])
        self.assertEqual(self.run_op("project_create", "op-24", name=" ")[1], "专项要有名字")
        self.env.projects = SimpleNamespace(open_custom=lambda **fields: "")
        self.assertIn("开满", self.run_op("project_create", "op-25", name="再一个")[1])


class OpenCustomTest(Case):
    def test_a_web_project_is_a_direct_start_with_the_profile_and_a_bad_profile_makes_nothing(self):
        env = SimpleNamespace(state_dir=self.state, runtime=self.runtime)
        builder, before = Projects(env), len(projects.records(self.state, CHAT))
        with mock.patch.object(Projects, "advance", return_value=True), \
                mock.patch("covey.app.project.project_loop.make_room", return_value=SimpleNamespace(ok=True)):
            pid = builder.open_custom(chat=CHAT, name="新专项", goal="", profile={"name": "阿新", "standing": True}, key="op-1")
            self.assertEqual(builder.open_custom(chat=CHAT, name="新专项", goal="", profile={}, key="op-1"), pid)  # Found again.
            with self.assertRaises(ValueError):
                builder.open_custom(chat=CHAT, name="坏", goal="", profile={"name": "「坏」"}, key="op-2")
        record = projects.read_record(self.state, pid)
        self.assertEqual((record["origin"]["kind"], record["name_by"]), ("web", "owner"))
        self.assertIn("用户没写目标", record["origin"]["text"])
        self.assertEqual(projects.lead_profile(record), projects.LeadProfile(name="阿新", standing=True))
        from covey.app.project import projects as flow
        self.assertEqual(flow.steps_of(record), flow.START_STEPS)
        self.assertEqual(len(projects.records(self.state, CHAT)), before + 1)  # The bad one made nothing.


class OfferedTest(Case):
    def test_the_page_is_offered_the_operations_whose_switches_are_on(self):
        on = set(web_settings.page_ops(self.state))
        self.assertTrue({"project_create", "lead_profile_set", *web_sync.DISCUSSION_KINDS} <= on)
        with mock.patch.dict(os.environ, {discussions.SWITCH: "", "COVEY_BATON": "", "COVEY_PROJECTS": "0"}):
            off = set(web_settings.page_ops(self.state))
        self.assertFalse({"project_create", "lead_profile_set", *web_sync.DISCUSSION_KINDS} & off)
        with mock.patch.dict(os.environ, {discussions.SWITCH: "", "COVEY_BATON": "1"}):
            self.assertEqual(set(web_settings.page_ops(self.state)) & set(web_sync.DISCUSSION_KINDS), {"discuss_stop"})

    def test_the_settings_say_the_switches_and_the_claim_model(self):
        with mock.patch.dict(os.environ, {"COVEY_BATON": "1", "COVEY_CLAIM_MODEL": "claude:haiku,codex:gpt-mini"}):
            found = web_discussions.switches(["claude", "codex", "agy"])
        self.assertEqual((found["on"], found["baton"], found["lead_mentions"]), (True, True, False))
        self.assertEqual(found["claim_model"], {"env": "COVEY_CLAIM_MODEL", "set": "claude:haiku,codex:gpt-mini",
                                                "models": {"claude": "haiku", "codex": "gpt-mini", "agy": ""}, "editable": False})


class PushTest(Case):
    def keys(self):
        return [item["key"] for item in self.web.items("settings")]

    def test_only_to_a_page_that_says_v66_and_a_removed_discussion_is_taken_back(self):
        made = discussions.create(self.state, title="周会", chat_id=CHAT, members=[self.a], now=T0)
        self.assertEqual(self.sync.push_discussions(CHAT, full=True), 0)  # The page has not said its contract: an older one.
        self.sync.page_contract = 65
        self.assertEqual(self.sync.push_discussions(CHAT, full=True), 0)
        self.sync.page_contract = 66
        self.assertEqual(self.sync.push_discussions(CHAT, full=True), 2)
        self.assertEqual(sorted(self.keys()), sorted([web_sync.DISCUSSIONS_KEY, f"discussion:{made.id}"]))
        self.assertEqual(self.sync.push_discussions(CHAT), 0)  # Nothing moved.
        discussions.note(self.state, made.id, message_id="web-1", speaker=discussions.OWNER, text="早")
        self.assertEqual(self.sync.push_discussions(CHAT), 2)  # Its timeline, and the list's last line.
        discussions.remove(self.state, made.id)
        self.sync.push_discussions(CHAT)
        deleted = [row for batch in self.web.upserts for row in batch["deleted"]]
        self.assertEqual(deleted, [{"type": "settings", "key": f"discussion:{made.id}"}])

    def test_nothing_while_both_switches_are_off_and_none_was_pushed(self):
        self.sync.page_contract = 66
        with mock.patch.dict(os.environ, {discussions.SWITCH: "", "COVEY_BATON": ""}):
            self.assertEqual(self.sync.push_discussions(CHAT, full=True), 0)
        self.assertEqual(self.keys(), [])
