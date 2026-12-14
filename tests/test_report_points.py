"""用量战报 v2.2：逐日账本（app/panels/report_days.py）和 12 组新看点（app/panels/report_points.py ``extend``）的数、
低用量时的退路，主战场的代号和脱敏，以及文案里数撑不起的说法（core/report_copy.py ``OVERCLAIM``）。"""
from __future__ import annotations

import errno
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from support.records import write_job
from covey.app import assist
from covey.app.panels import report_data, report_days, report_points, report_view, usage_report
from covey.core import jobs, projects, report_copy, topics, turn_source
from covey.core.state import write_json

ZONE = "Asia/Shanghai"
T0 = 1793721600.0  # 2026-11-04 00:00 in UTC+8, a Wednesday.
H = 3600.0
DAY = 86400.0
NOW = T0 + 15 * H
D = T0 - DAY  # Yesterday, the daily edition's day.
V21 = ("hours", "workdays", "peak", "peak_at", "night_hours", "night_days", "weekend_hours", "created", "done", "stopped",
       "settled", "pass_rate", "questions", "ask_every", "tools", "top_tool", "streak", "days", "active_days", "best_day",
       "hot_hour")
V22 = ("busy_hours", "parallel_avg", "over10_hours", "topics_active", "nonstop", "nonstop_record", "owner_inputs",
       "minutes_per_input", "rounds_per_input", "sleep", "sleeps", "last_word_at", "night_share", "weekday_avg",
       "weekend_avg", "pass_streak", "delegation", "wow", "deep_think_share", "models_by_hours", "tokens", "reply", "agree",
       "answered_by", "hands", "fiercest", "battlefield", "records", "near_records")
_zone = None


def setUpModule():
    global _zone
    _zone = os.environ.get("TZ")
    os.environ["TZ"] = ZONE
    time.tzset()


def tearDownModule():
    if _zone is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = _zone
    time.tzset()


def iso(seconds):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))


def turn(start, end=None, status="done", harness="claude", **fields):
    """A job record a backend ran from ``start`` to ``end`` (None: still running)."""
    timings = {"backend_requested": start, **({"execution_finished": end} if end is not None else {})}
    return {"harness_id": harness, "backend": harness, "status": status, "created_at": iso(start), "timings": timings,
            "session_id": "s", **fields}


def words(at, message_id, **fields):
    """A message of the owner's that no backend ran (a 补充 joined to a running turn): his words, no hours."""
    return {"status": "done", "created_at": iso(at), "message_id": message_id, **fields}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state, self.n = Path(tmp.name), 0
        write_json(self.state / "bot-identity.json", {"app_id": "cli_fake", "owner": "ou_fake_owner_0001",
                                                      "owner_name": "张三"})

    def put(self, record):
        self.n += 1
        write_job(self.state, f"k{self.n}", job_id=self.n, **record)

    def found(self, now=NOW):
        return report_data.scan(self.state, now)

    def points(self, period="daily", day=D, now=NOW, found=None):
        found = self.found(now) if found is None else found
        return report_points.extend(report_data.figures(period, now, found, day if period == "daily" else None),
                                    period, now, found)

    def topic(self, topic_id, repos=(), project=None):
        """topic.json for ``topic_id``: ``repos`` as (name, mode, source); ``project`` (id, name) it is a member of."""
        data = {"chat_id": "oc_fake", "repos": [{"name": name, "path": f"/absolute/{name}", "mode": mode, "source": source}
                                                for name, mode, source in repos]}
        if project:
            data["project"] = {"id": project[0], "role": "thread"}
            write_json(self.state / "projects" / f"{project[0]}.json", {"id": project[0], "name": project[1]})
        write_json(self.state / "topics" / topic_id / "topic.json", data)


class ViewTest(Base):
    """The three views keep every v2.1 field and add v2.2's, a quiet day hiding what it cannot say."""

    def test_every_view_has_the_old_and_the_new_fields(self):
        self.put(turn(D + 9 * H, D + 10 * H))
        self.put(turn(T0 + 9 * H, T0 + 11 * H))
        views = usage_report.refresh(self.state, NOW)["views"]
        for key in ("daily", "daily_live", "weekly_7d"):
            m = views[key]["metrics"]
            self.assertEqual([name for name in (*V21, *V22) if name not in m], [], key)
        hidden = views["daily"]["hidden"]
        for name in ("topics_active", "nonstop", "leverage", "sleep", "delegation", "wow", "reply", "hands",
                     "battlefield", "records"):
            self.assertIn(name, hidden)  # One hour of one round: nothing of these is worth a line.
        self.assertTrue((self.state / "usage-report" / report_days.LEDGER).is_file())


