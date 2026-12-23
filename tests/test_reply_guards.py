"""The checks on a reply that need no model: local file links taken out wherever it is shown (core/text.py local_links,
cards/elements.py md, app/turns/turn_delivery.py), the next turn told when a reply was long to read on a phone
(core/reply_check.py format_reminder, app/turns/runs.py _context_note), and what a reply names looked at against what is
there (core/fact_check.py)."""
from __future__ import annotations

import contextlib
import os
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
from covey.core.reply_check import (READABLE_CHARS, SHAPE_RULE, ReplyShape, format_reminder, reply_shape, shape_record,
                                     shown_shape)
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


def reminder(text):
    return format_reminder(reply_shape(text))


class FormatReminderTest(unittest.TestCase):
    def test_a_long_reply_or_a_wide_table_is_said_once_and_what_is_folded_or_code_is_not_counted(self):
        self.assertEqual(reminder("结论一句。"), "")
        long = "结论。\n\n" + "这一段说明写得很长。" * 160
        self.assertIn("正文约 1,6", reminder(long))
        self.assertTrue(reminder(long).startswith("[Bridge 提醒]"))
        table = "| a | b | c | d | e |\n|---|---|---|---|---|\n| 1 | 2 | 3 | 4 | 5 |\n"
        self.assertIn("有一张 5 列的表", reminder(table))
        folded = "结论。\n\n<details><summary>明细</summary>\n\n" + "明细" * READABLE_CHARS + "\n\n" + table + "</details>"
        self.assertEqual(reminder(folded), "")
        self.assertEqual(reminder("结论。\n\n```\n" + "x = 1\n" * 2000 + "```"), "")

    def test_a_long_reply_and_a_wide_table_each_say_what_they_are_in_plain_words(self):
        long, wide = reminder("这一段说明写得很长。" * 160), reminder("| a | b | c | d | e | f |\n|---|---|---|---|---|---|\n| 1 | 2 | 3 | 4 | 5 | 6 |\n")
        self.assertIn("超过 1,500 字", long)
        self.assertIn("正文只留结论和依据", long)
        self.assertNotIn("表", long)
        self.assertIn("有一张 6 列的表", wide)
        self.assertIn("表最多 4 列", wide)
        self.assertNotIn("字（", wide)
        both = format_reminder(ReplyShape(1600, 6))
        self.assertIn("超过 1,500 字，还有一张 6 列的表", both)
        for said in (long, wide, both):
            self.assertNotIn("读着累", said)
            self.assertNotIn("手机上读", said)

    def test_the_shape_is_the_one_shown_kept_at_delivery_else_the_polished_reply_else_the_final_text(self):
        raw = "这一段说明写得很长。" * 160
        self.assertEqual(shown_shape({"final_text": raw}), reply_shape(raw))
        record = {"final_text": raw, "polished_reply": True, "polished_final_text": "结论一句。"}
        self.assertEqual(shown_shape(record), reply_shape("结论一句。"))
        self.assertEqual(shown_shape({**record, "polished_reply": False}), reply_shape(raw))  # Not this turn's.
        kept = {**record, "shown_shape": shape_record(raw)}
        self.assertEqual(shown_shape(kept), reply_shape(raw))
        older = {**record, "shown_shape": {"chars": 9999, "cols": 9, "rule": SHAPE_RULE + 1}}
        self.assertEqual(shown_shape(older), reply_shape("结论一句。"))  # Another rule's figures: measured again.


class NextTurnTest(UnifiedCase):
    """The turn after a long reply is told so in its message, once, for an ordinary topic's resumed turn."""

    def note(self, final_text, status="done", **fields):
        runs = self.app.apps["claude"].runs
        upsert_job_record(self.ctx.state_dir, "om_prev", job_id=1, topic_id=self.ctx.topic_id, chat_id="oc_1",
                          status=status, final_text=final_text, created_at=time.time() - 60, **fields)
        job = make_job(job_id=2, chat_id="oc_1", message_id="om_next", topic_id=self.ctx.topic_id,
                       checkpoint_path=str(self.ctx.state_dir / "cp-next.json"))
        records = [find_job_record(self.ctx.state_dir, "om_prev")]
        with mock.patch.object(runs.harness, "earlier_turns", return_value=iter(records)):
            return runs._context_note(self.ctx, job, "sid-1")

    def test_the_turn_after_a_long_reply_is_told_and_after_a_short_or_a_failed_one_it_is_not(self):
        self.assertIn("[Bridge 提醒] 上一条回复正文约", self.note("结论。\n\n" + "很长的说明。" * 300))
        self.assertEqual(self.note("短回复"), "")
        self.assertEqual(self.note("很长的说明。" * 300, status="failed"), "")

    def test_the_turn_after_a_long_draft_whose_polished_reply_went_out_short_is_not_told(self):
        raw = "很长的说明。" * 300
        self.assertEqual(self.note(raw, polished_reply=True, polished_final_text="结论一句。"), "")
        self.assertEqual(self.note(raw, shown_shape=shape_record("结论一句。")), "")
        self.assertIn("正文约", self.note("短回复", shown_shape=shape_record(raw)))


