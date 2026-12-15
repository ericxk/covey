"""用量战报 (app/panels/report_data.py, core/report_style.py, app/panels/usage_report.py): the numbers of a period from real job
records, what of a record may reach the snapshot, the shared palettes and copy, the day's pick, the picture /report sends and the
web page's ``usage_report`` item."""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from support import INHERITED_DATA_HOME
from support.records import write_job
from covey.app.panels import bot_menu, report_data, report_view, usage_report
from covey.app.web import web_sync as app_web_sync
from covey.core import browser_env, figure, job_archive, report_style, web_sync
from covey.core.jobs import job_file
from covey.core.state import write_json

ZONE = "Asia/Shanghai"
T0 = 1793721600.0  # 2026-11-04 00:00 in UTC+8, a Wednesday.
H = 3600.0
NOW = T0 + 15 * H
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


def turn(start, end=None, status="done", harness="claude", created=None, **fields):
    """A job record a backend ran from ``start`` to ``end`` (None: still running)."""
    timings = {"backend_requested": start, **({"execution_finished": end} if end is not None else {})}
    return {"harness_id": harness, "backend": harness, "status": status, "created_at": iso(start if created is None else created),
            "timings": timings, "session_id": "s", **fields}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state, self.n = Path(tmp.name), 0

    def put(self, record):
        self.n += 1
        write_job(self.state, f"k{self.n}", job_id=self.n, **record)

    def ask(self, at):
        self.n += 1
        write_json(self.state / "questions" / f"q{self.n}.json",
                   {"token": f"q{self.n}", "created_at": iso(at), "question_message_id": f"om_{self.n}"})

    def snap(self, period="today", now=NOW):
        return report_data.snapshot(period, now, report_data.scan(self.state, now))


class NumbersTest(Base):
    """A day's numbers from records whose times overlap: the sweep line, the clock, the quarters and the outcomes."""

    def setUp(self):
        super().setUp()
        self.put(turn(T0 + 1 * H, T0 + 3 * H, model="claude-opus-4-5-20251101", tool_step_count=10,
                      input_tokens=1000, cache_read_tokens=800, output_tokens=100,
                      measured_output_tokens=100, generation_seconds=2.0))
        self.put(turn(T0 + 2 * H, T0 + 4 * H, harness="codex", model="gpt-6", tool_step_count=5,
                      input_tokens=500, cache_read_tokens=0, output_tokens=50))
        self.put(turn(T0 + 2.5 * H, T0 + 2.75 * H, status="failed", model="claude-opus-4-5-20250929"))
        self.put(turn(T0 + 10 * H, T0 + 11 * H, status="cancelled", cancel_requested_by="card"))
        self.put(turn(T0 + 14 * H, None, status="running"))  # Still running: up to NOW.
        self.put(turn(T0 - 2 * H, T0 + 0.5 * H))  # Began yesterday: only its half hour after midnight is today's.
        self.ask(T0 + 5 * H)
        self.ask(T0 - 3 * H)  # Yesterday's question.

    def test_hours_clock_and_peak_by_sweep_line(self):
        snap = self.snap()
        # 2 + 2 + 0.25 + 1 + 1 (running) + 0.5 (from yesterday).
        self.assertAlmostEqual(snap["hours"], 6.75, places=3)
        # The clock: 00:00–00:30, 01:00–04:00, 10:00–11:00, 14:00–15:00.
        self.assertAlmostEqual(snap["busy_hours"], 5.5, places=3)
        # Two or more at once: 02:00–03:00.
        self.assertAlmostEqual(snap["parallel_hours"], 1.0, places=3)
        self.assertEqual(snap["peak"], 3)  # 02:30–02:45: A, B and C.
        self.assertEqual(snap["peak_at"], "02:30")
        self.assertEqual((snap["partial"], snap["cutoff"]), (True, "15:00"))

    def test_quarters_add_up_to_hours_and_the_night(self):
        snap = self.snap()
        self.assertEqual(len(snap["quarter"]), 96)
        self.assertEqual(len(snap["hourly"]), 24)
        for hour in range(24):
            self.assertAlmostEqual(snap["hourly"][hour], sum(snap["quarter"][hour * 4:hour * 4 + 4]), places=3)
        self.assertAlmostEqual(sum(snap["quarter"]), snap["hours"], places=3)
        self.assertAlmostEqual(snap["quarter"][10], 0.75)  # 02:30–02:45: three at once.
        self.assertAlmostEqual(snap["night_hours"], 4.75, places=3)  # 0.5 + 2 + 2 + 0.25, all before 07:00.
        self.assertEqual(snap["days"][0]["peak"], 3)

    def test_outcomes_leave_the_owners_stop_out_of_the_success_rate(self):
        tasks = self.snap()["tasks"]
        self.assertEqual(tasks["created"], 5)  # Yesterday's start was created yesterday.
        self.assertEqual((tasks["done"], tasks["stopped"], tasks["cancelled"], tasks["open"]), (2, 1, 1, 1))
        self.assertEqual(tasks["settled"], 3)
        self.assertAlmostEqual(tasks["success"], 2 / 3, places=4)

    def test_questions_steps_tokens_and_engines(self):
        snap = self.snap()
        self.assertEqual(snap["questions"], 1)
        self.assertEqual(snap["autonomy"], 5.0)  # Five turns to one question card.
        self.assertEqual(snap["tool_steps"], 15)
        tokens = snap["tokens"]
        self.assertEqual((tokens["input"], tokens["cache"], tokens["output"], tokens["total"]), (1500, 800, 150, 1650))
        self.assertAlmostEqual(tokens["cache_ratio"], 800 / 1500, places=4)
        self.assertEqual(tokens["speed"], 50.0)
        self.assertEqual(tokens["untracked"], 3)
        self.assertEqual([e["name"] for e in snap["engines"]], ["Claude Code", "Codex"])
        # Two dated ids of one model are one name, a Claude one its family's.
        self.assertEqual([m["name"] for m in snap["models"]], ["Opus", "GPT-6"])

    def test_a_week_has_its_days_and_yesterday_is_whole(self):
        week = self.snap("week")
        self.assertEqual(week["since"], "2026-11-02")  # The Monday.
        self.assertEqual([d["date"] for d in week["days"]], ["2026-11-02", "2026-11-03", "2026-11-04"])
        self.assertAlmostEqual(week["days"][1]["hours"], 2.0, places=3)  # Yesterday's 22:00–24:00.
        yesterday = self.snap("yesterday")
        self.assertEqual((yesterday["partial"], yesterday["cutoff"]), (False, "24:00"))
        self.assertAlmostEqual(yesterday["hours"], 2.0, places=3)
        self.assertEqual(yesterday["questions"], 1)


