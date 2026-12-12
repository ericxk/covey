"""托管 v2 (core/night_auto_advance.py, core/butler_settings.py ``Autonomy``, app/panels/night_auto_advance.py): weekly 托管时段
apart from 夜间免打扰, a temporary window, 全部暂停, three levels and their red lines, 信任's hours, an older file read as the block
it means and the older fields written beside the block, cards stamped again or dropped as the settings move, a card already
waiting stamped with its whole wait from when a window opens, and the page's data contract v101."""
from __future__ import annotations

import dataclasses
import datetime
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app.panels.night_auto_advance import NightAutoAdvance
from covey.app.web import web_pairing, web_settings
from covey.cards import settings_rows
from covey.core import butler_settings, night_auto_advance as night, quiet_hours, web_sync
from covey.core.butler_settings import ALL_EXCEPT, ALLOWLIST, Autonomy, Schedule, TempWindow
from covey.core.state import write_json
from support.world import QuestionFixture
from test_web_settings import SettingsCase

ZONE = quiet_hours.ZONE


def at(day, hour, minute=0):
    """December 2026, Asia/Shanghai: the 14th is a Monday."""
    return datetime.datetime(2026, 12, day, hour, minute, tzinfo=ZONE).timestamp()


MON_DAY, MON_LUNCH, TUE_NIGHT, SAT_NOON = at(14, 15), at(14, 12, 30), at(15, 2), at(12, 12, 30)
ON = butler_settings.Settings(quiet_hours="22:00-09:00", night_auto_advance=10)  # An older file's 夜间托管.
EVERY_DAY = (1, 2, 3, 4, 5, 6, 7)


def schedule(sid, start, end, days=(1, 2, 3, 4, 5), level=None, wait=None, enabled=True):
    return Schedule(sid, sid, enabled, tuple(days), start, end, level, wait)


def v2(*schedules, quiet="22:00-09:00", **fields):
    """Settings whose file holds ``autonomy_v2``: 全量托管 with ``schedules``."""
    return butler_settings.Settings(quiet_hours=quiet, autonomy_v2=Autonomy(**{"scope_mode": ALL_EXCEPT, "schedules": schedules,
                                                                                **fields}))


def question(**extra):
    return {"id": "fmt", "header": "格式", "question": "导出用哪种格式？", "night_auto": True, "kind": "other",
            "options": [{"label": "CSV（推荐）"}, {"label": "JSON"}], **extra}


def card(*questions, **extra):
    return {"token": "b" * 16, "topic_id": "t" * 16, "chat_id": "oc_chat", "job_id": 7, "status": "pending",
            "blocking": True, "created_at": MON_DAY, "question_message_id": "om_q", "questions": list(questions or [question()]),
            **extra}


def went_on(at_, topic="t" * 16, by=None):
    """One of ``topic``'s cards answered at ``at_``: by 自动推进 (``by`` None), else by ``by`` ({party, channel})."""
    when = datetime.datetime.fromtimestamp(at_, ZONE).isoformat()
    row = {"topic_id": topic, "status": "answered", "answered_at": when}
    if by is None:
        return {**row, "response_kind": night.KIND, "answer_by": {"party": "bridge", "channel": "auto"}}
    return {**row, "response_kind": "form", "answer_by": by}


def edited(settings, now, **payload):
    """``settings`` after the page's 托管 change ``payload``."""
    fields, _ = night.edit(settings, payload, now)
    return dataclasses.replace(settings, **fields)


