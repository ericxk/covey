"""用量战报 v2：日报和近 7 天周报的数、署名和私章、32 套母题抽签防重、128 条文案、辅助模型短评，和
assets/usage_report/v2 的模板注册表与 m01 占位模板（app/panels/report_data.py ``figures``、app/panels/report_view.py、
core/report_motifs.py、core/report_copy.py）。"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from support.records import write_job
from covey.app import assist
from covey.app.butler.track_judge import Failed
from covey.app.panels import report_data, report_view, usage_report
from covey.core import report_copy, report_motifs, report_style
from covey.core.state import write_json

ZONE = "Asia/Shanghai"
T0 = 1793721600.0  # 2026-11-04 00:00 in UTC+8, a Wednesday.
H = 3600.0
DAY = 86400.0
NOW = T0 + 15 * H
NODE = shutil.which("node")
V2 = report_motifs.ASSETS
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


def node(script):
    """Run ``script`` in Node after registry.js and every motifs/mNN.js; its stdout as JSON."""
    files = usage_report.templates()
    source = "".join(path.read_text(encoding="utf-8") + "\n" for path in files) + script
    done = subprocess.run([NODE, "-e", source], capture_output=True, text=True, timeout=60, check=False)
    if done.returncode != 0:
        raise AssertionError(done.stderr)
    return json.loads(done.stdout)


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

    def ask(self, at):
        self.n += 1
        write_json(self.state / "questions" / f"q{self.n}.json",
                   {"token": f"q{self.n}", "created_at": iso(at), "question_message_id": f"om_{self.n}"})

    def found(self, now=NOW):
        return report_data.scan(self.state, now)

    def view(self, period="daily", now=NOW, **more):
        return report_view.build(self.state, period, now, self.found(now), **more)

    def busy_week(self):
        """Six days before today, each with work from 01:00, and today's morning."""
        for back in range(6, 0, -1):
            day = T0 - back * DAY
            self.put(turn(day + 1 * H, day + 6 * H))
            self.put(turn(day + 2 * H, day + 5 * H, harness="codex"))
            self.put(turn(day + 9 * H, day + 18 * H, status="failed" if back == 3 else "done"))
        self.put(turn(T0 + 8 * H, T0 + 11 * H))
        self.put(turn(T0 + 9 * H, T0 + 10 * H, harness="codex"))


