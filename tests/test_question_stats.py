"""scripts/question_stats.py: how much the turns asked the owner, the numbers to compare before and after the asking rules
(core/checkpoint.py ASK_RULE, PLAN_RULE) change."""
from __future__ import annotations

import contextlib
import datetime as dt
import importlib.util
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("question_stats_script", REPO / "scripts" / "question_stats.py")
stats = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(stats)


def at(day, hour=12):
    return dt.datetime.fromisoformat(f"{day}T{hour:02d}:00:00").timestamp()


def question(qid, header, text, *labels):
    return {"id": qid, "header": header, "question": text, "options": [{"label": label} for label in labels]}


class QuestionStatsTest(unittest.TestCase):
    def setUp(self):
        self.state = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.state)
        (self.state / "questions").mkdir()
        (self.state / "jobs").mkdir()
        (self.state / "questions" / ".locks").mkdir()  # Not a record: never read.

    def card(self, name, day, job_id, questions, answers=None, **fields):
        record = {"token": name, "topic_id": "t1", "job_id": job_id, "created_at": at(day), "questions": questions,
                  "answers": {qid: {"answers": given} for qid, given in (answers or {}).items()}, **fields}
        (self.state / "questions" / f"{name}.json").write_text(json.dumps(record, ensure_ascii=False))

    def job(self, job_id, day, topic="t1", **fields):
        record = {"job_id": job_id, "topic_id": topic, "created_at": f"{day}T04:00:00Z", **fields}
        (self.state / "jobs" / f"j{job_id}.json").write_text(json.dumps(record, ensure_ascii=False))

    def run_json(self, *windows):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = stats.main(["--state", str(self.state), *(f"--window={w}" for w in windows), "--json"])
        self.assertEqual(code, 0)
        return json.loads(out.getvalue())

    def test_cards_questions_and_the_recommended_picks_per_window(self):
        for job_id, day in ((1, "2026-11-10"), (2, "2026-11-11"), (3, "2026-11-11"), (4, "2026-11-12"), (5, "2026-11-20")):
            self.job(job_id, day)
        # The topic's first turn asks before it gave its plan; a deploy picked as recommended, a naming left unanswered.
        self.card("a", "2026-11-11", 1, [question("d", "部署", "现在部署到现网吗？", "现在部署（推荐）", "先不"),
                                         question("n", "名字", "新模块叫什么？", "tidy（推荐）", "sorter")],
                  {"d": ["现在部署（推荐）"], "n": ["用户选择不回答此题（不表示同意或授权）"]})
        self.card("b", "2026-11-12", 3, [question("o", "顺序", "先做哪件？", "先 A（推荐）", "先 B")], {"o": ["先 A（推荐）"]},
                  triage={"state": "answered_by_lead"})
        self.card("c", "2026-11-12", 4, [question("x", "清理", "删掉旧目录吗？", "删", "留着")], {"x": ["留着"]})
        self.card("late", "2026-11-20", 5, [question("y", "下一步", "接着做吗？", "做（推荐）")])
        self.card("early", "2026-11-09", 1, [question("z", "发版", "发布吗？", "发（推荐）")], {"z": ["发（推荐）"]})
        found = self.run_json("2026-11-11:2026-11-12", "2026-11-20:2026-11-20")
        first, second = found["windows"]
        self.assertEqual((first["days"], first["turns"], first["cards"], first["cards_per_day"]), (2, 3, 3, 1.5))
        self.assertEqual(first["cards_per_100_turns"], 100.0)
        self.assertEqual((first["questions"], first["offered_recommended"], first["picked_recommended"], first["skipped"]),
                         (4, 3, 2, 1))
        self.assertEqual(first["picked_recommended_pct"], 50.0)
        self.assertEqual((first["non_five_questions"], first["non_five_pct"]), (2, 50.0))
        self.assertEqual((first["answered_option_count"], first["answered_picked_recommended"],
                          first["answered_picked_recommended_pct"]), (2, 2, 100.0))
        self.assertEqual((first["lead_answered_cards"], first["first_turn_cards"]), (1, 1))
        self.assertEqual(first["kinds"]["部署"], {"questions": 1, "picked_recommended": 1, "skipped": 0})
        self.assertEqual(first["kinds"]["删除"], {"questions": 1, "picked_recommended": 0, "skipped": 0})
        self.assertEqual(first["kinds"]["其他"], {"questions": 2, "picked_recommended": 1, "skipped": 1})
        self.assertEqual((second["cards"], second["questions"], second["picked_recommended"], second["turns"]), (1, 1, 0, 1))
        self.assertEqual(found["unread"], {"questions": 0, "jobs": 0})

    def test_the_recommended_mark_is_the_cores_and_not_a_substring(self):
        # G9: the script's copy of core/look.py RECOMMENDED_MARK (it runs where only python3 is), the same pattern and flags.
        from covey.core import look
        self.assertEqual((stats.RECOMMENDED_MARK.pattern, stats.RECOMMENDED_MARK.flags),
                         (look.RECOMMENDED_MARK.pattern, look.RECOMMENDED_MARK.flags))
        card = {"questions": [question("a", "方案", "哪个？", "A (Recommended)", "B"), question("b", "方案", "哪个？", "不推荐 A", "B")],
                "answers": {"a": {"answers": ["A (Recommended)"]}, "b": {"answers": ["推荐我自己写的"]}}}
        self.assertEqual([row[1:3] for row in stats.items(card)], [(True, True), (False, False)])

    def test_what_the_asking_rules_say_is_counted_to_look_at(self):
        # G10: only looked at, never refused.
        marked = {"id": "m", "header": "名字", "question": "叫什么？",
                  "options": [{"label": "tidy（推荐）", "description": "不选的代价：要改三处"}, {"label": "sorter"}]}
        late = {"id": "l", "header": "顺序", "question": "先做哪件？", "options": [{"label": "先 B"}, {"label": "先 A（推荐）"}]}
        deploy = {"id": "d", "header": "部署", "question": "现在部署吗？", "options": [{"label": "部署"}, {"label": "推荐先不"}]}
        seen = stats.observe([{"questions": [marked, late, deploy], "answers": {"m": {"answers": ["tidy（推荐）"]},
                                                                                "l": {"answers": ["先 B"]}}}])
        self.assertEqual((seen["questions"], seen["other"], seen["single"], seen["single_marked"]), (3, 2, 3, 2))
        self.assertEqual((seen["mark_not_first"], seen["mark_no_cost"], seen["sloppy_mark"]), (1, 1, 1))
        self.assertEqual((seen["answered_option"], seen["picked_mark"]), (2, 1))

    def test_decisions_and_the_cards_sent_back_are_counted_apart(self):
        """What a change of core/question_gate.py is judged by: how many questions declare ``decision``, how many of those
        answered with an option took the recommended one, and how many cards went back as small or without a cost."""
        picked = {**question("a", "节奏", "按哪种推进？", "先 A（推荐）", "先 B"), "kind": "decision", "cost": "两处会各自漂移下去"}
        other = {**question("b", "节奏", "先做哪件？", "先 A（推荐）", "先 B"), "kind": "decision"}
        plain = {**question("c", "节奏", "怎么做？", "甲（推荐）", "乙"), "kind": "other"}
        self.card("a", "2026-11-11", 1, [picked, other, plain], {"a": ["先 A（推荐）"], "b": ["先 B"], "c": ["甲（推荐）"]})
        self.job(1, "2026-11-11", question_bounce={"reasons": ["small", "cost"], "how": "replaced"})
        self.job(2, "2026-11-11", question_bounce={"reasons": ["cost"], "how": "refused"})
        self.job(3, "2026-11-20", question_bounce={"reasons": ["small"], "how": "refused"})  # Outside the window.
        self.job(4, "2026-11-11", question_bounce={"reasons": ["small", "cost"], "how": "skipped"})  # Never went back.
        self.job(5, "2026-11-11", question_bounce={"reasons": ["small"]})  # No end on record.
        row = self.run_json("2026-11-11:2026-11-11")["windows"][0]
        seen = row["observed"]
        self.assertEqual((seen["decision"], seen["decision_answered"], seen["decision_picked"], seen["mark_no_cost"]), (2, 2, 1, 2))
        self.assertEqual(row["card_bounces"], {"small": 1, "cost": 2})
        self.assertIn("标成 decision 的题 2/3（66.7%），其中用选项作答时选了推荐 1/2（50.0%）；问题卡退回：小事 1 次，没写代价 2 次",
                      stats.show(row))

    def test_a_day_without_turns_or_cards_says_so_and_the_text_reads(self):
        found = self.run_json("2026-11-11:2026-11-11")["windows"][0]
        self.assertEqual((found["cards"], found["turns"], found["cards_per_100_turns"], found["picked_recommended_pct"]),
                         (0, 0, None, None))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            stats.main(["--state", str(self.state), "--window", "2026-11-11:2026-11-11", "--daily"])
        self.assertIn("2026-11-11 ~ 2026-11-11（1 天）", out.getvalue())
        self.assertIn("问题卡 0：0.0 张/天，每百轮 — 张", out.getvalue())

    def test_a_record_changed_before_the_windows_is_not_opened(self):
        self.card("old", "2026-11-01", 1, [question("z", "发版", "发布吗？", "发（推荐）")])
        path = self.state / "questions" / "old.json"
        os.utime(path, (at("2026-11-01"), at("2026-11-01")))
        path.chmod(0)  # Opening it would fail: it is skipped by its time alone.
        self.addCleanup(path.chmod, 0o600)
        records, unread = stats.read_records(str(self.state / "questions"), at("2026-11-10", 0), 5)
        self.assertEqual((records, unread), ([], 0))

    def test_a_window_is_two_dates_in_order(self):
        self.assertEqual(stats.window("2026-11-11:2026-11-25"), ("2026-11-11", "2026-11-25"))
        for bad in ("2026-11-25:2026-11-11", "11-11:11-25", "2026-11-11"):
            with self.assertRaises(ValueError, msg=bad):
                stats.window(bad)

    def test_plain_ask_bounce_stats_and_core_alignment(self):
        from covey.app.turns import question_bounce
        from covey.core import question_gate

        self.assertEqual(stats.BOUNCE_FIELD, question_gate.FIELD)
        self.assertEqual(stats.PLAIN_ASK_REASON, question_gate.PLAIN_ASK)
        self.assertEqual(stats.BOUNCE_REPLACED, question_bounce.REPLACED)
        self.assertEqual(stats.BOUNCE_KEPT, question_bounce.KEPT)
        self.assertEqual(stats.BOUNCE_FAILED, question_bounce.FAILED)
        self.assertEqual(stats.BOUNCE_SKIPPED, question_bounce.SKIPPED)
        self.assertEqual(stats.PLAIN_ROLES, ("topic", "lead", "butler", "unknown"))

        # Window 2026-11-11:2026-11-12:
        # - 11, 12: replaced + card_added=True (11 also has a registered card on disk)
        # - 13: replaced + card_added=False (butler direct reply)
        # - 14: kept + card_added=False (safe fallback to first reply)
        # - 15: cost bounce (not plain_ask, ignored)
        # - 16: outside window (ignored)
        # - 17: replaced without card_added, card registered across midnight on 2026-11-13 (cross-day fallback)
        # - 18: how=None mid-flight pre-record (detected only, NOT counted in bounces)
        # - 19: how="skipped" (detected + skipped only, NOT counted in bounces)
        # - 20: how="failed" with card_added=True and card on disk (counted in bounces & failed, NOT card_added)
        # - 21: replaced with missing role (bucketed under "unknown")
        # - 22: replaced with unknown role "other" (bucketed under "unknown")
        self.job(11, "2026-11-11", question_bounce={"reasons": ["plain_ask"], "how": "replaced", "role": "topic", "card_added": True})
        self.card("c11", "2026-11-11", 11, [question("q11", "方案", "选哪套？", "方案 A（推荐）", "方案 B")])
        self.job(12, "2026-11-11", question_bounce={"reasons": ["plain_ask"], "how": "replaced", "role": "lead", "card_added": True})
        self.job(13, "2026-11-12", question_bounce={"reasons": ["plain_ask"], "how": "replaced", "role": "butler", "card_added": False})
        self.job(14, "2026-11-12", question_bounce={"reasons": ["plain_ask"], "how": "kept", "role": "topic", "card_added": False})
        self.job(15, "2026-11-12", question_bounce={"reasons": ["cost"], "how": "replaced"})
        self.job(16, "2026-11-15", question_bounce={"reasons": ["plain_ask"], "how": "replaced", "role": "topic", "card_added": True})
        self.job(17, "2026-11-12", question_bounce={"reasons": ["plain_ask"], "how": "replaced", "role": "lead"})
        self.card("c17", "2026-11-13", 17, [question("q17", "方案", "选哪套？", "方案 A（推荐）", "方案 B")])
        self.job(18, "2026-11-12", question_bounce={"reasons": ["plain_ask"], "how": None, "role": "topic"})
        self.job(19, "2026-11-12", question_bounce={"reasons": ["plain_ask"], "how": "skipped", "role": "lead"})
        self.job(20, "2026-11-12", question_bounce={"reasons": ["plain_ask"], "how": "failed", "role": "topic", "card_added": True})
        self.card("c20", "2026-11-12", 20, [question("q20", "方案", "选哪套？", "方案 A（推荐）", "方案 B")])
        self.job(21, "2026-11-12", question_bounce={"reasons": ["plain_ask"], "how": "replaced", "card_added": True})
        self.job(22, "2026-11-12", question_bounce={"reasons": ["plain_ask"], "how": "replaced", "role": "other", "card_added": False})
        # Same job_id=23 across different topics must not cross-match registered cards; missing topic_id falls back to job_id.
        self.job(23, "2026-11-12", topic="topic-a", question_bounce={"reasons": ["plain_ask"], "how": "replaced", "role": "topic"})
        self.card("c23-other", "2026-11-12", 23, [question("q23", "方案", "选哪套？", "方案 A（推荐）", "方案 B")], topic_id="topic-b")
        self.job(24, "2026-11-12", topic="", question_bounce={"reasons": ["plain_ask"], "how": "replaced", "role": "lead"})
        self.card("c24-legacy", "2026-11-13", 24, [question("q24", "方案", "选哪套？", "方案 A（推荐）", "方案 B")], topic_id="topic-legacy")

        row = self.run_json("2026-11-11:2026-11-12")["windows"][0]
        self.assertEqual(row["plain_ask_detected"], 12)
        self.assertEqual(row["plain_ask_bounces"], 10)
        self.assertEqual(row["plain_ask_skipped"], 1)
        self.assertEqual(row["plain_ask_failed"], 1)
        self.assertEqual(row["plain_ask_kept"], 1)
        self.assertEqual(row["plain_ask_card_added"], 5)
        self.assertEqual(row["plain_ask_card_added_pct"], 50.0)
        self.assertEqual(row["plain_ask_card_registered"], 3)
        by_role = row["plain_ask_by_role"]
        self.assertEqual(by_role["topic"], {"bounces": 4, "card_added": 1})
        self.assertEqual(by_role["lead"], {"bounces": 3, "card_added": 3})
        self.assertEqual(by_role["butler"], {"bounces": 1, "card_added": 0})
        self.assertEqual(by_role["unknown"], {"bounces": 2, "card_added": 1})
        self.assertEqual(sum(each["bounces"] for each in by_role.values()), row["plain_ask_bounces"])
        self.assertEqual(sum(each["card_added"] for each in by_role.values()), row["plain_ask_card_added"])

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            stats.main(["--state", str(self.state), "--window", "2026-11-11:2026-11-12"])
        text = out.getvalue()
        self.assertIn("悬空纯文本判定 12 次，实际退回续跑 10 次", text)
        self.assertIn("续跑后检测到问题 5 次（50.0%，已登记问题卡 3 次", text)
        self.assertIn("跳过 1，失败 1，安全放行原回复 1", text)
        self.assertIn("话题 4/1，负责人 3/3，管家 1/0，未知 2/1", text)


if __name__ == "__main__":
    unittest.main()