class ArchiveTest(Base):
    """Records already moved to jobs/archive/ still count (``archived_runs``: each read once), by the day they were created,
    and keep the streak going; one both in jobs/ and in the archive counts once."""

    def test_archived_records_count_and_keep_the_streak(self):
        for days_ago, hours in ((3, 1), (2, 2), (1, 1)):
            start = T0 - days_ago * 86400 + 9 * H
            self.put(turn(start, start + hours * H))
        self.put(turn(T0 + 1 * H, T0 + 2 * H))
        record = json.loads(job_file(self.state, "k1").read_text())
        self.assertTrue(job_archive.archive_one(self.state, job_file(self.state, "k1").name, job_archive.month_of(record),
                                                lambda _: True))
        self.assertFalse(job_file(self.state, "k1").exists())
        self.assertEqual(job_archive.entries(self.state),
                         ({job_file(self.state, "k1").name: job_archive.month_of(record)}, True))
        found = report_data.scan(self.state, NOW)
        self.assertEqual(found.first, "2026-11-01")  # Its creation's day, not its last change's.
        self.assertEqual(sorted(run.number for run in found.runs), [1, 2, 3, 4])
        with mock.patch.object(job_archive, "read_entry", side_effect=AssertionError("read again")):
            self.assertEqual(len(report_data.scan(self.state, NOW).runs), 4, "kept from the first read")
        # Put back in jobs/ while the manifest still says archived (a move under way): counted once, as jobs/ has it.
        job_file(self.state, "k1").write_text(json.dumps(record))
        self.assertEqual(sorted(run.number for run in report_data.scan(self.state, NOW).runs), [1, 2, 3, 4])
        job_file(self.state, "k1").unlink()
        seven = self.snap("7d")
        self.assertEqual([d["hours"] for d in seven["days"][-4:]], [1.0, 2.0, 1.0, 1.0])
        self.assertEqual((seven["streak"], seven["streak_from"]), (4, "2026-11-01"))
        self.assertEqual(seven["tasks"]["created"], 4)


    def test_an_archived_record_is_read_without_the_lock(self):
        """The first read of the archive takes long on a cold start: it holds no lock a /report at the same time waits on;
        a listing not read whole says so."""
        self.put(turn(T0 - 2 * 86400 + 9 * H, T0 - 2 * 86400 + 10 * H))
        record = json.loads(job_file(self.state, "k1").read_text())
        self.assertTrue(job_archive.archive_one(self.state, job_file(self.state, "k1").name, job_archive.month_of(record),
                                                lambda _: True))
        real = job_archive.read_entry

        def read(*args):
            self.assertFalse(report_data._archived_lock.locked(), "read under the lock")
            return real(*args)
        with mock.patch.object(job_archive, "read_entry", side_effect=read) as reading:
            found = report_data.scan(self.state, NOW)
        self.assertEqual((len(found.runs), found.archive_whole, reading.call_count), (1, True, 1))
        with mock.patch.object(job_archive, "_listing", return_value=({}, False)):
            self.assertEqual(job_archive.entries(self.state), ({}, False))
            self.assertFalse(report_data.scan(self.state, NOW).archive_whole)


