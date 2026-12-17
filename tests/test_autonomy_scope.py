"""托管范围 (core/autonomy_scope.py, docs/usage.md 托管范围): the five layers a topic's 托管 comes from, a project's and a
topic's own setting stored and listed, a level of their own that a window only lowers, the watcher dropping or stamping again
as a setting moves, the turn told at its level (a light topic's too), the page's operations and items of data contract v102,
the 专项卡's tag and its 暂停托管 / 改回跟随全局, and the two small mends of the phase before (a stamp of a window that ended and
opened again, the older busy wait)."""
from __future__ import annotations

import dataclasses
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app.panels.night_auto_advance import NightAutoAdvance
from covey.app.answers import AUTO, AnswerBy
from covey.app.project import project_clicks, project_facts
from covey.app.web.web_collect import project_autonomy
from covey.cards import project_card
from covey.core import autonomy_scope as scope, butler, butler_settings, checkpoint, night_auto_advance as night, projects
from covey.core import topics, turn_source, web_sync
from covey.core.butler_settings import ALL_EXCEPT, ALLOWLIST, Autonomy
from covey.core.state import read_object, write_json
from covey.core.topics import load_topic, set_topic_project
from support.clock import answers_at
from support.records import write_topic
from support.world import QuestionFixture
from test_autonomy_v2 import EVERY_DAY, MON_DAY, at, edited, question, schedule, v2
from test_web_settings import SettingsCase
from test_web_groups import GTOPIC, GroupCase
from test_web_sync import CHAT, T0, TOPIC, WebCase

EVERYONE = Autonomy(scope_mode=ALL_EXCEPT, default_level="standard")
PICKED = Autonomy(scope_mode=ALLOWLIST, default_level="light")
PID, OTHER = "proj0001aaaa", "proj0002bbbb"
MEMBER, LONE = "ab" * 16, "cd" * 16


def said(found):
    return found.level, found.source, found.explicit, found.why


class ResolveTest(unittest.TestCase):
    def test_the_first_layer_that_says_wins(self):
        cases = {
            "follows the global": (EVERYONE, {}, ("standard", scope.GLOBAL, False, "")),
            "only picked, none": (PICKED, {}, ("", scope.GLOBAL, False, scope.NOT_PICKED)),
            "topic stopped over a project's trust": (EVERYONE, dict(topic_mode="manual", project_mode="trust"),
                                                     ("", scope.TOPIC, True, scope.TOPIC_EXEMPT)),
            "topic picked under a stopped project": (PICKED, dict(topic_mode="light", project_mode="manual"),
                                                     ("light", scope.TOPIC, True, "")),
            "project stopped": (EVERYONE, dict(project_mode="manual"), ("", scope.PROJECT, True, scope.PROJECT_EXEMPT)),
            "project picked": (PICKED, dict(project_mode="trust"), ("trust", scope.PROJECT, True, "")),
            "never, whatever is set": (EVERYONE, dict(topic_mode="trust", excluded=scope.SYSTEM_WORDS["proxy"]),
                                       ("", scope.SYSTEM, False, scope.SYSTEM_WORDS["proxy"])),
        }
        for name, (autonomy, given, want) in cases.items():
            with self.subTest(name):
                self.assertEqual(said(scope.resolve(autonomy, **given)), want)

    def test_a_setting_that_does_not_read_stops_and_trust_needs_a_confirm(self):
        self.assertEqual(scope.mode_of({}), scope.INHERIT)
        self.assertEqual(scope.mode_of({"autonomy": {"mode": "light", "updated_at": 1}}), "light")
        with self.assertLogs("covey.core.autonomy_scope", "WARNING"):
            self.assertEqual(scope.mode_of({"autonomy": {"mode": "always"}}), scope.EXEMPT)
            self.assertEqual(scope.mode_of({"autonomy": "light"}), scope.EXEMPT)
        self.assertEqual(scope.parse_mode("trust", True), "trust")
        for raw, confirm in (("trust", False), ("trust", "yes"), ("always", True), (None, False)):
            with self.subTest(raw=raw, confirm=confirm), self.assertRaises(ValueError):
                scope.parse_mode(raw, confirm)

    def test_the_words_say_the_level_and_where_it_comes_from_or_why_not(self):
        self.assertEqual(scope.words(scope.resolve(EVERYONE)), "标准托管 · 跟随全局")
        self.assertEqual(scope.words(scope.resolve(PICKED, project_mode="light")), "轻度托管 · 专项单设")
        self.assertEqual(scope.words(scope.resolve(PICKED, topic_mode="manual")), scope.TOPIC_EXEMPT)
        shown = scope.view(scope.resolve(PICKED, project_mode="trust", project_id=PID))
        self.assertEqual(shown, {"level": "trust", "from": "project", "explicit": True, "why": "", "project_id": PID,
                                 "words": "信任托管 · 专项单设"})


class StoreCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name)
        switch = mock.patch.dict(os.environ, {projects.ENV: "1"})  # 专项 on: a project's setting reaches its topics.
        switch.start()
        self.addCleanup(switch.stop)
        for topic in (MEMBER, LONE):
            write_topic(self.state, topic_id=topic, chat_id=CHAT, harness_id="claude")
        self.project = projects.new_record(chat_id=CHAT, name="专项甲", project_id=PID)
        projects.create(self.state, self.project)
        projects.create(self.state, projects.new_record(chat_id=CHAT, name="专项乙", project_id=OTHER))
        set_topic_project(self.state, MEMBER, PID, projects.MEMBER)
        projects.add_member(self.state, PID, MEMBER)


