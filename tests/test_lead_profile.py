"""负责人资料 (core/projects.py LeadProfile, docs/projects.md 负责人资料与常驻): the five fields in the record's ``leader.profile``,
read and changed by pure functions, an older record read as the defaults; where the name and picture show (the speaker, the
card's row, the report's head, the avatar), the persona in the lead's rules, a standing project not folded away, not made
room with, not folded or merged by 整理专项 and not asked for a goal; the lead's ``project_profile``; and 群里点名负责人
(app/project/lead_mentions.py, COVEY_LEAD_MENTIONS): what a group's message names, and that off, or naming none or two,
nothing changes."""
from __future__ import annotations

import dataclasses
import json
import os
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support.records import write_job

from test_project_lead import CHAT, LEAD, PID, Case, ToolsCase

from covey.app.project import lead_mentions, project_facts, project_lead, project_loop, project_sorter, project_talk, tidy_apply
from covey.app.project import tidy_facts
from covey.cards import ui
from covey.core import avatars, board_read, look, projects
from covey.feishu import avatars as feishu_avatars


def standing(state, pid=PID, **more):
    return projects.save_lead_profile(state, pid, standing=True, **more)


class ProfileRecordTest(unittest.TestCase):
    """The record's ``leader.profile``, as plain functions of a record."""

    def record(self):
        return projects.new_record(chat_id=CHAT, name="发布", project_id=PID, now=1.0)

    def test_a_record_without_a_profile_reads_as_the_defaults(self):
        self.assertEqual(projects.lead_profile(self.record()), projects.NO_PROFILE)
        for leader in ({}, {"kind": "temp"}, {"kind": "temp", "profile": None}, "x", {"profile": "x"}):
            with self.subTest(leader=leader):
                self.assertEqual(projects.lead_profile({"id": PID, "leader": leader}), projects.NO_PROFILE)
        self.assertEqual(projects.lead_profile({"id": PID}), projects.NO_PROFILE)  # A record of an older release.
        self.assertFalse(projects.standing({"id": PID}))
        self.assertEqual(projects.PROFILE_FIELDS, ("name", "avatar", "persona", "scope", "standing"))

    def test_a_change_is_checked_written_in_place_and_all_defaults_write_none(self):
        record = self.record()
        made = projects.set_lead_profile(record, name=" 阿 哲 ", avatar="sea-whale", persona="先核对再派活\n每天看一次",
                                         scope="  发版和回滚 ", standing=True)
        self.assertEqual(made, projects.LeadProfile("阿 哲", "sea-whale", "先核对再派活\n每天看一次", "发版和回滚", True))
        self.assertEqual(record["leader"], {"kind": "temp", "profile": dataclasses.asdict(made)})
        self.assertEqual(projects.lead_profile(record), made)
        projects.set_lead_profile(record, name="")  # Only the field given changes.
        self.assertEqual(projects.lead_profile(record), dataclasses.replace(made, name=""))
        projects.set_lead_profile(record, avatar="", persona="", scope="", standing=False)
        self.assertEqual(record["leader"], {"kind": "temp", "profile": None})

    def test_a_change_it_cannot_take_is_refused_and_changes_nothing(self):
        record = self.record()
        for changes, words in (({"name": "阿" * 21}, "最多 20"), ({"name": "「阿哲」"}, "「」"), ({"name": "阿\n哲"}, "换行"),
                               ({"avatar": "../x.png"}, "头像"), ({"persona": "长" * 1501}, "1500"),
                               ({"scope": "长" * 201}, "200"), ({"standing": "yes"}, "true"), ({"name": 3}, "文字"),
                               ({"title": "x"}, "没有这几项")):
            with self.subTest(changes=changes):
                with self.assertRaises(ValueError) as caught:
                    projects.set_lead_profile(record, **changes)
                self.assertIn(words, str(caught.exception))
        self.assertEqual(record["leader"], {"kind": "temp", "profile": None})

    def test_a_profile_written_by_hand_is_read_as_its_types(self):
        raw = {"name": "阿哲" * 20, "avatar": "x y", "persona": 3, "scope": ["x"], "standing": "true"}
        profile = projects.lead_profile({"leader": {"profile": raw}})
        self.assertEqual(profile, projects.LeadProfile(name="阿哲" * 9 + "阿…", avatar="", persona="", scope="", standing=False))
        self.assertEqual(projects.lead_profile({"leader": {"profile": {"name": "「x」"}}}).name, "")

    def test_saving_for_a_project_that_is_not_there_raises(self):
        import tempfile

        with self.assertRaises(KeyError):
            projects.save_lead_profile(Path(self.enterContext(tempfile.TemporaryDirectory())), PID, name="阿哲")


