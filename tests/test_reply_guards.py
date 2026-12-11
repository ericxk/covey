"""The checks on a reply that need no model: local file links taken out wherever it is shown (core/text.py local_links,
cards/elements.py md, app/turns/turn_delivery.py), the next turn told when a reply was long to read on a phone
(core/reply_check.py format_reminder, app/turns/runs.py _context_note), and what a reply names looked at against what is
there (core/fact_check.py)."""
from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from support import make_job
from support.git import commit_all, init_git_repo, run_git
from support.world import UnifiedCase
from covey.cards.elements import md
from covey.core import fact_check
from covey.core.jobs import find_job_record, upsert_job_record
from covey.core.reply_check import READABLE_CHARS, format_reminder
from covey.core.text import local_links
from covey.core.trace import ToolTrace


class LocalLinksTest(unittest.TestCase):
    def test_a_bare_file_address_is_the_files_name_in_code_and_code_or_a_web_address_is_left(self):
        for text, shown in (("报告在 file:///mnt/a/b/REPORT.md 里", "报告在 `REPORT.md` 里"),
                            ("见 <file:///a/b/c.md>。", "见 `c.md`。"),
                            ("FILE:///a/b.txt，看完再说", "`b.txt`，看完再说"),
                            ("[报告](file:///a/REPORT.md) 和 file:///c/d.py", "报告（`REPORT.md`） 和 `d.py`"),
                            ("`file:///x/y.md` 原样", "`file:///x/y.md` 原样"),
                            ("```\nfile:///x/y.md\n```", "```\nfile:///x/y.md\n```"),
                            ("https://example.com/file://y", "https://example.com/file://y")):
            with self.subTest(text=text):
                self.assertEqual(local_links(text), shown)

    def test_every_cards_markdown_element_drops_local_links(self):
        self.assertEqual(md("问题背景见 [笔记](file:///abs/notes.md)")["content"], "问题背景见 笔记（`notes.md`）")
        self.assertEqual(md("普通文字")["content"], "普通文字")


class FormatReminderTest(unittest.TestCase):
    def test_a_long_reply_or_a_wide_table_is_said_once_and_what_is_folded_or_code_is_not_counted(self):
        self.assertEqual(format_reminder("结论一句。"), "")
        long = "结论。\n\n" + "这一段说明写得很长。" * 160
        self.assertIn("正文约 1,6", format_reminder(long))
        self.assertTrue(format_reminder(long).startswith("[Bridge 提醒]"))
        table = "| a | b | c | d | e |\n|---|---|---|---|---|\n| 1 | 2 | 3 | 4 | 5 |\n"
        self.assertIn("5 列的宽表", format_reminder(table))
        folded = "结论。\n\n<details><summary>明细</summary>\n\n" + "明细" * READABLE_CHARS + "\n\n" + table + "</details>"
        self.assertEqual(format_reminder(folded), "")
        self.assertEqual(format_reminder("结论。\n\n```\n" + "x = 1\n" * 2000 + "```"), "")


class NextTurnTest(UnifiedCase):
    """The turn after a long reply is told so in its message, once, for an ordinary topic's resumed turn."""

    def note(self, final_text, status="done"):
        runs = self.app.apps["claude"].runs
        upsert_job_record(self.ctx.state_dir, "om_prev", job_id=1, topic_id=self.ctx.topic_id, chat_id="oc_1",
                          status=status, final_text=final_text, created_at=time.time() - 60)
        job = make_job(job_id=2, chat_id="oc_1", message_id="om_next", topic_id=self.ctx.topic_id,
                       checkpoint_path=str(self.ctx.state_dir / "cp-next.json"))
        records = [find_job_record(self.ctx.state_dir, "om_prev")]
        with mock.patch.object(runs.harness, "topic_records", return_value=records):
            return runs._context_note(self.ctx, job, "sid-1")

    def test_the_turn_after_a_long_reply_is_told_and_after_a_short_or_a_failed_one_it_is_not(self):
        self.assertIn("[Bridge 提醒] 上一条回复正文约", self.note("结论。\n\n" + "很长的说明。" * 300))
        self.assertEqual(self.note("短回复"), "")
        self.assertEqual(self.note("很长的说明。" * 300, status="failed"), "")


class FactCheckTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "pkg" / "core").mkdir(parents=True)
        (self.root / "pkg" / "core" / "real.py").write_text("x = 1\n")
        init_git_repo(self.root)
        commit_all(self.root)
        self.head = run_git(self.root, "rev-parse", "--short=9", "HEAD").strip()

    def test_files_commits_and_tests_the_reply_names_are_looked_at_without_a_model(self):
        reply = (f"改了 core/real.py:3 和 core/gone.py，提交 {self.head} 和 0bad0bad1 已推，全量 120 例通过。"
                 "详情见 https://example.com/a/b.py")
        found = fact_check.check(reply, workdir=str(self.root))
        self.assertEqual(found["files"], {"named": 2, "unfound": ["core/gone.py"]})
        self.assertEqual(found["commits"], {"named": 2, "unknown": ["0bad0bad1"]})
        self.assertEqual(found["tests"], {"claimed": True, "ran": False})
        self.assertTrue(fact_check.doubtful(found))
        self.assertLess(found["ms"], 2000)

    def test_what_the_turn_did_backs_the_reply(self):
        trace = ToolTrace()
        now = time.time()
        trace.accept("tool", {"id": "s1", "name": "bash", "detail": "python3 -B -m pytest tests -q", "status": "completed",
                              "started_at": now})
        trace.accept("tool", {"id": "s2", "name": "edit", "detail": str(self.root / "pkg" / "core" / "moved.py"),
                              "status": "completed", "started_at": now})
        found = fact_check.check("改了 core/moved.py，测试全部通过。", trace=trace, workdir=str(self.root))
        self.assertEqual(found["files"]["unfound"], [])
        self.assertEqual(found["tests"], {"claimed": True, "ran": True})
        self.assertFalse(fact_check.doubtful(found))

    def test_a_reply_naming_nothing_is_not_kept_and_a_devices_files_are_not_looked_for_here(self):
        self.assertEqual(fact_check.check("好的，我想想。"), {})
        found = fact_check.check("改了 core/gone.py", workdir=str(self.root), device=True)
        self.assertEqual(found["files"], {"named": 0, "unfound": []})

    def test_the_finding_goes_on_the_jobs_record(self):
        state = self.root / "state"
        state.mkdir()
        ctx = mock.Mock(state_dir=state, workdir=str(self.root), device="", topic_id="t1")
        job = make_job(job_id=5, message_id="om_fc", topic_id="t1")
        job.tool_trace = ToolTrace()
        upsert_job_record(state, "om_fc", job_id=5, topic_id="t1")
        logs = []
        with mock.patch.object(fact_check, "read_topic", return_value={}):
            fact_check.settle(ctx, job, "改了 core/gone.py", logs.append)
        self.assertEqual(find_job_record(state, "om_fc")[fact_check.FIELD]["files"]["unfound"], ["core/gone.py"])
        self.assertTrue(any(line.startswith("fact check job=#5") for line in logs), logs)
        with mock.patch.object(fact_check, "read_topic", return_value={"proxy": True}):
            fact_check.settle(ctx, make_job(job_id=6, message_id="om_px"), "改了 core/gone.py", logs.append)
        self.assertIsNone(find_job_record(state, "om_px"))


if __name__ == "__main__":
    unittest.main()