class StoreTest(StoreCase):
    def test_a_topics_setting_is_written_listed_and_taken_off(self):
        self.assertTrue(scope.set_topic(self.state, LONE, "light", 100.0))
        self.assertFalse(scope.set_topic(self.state, LONE, "light", 200.0))  # The same: nothing written.
        self.assertEqual(load_topic(self.state, LONE)["autonomy"], {"mode": "light", "updated_at": 100.0})
        self.assertEqual(read_object(scope.listing_path(self.state))["topics"], {LONE: {"mode": "light", "updated_at": 200.0}})
        self.assertEqual(said(scope.reach(self.state, LONE, PICKED)), ("light", scope.TOPIC, True, ""))
        self.assertTrue(scope.set_topic(self.state, LONE, scope.INHERIT, 300.0))
        self.assertNotIn("autonomy", load_topic(self.state, LONE))
        self.assertEqual(read_object(scope.listing_path(self.state))["topics"], {})
        with self.assertRaises(FileNotFoundError):
            scope.set_topic(self.state, "ef" * 16, "light", 400.0)

    def test_a_projects_setting_reaches_its_topics_and_does_not_move_the_project(self):
        before = projects.read_record(self.state, PID)["updated_at"]
        self.assertTrue(scope.set_project(self.state, PID, "manual", before + 500))
        record = projects.read_record(self.state, PID)
        self.assertEqual((record["autonomy"]["mode"], record["updated_at"]), ("manual", before))
        self.assertEqual(said(scope.reach(self.state, MEMBER, EVERYONE)), ("", scope.PROJECT, True, scope.PROJECT_EXEMPT))
        self.assertEqual(scope.reach(self.state, MEMBER, EVERYONE).project_id, PID)
        self.assertEqual(said(scope.reach(self.state, LONE, EVERYONE)), ("standard", scope.GLOBAL, False, ""))
        # The topic's own goes first; a cancelled project reaches no topic any more.
        scope.set_topic(self.state, MEMBER, "light", 1.0)
        self.assertEqual(said(scope.reach(self.state, MEMBER, EVERYONE))[:2], ("light", scope.TOPIC))
        scope.set_topic(self.state, MEMBER, scope.INHERIT, 2.0)
        projects.update(self.state, PID, lambda data: data.update(state=projects.CANCELLED))
        self.assertEqual(said(scope.reach(self.state, MEMBER, EVERYONE)), ("standard", scope.GLOBAL, False, ""))
        with self.assertRaises(KeyError):
            scope.set_project(self.state, "proj9999zzzz", "light", 1.0)

    def test_a_record_that_cannot_be_read_now_makes_its_cards_wait(self):
        scope.set_project(self.state, PID, "manual", 1.0)
        projects.topic_file(self.state, LONE).write_text("{", encoding="utf-8")
        with self.assertLogs("covey.core.autonomy_scope", "WARNING"):
            self.assertEqual(said(scope.reach(self.state, LONE, EVERYONE)), ("", scope.TOPIC, True, scope.UNREADABLE))
        # The project's record: its topic that follows it waits, never goes on by the global default meanwhile.
        projects.record_path(self.state, PID).write_text("{", encoding="utf-8")
        with self.assertLogs("covey.core.autonomy_scope", "WARNING"):
            found = scope.reach(self.state, MEMBER, EVERYONE)
        self.assertEqual((said(found), found.project_id), (("", scope.PROJECT, True, scope.UNREADABLE), PID))
        scope.set_topic(self.state, MEMBER, "light", 2.0)  # A topic of its own does not read the project's.
        self.assertEqual(said(scope.reach(self.state, MEMBER, EVERYONE))[:2], ("light", scope.TOPIC))

    def test_the_listing_follows_the_record_whoever_notes_it_last(self):
        listed = lambda: read_object(scope.listing_path(self.state))["topics"]  # noqa: E731
        scope.set_topic(self.state, LONE, "light", 100.0)
        scope.note(self.state, scope.TOPICS, LONE, "manual", 200.0)  # A slower setting's note after the record moved on.
        self.assertEqual(listed()[LONE]["mode"], "light")
        scope.set_topic(self.state, LONE, scope.INHERIT, 300.0)
        scope.note(self.state, scope.TOPICS, LONE, "light", 400.0)
        self.assertEqual(listed(), {})
        projects.topic_file(self.state, LONE).write_text("{", encoding="utf-8")  # Cannot be read now: the caller's mode.
        scope.note(self.state, scope.TOPICS, LONE, "light", 500.0)
        self.assertEqual(listed()[LONE], {"mode": "light", "updated_at": 500.0})
        scope.listing_path(self.state).write_text("{", encoding="utf-8")  # The listing itself: logged, left, never raised.
        with self.assertLogs("covey.core.autonomy_scope", "WARNING"):
            scope.note(self.state, scope.TOPICS, MEMBER, "light", 600.0)
        self.assertEqual(scope.listing_path(self.state).read_text(encoding="utf-8"), "{")

    def test_the_butlers_a_leads_and_a_retired_topic_are_never_taken(self):
        lead = self.project["lead_topic_id"]
        write_topic(self.state, topic_id=lead, chat_id=CHAT, project={"id": PID, "role": projects.LEAD})
        self.assertEqual(said(scope.reach(self.state, lead, EVERYONE)), ("", scope.SYSTEM, False, scope.SYSTEM_WORDS["butler"]))
        write_topic(self.state, topic_id=butler.butler_topic_id(CHAT), chat_id=CHAT, main_thread=True)
        self.assertEqual(scope.reach(self.state, butler.butler_topic_id(CHAT), EVERYONE).source, scope.SYSTEM)
        write_topic(self.state, topic_id=LONE, chat_id=CHAT, retired=True, autonomy={"mode": "trust", "updated_at": 1})
        self.assertEqual(said(scope.reach(self.state, LONE, EVERYONE)), ("", scope.SYSTEM, False, scope.SYSTEM_WORDS["retired"]))

    def test_the_list_of_own_settings_reads_each_record(self):
        scope.set_project(self.state, PID, "standard", 10.0)
        scope.set_project(self.state, OTHER, "manual", 20.0)
        scope.set_topic(self.state, LONE, "light", 30.0)
        scope.set_topic(self.state, MEMBER, "manual", 40.0)
        found = scope.overrides(self.state)
        self.assertEqual([(row["id"], row["mode"], row["name"]) for row in found["projects"]],
                         [(PID, "standard", "专项甲"), (OTHER, "manual", "专项乙")])
        self.assertEqual([(row["id"], row["mode"], row["project_id"]) for row in found["topics"]],
                         [(MEMBER, "manual", PID), (LONE, "light", "")])  # The newest first.
        self.assertEqual((found["topics_total"], found["picked"], found["exempt"]), (2, 2, 2))
        # The listing only says where to look: a topic set back by hand, a cancelled project are left out.
        write_topic(self.state, topic_id=LONE, chat_id=CHAT, harness_id="claude")
        projects.update(self.state, OTHER, lambda data: data.update(state=projects.CANCELLED))
        found = scope.overrides(self.state)
        self.assertEqual(([row["id"] for row in found["projects"]], [row["id"] for row in found["topics"]]), ([PID], [MEMBER]))
        # A listing that does not read is never written over (core/state.py): the setting holds, the line is not noted.
        scope.listing_path(self.state).write_text("{", encoding="utf-8")
        with self.assertLogs("covey.core.autonomy_scope", "WARNING"):
            self.assertTrue(scope.set_topic(self.state, LONE, "standard", 50.0))
        self.assertEqual(scope.listing_path(self.state).read_text(encoding="utf-8"), "{")
        self.assertEqual(load_topic(self.state, LONE)["autonomy"]["mode"], "standard")

    def test_a_passing_read_error_keeps_the_other_lines_and_a_part_of_another_shape_never_fails_the_setting(self):
        scope.set_project(self.state, PID, "standard", 10.0)
        scope.set_topic(self.state, MEMBER, "manual", 40.0)
        listed = read_object(scope.listing_path(self.state))
        with mock.patch.object(scope, "read_for_write", side_effect=OSError(5, "Input/output error")), \
                self.assertLogs("covey.core.autonomy_scope", "WARNING"):
            self.assertTrue(scope.set_topic(self.state, LONE, "light", 50.0))
        self.assertEqual(read_object(scope.listing_path(self.state)), listed)
        self.assertEqual(load_topic(self.state, LONE)["autonomy"]["mode"], "light")
        write_json(scope.listing_path(self.state), {"topics": ["abc"], "projects": {PID: {"mode": "standard", "updated_at": 10.0}}})
        self.assertEqual(scope.overrides(self.state)["topics"], [])  # Read as empty, not raised.
        with self.assertLogs("covey.core.autonomy_scope", "WARNING"):
            self.assertTrue(scope.set_topic(self.state, MEMBER, "light", 60.0))
        self.assertEqual(read_object(scope.listing_path(self.state)),
                         {"topics": {MEMBER: {"mode": "light", "updated_at": 60.0}},
                          "projects": {PID: {"mode": "standard", "updated_at": 10.0}}})

    def test_the_list_reads_a_hand_edited_time_and_counts_no_project_while_专项_is_off(self):
        scope.set_topic(self.state, LONE, "manual", 10.0)
        scope.set_topic(self.state, MEMBER, "light", 20.0)
        scope.set_project(self.state, PID, "standard", 30.0)
        data = load_topic(self.state, LONE)
        data["autonomy"]["updated_at"] = "2026-12-13 10:00"
        write_json(projects.topic_file(self.state, LONE), data)
        found = scope.overrides(self.state)
        self.assertEqual([(row["id"], row["updated_at"]) for row in found["topics"]], [(MEMBER, 20.0), (LONE, None)])
        self.assertEqual((len(found["projects"]), found["picked"], found["exempt"]), (1, 2, 1))
        with mock.patch.dict(os.environ, {projects.ENV: "0"}):  # 专项 off: a project's setting reaches no topic.
            found = scope.overrides(self.state)
        self.assertEqual((found["projects"], found["picked"]), ([], 1))


