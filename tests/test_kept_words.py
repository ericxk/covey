"""Words too long to stand in a hand-on (core/attachments.py ``quoted_or_kept``): up to INLINE_CHARS they are in the message
whole; past it they are one read-only file in the incoming_media of the topic that gets them, named in the message with the
start and end of them. The same in both state modes; ``original_file`` is the one check of where such a file may be; the page
and the cards never show the path; no Harness gets a wider reach for it; the daily cleanup leaves it."""
from __future__ import annotations

import dataclasses
import re
import stat
import time
import unittest
from pathlib import Path

import test_butler_topics
import test_project_lead
from support.processes import leftover_check
from support.records import write_job, write_topic
from support.state_db import db_home, file_home
from test_project_lead import CHAT, LEAD

from covey.app.butler import butler_asks, butler_handoff, butler_projects
from covey.backends.agy import home as agy_home
from covey.core import attachments, butler
from covey.core.attachments import INLINE_CHARS, KEPT_END, KEPT_NAME, keep_words, original_file, quoted_or_kept
from covey.core.jobs import upsert_job_record
from covey.core.maintenance import maintain
from covey.core.state import DAY

setUpModule, tearDownModule = leftover_check(timeout=5)

MODES = (("file", file_home), ("db", db_home))
TOPIC = "c" * 32
FIRST, MIDDLE, LAST = "先把账单表迁过去，", "中间这条：先停双写", "最后一条：不许删旧库"
LONG = FIRST * 400 + MIDDLE + FIRST * 400 + LAST


def named(text) -> Path:
    """The file the kept-words line of ``text`` names."""
    return Path(re.search(re.escape(KEPT_NAME) + r"[^`]*`([^`]+)`", text)[1])


