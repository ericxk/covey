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

from support import INHERITED_DATA_HOME
from support.records import write_job
from covey.app import assist
from covey.app.butler.track_judge import Failed
from covey.app.panels import report_data, report_view, usage_report
from covey.core import browser_env, report_copy, report_motifs, report_style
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
    done = subprocess.run([NODE], input=source, capture_output=True, text=True, timeout=60, check=False)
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
        # One day of records: no streak worth a line. v2.2's own come after v2.1's, which keep their order.
        self.assertEqual(figures["hidden"], ["streak", "busy_hours", "over10_hours"])
        self.assertEqual((m["busy_hours"], m["parallel_avg"], m["over10_hours"]), (5.0, 1.5, 0.0))  # 01:00–05:00, 13:00–14:00.

    def test_the_jargon_is_gone(self):
        # v2.2 brings 钟表上有活的时长 (busy_hours) and token back as numbers for the 实物 posters to put in plain words;
        # v1's names for them stay out, and no line says them in jargon.
        self.busy_week()
        text = json.dumps(self.view("weekly_7d"), ensure_ascii=False)
        for key in ("parallel_hours", "speed", "models", "tool_steps", "quarter"):
            self.assertNotIn(f'"{key}"', text)
        for word in report_copy.bank()["assist_live_quip"]["post_validation"]["banned_words"]:
            self.assertNotIn(word, text, word)
        self.assertNotIn("并行倍率", text)

    def test_extremes_are_left_out_not_made_up(self):
        self.put(turn(T0 - DAY + 10 * H, T0 - DAY + 12 * H))
        figures = report_data.figures("daily", NOW, self.found(), T0 - DAY)
        self.assertEqual(set(figures["hidden"]), {"night_hours", "peak", "ask_every", "streak", "busy_hours", "over10_hours"})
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
    """motifs.json: 44 motifs (42 active + m20/m22 retired) in 4 series of 11, and the draw that never repeats the last 10 nor the last series."""

    def test_the_catalog(self):
        motifs = report_motifs.catalog()
        self.assertEqual([m.id for m in motifs], [f"m{n:02d}" for n in range(1, 45)])
        self.assertEqual(len({m.name for m in motifs}), 44)
        series = report_motifs.series_names()
        self.assertEqual(len(series), 4)
        for key in series:
            self.assertEqual(sum(m.series == key for m in motifs), 11, key)
        retired_ids = {m.id for m in motifs if m.retired}
        self.assertEqual(retired_ids, {"m20", "m22"})
        for motif in motifs:
            self.assertIn(motif.variants, (2, 3), motif.id)
            self.assertTrue(motif.summary, motif.id)
            self.assertEqual(len(motif.weights), len(report_motifs.PERIODS), motif.id)
            if motif.retired:
                self.assertTrue(all(w == 0 for w in motif.weights), motif.id)
            else:
                self.assertTrue(all(w > 0 for w in motif.weights), motif.id)
        lean = {p: [m.id for m in motifs if not m.retired and m.weight(p) > m.weight(other)]
                for p, other in (("daily", "weekly_7d"), ("weekly_7d", "daily"))}
        self.assertIn("m06", lean["daily"])  # The 24-hour clock ring is a day's picture.
        self.assertIn("m31", lean["weekly_7d"])  # The 7 × 24 dot card is a week's.
        # 长周期权重按 5 周期独立读取（m33/m34/m37/m42 在长周期显著高于日报），且缺期权重键读入即报错不静默回退
        self.assertGreater(report_motifs.by_id("m33").weight("rolling_90d"), report_motifs.by_id("m33").weight("daily") * 10)
        self.assertGreater(report_motifs.by_id("m34").weight("rolling_90d"), report_motifs.by_id("m34").weight("daily") * 10)
        self.assertGreater(report_motifs.by_id("m37").weight("rolling_90d"), report_motifs.by_id("m37").weight("daily") * 10)
        self.assertGreater(report_motifs.by_id("m42").weight("rolling_90d"), report_motifs.by_id("m42").weight("daily") * 10)
        self.assertEqual(report_motifs.by_id("m36").requires, ("sleep",))
        self.assertEqual(report_motifs.by_id("m34").requires, ("multi_day",))
        self.assertEqual(report_motifs.by_id("m37").requires, ("model_shifts",))
        self.assertEqual(report_motifs.by_id("m37").min_days, 7)
        self.assertEqual(report_motifs.by_id("m38").requires, ("milestones",))
        self.assertEqual(report_motifs.by_id("m39").requires, ("record_board",))
        self.assertEqual(report_motifs.by_id("m40").requires, ("first_day",))
        self.assertEqual(report_motifs.by_id("m41").requires, ("checkup",))
        self.assertEqual(report_motifs.by_id("m42").requires, ("multi_day",))
        self.assertEqual(report_motifs.by_id("m42").min_days, 7)
        self.assertEqual(report_motifs.by_id("m43").requires, ("titles",))
        self.assertEqual(report_motifs.by_id("m44").requires, ("ticker",))
        bad_dir = tempfile.TemporaryDirectory()
        self.addCleanup(bad_dir.cleanup)
        raw_cat = json.loads((V2 / "motifs.json").read_text(encoding="utf-8"))
        del raw_cat["motifs"][0]["weights"]["rolling_90d"]
        (Path(bad_dir.name) / "motifs.json").write_text(json.dumps(raw_cat, ensure_ascii=False), encoding="utf-8")
        report_motifs.catalog.cache_clear()
        try:
            with mock.patch.object(report_motifs, "ASSETS", Path(bad_dir.name)):
                with self.assertRaises(KeyError):
                    report_motifs.catalog()
        finally:
            report_motifs.catalog.cache_clear()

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
        for day in range(100):
            for period in ("daily", "weekly_7d"):
                numbers = report_motifs.stream(report_motifs.seed("abc", period, f"d{day}", 0))
                last = report_motifs.by_id(history[-1]) if history else None
                motif, variant = report_motifs.draw(period, numbers, history[-report_motifs.RECENT:],
                                                    last.series if last else "")
                self.assertNotIn(motif.id, history[-report_motifs.RECENT:])
                self.assertNotIn(motif.id, {"m20", "m22"})
                if last:
                    self.assertNotEqual(motif.series, last.series)
                self.assertLess(variant, motif.variants)
                history.append(motif.id)
        self.assertEqual(len(set(history)), 42)

    def test_retired_and_new_requires_gates(self):
        # 收起的 m20/m22 永不进入抽签池，历史 picks.json 残留也会当场替换
        for rid in ("m20", "m22"):
            m = report_motifs.by_id(rid)
            self.assertTrue(m.retired)
            for p in report_motifs.PERIODS:
                self.assertFalse(report_motifs.eligible(m, p))
        bare = {
            "metrics": {"days": 7, "hours": 40.0, "done": 20, "created": 22},
            "series": {"days": [{"date": f"2026-11-{i + 1:02d}", "hours": 5.0} for i in range(7)]},
            "hidden": [],
            "coverage": {},
            "titles": [],
        }
        for mid in ("m37", "m38", "m39", "m40", "m41", "m43", "m44"):
            self.assertFalse(report_motifs.eligible(report_motifs.by_id(mid), "weekly_7d", bare), mid)
        # m42 要求至少 7 天：6 天拒绝、7 天放行
        six_days = {**bare, "metrics": {**bare["metrics"], "days": 6}, "series": {"days": bare["series"]["days"][:6]}}
        self.assertFalse(report_motifs.eligible(report_motifs.by_id("m42"), "weekly_7d", six_days))
        self.assertTrue(report_motifs.eligible(report_motifs.by_id("m42"), "weekly_7d", bare))
        # 补齐对应字段后全部放行
        rich = {
            "metrics": {
                **bare["metrics"],
                "model_shifts": {"current": {"name": "Opus", "since": "2026-11-01", "days": 7}, "swaps": [], "lead_days": {"Opus": 7}},
                "milestones": [{"key": "created", "value": 10000, "date": "2026-11-05"}],
                "records": [{"key": "hours", "value": 40.0, "previous": 30.0, "previous_date": "2026-10-20"}],
                "first_day": {"date": "2026-10-01", "created": 10, "hours": 3.0, "models": ["Opus"]},
                "agree": {"picked": 16, "counted": 20},
                "pass_streak": {"best_in_period": 45, "record": 90, "record_at": "11-03 10:00"},
                "deep_think_share": 0.85,
                "tokens": {"input": 5_000_000_000, "cache_ratio": 0.95, "output": 20_000_000, "untracked": 0},
            },
            "series": {
                **bare["series"],
                "models": {
                    "names": ["Opus", "Gemini 4 Neon"],
                    "days": [{"date": f"2026-11-{i + 1:02d}", "rounds": {"Opus": 10, "Gemini 4 Neon": 6}, "other": 0, "lead": "Opus"} for i in range(7)],
                    "weeks": [],
                },
            },
            "hidden": [],
            "coverage": {},
            "titles": [{"key": "one_breath", "name": "一口气", "family": "continuous", "ratio": 2.0, "text": "最长连着转了 24 小时", "anon": "最长连着转了 24 小时"}],
        }
        for mid in ("m37", "m38", "m39", "m40", "m41", "m42", "m43", "m44"):
            self.assertTrue(report_motifs.eligible(report_motifs.by_id(mid), "weekly_7d", rich), mid)
        # m41 化验单拒绝低基数样本（如 1 轮日报）
        low_daily = {
            **rich,
            "metrics": {**rich["metrics"], "days": 1, "done": 1, "created": 1,
                        "agree": {"picked": 1, "counted": 1},
                        "pass_streak": {"best_in_period": 1, "record": 1}},
        }
        self.assertFalse(report_motifs.eligible(report_motifs.by_id("m41"), "daily", low_daily))
        # 旧 picks.json 含 m20/m22 时，settle() 当场替换成在役母题
        stale = [{"period": "daily", "date_key": "2026-11-04", "nonce": 0, "motif": "m20", "variant": 0,
                  "poster": None, "caption": None, "story": None, "at": 1793721600}]
        facts, words = report_copy.facts_words(sample(hours=10.0), "daily")
        entry, draws = report_view.settle(stale, "seed123", "daily", "2026-11-04", facts, words, 1793721600)
        self.assertNotIn(entry["motif"], {"m20", "m22"})
        self.assertIsNotNone(draws)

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

    def test_a_reroll_after_the_other_period_moves_off_this_cards_series(self):
        daily, weekly = report_copy.facts_words(sample(), "daily"), report_copy.facts_words(sample(), "weekly_7d")
        for n in range(200):
            owner = f"o{n}"
            day, draws = report_view.settle([], owner, "daily", "2026-11-04", *daily, NOW)
            _, draws = report_view.settle(draws, owner, "weekly_7d", "2026-11-04", *weekly, NOW)
            card, _ = report_view.settle(draws, owner, "daily", "2026-11-04", *daily, NOW + 60, reroll="card")
            self.assertNotEqual(report_motifs.by_id(card["motif"]).series, report_motifs.by_id(day["motif"]).series, owner)