class NumbersTest(Base):
    """``figures``: the plain numbers of a day and of the last 7 days, and what is left out when it is not worth saying."""

    def test_a_days_numbers_in_plain_words(self):
        self.put(turn(T0 - DAY + 1 * H, T0 - DAY + 4 * H))
        self.put(turn(T0 - DAY + 2 * H, T0 - DAY + 3 * H, harness="codex"))
        self.put(turn(T0 - DAY + 2.5 * H, T0 - DAY + 5 * H, status="failed"))
        self.put(turn(T0 - DAY + 13 * H, T0 - DAY + 14 * H, status="cancelled", cancel_requested_by="card"))
        self.ask(T0 - DAY + 10 * H)
        day, live, fallback = report_data.report_day(NOW, self.found(), live=False)
        self.assertEqual((day, live, fallback), (T0 - DAY, False, ""))
        figures = report_data.figures("daily", NOW, self.found(), day)
        m = figures["metrics"]
        self.assertEqual((figures["since"], figures["until"], figures["partial"], figures["cutoff"]),
                         ("2026-11-03", "2026-11-03", False, "24:00"))
        self.assertAlmostEqual(m["hours"], 7.5)  # 3 + 1 + 2.5 + 1.
        self.assertAlmostEqual(m["workdays"], 0.9)
        self.assertEqual((m["peak"], m["peak_at"]), (3, "02:30"))
        self.assertAlmostEqual(m["night_hours"], 6.5)  # All but the 13:00 one.
        self.assertEqual((m["created"], m["done"], m["stopped"], m["settled"]), (4, 2, 1, 3))
        self.assertAlmostEqual(m["pass_rate"], 0.6667)
        self.assertEqual((m["questions"], m["ask_every"]), (1, 4.0))
        self.assertEqual(m["top_tool"]["name"], "Claude Code")
        self.assertAlmostEqual(m["top_tool"]["share"], 6.5 / 7.5, places=3)  # By hours, not tokens.
        self.assertEqual(m["hot_hour"], 2)
        self.assertEqual(len(figures["series"]["hourly"]), 24)
        self.assertEqual([len(row) for row in figures["series"]["matrix"]], [24])
        self.assertAlmostEqual(sum(figures["series"]["hourly"]), 7.5, places=3)
        self.assertEqual(figures["hidden"], ["streak"])  # One day of records: no streak worth a line.

    def test_the_jargon_is_gone(self):
        self.busy_week()
        text = json.dumps(self.view("weekly_7d"), ensure_ascii=False)
        for key in ("busy_hours", "parallel_hours", "tokens", "cache_ratio", "speed", "models", "tool_steps", "quarter"):
            self.assertNotIn(f'"{key}"', text)
        for word in report_copy.bank()["assist_live_quip"]["post_validation"]["banned_words"]:
            self.assertNotIn(word, text, word)
        self.assertNotIn("并行倍率", text)

    def test_extremes_are_left_out_not_made_up(self):
        self.put(turn(T0 - DAY + 10 * H, T0 - DAY + 12 * H))
        figures = report_data.figures("daily", NOW, self.found(), T0 - DAY)
        self.assertEqual(set(figures["hidden"]), {"night_hours", "peak", "ask_every", "streak"})
        self.assertTrue(figures["no_interrupt"])  # No question card all day: 全程没打扰.
        _, words = report_copy.facts_words(figures, "daily")
        self.assertEqual([words[key] for key in ("night_hours", "peak", "peak_at", "autonomy", "streak")], [None] * 5)

    def test_the_latest_whole_day_skips_an_empty_one_and_today_needs_an_hour(self):
        self.put(turn(T0 - 3 * DAY + 9 * H, T0 - 3 * DAY + 12 * H))  # Sunday's work; Monday and Tuesday are empty.
        self.put(turn(T0 + 9 * H, T0 + 9.5 * H))  # Half an hour today.
        found = self.found()
        self.assertEqual(report_data.report_day(NOW, found, live=False), (T0 - 3 * DAY, False, ""))
        day, live, why = report_data.report_day(NOW, found, live=True)
        self.assertEqual((day, live), (T0 - 3 * DAY, False))
        self.assertIn("不到 1 小时", why)
        self.put(turn(T0 + 10 * H, T0 + 11 * H))
        self.assertEqual(report_data.report_day(NOW, self.found(), live=True), (T0, True, ""))
        view = self.view("daily", live=True)
        self.assertEqual((view["mode"], view["label"], view["footnote"]), ("live", "日报 · 2026.11.04*", "* 11.04 截至 15:00"))

    def test_a_short_history_is_a_short_week_said_as_it_is(self):
        self.put(turn(T0 - 2 * DAY + 9 * H, T0 - 2 * DAY + 12 * H))
        self.put(turn(T0 + 9 * H, T0 + 11 * H))
        view = self.view("weekly_7d")
        self.assertEqual(view["metrics"]["days"], 3)
        self.assertEqual([d["date"] for d in view["series"]["days"]], ["2026-11-02", "2026-11-03", "2026-11-04"])
        self.assertEqual(view["label"], "近 3 天周报 · 11.02–11.04*")

    def test_a_week(self):
        self.busy_week()
        view = self.view("weekly_7d")
        m = view["metrics"]
        self.assertEqual((view["since"], view["until"], m["days"], m["active_days"]), ("2026-10-29", "2026-11-04", 7, 7))
        self.assertEqual([len(row) for row in view["series"]["matrix"]], [24] * 7)
        self.assertAlmostEqual(m["hours"], 6 * 17 + 4)
        self.assertEqual(m["best_day"]["hours"], 17.0)
        self.assertEqual(m["best_day"]["weekday"], "周四")  # The first of the equal days.
        self.assertTrue(m["peak_at"].startswith("周"))
        self.assertEqual(m["night_days"], 6)
        self.assertEqual(m["streak"], 7)
        self.assertEqual(view["label"], "近 7 天周报 · 10.29–11.04*")