class PrivacyTest(Base):
    """Only the whitelist reaches the snapshot, the cache and the page: no title, words, path, name, token or link."""
    CANARIES = ("机密专项代号", "/mnt/secret/repo", "张同事", "令牌原文不该出现", "https://intranet.example/x",
                "om_secret_chat", "ou_secret_user", "secret-finetune")

    def test_none_of_a_records_private_fields_reach_the_snapshot_or_cache(self):
        self.put(turn(T0 + 1 * H, T0 + 2 * H, model="secret-finetune-v1", harness="my-private-harness",
                      topic_id="t_机密专项代号", title="机密专项代号 的发布", prompt="帮张同事看 /mnt/secret/repo",
                      workspace="/mnt/secret/repo", chat_id="om_secret_chat", owner_open_id="ou_secret_user",
                      result_text="令牌是 令牌原文不该出现，见 https://intranet.example/x",
                      output_tokens=10, input_tokens=20))
        self.put(turn(T0 + 3 * H, T0 + 4 * H, model="claude-opus-5-5", output_tokens=5, input_tokens=5))
        latest = usage_report.refresh(self.state, NOW)
        text = json.dumps(latest, ensure_ascii=False) + (self.state / "usage-report" / "latest.json").read_text()
        for canary in self.CANARIES:
            self.assertNotIn(canary, text)
        snap = latest["periods"]["today"]["snap"]
        self.assertEqual({e["name"] for e in snap["engines"]}, {"其他引擎", "Claude Code"})
        self.assertEqual({m["name"] for m in snap["models"]}, {"其他模型", "Opus"})

    def test_a_run_keeps_only_its_whitelisted_fields(self):
        self.assertEqual({field.name for field in __import__("dataclasses").fields(report_data.Run)},
                         {"created", "start", "end", "counted", "ended", "number", "owner", "steps", "tokens", "rate", "engine",
                          "model", "effort", "topic", "source", "lead", "said", "hands"})
        run = report_data.run_of(turn(T0, T0 + H, topic_id="topic-secret-id", effort="XHigh", message_id="om_secret_words"))
        self.assertRegex(run.topic, r"^[0-9a-f]{12}$")  # The topic's id only as a hash: counted and matched, never shown.
        self.assertRegex(run.said, r"^[0-9a-f]{12}$")  # So is his message's.
        self.assertNotIn("topic-secret-id", repr(run))
        self.assertNotIn("om_secret_words", repr(run))
        self.assertEqual(run.effort, "xhigh")

    def test_model_names_are_public_ones_without_dates(self):
        # Claude Code's aliases (opus) name no version, its full ids do: both are the family's name, not two or three rows.
        cases = {"claude-sonnet-4-5-20250929": "Sonnet", "claude-opus-4-5-20251101[1m]": "Opus", "opus": "Opus",
                 "claude-opus-5": "Opus", "kiro-shared/claude-opus-5-5": "Opus", "opus[1m]": "Opus", "fable": "Fable",
                 "gpt-5-codex-2025-09-15": "GPT-5 Codex", "claude-opus-5-5": "Opus", "gemini-4-neon": "Gemini 4 Neon",
                 # A gateway's route ends in a six-figure YYMMDD date; six figures that are no date stay, and are no name.
                 "flux/gemini-4-neon-261118": "Gemini 4 Neon", "gemini-4-neon-261118[1m]": "Gemini 4 Neon",
                 "gpt-6.3-astra-261118": "GPT-6.3 Astra", "gpt-6.3-astra-261399": "其他模型",
                 "acme/secret-model": "其他模型", "/mnt/x/y": "其他模型", "": "其他模型", None: "其他模型"}
        for raw, name in cases.items():
            self.assertEqual(report_data.model_of(raw), name, raw)