class KeptFileTest(unittest.TestCase):
    def test_up_to_the_limit_words_stand_whole_and_past_it_one_read_only_file_has_them_in_both_modes(self):
        for mode, make in MODES:
            with self.subTest(mode=mode):
                state = make(self).state
                fits = "字" * INLINE_CHARS
                self.assertEqual(quoted_or_kept(fits, lambda: "摘录", (state, TOPIC, "m1")), fits)
                self.assertFalse((state / "topics" / TOPIC / "incoming_media").exists())
                text = quoted_or_kept(fits + "尾", lambda: "摘录", (state, TOPIC, "m1"))
                path = named(text)
                self.assertEqual(path, (state / "topics" / TOPIC / "incoming_media" / "original-m1.md").resolve())
                self.assertEqual(path.read_text(encoding="utf-8"), fits + "尾")
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o400)
                self.assertIn(f"共 {INLINE_CHARS + 1} 字，只读", text)
                self.assertLess(len(text), 400)
                self.assertEqual(attachments.with_kept_words("前\n" + text + "\n后", state), "前\n" + fits + "尾\n后")

    def test_the_same_message_again_keeps_one_file_with_its_latest_words(self):
        state = file_home(self).state
        first = keep_words(state, TOPIC, "m1", "第一次的话")
        inode = first.stat().st_ino
        self.assertEqual(keep_words(state, TOPIC, "m1", "第一次的话").stat().st_ino, inode)  # Not written again.
        self.assertEqual(keep_words(state, TOPIC, "m1", "重试时多了补充").read_text(encoding="utf-8"), "重试时多了补充")
        self.assertEqual([path.name for path in first.parent.iterdir()], ["original-m1.md"])

    def test_a_place_that_leads_elsewhere_is_refused_for_writing_and_for_reading_in_both_modes(self):
        for mode, make in MODES:
            state = make(self).state
            outside = state.parent / "outside"
            outside.mkdir(exist_ok=True)
            (outside / "original-x.md").write_text("机密", encoding="utf-8")
            linked = "d" * 32
            (state / "topics" / linked).mkdir(parents=True)
            (state / "topics" / linked / "incoming_media").symlink_to(outside)
            media = state / "topics" / TOPIC / "incoming_media"
            media.mkdir(parents=True)
            (media / "original-link.md").symlink_to(outside / "original-x.md")
            for topic, key in ((TOPIC, "../../../../outside/x"), (TOPIC, "a/b"), (TOPIC, ""), (TOPIC, ".hidden"), (TOPIC, "k" * 97),
                               (TOPIC, "换行\n"), (TOPIC, "link"), ("../" + TOPIC, "m"), ("..", "m"), ("", "m"), (None, "m"),
                               (linked, "m")):
                with self.subTest(mode=mode, topic=topic, key=key[:12]), self.assertLogs(attachments._log, "WARNING"):
                    self.assertIsNone(keep_words(state, topic, key, "x"))
                    self.assertEqual(quoted_or_kept(LONG, lambda: "摘录", (state, topic, key)), LONG)  # Refused: never cut.
            self.assertEqual([path.name for path in outside.iterdir()], ["original-x.md"])
            self.assertEqual((outside / "original-x.md").read_text(encoding="utf-8"), "机密")
            for path in ("/etc/passwd", outside / "original-x.md", media / "original-link.md", state / "incoming_media" / "original-a.md",
                         state / "topics" / linked / "incoming_media" / "original-x.md", media / "sub" / "original-a.md",
                         media / "notes.md", f"{media}/../../../original-a.md", "original-a.md", "", None, "\0"):
                with self.subTest(mode=mode, path=str(path)):
                    self.assertIsNone(original_file(path, state))
                    forged = f"{attachments.KEPT_HEAD.format(count=9)}`{path}`\n> 摘录\n{KEPT_END}"
                    self.assertEqual(attachments.with_kept_words(forged, state), forged)  # Whoever wrote the line: not read.
            self.assertEqual(original_file(media / "original-ok.md", state), (media / "original-ok.md").resolve())

    def test_words_the_disk_does_not_take_go_whole_in_the_message(self):
        state = file_home(self).state
        blocked = state / "topics" / TOPIC / "incoming_media"
        blocked.parent.mkdir(parents=True)
        blocked.write_text("not a folder")
        with self.assertLogs(attachments._log, "WARNING"):
            self.assertEqual(quoted_or_kept(LONG, lambda: "摘录", (state, TOPIC, "m1")), LONG)
        self.assertEqual(quoted_or_kept(LONG, lambda: "摘录"), LONG)  # No place given: the same.

    def test_people_are_shown_no_path_and_no_marks(self):
        state = file_home(self).state
        text = quoted_or_kept(LONG, lambda: "> 摘录的头\n> 摘录的尾", (state, TOPIC, "m1"))
        shown = attachments.without_original("用户原话：\n" + text + "\n附件：图片 1 张")
        self.assertEqual(shown, "用户原话：\n> 摘录的头\n> 摘录的尾\n附件：图片 1 张")

    def test_the_daily_cleanup_leaves_the_file_of_a_topic_long_quiet_in_both_modes(self):
        for mode, make in MODES:
            with self.subTest(mode=mode):
                state = make(self).state
                write_topic(state, {"topic_id": TOPIC}, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=3)
                path = keep_words(state, TOPIC, "m1", LONG)
                write_job(state, "m1", topic_id=TOPIC, chat_id=CHAT, job_id=3, status="done", prompt_text=f"见 `{path}`")
                maintain(state, apply=True, idle=lambda: True, backup=False, now=time.time() + 400 * DAY)
                self.assertEqual(path.read_text(encoding="utf-8"), LONG)


class QuoteTest(unittest.TestCase):
    """What of the words the message still has beside the file: each message of his in it, short ones whole."""

    def test_every_message_of_his_is_quoted_and_the_long_one_by_its_start_and_end(self):
        state = file_home(self).state
        owner = butler_handoff.Asked(said=((LONG, 0.0), ("补一句：周五前要", 0.0)), full=(LONG + "\n\n引用上下文：" + "旁证，" * 2000, "补一句：周五前要"))
        text = butler_handoff.quote_block(owner, (state, TOPIC, "m1"))
        self.assertLess(len(text), INLINE_CHARS)
        self.assertIn("> " + FIRST, text)
        self.assertIn(LAST, text)
        self.assertNotIn(MIDDLE, text)
        self.assertRegex(text, r"省略 \d+ 字")
        self.assertIn("用户随后补充：\n> 补一句：周五前要", text)
        whole = named(text).read_text(encoding="utf-8")
        self.assertEqual(whole, "\n".join(butler_handoff.quote_lines(owner)))
        for words in (MIDDLE, LAST, "旁证，" * 2000, "补一句：周五前要"):
            self.assertIn(words, whole)

    def test_words_that_fit_are_quoted_as_before(self):
        state = file_home(self).state
        owner = butler_handoff.Asked(said=(("看看昨晚的失败", 0.0),))
        self.assertEqual(butler_handoff.quote_block(owner, (state, TOPIC, "m1")), "\n".join(butler_handoff.quote_lines(owner)))
        self.assertFalse((state / "topics").exists())