class ActivityTest(Base):
    def test_topics_and_the_longest_stretch_tolerate_a_short_handover(self):
        self.put(turn(D, D + 6 * H, topic_id="a" * 16))
        self.put(turn(D + 6 * H + 30, D + 12 * H, topic_id="b" * 16))  # 30 s after: no stop.
        self.put(turn(D + 12 * H + 300, D + 13 * H, topic_id="c" * 16))  # 5 min after: a stop.
        m = self.points()["metrics"]
        self.assertEqual(m["topics_active"], 3)
        self.assertEqual(m["nonstop"], {"hours": 12.0, "from": "11-03 00:00", "to": "11-03 12:00", "ongoing": False})
        self.assertEqual(report_days.longest([(0, 50), (50.5, 120), (300, 360)], gap=60), (120, 0, 120))
        self.assertEqual(report_days.longest([(0, 10), (70, 80)], gap=60), (10, 0, 10))

    def test_a_stretch_still_running_is_ongoing_and_a_short_one_is_left_out(self):
        self.put(turn(T0 + 1 * H, None, status="running"))  # Running since 01:00.
        view = self.points(day=T0, found=self.found())
        self.assertEqual(view["metrics"]["nonstop"]["to"], "11-04 15:00")
        self.assertTrue(view["metrics"]["nonstop"]["ongoing"])
        self.assertNotIn("nonstop", view["hidden"])
        self.put(turn(D + 9 * H, D + 11 * H, topic_id="a" * 16))
        self.assertTrue({"nonstop", "topics_active"} <= set(self.points()["hidden"]))

    def test_a_closed_day_is_not_still_running(self):
        self.put(turn(D + 1 * H, None, status="running"))  # Since 01:00 yesterday, and still running.
        view = self.points()  # Yesterday's edition, closed: the stretch ends with the day.
        self.assertEqual(view["metrics"]["nonstop"], {"hours": 23.0, "from": "11-03 01:00", "to": "11-04 00:00",
                                                      "ongoing": False})
        self.assertTrue(self.points(day=T0)["metrics"]["nonstop"]["ongoing"])  # Today's, not over yet.

    def test_hidden_goes_by_the_printed_tenths(self):
        for _ in range(10):
            self.put(turn(D + 1 * H, D + 1 * H + 1692))  # With the one below, 11 at once for 0.47 hours: printed 0.5.
        self.put(turn(D + 1 * H, D + 1 * H + 21456))  # 5.96 hours on the clock: printed 6.0.
        view = self.points()
        self.assertEqual((view["metrics"]["busy_hours"], view["metrics"]["over10_hours"]), (6.0, 0.5))
        self.assertFalse({"busy_hours", "over10_hours"} & set(view["hidden"]))


class LeverageTest(Base):
    def test_each_thing_the_owner_said_counts_once(self):
        self.put(turn(D + 9 * H, D + 13 * H, message_id="om_1"))  # His own message.
        relay = turn_source.stamp(turn_source.RELAY, asserted_by=turn_source.PARTY_OWNER, origin={"message_id": "om_2"})
        self.put(turn(D + 10 * H, D + 11 * H, message_id="main-1", turn_source=relay))  # The butler hands it on…
        self.put(turn(D + 10 * H, D + 12 * H, message_id="main-2", turn_source=relay))  # …to two topics: one sentence.
        answer = turn_source.stamp(turn_source.ANSWER, asserted_by=turn_source.PARTY_OWNER,
                                   origin={"question": "q1", "message_id": "om_3"})
        self.put(turn(D + 14 * H, D + 15 * H, message_id="answer-q1", turn_source=answer))
        self.put(words(D + 9.5 * H, "om_4"))  # A 补充 joined to the running turn.
        lead = turn_source.stamp(turn_source.LEAD, origin={"topic": "f" * 16})
        self.put(turn(D + 16 * H, D + 18 * H, message_id="lead-1", turn_source=lead))  # A lead's, not his.
        self.put(turn(D + 18 * H, D + 19 * H, message_id="auto-retry-9-1",
                      turn_source=turn_source.stamp(turn_source.RELAY, asserted_by=turn_source.PARTY_OWNER,
                                                    origin={"message_id": "om_5"})))  # A retry is no new sentence.
        m = self.points()["metrics"]
        self.assertEqual(m["owner_inputs"], 4)
        self.assertEqual(m["minutes_per_input"], round(m["hours"] * 60 / 4, 1))
        self.assertEqual(m["rounds_per_input"], round(m["created"] / 4, 1))

    def test_fewer_than_three_sentences_give_no_ratio(self):
        self.put(turn(D + 9 * H, D + 19 * H, message_id="om_1"))
        view = self.points()
        self.assertEqual((view["metrics"]["owner_inputs"], view["metrics"]["minutes_per_input"]), (1, None))
        self.assertIn("leverage", view["hidden"])


class SleepTest(Base):
    def test_the_night_from_his_last_word_to_his_first(self):
        self.put(words(D - 1 * H, "om_a"))  # 23:00 the evening before.
        self.put(words(D + 1 * H + 600, "om_b"))  # 01:10: his last word of the night.
        self.put(turn(D + 1.5 * H, D + 5.5 * H, topic_id="a" * 16))
        self.put(turn(D + 2 * H, D + 7 * H, topic_id="b" * 16))
        self.put(turn(D + 3 * H, D + 4 * H, status="failed", topic_id="b" * 16))
        self.put(words(D + 8 * H + 2400, "om_c"))  # 08:40: back.
        view = self.points()
        self.assertEqual(view["metrics"]["sleep"], {"date": "2026-11-03", "from": "01:10", "to": "08:40", "away_hours": 7.5,
                                                    "ai_hours": 10.0, "done": 2, "topics": 2})
        self.assertEqual(view["metrics"]["sleeps"], [view["metrics"]["sleep"]])
        self.assertEqual(view["metrics"]["last_word_at"], "01:10")
        self.assertNotIn("sleep", view["hidden"])

    def test_no_morning_word_yet_or_an_early_evening_is_left_out(self):
        self.put(words(T0 - 3 * H, "om_a"))  # 21:00: not late enough to be 最晚收工.
        self.put(turn(T0 + 1 * H, T0 + 5 * H))
        view = self.points(day=T0)  # Today, and he has not said a word since 06:00.
        self.assertIsNone(view["metrics"]["sleep"])
        self.assertIsNone(view["metrics"]["last_word_at"])
        self.assertTrue({"sleep", "last_word_at"} <= set(view["hidden"]))