def failing_read(path, which):
    """Path.read_text of ``path`` failing on its ``which``-th read (a network disk's passing error), the others read; the reads
    of it are counted in the list it gives."""
    reads, real = [], Path.read_text

    def read(this, *args, **kwargs):
        if this == path:
            reads.append(this)
            if len(reads) == which:
                raise OSError(5, "Input/output error")
        return real(this, *args, **kwargs)
    return mock.patch.object(Path, "read_text", read), reads


class ReadFaultTest(StoreCase):
    """A topic.json read once to tell its 范围 is not read again to tell its project: a second read that fails where the first
    did not must not make a topic of a project set to 停托 one of no project, nor be kept as that once the disk reads again."""

    def test_a_passing_read_error_never_takes_a_stopped_projects_topic_out_of_it(self):
        scope.set_project(self.state, PID, "manual", 100.0)
        projects._cache.pop((str(self.state), MEMBER), None)  # Nothing kept of it yet.
        fault, reads = failing_read(projects.topic_file(self.state, MEMBER), 2)
        with fault:
            found = scope.reach(self.state, MEMBER, EVERYONE)
        self.assertEqual((said(found), found.project_id), (("", scope.PROJECT, True, scope.PROJECT_EXEMPT), PID))
        self.assertLessEqual(len(reads), 1)  # Its project is the one the read said.
        # The disk reads again: still 停托, nothing wrong kept.
        self.assertEqual(said(scope.reach(self.state, MEMBER, EVERYONE)), ("", scope.PROJECT, True, scope.PROJECT_EXEMPT))
        # A lead's topic is told from the same read too: never one 托管 takes.
        lead = projects.lead_topic_id(CHAT, PID)
        write_topic(self.state, topic_id=lead, chat_id=CHAT, harness_id="claude")
        set_topic_project(self.state, lead, PID, projects.LEAD)
        fault, _ = failing_read(projects.topic_file(self.state, lead), 2)
        with fault:
            self.assertEqual(scope.reach(self.state, lead, EVERYONE).why, scope.SYSTEM_WORDS["butler"])

    def test_a_read_that_fails_is_not_kept_as_a_topic_of_no_project(self):
        projects._cache.pop((str(self.state), MEMBER), None)
        fault, _ = failing_read(projects.topic_file(self.state, MEMBER), 1)
        with fault:
            self.assertIsNone(projects.topic_project(self.state, MEMBER))
        self.assertEqual(projects.topic_project(self.state, MEMBER), (PID, projects.MEMBER, CHAT))
        missing = "ef" * 16
        self.assertIsNone(projects.topic_project(self.state, missing))  # None there: no project, nothing logged.


class BadProjectFieldTest(StoreCase):
    """A topic.json whose ``project`` field names no project (null, a role or id that is not one, not an object): the project
    it was in may be set to 停托, so its cards wait for the owner, logged, never going on at the global default. No field at
    all is a topic of no project (core/topics.py clear_topic_project takes it out); ``project_in`` still says None for both
    (its other readers)."""

    def test_a_project_field_that_names_no_project_holds_its_cards(self):
        scope.set_project(self.state, PID, "manual", 100.0)
        path = projects.topic_file(self.state, MEMBER)
        data = json.loads(path.read_text(encoding="utf-8"))
        for broken in ({"id": PID}, {"id": PID, "role": "boss"}, {"id": "../x", "role": projects.MEMBER}, PID, [PID]):
            write_json(path, {**data, "project": broken})
            with self.subTest(broken=broken), self.assertLogs("covey.core.autonomy_scope", "WARNING"):
                found = scope.reach(self.state, MEMBER, EVERYONE)
                self.assertEqual(found.level, "")  # Not the global default's.
                self.assertEqual(said(found), ("", scope.PROJECT, True, scope.BAD_PROJECT))
                self.assertIsNone(projects.project_in({**data, "project": broken}))
        write_json(path, {**data, "project": {"id": PID, "role": "boss"}, "autonomy": {"mode": "light", "updated_at": 1.0}})
        self.assertEqual(said(scope.reach(self.state, MEMBER, EVERYONE)), ("light", scope.TOPIC, True, ""))  # Its own.
        write_json(path, {key: value for key, value in data.items() if key != "project"})
        self.assertEqual(scope.reach(self.state, MEMBER, EVERYONE).level, EVERYONE.default_level)  # No project.

    def test_a_project_field_set_to_null_holds_its_cards_unlike_none_at_all(self):
        scope.set_project(self.state, PID, "manual", 100.0)
        path = projects.topic_file(self.state, MEMBER)
        data = json.loads(path.read_text(encoding="utf-8"))
        write_json(path, {**data, "project": None})
        with self.assertLogs("covey.core.autonomy_scope", "WARNING") as warned:
            self.assertEqual(said(scope.reach(self.state, MEMBER, EVERYONE)), ("", scope.PROJECT, True, scope.BAD_PROJECT))
        self.assertIn("names no project", warned.output[0])
        self.assertIsNone(projects.project_in({**data, "project": None}))
        write_json(path, {**data, "project": None, "autonomy": {"mode": "light", "updated_at": 1.0}})
        self.assertEqual(said(scope.reach(self.state, MEMBER, EVERYONE)), ("light", scope.TOPIC, True, ""))  # Its own.
        self.assertTrue(topics.clear_topic_project(self.state, MEMBER))  # Taken out of its project: no field at all.
        self.assertNotIn("project", json.loads(path.read_text(encoding="utf-8")))
        cleared = json.loads(path.read_text(encoding="utf-8"))
        write_json(path, {key: value for key, value in cleared.items() if key != "autonomy"})
        self.assertEqual(scope.reach(self.state, MEMBER, EVERYONE).level, EVERYONE.default_level)