class OwnerTest(Base):
    """The name shown by default, the seed and the seal that never give the open_id away."""

    def test_name_seed_and_seal(self):
        owner = report_view.owner_of(self.state)
        self.assertEqual(owner["name"], "张三")
        self.assertRegex(owner["seed"], r"^[0-9a-f]{12}$")
        self.assertNotIn("ou_fake", json.dumps(owner))
        self.assertEqual(owner, report_view.owner_of(self.state))
        self.assertIn(owner["seal"]["shape"], report_view.SEALS)
        for row in owner["seal"]["grid"]:
            self.assertRegex(row, r"^[01]{5}$")
            self.assertEqual(row, row[::-1])  # Left and right mirror each other.
        hidden = report_view.owner_of(self.state, hide_name=True)
        self.assertEqual((hidden["name"], hidden["hidden"], hidden["seed"]), ("", True, owner["seed"]))

    def test_another_owner_another_seed_and_no_identity_still_works(self):
        mine = report_view.owner_of(self.state)["seed"]
        write_json(self.state / "bot-identity.json", {"owner": "ou_someone_else"})
        other = report_view.owner_of(self.state)
        self.assertNotEqual(other["seed"], mine)
        self.assertEqual(other["name"], "")
        (self.state / "bot-identity.json").unlink()
        self.assertRegex(report_view.owner_of(self.state)["seed"], r"^[0-9a-f]{12}$")

    def test_none_of_a_records_private_fields_reach_a_view(self):
        self.put(turn(T0 + 1 * H, T0 + 3 * H, title="机密专项代号", prompt="帮看 /mnt/secret/repo", workspace="/mnt/secret/repo",
                      chat_id="om_secret_chat", model="secret-finetune-v1"))
        text = json.dumps(usage_report.refresh(self.state, NOW)["views"], ensure_ascii=False)
        for canary in ("机密专项代号", "/mnt/secret", "om_secret_chat", "secret-finetune", "ou_fake_owner"):
            self.assertNotIn(canary, text)
        self.assertIn("张三", text)