class StreakTest(Base):
    def test_only_a_stopped_round_breaks_the_streak(self):
        at = D - DAY + 1 * H
        for status in ["done"] * 5 + ["cancelled"] + ["done"] * 4 + ["failed"]:
            fields = {"cancel_requested_by": "card"} if status == "cancelled" else {}
            self.put(turn(at, at + 600, status=status, **fields))
            at += 900
        at = D + 1 * H
        for _ in range(25):
            self.put(turn(at, at + 600))
            at += 900
        yesterday = self.points()["metrics"]["pass_streak"]
        self.assertEqual((yesterday["current"], yesterday["best_in_period"], yesterday["record"]), (25, 25, 25))
        before = self.points(day=D - DAY)["metrics"]["pass_streak"]
        self.assertEqual(before["best_in_period"], 9)  # The one he stopped himself neither breaks nor counts.
        quiet = self.points(day=D - 2 * DAY)
        self.assertIn("pass_streak", quiet["hidden"])

    def test_a_short_current_streak_is_not_named(self):
        self.put(turn(D + 1 * H, D + 2 * H))
        self.assertIsNone(self.points()["metrics"]["pass_streak"]["current"])

    def day_by_day(self, statuses, kept_on=()):
        """One round a day for each of ``statuses``, the last ending at D + 1 h + 10 min; the ledger written (``keep``) after
        each day whose number is in ``kept_on``; the pass streak after the last."""
        folder, count = usage_report.folder(self.state), len(statuses)
        for n, status in enumerate(statuses):
            start = D + (n - count + 1) * DAY + H
            with mock.patch("covey.core.jobs.utc_now_iso", return_value=iso(start + 600)):
                self.put(turn(start, start + 600, status=status))
            if n in kept_on or n == count - 1:
                found = report_days.keep(folder, self.found(start + H), start + H, log=print)
        return self.points("weekly_7d", found=found, now=D + 2 * H)["metrics"]["pass_streak"], found

    def test_a_streak_longer_than_the_days_read_goes_on_from_the_ledger(self):
        """Thirty-one days of one round done a day: every round is read, the rows made again are the last thirty, the day
        before them is the ledger's row (its ``pass``), joined day by day."""
        streak, found = self.day_by_day(["done"] * 31, kept_on=(29,))
        self.assertEqual(len([run for run in found.runs if run.counted]), 31, "all of them read")
        self.assertEqual(len(report_days.fresh(found, D + 2 * H)["rows"]), report_days.WINDOW_DAYS, "the 30 days made again")
        self.assertEqual((streak["current"], streak["record"]), (31, 31))
        self.assertEqual(found.ledger["current"], 31)
        again = report_days.keep(usage_report.folder(self.state), found, D + 2 * H, log=print)
        self.assertEqual((again.ledger["current"], again.ledger["streak"]["count"]), (31, 31), "none counted twice")

    def test_days_that_leave_the_window_keep_their_part(self):
        """The ledger written every day for 35 days: each day that left the window keeps the one round it counted."""
        streak, found = self.day_by_day(["done"] * 35, kept_on=range(35))
        self.assertEqual((streak["current"], streak["record"]), (35, 35))
        first = found.ledger["rows"][report_days.date_of(D - 34 * DAY + H)]["pass"]  # Five days before the 30 read.
        self.assertEqual((first["head"], first["cut"]), (1, False))

    def test_a_stop_after_the_ledger_breaks_the_joined_streak(self):
        streak, found = self.day_by_day(["done"] * 30 + ["failed"], kept_on=(29,))
        self.assertEqual((streak["current"], streak["record"]), (None, 30))
        self.assertEqual(found.ledger["current"], 0)

    def test_a_ledger_with_a_gap_is_not_joined(self):
        """Its last row is from before the days read, the days between not in it: the streak is counted again from the
        rounds read; a record of before the days read stays."""
        folder = usage_report.folder(self.state)
        folder.mkdir()
        passed = {"head": 50, "head_at": D - 40 * DAY, "cut": False, "tail": 0, "tail_at": None, "best": 0, "best_at": None}
        write_json(folder / report_days.LEDGER, {"v": 1, "rows": {report_days.date_of(D - 40 * DAY): {
            **dict.fromkeys(report_days.ROW_FIELDS, 0), "pass": passed}}, "streak": {"count": 50, "at": D - 40 * DAY}})
        self.put(turn(D + H, D + 2 * H))
        found = report_days.keep(folder, self.found(), NOW, log=print)
        self.assertEqual((found.ledger["current"], found.ledger["streak"]["count"]), (1, 50))

    def test_the_record_of_a_ledger_of_before_stays(self):
        """A ledger written before ``pass``: its record ended in the days read, but its start is out of them; counted again
        from them it would be smaller. It stays, write after write."""
        folder = usage_report.folder(self.state)
        folder.mkdir()
        write_json(folder / report_days.LEDGER, {"v": 1, "rows": {report_days.date_of(D - 40 * DAY): dict.fromkeys(
            report_days.ROW_FIELDS, 0)}, "streak": {"count": 40, "at": D - DAY}})
        self.put(turn(D + H, D + 2 * H))
        for _ in range(2):
            found = report_days.keep(folder, self.found(), NOW, log=print)
            self.assertEqual((found.ledger["current"], found.ledger["streak"]["count"]), (1, 40))
        self.assertEqual(found.ledger["streak_floor"], {"count": 40, "at": D - DAY})

    def one_waits(self):
        """Twenty-four rounds done yesterday and, between the 12th and the 13th, one that waits for an answer; the ledger
        written. The waiting one's key."""
        at = D + H
        for n in range(25):
            self.put(turn(at, at + 600, status="waiting_user" if n == 12 else "done"))
            at += 900
        first = report_days.keep(usage_report.folder(self.state), self.found(), NOW, log=print)
        self.assertEqual((first.ledger["current"], first.ledger["streak"]["count"]), (24, 24))
        return "k13"

    def again(self):
        """The ledger written again: (current, record, best of yesterday)."""
        found = report_days.keep(usage_report.folder(self.state), self.found(), NOW, log=print)
        best = self.points(found=found)["metrics"]["pass_streak"]["best_in_period"]
        return found.ledger["current"], found.ledger["streak"]["count"], best

    def test_a_round_answered_after_the_ledger_counts(self):
        """The answer came after the ledger was written: the round goes on and is done, between rounds already counted."""
        jobs.transition_job_record(self.state, self.one_waits(), ("waiting_user",), status="continued")
        self.assertEqual(self.again(), (25, 25, 25))

    def test_a_round_stopped_after_the_ledger_breaks_what_it_had_joined(self):
        """It waited, then it was stopped: the record of 24 written before falls to the 12 on each side of it."""
        jobs.transition_job_record(self.state, self.one_waits(), ("waiting_user",), status="interrupted")
        self.assertEqual(self.again(), (12, 12, 12))

    def test_a_round_put_in_late_is_counted_where_it_ended(self):
        """A failed round whose record came after the ledger was written, ended between rounds already counted."""
        self.one_waits()
        self.put(turn(D + H + 5 * 900, D + H + 5 * 900 + 700, status="failed"))
        self.assertEqual(self.again(), (18, 18, 18))  # The 7th to the 25th, but the one that waits.

    def test_rounds_that_end_at_the_same_time_go_by_their_number(self):
        """A failed round and a done one end in the same second: the one with the higher number is the later, however the
        records are read."""
        self.put(turn(D + H, D + 2 * H, status="failed"))
        self.put(turn(D + H, D + 2 * H))
        for _ in range(2):
            found = report_days.keep(usage_report.folder(self.state), self.found(), NOW, log=print)
            self.assertEqual(found.ledger["current"], 1)
        runs = sorted(found.runs, key=lambda run: -run.number)  # Read the other way round: the same.
        self.assertEqual(report_days.passes(runs)["tail"], 1)