def sample(hourly=None, **metrics):
    """A period's numbers in figures' shape, big enough for most lines; ``metrics`` and ``hourly`` override."""
    base = {"hours": 185.4, "workdays": 23.2, "peak": 12, "peak_at": "14:32", "night_hours": 30.1, "night_days": 5,
            "weekend_hours": 90.0, "created": 130, "done": 120, "stopped": 3, "settled": 123, "pass_rate": 0.9756,
            "questions": 5, "ask_every": 26.0, "tools": [{"name": "Claude Code", "share": 0.6}, {"name": "Codex", "share": 0.4}],
            "top_tool": {"name": "Claude Code", "share": 0.6}, "streak": 42, "days": 7, "active_days": 7,
            "best_day": {"date": "2026-12-09", "weekday": "周三", "hours": 120.5}, "hot_hour": 14, **metrics}
    return {"since": "2026-12-07", "until": "2026-12-13", "metrics": base, "hidden": [],
            "series": {"hourly": hourly or [1.0] * 24}}


def lines(figures, period, relation=""):
    """Every line the bank could use for this period, filled in: {id: text}, the picture's and the caption's."""
    facts, words = report_copy.facts_words(figures, period)
    said = {}
    for entry in report_copy.usable("poster_templates", period, facts, words):
        filled = report_copy.poster(entry["id"], words, relation)
        said[entry["id"]] = f"{filled['title']} / {filled['sub']}"
    for entry in report_copy.usable("share_captions", period, facts, words):
        said[entry["id"]] = report_copy.caption(entry["id"], words, relation)["text"]
    return said


class CopyBankTest(unittest.TestCase):
    """copy_bank.json: 96 lines for the picture and 60 to post with it, every condition and blank a real number."""

    def figures(self, **metrics):
        return sample(**metrics)

    def test_sizes_ids_and_no_banned_words(self):
        bank = report_copy.bank()
        posters, captions = bank["poster_templates"], bank["share_captions"]
        self.assertEqual((len(posters), len(captions)), (96, 60))
        self.assertEqual(len({e["id"] for e in posters + captions}), 156)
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
        facts, words = report_copy.facts_words(self.figures(pass_rate=0.80), "daily")
        self.assertNotIn("s03", {e["id"] for e in report_copy.usable("share_captions", "daily", facts, words)})
        facts, words = report_copy.facts_words(self.figures(pass_rate=0.95), "daily")
        self.assertIn("s03", {e["id"] for e in report_copy.usable("share_captions", "daily", facts, words)})
        facts, words = report_copy.facts_words(self.figures(pass_rate=0.85), "daily")
        self.assertNotIn("p16", {e["id"] for e in report_copy.usable("poster_templates", "daily", facts, words)})
        facts, words = report_copy.facts_words(self.figures(pass_rate=0.95), "daily")
        self.assertIn("p16", {e["id"] for e in report_copy.usable("poster_templates", "daily", facts, words)})
        hidden = dict(self.figures(), hidden=["night_hours", "peak"])
        facts, words = report_copy.facts_words(hidden, "daily")
        for entry in report_copy.usable("poster_templates", "daily", facts, words):
            self.assertFalse({"night_hours", "peak", "peak_at"} & set(report_copy.PLACEHOLDER.findall("".join(report_copy.texts(entry)))))
        # p33 绑定 story=nonstop 且含“没停过”，未以 nonstop 为主角时绝不进池
        facts, words = report_copy.facts_words(
            self.figures(nonstop={"hours": 24.0, "from": "12-08 01:00", "to": "12-09 01:00", "ongoing": False}),
            "weekly_7d",
        )
        self.assertNotIn("p33", {e["id"] for e in report_copy.usable("poster_templates", "weekly_7d", facts, words)})
        self.assertIn("p33", {e["id"] for e in report_copy.usable("poster_templates", "weekly_7d", facts, words, story="nonstop")})

    def test_the_fallback_lines_only_when_nothing_else_fits(self):
        facts, words = report_copy.facts_words(self.figures(), "weekly_7d")
        self.assertFalse(any(report_copy.fallback(e) for e in report_copy.usable("poster_templates", "weekly_7d", facts, words)))
        tiny = self.figures(hours=0.3, workdays=0.0, peak=1, night_hours=0.0, done=0, streak=1, active_days=1, questions=0,
                            ask_every=None, tools=[{"name": "Codex", "share": 1.0}], top_tool={"name": "Codex", "share": 1.0},
                            best_day={"date": "2026-12-09", "weekday": "周三", "hours": 0.3})
        tiny["hidden"] = ["night_hours", "peak", "streak", "ask_every"]
        facts, words = report_copy.facts_words(tiny, "weekly_7d")
        self.assertEqual([e["id"] for e in report_copy.usable("poster_templates", "weekly_7d", facts, words)], ["p51"])

    def test_today_and_yesterday_are_said_right(self):
        _, words = report_copy.facts_words(self.figures(), "daily")
        self.assertEqual(report_copy.fill("今天 AI 替你干了 {hours} 小时", words, "yesterday"), "昨天 AI 替你干了 185.4 小时")
        self.assertEqual(report_copy.fill("昨天让 AI 跑了 {hours} 小时", words, "today"), "今天让 AI 跑了 185.4 小时")
        self.assertEqual(report_copy.fill("昨晚 0 到 7 点，今日份", words, "earlier"), "前一晚 0 到 7 点，当日份")
        self.assertEqual(report_copy.fill("昨晚 0 到 7 点", words, "today"), "昨晚 0 到 7 点")

    def test_a_used_up_pool_takes_the_longest_unused_and_a_reroll_moves_off(self):
        entries = [{"id": "a"}, {"id": "b"}, {"id": "c"}]
        used = {"a": 300, "b": 100, "c": 200}
        for number in (0.0, 0.5, 0.99):
            self.assertEqual(report_copy.choose(entries, used, number)["id"], "b")
            self.assertEqual(report_copy.choose(entries, used, number, current="b")["id"], "c")
            self.assertNotEqual(report_copy.choose(entries, {}, number, current="a")["id"], "a")
        self.assertEqual(report_copy.choose(entries[:1], used, 0.3, current="a")["id"], "a")  # Nothing else to take.
        self.assertIsNone(report_copy.choose([], used, 0.3))