class MigrationTest(unittest.TestCase):
    def test_a_new_file_starts_by_hand_and_an_older_ones_night_or_busy_keeps_going_on(self):
        fresh = night.autonomy_of(butler_settings.Settings(quiet_hours="22:00-09:00"))
        self.assertEqual((fresh.scope_mode, fresh.schedules), (ALLOWLIST, butler_settings.PRESETS))
        self.assertFalse(any(each.enabled for each in fresh.schedules))
        self.assertIsNone(night.window(butler_settings.Settings(quiet_hours="22:00-09:00"), TUE_NIGHT))
        # 夜间托管: 全量托管, a schedule every day in the 夜间免打扰 hours, its wait and cap the 标准 level's.
        found = night.autonomy_of(dataclasses.replace(ON, night_auto_advance=20, max_per_topic=3))
        self.assertEqual(found.scope_mode, ALL_EXCEPT)
        self.assertEqual(found.schedules[0], Schedule("legacy_night", "夜间", True, EVERY_DAY, "22:00", "09:00"))
        self.assertEqual(found.schedules[1:], butler_settings.PRESETS)
        self.assertEqual((found.levels.standard.wait_minutes, found.levels.standard.max_per_topic), (20, 3))
        opened = night.window(ON, TUE_NIGHT)
        self.assertEqual((opened.mode, opened.label, opened.level, opened.wait, opened.cap), ("night", "夜间", "standard", 600, 2))
        self.assertEqual((opened.start, opened.end), (at(14, 22), at(15, 9)))
        # Until the block is written it follows the 夜间免打扰 hours as it always did: moved, or off.
        moved = night.autonomy_of(dataclasses.replace(ON, quiet_hours="23:00-07:00")).schedules[0]
        self.assertEqual((moved.start, moved.end, moved.enabled), ("23:00", "07:00", True))
        self.assertFalse(night.autonomy_of(dataclasses.replace(ON, quiet_hours="off")).schedules[0].enabled)
        self.assertIsNone(night.window(dataclasses.replace(ON, quiet_hours="off"), TUE_NIGHT))
        # 忙碌托管: the temporary window with its own wait; the night schedule on only when it returns to 夜间托管.
        busy = dataclasses.replace(ON, autonomy_mode="busy", busy_since=MON_DAY - 600, busy_until=MON_DAY + 7200,
                                   busy_return_mode="manual", busy_wait_minutes=5)
        found = night.autonomy_of(busy)
        self.assertEqual(found.temp_window, TempWindow(MON_DAY - 600, MON_DAY + 7200, "忙碌托管", None, 5))
        self.assertFalse(found.schedules[0].enabled)
        opened = night.window(busy, MON_DAY)
        self.assertEqual((opened.mode, opened.wait, opened.end), ("busy", 300, MON_DAY + 7200))

    def test_the_block_written_is_read_back_whole_and_an_older_bridges_write_leaves_the_older_fields(self):
        settings = edited(ON, MON_DAY, op="schedule_save", schedule={
            "id": "lunch", "label": "午休", "enabled": True, "days": [1, 2, 3, 4, 5], "start": "12:00", "end": "13:30",
            "level": "light", "wait_minutes": 12})
        settings = edited(settings, MON_DAY, op="temp_start", span="2h", level="trust", confirm=True, label="开会")
        with tempfile.TemporaryDirectory() as tmp:
            butler_settings.save(Path(tmp), settings)
            data = json.loads((Path(tmp) / butler_settings.FILE).read_text(encoding="utf-8"))
            self.assertEqual(data["autonomy_v2"]["version"], 2)
            self.assertEqual(butler_settings.load(Path(tmp)), settings)
        # An older Bridge writes the fields it knows only: what is left reads as the older fields say (``migrated``).
        older = butler_settings.from_json({key: value for key, value in data.items() if key != "autonomy_v2"})
        self.assertIsNone(older.autonomy_v2)
        self.assertEqual((older.autonomy_mode, older.busy_until, older.busy_return_mode), ("busy", MON_DAY + 7200, "night"))