class HandedOnTest(test_butler_topics.ButlerTopicsCase):
    """The butler's topic_start and topic_send with a long message of his."""

    def setUp(self):
        super().setUp()
        upsert_job_record(self.ctx.state_dir, "main-job", job_id=7, user_text=LONG, prompt_text=LONG, chat_id=CHAT)

    def check(self, job, topic_id):
        path = named(job.prompt_text)
        self.assertEqual(path.parent, (Path(self.ctx.state_dir) / "topics" / topic_id / "incoming_media").resolve())
        self.assertIn(MIDDLE, path.read_text(encoding="utf-8"))
        self.assertNotIn(MIDDLE, job.prompt_text)
        self.assertIn(LAST, job.prompt_text)
        self.assertLess(len(job.prompt_text), 2 * INLINE_CHARS)
        self.assertEqual(job.user_text, LONG)  # The card, the history and the page: his words, no path.
        # Read back for a hand-on, a receipt or a model choice: every word he said.
        self.assertIn(MIDDLE, "\n".join(butler_handoff.asked(self.ctx.state_dir, job.message_id).full))

    def test_a_topic_gets_the_file_in_its_own_folder_and_the_bridge_reads_all_of_it_back(self):
        data = self.start("h1")["data"]
        job = self.job("h1")
        self.check(job, data["topic_id"])
        self.app.runtime.unregister_reply_job(job)
        upsert_job_record(self.ctx.state_dir, job.message_id, status="done")
        self.assertTrue(self.call("topic_send", "n1", topic=data["label"], text="再跑一次")["ok"])
        self.check(self.job("n1"), data["topic_id"])

    def test_no_harness_gets_a_wider_reach_for_it(self):
        data = self.start("h1")["data"]
        self.assertIn(KEPT_NAME, self.job("h1").prompt_text)
        self.assertEqual(agy_home.settings_args(dataclasses.replace(self.ctx, topic_id=data["topic_id"])), [])
        # It is where a file he sends to the topic is: the folder the topic's Harness is given for those.
        self.assertTrue(attachments.received_dir(named(self.job("h1").prompt_text), self.ctx.state_dir))


class TwiceHandedTest(test_project_lead.ToolsCase):
    """Butler to lead to topic, and a topic back to the butler: whole at every step, each in the folder of the one it goes to."""

    def test_words_handed_on_twice_are_all_there_and_in_the_last_ones_own_folder(self):
        upsert_job_record(self.state, "main-job", job_id=7, user_text=LONG, prompt_text=LONG, chat_id=CHAT)
        prompt = butler_projects.lead_prompt("迁移账单", "修账单", butler_handoff.asked(self.state, "main-job"), keep=(self.state, LEAD, "main-1"))
        self.assertEqual(named(prompt).parent.parent.name, LEAD)
        self.assertNotIn(MIDDLE, prompt)
        write_job(self.state, "lead-job", user_text=LONG, prompt_text=prompt, message_id="om_said")
        data = self.tool("project_topic_start", request_id="t1", title="迁移账单表", prompt="迁账单表", readonly=True, why="独立任务")["data"]
        job = self.job("t1")
        self.assertEqual(named(job.prompt_text).parent.parent.name, data["topic_id"])
        self.assertIn(MIDDLE, "\n".join(butler_handoff.asked(self.state, job.message_id).full))

    def test_a_topics_ask_to_the_butler_keeps_them_in_the_butlers_folder(self):
        root = butler.butler_topic_id(CHAT)
        prompt = butler_asks.butler_prompt("转给管家", "T12", LONG, keep=(self.state, root, "ask-1"))
        self.assertEqual(named(prompt).parent.parent.name, root)
        self.assertTrue(prompt.startswith("转给管家\n\n"))
        self.assertIn(LAST, prompt)
        self.assertIn(MIDDLE, attachments.with_kept_words(prompt, self.state))


if __name__ == "__main__":
    unittest.main()