class MotifTest(unittest.TestCase):
    """motifs.json: 32 motifs in 4 series of 8, and the draw that never repeats the last 10 nor the last series."""

    def test_the_catalog(self):
        motifs = report_motifs.catalog()
        self.assertEqual([m.id for m in motifs], [f"m{n:02d}" for n in range(1, 33)])
        self.assertEqual(len({m.name for m in motifs}), 32)
        series = report_motifs.series_names()
        self.assertEqual(len(series), 4)
        for key in series:
            self.assertEqual(sum(m.series == key for m in motifs), 8, key)
        for motif in motifs:
            self.assertIn(motif.variants, (2, 3), motif.id)
            self.assertTrue(motif.summary, motif.id)
            self.assertTrue(all(w > 0 for w in motif.weights), motif.id)
        lean = {p: [m.id for m in motifs if m.weight(p) > m.weight(other)]
                for p, other in (("daily", "weekly_7d"), ("weekly_7d", "daily"))}
        self.assertIn("m06", lean["daily"])  # The 24-hour clock ring is a day's picture.
        self.assertIn("m31", lean["weekly_7d"])  # The 7 × 24 dot card is a week's.

    def test_the_seed_is_four_dimensional_and_fixed(self):
        self.assertEqual(report_motifs.fnv1a32(""), 0x811C9DC5)
        self.assertEqual(report_motifs.fnv1a32("a"), 0xE40C292C)  # The FNV-1a 32 reference value.
        base = report_motifs.seed("abc123", "daily", "2026-12-12", 0)
        self.assertEqual(base, report_motifs.seed("abc123", "daily", "2026-12-12", 0))
        others = {report_motifs.seed("abc124", "daily", "2026-12-12", 0), report_motifs.seed("abc123", "weekly_7d", "2026-12-12", 0),
                  report_motifs.seed("abc123", "daily", "2026-12-13", 0), report_motifs.seed("abc123", "daily", "2026-12-12", 1)}
        self.assertNotIn(base, others)
        self.assertEqual(len(others), 4)
        numbers = report_motifs.stream(base)
        values = [next(numbers) for _ in range(1000)]
        self.assertTrue(all(0 <= v < 1 for v in values))
        self.assertGreater(len(set(values)), 990)

    @unittest.skipUnless(NODE, "no node here")
    def test_the_web_computes_the_same_seed_and_numbers(self):
        cases = [("3dc2bb2aaf76", "daily", "2026-12-12", 0), ("ffffffffffff", "weekly_7d", "2026-01-01", 7)]
        script = ("const k = CoveyReport.kit; const cases = " + json.dumps(cases) + ";"
                  "console.log(JSON.stringify(cases.map(c => { const s = k.seed(...c); const n = k.stream(s);"
                  " return [s, n(), n(), n(), n(), k.fnv1a32('张三|日报')]; })));")
        for case, (seed, *got) in zip(cases, node(script)):
            numbers = report_motifs.stream(report_motifs.seed(*case))
            self.assertEqual(seed, report_motifs.seed(*case))
            self.assertEqual(got[:4], [next(numbers) for _ in range(4)])
            self.assertEqual(got[4], report_motifs.fnv1a32("张三|日报"))

    def test_a_month_of_days_never_repeats_ten_back_nor_the_series_before(self):
        history = []
        for day in range(60):
            for period in ("daily", "weekly_7d"):
                numbers = report_motifs.stream(report_motifs.seed("abc", period, f"d{day}", 0))
                last = report_motifs.by_id(history[-1]) if history else None
                motif, variant = report_motifs.draw(period, numbers, history[-report_motifs.RECENT:],
                                                    last.series if last else "")
                self.assertNotIn(motif.id, history[-report_motifs.RECENT:])
                if last:
                    self.assertNotEqual(motif.series, last.series)
                self.assertLess(variant, motif.variants)
                history.append(motif.id)
        self.assertEqual(len(set(history)), 32)

    def test_the_period_weights_tilt_the_draw(self):
        daily_lean = {m.id for m in report_motifs.catalog() if m.weight("daily") > m.weight("weekly_7d")}
        counts = {}
        for period in ("daily", "weekly_7d"):
            picks = [report_motifs.draw(period, report_motifs.stream(n))[0].id for n in range(4000)]
            counts[period] = sum(pick in daily_lean for pick in picks)
        self.assertGreater(counts["daily"], counts["weekly_7d"] * 1.4)