class RollbackTest(unittest.TestCase):
    """The 托管模式 fields beside the block (``legacy``): an older Bridge reading the file never goes on where this one would not,
    sooner, or more often."""

    SCENES = {
        "paused": dict(paused_until=butler_settings.UNTIL_RESUMED),
        "only picked topics": dict(scope_mode=ALLOWLIST),
        "lunch only": {},
        "workdays only": {},
        "every night": {},
        "temporary 信任 window over the nights": {},
    }

    def scene(self, name):
        lunch = schedule("lunch", "12:00", "13:30", level="light", wait=12)
        nights = schedule("nights", "21:00", "10:00", EVERY_DAY, wait=15)
        workdays = schedule("workdays", "22:00", "09:00")
        if name == "lunch only":
            return v2(lunch)
        if name == "workdays only":
            return v2(workdays)
        if name == "every night":
            return v2(nights, lunch)
        if name == "temporary 信任 window over the nights":
            return edited(v2(nights), MON_DAY, op="temp_start", span="4h", level="trust", confirm=True)
        return v2(nights, **self.SCENES[name])

    def test_the_older_fields_say_no_more_than_the_block(self):
        expected = {"paused": "manual", "only picked topics": "manual", "lunch only": "manual", "workdays only": "manual",
                    "every night": "night", "temporary 信任 window over the nights": "busy"}
        for name, mode in expected.items():
            with self.subTest(name):
                settings = self.scene(name)
                fields = night.legacy(settings, MON_DAY)
                self.assertEqual(fields["autonomy_mode"], mode)
                self.assertLessEqual(fields["max_per_topic"], 3)
                older = butler_settings.from_json({key: value for key, value in butler_settings.to_json(
                    dataclasses.replace(settings, **fields)).items() if key != "autonomy_v2"})
                # Every half hour of the week: where the older fields open a window, the block opens one, its wait no
                # shorter and its cap no larger.
                for step in range(7 * 48):
                    now = MON_DAY + step * 1800
                    old, new = night.window(older, now), night.window(settings, now)
                    if old is None:
                        continue
                    self.assertIsNotNone(new, datetime.datetime.fromtimestamp(now, ZONE))
                    self.assertGreaterEqual(old.wait, new.wait)
                    self.assertLessEqual(old.cap, new.cap)
        nights = night.legacy(self.scene("every night"), MON_DAY)
        self.assertEqual((nights["night_auto_advance"], nights["max_per_topic"]), (15, 1))  # The longest wait, the smallest cap.
        busy = night.legacy(self.scene("temporary 信任 window over the nights"), MON_DAY)
        self.assertEqual((busy["busy_until"], busy["busy_return_mode"], busy["busy_wait_minutes"]), (MON_DAY + 4 * 3600, "night", 5))
        self.assertEqual(night.legacy(ON, MON_DAY), {})  # A file without the block: its own fields are what holds.


class QuietHoursApartTest(unittest.TestCase):
    def test_the_schedules_and_the_quiet_hours_no_longer_follow_each_other(self):
        lunch = v2(schedule("lunch", "12:00", "13:30"))
        found = night.window(lunch, MON_LUNCH)
        self.assertEqual((found.label, found.start, found.end), ("lunch", at(14, 12), at(14, 13, 30)))
        self.assertIsNone(night.window(lunch, TUE_NIGHT))  # 夜间免打扰, no 托管.
        self.assertTrue(quiet_hours.quiet(TUE_NIGHT, settings=lunch))  # Its notices are still held back.
        self.assertFalse(quiet_hours.quiet(MON_LUNCH, settings=lunch))
        self.assertEqual(night.window(dataclasses.replace(lunch, quiet_hours="off"), MON_LUNCH), found)
        self.assertEqual(night.hours_words(lunch), "12:00-13:30")
        # Across midnight it belongs to the day it starts on; 00:00-24:00 is the whole day.
        monday_night = v2(schedule("late", "22:00", "09:00", days=(1,)))
        self.assertIsNotNone(night.window(monday_night, TUE_NIGHT))
        self.assertIsNone(night.window(monday_night, at(15, 23)))
        whole = night.window(v2(schedule("sat", "00:00", "24:00", days=(6,))), SAT_NOON)
        self.assertEqual((whole.start, whole.end), (at(12, 0), at(13, 0)))


class OverlapTest(unittest.TestCase):
    def test_where_schedules_overlap_the_safest_holds(self):
        settings = v2(schedule("nights", "22:00", "09:00"), schedule("morning", "07:00", "10:00", EVERY_DAY, "light", 20))
        both = night.window(settings, at(15, 8))
        self.assertEqual((both.level, both.wait, both.cap, both.label), ("light", 1200, 1, "nights、morning"))
        self.assertEqual((both.start, both.end), (at(14, 22), at(15, 10)))  # The stretch they make together.
        self.assertEqual(night.overlaps(settings.autonomy_v2, MON_DAY), [["nights", "morning"]])
        one = night.window(settings, at(15, 9, 30))
        self.assertEqual((one.level, one.wait, one.cap, one.label), ("light", 1200, 1, "morning"))
        # A schedule only ever lowers the default level, never raises it.
        low = v2(schedule("lunch", "12:00", "13:30", level="standard"), default_level="light")
        self.assertEqual(night.window(low, MON_LUNCH).level, "light")
        # The temporary window holds above the schedules while it is on.
        busy = edited(settings, at(15, 8), op="temp_start", span="2h")
        self.assertEqual(night.window(busy, at(15, 8, 30)).mode, "busy")