class ReadFaultWatcherTest(QuestionFixture, unittest.TestCase):
    """The watcher and the answer's last check under its lock read a project set to 停托 as it is, a read of its topic.json
    failing once included: its stamped card is never answered by the global default."""

    def test_a_stopped_projects_card_waits_for_the_owner_through_a_passing_read_error(self):
        state = self.ctx_topic.state_dir
        switch = mock.patch.dict(os.environ, {projects.ENV: "1"})
        switch.start()
        self.addCleanup(switch.stop)
        settings = edited(v2(), MON_DAY, op="temp_start", span="2h")
        butler_settings.save(state, settings)
        topic = self.job.topic_id
        write_topic(state, topic_id=topic, chat_id="oc_chat", harness_id="claude")
        projects.create(state, projects.new_record(chat_id="oc_chat", name="专项甲", project_id=PID))
        set_topic_project(state, topic, PID, projects.MEMBER)
        projects.add_member(state, PID, topic)
        card = {**self.record, "questions": [question()], "created_at": MON_DAY, "question_message_id": "om_q"}
        card.update(night.stamp(card, settings, MON_DAY))  # Stamped while its project followed the global default.
        write_json(self.path, card)
        scope.set_project(state, PID, "manual", MON_DAY + 60)
        projects._cache.pop((str(state), topic), None)
        watcher = NightAutoAdvance(self.app.runtime, SimpleNamespace(
            target=lambda state_, topic_, chat: (self.app, self.ctx_topic, {"chat_id": chat})))
        fault, _ = failing_read(projects.topic_file(state, topic), 2)
        with fault, mock.patch.object(self.app.questions, "paint_question_state"), answers_at(MON_DAY + 700):
            self.assertEqual(watcher.tick(SimpleNamespace(state_dir=state), now=MON_DAY + 700), [])
        saved = read_object(self.path)
        self.assertEqual(saved["status"], "pending")
        self.assertNotIn("auto_advance", saved)