class TrueWordsTest(Base):
    """What the picture and the caption say holds for the numbers drawn: no 跑完 0 轮, no 这 7 天 for a four-day week, the
    main tool the one with the most hours, the motif named the one painted, and each line's conditions fit its words."""

    def test_nothing_done_yet_says_no_rounds(self):
        self.put(turn(T0 + 8 * H, status="running"))  # One turn running since 08:00 and nothing done today.
        view = self.view("daily", live=True)
        self.assertEqual((view["mode"], view["metrics"]["done"]), ("live", 0))
        said = lines(view, "daily", "today")
        self.assertTrue(any(key.startswith("p") for key in said) and any(key.startswith("s") for key in said), said)
        for entry_id, text in said.items():
            self.assertNotRegex(text, r"(?<![\d.])0 轮", entry_id)
        self.assertNotRegex(view["copy"]["poster"]["sub"] + view["copy"]["caption"]["text"], r"(?<![\d.])0 轮")
        week = self.view("weekly_7d")
        self.assertIsNotNone(week["copy"]["poster"])
        self.assertIsNotNone(week["copy"]["caption"])
        for figures, period in ((sample(done=0, settled=0, pass_rate=None, hours=0.3, workdays=0.0), "daily"),
                                (sample(done=0, settled=0, pass_rate=None, hours=0.3, workdays=0.0), "weekly_7d")):
            figures["hidden"] = ["pass_rate", "night_hours", "peak", "streak", "ask_every"]
            facts, words = report_copy.facts_words(figures, period)
            self.assertIsNone(words["done"])
            for kind in ("poster_templates", "share_captions"):
                self.assertTrue(report_copy.usable(kind, period, facts, words), (kind, period))

    def test_a_four_day_week_is_not_called_seven_days(self):
        for back in (3, 2, 1):
            self.put(turn(T0 - back * DAY + 9 * H, T0 - back * DAY + 20 * H))
        self.put(turn(T0 + 9 * H, T0 + 12 * H))
        view = self.view("weekly_7d")
        self.assertEqual((view["metrics"]["days"], view["label"]), (4, "近 4 天周报 · 11.01–11.04*"))
        said = lines(view, "weekly_7d")
        self.assertTrue(said)
        for entry_id, text in said.items():
            self.assertNotRegex(text, r"七|一周|单周|(?<!\d)7 天|(?<!\d)7 晚", entry_id)
        _, words = report_copy.facts_words(view, "weekly_7d")
        self.assertEqual(report_copy.poster("p51", words)["title"], "近 4 天协作小结")
        self.assertEqual(report_copy.quip_input(view, "weekly_7d")["period"], "近 4 天周报")
        # 带看点（如 nonstop）的不满 7 天周报也不能说出“这 7 天/这一周”
        short_nonstop = sample(
            days=4, active_days=4,
            nonstop={"hours": 18.0, "from": "11-01 09:00", "to": "11-02 03:00", "ongoing": False},
            wow={"hours": {"this": 40.0, "last": 20.0, "change": 1.0}},
            delegation={"lead_share": 0.5, "leads": 2, "dispatches": 10, "topics": 4},
            battlefield={"by": "repo", "rows": [{"name": "r1", "code": "仓库 A", "share": 0.7}], "count": 2},
            records=[{"key": "hours", "value": 40.0, "previous": 30.0, "previous_date": "2026-10-20"}],
        )
        sfacts, swords = report_copy.facts_words(short_nonstop, "weekly_7d")
        for kind in ("poster_templates", "share_captions"):
            for entry in report_copy.usable(kind, "weekly_7d", sfacts, swords, story="nonstop"):
                filled = report_copy.poster(entry["id"], swords) if kind == "poster_templates" else report_copy.caption(entry["id"], swords)
                joined = f"{filled.get('title', '')} {filled.get('sub', '')} {filled.get('text', '')}"
                self.assertNotRegex(joined, r"七|一周|单周|全周|(?<!\d)7 天|(?<!\d)7 晚", entry["id"])
        full = sample()  # A whole week still says 7.
        _, words = report_copy.facts_words(full, "weekly_7d")
        self.assertEqual(report_copy.poster("p50", words)["sub"], "单日跑出 120.5 小时，近 7 天合计 185.4 小时。")
        self.assertIn("p48", lines(full, "weekly_7d"))  # 7 天天天有活.

    def test_the_main_tool_is_the_one_with_the_most_hours(self):
        self.put(turn(T0 - DAY + 8 * H, T0 - DAY + 18 * H, harness="mystery"))  # Ten hours of an engine with no name.
        self.put(turn(T0 - DAY + 9 * H, T0 - DAY + 10 * H, harness="codex"))
        figures = report_data.figures("daily", NOW, self.found(), T0 - DAY)
        m = figures["metrics"]
        self.assertEqual([tool["name"] for tool in m["tools"]], [report_data.OTHER_ENGINE, "Codex"])
        self.assertIsNone(m["top_tool"])
        self.assertIn("top_tool", figures["hidden"])
        facts, words = report_copy.facts_words(figures, "daily")
        self.assertEqual((words["top_engine"], facts["dual_engine"]), (None, 0))
        for entry_id, text in lines(figures, "daily", "yesterday").items():
            self.assertNotIn("Codex", text, entry_id)
        self.assertEqual(report_copy.OTHER_ENGINE, report_data.OTHER_ENGINE)
        named = [{"name": "Claude Code", "share": 0.6}, {"name": report_data.OTHER_ENGINE, "share": 0.4}]
        self.assertEqual(report_copy.facts_words(sample(tools=named), "weekly_7d")[0]["dual_engine"], 0)
        named[1]["name"] = "Codex"
        self.assertEqual(report_copy.facts_words(sample(tools=named), "weekly_7d")[0]["dual_engine"], 1)

    def test_the_butler_names_the_motif_that_was_painted(self):
        self.busy_week()
        view = self.view("weekly_7d")
        view["draw"].update(motif="m18", name=report_motifs.by_id("m18").name)
        only_m01 = tempfile.TemporaryDirectory()
        self.addCleanup(only_m01.cleanup)
        (Path(only_m01.name) / "motifs").mkdir()
        shutil.copy(V2 / "motifs.json", Path(only_m01.name) / "motifs.json")
        shutil.copy(V2 / "motifs" / "m01.js", Path(only_m01.name) / "motifs" / "m01.js")
        messenger = mock.Mock()
        messenger.send_image.return_value = "om_picture"
        env = types.SimpleNamespace(chat=lambda: "oc_owner", state_dir=self.state, profile="p", messenger=messenger,
                                    voice=mock.Mock(), runtime=mock.Mock(log=mock.Mock()))
        with mock.patch.object(report_motifs, "ASSETS", Path(only_m01.name)), \
                mock.patch.object(usage_report, "make", return_value=(self.state / "x.png", view)):
            answer = usage_report.send_tool(env, types.SimpleNamespace(id="r1", args={"period": "weekly_7d"}))
            self.assertTrue(answer["ok"], answer)
            self.assertIn(f"母题 {report_motifs.by_id('m01').name}", answer["text"])
            self.assertNotIn(report_motifs.by_id("m18").name, answer["text"])
            self.assertEqual([report_motifs.painted(motif).id for motif in ("m18", "m01")], ["m01", "m01"])
        # 缺指标门控：单日缺 sleep/book/leverage/nonstop/hands/tokens 时，Python 抽签直接筛掉不合格母题，
        # 即便 picks.json 旧记录里记了 m36 也会当场换合格母题，确保管家报的、picks.json 记的、图上实际画的完全同一套
        sparse = self.view("daily")
        sparse_gated = {
            **sparse,
            "hidden": sorted(set(sparse["hidden"]) | {"nonstop", "sleep", "book", "leverage", "hands", "tokens"}),
        }
        gated_ids = {"m02", "m03", "m16", "m23", "m33", "m34", "m35", "m36"}
        for mid in gated_ids:
            self.assertFalse(report_motifs.eligible(report_motifs.by_id(mid), "daily", sparse_gated), mid)
        for seed_i in range(200):
            drawn, _ = report_motifs.draw("daily", report_motifs.stream(seed_i), figures=sparse_gated)
            self.assertNotIn(drawn.id, gated_ids)
        picks_path = report_view.folder(self.state) / report_view.PICKS
        write_json(picks_path, {"draws": [{
            "period": "daily", "date_key": sparse["date_key"], "nonce": 0,
            "motif": "m36", "variant": 0, "poster": None, "caption": None, "story": None, "at": round(NOW),
        }]})
        rebuilt = self.view("daily")
        self.assertNotEqual(rebuilt["draw"]["motif"], "m36")
        self.assertTrue(report_motifs.eligible(report_motifs.by_id(rebuilt["draw"]["motif"]), "daily", rebuilt))
        if NODE:
            resolved = node("const v = " + json.dumps(rebuilt, ensure_ascii=False) + "; console.log(JSON.stringify(CoveyReport.resolve(v)));")
            self.assertEqual(resolved, rebuilt["draw"]["motif"])
        with mock.patch.object(usage_report, "make", return_value=(self.state / "y.png", rebuilt)):
            butler_ans = usage_report.send_tool(env, types.SimpleNamespace(id="r2", args={"period": "daily"}))
            self.assertTrue(butler_ans["ok"], butler_ans)
            self.assertIn(f"母题 {rebuilt['draw']['name']}", butler_ans["text"])
            self.assertNotIn(report_motifs.by_id("m36").name, butler_ans["text"])

    def test_each_lines_conditions_fit_its_words(self):
        def usable_ids(figures, period="daily", story=""):
            facts, words = report_copy.facts_words(figures, period)
            return {entry["id"] for kind in ("poster_templates", "share_captions")
                    for entry in report_copy.usable(kind, period, facts, words, story=story)}
        # p48 / s30 写“7 天天天有活 / 这一周”：必须满 7 天且 7 天全勤
        self.assertFalse({"p48", "s30"} & usable_ids(sample(days=7, active_days=6), "weekly_7d"))
        self.assertFalse({"p48", "s30"} & usable_ids(sample(days=6, active_days=6), "weekly_7d"))
        self.assertTrue({"p48", "s30"} <= usable_ids(sample(days=7, active_days=7), "weekly_7d"))
        # p06 写“凌晨 7 个钟点每小时都有活”：要求 0–7 点全部 7 个小时非零且工时达标
        six_hours = [2.0] * 6 + [0.0] + [1.0] * 17
        seven_hours = [2.0] * 7 + [1.0] * 17
        self.assertNotIn("p06", usable_ids(sample(six_hours, night_hours=12.0), "daily"))
        self.assertIn("p06", usable_ids(sample(seven_hours, night_hours=14.0), "daily"))
        # p33 / s27 含“没停过”：只有当 story=nonstop 且连续时长达标时才放行，其余看点绝不选中
        long_run = sample(nonstop={"hours": 18.0, "from": "12-08 01:00", "to": "12-08 19:00", "ongoing": False})
        self.assertFalse({"p33", "s27"} & usable_ids(long_run, "weekly_7d"))
        self.assertFalse({"p33", "s27"} & usable_ids(long_run, "weekly_7d", story="hours"))
        self.assertTrue({"p33", "s27"} <= usable_ids(long_run, "weekly_7d", story="nonstop"))
        # 昨日收版：把日报句子里的“今天”按口径换成“昨天”
        caption = lines(sample(done=120), "daily", "yesterday")["s03"]
        self.assertIn("昨天做完", caption)
        self.assertNotIn("今天做完", caption)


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

    def test_symbols_and_the_old_jargon_are_caught_too(self):
        basis = {"hours": "17", "done": "3", "hot_window": "14:00–15:00"}
        for raw, why in (("昨天 AI 跑了 17 小时，做完 3 轮，给自己点个⭐", "emoji"),
                         ("昨天 AI 跑了 17 小时，做完 3 轮‼省心不少", "emoji"),
                         ("昨天 AI 跑了 17 小时，并行倍率拉满，做完 3 轮", "banned"),
                         ("昨天 AI 跑了 17 小时，缓存命中率很高，做完 3 轮", "banned"),
                         ("昨天 AI 跑了 17 小时，做完 3 轮，tok/s 很稳", "banned")):
            self.assertTrue(report_copy.quip_checked(raw, basis)[1].startswith(why), raw)
        self.assertEqual(report_copy.quip_checked("昨天 AI 跑了 17 小时 · 做完 3 轮，14:00–15:00 最忙", basis)[1], "")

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
    """registry.js and all 44 motifs (m01–m44): the shared entry the Bridge's picture and the web page both draw with."""

    def _rich_overlay(self, base):
        extra = {
            "done": max(int(base["metrics"].get("done") or 0), 24),
            "created": max(int(base["metrics"].get("created") or 0), 28),
            "owner_inputs": 120, "minutes_per_input": 42.0, "rounds_per_input": 4.2,
            "nonstop": {"hours": 18.5, "from": "11-02 08:00", "to": "11-03 02:30", "ongoing": False},
            "sleep": {"date": "2026-11-03", "from": "01:20", "to": "08:30", "away_hours": 7.2, "ai_hours": 12.4, "done": 36, "topics": 8},
            "sleeps": [
                {"date": "2026-11-02", "from": "01:10", "to": "08:15", "away_hours": 7.1, "ai_hours": 9.2, "done": 28, "topics": 6},
                {"date": "2026-11-03", "from": "01:20", "to": "08:30", "away_hours": 7.2, "ai_hours": 12.4, "done": 36, "topics": 8},
            ],
            "hands": {"commands": 320, "failed": 12, "edits": 90, "files": 44, "subagents": 18, "untracked": 0},
            "tokens": {"input": 18_500_000_000, "cache_ratio": 0.94, "output": 24_000_000, "untracked": 0},
            "book": {"days": 5, "rounds": 42, "hours": 38.6, "since": "2026-10-29", "until": "2026-11-03"},
            "agree": {"picked": 34, "counted": 42},
            "reply": {"count": 36, "median_s": 145.0, "p25_s": 80.0, "p75_s": 260.0, "within5_share": 0.78, "fastest_s": 22.0, "slowest_s": 900.0},
            "pass_streak": {"current": 64, "best_in_period": 128, "record": 256, "record_at": "11-02 18:10"},
            "deep_think_share": 0.91,
            "models_by_hours": [{"name": "Gemini 4 Neon", "share": 0.56}, {"name": "Opus", "share": 0.44}],
            "model_shifts": {
                "lead_days": {"Gemini 4 Neon": 4, "Opus": 3},
                "swaps": [{"date": "2026-11-01", "from": "Opus", "to": "Gemini 4 Neon"}],
                "alternation": None,
                "current": {"name": "Gemini 4 Neon", "since": "2026-11-01", "days": 4},
                "first_seen": [{"name": "Opus", "date": "2026-10-17"}, {"name": "Gemini 4 Neon", "date": "2026-10-29"}],
                "week_shift": {"name": "Gemini 4 Neon", "from": {"since": "2026-10-22", "until": "2026-10-28", "share": 0.32}, "to": {"since": "2026-10-29", "until": "2026-11-04", "share": 0.56}},
            },
            "milestones": [
                {"key": "created", "value": 10000, "date": "2026-11-02"},
                {"key": "hours", "value": 1000, "date": "2026-10-28"},
            ],
            "next_milestones": [{"key": "created", "value": 20000, "left": 4800}],
            "first_day": {"date": "2026-10-17", "created": 18, "hours": 4.5, "models": ["Opus"]},
            "record_wall": [
                {"key": "hours", "value": 143.5, "date": "2026-11-03"},
                {"key": "created", "value": 934, "date": "2026-11-03"},
                {"key": "nonstop", "value": 47.5, "date": "2026-11-02"},
                {"key": "pass_streak", "value": 256, "date": "2026-11-02"},
            ],
            "wow": {"hours": {"this": 106.0, "last": 82.0, "change": 0.2927}, "created": {"this": 420, "last": 310, "change": 0.3548}, "inputs": {"this": 95, "last": 112, "change": -0.1518}},
        }
        days_list = base["series"]["days"]
        model_days = [
            {"date": d["date"], "rounds": {"Opus": 18 if i < 3 else 12, "Gemini 4 Neon": 10 if i < 3 else 22},
             "other": 1, "lead": "Opus" if i < 3 else "Gemini 4 Neon"}
            for i, d in enumerate(days_list)
        ]
        return {
            **base,
            "hidden": [],
            "coverage": {},
            "metrics": {**base["metrics"], **extra},
            "series": {**base["series"], "models": {"names": ["Gemini 4 Neon", "Opus"], "days": model_days, "weeks": []}},
            "titles": [
                {"key": "one_breath", "name": "一口气", "family": "continuous", "ratio": 2.4, "text": "最长连着转了 47.5 小时", "anon": "最长连着转了 47.5 小时"},
                {"key": "few_words", "name": "话少活多", "family": "leverage", "ratio": 1.6, "text": "一句话换来 42 分钟的活", "anon": "一句话换来 42 分钟的活"},
            ],
        }

    def test_all_44_motifs_draw_both_periods_and_m01_stands_in_for_unknown(self):
        self.busy_week()
        write_json(self.state / "bot-identity.json", {"owner": "ou_x", "owner_name": "<b>张&三</b>"})
        daily_base = self.view("daily")
        weekly_base = self.view("weekly_7d", hide_name=True)
        # 补齐专卡必需指标，验证全部 44 套母题在数据齐全时都能真实画出自身；同时验证缺指标时入口自动门控切换且绝不回落到已收起的 m20/m22
        daily_rich = self._rich_overlay(daily_base)
        weekly_rich = self._rich_overlay(weekly_base)
        expected_ids = [f"m{n:02d}" for n in range(1, 45)]
        probe_views = [
            {**daily_base, "draw": {**daily_base["draw"], "motif": "m17", "variant": 0}},
            {**weekly_base, "draw": {**weekly_base["draw"], "motif": "m99", "variant": 0}},
            {**daily_base, "hidden": ["sleep"], "draw": {**daily_base["draw"], "motif": "m36", "variant": 0}},
            {**daily_base, "draw": {**daily_base["draw"], "motif": "m34", "variant": 0}},
            {**daily_base, "draw": {**daily_base["draw"], "motif": "m37", "variant": 0}},
            {**daily_base, "draw": {**daily_base["draw"], "motif": "m42", "variant": 0}},
            {**daily_base, "titles": [], "draw": {**daily_base["draw"], "motif": "m43", "variant": 0}},
        ]
        script = (
            "const daily = " + json.dumps(daily_rich, ensure_ascii=False) + ";"
            "const weekly = " + json.dumps(weekly_rich, ensure_ascii=False) + ";"
            "const probes = " + json.dumps(probe_views, ensure_ascii=False) + ";"
            "const ids = CoveyReport.registered();"
            "const dailySvgs = Object.fromEntries(ids.map(id => [id, CoveyReport.renderMotif(Object.assign({}, daily, {draw: Object.assign({}, daily.draw, {motif: id, variant: 0})}), {})]));"
            "const weeklySvgs = Object.fromEntries(ids.map(id => [id, CoveyReport.renderMotif(Object.assign({}, weekly, {draw: Object.assign({}, weekly.draw, {motif: id, variant: 0})}), {})]));"
            "console.log(JSON.stringify({registered: ids, used: probes.map(CoveyReport.resolve), dailySvgs, weeklySvgs}));"
        )
        got = node(script)
        self.assertEqual(got["registered"], expected_ids)
        self.assertEqual(got["used"][:2], ["m17", "m01"])  # Registered draws itself; unknown falls back to m01.
        self.assertNotEqual(got["used"][2], "m36")  # 缺少 sleep 时入口门控自动切走，绝不造假交班时间
        self.assertNotEqual(got["used"][3], "m34")  # 日报单日自动切离多日圆点日历
        self.assertNotEqual(got["used"][4], "m37")  # 日报不满 7 天自动切离换班线
        self.assertNotEqual(got["used"][5], "m42")  # 日报不满 7 天自动切离咖啡集点卡
        self.assertNotEqual(got["used"][6], "m43")  # 无实测称号时自动切离球员卡
        for resolved_id in got["used"]:
            self.assertNotIn(resolved_id, {"m20", "m22"})
        for motif_id in expected_ids:
            d_svg = got["dailySvgs"][motif_id]
            w_svg = got["weeklySvgs"][motif_id]
            for tag, svg in (("daily", d_svg), ("weekly", w_svg)):
                self.assertTrue(svg.startswith("<svg") and svg.endswith("</svg>"), (motif_id, tag))
                self.assertIn('width="600" height="820"', svg, (motif_id, tag))
                if not (tag == "daily" and motif_id in ("m34", "m37", "m42")):
                    self.assertIn(f'data-motif="{motif_id}"', svg, (motif_id, tag))
                self.assertNotIn("NaN", svg, (motif_id, tag))
                self.assertNotIn("undefined", svg, (motif_id, tag))
                self.assertNotRegex(svg, r"[一-鿿][0-9]|[0-9][一-鿿]", (motif_id, tag))
            self.assertNotIn("<b>", d_svg, motif_id)
            self.assertNotIn("张", w_svg, motif_id)  # 隐藏姓名.
        self.assertIn("&lt;b&gt;张&amp;三&lt;/b&gt;", got["dailySvgs"]["m01"])
        self.assertIn("周四", got["weeklySvgs"]["m01"])

    def test_web_v2_mirror_matches_shared_assets_byte_for_byte(self):
        web_v2 = Path(__file__).resolve().parents[1] / "web" / "client" / "src" / "cv" / "usage-report" / "v2"
        root_names = ("motifs.json", "copy_bank.json", "registry.js")
        self.assertTrue(web_v2.is_dir(), "missing web v2 mirror; run `cd web && node scripts/sync-usage-report.mjs`")
        self.assertEqual({p.name for p in web_v2.iterdir() if p.is_file()}, set(root_names))
        for name in root_names:
            self.assertEqual(
                (web_v2 / name).read_bytes(),
                (V2 / name).read_bytes(),
                f"v2/{name} differs from web mirror; run `cd web && node scripts/sync-usage-report.mjs`",
            )
        src_motifs = sorted(p.name for p in (V2 / "motifs").iterdir() if p.is_file())
        web_motifs = sorted(p.name for p in (web_v2 / "motifs").iterdir() if p.is_file())
        self.assertEqual(src_motifs, [f"m{n:02d}.js" for n in range(1, 45)])
        self.assertEqual(web_motifs, src_motifs)
        for name in src_motifs:
            self.assertEqual(
                (web_v2 / "motifs" / name).read_bytes(),
                (V2 / "motifs" / name).read_bytes(),
                f"v2/motifs/{name} differs from web mirror; run `cd web && node scripts/sync-usage-report.mjs`",
            )

    def test_a_three_character_name_stays_inside_the_seal(self):
        got = node("const owner = name => ({name, seal: {shape: 'square', grid: ['10001', '01010', '00100', '01010', '10001']}});"
                   "const sizes = name => Array.from(CoveyReport.kit.seal(owner(name), 0, 0, 45, '#000')"
                   ".matchAll(/font-size=\"([\\d.]+)\"/g), m => +m[1]);"
                   "console.log(JSON.stringify(['张', '张三', '欧阳娜'].map(sizes)));")
        self.assertEqual([len(sizes) for sizes in got], [1, 2, 3])
        for sizes in got:
            self.assertLessEqual(sum(sizes) * 1.02, 45 - 6, sizes)  # The stacked characters inside the 3px frame.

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

    def test_one_day_weekly_has_no_nan_across_all_32_motifs(self):
        self.put(turn(T0 + 9 * H, T0 + 12 * H))
        one_day_weekly = self.view("weekly_7d")
        self.assertEqual(len(one_day_weekly["series"]["days"]), 1)
        script = (
            "const base = " + json.dumps(one_day_weekly, ensure_ascii=False) + ";"
            "const out = {};"
            "for (const id of CoveyReport.registered()) {"
            "  const n = CoveyReport.info(id).palettes.length;"
            "  for (let v = 0; v < n; v += 1) {"
            "    const svg = CoveyReport.renderMotif(Object.assign({}, base, {draw: Object.assign({}, base.draw, {motif: id, variant: v})}), {});"
            "    if (/NaN|undefined/.test(svg)) out[`${id}_v${v}`] = svg.match(/.{0,25}(?:NaN|undefined).{0,25}/)[0];"
            "  }"
            "}"
            "console.log(JSON.stringify(out));"
        )
        self.assertEqual(node(script), {})

    def test_registry_half_even_rounding_and_boundary_hardening(self):
        self.busy_week()
        daily = self.view("daily")
        script = (
            "const k = CoveyReport.kit;"
            "const daily = " + json.dumps(daily, ensure_ascii=False) + ";"
            "const badMotifs = ['__proto__', 'constructor', 'toString', 'm99'].map(m => CoveyReport.resolve(Object.assign({}, daily, {draw: Object.assign({}, daily.draw, {motif: m})})));"
            "const badVariants = [-1, -99, NaN, undefined, 999].map(v => CoveyReport.renderMotif(Object.assign({}, daily, {draw: Object.assign({}, daily.draw, {motif: 'm01', variant: v})}), {}).startsWith('<svg'));"
            "const wrap1 = k.wrap('这是一段很长很长肯定超出一行宽度的测试句子用于验证截断', 14, 120, 1);"
            "const ctrlEsc = k.esc('A\\x00B\\x08C\\x0bD\\x1fE');"
            "const sealEsc = k.seal({name: '张', seal: {shape: 'round\" onload=\"x', grid: ['10001','01010','00100','01010','10001']}}, 0, 0, 36, '#000');"
            "const longName = 'Christopher Alexander Montgomery-Worthington 司马相如文测试超长署名';"
            "const longTxt = k.text(longName, 0, 20, {size: 22, fill: '#000', width: 120});"
            "const longFs = parseFloat((longTxt.match(/font-size=\"([\\d.]+)\"/) || [0, 0])[1]);"
            "const m30v1 = CoveyReport.renderMotif(Object.assign({}, daily, {owner: Object.assign({}, daily.owner, {name: 'Zhang Xinyu'}), draw: Object.assign({}, daily.draw, {motif: 'm30', variant: 1})}), {});"
            "const m30Title = m30v1.match(/<text[^>]*>COVEY 翻牌时刻表 · 深蓝时刻<\\/text>/)[0];"
            "const m30TitleFs = parseFloat(m30Title.match(/font-size=\"([\\d.]+)\"/)[1]);"
            "console.log(JSON.stringify({"
            "  one_025: k.one(0.25), one_225: k.one(2.25), one_035: k.one(0.35),"
            "  every_125: k.every(12.5), every_135: k.every(13.5), every_225: k.every(2.25),"
            "  pct_half: k.pct(0.1225),"
            "  badMotifs, badVariants, wrap1, ctrlEsc, sealEsc, longFs, longHasEllipsis: longTxt.includes('…'), m30TitleFs"
            "}));"
        )
        got = node(script)
        self.assertEqual(got["one_025"], report_copy.one(0.25))
        self.assertEqual(got["one_225"], report_copy.one(2.25))
        self.assertEqual(got["one_035"], report_copy.one(0.35))
        self.assertEqual(got["every_125"], report_copy.every(12.5))
        self.assertEqual(got["every_135"], report_copy.every(13.5))
        self.assertEqual(got["every_225"], report_copy.every(2.25))
        self.assertEqual(got["pct_half"], report_copy.percent(0.1225))
        self.assertEqual(got["badMotifs"], ["m01", "m01", "m01", "m01"])
        self.assertEqual(got["badVariants"], [True] * 5)
        self.assertEqual(len(got["wrap1"]), 1)
        self.assertTrue(got["wrap1"][0].endswith("…"))
        self.assertEqual(got["ctrlEsc"], "ABCDE")
        self.assertIn('data-seal="round&quot; onload=&quot;x"', got["sealEsc"])
        self.assertGreaterEqual(got["longFs"], 11.0)
        self.assertTrue(got["longHasEllipsis"])
        # m30 深蓝时刻在长署名 Zhang Xinyu 下须按剩余空间收紧标题字号，避免撞到署名
        self.assertLessEqual(got["m30TitleFs"], 26.5)

    def test_review_regressions_m39_m41_m44_m14_records_and_streak(self):
        self.busy_week()
        weekly = self._rich_overlay(self.view("weekly_7d"))
        weekly["period"] = "rolling_30d"
        weekly["metrics"]["days"] = 30
        weekly["metrics"]["active_days"] = 28
        weekly["metrics"]["records"] = [
            {"key": "hours", "value": 300.0, "previous": 200.0, "previous_date": "2026-10-20"},
            {"key": "created", "value": 900, "previous": 200, "previous_date": "2026-10-20"},
        ]
        weekly["metrics"]["near_records"] = [
            {"key": "hours", "value": 277.7, "record": 290.5, "record_date": "2026-10-15"},
        ]
        weekly["metrics"]["delegation"] = {"lead_share": 0.731, "leads": 5, "dispatches": 120}
        weekly["stories"] = [
            {"key": "delegation", "role": "main", "family": "leverage",
             "text": {"title": "73% 的工时花在负责人派的活上", "sub": "5 个负责人派活 120 次"}},
        ]
        script = (
            "const k = CoveyReport.kit;"
            "const base = " + json.dumps(weekly, ensure_ascii=False) + ";"
            "const m41 = CoveyReport.renderMotif(Object.assign({}, base, {draw: Object.assign({}, base.draw, {motif: 'm41', variant: 0})}), {});"
            "const m41Plain = m41.replace(/<[^>]+>/g, ' ');"
            "const m44 = CoveyReport.renderMotif(Object.assign({}, base, {draw: Object.assign({}, base.draw, {motif: 'm44', variant: 0})}), {});"
            "const m39v = Object.assign({}, base, {hidden: ['peak'], metrics: Object.assign({}, base.metrics, {records: [], record_wall: [{key: 'peak', value: 1, date: '2026-11-01'}]}), draw: Object.assign({}, base.draw, {motif: 'm39', variant: 0})});"
            "const m39 = CoveyReport.renderMotif(m39v, {});"
            "const m21 = CoveyReport.renderMotif(Object.assign({}, base, {story: 'delegation', draw: Object.assign({}, base.draw, {motif: 'm21', variant: 0})}), {});"
            "const m14Tok = CoveyReport.renderMotif(Object.assign({}, base, {story: 'tokens', draw: Object.assign({}, base.draw, {motif: 'm14', variant: 0})}), {});"
            "const recHero = k.storyHero(Object.assign({}, base, {story: 'records'}));"
            "const recSer = k.storySeries(Object.assign({}, base, {story: 'records'}), recHero, 7);"
            "const brokenAll = Object.assign({}, base, {period: 'all', first_date: '2025-12-15', story: 'streak', metrics: Object.assign({}, base.metrics, {days: 365, active_days: 300, streak: 45})});"
            "const streakHero = k.storyHero(brokenAll);"
            "console.log(JSON.stringify({"
            "  m41Comma: /,[^0-9\\s]/.test(m41Plain),"
            "  m41OldWords: /偏高|偏低|偏快|按有效轮次实测统计/.test(m41Plain),"
            "  m41HoursRef: m41Plain.includes('按累计工时占比'),"
            "  m44Clean: !m44.includes('实测规模') && m44.includes('本期读入 Token') && m44.includes('本期做完轮次'),"
            "  m39SpanLabel: m39.includes('30 天最高工时 · 差一点') && !m39.includes('单日最高工时 · 差一点'),"
            "  m39NoHiddenPeak: !m39.includes('最高同时开动'),"
            "  m21NoDupTitle: !m21.includes('的工时花在负责人派的活上') && (m21.match(/73\\.1%/g) || []).length === 1,"
            "  m14TokOk: m14Tok.includes('本期读入 Token') && m14Tok.includes('亿 Token'),"
            "  recKey: recHero.metricKey, recSer: recSer.metric,"
            "  streakSub: streakHero.sub,"
            "  spacedOk: k.spaced('Opus、GPT-6 Astra 62.2%。') === 'Opus、GPT-6 Astra 62.2%。',"
            "}));"
        )
        got = node(script)
        self.assertFalse(got["m41Comma"])
        self.assertFalse(got["m41OldWords"])
        self.assertTrue(got["m41HoursRef"])
        self.assertTrue(got["m44Clean"])
        self.assertTrue(got["m39SpanLabel"])
        self.assertTrue(got["m39NoHiddenPeak"])
        self.assertTrue(got["m21NoDupTitle"])
        self.assertTrue(got["m14TokOk"])
        self.assertEqual(got["recKey"], "created")
        self.assertEqual(got["recSer"], "created")
        self.assertNotIn("2025.12.15", got["streakSub"])
        self.assertTrue(got["spacedOk"])

    def test_m29_30d_record_sub_not_truncated_and_hours_layout_kept(self):
        self.busy_week()
        view = self._rich_overlay(self.view("weekly_7d"))
        view["period"] = "rolling_30d"
        view["metrics"].update(
            days=30,
            active_days=30,
            hours=3067.8,
            created=13946,
            done=13800,
            records=[{"key": "created", "value": 13946, "previous": 4147, "previous_date": "2026-11-15"}],
        )
        script = (
            "const base = " + json.dumps(view, ensure_ascii=False) + ";"
            "const rec = [0, 1].map(v => CoveyReport.renderMotif(Object.assign({}, base, {story: 'records', draw: Object.assign({}, base.draw, {motif: 'm29', variant: v})}), {}));"
            "const hrs = CoveyReport.renderMotif(Object.assign({}, base, {story: null, draw: Object.assign({}, base.draw, {motif: 'm29', variant: 1})}), {});"
            "console.log(JSON.stringify({rec, hrs}));"
        )
        got = node(script)
        for svg in got["rec"]:
            self.assertIn("13,946", svg)
            self.assertIn("原纪录 4,147 轮（10.17–11.15 那 30 天）", svg)
            self.assertIn('y="226"', svg)
            self.assertIn('y="242"', svg)
            self.assertNotIn("…", svg)
        self.assertIn("近 30 天实测累计工时", got["hrs"])
        self.assertIn('y="214"', got["hrs"])
        self.assertIn('y="184"', got["hrs"])
        self.assertIn('y="236"', got["hrs"])
        self.assertIn("完成 13,800 轮", got["hrs"])
        self.assertNotIn("…", got["hrs"])

    def test_m10_30d_wow_no_ellipsis_and_m44_missing_wow_hero_family(self):
        self.busy_week()
        view = self._rich_overlay(self.view("weekly_7d"))
        view["period"] = "rolling_30d"
        view["metrics"].update(
            days=30,
            active_days=30,
            hours=3072.3,
            workdays=384.0,
            created=13946,
            done=13800,
            wow={
                "hours": {"this": 3072.3, "last": 1014.4, "change": 2.0287},
                "created": {"this": 13946, "last": 4147, "change": 2.3629},
                "inputs": {"this": 1120, "last": 1480, "change": -0.2432},
            },
        )
        script = (
            "const base = " + json.dumps(view, ensure_ascii=False) + ";"
            "const m10 = [0, 1].map(v => CoveyReport.renderMotif(Object.assign({}, base, {story: 'wow', draw: Object.assign({}, base.draw, {motif: 'm10', variant: v})}), {}));"
            "const m10SinceView = Object.assign({}, base, {"
            "  story: 'wow',"
            "  coverage: Object.assign({}, base.coverage, {wow: {level: 'aux', share: 0.7, since: '2026-12-01'}}),"
            "  draw: Object.assign({}, base.draw, {motif: 'm10', variant: 0}),"
            "});"
            "const m10Since = CoveyReport.renderMotif(m10SinceView, {});"
            "const m10Hrs = CoveyReport.renderMotif(Object.assign({}, base, {story: null, draw: Object.assign({}, base.draw, {motif: 'm10', variant: 0})}), {});"
            "let noWowFams = null, withWowFams = null;"
            "const noWow = Object.assign({}, base, {metrics: Object.assign({}, base.metrics, {wow: null}), draw: Object.assign({}, base.draw, {motif: 'm44', variant: 0})});"
            "const withWow = Object.assign({}, base, {draw: Object.assign({}, base.draw, {motif: 'm44', variant: 0})});"
            "const orig = CoveyReport.info('m44');"
            "const noWowCopy = Object.assign({}, noWow, {copy: Object.assign({}, noWow.copy, {poster: {id: '', title: '比上一个 30 天多跑 20%', sub: '', family: 'change'}})});"
            "const withWowCopy = Object.assign({}, withWow, {copy: Object.assign({}, withWow.copy, {poster: {id: '', title: '比上一个 30 天多跑 20%', sub: '', family: 'change'}})});"
            "let seenFams = null;"
            "const realRender = CoveyReport.renderMotif;"
            "CoveyReport.register('m44', (v, o) => { seenFams = o.heroFamilies; return '<svg/>'; }, {palettes: orig.palettes, heroFamilies: orig.heroFamilies, requires: orig.requires, series: orig.series});"
            "realRender(noWowCopy, {});"
            "noWowFams = seenFams;"
            "realRender(withWowCopy, {});"
            "withWowFams = seenFams;"
            "console.log(JSON.stringify({m10, m10Since, m10Hrs, noWowFams, withWowFams}));"
        )
        got = node(script)
        for svg in got["m10"]:
            self.assertIn("前 30 天 1,014.4 小时 → 本期 3,072.3 小时", svg)
            self.assertNotIn("…", svg)
        self.assertIn(">较前 30 天工时<", got["m10Since"])
        self.assertNotIn("较前 30 天工时 · 自 12.01 起", got["m10Since"])
        self.assertIn("前 30 天 1,014.4 小时 → 本期 3,072.3 小时 · 自 12.01 起", got["m10Since"])
        self.assertNotIn("…", got["m10Since"])
        self.assertIn('y="146"', got["m10Hrs"])
        self.assertIn("折合 384 个工作日", got["m10Hrs"])
        self.assertEqual(got["noWowFams"], ["scale"])
        self.assertEqual(got["withWowFams"], ["change", "scale"])