class DrawTest(Base):
    """picks.json: one draw per period and day, kept all day; 换一张 and 换一句 add one; v1's picks stay beside it."""

    def setUp(self):
        super().setUp()
        self.busy_week()

    def draws(self):
        return json.loads((self.state / "usage-report" / "picks.json").read_text())["draws"]

    def test_the_same_day_keeps_its_draw(self):
        first = self.view("weekly_7d")
        again = self.view("weekly_7d", now=NOW + 900)
        self.assertEqual(first["draw"], again["draw"])
        self.assertEqual(len(self.draws()), 1)
        self.assertEqual(first["draw"]["seed"], report_motifs.seed(first["owner"]["seed"], "weekly_7d", "2026-11-04", 0))

    def test_reroll_card_and_caption(self):
        first = self.view("daily")
        card = self.view("daily", reroll="card")
        self.assertEqual(card["draw"]["nonce"], 1)
        self.assertNotEqual(card["draw"]["motif"], first["draw"]["motif"])
        self.assertNotEqual(card["draw"]["series"], first["draw"]["series"])
        self.assertEqual(card["copy"]["caption"], first["copy"]["caption"])
        line = self.view("daily", reroll="caption")
        self.assertEqual((line["draw"]["motif"], line["draw"]["nonce"]), (card["draw"]["motif"], 2))
        self.assertEqual(line["copy"]["poster"], card["copy"]["poster"])
        self.assertNotEqual(line["copy"]["caption"]["id"], card["copy"]["caption"]["id"])
        self.assertEqual([d["nonce"] for d in self.draws()], [0, 1, 2])
        self.assertEqual(self.view("daily")["draw"], line["draw"])  # The last reroll is the day's from now on.
        with self.assertRaises(ValueError):
            self.view("daily", reroll="palette")

    def test_v1_and_v2_share_picks_json_without_dropping_each_other(self):
        self.view("weekly_7d")
        usage_report.styled(self.state, NOW, self.found(), ("today",))
        data = json.loads((self.state / "usage-report" / "picks.json").read_text())
        self.assertTrue(data["picks"])
        self.assertEqual(len(data["draws"]), 1)
        self.view("weekly_7d", reroll="card")
        data = json.loads((self.state / "usage-report" / "picks.json").read_text())
        self.assertTrue(data["picks"])
        self.assertEqual(len(data["draws"]), 2)

    def test_a_broken_draw_is_left_out_and_an_empty_period_is_not_kept(self):
        write_json(self.state / "usage-report" / "picks.json", {"draws": [{"period": "daily"}, "x"]})
        self.view("daily")
        self.assertEqual(len(self.draws()), 1)
        empty = tempfile.TemporaryDirectory()
        self.addCleanup(empty.cleanup)
        view = report_view.build(empty.name, "daily", NOW, report_data.scan(empty.name, NOW))
        self.assertEqual(view["metrics"]["hours"], 0)
        self.assertIsNone(view["copy"]["poster"])
        self.assertFalse((Path(empty.name) / "usage-report" / "picks.json").exists())

    def test_copy_is_not_repeated_within_two_weeks(self):
        facts, words = report_copy.facts_words(report_data.figures("daily", NOW, self.found(), T0 - DAY), "daily")
        history, posters, captions = [], [], []
        for day in range(14):
            entry, history = report_view.settle(history, "abc", "daily", f"2026-11-{day + 1:02d}", facts, words, NOW + day * DAY)
            posters.append(entry["poster"])
            captions.append(entry["caption"])
        self.assertEqual(len(set(posters)), min(14, len(report_copy.usable("poster_templates", "daily", facts, words))))
        self.assertEqual(len(set(captions)), min(14, len(report_copy.usable("share_captions", "daily", facts, words))))