class LevelsTest(unittest.TestCase):
    def window_at(self, level):
        settings = edited(v2(), MON_DAY, op="temp_start", span="2h", level=level, confirm=True)
        return night.window(settings, MON_DAY + 60)

    def test_each_level_lets_through_what_it_allows_and_the_red_lines_hold_at_every_level(self):
        several = card(question(), question(id="cols"))
        stuck = card(question(kind="blocked"))
        trust, standard, light = self.window_at("trust"), self.window_at("standard"), self.window_at("light")
        self.assertEqual((trust.wait, trust.cap, trust.max_hours), (300, 5, 4))
        self.assertEqual((light.wait, light.cap), (900, 1))
        self.assertEqual(night.admission(several, trust, MON_DAY + 60), "")
        self.assertEqual(night.admission(stuck, trust, MON_DAY + 60), "")
        for found in (standard, light):
            with self.subTest(found.level):
                self.assertEqual(night.admission(card(), found, MON_DAY + 60), "")
                self.assertEqual(night.refusal(several, found), "一张卡有几道题，这一档要用户本人看")
                self.assertEqual(night.refusal(stuck, found), "要用户本人定")
        red = {
            **{kind: question(kind=kind) for kind in ("deploy", "delete", "spend", "send", "occupy", "owner_asked")},
            "deploy words": question(question="要不要部署上线到本机？"), "merge": question(question="测完直接合入主干吗？"),
            "approval": question(options=[{"label": "同意（推荐）", "grants_approval": True}, {"label": "不同意"}]),
            "secret": question(isSecret=True), "multiple choice": question(multiple=True),
            "no recommended": question(options=[{"label": "CSV"}, {"label": "JSON"}]), "not marked": question(night_auto=False),
            "blocked said by its words": question(kind="blocked", question="要不要删掉旧目录？"),
        }
        for name, each in red.items():
            with self.subTest(name):
                self.assertTrue(night.refusal(card(each), trust))
                self.assertTrue(night.refusal(card(question(), {**each, "id": "x"}), trust))  # One of several holds the card.
        self.assertEqual(night.stamp(card(question(kind="deploy")), edited(v2(), MON_DAY, op="temp_start", span="2h",
                                                                            level="trust", confirm=True), MON_DAY + 60), {})

    def test_trust_is_never_the_default_and_opens_only_when_confirmed(self):
        for payload, why in (({"op": "default_level", "level": "trust"}, night.TRUST_DEFAULT),
                             ({"op": "temp_start", "span": "2h", "level": "trust"}, night.TRUST_CONFIRM),
                             ({"op": "schedule_save", "schedule": {"id": "t", "label": "信任", "enabled": True, "days": [1],
                                                                   "start": "09:00", "end": "10:00", "level": "trust"}},
                              "周期时段只能设轻度或标准，信任档只能在临时窗里单独开"),
                             ({"op": "level_rule", "level": "light", "allow_multi_q": True},
                              "轻度档只放行单题、常规的确认，不能打开这一项"),
                             ({"op": "level_rule", "level": "trust", "max_hours": 9}, "信任档的连续托管小时数要在 2 到 8 之间")):
            with self.subTest(payload["op"]), self.assertRaisesRegex(ValueError, why):
                night.edit(v2(), payload, MON_DAY)
        # A file that says 信任 is the default reads as 标准.
        self.assertEqual(butler_settings.autonomy_from_json({"default_level": "trust"}).default_level, "standard")