class SharedLibraryTest(unittest.TestCase):
    """covey/assets/usage_report/: the palettes and copy the Bridge and the web page both read."""

    def test_every_palette_passes_wcag_contrast_and_the_groups_are_clear(self):
        palettes = report_style.palettes()
        self.assertGreaterEqual(len(palettes), 40)
        self.assertEqual(len({p["id"] for p in palettes}), len(palettes))
        for palette in palettes:
            self.assertEqual(report_style.audit(palette), [], palette["id"])
            self.assertIn(palette["mode"], ("light", "dark"))
        groups = {}
        for palette in palettes:
            groups.setdefault(palette["group"], []).append(palette)
        self.assertGreaterEqual(len(groups), 5)
        self.assertTrue(all(len(members) >= 6 for members in groups.values()))

    def test_the_contrast_formula_is_wcag_s(self):
        self.assertAlmostEqual(report_style.contrast("#000000", "#ffffff"), 21.0, places=2)
        self.assertAlmostEqual(report_style.contrast("#777777", "#ffffff"), 4.48, places=2)
        bad = dict(report_style.palettes()[0], muted=report_style.palettes()[0]["paper"])
        self.assertTrue(report_style.audit(bad))

    def test_copy_has_enough_lines_the_kept_jokes_and_no_ai_flavour(self):
        bank = report_style.copy_bank()
        templates, badges = bank["templates"], bank["badges"]
        self.assertGreaterEqual(len(templates), 60)
        self.assertGreaterEqual(len(badges), 30)
        text = json.dumps(bank, ensure_ascii=False)
        poster = (report_style.ASSETS / "poster.js").read_text(encoding="utf-8")
        for kept in ("说好一个个来呢？", "四桌加一", "五桌缺一", "偷偷加了钟？", "正字", "凌晨也有晚高峰", "熬夜的是机器", "手上有个排"):
            self.assertTrue(kept in text, kept)
        self.assertIn("省心放手比", poster)  # The poster's own label, not a line to pick.
        for cliche in ("！", "!", "赋能", "助力", "见证", "旅程", "不仅", "让我们", "满满", "硬核", "yyds", "绝绝子", "宝子",
                       "家人们", "打工人"):
            self.assertFalse(cliche in text, cliche)

    def test_every_line_fills_from_a_snapshot_and_badges_have_real_thresholds(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        snap = report_data.snapshot("week", NOW, report_data.Scan(runs=(), asked=(), days=frozenset()))
        facts, words = report_style.facts_words(snap)
        for entry in report_style.copy_bank()["templates"]:
            for field in ("title", "subtitle", "comment"):
                report_style.fill(entry[field], words)  # KeyError for a placeholder the snapshot does not give.
        for badge in report_style.copy_bank()["badges"]:
            report_style.fill(badge["why"], words)
            self.assertTrue(badge["when"], badge["id"])
            for field, _, _ in badge["when"]:
                self.assertIn(field, facts, badge["id"])

    def test_web_mirror_matches_shared_assets_byte_for_byte(self):
        web_dir = Path(__file__).resolve().parents[1] / "web" / "client" / "src" / "cv" / "usage-report"
        names = ("palettes.json", "copy.json", "poster.js")
        self.assertEqual({path.name for path in report_style.ASSETS.iterdir() if path.is_file()}, set(names))
        self.assertEqual({path.name for path in web_dir.iterdir() if path.is_file()}, set(names))
        for name in names:
            self.assertEqual(
                (web_dir / name).read_bytes(),
                (report_style.ASSETS / name).read_bytes(),
                f"{name} differs from web mirror; run `cd web && node scripts/sync-usage-report.mjs`",
            )


class PickTest(unittest.TestCase):
    """The day's pick: the same all day, not the colours or words of the days before, a seed for another."""
    FACTS = None

    @classmethod
    def setUpClass(cls):
        runs = tuple(report_data.run_of(turn(T0 + i * H, T0 + (i + 3) * H, input_tokens=10, output_tokens=5,
                                             tool_step_count=3)) for i in range(12))
        cls.FACTS = report_style.facts_words(report_data.snapshot("today", NOW, report_data.Scan(runs, (), frozenset())))[0]

    def test_the_same_day_and_period_pick_the_same(self):
        first = report_style.pick("2026-11-04", "today", self.FACTS)
        self.assertEqual(first, report_style.pick("2026-11-04", "today", self.FACTS))
        self.assertEqual(first, report_style.pick("2026-11-04", "today", self.FACTS, [first]))

    def test_a_year_of_days_never_repeats_the_day_befores_palette_group_or_copy(self):
        history, day = [], time.mktime((2026, 1, 1, 12, 0, 0, 0, 0, -1))
        for _ in range(365):
            date = time.strftime("%Y-%m-%d", time.localtime(day))
            chosen = report_style.pick(date, "today", self.FACTS, history)
            if history:
                before = history[-1]
                self.assertNotEqual(chosen["palette"], before["palette"], date)
                self.assertNotEqual(chosen["group"], before["group"], date)
                self.assertNotEqual(chosen["copy"], before["copy"], date)
                self.assertNotIn(chosen["copy"], [h["copy"] for h in history[-7:]], date)
            history.append(chosen)
            day += 86400
        self.assertGreater(len({h["palette"] for h in history}), 30)

    def test_a_seed_picks_another_and_must_be_plain(self):
        plain = report_style.pick("2026-11-04", "today", self.FACTS)
        seeded = [report_style.pick("2026-11-04", "today", self.FACTS, seed=f"s{i}") for i in range(6)]
        self.assertTrue(any((s["palette"], s["copy"]) != (plain["palette"], plain["copy"]) for s in seeded))
        self.assertEqual(seeded[0], report_style.pick("2026-11-04", "today", self.FACTS, seed="s0"))
        with self.assertRaises(ValueError):
            report_style.pick("2026-11-04", "today", self.FACTS, seed="../x")

    def test_lines_only_say_what_the_numbers_allow(self):
        bank = {entry["id"]: entry for entry in report_style.copy_bank()["templates"]}
        badges = {entry["name"]: entry for entry in report_style.copy_bank()["badges"]}
        self.assertTrue(report_style.allowed(badges["四桌加一"], {**self.FACTS, "peak": 17}))
        self.assertFalse(report_style.allowed(badges["四桌加一"], {**self.FACTS, "peak": 16}))
        self.assertFalse(report_style.allowed(badges["熬夜的是机器"], {**self.FACTS, "night": 3.0, "nightOwner": 2}))
        for entry in report_style.eligible(self.FACTS):
            self.assertTrue(report_style.allowed(bank[entry["id"]], self.FACTS))


class ReportTest(Base):
    """latest.json, the picks kept, /report and the butler's tool."""

    def setUp(self):
        super().setUp()
        for i in range(6):
            self.put(turn(T0 + i * H, T0 + (i + 2) * H, input_tokens=100, cache_read_tokens=60, output_tokens=10))

    def test_refresh_caches_six_periods_and_keeps_the_days_pick(self):
        latest = usage_report.refresh(self.state, NOW)
        self.assertEqual(set(latest["periods"]), set(report_data.PERIODS))
        self.assertEqual(set(latest["views"]), set(usage_report.VIEWS))
        self.assertEqual(set(usage_report.VIEWS), {"daily", "daily_live", "weekly_7d", "rolling_30d", "rolling_90d", "all"})
        self.assertEqual(latest["views"]["weekly_7d"]["v"], 2)
        today = latest["periods"]["today"]
        self.assertEqual(today["edition"]["palette"]["id"], today["pick"]["palette"])
        self.assertEqual(usage_report.cached(self.state), json.loads(json.dumps(latest)))
        again = usage_report.refresh(self.state, NOW + 900)
        self.assertEqual(again["periods"]["today"]["pick"], today["pick"])
        self.assertLess(len(json.dumps(latest, ensure_ascii=False).encode()), 64 * 1024)

    def test_report_words(self):
        Ask = usage_report.Ask
        self.assertEqual(usage_report.asked("/report"), Ask("daily"))
        self.assertEqual(usage_report.asked("/report 今日"), Ask("daily", live=True))
        self.assertEqual(usage_report.asked("/report 本周"), Ask("weekly_7d"))
        self.assertEqual(usage_report.asked("/战报 周报 换一张 隐藏姓名"), Ask("weekly_7d", reroll=True, hide_name=True))
        self.assertEqual(usage_report.asked("/report 匿名 换一张"), Ask("daily", reroll=True, hide_name=True))
        self.assertEqual(usage_report.asked("/report 上周"), Ask(""))  # No calendar weeks: the rolling periods only.
        self.assertIsNone(usage_report.asked("/reports"))
        self.assertIsNone(usage_report.asked("看看 /report"))

    def test_the_long_periods_by_their_usual_words(self):
        """近 30 天、近 90 天和全部 by the words people type, spaced around the number or not; 今日 goes with 日报 only."""
        Ask = usage_report.Ask
        for words, period in (("30天", "rolling_30d"), ("近 30 天", "rolling_30d"), ("最近30天", "rolling_30d"),
                              ("月报", "rolling_30d"), ("30d", "rolling_30d"), ("ROLLING_30D", "rolling_30d"),
                              ("90 天", "rolling_90d"), ("近90天", "rolling_90d"), ("季报", "rolling_90d"),
                              ("90d", "rolling_90d"), ("全部", "all"), ("全量", "all"), ("历史", "all"),
                              ("生涯", "all"), ("all", "all"), ("7 天", "weekly_7d"), ("近七天", "weekly_7d"),
                              ("最近七天", "weekly_7d"), ("最近三十天", "rolling_30d"), ("最近九十天", "rolling_90d"),
                              ("30天周报", "rolling_30d"), ("近 7 天周报", "weekly_7d")):
            self.assertEqual(usage_report.asked(f"/report {words}").period, period, words)
        self.assertEqual(usage_report.asked("/战报 近 90 天 换一张 隐藏姓名"), Ask("rolling_90d", reroll=True, hide_name=True))
        self.assertEqual(usage_report.asked("/report 今日 30天"), Ask("rolling_30d"))  # The last period word wins, without 今日.
        self.assertEqual(usage_report.asked("/report 全部 今日"), Ask("daily", live=True))
        self.assertEqual(usage_report.asked("/report 45天"), Ask(""))
        self.assertEqual(usage_report.asked("/report 30天换一张"), Ask("rolling_30d", reroll=True))  # Written as one word.
        self.assertEqual(usage_report.asked("/战报 隐藏姓名90天"), Ask("rolling_90d", hide_name=True))  # Glued before, too.
        self.assertEqual(usage_report.asked("/战报 换一张 近90天隐藏姓名"), Ask("rolling_90d", reroll=True, hide_name=True))
        for period in report_data.V2_PERIODS:  # Every period the tool and the page know is one /report knows too.
            self.assertEqual(usage_report.asked(f"/report {period}").period, period)
        self.assertIn("/report 30天", usage_report.HELP)
        self.assertIn("/report 全部", usage_report.HELP)

    def test_the_butlers_tool_takes_every_period_and_live_for_the_day_only(self):
        Ask = usage_report.Ask
        for period in report_data.V2_PERIODS:
            self.assertEqual(usage_report.tool_ask({"period": period}), Ask(period))
        self.assertEqual(usage_report.tool_ask({"period": "rolling_90d", "live": True}), Ask("rolling_90d"))
        self.assertEqual(usage_report.tool_ask({"period": "近 30 天", "hide_name": True}), Ask("rolling_30d", hide_name=True))
        self.assertEqual(usage_report.tool_ask({"period": "all", "reroll": True}), Ask("all", reroll=True))
        self.assertEqual(usage_report.tool_ask({"period": "last_week"}), Ask(""))
        self.assertEqual(usage_report.tool_ask({"period": "  "}), Ask("daily"))  # Blank: the default, not an unknown word.
        self.assertEqual(usage_report.tool_ask({"period": " rolling_30d "}), Ask("rolling_30d"))
        self.assertEqual(usage_report.tool_ask({"period": "30天周报"}), Ask("rolling_30d"))

    def event(self, text, **more):
        return {"chat_id": "oc_owner", "message_id": "om_1", "message_type": "text",
                "content": json.dumps({"text": text}), **more}

    def feature(self):
        messenger = mock.Mock()
        messenger.send_image.return_value = "om_picture"
        voice = mock.Mock(safe_key=lambda key: key)
        return usage_report.UsageReport(mock.Mock(log=mock.Mock()), messenger, voice, mock.Mock()), messenger

    def test_slash_report_is_the_owners_in_a_private_chat_only(self):
        feature, _ = self.feature()
        ctx = types.SimpleNamespace(state_dir=self.state, profile="p")
        owner, member = types.SimpleNamespace(owner=True, group=False), types.SimpleNamespace(owner=False, group=False)
        group = types.SimpleNamespace(owner=True, group=True)
        with mock.patch.object(threading, "Thread") as thread:
            self.assertTrue(feature.handle_event(ctx, self.event("/report 周报 换一张"), owner))
            self.assertEqual(thread.call_args.kwargs["args"][2], usage_report.Ask("weekly_7d", reroll=True))
            self.assertFalse(feature.handle_event(ctx, self.event("/report"), member))
            self.assertFalse(feature.handle_event(ctx, self.event("/report"), group))
            self.assertTrue(feature.handle_event(ctx, self.event("/report"), group, personal_group=True))
            self.assertFalse(feature.handle_event(ctx, self.event("/report", root_id="om_root"), owner))
            self.assertFalse(feature.handle_event(ctx, self.event("/usage"), owner))
        self.assertEqual(bot_menu.slash_text(self.event("/report 本周")), "/report 本周")
        self.assertEqual(bot_menu.slash_key(self.event("/report 本周")), "")

    def test_reply_sends_the_picture_or_says_why_not(self):
        feature, messenger = self.feature()
        ctx = types.SimpleNamespace(state_dir=self.state, profile="p")
        png = self.state / "x.png"
        with mock.patch.object(usage_report, "make", return_value=(png, {"draw": {"motif": "m01"}})) as make:
            feature.reply(ctx, "oc_owner", usage_report.Ask("weekly_7d"), "om_1")
        make.assert_called_once()
        self.assertEqual(messenger.send_image.call_args.args[:3], ("p", "oc_owner", png))
        feature.reply(ctx, "oc_owner", usage_report.Ask(""), "om_2")
        self.assertEqual(messenger.send_text.call_args.args[2], usage_report.HELP)
        with mock.patch.object(usage_report, "make", side_effect=usage_report.figure.FigureError("没有浏览器")):
            feature.reply(ctx, "oc_owner", usage_report.Ask("daily", live=True), "om_3")
        self.assertIn("没有浏览器", messenger.send_text.call_args.args[2])

    def test_the_butlers_tool_sends_to_its_chat(self):
        messenger = mock.Mock()
        messenger.send_image.return_value = "om_picture"
        env = types.SimpleNamespace(chat=lambda: "oc_owner", state_dir=self.state, profile="p", messenger=messenger,
                                    voice=mock.Mock(), runtime=mock.Mock(log=mock.Mock()))
        request = types.SimpleNamespace(id="r1", args={"period": "weekly_7d", "reroll": True})
        view = report_view.build(self.state, "weekly_7d", NOW, report_data.scan(self.state, NOW))
        with mock.patch.object(usage_report, "make", return_value=(self.state / "x.png", view)) as make:
            answer = usage_report.send_tool(env, request)
        self.assertEqual(make.call_args.args[1], usage_report.Ask("weekly_7d", reroll=True))
        self.assertTrue(answer["ok"], answer)
        self.assertIn(view["label"], answer["text"])
        self.assertIn(view["copy"]["caption"]["text"], answer["text"])
        self.assertEqual(messenger.send_image.call_args.args[1], "oc_owner")
        # An older session's period names still work; the ones taken out say what is left.
        self.assertEqual(usage_report.tool_ask({"period": "today"}), usage_report.Ask("daily", live=True))
        self.assertEqual(usage_report.tool_ask({"period": "7d", "live": True}), usage_report.Ask("weekly_7d"))
        self.assertEqual(usage_report.tool_ask({"period": "daily", "hide_name": True}), usage_report.Ask("daily", hide_name=True))
        bad = usage_report.send_tool(env, types.SimpleNamespace(id="r2", args={"period": "last_week"}))
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["text"], usage_report.HELP)
        self.assertIn("usage_report_send", usage_report.TOOLS)

    def test_slash_command_and_tool_are_declared(self):
        from covey.core import app_manifest, butler_tool_specs
        self.assertIn("usage_report", {item.key for item in app_manifest.slash_commands()})
        self.assertEqual(app_manifest.slash_key("/战报"), "usage_report")
        spec = next(tool for tool in butler_tool_specs.TOOLS if tool["name"] == "usage_report_send")
        self.assertEqual(spec["input_schema"]["properties"]["period"]["enum"], list(report_data.V2_PERIODS))
        self.assertEqual(set(spec["input_schema"]["properties"]), {"period", "live", "reroll", "hide_name"})