# Deterministic git environment so test commits always produce the same mixed-hex short SHA
# (never randomly all-digits or all-letters, which fact_check.COMMIT intentionally ignores).
FIXED_GIT_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_DATE": "2026-01-01T00:00:00+0000",
    "GIT_COMMITTER_DATE": "2026-01-01T00:00:00+0000",
}


class FactCheckTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "pkg" / "core").mkdir(parents=True)
        (self.root / "pkg" / "core" / "real.py").write_text("x = 1\n")
        with mock.patch.dict(os.environ, FIXED_GIT_ENV):
            init_git_repo(self.root)
            commit_all(self.root)
            self.head = run_git(self.root, "rev-parse", "--short=9", "HEAD").strip()
        self.assertIsNotNone(fact_check.COMMIT.fullmatch(self.head[:7]), self.head)

    @contextlib.contextmanager
    def _generous_settle(self):
        real_check = fact_check.check
        with mock.patch.object(fact_check, "HOLD", 10.0), \
                mock.patch.object(fact_check, "check",
                                  side_effect=lambda *a, **k: real_check(*a, budget=k.pop("budget", 10), **k)):
            yield

    def test_files_commits_and_tests_the_reply_names_are_looked_at_without_a_model(self):
        reply = (f"改了 core/real.py:3 和 core/gone.py，提交 {self.head} 和 0bad0bad1 已推，全量 120 例通过。"
                 "详情见 https://example.com/a/b.py")
        found = fact_check.check(reply, workdir=str(self.root), budget=10)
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
        found = fact_check.check("改了 core/moved.py，测试全部通过。", trace=trace, workdir=str(self.root), budget=10)
        self.assertEqual(found["files"]["unfound"], [])
        self.assertEqual(found["tests"], {"claimed": True, "ran": True})
        self.assertFalse(fact_check.doubtful(found))

    def test_the_note_says_what_was_not_found_in_a_line_and_nothing_for_a_reply_it_backs(self):
        found = fact_check.check("改了 core/real.py、core/a.py、core/b.py、core/c.py，提交 0bad0bad1，全量 120 例通过。",
                                 workdir=str(self.root), budget=10)
        self.assertEqual(fact_check.note(found),
                         "（实查提醒：提到的 `core/a.py`、`core/b.py` 等在本机没找到；提交号 `0bad0bad1` 在相关仓库里查不到；"
                         "说测试通过了，但这一轮没跑过测试命令，请再核对一下。）")
        self.assertEqual(fact_check.note(fact_check.check(f"改了 core/real.py，提交 {self.head}。", workdir=str(self.root), budget=10)), "")
        self.assertEqual(fact_check.note({}), "")

    def step(self, trace, detail, n):
        trace.accept("tool", {"id": f"s{n}", "name": "bash", "detail": detail, "status": "completed", "started_at": time.time()})

    def test_what_real_replies_named_that_was_no_missing_file_is_not_held_against_them(self):
        # Numbers, two names for one file, git's own files, a path relative to a place the reply does not say, one on
        # another machine, and one a command of the turn made: none is a file the reply got wrong.
        trace = ToolTrace()
        self.step(trace, "写图 · python3 - <<'EOF'\nopen('shots/m390.png', 'wb')\nEOF", 1)
        reply = ("耗时 42.6/60.2ms，比值 14/22.7，版本 3.10/3.11；改了 use-catalog.ts/catalogData.ts，删了 pkg/.git/index.lock；"
                 "记录在 r4/record.md，截图 shots/m390.png，远端 /opt/elsewhere/serve.sh")
        found = fact_check.check(reply, trace=trace, workdir=str(self.root), budget=10)
        self.assertEqual(found["files"]["unfound"], [])
        # What is said to be here and is not: a file in a directory that is there, relative or absolute.
        found = fact_check.check(f"改了 core/gone.py 和 {self.root}/pkg/core/gone2.py", workdir=str(self.root), budget=10)
        self.assertEqual(found["files"]["unfound"], ["core/gone.py", f"{self.root}/pkg/core/gone2.py"])

    def test_a_commit_is_unknown_only_when_every_repository_at_hand_was_asked(self):
        found = fact_check.check(f"镜像 sha256 前缀 ba34f3ec9，话题 3842dbe7a，token=80f170edbf03ba99，提交 {self.head}。",
                                 workdir=str(self.root), budget=10)
        self.assertEqual(found["commits"], {"named": 1, "unknown": []})
        found = fact_check.check("提交 0bad0bad1", workdir=str(self.root), budget=0)  # No time to ask git.
        self.assertEqual((found["commits"]["unknown"], found["cut"]), ([], True))
        self.assertEqual(fact_check.check("提交 0bad0bad1", workdir=str(self.root / "pkg"), budget=10)["commits"]["unknown"], [])
        worktree = self.root / "wt"  # Inside the scratch directory, which takes it away.
        run_git(self.root, "worktree", "add", "-q", str(worktree))
        self.assertEqual(fact_check._checkouts([worktree, self.root, self.root / "pkg"]), [worktree])  # Asked once.

    def test_a_claim_of_tests_is_one_of_what_was_done(self):
        for reply in ("若测试通过就合并。", "测试没有通过，先不推。", "已全量下载并通过 SHA-256 校验。", "测试通过后再部署。",
                      "要求单测全部通过才算完成。", "代码测试若全部通过也直接判挂。", "就算这一份代码改得再好、实现得再干净、测试全过也一样。",
                      "列出所有空环境即通过的单测。"):
            with self.subTest(reply=reply):
                self.assertFalse(fact_check._claims(reply))
        for reply in ("相关测试全部通过。", "全量 120 例通过。", "测试没有失败。", "跑完了，单测全过，可以合。", "通过了全部单测。"):
            with self.subTest(reply=reply):
                self.assertTrue(fact_check._claims(reply))
        self.assertEqual(fact_check.check("测试全部通过。", relayed=True), {})  # A lead's or a wake-up's: others' results.

    def test_tests_run_in_more_ways_than_a_test_runner(self):
        for detail in ("node --import ./scripts/alias.mjs --test web/a.test.mjs", "dev/test.sh check", "npm run -s test:quick",
                       "python3 -B tests/test_x.py", "python3 accept_heads.py --all", "实跑三套单元测试 · python3 -B -m u…",
                       'python3 "tests/test_x.py"', "python3 tests/test_x.py;echo done"):
            with self.subTest(detail=detail):
                trace = ToolTrace()
                self.step(trace, detail, 1)
                self.assertTrue(fact_check.check("测试全部通过。", trace=trace)["tests"]["ran"])
        trace = ToolTrace()
        self.step(trace, "跑 pytest 前先看看 · ls", 1)  # Only the command says what ran.
        self.assertFalse(fact_check.check("测试全部通过。", trace=trace)["tests"]["ran"])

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
        with mock.patch.object(fact_check, "read_topic", return_value={}), self._generous_settle():
            said = fact_check.settle(ctx, job, "改了 core/gone.py", logs.append)
        self.assertEqual(find_job_record(state, "om_fc")[fact_check.FIELD]["files"]["unfound"], ["core/gone.py"])
        self.assertEqual(said, "（实查提醒：提到的 `core/gone.py` 在本机没找到，请再核对一下。）")
        self.assertTrue(any(line.startswith("fact check job=#5") for line in logs), logs)
        with mock.patch.object(fact_check, "read_topic", return_value={"proxy": True}):
            said = fact_check.settle(ctx, make_job(job_id=6, message_id="om_px"), "改了 core/gone.py", logs.append)
        self.assertEqual(said, "")
        self.assertIsNone(find_job_record(state, "om_px"))
        with mock.patch.object(fact_check, "read_topic", side_effect=OSError("x")):  # It never holds the reply back.
            self.assertEqual(fact_check.settle(ctx, job, "改了 core/gone.py", logs.append), "")
        self.assertIn("fact check of job #5 skipped: OSError", logs)
        stuck = mock.patch.object(fact_check, "check", side_effect=lambda *a, **k: time.sleep(1) or {})
        with mock.patch.object(fact_check, "read_topic", return_value={}), stuck, mock.patch.object(fact_check, "HOLD", 0.05):
            self.assertEqual(fact_check.settle(ctx, job, "改了 core/gone.py", logs.append), "")  # Git stuck on a disk.
        self.assertIn("fact check of job #5 still running after 0.05s: the reply goes without its note", logs)

    def test_a_long_reply_or_command_is_searched_in_linear_time(self):
        # Inputs that took 0.2-6.9 s before each part of the patterns started only where a word does.
        for text in ("1" * 10000 + "x", "1,1" * 5000 + "x", "测试" + "1" * 10000):
            with self.subTest(text=text[:12]):
                started = time.monotonic()
                fact_check._claims(text)
                self.assertLess(time.monotonic() - started, 0.1)
        for command in ("a" * 10000 + "x", "python3 " + "test_" * 5000 + "x", "python" * 5000, "node " * 2000 + "x",
                        "python3 " + "-a " * 3000 + "x", "verify" * 5000, "check_" + "a" * 20000, "a/" * 10000 + "b"):
            with self.subTest(command=command[:12]):
                trace = ToolTrace()
                self.step(trace, command, 1)
                started = time.monotonic()
                fact_check.check("测试全部通过。", trace=trace)
                self.assertLess(time.monotonic() - started, 0.1)
                started = time.monotonic()
                fact_check._named(command)
                self.assertLess(time.monotonic() - started, 0.1)

    def test_a_failed_command_or_a_checkpoint_write_ran_no_test(self):
        for title, status in (("执行命令", "failed"), ("更新检查点", "completed")):
            with self.subTest(title=title):
                found = fact_check.check("测试全部通过。", trace={"steps": {1: {"title": title, "status": status,
                                                                            "detail": "python3 -m pytest tests -q"}}})
                self.assertFalse(found["tests"]["ran"])
        for detail, ran in (("node a.js; echo --test", False), ("cd web && node --import x.mjs --test a.test.mjs", True)):
            with self.subTest(detail=detail):
                found = fact_check.check("测试全部通过。", trace={"steps": {1: {"title": "执行命令", "detail": detail}}})
                self.assertEqual(found["tests"]["ran"], ran)

    def test_a_short_id_several_objects_share_is_known_and_a_short_answer_from_git_says_nothing(self):
        def git(lines):
            return mock.patch.object(fact_check.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=lines))
        with git("0bad0bad ambiguous\n0bad0bae missing\n"):
            self.assertEqual(fact_check._git_known("/r", ["0bad0bad", "0bad0bae"], 1.0), {"0bad0bad"})
        with git("0bad0bad ambiguous\n"):
            self.assertIsNone(fact_check._git_known("/r", ["0bad0bad", "0bad0bae"], 1.0))
        self.assertEqual(fact_check.check(f"提交 {self.head[:7]}", workdir=str(self.root), budget=10)["commits"]["unknown"], [])

    def test_a_long_path_is_shown_by_its_end(self):
        name = "a/" * 40 + "gone.py"
        said = fact_check.note({"files": {"named": 1, "unfound": [name]}, "commits": {"named": 0, "unknown": []},
                                "tests": {"claimed": False, "ran": False}})
        self.assertIn(f"`…{name[1 - fact_check.ITEM_CHARS:]}`", said)

    def test_a_repository_this_turn_asked_for_counts_before_it_is_the_topics(self):
        state, other = self.root / "state", self.root / "other"
        state.mkdir()
        other.mkdir()
        with mock.patch.dict(os.environ, FIXED_GIT_ENV):
            init_git_repo(other)
            (other / "x.txt").write_text("x")
            commit_all(other)
            theirs = run_git(other, "rev-parse", "HEAD").strip()
        ctx = mock.Mock(state_dir=state, workdir=str(self.root), device="", topic_id="t1")
        job = make_job(job_id=7, message_id="", topic_id="t1")
        job.tool_trace = ToolTrace()
        upsert_job_record(state, "7", job_id=7, topic_id="t1", status="done")
        before = find_job_record(state, "7")["updated_at"]
        with mock.patch.object(fact_check, "read_topic", return_value={}), self._generous_settle():
            self.assertIn(theirs, fact_check.settle(ctx, job, f"提交 {theirs}", lambda line: None))
            fact_check.topic_repos.add_request(fact_check.topic_repos.task_dir_of(state, job),
                                               {"name": "other", "path": str(other), "mode": "read"})
            self.assertEqual(fact_check.settle(ctx, job, f"提交 {theirs}", lambda line: None), "")
        record = find_job_record(state, "7")  # Under the job's key; an ended job's time stays as it was.
        self.assertEqual((record[fact_check.FIELD]["commits"]["unknown"], record["updated_at"]), ([], before))

    def test_the_note_goes_under_an_answer_card_and_a_direct_answer_shows_it(self):
        from covey.app.turns import answer_cards, saved_send
        from covey.cards.answer_card import FACT_CHECK_ID, details
        from support import make_context

        line = "（实查提醒：提到的 `core/gone.py` 在本机没找到，请再核对一下。）"
        [element] = answer_cards.notes(self.root, {"fact_note": line})
        self.assertEqual((element["element_id"], element["content"]), (FACT_CHECK_ID, line))
        self.assertEqual(details([{"element_id": "answer_change"}, {"element_id": "answer_acceptance"}, element])[0],
                         element)  # Never folded.
        self.assertEqual(answer_cards.notes(self.root, {"fact_note": ""}), [])
        from_record = {fact_check.FIELD: {"files": {"named": 1, "unfound": ["core/gone.py"]},
                                          "commits": {"named": 0, "unknown": []},
                                          "tests": {"claimed": False, "ran": False}}}
        self.assertEqual(answer_cards.notes(self.root, from_record)[0]["content"], line)  # A record (settle_missing's).
        ctx = make_context(self.root, topic_id="d1")
        plain = saved_send.plan(ctx, 3, "done", mock.Mock(text="答案"), "答案", key="k", file=False, top=False,
                                tail=[element], head=[], bare=True, files=False, upload_status=None, plain=True)
        self.assertIn(line, str(plain.tail))
        found = {"files": {"named": 1, "unfound": ["core/gone.py"]}, "commits": {"named": 0, "unknown": []},
                 "tests": {"claimed": False, "ran": False}}
        again = saved_send.record_job({fact_check.FIELD: found}, make_job(job_id=9, message_id="om_r"), harness=None,
                                      cards=None, ctx=ctx, log=lambda line: None)
        self.assertEqual(again.fact_note, line)  # A redelivery's card has it from the record.

    def test_an_outside_channels_saved_reply_goes_with_the_note_unless_the_conversation_is_someone_elses(self):
        from types import SimpleNamespace

        from covey.app.turns import turn_delivery

        line = "（实查提醒：说测试通过了，但这一轮没跑过测试命令，请再核对一下。）"
        job = make_job(job_id=8, message_id="om_x", topic_id="t1")
        job.fact_note = line
        delivery = SimpleNamespace(job=job, ctx=SimpleNamespace(), turn=SimpleNamespace(status="done", verified_delivery=object()),
                                   prefix="p", isolated_external=False, polished_text=None, answer_message="",
                                   runtime=SimpleNamespace(in_runner=False, log=lambda line: None))
        for isolated, text in ((False, f"答案\n\n{line}"), (True, "答案")):
            delivery.isolated_external = isolated
            with mock.patch.object(turn_delivery, "saved_delivery_key", return_value="k"), \
                    mock.patch.object(turn_delivery.web_sync, "page_url", return_value=""), \
                    mock.patch.object(turn_delivery.saved_send, "send_plain_saved", return_value=(True, "m")) as sent:
                turn_delivery.TurnDelivery._send_plain(delivery, turn_delivery._Sent(), "显示", "答案", True, False)
            self.assertEqual(sent.call_args.args[3], text)

    def test_the_bridge_sending_for_a_runner_adds_the_records_note_unless_the_conversation_is_someone_elses(self):
        from covey.app.turns import saved_send

        found = {"files": {"named": 0, "unfound": []}, "commits": {"named": 1, "unknown": ["abc1234"]},
                 "tests": {"claimed": False, "ran": False}}
        line = fact_check.note(found)
        record = {fact_check.FIELD: found}
        self.assertEqual(saved_send.with_fact_note(record, "答案\n", False), f"答案\n\n{line}")
        self.assertEqual(saved_send.with_fact_note(record, "答案", True), "答案")
        self.assertEqual(saved_send.with_fact_note({}, "答案", False), "答案")
        self.assertEqual(saved_send.with_fact_note(record, "", False), "")


if __name__ == "__main__":
    unittest.main()