class FuseTest(unittest.TestCase):
    def test_trust_stops_a_topic_after_its_hours_since_the_owner_last_answered_and_after_its_cap(self):
        start = MON_DAY - 5 * 3600
        found = night.window(edited(v2(), start, op="temp_start", span=12 * 60, level="trust", confirm=True), start + 60)
        first = start + 600
        past = [went_on(first), went_on(first + 3600)]
        self.assertEqual(night.limit(card(), found, first + 4 * 3600 - 60, past), "")
        self.assertEqual(night.limit(card(), found, first + 4 * 3600, past), "已连续自动推进 4 小时，停下来等你把关")
        # The owner answered one of its cards since: the hours count from the first that went on after that.
        owner = went_on(first + 1800, by={"party": "owner", "channel": "feishu"})
        self.assertEqual(night.limit(card(), found, first + 4 * 3600, [*past, owner]), "")
        # A lead's answer, or another topic's card, is not the owner's word.
        lead = went_on(first + 1800, by={"party": "lead", "channel": "lead"})
        self.assertTrue(night.limit(card(), found, first + 4 * 3600, [*past, lead]))
        self.assertEqual(night.limit(card(topic_id="u" * 16), found, first + 4 * 3600, past), "")
        self.assertEqual(night.limit(card(), found, first + 7200, [went_on(first + n) for n in range(5)]),
                         "这次忙碌托管已自动推进 5 次，停下来等你把关")
        # 标准 has no such hours.
        standard = night.window(edited(v2(), start, op="temp_start", span=12 * 60), start + 60)
        self.assertEqual(night.limit(card(), standard, first + 6 * 3600, past[:1]), "")


class EditTest(unittest.TestCase):
    def test_the_pages_changes_and_their_receipts(self):
        fields, receipt = night.edit(v2(), {"op": "temp_start", "span": "4h"}, MON_DAY)
        settings = dataclasses.replace(v2(), **fields)
        self.assertEqual(settings.autonomy_v2.temp_window, TempWindow(MON_DAY, MON_DAY + 4 * 3600, "忙碌托管", None, None))
        self.assertEqual(receipt, "已开临时窗「忙碌托管」：标准托管到 19:00")
        self.assertEqual(night.edit(settings, {"op": "temp_extend"}, MON_DAY)[1], "已延长 1 小时：临时窗到 20:00")
        near = edited(settings, MON_DAY, op="temp_start", span=12 * 60 - 30)
        self.assertEqual(night.edit(near, {"op": "temp_extend"}, MON_DAY)[1],
                         "只延长了 30 分钟：临时窗最多开到现在起 12 小时，已延到上限 03:00")
        with self.assertRaisesRegex(ValueError, night.TEMP_OVER):
            night.edit(settings, {"op": "temp_extend"}, MON_DAY + 5 * 3600)
        self.assertEqual(night.edit(settings, {"op": "temp_end"}, MON_DAY)[1], "已提前结束临时窗，回到待机")
        # A page before 101 moving only the end (+1 小时): the window keeps its wait, the level's, not the older field's.
        light = edited(settings, MON_DAY, op="temp_level", level="light")
        moved = night.from_v1(light, night.switch(light, night.BUSY_EXTEND, MON_DAY), MON_DAY)["autonomy_v2"].temp_window
        self.assertEqual((moved.until, moved.level, moved.wait_minutes), (MON_DAY + 5 * 3600, "light", None))
        # Under 只托勾选 nothing goes on yet: the receipt says so.
        self.assertIn(night.ALLOWLIST_EMPTY, night.edit(butler_settings.Settings(), {"op": "temp_start", "span": "2h"}, MON_DAY)[1])
        # 全部暂停: until resumed, an hour, the next 09:00; opening a window resumes.
        paused = edited(settings, MON_DAY, op="pause", span="tomorrow")
        self.assertEqual(paused.autonomy_v2.paused_until, at(15, 9))
        self.assertEqual(paused.autonomy_mode, "manual")  # The older fields too.
        self.assertEqual(edited(paused, MON_DAY, op="temp_start", span="2h").autonomy_v2.paused_until, 0.0)
        self.assertEqual(night.edit(v2(), {"op": "resume"}, MON_DAY), ({}, "没有变化"))
        full = v2(*(schedule(f"s{n}", "01:00", "02:00") for n in range(8)))
        with self.assertRaisesRegex(ValueError, night.SCHEDULE_FULL):
            night.edit(full, {"op": "schedule_save", "schedule": {"id": "s9", "label": "九", "enabled": True, "days": [1],
                                                                   "start": "03:00", "end": "04:00"}}, MON_DAY)
        self.assertEqual(len(edited(full, MON_DAY, op="schedule_remove", id="s0").autonomy_v2.schedules), 7)
        with self.assertRaisesRegex(ValueError, "不认识的托管改动"):
            night.edit(v2(), {"op": "nuke"}, MON_DAY)
        self.assertEqual(tuple(night.EDITS), night.OPS)

    def test_what_is_over_is_taken_out(self):
        settings = edited(edited(v2(), MON_DAY, op="temp_start", span="2h"), MON_DAY, op="pause", span="1h")
        self.assertEqual(night.expired(settings, MON_DAY + 60), {})
        once = night.expired(settings, MON_DAY + 3600)
        self.assertEqual((once["autonomy_v2"].paused_until, once["autonomy_mode"]), (0.0, "busy"))
        over = night.expired(dataclasses.replace(settings, **once), MON_DAY + 7200)
        self.assertEqual((over["autonomy_v2"].temp_window, over["autonomy_mode"]), (None, "manual"))