# The machine's Playwright, found as tests/test_browser_live.py finds it: tests do not inherit the data home.
SHOT_PYTHON = browser_env.playwright_python() or (browser_env.playwright_python(home=Path(INHERITED_DATA_HOME))
                                                   if INHERITED_DATA_HOME else None)
BROWSERS = browser_env.browsers_dir().is_dir()


@unittest.skipUnless(SHOT_PYTHON and BROWSERS and Path("/etc/fonts/fonts.conf").exists(), "no Playwright with its browser here")
class RenderTest(Base):
    """The real browser draws the poster: a 2x PNG of the poster's size, the same one again for the same edition."""

    def test_report_renders_a_full_size_png(self):
        for i in range(8):
            self.put(turn(T0 + i * H, T0 + (i + 3) * H, tool_step_count=20))
        with mock.patch.object(usage_report.time, "time", return_value=NOW), \
                mock.patch.object(browser_env, "playwright_python", return_value=SHOT_PYTHON), \
                mock.patch.object(figure, "system_has_chinese", return_value=True), \
                mock.patch.dict(os.environ, {"FONTCONFIG_FILE": "/etc/fonts/fonts.conf"}):
            png, view = usage_report.make(self.state, usage_report.Ask("daily", live=True))
            self.assertEqual(usage_report.png_size(png), (1200, 1640))
            self.assertGreater(png.stat().st_size, 50_000)
            again, _ = usage_report.make(self.state, usage_report.Ask("daily", live=True))
            weekly, _ = usage_report.make(self.state, usage_report.Ask("weekly_7d", hide_name=True))
        self.assertEqual(again, png)
        self.assertTrue(png.name.startswith(f"daily-{view['date_key']}-"))
        self.assertEqual(usage_report.png_size(weekly), (1200, 1640))
        self.assertNotEqual(weekly, png)