class WhereItShowsTest(Case):
    """The name and picture where a lead speaks; the persona and standing in its rules and pack."""

    def test_the_speaker_says_the_leads_name_and_the_row_reads_it(self):
        self.assertEqual(look.speaker("lead", name="发布"), "专项「发布」· 负责人")
        self.assertEqual(look.speaker("lead", name="发布", lead="阿哲"), "专项「发布」· 阿哲")
        for who, shown in (("专项「发布」· 负责人", "**发布 · 负责人**"), ("专项「发布」· 阿哲", "**发布 · 阿哲**"),
                           ("专项「a」· b」· 阿哲", "**a」· b · 阿哲**")):
            with self.subTest(who=who):
                row = json.dumps(ui.speaker_row(None, label=who), ensure_ascii=False)
                self.assertIn(shown, row)
        self.assertEqual(ui.role_of("专项「发布」· 阿哲"), "lead")
        self.assertEqual(board_read.speaker_of(self.state, LEAD, CHAT), "专项「迁移账单」· 负责人")
        projects.save_lead_profile(self.state, PID, name="阿哲")
        self.assertEqual(board_read.speaker_of(self.state, LEAD, CHAT), "专项「迁移账单」· 阿哲")
        self.assertEqual(project_facts.facts(self.state, self.reload(), time.time()).lead_name, "阿哲")
        self.assertEqual(project_loop.report_head(self.reload()), "专项「迁移账单」· 阿哲：")
        projects.save_lead_profile(self.state, PID, name="")
        self.assertEqual(project_loop.report_head(self.reload()), "专项「迁移账单」负责人：")

    def test_the_picture_is_the_profiles_when_there_is_one_to_use(self):
        picked = board_read.avatar_of(self.state, LEAD, CHAT)
        self.assertIn(picked, avatars.POOL)
        other = next(name for name in avatars.POOL if name != picked)
        projects.save_lead_profile(self.state, PID, avatar=other)
        self.assertEqual(board_read.avatar_of(self.state, LEAD, CHAT), other)
        projects.save_lead_profile(self.state, PID, avatar="img_v3_abcdEFGH_123")
        self.assertEqual(board_read.avatar_of(self.state, LEAD, CHAT), "img_v3_abcdEFGH_123")
        projects.save_lead_profile(self.state, PID, avatar="no-such-picture")  # The form of a name, no picture of it.
        self.assertEqual(board_read.avatar_of(self.state, LEAD, CHAT), picked)
        self.assertTrue(avatars.choosable("sea-whale") and avatars.choosable("img_v3_abcd"))
        self.assertFalse(avatars.choosable("no-such-picture") or avatars.choosable("img_"))

    def test_an_image_key_is_used_as_it_is_and_not_uploaded(self):
        upload = mock.Mock(return_value="img_uploaded")
        with mock.patch.dict(os.environ, {"COVEY_AVATARS": "1"}):
            self.assertEqual(feishu_avatars.image_key(self.state, "p", "img_v3_abcd", upload=upload), "img_v3_abcd")
        upload.assert_not_called()
        with mock.patch.dict(os.environ, {"COVEY_AVATARS": "0"}):
            self.assertEqual(feishu_avatars.image_key(self.state, "p", "img_v3_abcd", upload=upload), "")  # Pictures off.

    def test_the_rules_carry_the_profile_and_a_lead_without_one_reads_as_before(self):
        before = project_lead.lead_rules(None)
        self.assertNotIn(project_lead.PROFILE_HEAD, before)
        self.assertEqual(project_lead.lead_rules(None, profile=projects.NO_PROFILE), before)
        made = projects.LeadProfile(name="阿哲", persona="说话简短\n先给结论", scope="发版和回滚", standing=True)
        rules = project_lead.lead_rules(None, profile=made)
        layer = rules[rules.index(project_lead.PROFILE_HEAD):]
        for part in ("名字：阿哲", "职责：发版和回滚", project_lead.STANDING_LINE, "人设和工作原则：\n说话简短\n先给结论"):
            self.assertIn(part, layer)
        self.assertLess(rules.index(project_lead.PRACTICE), rules.index(project_lead.PROFILE_HEAD))

    def test_a_standing_projects_pack_does_not_ask_for_a_goal(self):
        projects.update(self.state, PID, lambda record: record.update(goal=""))
        pack = project_lead.state_pack(self.state, self.reload(), "lead-1", full=True)
        self.assertIn("还没用 project_goal 写专项的目标", pack)
        self.assertIn("用户没有写目标", pack)
        standing(self.state)
        pack = project_lead.state_pack(self.state, self.reload(), "lead-2", full=True)
        self.assertNotIn("还没用 project_goal 写专项的目标", pack)
        self.assertIn(project_lead.STANDING_GOAL, pack)