class DelegationTest(Base):
    def test_the_leads_their_share_and_the_topics_they_sent_work_to(self):
        lead = lambda topic: turn_source.stamp(turn_source.LEAD, origin={"topic": topic})  # noqa: E731
        self.put(turn(D + 9 * H, D + 11 * H, topic_id="a" * 16, turn_source=lead("1" * 16)))
        self.put(turn(D + 9 * H, D + 11 * H, topic_id="b" * 16, turn_source=lead("1" * 16)))
        self.put(turn(D + 12 * H, D + 13 * H, topic_id="c" * 16, turn_source=lead("2" * 16)))
        self.put(turn(D + 14 * H, D + 15 * H, message_id="om_1"))
        self.put({"status": "cancelled", "created_at": iso(D + 16 * H), "message_id": "lead-9", "topic_id": "d" * 16,
                  "turn_source": lead("3" * 16)})  # Cancelled while queued: no backend ran it, no dispatch.
        view = self.points()
        self.assertEqual(view["metrics"]["delegation"], {"lead_share": round(5 / 6, 4), "leads": 2, "dispatches": 3,
                                                          "topics": 3})
        self.assertNotIn("delegation", view["hidden"])
        self.put(turn(D + 1 * H, D + 21 * H, message_id="om_2"))  # His own 20 hours more: the leads' 5 of 26, under a fifth.
        self.assertIn("delegation", self.points()["hidden"])


class WeekOverWeekTest(Base):
    def test_the_same_stretch_a_week_earlier(self):
        for back in range(13, 6, -1):
            self.put(turn(T0 - back * DAY + 9 * H, T0 - back * DAY + 11 * H))
        for back in range(6, -1, -1):
            self.put(turn(T0 - back * DAY + 9 * H, T0 - back * DAY + 12 * H))
        view = self.points("weekly_7d")
        self.assertEqual(view["metrics"]["wow"], {"hours": {"this": 21.0, "last": 14.0, "change": 0.5},
                                                  "created": {"this": 7, "last": 7, "change": 0.0},
                                                  "inputs": {"this": 0, "last": 0, "change": None}})
        self.assertIn("wow", self.points()["hidden"])  # The daily edition has none.

    def test_less_than_two_weeks_of_history_has_nothing_to_compare(self):
        for back in range(9, -1, -1):
            self.put(turn(T0 - back * DAY + 9 * H, T0 - back * DAY + 12 * H))
        view = self.points("weekly_7d")
        self.assertIsNone(view["metrics"]["wow"])
        self.assertIn("wow", view["hidden"])