class CopyBankTest(unittest.TestCase):
    """copy_bank.json: 64 lines for the picture and 64 to post with it, every condition and blank a real number."""

    def figures(self, **metrics):
        base = {"hours": 185.4, "workdays": 23.2, "peak": 12, "peak_at": "14:32", "night_hours": 30.1, "night_days": 5,
                "weekend_hours": 90.0, "created": 130, "done": 120, "stopped": 3, "settled": 123, "pass_rate": 0.9756,
                "questions": 5, "ask_every": 26.0, "tools": [{"name": "Claude Code", "share": 0.6}, {"name": "Codex", "share": 0.4}],
                "top_tool": {"name": "Claude Code", "share": 0.6}, "streak": 42, "days": 7, "active_days": 7,
                "best_day": {"date": "2026-12-09", "weekday": "周三", "hours": 120.5}, "hot_hour": 14, **metrics}
        return {"since": "2026-12-07", "until": "2026-12-13", "metrics": base, "hidden": [],
                "series": {"hourly": [1.0] * 24}}

    def test_sizes_ids_and_no_banned_words(self):
        bank = report_copy.bank()
        posters, captions = bank["poster_templates"], bank["share_captions"]
        self.assertEqual((len(posters), len(captions)), (64, 64))
        self.assertEqual(len({e["id"] for e in posters + captions}), 128)
        self.assertEqual(bank["anti_repeat_window_days"], 14)
        banned = bank["assist_live_quip"]["post_validation"]["banned_words"]
        for entry in posters + captions:
            for text in report_copy.texts(entry):
                for word in banned:
                    self.assertNotIn(word, text, entry["id"])
            self.assertIn(entry["period"], report_copy.PERIOD_OF, entry["id"])

    def test_every_condition_and_blank_is_a_number_we_have(self):
        for period in ("daily", "weekly_7d"):
            facts, words = report_copy.facts_words(self.figures(), period)
            for entry in report_copy.bank()["poster_templates"] + report_copy.bank()["share_captions"]:
                for field, op, _ in entry["when"]:
                    self.assertIn(field, facts, entry["id"])
                    self.assertIn(op, report_copy.OPS, entry["id"])
                for text in report_copy.texts(entry):
                    for name in report_copy.PLACEHOLDER.findall(text):
                        self.assertIn(name, words, entry["id"])
            for entry in report_copy.usable("poster_templates", period, facts, words):
                filled = report_copy.poster(entry["id"], words)
                for text in (filled["title"], filled["sub"]):
                    self.assertNotIn("{", text)
                    self.assertNotRegex(text, rf"[{report_copy.CJK}][0-9]|[0-9][{report_copy.CJK}]")

    def test_lines_only_say_what_the_numbers_allow(self):
        facts, words = report_copy.facts_words(self.figures(pass_rate=0.95), "daily")
        ids = {e["id"] for e in report_copy.usable("share_captions", "daily", facts, words)}
        self.assertNotIn("s13", ids)  # It says 99% 以上一次跑通.
        facts, words = report_copy.facts_words(self.figures(pass_rate=0.995), "daily")
        self.assertIn("s13", {e["id"] for e in report_copy.usable("share_captions", "daily", facts, words)})
        hidden = dict(self.figures(), hidden=["night_hours", "peak"])
        facts, words = report_copy.facts_words(hidden, "daily")
        for entry in report_copy.usable("poster_templates", "daily", facts, words):
            self.assertFalse({"night_hours", "peak", "peak_at"} & set(report_copy.PLACEHOLDER.findall("".join(report_copy.texts(entry)))))
        facts, words = report_copy.facts_words(self.figures(workdays=120.0), "weekly_7d")
        self.assertNotIn("p33", {e["id"] for e in report_copy.usable("poster_templates", "weekly_7d", facts, words)})

    def test_the_fallback_lines_only_when_nothing_else_fits(self):
        facts, words = report_copy.facts_words(self.figures(), "weekly_7d")
        self.assertFalse(any(report_copy.fallback(e) for e in report_copy.usable("poster_templates", "weekly_7d", facts, words)))
        tiny = self.figures(hours=0.3, workdays=0.0, peak=1, night_hours=0.0, done=0, streak=1, active_days=1, questions=0,
                            ask_every=None, tools=[{"name": "Codex", "share": 1.0}], top_tool={"name": "Codex", "share": 1.0},
                            best_day={"date": "2026-12-09", "weekday": "周三", "hours": 0.3})
        tiny["hidden"] = ["night_hours", "peak", "streak", "ask_every"]
        facts, words = report_copy.facts_words(tiny, "weekly_7d")
        self.assertEqual([e["id"] for e in report_copy.usable("poster_templates", "weekly_7d", facts, words)], ["p64"])

    def test_today_and_yesterday_are_said_right(self):
        _, words = report_copy.facts_words(self.figures(), "daily")
        self.assertEqual(report_copy.fill("今天 AI 替你干了 {hours} 小时", words, "yesterday"), "昨天 AI 替你干了 185.4 小时")
        self.assertEqual(report_copy.fill("昨天让 AI 跑了 {hours} 小时", words, "today"), "今天让 AI 跑了 185.4 小时")
        self.assertEqual(report_copy.fill("昨晚 0 到 7 点，今日份", words, "earlier"), "前一晚 0 到 7 点，当日份")
        self.assertEqual(report_copy.fill("昨晚 0 到 7 点", words, "today"), "昨晚 0 到 7 点")


