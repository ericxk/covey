"""仓库出口检查 (core/repo_check.py, COVEY_REPO_CHECK): what a turn wrote into a repository that is not Covey's own is
read for Covey's inside words; found, they are one line under the answer, rows in the log and the tail of the topic's next
turn. Nothing is blocked or rewritten, and with the switch off nothing is read."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support.git import commit_all, init_git_repo, run_git
from covey.core import repo_check
from covey.core.diff import capture_job_diff_snapshot, finalize_job_diff, new_commits
from covey.core.state import read_json

ON = {"COVEY_REPO_CHECK": "1"}
OLD = "主" + "人"  # The old word, spelled apart: tests/test_glossary.py OwnerWordTest reads every string of the code.


def make_job(job_id=7) -> SimpleNamespace:
    return SimpleNamespace(job_id=job_id, message_id=f"om_unit{job_id}", topic_id="t1")


class ScanTest(unittest.TestCase):
    """One line at a time: the kinds it holds, where they count."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        state = Path(self.tmp.name)
        (state / "topics").mkdir()
        (state / "topics" / "counter.json").write_text(json.dumps({"next": 1300}))
        self.scan = repo_check._Scan(state)
        codes = mock.patch.object(repo_check.memstore, "codes", return_value={"codes": {"R7K2M": "rule-1"}})
        codes.start()
        self.addCleanup(codes.stop)
        here = mock.patch.object(repo_check.os.path, "isdir", side_effect=lambda path: path in ("/mnt/team", "/home/me"))
        here.start()
        self.addCleanup(here.stop)

    def test_the_old_word_counts_only_before_a_date_or_an_approving_word(self):
        for text in (f'"by": "{OLD} 2026-12-01 10:12 CST"', f"{OLD} 12-01 22:22 CST 批复缩容", f"待办，{OLD}点头才改",
                     f"{OLD}已拍板 B", f"{OLD}答：要不要部署→要"):
            self.assertEqual(self.scan.kinds(text), ("owner",), text)
        for text in (f"宠物{OLD}同意后再喂", f"只有机器人的{OLD}能操作", f"{OLD}原话，逐字", "用户 12-01 同意"):
            self.assertEqual(self.scan.kinds(text), (), text)

    def test_a_grant_id_and_a_bridge_note_count_in_any_file(self):
        self.assertEqual(self.scan.kinds("批准人 张三（凭证 A8，MR !504）"), ("grant",))
        self.assertEqual(self.scan.kinds("[Bridge 说明] 你在话题 T12"), ("bridge",))
        self.assertEqual(self.scan.kinds("凭证号放在审批单里"), ())

    def test_codes_topic_numbers_and_paths_count_in_documents(self):
        line = "按 R7K2M 改；见 T1227；数据在 `/mnt/team/x`，配置在 /home/me/.config/a"
        self.assertEqual(self.scan.kinds(line, doc=True), ("memory", "topic", "path"))
        self.assertEqual(self.scan.kinds(line), ())  # Code may name such things.
        # A code the memory does not have, a T number past the counter or a GPU, a path not of this machine: nothing.
        self.assertEqual(self.scan.kinds("RABCD、T4、T5000 和 /home/user/project、/mnt/data/x", doc=True), ())
        self.assertEqual(self.scan.kinds("2026-12-03T1720 发布", doc=True), ())

    def test_a_commit_message_counts_codes_and_a_topic_number_only_in_its_subject(self):
        self.assertEqual(self.scan.kinds("修复看板 (T1227)", message=True, subject=True), ("topic",))
        self.assertEqual(self.scan.kinds("和 T1227 一起上", message=True), ())
        self.assertEqual(self.scan.kinds("照 R7K2M 改", message=True), ("memory",))
        self.assertEqual(self.scan.kinds("数据在 /mnt/team/x", message=True, subject=True), ())

    def test_words_in_quotes_are_what_someone_said(self):
        self.assertEqual(self.scan.kinds(f"原话：「{OLD} 12-01 要求先停」"), ())
        self.assertEqual(self.scan.kinds(f"他说“{OLD}同意了”"), ())

    def test_fenced_blocks_and_added_lines(self):
        lines = ["正文", "```bash", "ls /mnt/team/x", "```", "又是正文", "~~~~", "```", "~~~~", "尾"]
        self.assertEqual(repo_check.fenced(lines), {2, 3, 4, 6, 7, 8})
        diff = "--- a/x\n+++ b/x\n@@ -1,3 +1,4 @@\n a\n-b\n+c\n+d\n e\n@@ -10 +11,2 @@\n x\n+y\n\\ No newline at end of file\n"
        self.assertEqual(repo_check.added_lines(diff), [(2, "c"), (3, "d"), (12, "y")])

    def test_documents_and_own_repositories(self):
        self.assertTrue(repo_check.is_doc("docs/deploy.md"))
        self.assertTrue(repo_check.is_doc("README"))
        self.assertFalse(repo_check.is_doc("app/main.py"))
        self.assertTrue(repo_check.is_own("covey-internal"))
        self.assertFalse(repo_check.is_own("llm-queue-gateway"))