def poster_file(path):
    """A file shaped as the poster: the PNG signature, an IHDR of 1200 × 1640 and the IEND chunk last."""
    head = b"\x89PNG\r\n\x1a\n" + (13).to_bytes(4, "big") + b"IHDR" + (1200).to_bytes(4, "big") + (1640).to_bytes(4, "big")
    Path(path).write_bytes(head + bytes(64) + bytes(4) + b"IEND" + b"\xaeB`\x82")


class PictureCacheTest(Base):
    """/report draws a page once (``render``): the same figures asked again send the PNG drawn, with no browser started; figures
    that moved, 换一张 and 隐藏姓名 are pages of their own."""

    def setUp(self):
        super().setUp()
        write_json(self.state / "bot-identity.json", {"owner_name": "张三", "owner": "ou_fake"})
        for i in range(6):
            self.put(turn(T0 + i * H, T0 + (i + 2) * H))
        self.shots = []

        def shoot(pages, *args, **kwargs):
            self.shots.append(Path(pages[0]["png"]).name)
            poster_file(pages[0]["png"])
            return [{"ok": True}]
        # The page is this view's JSON: the same view the same page, and no template read from the disk at each ask.
        for patch in (mock.patch.object(usage_report, "page", side_effect=lambda view: json.dumps(view, sort_keys=True)),
                      mock.patch.object(figure, "shoot", side_effect=shoot),
                      mock.patch.object(browser_env, "playwright_python", return_value="/absolute/python3"),
                      mock.patch.object(figure, "font_folder", return_value=None),
                      mock.patch.object(figure, "system_has_chinese", return_value=True)):
            patch.start()
            self.addCleanup(patch.stop)

    def make(self, ask, now=NOW):
        with mock.patch.object(usage_report.time, "time", return_value=now):
            return usage_report.make(self.state, ask)

    def test_the_same_figures_again_send_the_picture_drawn_and_moved_ones_draw_anew(self):
        live = usage_report.Ask("daily", live=True)
        png, view = self.make(live)
        again, later = self.make(live, NOW + 30)  # Another second, the same minute and hours: only generated_at moved.
        self.assertNotEqual(later["generated_at"], view["generated_at"])
        self.assertEqual((again, len(self.shots)), (png, 1))
        moved, _ = self.make(live, NOW + 120)  # 截至 15:02 now: the page says so, drawn again.
        self.assertNotEqual(moved, png)
        self.assertEqual(len(self.shots), 2)
        for period in ("weekly_7d", "rolling_30d", "rolling_90d", "all"):
            drawn, each = self.make(usage_report.Ask(period))
            self.assertTrue(drawn.name.startswith(f"{period}-{each['date_key']}-"), drawn.name)
        self.assertEqual(len(self.shots), 6)

    def test_a_reroll_and_a_hidden_name_are_pictures_of_their_own(self):
        weekly, hidden = usage_report.Ask("weekly_7d"), usage_report.Ask("weekly_7d", hide_name=True)
        named, view = self.make(weekly)
        anon, anon_view = self.make(hidden)
        self.assertEqual((view["owner"]["name"], anon_view["owner"]["name"]), ("张三", ""))
        self.assertNotEqual(named, anon)
        self.assertEqual(self.make(hidden, NOW + 5)[0], anon)  # Each asked again is its own, never the other's.
        self.assertEqual(self.make(weekly, NOW + 5)[0], named)
        self.assertEqual(len(self.shots), 2)
        rolled, rolled_view = self.make(usage_report.Ask("weekly_7d", reroll=True), NOW + 10)
        self.assertNotIn(rolled, (named, anon))
        self.assertEqual(rolled_view["draw"]["nonce"], view["draw"]["nonce"] + 1)
        self.assertEqual(len(self.shots), 3)
        latest = usage_report.cached(self.state)["views"]["weekly_7d"]  # The page sees the one drawn anew.
        self.assertEqual(latest["draw"], rolled_view["draw"])
        self.assertEqual(self.make(weekly, NOW + 15)[0], rolled)  # And /report goes on with it, drawn already.
        self.assertEqual(len(self.shots), 3)

    def test_a_picture_cut_short_is_drawn_again(self):
        live = usage_report.Ask("daily", live=True)
        png, _ = self.make(live)
        png.write_bytes(png.read_bytes()[:-12])  # A browser stopped before the end: the size is right, the end is not there.
        self.assertEqual(usage_report.png_size(png), (1200, 1640))
        self.assertEqual(self.make(live)[0], png)
        self.assertEqual(len(self.shots), 2)
        self.assertTrue(usage_report.drawn(png))

    def test_a_drawing_that_fails_leaves_no_picture_behind(self):
        """The browser draws into png/drawing/; only a whole poster is moved to its name, a broken one is deleted there."""
        def cut_short(pages, *args, **kwargs):
            Path(pages[0]["png"]).write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(40))  # It said ok: the file says otherwise.
            return [{"ok": True}]
        out = usage_report.folder(self.state) / usage_report.PNG
        for shot, said in ((cut_short, "不完整"), (lambda *a, **k: [{"ok": False, "error": "浏览器崩了"}], "浏览器崩了")):
            with mock.patch.object(figure, "shoot", side_effect=shot), self.assertRaisesRegex(figure.FigureError, said):
                self.make(usage_report.Ask("daily", live=True))
            self.assertEqual(list(out.glob("*.png")), [])
            self.assertEqual(list((out / usage_report.DRAWING).iterdir()), [])
        png, _ = self.make(usage_report.Ask("daily", live=True))  # The next ask draws it whole.
        self.assertTrue(usage_report.drawn(png))
        self.assertEqual(list((out / usage_report.DRAWING).iterdir()), [])

    def test_a_picture_that_cannot_be_read_is_drawn_again_and_never_raises(self):
        png = self.state / "p.png"
        self.assertFalse(usage_report.drawn(png))  # None there.
        png.mkdir()
        self.assertFalse(usage_report.drawn(png))  # Not a file.
        png.rmdir()
        png.write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(27))  # Shorter than a head and an IEND chunk.
        self.assertFalse(usage_report.drawn(png))
        poster_file(png)
        with mock.patch("builtins.open", side_effect=OSError(5, "Input/output error")):  # A network disk's passing error.
            self.assertFalse(usage_report.drawn(png))
        with mock.patch.object(usage_report.os, "utime", side_effect=PermissionError(1, "not permitted")):
            self.assertTrue(usage_report.drawn(png))  # Only the clearing's order is off: the picture goes.
        png.write_bytes(png.read_bytes()[:-1] + b"\0")  # The IEND chunk's CRC wrong.
        self.assertFalse(usage_report.drawn(png))

    def test_the_pictures_kept_are_the_ones_used_last(self):
        with mock.patch.object(usage_report, "PNG_KEPT", 2):
            first, _ = self.make(usage_report.Ask("daily", live=True))
            second, _ = self.make(usage_report.Ask("weekly_7d"))
            os.utime(first, (time.time() - 600, time.time() - 600))
            os.utime(second, (time.time() - 300, time.time() - 300))
            self.assertEqual(self.make(usage_report.Ask("daily", live=True))[0], first)  # Used again: the newest now.
            third, _ = self.make(usage_report.Ask("all"))
        self.assertEqual(len(self.shots), 3)
        self.assertEqual(sorted(path.name for path in third.parent.glob("*.png")), sorted([first.name, third.name]))

    def test_a_picture_used_in_the_last_minute_stays_past_the_limit(self):
        """One just found and about to be sent is not cleared under it by the next drawing: PNG_FRESH, by the disk's own clock."""
        with mock.patch.object(usage_report, "PNG_KEPT", 1):
            first, _ = self.make(usage_report.Ask("daily", live=True))
            second, _ = self.make(usage_report.Ask("weekly_7d"))
            self.assertTrue(first.exists())  # Past the limit, but used under a minute before the newest.
            at = second.stat().st_mtime
            os.utime(first, (at - 120, at - 120))
            third, _ = self.make(usage_report.Ask("all"))
        self.assertFalse(first.exists())
        self.assertEqual(sorted(path.name for path in third.parent.glob("*.png")), sorted([second.name, third.name]))

    def test_two_asks_of_one_page_at_once_draw_it_once(self):
        """The second waits for the browser behind the first and then finds the page drawn."""
        found = report_data.scan(self.state, NOW)
        view = report_view.build(self.state, "weekly_7d", NOW, found)
        asked, done = threading.Semaphore(0), []

        def python():
            asked.release()
            return "/absolute/python3"
        with mock.patch.object(usage_report, "page", return_value="<!doctype html><p>poster</p>"), \
                mock.patch.object(browser_env, "playwright_python", side_effect=python):
            threads = [threading.Thread(target=lambda: done.append(usage_report.render(self.state, view)), daemon=True)
                       for _ in range(2)]
            usage_report._render_lock.acquire()
            try:
                for thread in threads:
                    thread.start()
                # Both looked for the page and are on their way to the lock.
                reached = [asked.acquire(timeout=10) for _ in threads]
            finally:
                usage_report._render_lock.release()
                for thread in threads:
                    if thread.ident is not None:
                        thread.join(10)
        self.assertEqual(reached, [True, True])
        self.assertEqual(len(done), 2)
        self.assertEqual(done[0], done[1])
        self.assertEqual(len(self.shots), 1)