class CardWordsTest(unittest.TestCase):
    def test_a_card_says_its_window_and_level_and_keeps_them_once_it_went_on(self):
        lunch = v2(schedule("lunch", "12:00", "13:30", level="light"))
        stamped = {**card(), **night.stamp(card(), lunch, MON_LUNCH)}
        self.assertEqual(stamped["auto_advance"]["label"], "lunch")
        self.assertEqual(night.hint(stamped), "lunch自动推进（轻度托管）：12:45 前没人回，就按推荐项继续")
        self.assertTrue(night.note(stamped).startswith("（lunch自动推进：用户 15 分钟没回"))
        self.assertIsNotNone(night.NOTE_START.match(night.note(stamped)))
        answered = {**stamped, "status": "answered", "response_kind": night.KIND}
        self.assertEqual(night.settled(answered), "lunch已自动推进")
        self.assertIn("「lunch」时段 15 分钟没人回", night.settled_words(answered))
        view = web_pairing.lesser(answered, "answered", "night_auto")
        self.assertEqual((view["auto_advance_mode"], view["auto_advance_level"], view["auto_advance_label"]),
                         ("night", "light", "lunch"))
        busy = edited(v2(), MON_DAY, op="temp_start", span="2h", level="trust", confirm=True)
        went = {**card(), **night.stamp(card(), busy, MON_DAY), "status": "answered", "response_kind": night.KIND}
        view = web_pairing.lesser(went, "answered", "night_auto")
        self.assertEqual((view["auto_advance_mode"], view["auto_advance_level"]), ("busy", "trust"))
        self.assertEqual(night.settled(went), "忙碌托管已自动推进")
        self.assertIn("忙碌托管期间", web_pairing.settled_words(went))