class StandingTest(Case):
    """A standing project is folded neither for being idle nor to make room, nor by 整理专项."""

    def test_the_idle_fold_passes_a_standing_project_by(self):
        loop = SimpleNamespace(behind=lambda: False, unstall=lambda record, state: None, runtime=SimpleNamespace(log=self.logs.append))
        later = NOW_PLUS_MONTH
        project_loop.ProjectLoop.rest(loop, self.reload(), self.state, later)
        self.assertTrue(projects.folded(self.reload()))  # An ordinary one folds away.
        projects.update(self.state, PID, project_loop.reopen)
        standing(self.state)
        project_loop.ProjectLoop.rest(loop, self.reload(), self.state, later + 60 * 86400)
        self.assertEqual(projects.state_of(self.reload()), projects.ACTIVE)

    def test_a_standing_project_is_not_folded_to_make_room(self):
        with mock.patch.object(projects, "MAX_ACTIVE", 1), mock.patch.object(project_loop, "resting", return_value=True):
            standing(self.state)
            room = project_loop.make_room(self.state, now=NOW_PLUS_MONTH)
            self.assertFalse(room.ok)
            self.assertIn("迁移账单", room.words)  # Named for the owner to stop, never folded for him.
            self.assertFalse(project_loop.room_possible(self.state, now=NOW_PLUS_MONTH))
            self.assertEqual(projects.state_of(self.reload()), projects.ACTIVE)
            projects.save_lead_profile(self.state, PID, standing=False)
            self.assertTrue(project_loop.make_room(self.state, now=NOW_PLUS_MONTH).ok)
            self.assertTrue(projects.folded(self.reload()))

    def test_tidy_neither_folds_nor_merges_a_standing_project(self):
        other = projects.create(self.state, projects.new_record(chat_id=CHAT, name="别的", project_id="b1b2c3d4e5f6"))[0]
        said = {"suggestions": [{"kind": "fold", "project": 1, "why": "", "confidence": 0.9},
                                {"kind": "merge", "projects": [2, 1], "why": "", "confidence": 0.9},
                                {"kind": "fold", "project": 2, "why": "", "confidence": 0.9}]}
        kinds = [made["kind"] for made in project_sorter.parse(json.dumps(said), [self.reload(), other], [])]
        self.assertEqual(kinds, ["fold", "merge", "fold"])
        self.assertTrue(tidy_facts.foldable(self.state, PID))
        standing(self.state)
        kept = project_sorter.parse(json.dumps(said), [self.reload(), other], [])
        self.assertEqual([(made["kind"], made["project"]) for made in kept], [("fold", other["id"])])
        self.assertFalse(tidy_facts.foldable(self.state, PID))
        applier = tidy_apply.Applier(SimpleNamespace(log=self.logs.append), None, None, SimpleNamespace())
        ctx = SimpleNamespace(state_dir=self.state)
        ok, words = applier.apply(ctx, CHAT, {"kind": "fold", "project": PID})  # A proposal sent before it was made standing.
        self.assertFalse(ok)
        self.assertIn("常驻", words)
        ok, words = applier.apply(ctx, CHAT, {"kind": "merge", "project": other["id"], "projects": [other["id"], PID]})
        self.assertFalse(ok)
        self.assertIn("「迁移账单」", words)
        applier.fold(self.state, PID)
        self.assertEqual(projects.state_of(self.reload()), projects.ACTIVE)
        self.assertEqual(projects.state_of(projects.read_record(self.state, other["id"])), projects.ACTIVE)


NOW_PLUS_MONTH = 1_800_000_000.0 + 30 * 86400