class QuipTest(Base):
    """The 辅助模型's short line: a few redacted numbers out, checked before it is kept, the bank's line otherwise."""

    def setUp(self):
        super().setUp()
        self.busy_week()
        self.daily = self.view("daily")

    def test_only_redacted_numbers_go_out(self):
        basis = report_copy.quip_input(self.daily, "daily")
        self.assertLessEqual(set(basis), set(report_copy.bank()["assist_live_quip"]["input_fields_only"]))
        self.assertEqual(basis["period"], "日报")
        text = json.dumps(basis, ensure_ascii=False)
        self.assertNotIn("张三", text)
        self.assertNotIn(self.daily["owner"]["seed"], text)

    def test_the_checks(self):
        basis = {"hours": "17", "done": "3", "pass_rate": "66.7%"}
        good, problem = report_copy.quip_checked("“昨天让AI跑了17小时，做完3轮，省心不少”\n多余的第二行", basis)
        self.assertEqual((good, problem), ("昨天让 AI 跑了 17 小时，做完 3 轮，省心不少", ""))
        for raw, why in (("太短了", "length"), ("昨天 AI 跑了 17 小时，做完 3 轮，真不错！", "banned"),
                         ("昨天 AI 跑了 17 小时，做完 3 轮，闭环了一大片活", "banned"),
                         ("昨天 AI 跑了 17 小时，做完 3 轮，心情很好😀", "emoji"),
                         ("昨天 AI 跑了 18 小时，做完 3 轮，省心不少", "number"),
                         ("昨天 AI 跑了 17 小时，" + "做完很多轮" * 8, "length")):
            self.assertTrue(report_copy.quip_checked(raw, basis)[1].startswith(why), raw)

    def answer(self, text):
        return json.dumps({"type": "result", "result": text, "is_error": False})

    def test_a_good_line_is_kept_and_shown_until_the_numbers_change(self):
        basis = report_copy.quip_input(self.daily, "daily")
        line = f"一天跑了 {basis['hours']} 小时，做完 {basis['done']} 轮，基本没操心"
        with mock.patch.object(assist, "ask", return_value=self.answer(line)) as ask:
            got = report_view.quip(self.state, self.daily, topics=mock.Mock(), log=lambda _: None)
        self.assertEqual(got, {"ok": True, "text": line})
        self.assertEqual(ask.call_args.args[0], assist.REPORT_QUIP)
        self.assertTrue(ask.call_args.kwargs["manual"])
        self.assertEqual(json.loads(ask.call_args.args[2]), basis)
        self.assertEqual(self.view("daily")["copy"]["quip"]["text"], line)
        self.put(turn(T0 - DAY + 20 * H, T0 - DAY + 21 * H))  # Yesterday's numbers moved: the old line no longer fits.
        self.assertIsNone(self.view("daily")["copy"]["quip"])

    def test_a_failed_or_refused_line_falls_back_and_is_not_kept(self):
        with mock.patch.object(assist, "ask", side_effect=Failed("timeout")):
            got = report_view.quip(self.state, self.daily, topics=mock.Mock(), log=lambda _: None)
        self.assertFalse(got["ok"])
        self.assertIn("精写库", got["why"])
        with mock.patch.object(assist, "ask", return_value=self.answer("一天跑了 999 小时，做完 3 轮，基本没操心")):
            got = report_view.quip(self.state, self.daily, topics=mock.Mock(), log=lambda _: None)
        self.assertFalse(got["ok"])
        self.assertIsNone(self.view("daily")["copy"]["quip"])

    def test_warming_asks_in_the_background_at_most_twice_a_period(self):
        with mock.patch.object(assist, "ask", side_effect=Failed("not_enabled")) as ask:
            self.assertFalse(report_view.warm(self.state, self.daily, mock.Mock(), log=lambda _: None))
            self.assertFalse(report_view.warm(self.state, self.daily, mock.Mock(), log=lambda _: None))
            self.assertFalse(report_view.warm(self.state, self.daily, mock.Mock(), log=lambda _: None))
        self.assertEqual(ask.call_count, report_view.WARM_TRIES)
        self.assertFalse(ask.call_args.kwargs["manual"])

    def test_the_thread_warms_the_days_line_into_latest(self):
        basis = report_copy.quip_input(self.daily, "daily")
        line = f"一天跑了 {basis['hours']} 小时，做完 {basis['done']} 轮，基本没操心"
        feature = usage_report.UsageReport(mock.Mock(log=lambda _: None), mock.Mock(), mock.Mock(), mock.Mock())
        with mock.patch.object(assist, "ask", return_value=self.answer(line)), \
                mock.patch.object(report_view.time, "time", return_value=NOW), \
                mock.patch.object(usage_report.time, "time", return_value=NOW):
            feature.tick(types.SimpleNamespace(state_dir=self.state))
        self.assertEqual(usage_report.cached(self.state)["views"]["daily"]["copy"]["quip"]["text"], line)