class EngineTest(Base):
    def test_deep_thinking_models_by_hours_and_tokens(self):
        tokens = {"input_tokens": 1000, "cache_read_tokens": 900, "output_tokens": 50}
        self.put(turn(D + 1 * H, D + 5 * H, effort="xhigh", model="flux/gemini-4-neon-261118", **tokens))
        self.put(turn(D + 5 * H, D + 7 * H, effort="max", model="opus", **tokens))
        self.put(turn(D + 7 * H, D + 9 * H, effort="high", model="gpt-6.3-astra", **tokens))
        view = self.points()
        m = view["metrics"]
        self.assertEqual(m["deep_think_share"], 0.75)
        self.assertEqual(m["models_by_hours"], [{"name": "Gemini 4 Neon", "share": 0.5}, {"name": "GPT-6.3 Astra", "share": 0.25},
                                                {"name": "Opus", "share": 0.25}])
        self.assertEqual(m["tokens"], {"input": 3000, "cache_ratio": 0.9, "output": 150, "untracked": 0})
        self.assertFalse({"deep_think_share", "models_by_hours", "tokens"} & set(view["hidden"]))
        self.put(turn(D + 10 * H, D + 11 * H, effort="low"))  # No token counts: one round of four untracked.
        self.put(turn(D + 11 * H, D + 20 * H, effort="low", **tokens))
        self.assertTrue({"deep_think_share", "tokens"} <= set(self.points()["hidden"]))


class QuestionTest(Base):
    def ask(self, at, **fields):
        self.n += 1
        write_json(self.state / "questions" / f"q{self.n}.json",
                   {"token": f"q{self.n}", "created_at": at, "question_message_id": f"om_q{self.n}", **fields})

    def test_how_fast_he_answers_what_he_picks_and_who_answered(self):
        self.put(turn(D + 8 * H, D + 20 * H))
        for n, seconds in enumerate((30, 60, 120, 240, 600, 1200)):
            at = D + 9 * H + n * 3600
            self.ask(at, status="answered", answered_at=at + seconds, answer_by={"party": "owner", "channel": "card"},
                     chose_recommended={"a": n % 2 == 0, "b": True})
        self.ask(D + 16 * H, status="answered", answered_at=D + 16 * H + 5, answer_by={"party": "lead", "channel": "tool"})
        self.ask(D + 17 * H, status="pending")
        view = self.points()
        self.assertEqual(view["metrics"]["reply"], {"count": 6, "median_s": 180.0, "p25_s": 75.0, "p75_s": 510.0,
                                                    "within5_share": 0.6667, "fastest_s": 30.0, "slowest_s": 1200.0})
        self.assertEqual(view["metrics"]["agree"], {"picked": 9, "counted": 12})
        self.assertEqual(view["metrics"]["answered_by"], {"owner": 6, "butler": 0, "lead": 1, "auto": 0})
        self.assertFalse({"reply", "agree", "answered_by"} & set(view["hidden"]))
        self.assertEqual(view["metrics"]["questions"], 8)  # v2.1's count of the cards is the same read.

    def test_few_answers_and_only_his_own_are_left_out(self):
        self.put(turn(D + 8 * H, D + 20 * H))
        self.ask(D + 9 * H, status="answered", answered_at=D + 9 * H + 40, answer_by={"party": "owner", "channel": "card"})
        view = self.points()
        self.assertEqual((view["metrics"]["reply"]["count"], view["metrics"]["reply"]["fastest_s"]), (1, 40.0))
        self.assertTrue({"reply", "agree", "answered_by"} <= set(view["hidden"]))


class HandsTest(Base):
    def test_the_counts_add_up_and_the_fiercest_round(self):
        tokens = {"input_tokens": 1000, "cache_read_tokens": 900, "output_tokens": 50}
        self.put(turn(D + 1 * H, D + 3 * H, hands={"commands": 300, "failed_commands": 3, "edits": 10, "files": 4,
                                                   "subagents": 2}, **tokens))
        self.put(turn(D + 3 * H, D + 4 * H, hands={"commands": 20, "failed_commands": 0, "edits": 1, "files": 1,
                                                   "subagents": 0}))
        view = self.points()
        self.assertEqual(view["metrics"]["hands"], {"commands": 320, "failed": 3, "edits": 11, "files": 5, "subagents": 2,
                                                    "untracked": 0})
        self.assertEqual(view["metrics"]["fiercest"], {"commands": 300, "subagents": 2, "tokens": 1050})
        self.assertFalse({"hands", "fiercest"} & set(view["hidden"]))
        self.put(turn(D + 5 * H, D + 6 * H))  # A round from before the counts: one of three untracked.
        self.assertIn("hands", self.points()["hidden"])

    def test_a_daily_fiercest_round_needs_two_hundred_commands(self):
        self.put(turn(D + 1 * H, D + 3 * H, hands={"commands": 120, "failed_commands": 0, "edits": 0, "files": 0,
                                                   "subagents": 0}))
        self.assertIn("fiercest", self.points()["hidden"])
        self.assertNotIn("fiercest", self.points("weekly_7d")["hidden"])  # The weekly one names it whatever its size.
        self.put(turn(D + 3 * H, D + 4 * H, hands={"commands": "5", "failed_commands": -1}))  # Unreadable: untracked.
        self.assertEqual(self.points()["metrics"]["hands"]["untracked"], 1)