class WatcherTest(QuestionFixture, unittest.TestCase):
    def write(self, settings):
        butler_settings.save(self.ctx_topic.state_dir, settings)

    def save(self, token, stamp_with=None, now=MON_DAY, **extra):
        saved = {**self.record, "token": token, "questions": [question()], "created_at": now - 3600,
                 "question_message_id": "om_q", **extra}
        if stamp_with is not None:
            saved.update(night.stamp(saved, stamp_with, now))
        path = self.ctx_topic.state_dir / "questions" / f"{token}.json"
        path.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
        return path

    def read(self, path):
        return json.loads(path.read_text(encoding="utf-8"))

    def tick(self, now):
        topics = SimpleNamespace(target=lambda state, topic, chat: (self.app, self.ctx_topic, {"chat_id": chat}))
        watcher = NightAutoAdvance(self.app.runtime, topics)
        with mock.patch.object(self.app.questions, "paint_question_state") as paint:
            answered = watcher.tick(SimpleNamespace(state_dir=self.ctx_topic.state_dir), now=now)
        return answered, paint

    def test_pausing_drops_every_stamp_at_the_next_look_and_the_card_never_goes_on(self):
        settings = edited(v2(), MON_DAY, op="temp_start", span="2h")
        path = self.save("c" * 16, settings)
        self.assertIn("auto_advance", self.read(path))
        paused = edited(settings, MON_DAY + 60, op="pause", span="until_resumed")
        self.write(paused)
        self.assertEqual(night.verdict(self.read(path), paused, MON_DAY + 600), "托管已全部暂停")
        answered, paint = self.tick(MON_DAY + 600)
        self.assertEqual(answered, [])
        self.assertNotIn("auto_advance", self.read(path))
        paint.assert_called_once()
        self.assertEqual(self.read(path)["status"], "pending")

    def test_a_lower_level_stamps_again_from_now_or_drops_what_it_no_longer_allows(self):
        trust = edited(v2(), MON_DAY, op="temp_start", span="2h", level="trust", confirm=True)
        single = self.save("c" * 16, trust)
        several = self.save("e" * 16, trust, questions=[question(), question(id="cols")])
        self.assertEqual(self.read(several)["auto_advance"]["level"], "trust")
        lowered = edited(trust, MON_DAY + 60, op="temp_level", level=None)
        self.write(lowered)
        answered, paint = self.tick(MON_DAY + 120)
        self.assertEqual(answered, [])
        self.assertNotIn("auto_advance", self.read(several))  # 标准 does not take a card of several questions.
        again = self.read(single)["auto_advance"]
        self.assertEqual((again["level"], again["wait"], again["at"]), ("standard", 600, MON_DAY + 120 + 600))
        self.assertEqual(paint.call_count, 2)
        self.assertEqual(self.tick(MON_DAY + 120 + 600)[0], ["c" * 16])

    def test_a_card_already_waiting_when_a_window_opens_gets_its_whole_wait_from_then(self):
        waiting = self.save("c" * 16, created_at=MON_DAY - 5 * 3600)
        held = self.save("e" * 16, night_auto_held=True)
        failed = self.save("f" * 16, auto_advance_failed=True)
        unmarked = self.save("d" * 16, questions=[question(night_auto=False)])
        not_shown = self.save("9" * 16, question_message_id="")
        self.write(v2())
        self.assertEqual(self.tick(MON_DAY)[0], [])  # No window: nothing stamped.
        self.assertNotIn("auto_advance", self.read(waiting))
        opened = edited(v2(), MON_DAY, op="temp_start", span="2h")
        self.write(opened)
        answered, paint = self.tick(MON_DAY + 30)
        self.assertEqual(answered, [])  # Never at once, however long it waited before.
        self.assertEqual(self.read(waiting)["auto_advance"]["at"], MON_DAY + 30 + 600)
        for path in (held, failed, unmarked, not_shown):
            self.assertNotIn("auto_advance", self.read(path))
        paint.assert_called_once()
        self.assertEqual(self.tick(MON_DAY + 30 + 600)[0], ["c" * 16])

    def test_only_new_cards_once_the_owner_says_so(self):
        waiting = self.save("c" * 16)
        self.write(edited(edited(v2(), MON_DAY, op="scope", retroactive_stamp=False), MON_DAY, op="temp_start", span="2h"))
        self.assertEqual(self.tick(MON_DAY + 30)[0], [])
        self.assertNotIn("auto_advance", self.read(waiting))

    def test_an_answer_that_keeps_failing_marks_the_card_never_to_be_stamped_again(self):
        settings = edited(v2(), MON_DAY, op="temp_start", span="2h")
        path = self.save("c" * 16, settings)
        self.write(settings)
        topics = SimpleNamespace(target=lambda state, topic, chat: (self.app, self.ctx_topic, {"chat_id": chat}))
        watcher = NightAutoAdvance(self.app.runtime, topics)
        ctx = SimpleNamespace(state_dir=self.ctx_topic.state_dir)
        with mock.patch.object(self.app.questions, "submit_answer", side_effect=RuntimeError("boom")), \
                mock.patch.object(self.app.questions, "paint_question_state"):
            for n in range(3):
                watcher.tick(ctx, now=MON_DAY + 600 + n * 30)
            watcher.tick(ctx, now=MON_DAY + 700)
        saved = self.read(path)
        self.assertNotIn("auto_advance", saved)
        self.assertIs(saved["auto_advance_failed"], True)

    def test_the_watcher_ends_the_temporary_window_and_a_pause_and_writes_the_older_fields_again(self):
        settings = edited(edited(v2(schedule("nights", "21:00", "10:00", EVERY_DAY)), MON_DAY, op="temp_start", span="2h"),
                          MON_DAY, op="pause", span="1h")
        self.write(settings)
        self.tick(MON_DAY + 3600)
        saved = butler_settings.load(self.ctx_topic.state_dir)
        self.assertEqual((saved.autonomy_v2.paused_until, saved.autonomy_mode), (0.0, "busy"))
        self.tick(MON_DAY + 7200)
        saved = butler_settings.load(self.ctx_topic.state_dir)
        self.assertEqual((saved.autonomy_v2.temp_window, saved.autonomy_mode), (None, "night"))