class FontTest(Base):
    def test_no_chinese_font_is_said_before_the_browser_draws_boxes(self):
        """As a figure does (core/figure.py render): a machine with no font that has Chinese and none in the data root's fonts/
        gets no poster of boxes, but why and where to put one."""
        for i in range(3):
            self.put(turn(T0 + i * H, T0 + (i + 2) * H))
        found = report_data.scan(self.state, NOW)
        view = report_view.build(self.state, "daily", NOW, found, live=True)
        with tempfile.TemporaryDirectory() as root, \
                mock.patch.object(browser_env, "playwright_python", return_value="/absolute/python3"), \
                mock.patch.object(figure, "system_has_chinese", return_value=False), \
                mock.patch.object(figure, "shoot", side_effect=AssertionError("drawn")):
            with self.assertRaises(figure.FigureError) as said:
                usage_report.render(self.state, view, data_root=root)
            self.assertIn("没有中文字体", str(said.exception))
            self.assertIn(str(Path(root) / figure.FONT_FOLDER), str(said.exception))
            (Path(root) / figure.FONT_FOLDER).mkdir()
            (Path(root) / figure.FONT_FOLDER / "NotoSansSC.ttf").write_bytes(b"font")
            with mock.patch.object(figure, "shoot", return_value=[{"ok": False, "error": "画到了"}]) as shoot:
                with self.assertRaisesRegex(figure.FigureError, "画到了"):
                    usage_report.render(self.state, view, data_root=root)
            shoot.assert_called_once()