class WindowTest(unittest.TestCase):
    """A level of a topic's or a project's own is a ceiling: a window lowers it, never raises it; a topic that follows the
    global default takes the temporary window's level as before."""

    def test_an_own_level_is_never_raised_by_a_window(self):
        trust = edited(v2(), MON_DAY, op="temp_start", span="2h", level="trust", confirm=True)
        autonomy = night.autonomy_of(trust)
        self.assertEqual(night.window(trust, MON_DAY + 60).level, "trust")
        self.assertEqual(night.window(trust, MON_DAY + 60, scope.resolve(autonomy, topic_mode="light")).level, "light")
        self.assertEqual(night.window(trust, MON_DAY + 60, scope.resolve(autonomy, project_mode="standard")).level, "standard")
        self.assertIsNone(night.window(trust, MON_DAY + 60, scope.resolve(autonomy, project_mode="manual")))
        lunch = v2(schedule("lunch", "12:00", "13:30", level="light"), scope_mode=ALLOWLIST)
        lunch_time = at(14, 12, 30)
        autonomy = night.autonomy_of(lunch)
        self.assertIsNone(night.window(lunch, lunch_time))  # 只托勾选: a topic that follows it is not taken.
        self.assertEqual(night.window(lunch, lunch_time, scope.resolve(autonomy, topic_mode="trust")).level, "light")
        self.assertEqual(night.window(v2(schedule("all", "00:00", "24:00", EVERY_DAY)), lunch_time,
                                      scope.resolve(EVERYONE, topic_mode="trust")).level, "trust")

    def test_an_own_level_waits_at_least_its_own_time_under_a_window_that_waits_less(self):
        fast_temp = edited(v2(), MON_DAY, op="temp_start", span="2h", level="trust", confirm=True, wait_minutes=5)
        fast_trust_day = v2(schedule("all", "00:00", "24:00", EVERY_DAY, level="trust", wait=5))
        autonomy = night.autonomy_of(fast_temp)
        light = autonomy.levels.of("light").wait_minutes
        for settings in (fast_temp, fast_trust_day):
            with self.subTest(temp=settings is fast_temp):
                found = night.window(settings, MON_DAY + 60, scope.resolve(autonomy, "light"))
                self.assertEqual((found.level, found.wait // 60), ("light", light))
                found = night.window(settings, MON_DAY + 60, scope.resolve(autonomy, project_mode="light"))
                self.assertEqual((found.level, found.wait // 60), ("light", light))
        # A topic that follows the global default waits the window's time, as before.
        self.assertEqual(night.window(fast_temp, MON_DAY + 60).wait // 60, 5)

    def test_the_turn_is_told_at_its_level(self):
        trust = edited(v2(), MON_DAY, op="temp_start", span="2h", level="trust", confirm=True)
        autonomy = night.autonomy_of(trust)
        self.assertEqual(night.on(trust, MON_DAY + 60), ("trust", True, True))
        self.assertEqual(night.on(trust, MON_DAY + 60, scope.resolve(autonomy, topic_mode="light")), ("light", False, False))
        self.assertEqual(night.on(trust, MON_DAY + 60, scope.resolve(autonomy, topic_mode="manual")), ())
        rule = checkpoint.night_auto_rule("trust", True, True)
        self.assertIn("这个话题现在按信任托管。", rule)
        self.assertIn(checkpoint.NIGHT_AUTO_MULTI, rule)
        self.assertIn(checkpoint.NIGHT_AUTO_BLOCKED, rule)
        self.assertNotIn("卡住才问的、", rule)
        rule = checkpoint.night_auto_rule("light")
        self.assertIn("这个话题现在按轻度托管。", rule)
        self.assertIn(checkpoint.NIGHT_AUTO_SINGLE, rule)
        self.assertIn("卡住才问的、", rule)

    def test_a_light_topics_turn_is_told_too_at_its_topics_level(self):
        from covey.app.turns.runs import Runs

        runs, job = Runs.__new__(Runs), SimpleNamespace(topic_id=LONE, chat_id=CHAT)
        with tempfile.TemporaryDirectory() as tmp, mock.patch("covey.app.turns.runs.is_lead", return_value=False), \
                mock.patch("covey.app.turns.runs.traits", return_value=SimpleNamespace(own_turn=False)), \
                mock.patch("covey.app.turns.runs.home_turn.light_topic", return_value=True), \
                mock.patch("covey.app.turns.runs.time.time", return_value=MON_DAY + 60):
            state = Path(tmp)
            write_topic(state, topic_id=LONE, chat_id=CHAT, harness_id="claude")
            butler_settings.save(state, edited(v2(), MON_DAY, op="temp_start", span="2h"))
            ctx = SimpleNamespace(options={}, topic_id=LONE, state_dir=state)
            self.assertEqual(Runs.night_auto_note(runs, ctx, job), checkpoint.night_auto_rule("standard"))
            scope.set_topic(state, LONE, "light", MON_DAY)
            self.assertEqual(Runs.night_auto_note(runs, ctx, job), checkpoint.night_auto_rule("light"))
            scope.set_topic(state, LONE, "manual", MON_DAY)
            self.assertEqual(Runs.night_auto_note(runs, ctx, job), "")
            self.assertNotIn(checkpoint.NIGHT_AUTO_HEAD, Runs.checkpoint_rules(runs, ctx, job))


class VerdictTest(unittest.TestCase):
    def card(self, settings, now):
        saved = {"token": "c" * 16, "topic_id": LONE, "chat_id": CHAT, "status": "pending", "blocking": True,
                 "created_at": now - 60, "question_message_id": "om_q", "questions": [question()]}
        return {**saved, **night.stamp(saved, settings, now)}

    def test_a_stamp_of_a_temporary_window_that_ended_and_opened_again_is_dropped(self):
        """「到今天结束」 opened, ended and opened again: the same end, level and wait. The card stamped in the first would go on
        a few minutes into the second (T2212 review 4.1): it is dropped, and the next look stamps it with its whole wait."""
        first = edited(v2(), MON_DAY, op="temp_start", span="today")
        stamped = self.card(first, MON_DAY + 60)
        again = edited(edited(first, MON_DAY + 120, op="temp_end"), MON_DAY + 600, op="temp_start", span="today")
        self.assertEqual(again.autonomy_v2.temp_window.until, first.autonomy_v2.temp_window.until)
        self.assertEqual(night.verdict(stamped, again, MON_DAY + 700), "打标的那段托管已经结束")
        self.assertEqual(night.verdict(stamped, first, MON_DAY + 700), night.DUE)  # The window it was stamped in goes on.

    def test_a_temporary_window_whose_start_the_file_does_not_say_starts_at_the_same_time_at_every_look(self):
        until = MON_DAY + 7200
        raw = {**butler_settings.autonomy_json(EVERYONE), "temp_window": {"until": until, "label": "开会"}}
        settings = dataclasses.replace(v2(), autonomy_v2=butler_settings.autonomy_from_json(raw))
        first, later = night.window(settings, MON_DAY), night.window(settings, MON_DAY + 900)
        self.assertEqual((first.start, later.start), (until - night.TEMP_MOST, until - night.TEMP_MOST))
        stamped = self.card(settings, MON_DAY)
        self.assertEqual(night.verdict(stamped, settings, MON_DAY + 900), night.DUE)  # Not dropped as stamped before it began.

    def test_a_topic_or_its_project_set_to_stop_drops_the_stamp(self):
        settings = edited(v2(), MON_DAY, op="temp_start", span="2h")
        stamped = self.card(settings, MON_DAY + 60)
        autonomy = night.autonomy_of(settings)
        self.assertEqual(night.verdict(stamped, settings, MON_DAY + 700, scope.resolve(autonomy, topic_mode="manual")),
                         scope.TOPIC_EXEMPT)
        self.assertEqual(night.verdict(stamped, settings, MON_DAY + 700, scope.resolve(autonomy, project_mode="manual")),
                         scope.PROJECT_EXEMPT)
        picked = dataclasses.replace(settings, autonomy_v2=dataclasses.replace(autonomy, scope_mode=ALLOWLIST))
        self.assertEqual(night.verdict(stamped, picked, MON_DAY + 700), scope.NOT_PICKED)
        self.assertEqual(night.verdict(stamped, picked, MON_DAY + 700, scope.resolve(PICKED, project_mode="standard")), night.DUE)

    def test_the_page_says_what_holds_when_only_picked_topics_go_on(self):
        settings = edited(v2(scope_mode=ALLOWLIST), MON_DAY, op="temp_start", span="2h")
        self.assertEqual(night.state(settings, MON_DAY + 60)["why"], night.ALLOWLIST_EMPTY)
        shown = night.state(settings, MON_DAY + 60, picked=1)
        self.assertEqual((shown["on"], shown["level"]), (True, "standard"))
        _, receipt = night.edit(v2(scope_mode=ALLOWLIST), {"op": "temp_start", "span": "2h"}, MON_DAY)
        self.assertIn(night.ALLOWLIST_EMPTY, receipt)
        _, receipt = night.edit(v2(scope_mode=ALLOWLIST), {"op": "temp_start", "span": "2h"}, MON_DAY, picked=2)
        self.assertNotIn(night.ALLOWLIST_EMPTY, receipt)


class TempEndTest(unittest.TestCase):
    def test_ending_the_temporary_window_says_where_it_goes_back_to_as_the_page_says_it(self):
        settings = v2(schedule("day", "09:00", "18:00", days=EVERY_DAY), scope_mode=ALLOWLIST)
        opened = edited(settings, MON_DAY, op="temp_start", span="2h")
        self.assertEqual(night.edit(opened, {"op": "temp_end"}, MON_DAY + 60, 1)[1], "已提前结束临时窗，回到「day」时段")
        self.assertEqual(night.state(edited(opened, MON_DAY + 60, op="temp_end"), MON_DAY + 120, 1)["label"], "day")
        self.assertEqual(night.edit(opened, {"op": "temp_end"}, MON_DAY + 60, 0)[1], "已提前结束临时窗，回到待机")
        everyone = edited(v2(schedule("day", "09:00", "18:00", days=EVERY_DAY)), MON_DAY, op="temp_start", span="2h")
        self.assertEqual(night.edit(everyone, {"op": "temp_end"}, MON_DAY + 60)[1], "已提前结束临时窗，回到「day」时段")


class LockRecheckTest(QuestionFixture, unittest.TestCase):
    """A card the watcher chose is checked again under its lock as it is answered (app/questions/questions.py): a topic stopped
    or lowered since is not answered at the level it was stamped at."""

    def stamped(self):
        settings = edited(v2(), MON_DAY, op="temp_start", span="2h")
        butler_settings.save(self.ctx_topic.state_dir, settings)
        write_topic(self.ctx_topic.state_dir, topic_id=self.job.topic_id, chat_id="oc_chat", harness_id="claude")
        card = {**self.record, "questions": [question()], "created_at": MON_DAY + 60, "question_message_id": "om_q"}
        card.update(night.stamp(card, settings, MON_DAY + 60))
        self.path.write_text(json.dumps(card, ensure_ascii=False))
        return card

    def submit(self, card):
        fields = {**night.picks(card), night.FIELD: True, night.AT: MON_DAY + 60 + 700}
        self.app.questions.submit_answer(self.ctx_topic, "oc_chat", self.token, fields, "night-auto-x",
                                         by=AnswerBy(party=turn_source.PARTY_BRIDGE, channel=AUTO))

    def test_a_topic_stopped_or_lowered_after_the_watcher_chose_its_card_is_not_answered(self):
        for mode, words in (("manual", "现在不能自动推进：本话题已停托"), ("light", "现在不能自动推进")):
            with self.subTest(mode):
                card = self.stamped()  # Stamped at 标准.
                scope.set_topic(self.ctx_topic.state_dir, self.job.topic_id, mode, MON_DAY + 600)
                with self.assertRaisesRegex(ValueError, words):
                    self.submit(card)
                self.assertEqual(json.loads(self.path.read_text())["status"], "pending")


class WatcherTest(QuestionFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.state = self.ctx_topic.state_dir
        self.settings = edited(v2(), MON_DAY, op="temp_start", span="2h")
        butler_settings.save(self.state, self.settings)
        write_topic(self.state, topic_id=self.job.topic_id, chat_id="oc_chat", harness_id="claude")

    def save(self, token, stamped=True, now=MON_DAY):
        saved = {**self.record, "token": token, "questions": [question()], "created_at": now - 3600, "question_message_id": "om_q"}
        if stamped:
            saved.update(night.stamp(saved, self.settings, now))
        path = self.state / "questions" / f"{token}.json"
        write_json(path, saved)
        return path

    def watcher(self):
        topics = SimpleNamespace(target=lambda state, topic, chat: (self.app, self.ctx_topic, {"chat_id": chat}))
        return NightAutoAdvance(self.app.runtime, topics)

    def test_a_setting_moved_is_looked_at_again_at_once_and_never_answers_there(self):
        path = self.save("c" * 16)
        scope.set_topic(self.state, self.job.topic_id, "manual", MON_DAY + 60)
        with mock.patch.object(self.app.questions, "paint_question_state") as paint, \
                mock.patch("covey.app.panels.night_auto_advance.time.time", return_value=MON_DAY + 120):
            self.watcher().look_again(self.state, [self.job.topic_id])
        self.assertNotIn("auto_advance", read_object(path))
        paint.assert_called_once()
        # Back to following: stamped again from now, and a look again never answers a card that is due.
        scope.set_topic(self.state, self.job.topic_id, scope.INHERIT, MON_DAY + 180)
        with mock.patch.object(self.app.questions, "paint_question_state"), \
                mock.patch.object(self.app.questions, "submit_answer") as submit, \
                mock.patch("covey.app.panels.night_auto_advance.time.time", return_value=MON_DAY + 240):
            self.watcher().look_again(self.state, [self.job.topic_id])
        self.assertEqual(read_object(path)["auto_advance"]["at"], MON_DAY + 240 + 600)
        due = self.save("e" * 16, now=MON_DAY - 1200)
        with mock.patch.object(self.app.questions, "paint_question_state"), \
                mock.patch.object(self.app.questions, "submit_answer") as submit, \
                mock.patch("covey.app.panels.night_auto_advance.time.time", return_value=MON_DAY + 300):
            self.watcher().look_again(self.state, [self.job.topic_id])
        submit.assert_not_called()
        self.assertEqual(read_object(due)["status"], "pending")

    def test_the_watcher_stamps_a_picked_topic_only(self):
        self.settings = edited(v2(scope_mode=ALLOWLIST), MON_DAY, op="temp_start", span="2h")
        butler_settings.save(self.state, self.settings)
        path = self.save("c" * 16, stamped=False)
        ctx = SimpleNamespace(state_dir=self.state)
        with mock.patch.object(self.app.questions, "paint_question_state"):
            self.watcher().tick(ctx, now=MON_DAY + 60)
            self.assertNotIn("auto_advance", read_object(path))
            scope.set_topic(self.state, self.job.topic_id, "light", MON_DAY + 90)
            self.watcher().tick(ctx, now=MON_DAY + 120)
        stamp = read_object(path)["auto_advance"]
        self.assertEqual((stamp["level"], stamp["at"]), ("light", MON_DAY + 120 + 15 * 60))


class PageOpTest(WebCase):
    """topic_autonomy and project_autonomy from the page (data contract v102), each pushed with its ack."""

    def setUp(self):
        super().setUp()
        self.runtime.access.is_owner = lambda open_id: open_id == "ou_owner"
        projects.create(self.state, projects.new_record(chat_id=CHAT, name="专项甲", project_id=PID))
        cancelled = projects.new_record(chat_id=CHAT, name="已停专项", project_id=OTHER)
        cancelled["state"] = projects.CANCELLED
        projects.create(self.state, cancelled)
        self.topic(title="要托管的话题")
        self.sync.push_once(T0)

    def send_op(self, kind, seq, *, topic_key="", project_key="", payload=None):
        self.web.outbox.append({"seq": seq, "op_id": f"op-v102-{seq}", "kind": kind, "topic_key": topic_key,
                                "project_key": project_key, "payload": payload or {}})
        self.assertEqual(self.sync.inbox_once(), 1)
        return self.web.acks[-1]["state"], self.web.acks[-1]["message"]

    def last_item(self, typ, key):
        return next(item["data"] for item in reversed(self.web.items(typ)) if item["key"] == key)

    def test_a_topics_own_setting_from_the_page(self):
        item = self.last_item("topic", TOPIC)
        self.assertEqual((item["autonomy"], item["effective_autonomy"]["why"]), ("inherit", scope.NOT_PICKED))  # A new file.
        self.assertEqual(self.send_op("topic_autonomy", 1, topic_key=TOPIC, payload={"mode": "trust"}), ("failed", scope.TRUST_CONFIRM))
        self.assertEqual(self.send_op("topic_autonomy", 2, topic_key=TOPIC, payload={"mode": "light"}),
                         ("done", "本话题单独设成轻度托管；现在：轻度托管 · 本话题单设"))
        item = self.last_item("topic", TOPIC)
        self.assertEqual((item["autonomy"], item["effective_autonomy"]["level"], item["effective_autonomy"]["from"]),
                         ("light", "light", "topic"))
        self.assertEqual(load_topic(self.state, TOPIC)["autonomy"]["mode"], "light")
        self.assertEqual(self.send_op("topic_autonomy", 3, topic_key=TOPIC, payload={"mode": "light"}),
                         ("done", "托管设置没变：轻度托管 · 本话题单设"))
        state, words = self.send_op("topic_autonomy", 4, topic_key=butler.butler_topic_id(CHAT), payload={"mode": "manual"})
        self.assertEqual(state, "failed")
        self.assertEqual(self.send_op("topic_autonomy", 5, topic_key=TOPIC, payload={"mode": "trust", "confirm": True})[0], "done")
        self.assertEqual(self.last_item("topic", TOPIC)["effective_autonomy"]["words"], "信任托管 · 本话题单设")

    def test_a_projects_own_setting_keeps_its_order_and_its_topics_own(self):
        self.assertEqual(self.send_op("topic_move", 1, topic_key=TOPIC, payload={"project_key": PID})[0], "done")
        before = projects.read_record(self.state, PID)["updated_at"]
        self.assertEqual(self.send_op("project_autonomy", 2, project_key=PID, payload={"mode": "standard"}),
                         ("done", "专项单独设成标准托管"))
        record = projects.read_record(self.state, PID)
        self.assertEqual((record["autonomy"]["mode"], record["updated_at"]), ("standard", before))
        item = self.last_item("project", PID)
        self.assertEqual((item["autonomy"], item["effective_autonomy"]["from"], item["effective_autonomy"]["project_id"]),
                         ("standard", "project", PID))
        self.sync.push_once(T0 + 120)  # Its topic follows it (the operation's touch builds it beside the ack).
        found = self.last_item("topic", TOPIC)["effective_autonomy"]
        self.assertEqual((found["level"], found["from"], found["project_id"]), ("standard", "project", PID))
        # A topic set on its own keeps it: said when the project is set, and when the topic moves.
        self.assertEqual(self.send_op("topic_autonomy", 3, topic_key=TOPIC, payload={"mode": "manual"})[0], "done")
        self.assertEqual(self.send_op("project_autonomy", 4, project_key=PID, payload={"mode": "inherit"}),
                         ("done", "专项恢复跟随全局；有 1 个话题单独设过，保留各自的设置"))
        self.assertNotIn("autonomy", projects.read_record(self.state, PID))
        self.assertEqual(self.send_op("topic_move", 5, topic_key=TOPIC, payload={"project_key": None}),
                         ("done", "已移出专项；这个话题单独设过托管（停托），保留原样，没跟着专项走"))
        self.assertEqual(self.send_op("project_autonomy", 6, project_key=OTHER, payload={"mode": "manual"}),
                         ("failed", "已取消的专项不能改托管设置"))
        self.assertEqual(self.send_op("project_autonomy", 7, project_key=PID, payload={"mode": "trust"})[0], "failed")

    def test_a_move_that_changes_how_托管_takes_the_topic_says_so(self):
        self.assertEqual(self.send_op("project_autonomy", 1, project_key=PID, payload={"mode": "manual"})[0], "done")
        state, words = self.send_op("topic_move", 2, topic_key=TOPIC, payload={"project_key": PID})
        self.assertEqual(state, "done")
        self.assertEqual(words, f"已归入专项「专项甲」；托管跟着变了（原来：{scope.NOT_PICKED}；现在：{scope.PROJECT_EXEMPT}）")
        self.assertEqual(self.send_op("topic_move", 3, topic_key=TOPIC, payload={"project_key": None})[1],
                         f"已移出专项；托管跟着变了（原来：{scope.PROJECT_EXEMPT}；现在：{scope.NOT_PICKED}）")


class PageGuardTest(GroupCase):
    """Only the owner sets a topic's own 托管, and only on a topic of the private chat (as topic_move)."""

    def send_op(self, kind, seq, *, topic_key="", payload=None):
        self.web.outbox.append({"seq": seq, "op_id": f"op-guard-{seq}", "kind": kind, "topic_key": topic_key, "payload": payload or {}})
        self.assertEqual(self.sync.inbox_once(), 1)
        return self.web.acks[-1]["state"], self.web.acks[-1]["message"]

    def test_a_group_topic_and_someone_else_are_refused(self):
        self.topic()
        self.group_topic()
        self.push()
        self.assertEqual(self.send_op("topic_autonomy", 1, topic_key=GTOPIC, payload={"mode": "trust", "confirm": True}),
                         ("failed", "群里的话题不能单独设托管"))
        self.assertNotIn("autonomy", load_topic(self.state, GTOPIC))
        self.assertEqual(scope.overrides(self.state)["picked"], 0)
        self.runtime.access.is_owner = lambda user: False
        self.assertEqual(self.send_op("topic_autonomy", 2, topic_key=TOPIC, payload={"mode": "light"}),
                         ("failed", "只有机器人的使用者能改话题的托管设置"))
        self.assertNotIn("autonomy", load_topic(self.state, TOPIC))

    def test_a_cancelled_projects_item_says_the_global_setting(self):
        record = {**projects.new_record(chat_id=CHAT, name="已停专项", project_id=OTHER), "state": projects.CANCELLED,
                  "autonomy": {"mode": "light", "updated_at": 1.0}}
        found = project_autonomy(record, EVERYONE)
        self.assertEqual(found["autonomy"], "light")
        self.assertEqual((found["effective_autonomy"]["from"], found["effective_autonomy"]["project_id"],
                          found["effective_autonomy"]["words"]), ("global", "", "标准托管 · 跟随全局"))
        self.assertEqual(project_autonomy({**record, "state": projects.ACTIVE}, EVERYONE)["effective_autonomy"]["words"],
                         "轻度托管 · 专项单设")


class ContractGuardTest(unittest.TestCase):
    def test_every_outbox_kind_fits_the_column(self):
        """The web server's outbox tables (the self-hosted one in web/server/selfhost/schema.ts and the hosted one) keep a row's
        ``kind`` in varchar(16)."""
        for kind in web_sync.KINDS:
            with self.subTest(kind):
                self.assertLessEqual(len(kind.encode("utf-8")), 16)


class ConfigTest(SettingsCase):
    def test_the_config_lists_what_has_its_own_setting(self):
        state, topic = self.ctx.state_dir, "ab" * 16
        write_topic(state, topic_id=topic, chat_id="oc_dm", harness_id="claude")
        found = self.snap()["config"]["autonomy_v2"]["overrides"]
        self.assertEqual(found, {"projects": [], "topics": [], "topics_total": 0, "picked": 0, "exempt": 0})
        scope.set_topic(state, topic, "light", 10.0)
        found = self.snap()["config"]["autonomy_v2"]
        self.assertEqual(([row["id"] for row in found["overrides"]["topics"]], found["overrides"]["picked"]), ([topic], 1))
        self.assertNotEqual(found["now"].get("why"), night.ALLOWLIST_EMPTY)

    def test_the_pages_托管_is_built_again_once_a_project_with_its_own_setting_is_cancelled(self):
        state = self.ctx.state_dir
        with mock.patch.dict(os.environ, {projects.ENV: "1"}):
            projects.create(state, projects.new_record(chat_id="oc_dm", name="专项甲", project_id=PID))
            scope.set_project(state, PID, "light", 10.0)
            before = self.web.autonomy_stamp(self.ctx)
            self.assertEqual(self.web.autonomy_stamp(self.ctx), before)  # Read once a minute.
            # Cancelled, the listing still names it: what the page lists moved all the same.
            projects.update(state, PID, lambda data: data.update(state=projects.CANCELLED))
            self.web.autonomy_seen = None  # The next minute.
            self.assertNotEqual(self.web.autonomy_stamp(self.ctx), before)

    def op(self, **payload):
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value="oc_dm"):
            return self.ops.run({"kind": "settings", "op_id": "op1", "payload": payload})

    def test_a_hand_edited_time_or_a_list_that_fails_never_stops_a_pause_or_the_config(self):
        state, topic = self.ctx.state_dir, "ab" * 16
        write_topic(state, topic_id=topic, chat_id="oc_dm", harness_id="claude")
        scope.set_topic(state, topic, "manual", 10.0)
        data = load_topic(state, topic)
        data["autonomy"]["updated_at"] = "2026-12-13T10:00:00"
        write_json(projects.topic_file(state, topic), data)
        self.assertEqual(self.op(what="autonomy", op="pause", span="until_resumed")[0], "done")
        self.assertEqual(self.snap()["config"]["autonomy_v2"]["overrides"]["topics"][0]["updated_at"], None)
        with mock.patch.object(scope, "overrides", side_effect=RuntimeError("boom")):
            self.assertEqual(self.op(what="autonomy", op="resume")[0], "done")
            found = self.snap()["config"]["autonomy_v2"]
        self.assertEqual((found["overrides"]["picked"], found["paused"]), (0, False))


class ProjectCardTest(StoreCase):
    def view(self, **fields):
        return project_card.Project(**{"project_id": PID, "lead_topic": "ef" * 16, "name": "专项甲", "status": project_card.RUNNING,
                                       **fields})

    def labels(self, project):
        rows = project_card.buttons(project)
        return {button["text"]["content"]: button.get("value") or {} for row in rows for column in row["columns"]
                for button in column["elements"]}

    def test_the_card_offers_a_stop_or_back_to_following(self):
        stopped = self.labels(self.view(autonomy=scope.PROJECT_STOPPED, autonomy_mode="manual"))
        self.assertEqual((stopped["改回跟随全局"]["kind"], stopped["改回跟随全局"]["mode"]), (project_card.AUTONOMY_KIND, "inherit"))
        self.assertNotIn("暂停托管", stopped)
        going = self.labels(self.view(autonomy="标准托管（跟随全局）", autonomy_mode="inherit"))
        self.assertEqual(going["暂停托管"]["mode"], "manual")
        self.assertFalse({"暂停托管", "改回跟随全局"} & set(self.labels(self.view())))
        cancelled = self.view(autonomy=scope.PROJECT_STOPPED, autonomy_mode="manual", status=project_card.CANCELLED)
        self.assertNotIn("改回跟随全局", self.labels(cancelled))
        self.assertTrue(project_card.meta_line(self.view(autonomy=scope.PROJECT_STOPPED)).endswith("专项已停托"))
        self.assertIn(project_card.AUTONOMY_KIND, project_card.KINDS)

    def test_the_tag_says_its_托管_only_where_it_reaches(self):
        record = projects.read_record(self.state, PID)
        self.assertEqual(project_facts.autonomy_tag(self.state, record, MON_DAY), {})  # A new file: 只托勾选, nothing on.
        butler_settings.save(self.state, v2(schedule("nights", "22:00", "09:00", EVERY_DAY)))
        self.assertEqual(project_facts.autonomy_tag(self.state, record, MON_DAY),
                         {"autonomy": "标准托管（跟随全局）", "autonomy_mode": "inherit"})
        scope.set_project(self.state, PID, "light", MON_DAY)
        self.assertEqual(project_facts.autonomy_tag(self.state, projects.read_record(self.state, PID), MON_DAY),
                         {"autonomy": "轻度托管（专项单设）", "autonomy_mode": "light"})
        scope.set_project(self.state, PID, "manual", MON_DAY)
        self.assertEqual(project_facts.autonomy_tag(self.state, projects.read_record(self.state, PID), MON_DAY),
                         {"autonomy": scope.PROJECT_STOPPED, "autonomy_mode": "manual"})

    def click(self, mode, operator="ou_owner"):
        lead = self.project["lead_topic_id"]
        host = SimpleNamespace(runtime=SimpleNamespace(access=SimpleNamespace(is_owner=lambda who: who == "ou_owner")),
                               messenger=mock.Mock(), voice=mock.Mock())
        event = {"action_value": json.dumps({"kind": project_card.AUTONOMY_KIND, "mode": mode, "project_id": PID,
                                             "topic_id": lead}), "chat_id": CHAT, "operator_id": operator, "event_id": "ev1"}
        self.assertTrue(project_clicks.set_autonomy(host, SimpleNamespace(topic_id=lead, state_dir=self.state), event))
        return host.messenger.reply.call_args[0][2]

    def test_the_owners_click_stops_the_project_and_brings_it_back(self):
        scope.set_topic(self.state, MEMBER, "light", 1.0)
        self.assertEqual(self.click("manual", operator="ou_other"), "专项的托管设置只有你本人能改。")
        self.assertEqual(self.click("manual", operator=""), "专项的托管设置只有你本人能改。")  # Refused whatever the router let by.
        self.assertNotIn("autonomy", projects.read_record(self.state, PID))
        self.assertEqual(self.click("manual"),
                         "已暂停专项「专项甲」的托管：它的话题的问题卡都等你本人回。有 1 个话题单独设过托管，保留各自的设置。")
        self.assertEqual(projects.read_record(self.state, PID)["autonomy"]["mode"], "manual")
        self.assertEqual(self.click("manual"), "专项「专项甲」的托管设置已经是这样了。")
        self.assertIn("改回跟随全局托管", self.click("inherit"))
        self.assertNotIn("autonomy", projects.read_record(self.state, PID))
        self.assertIn("这里改不了", self.click("trust"))


if __name__ == "__main__":
    unittest.main()