class AfterTurnTest(unittest.TestCase):
    """A turn that wrote into a business repository and into Covey's own: the line, the log, the next turn's tail."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.state, self.biz, self.own = root / "state", root / "gateway", root / "covey"
        topic = self.state / "topics" / "t1"
        topic.mkdir(parents=True)
        (topic / "topic.json").write_text(json.dumps({"topic_id": "t1", "repos": []}))
        (self.state / "topics" / "counter.json").write_text(json.dumps({"next": 1300}))
        for repo in (self.biz, self.own):
            repo.mkdir()
            init_git_repo(repo)
            (repo / "README.md").write_text("# 项目\n\n说明\n")
            commit_all(repo)
        env = mock.patch.dict(os.environ, ON)
        env.start()
        self.addCleanup(env.stop)

    def turn(self, job, write):
        snapshot = capture_job_diff_snapshot(self.biz, repos=[("covey", self.own)])
        write()
        diff = finalize_job_diff(snapshot, self.state, job)
        logged = []
        found = repo_check.after_turn(self.state, job, diff, "t1", log=logged.append)
        return found, diff, logged

    def write_leaks(self):
        (self.biz / "README.md").write_text(
            "# 项目\n\n说明\n\n部署记录：" + OLD + " 12-01 10:12 同意缩容（凭证 A8）。\n\n```\n"
            + OLD + " 12-01 在代码块里\n```\n\n> " + OLD + " 12-01 引用的原话\n", encoding="utf-8")
        (self.biz / "app.py").write_text("print('ok')\n")
        commit_all(self.biz, "部署记录 (T1227)\n\n" + OLD + "拍板的方案\n\nCovey-Topic: T1227\n")
        (self.biz / "notes.md").write_text("[Bridge 说明] 抄进来的\n")  # Not committed: an added file counts too.
        (self.own / "README.md").write_text("# 项目\n\n" + OLD + " 12-01 同意（凭证 A8）\n")  # Covey's own: not read.

    def test_what_was_found_goes_under_the_answer_into_the_log_and_the_next_turn(self):
        found, diff, logged = self.turn(make_job(), self.write_leaks)
        self.assertIn("gateway 4 处：", found)
        self.assertIn("README.md:5（对使用者的旧称呼、授权凭证号）", found)
        self.assertNotIn("README.md:8", found)  # In the code block.
        self.assertNotIn("covey", found.replace("Covey 的", ""))
        self.assertTrue(found.endswith("只提示，没有拦。"))
        rows = [json.loads(row) for row in (self.state / repo_check.LOG).read_text().splitlines()]
        self.assertEqual(sorted(row["where"].split(" ")[0] if row["where"].startswith("提交") else row["where"] for row in rows),
                         ["README.md:5", "notes.md:1", "提交", "提交"])
        commit_rows = [row for row in rows if row["where"].startswith("提交")]
        self.assertEqual(sorted(tuple(row["kinds"]) for row in commit_rows), [("owner",), ("topic",)])
        self.assertTrue(all(row["topic"] == "t1" and row["job"] == "om_unit7" and row["repo"] == "gateway" for row in rows))
        self.assertEqual(len(logged), 1)
        self.assertIn("4 place(s) in gateway", logged[0])
        self.assertEqual(repo_check.kept(diff.json_path), found)  # For the answer card and a redelivery.
        data = read_json(self.state / "topics" / "t1" / "topic.json")
        tail = repo_check.tail(data)
        self.assertTrue(tail.startswith("上一轮写进仓库的内容里查到 Covey 的内部说法"))
        self.assertIn("gateway 4 处", tail)
        # The next turn writes nothing found: its tail is gone, no new row.
        again, _, logged = self.turn(make_job(8), lambda: (self.biz / "app.py").write_text("print('fine')\n"))
        self.assertEqual((again, logged), ("", []))
        self.assertEqual(read_json(self.state / "topics" / "t1" / "topic.json")["repo_checks"], [])
        self.assertEqual(len((self.state / repo_check.LOG).read_text().splitlines()), 4)

    def test_off_the_tail_says_nothing(self):
        self.turn(make_job(), self.write_leaks)
        data = read_json(self.state / "topics" / "t1" / "topic.json")
        with mock.patch.dict(os.environ, {"COVEY_REPO_CHECK": "0"}):
            self.assertEqual(repo_check.tail(data), "")

    def test_a_commit_from_before_the_turn_is_no_commit_of_it(self):
        base = run_git(self.biz, "rev-parse", "HEAD").strip()
        (self.biz / "a.md").write_text("x\n")
        run_git(self.biz, "add", ".")
        subprocess.run(["git", "commit", "-m", OLD + " 12-01 批准（别人的提交）"], cwd=self.biz, check=True, capture_output=True,
                       env={**os.environ, "GIT_COMMITTER_DATE": "2020-01-01T00:00:00Z"})
        (self.biz / "b.md").write_text("y\n")
        commit_all(self.biz, "这一轮的提交")
        repo = SimpleNamespace(name="gateway", root=self.biz, base_oid=base, since=time.time() - 60, files=[])
        self.assertEqual([message for _, message in new_commits(repo)], ["这一轮的提交"])
        repo.since = 0.0
        self.assertEqual(len(new_commits(repo)), 2)


class OffTest(unittest.TestCase):
    """The switch off: the delivery reads nothing, the answer card and the prompt are as before."""

    def test_delivery_answer_card_and_tail_as_before(self):
        from covey.app.turns import answer_cards, repos_turn
        from covey.app.turns.turn_delivery import TurnDelivery

        with mock.patch.dict(os.environ, {"COVEY_REPO_CHECK": ""}), \
                mock.patch.object(repo_check, "after_turn", side_effect=AssertionError("read with the switch off")), \
                mock.patch.object(repo_check, "kept", side_effect=AssertionError("read with the switch off")):
            os.environ.pop("COVEY_REPO_CHECK", None)
            delivery = TurnDelivery.__new__(TurnDelivery)
            self.assertEqual(delivery.repo_check("正文", None), "正文")
            with tempfile.TemporaryDirectory() as tmp:
                self.assertEqual(answer_cards.notes(Path(tmp), {"diff_json_path": "/absolute/diff.json"}), [])
            data = {"repo_checks": [{"detail": "gateway 1 处：README.md:5（授权凭证号）"}]}
            self.assertEqual(repo_check.tail(data), "")
            ctx = SimpleNamespace(device="", topic_id="t1", state_dir=Path("/nonexistent"))
            with mock.patch.object(repos_turn, "_topic", return_value=("t1", data)):
                self.assertEqual(repos_turn.tail(ctx, SimpleNamespace(topic_id="t1")), "")

    def test_on_the_answer_card_shows_the_line_outside_the_fold(self):
        from covey.app.turns import answer_cards
        from covey.cards.answer_card import REPO_CHECK_ID, details

        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, ON):
            path = Path(tmp) / "diff.json"
            path.write_text(json.dumps({"files": [], repo_check.DIFF_KEY: {"line": "写进仓库的内容里有 Covey 的内部说法"}}))
            notes = answer_cards.notes(Path(tmp), {"diff_json_path": str(path)})
            self.assertEqual([note["element_id"] for note in notes], [REPO_CHECK_ID])
            self.assertIn("仓库检查", json.dumps(notes, ensure_ascii=False))
            folded = details([{"element_id": "answer_change"}, {"element_id": "answer_acceptance"}, notes[0]])
            self.assertEqual(folded[0]["element_id"], REPO_CHECK_ID)


if __name__ == "__main__":
    unittest.main()