@unittest.skipUnless(NODE, "no node here")
class TemplateTest(Base):
    """registry.js and m01: the shared entry the Bridge's picture and the web page both draw with."""

    def test_m01_draws_both_periods_and_stands_in_for_the_rest(self):
        self.busy_week()
        write_json(self.state / "bot-identity.json", {"owner": "ou_x", "owner_name": "<b>张&三</b>"})
        views = [self.view("daily"), self.view("weekly_7d", hide_name=True)]
        views[1]["draw"]["motif"] = "m17"  # Not landed yet: m01 draws it.
        got = node("const views = " + json.dumps(views, ensure_ascii=False) + ";"
                   "console.log(JSON.stringify({registered: CoveyReport.registered(), used: views.map(CoveyReport.resolve),"
                   " svgs: views.map(v => CoveyReport.renderMotif(v, {}))}));")
        self.assertEqual(got["registered"], ["m01"])
        self.assertEqual(got["used"], ["m01", "m01"])  # Only m01 is landed: every draw is drawn with it.
        daily, weekly = got["svgs"]
        for svg, view in zip(got["svgs"], views):
            self.assertTrue(svg.startswith("<svg") and svg.endswith("</svg>"))
            self.assertIn('width="600" height="820"', svg)
            self.assertIn(view["label"].replace("*", ""), svg)
            self.assertIn(view["copy"]["poster"]["title"], svg)
        self.assertIn("&lt;b&gt;张&amp;三&lt;/b&gt;", daily)
        self.assertNotIn("<b>", daily)
        self.assertNotIn("张", weekly)  # 隐藏姓名.
        self.assertIn("周四", weekly)  # The 7 days' bars carry their weekdays.
        self.assertNotRegex(daily + weekly, r"[一-鿿][0-9]|[0-9][一-鿿]")

    def test_every_registered_motif_has_its_variants_and_they_pass_wcag(self):
        got = node("console.log(JSON.stringify(Object.fromEntries(CoveyReport.registered().map(id => [id, CoveyReport.info(id)]))));")
        for motif_id, info in got.items():
            motif = report_motifs.by_id(motif_id)
            self.assertIsNotNone(motif, motif_id)
            self.assertEqual(len(info["palettes"]), motif.variants, motif_id)
            for palette in info["palettes"]:
                for fore, ground in (("ink", "paper"), ("muted", "paper"), ("band_ink", "band")):
                    if fore in palette:
                        self.assertGreaterEqual(report_style.contrast(palette[fore], palette[ground]), 4.5,
                                                (motif_id, palette["name"], fore))

    def test_template_files_follow_the_contract(self):
        for path in (V2 / "motifs").iterdir():
            self.assertRegex(path.name, r"^m\d{2}\.js$")
            source = path.read_text(encoding="utf-8")
            self.assertIn(f"CoveyReport.register('{path.stem}'", source)
            for banned in ("Math.random", "fetch(", "XMLHttpRequest", "linearGradient", "radialGradient", "font-style=\"italic\""):
                self.assertNotIn(banned, source, path.name)

    def test_the_page_carries_the_view_and_every_template(self):
        self.busy_week()
        view = self.view("daily")
        view["copy"]["poster"]["title"] = "</script><script>alert(1)</script>"
        html = usage_report.page(view)
        self.assertEqual(html.count("</script>"), len(usage_report.templates()) + 1)  # The title cannot close a script.
        self.assertIn('class="fig"', html)
        self.assertTrue(re.search(r"CoveyReport\.renderMotif\(VIEW", html))


if __name__ == "__main__":
    unittest.main()