class WebItemTest(Base):
    """The ``usage_report`` settings item: to a page of v99 or newer only, when latest.json moved."""

    def sync(self, contract):
        sent = []
        fake = types.SimpleNamespace(
            env=types.SimpleNamespace(state_dir=self.state), report_lock=threading.Lock(), report_stamp=None, report_failed=0,
            held={}, sent={}, backlog_lock=threading.Lock(), ver_clock=types.SimpleNamespace(next=lambda: 7),
            runtime=types.SimpleNamespace(log=lambda line: None), upsert=sent.append)
        fake.page_says = lambda version: contract >= version
        fake.catch_up = lambda name, full: app_web_sync.WebSync.catch_up(fake, name, full)
        fake.mark_sent = lambda items: fake.sent.update({(each["type"], each["key"]): each["rev"] for each in items})
        fake.push = lambda full=False: app_web_sync.WebSync.push_report(fake, full=full)
        return fake, sent

    def test_old_pages_never_get_the_key_and_new_ones_get_it_once(self):
        self.put(turn(T0 + 1 * H, T0 + 2 * H, input_tokens=10, output_tokens=5))
        usage_report.refresh(self.state, NOW)
        old, sent = self.sync(web_sync.REPORT_FROM - 1)
        self.assertEqual(old.push(full=True), 0)
        self.assertEqual(sent, [])
        new, sent = self.sync(web_sync.REPORT_FROM)
        self.assertEqual(new.push(), 1)
        self.assertEqual(new.push(), 0)  # latest.json did not move.
        self.assertEqual(new.push(full=True), 0)  # Nor did its content.
        item = sent[0]["items"][0]
        self.assertEqual((item["type"], item["key"]), ("settings", "usage_report"))
        self.assertEqual(set(item["data"]["periods"]), set(report_data.PERIODS))
        self.assertEqual(set(item["data"]["views"]), {"daily", "daily_live", "weekly_7d", "rolling_30d", "rolling_90d", "all"})
        self.assertLess(len(json.dumps(sent[0], ensure_ascii=False).encode()), 64 * 1024)

    def test_the_key_is_in_both_sides_lists(self):
        self.assertIn("usage_report", web_sync.SETTINGS_KEYS)
        self.assertGreaterEqual(web_sync.CONTRACT_VERSION, web_sync.REPORT_FROM)
        ts = (Path(__file__).resolve().parents[1] / "web" / "shared" / "api.interface.ts").read_text(encoding="utf-8")
        keys = re.search(r"export const SETTINGS_KEYS = \[([^\]]*)\]", ts)[1]
        self.assertIn("'usage_report'", keys)
        self.assertIn(f"export const CONTRACT_VERSION = {web_sync.CONTRACT_VERSION};", ts)


if __name__ == "__main__":
    unittest.main()