SHOT_PYTHON = browser_env.playwright_python() or (browser_env.playwright_python(home=Path(INHERITED_DATA_HOME))
                                                   if INHERITED_DATA_HOME else None)
BROWSERS = browser_env.browsers_dir().is_dir()


@unittest.skipUnless(SHOT_PYTHON and BROWSERS and Path("/etc/fonts/fonts.conf").exists(), "no Playwright with its browser here")
class BrowserCanvasTest(Base):
    """Real Chromium: all 44 motifs × 90 palettes pass the 150×205 export blank check and m30 long names never collide."""

    def test_all_90_palettes_pass_150x205_canvas_check_and_m30_long_names_clear(self):
        self.busy_week()
        daily_raw = self.view("daily")
        weekly_raw = self.view("weekly_7d")
        daily = TemplateTest._rich_overlay(self, daily_raw)
        weekly = TemplateTest._rich_overlay(self, weekly_raw)
        templates_src = "\n".join(path.read_text(encoding="utf-8") for path in usage_report.templates())
        probe_py = """
import json, sys
from playwright.sync_api import sync_playwright

payload = json.load(sys.stdin)
html = "<!doctype html><meta charset=utf-8><body><script>" + payload["templates"].replace("</", "<\\\\/") + "</script></body>"
js = r'''async ([daily, weekly]) => {
  const W = 1200, H = 1640, PW = 150, PH = 205;
  const exportCanvas = document.createElement('canvas');
  exportCanvas.width = W; exportCanvas.height = H;
  const eCtx = exportCanvas.getContext('2d');
  const probeCanvas = document.createElement('canvas');
  probeCanvas.width = PW; probeCanvas.height = PH;
  const pCtx = probeCanvas.getContext('2d', {willReadFrequently: true});
  const checkPixels = (data) => {
    const counts = new Uint32Array(32768);
    let opaque = 0, top = 0;
    const total = PW * PH;
    for (let i = 0; i < total; i += 1) {
      const o = i * 4;
      if (data[o + 3] < 200) continue;
      opaque += 1;
      const k = ((data[o] >> 3) << 10) | ((data[o + 1] >> 3) << 5) | (data[o + 2] >> 3);
      const n = counts[k] + 1; counts[k] = n;
      if (n > top) top = n;
    }
    return opaque / total > 0.9 && (opaque - top) / opaque >= 0.005;
  };
  const rasterOk = (svg) => new Promise((resolve) => {
    const url = URL.createObjectURL(new Blob([svg], {type: 'image/svg+xml;charset=utf-8'}));
    const img = new Image();
    img.onload = () => {
      eCtx.clearRect(0, 0, W, H); eCtx.drawImage(img, 0, 0, W, H);
      pCtx.clearRect(0, 0, PW, PH); pCtx.drawImage(exportCanvas, 0, 0, PW, PH);
      URL.revokeObjectURL(url);
      resolve(checkPixels(pCtx.getImageData(0, 0, PW, PH).data));
    };
    img.onerror = () => { URL.revokeObjectURL(url); resolve(false); };
    img.src = url;
  });
  const failed = [];
  let checked = 0;
  for (const id of CoveyReport.registered()) {
    const n = CoveyReport.info(id).palettes.length;
    for (let v = 0; v < n; v += 1) {
      const base = (id === 'm34' || id === 'm37' || id === 'm42') ? weekly : (v % 2 === 0 ? daily : weekly);
      const svg = CoveyReport.renderMotif(Object.assign({}, base, {draw: Object.assign({}, base.draw, {motif: id, variant: v})}), {});
      if (!svg.includes(`data-motif="${id}"`)) failed.push(`${id}_v${v}:redirected`);
      checked += 1;
      if (!(await rasterOk(svg))) failed.push(`${id}_v${v}`);
    }
  }
  // Also verify blank/single-color canvas is rejected
  pCtx.fillStyle = '#FFFFFF'; pCtx.fillRect(0, 0, PW, PH);
  const blankRejected = !checkPixels(pCtx.getImageData(0, 0, PW, PH).data);
  // Check m30 & m13 long/uppercase names ink bounding boxes
  const m30Hits = [];
  const m13Hits = [];
  const host = document.createElement('div');
  document.body.appendChild(host);
  const overlap = (a, b) => Math.min(a.right, b.right) > Math.max(a.left, b.left) && Math.min(a.bottom, b.bottom) > Math.max(a.top, b.top);
  const longNames = ['张三', '司马相如文', 'Zhang Xinyu', 'Christopher', '王小明 Wang', 'MOMO WU', 'WANG WEIWEI', 'MAXIMILIAN WANG'];
  for (const nm of longNames) {
    for (let v = 0; v < 3; v += 1) {
      const svg = CoveyReport.renderMotif(Object.assign({}, daily, {
        owner: Object.assign({}, daily.owner, {name: nm}),
        draw: Object.assign({}, daily.draw, {motif: 'm30', variant: v}),
      }), {});
      host.innerHTML = svg;
      const texts = [...host.querySelectorAll('svg text')];
      const titleEl = texts.find(t => (t.textContent || '').includes('COVEY 翻牌时刻表'));
      const nameEl = texts.find(t => (t.textContent || '') === nm || (t.textContent || '').startsWith(nm.slice(0, 4)));
      if (titleEl && nameEl) {
        const a = titleEl.getBoundingClientRect(), b = nameEl.getBoundingClientRect();
        if (overlap(a, b)) m30Hits.push({nm, v, gap: Math.round(b.left - a.right)});
      }
    }
    for (let v = 0; v < 2; v += 1) {
      const svg = CoveyReport.renderMotif(Object.assign({}, daily, {
        owner: Object.assign({}, daily.owner, {name: nm}),
        draw: Object.assign({}, daily.draw, {motif: 'm13', variant: v}),
      }), {});
      host.innerHTML = svg;
      const texts = [...host.querySelectorAll('svg text')];
      const nameEl = texts.find(t => (t.textContent || '') === nm || (t.textContent || '').startsWith(nm.slice(0, 4)));
      if (nameEl) {
        const nb = nameEl.getBoundingClientRect();
        for (const other of texts) {
          if (other === nameEl || other.getAttribute('y') !== nameEl.getAttribute('y')) continue;
          const ob = other.getBoundingClientRect();
          if (overlap(nb, ob)) m13Hits.push({nm, v, other: other.textContent, gap: Math.round(ob.left - nb.right)});
        }
      }
    }
  }
  return {checked, failed, blankRejected, m30Hits, m13Hits};
}'''
with sync_playwright() as p:
    b = p.chromium.launch()
    ctx = b.new_context(viewport={"width": 800, "height": 900})
    page = ctx.new_page()
    page.set_content(html, wait_until="load")
    res = page.evaluate(js, [payload["daily"], payload["weekly"]])
    b.close()
print(json.dumps(res, ensure_ascii=False))
"""
        env = {**os.environ, "FONTCONFIG_FILE": "/etc/fonts/fonts.conf"}
        done = subprocess.run(
            [str(SHOT_PYTHON), "-I", "-c", probe_py],
            input=json.dumps({"templates": templates_src, "daily": daily, "weekly": weekly}, ensure_ascii=False),
            capture_output=True, text=True, timeout=120, check=False, env=env,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        got = json.loads(done.stdout)
        self.assertEqual(got["checked"], 90)
        self.assertEqual(got["failed"], [], got["failed"])
        self.assertTrue(got["blankRejected"])
        self.assertEqual(got["m30Hits"], [], got["m30Hits"])
        self.assertEqual(got["m13Hits"], [], got["m13Hits"])


if __name__ == "__main__":
    unittest.main()