class ContractTest(SettingsCase):
    def op(self, **payload):
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value="oc_dm"):
            return self.ops.run({"kind": "settings", "op_id": "op1", "payload": payload})

    def test_the_config_carries_autonomy_v2_beside_the_older_view(self):
        self.assertEqual(web_sync.CONTRACT_VERSION, 101)
        self.assertIn("autonomy", web_settings.CHANGES)
        config = self.snap()["config"]
        self.assertIn("autonomy", config)  # The older view stays while pages before 101 are in use.
        found = config["autonomy_v2"]
        self.assertEqual((found["version"], found["materialized"], found["paused"], found["scope"]["default_mode"]),
                         (2, False, False, "allowlist"))
        self.assertEqual(found["now"]["on"], False)
        self.assertEqual(found["limits"]["trust"]["max_hours"], [2, 8])
        self.assertEqual(found["schedules_max"], 8)

    def test_the_page_changes_autonomy_and_the_older_rows_keep_working_on_it(self):
        state = self.ctx.state_dir
        write_json(state / butler_settings.FILE, {"quiet_hours": "22:00-09:00", "night_auto_advance": 10})
        self.assertEqual(self.op(what="autonomy", op="temp_start", span="2h", level="light")[0], "done")
        saved = butler_settings.load(state)
        self.assertEqual((saved.autonomy_v2.scope_mode, saved.autonomy_v2.temp_window.level), (ALL_EXCEPT, "light"))
        self.assertEqual((saved.autonomy_mode, saved.busy_return_mode), ("busy", "night"))
        config = self.snap()["config"]
        self.assertEqual((config["autonomy_v2"]["materialized"], config["autonomy_v2"]["now"]["source"]), (True, "temp"))
        self.assertEqual(config["autonomy"]["mode"], "busy")
        self.assertEqual(self.op(what="autonomy", op="nuke")[0], "failed")
        self.assertEqual(self.op(what="autonomy", op="default_level", level="trust")[0], "failed")
        # A page before 101 picks 严格手动: made on the block, every schedule off, the window ended.
        self.assertEqual(self.op(what="row", kind=settings_rows.AUTONOMY_MODE, option="manual")[0], "done")
        saved = butler_settings.load(state)
        self.assertIsNone(saved.autonomy_v2.temp_window)
        self.assertFalse(any(each.enabled for each in saved.autonomy_v2.schedules))
        self.assertEqual(saved.autonomy_mode, "manual")
        # And 夜间托管 again: the night schedule back on, its wait from the row.
        self.assertEqual(self.op(what="row", kind=settings_rows.NIGHT_AUTO_ADVANCE, option="20")[0], "done")
        saved = butler_settings.load(state)
        self.assertTrue(next(each for each in saved.autonomy_v2.schedules if each.id == "legacy_night").enabled)
        self.assertEqual((saved.autonomy_v2.levels.standard.wait_minutes, saved.autonomy_mode, saved.night_auto_advance),
                         (20, "night", 20))

    def test_new_quiet_hours_write_the_older_fields_again_beside_the_block(self):
        state = self.ctx.state_dir
        write_json(state / butler_settings.FILE, {"quiet_hours": "22:00-09:00", "night_auto_advance": 10})
        self.assertEqual(self.op(what="autonomy", op="scope", retroactive_stamp=False)[0], "done")
        self.assertEqual(butler_settings.load(state).autonomy_mode, "night")
        # Wider 夜间免打扰 hours than the schedule: an older Bridge would go on in the hour the block does not.
        self.assertEqual(self.op(what="row", kind=settings_rows.QUIET_HOURS, option="21:00-09:00")[0], "done")
        saved = butler_settings.load(state)
        self.assertEqual((saved.quiet_hours, saved.autonomy_mode), ("21:00-09:00", "manual"))
        self.assertIsNotNone(night.window(saved, TUE_NIGHT))  # The block itself is not touched.


if __name__ == "__main__":
    unittest.main()