class BattlefieldTest(Base):
    def test_by_repository_then_by_project_and_codes_when_the_name_is_hidden(self):
        self.topic("a" * 16, [("covey", "write", "cli")], project=("proj001", "Covey 体验"))
        self.topic("b" * 16, [("covey", "read", "declared"), ("covey-internal", "read", "declared")])
        self.topic("c" * 16, [("secret-only-read", "read", "touched")])  # Only read: not where it works.
        self.put(turn(D + 1 * H, D + 5 * H, topic_id="a" * 16, chat_id="oc_fake", title="机密话题标题"))
        self.put(turn(D + 6 * H, D + 8 * H, topic_id="b" * 16, chat_id="oc_fake"))
        self.put(turn(D + 9 * H, D + 10 * H, topic_id="c" * 16, chat_id="oc_fake"))
        field = self.points()["metrics"]["battlefield"]
        self.assertEqual(field, {"by": "repo", "rows": [{"name": "covey", "code": "仓库 A", "share": round(5 / 7, 4)},
                                                         {"name": "covey-internal", "code": "仓库 B", "share": round(1 / 7, 4)}],
                                 "unassigned": round(1 / 7, 4), "count": 2,
                                 "hardest": {"days": 1, "rounds": 1, "hours": 4.0}})
        self.put(turn(D + 10 * H, D + 14 * H, topic_id="c" * 16, chat_id="oc_fake"))  # Unassigned past 30%: by project.
        field = self.points()["metrics"]["battlefield"]
        self.assertEqual((field["by"], field["rows"]), ("project", [{"name": "Covey 体验", "code": "专项 A",
                                                                     "share": round(4 / 11, 4)}]))
        hidden = report_view.build(self.state, "daily", NOW, self.found(), hide_name=True)
        self.assertEqual(hidden["metrics"]["battlefield"]["rows"][0]["name"], "专项 A")
        text = json.dumps(usage_report.refresh(self.state, NOW)["views"], ensure_ascii=False)
        for canary in ("a" * 16, "机密话题标题", "/absolute/", "secret-only-read", "oc_fake"):
            self.assertNotIn(canary, text)

    def test_a_round_past_midnight_is_two_days_and_one_ending_at_it_is_one(self):
        self.topic("a" * 16, project=("proj001", "跨天"))
        self.put(turn(D - H, D + H, topic_id="a" * 16, chat_id="oc_fake"))
        self.assertEqual(self.points("weekly_7d")["metrics"]["battlefield"]["hardest"], {"days": 2, "rounds": 1, "hours": 2.0})
        self.topic("b" * 16, project=("proj001", "跨天"))
        self.put(turn(D - 4 * H, D, topic_id="b" * 16, chat_id="oc_fake"))
        self.assertEqual(self.points("weekly_7d")["metrics"]["battlefield"]["hardest"], {"days": 1, "rounds": 1, "hours": 4.0})

    def test_a_renamed_project_is_shown_by_its_new_name(self):
        """Only the project's record changes on a rename (core/projects.py set_name): the next report in the same process says it."""
        self.topic("a" * 16, project=("proj001", "旧名"))
        self.put(turn(D + H, D + 3 * H, topic_id="a" * 16, chat_id="oc_fake"))
        self.assertEqual(self.points("weekly_7d")["metrics"]["battlefield"]["rows"][0]["name"], "旧名")
        self.assertEqual(projects.set_name(self.state, "proj001", "新名"), (True, "新名"))
        self.assertEqual(self.points("weekly_7d")["metrics"]["battlefield"]["rows"][0]["name"], "新名")

    def test_its_project_comes_from_the_one_read_of_the_topic(self):
        """A second read of topic.json that fails (core/projects.py topic_project's) neither takes the topic out of its project
        nor is kept so; a first read that fails is not kept either."""
        self.topic("a" * 16, project=("proj001", "迁移账单"))
        with mock.patch.object(projects, "read_object", return_value={}):
            self.assertEqual(report_data.place_of(self.state, "a" * 16, "oc_fake").project, "迁移账单")
        self.topic("b" * 16, project=("proj001", "迁移账单"))
        with mock.patch.object(report_data, "read_object", return_value={}):
            self.assertEqual(report_data.place_of(self.state, "b" * 16, "oc_fake").project, "")
        self.assertEqual(report_data.place_of(self.state, "b" * 16, "oc_fake").project, "迁移账单")
        self.assertEqual(projects.topic_project(self.state, "b" * 16).id, "proj001")
        self.topic("b" * 16, project=("proj001", "迁移账单"), repos=[("covey", "write", "declared")])  # Changed since.
        with mock.patch.object(report_data, "read_object", return_value={}):
            self.assertEqual(report_data.place_of(self.state, "b" * 16, "oc_fake").project, "迁移账单", "as it was")
        self.assertEqual(report_data.place_of(self.state, "b" * 16, "oc_fake").repos, ("covey",), "read again next time")
        with mock.patch.object(projects, "read_object", return_value={}):
            self.topic("c" * 16, project=("proj001", "迁移账单"))
            self.assertIsNone(projects.topic_project(self.state, "c" * 16))
        self.assertEqual(projects.topic_project(self.state, "c" * 16).id, "proj001")  # Not kept as in none.

    def test_a_stat_of_the_topic_that_fails_now_keeps_its_project(self):
        """Its topic.json there but a stat of it failing now (a network disk's passing error): the daily and the 7-day reports
        name its project as the last read did (changed since or not), the next report looks again; one never read is read, not
        kept; a topic.json gone is a topic in no project."""
        self.topic("a" * 16, project=("proj001", "迁移账单"))
        self.put(turn(D + H, D + 5 * H, topic_id="a" * 16, chat_id="oc_fake"))
        self.assertEqual(self.points()["metrics"]["battlefield"]["rows"][0]["name"], "迁移账单")
        path, real = topics.topic_file(self.state, "a" * 16), Path.stat

        def stat(target, *args, **kwargs):
            if target.name == "topic.json":
                raise OSError(errno.EIO, "simulated EIO")
            return real(target, *args, **kwargs)
        with mock.patch.object(Path, "stat", stat):
            for period in ("daily", "weekly_7d"):
                self.assertEqual(self.points(period)["metrics"]["battlefield"]["rows"][0]["name"], "迁移账单", period)
        self.topic("a" * 16, project=("proj0002", "新专项"))
        with mock.patch.object(Path, "stat", stat):
            self.assertEqual(self.points("weekly_7d")["metrics"]["battlefield"]["rows"][0]["name"], "迁移账单", "as it was")
        self.assertEqual(self.points("weekly_7d")["metrics"]["battlefield"]["rows"][0]["name"], "新专项", "looked at again")
        self.topic("b" * 16, project=("proj001", "迁移账单"))
        with mock.patch.object(Path, "stat", stat):
            self.assertEqual(report_data.place_of(self.state, "b" * 16, "oc_fake").project, "迁移账单", "never read: read")
        self.assertNotIn((str(self.state), "b" * 16), report_data._places, "not kept without its stat")
        path.unlink()
        self.assertIsNone(self.points()["metrics"]["battlefield"])

    def test_nothing_registered_is_no_battlefield(self):
        self.put(turn(D + 1 * H, D + 5 * H, topic_id="a" * 16))
        view = self.points()
        self.assertIsNone(view["metrics"]["battlefield"])
        self.assertIn("battlefield", view["hidden"])