class ProfileToolTest(ToolsCase):
    """The lead's project_profile: the owner's words change it, a wake-up turn without him does not."""

    def setUp(self):
        super().setUp()
        write_job(self.state, "owner-job", topic_id=LEAD, chat_id=CHAT, job_id=2, status="running", message_id="om_owner_1",
                  user_text="你以后叫阿哲，常驻")

    def test_the_owners_turn_changes_the_profile_and_reading_it_changes_nothing(self):
        shown = self.execute("owner-job")
        self.assertEqual(shown["data"]["profile"], dataclasses.asdict(projects.NO_PROFILE))
        self.assertIn("名字：默认", shown["text"])
        done = self.execute("owner-job", name="阿哲", standing=True, avatar="sea-whale")
        self.assertTrue(done["ok"], done)
        self.assertEqual(projects.lead_profile(self.reload()), projects.LeadProfile(name="阿哲", avatar="sea-whale", standing=True))
        self.assertIn("常驻：是", done["text"])

    def test_a_wake_up_turn_and_a_picture_there_is_not_are_refused(self):
        answer = self.execute("lead-job", name="阿哲")  # lead-job is a wake-up's (lead-…).
        self.assertFalse(answer["ok"])
        self.assertIn("自动唤醒", answer["text"])
        self.assertEqual(projects.lead_profile(self.reload()), projects.NO_PROFILE)
        answer = self.execute("owner-job", avatar="no-such-picture")
        self.assertFalse(answer["ok"])
        self.assertIn("sea-whale", answer["text"])

    def execute(self, job, **args):
        """project_profile as the MCP server's call runs it (its refusals the model's words)."""
        from covey.app.butler import butler_tools
        from covey.app.butler.butler_tools import ButlerTools
        from covey.core.butler_requests import Request

        return ButlerTools(self.env, butler_tools.TOOLS).execute(Request(f"r{next(self.ids)}", "project_profile", args, job, 0.0))


class LeadMentionsWordsTest(unittest.TestCase):
    """What a group's message names, as plain functions."""

    def records(self):
        one = projects.new_record(chat_id=CHAT, name="发布", project_id="a1a1a1a1a1a1")
        projects.set_lead_profile(one, name="阿哲")
        two = projects.new_record(chat_id=CHAT, name="发布系统", project_id="b2b2b2b2b2b2")
        return [one, two]

    def named(self, text, mentions=()):
        found = lead_mentions.named(lead_mentions.addressed(text, mentions), self.records())
        return found["id"] if found else None

    def test_a_name_at_the_start_or_after_an_at_names_its_lead(self):
        for text in ("阿哲，看下这个", "阿哲 看下", "阿哲", "@阿哲 看下", "看下这个 @阿哲", "发布负责人：看下", "发布, 看下",
                     "  阿哲:看下", "＠阿哲 看下"):
            with self.subTest(text=text):
                self.assertEqual(self.named(text), "a1a1a1a1a1a1")
        self.assertEqual(self.named("发布系统，看下"), "b2b2b2b2b2b2")  # The longer name, not 发布 run on.

    def test_what_names_no_lead_or_two_names_none(self):
        for text in ("阿哲帮我看下", "看下阿哲那边", "发布会的事", "```\n阿哲，看下\n```", "`阿哲` 看下", "> 阿哲，看下\n普通的话",
                     "阿哲哥，看下", "阿哲，@发布系统 一起看下", ""):
            with self.subTest(text=text):
                self.assertIsNone(self.named(text))
        self.assertIsNone(self.named("@阿哲 看下", [{"name": "阿哲"}]))  # A person named 阿哲 the owner @-ed.
        self.assertEqual(self.named("> 引用\n阿哲，看下"), "a1a1a1a1a1a1")  # Only the quoted line is passed over.

    def test_only_a_live_projects_lead_is_named(self):
        one, two = self.records()
        for state, reason, named in ((projects.ACTIVE, "", True), (projects.PAUSED, projects.IDLE, True),
                                     (projects.PAUSED, projects.OWNER_STOP, False), (projects.DONE, "", False)):
            with self.subTest(state=state, reason=reason):
                found = lead_mentions.named("阿哲，看下", [{**one, "state": state, "state_reason": reason}, two])
                self.assertEqual(found is not None, named)
        self.assertEqual(lead_mentions.names_of(one), ("阿哲", "发布", "发布负责人"))
        self.assertEqual(lead_mentions.lead_words(one), "专项「发布」的负责人阿哲")


class LeadMentionsTakeTest(unittest.TestCase):
    """LeadMentions.take: off, or not the owner's top-level group message, nothing; on, the one lead named gets it."""

    def setUp(self):
        import tempfile

        self.state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.dict(os.environ, {projects.ENV: "1", lead_mentions.SWITCH: "1"}))
        record = projects.new_record(chat_id="oc_owner_dm", name="发布", project_id="a1a1a1a1a1a1")
        projects.set_lead_profile(record, name="阿哲")
        self.record = projects.create(self.state, record)[0]
        self.sent = mock.Mock()
        access = SimpleNamespace(proxy_chat=lambda chat: False, owner_chat=lambda: "oc_owner_dm")
        voice = SimpleNamespace(key=lambda tag, value: f"{tag}:{value}", safe_key=lambda value: value)
        env = SimpleNamespace(runtime=SimpleNamespace(access=access, log=mock.Mock()), messenger=SimpleNamespace(send_message=self.sent),
                              voice=voice, state_dir=self.state, topics=None)
        self.mentions = lead_mentions.LeadMentions(env)
        self.ctx = SimpleNamespace(state_dir=self.state, profile="p")
        self.owner = SimpleNamespace(owner=True, group=True)

    def event(self, text="阿哲，看下这个", **more):
        return {"chat_id": "oc_team", "message_id": "om_g1", "message_type": "text", "content": text, "chat_type": "group",
                **more}

    def take(self, event=None, admitted=None, how=project_talk.QUEUED):
        handed = project_talk.Handed(how, "忙" if how == project_talk.REFUSED else "")
        with mock.patch.object(project_talk, "hand_over", return_value=handed) as hand:
            taken = self.mentions.take(self.ctx, event or self.event(), admitted or self.owner)
        return taken, hand

    def test_off_nothing_is_read_and_the_message_goes_on(self):
        with mock.patch.dict(os.environ, {lead_mentions.SWITCH: "0"}), mock.patch.object(projects, "records") as read:
            taken, hand = self.take()
        self.assertFalse(taken)
        read.assert_not_called()
        hand.assert_not_called()

    def test_what_is_not_the_owners_top_level_group_text_goes_on(self):
        for event, admitted in ((self.event(), SimpleNamespace(owner=False, group=True)),
                                (self.event(), SimpleNamespace(owner=True, group=False)),
                                (self.event(thread_id="omt_1"), None), (self.event(parent_id="om_0"), None),
                                (self.event(root_id="om_0"), None), (self.event(message_type="image"), None),
                                (self.event("发布会的事"), None)):
            with self.subTest(event=event, admitted=admitted):
                taken, hand = self.take(event, admitted)
                self.assertFalse(taken)
                hand.assert_not_called()

    def test_the_named_lead_gets_the_owners_words_and_the_group_one_line(self):
        taken, hand = self.take()
        self.assertTrue(taken)
        (env, record, text, mid, origin, prompt), _ = hand.call_args
        self.assertEqual((record["id"], text, mid), ("a1a1a1a1a1a1", "阿哲，看下这个", "talk-om_g1"))
        self.assertEqual((origin["kind"], origin["origin"]), ("owner", {"message_id": "om_g1"}))
        self.assertIn("私聊里", prompt)
        self.assertIn("> 阿哲，看下这个", prompt)
        [(args, kwargs)] = self.sent.call_args_list
        self.assertEqual(args[1:3], ("oc_team", "已转给专项「发布」的负责人阿哲，它在私聊里回你。"))
        self.assertEqual(kwargs["reply_to_message_id"], "om_g1")

    def test_in_the_projects_own_chat_no_line_is_needed_and_a_refusal_is_said(self):
        taken, _ = self.take(self.event(chat_id="oc_owner_dm"))
        self.assertTrue(taken)
        self.sent.assert_not_called()
        taken, _ = self.take(self.event(message_id="om_g2"), how=project_talk.REFUSED)
        self.assertTrue(taken)
        self.assertIn("没有转给专项「发布」的负责人阿哲：忙", self.sent.call_args[0][2])

    def test_nothing_sent_means_the_message_goes_on_as_before(self):
        for how in (project_talk.MISSING, project_talk.UNCONFIRMED):
            with self.subTest(how=how):
                taken, _ = self.take(how=how)
                self.assertFalse(taken)
        self.sent.assert_not_called()


if __name__ == "__main__":
    unittest.main()