class LedgerTest(Base):
    def history(self, days, hours=2.0):
        for back in range(days, 1, -1):
            self.put(turn(T0 - back * DAY + 9 * H, T0 - back * DAY + 9 * H + hours * H))

    def test_a_record_broken(self):
        self.history(20)
        self.put(turn(T0 - 10 * DAY + 13 * H, T0 - 10 * DAY + 20.5 * H))  # 10-25: 9.5 hours, the record so far.
        self.put(turn(D + 9 * H, D + 19 * H))  # Yesterday: 10 hours.
        view = self.points()
        self.assertEqual(view["metrics"]["records"], [{"key": "hours", "value": 10.0, "previous": 9.5,
                                                       "previous_date": "2026-10-25"}])
        # One round, no topic, one at a time: under their floors, so not compared; the peak of 1 that every day has is no
        # 差一点 either.
        self.assertEqual(view["metrics"]["near_records"], [])
        self.assertEqual(set(view["hidden"]) & {"records", "near_records", "nonstop_record"}, {"near_records"})
        self.assertEqual(view["metrics"]["nonstop_record"], {"hours": 10.0, "from": "11-03 09:00", "to": "11-03 19:00"})

    def test_nearly_is_below_the_record_not_at_it(self):
        self.history(20)
        self.put(turn(T0 - 10 * DAY + 10 * H, T0 - 10 * DAY + 18 * H))  # 10-25: 10 hours, two at once at 10:00.
        self.put(turn(D + 9 * H, D + 17.5 * H))
        self.put(turn(D + 10 * H, D + 11 * H))  # Yesterday: 9.5 hours, two at once too.
        view = self.points()
        self.assertEqual(view["metrics"]["records"], [])
        # The peak of 2 ties 10-25's: compared (it is at the floor) and neither broken nor nearly.
        self.assertEqual(view["metrics"]["near_records"], [{"key": "hours", "value": 9.5, "record": 10.0,
                                                            "record_date": "2026-10-25"}])

    def weeks(self, today_hours):
        """10-15 to 10-28 at 1.5 hours a day (10.5 a week), then this week, 10-29 to today, at 3 a day; today ``today_hours``."""
        for back in range(20, 6, -1):
            self.put(turn(T0 - back * DAY + 9 * H, T0 - back * DAY + 10.5 * H))
        for back in range(6, 0, -1):
            self.put(turn(T0 - back * DAY + 9 * H, T0 - back * DAY + 12 * H))
        self.put(turn(T0 + 9 * H, T0 + (9 + today_hours) * H))
        return self.points("weekly_7d")

    def test_a_week_is_compared_with_the_weeks_that_ended_before_it(self):
        view = self.weeks(3.0)
        # Not with the 7 days that ended yesterday (10-28 to 11-03, 19.5 hours): six of them are this week's.
        self.assertEqual(view["metrics"]["records"], [{"key": "hours", "value": 21.0, "previous": 10.5,
                                                       "previous_date": "2026-10-28"}])
        self.assertEqual(view["metrics"]["near_records"], [])

    def test_a_week_twice_any_before_is_no_near_one(self):
        view = self.weeks(1.5)  # 19.5 hours: once a tie with the 7 days that ended yesterday.
        self.assertEqual(view["metrics"]["records"], [{"key": "hours", "value": 19.5, "previous": 10.5,
                                                       "previous_date": "2026-10-28"}])
        self.assertEqual(view["metrics"]["near_records"], [])

    def test_two_weeks_of_history_first(self):
        self.history(8)
        self.put(turn(D + 9 * H, D + 19 * H))
        view = self.points()
        self.assertEqual(view["metrics"]["records"], [])
        self.assertTrue({"records", "near_records", "nonstop_record"} <= set(view["hidden"]))

    def test_weekdays_and_weekends_from_the_first_day_with_work(self):
        self.history(20)
        self.put(turn(D + 9 * H, D + 11 * H))
        view = self.points()
        self.assertEqual((view["metrics"]["weekday_avg"], view["metrics"]["weekend_avg"]), (2.0, 2.0))
        self.assertNotIn("rhythm", view["hidden"])

    def test_fewer_than_three_weekend_days_have_no_average(self):
        self.history(5)  # 10-30 to 11-02: one weekend.
        view = self.points()
        self.assertEqual((view["metrics"]["weekday_avg"], view["metrics"]["weekend_avg"]), (None, None))
        self.assertIn("rhythm", view["hidden"])

    def test_the_ledger_keeps_older_days_and_the_bigger_records(self):
        self.history(5)
        folder = self.state / "usage-report"
        write_json(folder / report_days.LEDGER, {"v": 1, "rows": {"2026-09-01": dict.fromkeys(report_days.ROW_FIELDS, 1)},
                                                 "nonstop": {"hours": 200.0, "from": 1, "to": 2},
                                                 "streak": {"count": 1, "at": 3}, "junk": True})
        found = report_days.keep(folder, self.found(), NOW, log=print)
        kept = json.loads((folder / report_days.LEDGER).read_text())
        self.assertEqual(kept, found.ledger)
        self.assertIn("2026-09-01", kept["rows"])  # Older than the 30 days read: kept as it was.
        self.assertIn("2026-11-04", kept["rows"])
        self.assertEqual(len([date for date in kept["rows"] if date >= "2026-10-06"]), report_days.WINDOW_DAYS)
        self.assertEqual(kept["nonstop"]["hours"], 200.0)  # The bigger record stays.
        self.assertEqual(kept["streak"]["count"], 4)  # Four rounds done in a row beat the stored one.
        self.assertNotIn("junk", kept)

    def test_an_unreadable_ledger_is_not_written_over(self):
        self.history(3)
        folder = self.state / "usage-report"
        folder.mkdir()
        (folder / report_days.LEDGER).write_text("{not json")
        said = []
        found = report_days.keep(folder, self.found(), NOW, log=said.append)
        self.assertEqual((folder / report_days.LEDGER).read_text(), "{not json")
        self.assertTrue(said and "not written" in said[0])
        self.assertIn("2026-11-04", found.ledger["rows"])


class CopyTest(Base):
    """Lines that say more than the numbers do are not drawn, nor a 辅助模型 line that does."""

    def test_no_drawn_line_says_more_than_the_numbers(self):
        big = {"since": "2026-12-07", "until": "2026-12-13", "hidden": [], "series": {"hourly": [3.0] * 24},
               "metrics": {"hours": 900.0, "workdays": 112.5, "peak": 20, "peak_at": "14:32", "night_hours": 120.0,
                           "night_days": 7, "weekend_hours": 200.0, "created": 4000, "done": 3900, "stopped": 20,
                           "settled": 3920, "pass_rate": 0.995, "questions": 50, "ask_every": 80.0,
                           "tools": [{"name": "Claude Code", "share": 0.6}, {"name": "Codex", "share": 0.4}],
                           "top_tool": {"name": "Claude Code", "share": 0.6}, "streak": 60, "days": 7, "active_days": 7,
                           "best_day": {"date": "2026-12-12", "weekday": "周六", "hours": 185.0}, "hot_hour": 0}}
        for period in ("daily", "weekly_7d"):
            facts, filled = report_copy.facts_words(big, period)
            for kind in ("poster_templates", "share_captions"):
                usable = report_copy.usable(kind, period, facts, filled)
                self.assertTrue(usable, (period, kind))
                for entry in usable:
                    self.assertEqual(report_copy.overclaims(entry), "", entry["id"])
        flagged = {entry["id"] for kind in ("poster_templates", "share_captions") for entry in report_copy.bank()[kind]
                   if report_copy.overclaims(entry)}
        # 这 6 条绑定 story="nonstop" 且写了“没停过”，仅当本期主角是一口气时按 RELEASED 放行，平时不进抽签。
        self.assertEqual(flagged, {"p08", "p33", "p88", "s12", "s27", "s56"})
        for sample_bad in (
            {"title": "单日省出 10 个工作日", "sub": "合计 80 小时"},
            {"title": "你睡着时它加班 12 小时", "sub": "醒来直接收成品"},
            {"text": "全天 99% 一次过，准点下班"},
        ):
            self.assertTrue(report_copy.overclaims(sample_bad), sample_bad)

    def test_a_quip_that_says_too_much_is_refused_and_the_model_is_told(self):
        basis = {"hours": "17", "workdays": "2.1", "night_hours": "5", "pass_rate": "98%"}
        for raw in ("昨天 AI 跑了 17 小时，帮我省出 2.1 个工作日", "17 小时跑下来，完成率 98%，心里有底",
                    "凌晨跑了 5 小时，我睡着时它没闲着"):
            self.assertTrue(report_copy.quip_checked(raw, basis)[1].startswith("overclaim"), raw)
        self.assertEqual(report_copy.quip_checked("昨天 AI 跑了 17 小时，折合 2.1 个工作日，省心不少", basis)[1], "")
        self.put(turn(D + 1 * H, D + 4 * H))
        view = report_view.build(self.state, "daily", NOW, self.found())
        answer = json.dumps({"type": "result", "result": "昨天 AI 跑了 3 小时，节奏不错", "is_error": False})
        with mock.patch.object(assist, "ask", return_value=answer) as ask:
            report_view.quip(self.state, view, topics=mock.Mock(), log=lambda _: None)
        self.assertTrue(ask.call_args.args[1].endswith(report_copy.QUIP_RULES))


if __name__ == "__main__":
    unittest.main()
