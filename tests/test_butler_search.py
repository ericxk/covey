"""topics_search (app/butler/butler_search.py, docs/butler.md 按线索找话题): which topic and which turn a link, token, path
or keyword came from, on records written into a temporary state directory; topic_read given a turn (``job``)."""
from __future__ import annotations

import json
import os
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

from support.records import write_job, state_dir, write_topic
from covey.app.butler import butler_search, butler_tools
from covey.app.butler.butler_env import ButlerEnv
from covey.core import butler_requests, butler, file_lock, job_archive, procfs, store, turn_index
from covey.core.history_storage import append_history
from covey.core.jobs import job_file, read_job_record

CHAT = "oc_dm"
TOKEN = "WikiTokenForTheTest00000000"
LINK = f"https://example.feishu.cn/wiki/{TOKEN}?from=im"
ARTIFACT = "/absolute/data/run-1/closeread/REPORT.md"


class Fixture:
    def setUp(self):
        self.state = state_dir(self)
        self.logs = []
        self.runtime = SimpleNamespace(
            log=self.logs.append, shutdown=threading.Event(),
            access=SimpleNamespace(owner_chat=lambda: CHAT, owner_space=lambda: CHAT,
                                   feishu_owner_chat=lambda: CHAT, feishu_deliverable=lambda c: True,
                                   owner_id=lambda: "ou_owner"),
        )
        self.env = ButlerEnv(self.runtime, SimpleNamespace(harnesses={}, default="claude", target=lambda *a: None),
                           None, None, state_dir=self.state, profile="unit")
        self.addCleanup(butler_search._checkpoints.clear)
        self.turns = 0

    def topic(self, topic_id, number, title, *turns, chat=CHAT, workspace="DataLab"):
        """A topic and its turns, each (owner's words, result, checkpoint or None, status); job ids go up across
        topics in the order written."""
        write_topic(self.state, topic_id=topic_id, chat_id=chat, topic_number=number, harness_id="claude",
                    workspace_name=workspace)
        append_history(self.state / "topics" / topic_id / "history.jsonl", "user", title)
        for user_text, final_text, checkpoint, status in turns:
            self.turns += 1
            fields = {"chat_id": chat, "topic_id": topic_id, "job_id": self.turns, "status": status,
                      "user_text": user_text, "final_text": final_text, "workspace_name": workspace}
            if checkpoint is not None:
                path = self.state / "checkpoints" / f"k{self.turns}.json"
                path.parent.mkdir(exist_ok=True)
                path.write_text(json.dumps(checkpoint, ensure_ascii=False), encoding="utf-8")
                fields["checkpoint_path"] = str(path)
            write_job(self.state, f"k{self.turns}", **fields)

    def call(self, name, **args):
        handlers = {**butler_tools.TOOLS, **butler_search.TOOLS}
        return handlers[name](self.env, butler_requests.Request("r1", name, args, "main-1", 0.0))


class SearchTest(Fixture, unittest.TestCase):
    def seed(self):
        # T1: the owner gives the doc and the turn draws in it; T2's later turn writes it and says so.
        self.topic("a1" * 16, 1, "画流程图", (f"在这个文档里画一个图 {LINK}", f"画好了：{LINK}", None, "done"))
        self.topic("b2" * 16, 2, "我们是一家小公司（前言）",
                   ("先看看代码", "看完了", None, "done"),
                   ("整理成清单", "清单在本地", {"phase": "写好清单", "artifacts": [ARTIFACT]}, "done"),
                   ("把流程写进文档", f"文档写好了：{LINK}", {"completed": [f"写入 wiki {TOKEN}"]}, "done"),
                   ("下一步？", f"流程文档（wiki {TOKEN[:8]}…）要不要链过来？", None, "done"))
        # The topic opened later for the same doc: the owner's words only.
        self.topic("c3" * 16, 3, "更新文档", (f"这是之前话题给的 {LINK}", "在读", None, "running"))
        # The butler's own turn and another chat's topic are not searched.
        write_job(self.state, "main-1", chat_id=CHAT, topic_id=butler.butler_topic_id(CHAT), job_id=99,
                  status="running", user_text=f"之前话题给的 {LINK}", final_text=f"没找到 {TOKEN}")
        self.topic("d4" * 16, 4, "别人的", ("x", f"也有 {TOKEN}", None, "done"), chat="oc_other")

    def test_a_link_is_found_by_its_token_in_every_turn_that_has_it(self):
        self.seed()
        found = self.call("topics_search", clues=[LINK])
        text = found["text"]
        self.assertTrue(found["ok"])
        self.assertEqual(text.splitlines()[0], f"线索 token {TOKEN}：4 轮")
        # T1's turn: the owner gave it and the result has it; T2's first with it: an earlier turn had it.
        self.assertRegex(text, r"#1 · [^\n]* · 结果里也有 · 结果：画好了：")
        self.assertRegex(text, r"#4 · [^\n]* · 结果里也有 · 结果：文档写好了：")
        # Written shortened: a partial match, in a later turn of a topic that had it.
        self.assertRegex(text, r"#5 · [^\n]* · 后续沿用（部分匹配） · 结果：流程文档（wiki WikiToke…）")
        self.assertRegex(text, r"#6 · [^\n]* · 只是提到 · 用户的话：这是之前话题给的")
        self.assertNotIn("没找到", text)  # The butler's turn.
        self.assertNotIn("d4" * 16, text)
        # Ranked: #1 and #4 score alike, the older first; then T3's mention, then #5 (listed with T2).
        topics = [line.split(" · ")[0] for line in text.splitlines() if line.startswith("T")]
        self.assertEqual(topics, ["T1", "T2", "T3"])
        self.assertEqual(found["data"]["best"], {"topic": "T1", "job": 1, "topic_id": "a1" * 16})
        self.assertEqual([hit.record["job_id"] for hit in butler_search.search(self.env, CHAT, [butler_search.clue(LINK)])[0]],
                         [1, 4, 6, 5])
        self.assertEqual(found["data"]["total"], 4)
        self.assertIn("T2 · 我们是一家小公司（前言） · DataLab · " + "b2" * 16, text)

    def test_made_in_a_turn_is_its_first_appearance(self):
        self.seed()
        text = self.call("topics_search", clues=[ARTIFACT])["text"]
        self.assertEqual(text.splitlines()[0], f"线索 路径 {ARTIFACT}：1 轮")
        self.assertRegex(text, rf"#3 · [^\n]* · 第一次出现 · 检查点产物：{ARTIFACT}")
        # Not found whole: by its last two parts.
        partial = self.call("topics_search", clues=["/elsewhere/closeread/REPORT.md"])["text"]
        self.assertRegex(partial, r"#3 · [^\n]* · 第一次出现（部分匹配） · 检查点产物：")

    def test_keywords_and_several_clues(self):
        self.seed()
        found = self.call("topics_search", clues=["清单", "REPORT.md", "清单"])
        lines = found["text"].splitlines()
        self.assertEqual(lines[:2], ["[1] 线索 关键词 清单：1 轮", "[2] 线索 关键词 REPORT.md：1 轮"])
        # Both clues in #3, each marked; the owner asked for the 清单, so it is not its first appearance.
        self.assertEqual(lines[2].split(" · ")[0], "T2")
        self.assertRegex(found["text"], r"#3 · [^\n]* · \[1\] 结果里也有 · 结果：清单在本地；\[2\] 第一次出现 · 检查点产物：")
        self.assertIn("清单", self.call("topics_search", clues="清单")["text"])  # One clue as a string.

    def test_a_limit_says_how_many_were_left_out(self):
        self.seed()
        found = self.call("topics_search", clues=[TOKEN], limit=2)
        self.assertEqual(found["data"]["shown"], 2)
        self.assertIn("（共 4 轮命中，只列了最可能的 2 轮；加线索或换更具体的词缩小）", found["text"])

    def test_nothing_found_says_what_to_try(self):
        self.seed()
        found = self.call("topics_search", clues=["环境重建流程梳理"])
        self.assertTrue(found["ok"])
        self.assertEqual(found["data"]["total"], 0)
        self.assertIn("wiki 链接可先查出它对应的 docx token 再搜", found["text"])

    def test_bad_clues(self):
        for clues in ([], [""], None, "  "):
            with self.assertRaisesRegex(ValueError, "clues 要给 1 到 5 条线索"):
                self.call("topics_search", clues=clues)
        with self.assertRaisesRegex(ValueError, "太短"):
            self.call("topics_search", clues=["x"])
        for empty in ("/", "//", "<//>"):  # A path of no part: its needle is empty and found in every text.
            with self.subTest(empty=empty), self.assertRaisesRegex(ValueError, "里没有路径"):
                self.call("topics_search", clues=[empty])
        self.env.runtime.access.owner_chat = lambda: None
        self.env.runtime.access.owner_space = lambda: None
        self.assertFalse(self.call("topics_search", clues=["清单"])["ok"])

    def test_more_than_five_clues_search_the_first_five_and_say_the_rest(self):
        """Codex gives the butler's search six clues or more at times: the first five different ones are searched and the rest
        said back at the top, never an error that costs the turn."""
        self.seed()
        found = self.call("topics_search", clues=["清单", "清单", "词1", "词2", "词3", "词4", "REPORT.md", "清单", "x"])
        self.assertTrue(found["ok"])
        lines = found["text"].splitlines()
        self.assertEqual(lines[0], "线索一次最多 5 条，只按前 5 条搜了，没用上：REPORT.md、x（要搜它们再调一次）")
        self.assertEqual(lines[1:3], ["[1] 线索 关键词 清单：1 轮", "[2] 线索 关键词 词1：0 轮"])
        self.assertEqual(sum(line.startswith("[") and " 线索 " in line for line in lines), 5)
        many = [f"多{i:02d}" for i in range(12)]
        self.assertIn("没用上：多05、多06、多07、多08、多09 等 7 条", self.call("topics_search", clues=many)["text"])

    def test_clues_are_told_apart_by_what_is_looked_for_and_said_as_first_written(self):
        """``ABC``, ``abc`` and ``“abc”`` look for one keyword: one place among the five, and one past them is not said back as
        left out; a path with a trailing slash is the path."""
        found, left = butler_search.clues_of({"clues": ["ABC", "abc", "“abc”", "docs/a.md", "docs/a.md/", "词1", "词2", "词3",
                                                        "“词1”", "abc", "词4", "词4", "Ab"]})
        self.assertEqual([one.given for one in found], ["ABC", "docs/a.md", "词1", "词2", "词3"])
        self.assertEqual(left, ["词4", "Ab"])

    def test_clues(self):
        self.assertEqual(butler_search.clue(f"<{LINK}>"), butler_search.Clue(f"{LINK}", "token", TOKEN))
        self.assertEqual(butler_search.clue("https://x.feishu.cn/docx/DocxTokenForTheTest00000000").needle,
                         "DocxTokenForTheTest00000000")
        self.assertEqual(butler_search.clue(TOKEN).kind, "token")
        self.assertEqual(butler_search.clue("abcdefghijklmnopqrst").kind, "keyword")  # No digit: a word.
        path = butler_search.clue("/a/b/c/REPORT.md/")
        self.assertEqual((path.kind, path.needle, path.tail), ("path", "/a/b/c/REPORT.md", "c/REPORT.md"))
        self.assertEqual(butler_search.clue("feat/golden").tail, "")
        self.assertEqual(butler_search.clue("Golden Localize"), butler_search.Clue("Golden Localize", "keyword",
                                                                               "golden localize"))

    def test_an_ended_turns_checkpoint_is_read_once(self):
        self.topic("a1" * 16, 1, "t", ("x", "y", {"phase": "旧的"}, "done"), ("x", "y", {"phase": "旧的"}, "running"))
        self.assertEqual(self.call("topics_search", clues=["旧的"])["data"]["total"], 2)
        for name in ("k1.json", "k2.json"):
            (self.state / "checkpoints" / name).write_text(json.dumps({"phase": "新的"}), encoding="utf-8")
        # The ended turn's is kept; the running one's is read again.
        self.assertRegex(self.call("topics_search", clues=["旧的"])["text"], r"#1 · ")
        self.assertRegex(self.call("topics_search", clues=["新的"])["text"], r"#2 · ")
        self.assertEqual(self.call("topics_search", clues=["新的"])["data"]["total"], 1)

    def test_the_bridges_own_checkpoint_fields_are_not_searched(self):
        self.topic("a1" * 16, 1, "t", ("x", "y", {"bridge_preflight": {"artifacts": [ARTIFACT]}}, "done"))
        self.assertEqual(self.call("topics_search", clues=[ARTIFACT])["data"]["total"], 0)

    def test_the_answers_a_checkpoint_keeps_are_the_owners_words(self):
        self.topic("a1" * 16, 1, "t", ("x", "y", {"saved_user_answers": {"answers": {"a": [LINK]}}}, "done"))
        self.assertRegex(self.call("topics_search", clues=[LINK])["text"], r"#1 · [^\n]* · 只是提到 · 检查点用户的回答：")

    def test_a_checkpoint_s_dicts_are_searched_by_their_values_not_their_keys(self):
        checkpoint = {"topic_gist": {"essence": "画流程图", "goal": "流程图进文档", "related": ["T7"]},
                      "external_tasks": [{"id": "trial-404", "url": LINK, "done": True}],
                      "show_images": [{"path": ARTIFACT, "note": "流程图截图", "urgent": False}]}
        self.topic("a1" * 16, 1, "t", ("x", "y", checkpoint, "done"))
        found = self.call("topics_search", clues=[LINK, ARTIFACT, "流程图进文档"])
        self.assertEqual(found["data"]["total"], 1)
        line = next(line for line in found["text"].splitlines() if line.startswith("  #1 · "))
        self.assertIn(f"[1] 第一次出现 · 检查点外部任务：trial-404 · {LINK}；", line)
        self.assertIn(f"[2] 第一次出现 · 检查点给用户看的图：{ARTIFACT} · 流程图截图；", line)
        self.assertIn("[3] 第一次出现 · 检查点话题要点：画流程图 · 流程图进文档 · T7", line)
        for key in ("essence", "urgent", "true"):  # A key or a flag: in no turn.
            self.assertEqual(self.call("topics_search", clues=[key])["data"]["total"], 0, key)


class ArchivedTest(Fixture, unittest.TestCase):
    """Turns 按月归档 put away are searched by the 老对话全文索引 (core/turn_index.py), ranked with those in jobs/."""

    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ, {key: value for key, value in os.environ.items() if key != file_lock.LOCK_ROOT_ENV},
                              clear=True)
        env.start()
        self.addCleanup(env.stop)
        local = mock.patch.object(procfs, "filesystem", return_value="ext4")
        local.start()
        self.addCleanup(local.stop)

    def archive(self, *numbers):
        for number in numbers:
            path = job_file(self.state, f"k{number}")
            self.assertTrue(job_archive.archive_one(self.state, path.name, job_archive.month_of(read_job_record(path)),
                                                    lambda current: True))
        store.flush_notes()

    def index(self):
        folder = self.state / turn_index.DIR
        folder.mkdir(exist_ok=True)
        target = turn_index.next_generation(folder)
        turn_index._point(folder, target, turn_index.build(self.state, target))

    def test_an_archived_turn_is_found_and_ranked_before_the_later_ones(self):
        # T1's first turn wrote the doc and went into the archive a month ago; its later turn and T2 carry it along.
        self.topic("a1" * 16, 1, "画流程图", ("画一个图", f"画好了：{LINK}", None, "done"),
                   ("改一下", "改好了", {"artifacts": [LINK]}, "done"))
        self.topic("b2" * 16, 2, "接着改", (f"这是之前话题给的 {LINK}", "在读", None, "done"))
        self.archive(1)
        self.index()
        text = self.call("topics_search", clues=[LINK])["text"]
        self.assertEqual(text.splitlines()[0], f"线索 token {TOKEN}：3 轮")
        self.assertRegex(text, r"#1 · [^\n]* · 第一次出现 · 结果：画好了：")  # From the index.
        self.assertRegex(text, r"#2 · [^\n]* · 后续沿用 · 检查点产物：")
        self.assertRegex(text, r"#3 · [^\n]* · 只是提到 · 用户的话：")
        self.assertIn("T1 · 画流程图 · DataLab · " + "a1" * 16, text)
        self.assertEqual(self.call("topics_search", clues=["改好了"])["data"]["total"], 1)  # In jobs/: once, not twice.
        self.assertEqual(self.call("topics_search", clues=["流程"])["data"]["total"], 0)  # Two characters, not there.
        self.assertEqual(self.call("topics_search", clues=["画好"])["data"]["best"]["job"], 1)  # Two, in the archive.

    def test_without_the_index_the_reply_says_the_archived_turns_were_not_searched(self):
        self.topic("a1" * 16, 1, "画流程图", ("画一个图", f"画好了：{LINK}", None, "done"),
                   ("改一下", "改好了", {"artifacts": [LINK]}, "done"))
        found = self.call("topics_search", clues=[LINK])
        self.assertNotIn("没搜", found["text"])  # Nothing archived: nothing left out.
        self.archive(1)
        found = self.call("topics_search", clues=[LINK])
        self.assertEqual(found["data"]["total"], 1)
        self.assertEqual(found["text"].splitlines()[1], "已按月归档的老轮次这次没搜：本机的老对话全文索引还没建好")
        from covey.core import local_paths
        with mock.patch.object(procfs, "filesystem", return_value="nfs4"), \
                mock.patch.object(local_paths, "core_cache_dir", side_effect=OSError("no local cache")):
            found = self.call("topics_search", clues=["没有的词"])
        self.assertIn("已按月归档的老轮次这次没搜：状态目录在网络盘（nfs4）上", found["text"])


class WarmTest(Fixture, unittest.TestCase):
    def test_a_thread_unless_the_switch_is_0(self):
        search = butler_search.ButlerSearch(self.env)
        with mock.patch.dict(os.environ, {butler.ENV: "0"}):
            self.assertEqual(search.threads(), ())
        for value in ("1", ""):
            with mock.patch.dict(os.environ, {butler.ENV: value}):
                self.assertEqual([name for name, _ in search.threads()], ["main-search", "turn-index"])

    def test_it_reads_the_ended_turns_checkpoints_once_then_waits(self):
        self.topic("a1" * 16, 1, "t", ("x", "y", {"phase": "一"}, "done"), ("x", "y", {"phase": "二"}, "running"))
        waited = []
        self.runtime.shutdown.wait = lambda *a: waited.append(a)
        with mock.patch.object(butler, "enabled", return_value=True):
            butler_search.ButlerSearch(self.env).run(SimpleNamespace())
        self.assertEqual(list(butler_search._checkpoints), [str(self.state / "checkpoints" / "k1.json")])
        self.assertRegex(self.logs[-1], r"^main search warm checkpoints=1 ms=\d+$")
        self.assertEqual(waited, [()])

    def test_a_failure_is_logged_and_it_still_waits(self):
        waited = []
        self.runtime.shutdown.wait = lambda *a: waited.append(a)
        with mock.patch.object(butler_search, "turns_of", side_effect=OSError("disk")), \
                mock.patch.object(butler, "enabled", return_value=True):
            butler_search.ButlerSearch(self.env).run(SimpleNamespace())
        self.assertEqual(self.logs[-1], "main search warm failed: OSError: disk")
        self.assertEqual(waited, [()])


class TopicReadJobTest(Fixture, unittest.TestCase):
    def test_one_turn_by_its_number(self):
        self.topic("b2" * 16, 2, "t",
                   ("第一轮", "旧", None, "done"),
                   ("第二轮", "长" * 2000, {"artifacts": [f"/absolute/{i}.md" for i in range(7)], "phase": "写完"}, "done"),
                   ("第三轮", "新", None, "done"))
        text = self.call("topic_read", topic="T2", job="#2")["text"]
        self.assertIn("用户：第二轮", text)
        self.assertNotIn("第一轮", text)
        self.assertNotIn("第三轮", text)
        self.assertIn("长" * 2000, text)  # More of the result than the last turns get.
        self.assertIn("检查点产物（共 7 个）：/absolute/0.md；/absolute/1.md；/absolute/2.md；/absolute/3.md；/absolute/4.md\n",
                      text + "\n")
        both = self.call("topic_read", topic="T2", job="2", turns=2)["text"]
        self.assertIn("用户：第一轮", both)
        self.assertNotIn("第三轮", both)
        self.assertIn("长" * 500 + "…", self.call("topic_read", topic="T2", turns=2)["text"])
        with self.assertRaisesRegex(ValueError, "没有 #9 这一轮；它的轮次是 #1 到 #3"):
            self.call("topic_read", topic="T2", job="9")
        with self.assertRaisesRegex(ValueError, "job 要写轮次的编号"):
            self.call("topic_read", topic="T2", job="最新")


class LeadSearchScopeTest(Fixture, unittest.TestCase):
    def test_lead_topics_search_includes_scope_note_on_hits_and_misses(self):
        from covey.app.butler import butler_topics
        from covey.core import projects

        pid = "ab12cd34ef56"
        rec = projects.create(self.state, projects.new_record(chat_id=CHAT, name="对端专项", project_id=pid))[0]
        lead_tid = rec["lead_topic_id"]
        write_topic(self.state, topic_id=lead_tid, chat_id=CHAT, root_id="", thread_id="",
                    project=projects.project_field(pid, projects.LEAD))
        write_job(self.state, "lead-only-1", chat_id=CHAT, topic_id=lead_tid, job_id=30,
                  status="done", user_text="配额审批", final_text="对端独占线索-QUOTA999")
        self.topic("c3" * 16, 3, "普通话题", ("检查普通日志", "普通命中-NORM888", None, "done"))

        with mock.patch.dict(os.environ, {projects.ENV: "1"}):
            # Butler sees lead turns and does not get the lead-only scope note.
            butler_hit = self.call("topics_search", clues=["QUOTA999"])
            self.assertEqual(butler_hit["data"]["total"], 1)
            self.assertNotIn("不含其他无关专项负责人的对话轮次", butler_hit["text"])

            # Project lead excludes other leads and gets clear scope note on both misses and hits.
            with mock.patch.object(butler_topics, "lead_of", return_value=("src000000001", "来源专项")):
                lead_miss = self.call("topics_search", clues=["QUOTA999"])
                self.assertEqual(lead_miss["data"]["total"], 0)
                self.assertIn("不含其他无关专项负责人的对话轮次", lead_miss["text"])
                self.assertIn("查不到不代表跨专项转交落空", lead_miss["text"])
                self.assertIn("topic_read", lead_miss["text"])

                lead_hit = self.call("topics_search", clues=["NORM888"])
                self.assertEqual(lead_hit["data"]["total"], 1)
                self.assertIn("不含其他无关专项负责人的对话轮次", lead_hit["text"])

    def projects_and_topics(self):
        """Project A (the lead reading), project B (another), project C the owner turned back (不要专项): A's member, B's member,
        C's former member (in C's threads for 撤销, ordinary again), an ordinary topic; each turn says SHARED7."""
        from covey.core import projects

        self.pid_a, self.pid_b, self.pid_c = "aa0000000a01", "bb0000000b02", "cc0000000c03"
        for pid, name in ((self.pid_a, "来源专项A"), (self.pid_b, "无关专项B"), (self.pid_c, "撤销专项C")):
            rec = projects.create(self.state, projects.new_record(chat_id=CHAT, name=name, project_id=pid))[0]
            write_topic(self.state, topic_id=rec["lead_topic_id"], chat_id=CHAT, root_id="", thread_id="",
                        project=projects.project_field(pid, projects.LEAD))
        self.mine, self.other, self.former, self.plain = "a1" * 16, "b2" * 16, "c3" * 16, "d4" * 16
        self.topic(self.mine, 1, "本专项子话题", ("本专项的活", "本专项结论 SHARED7", None, "done"))
        self.topic(self.other, 2, "别的专项子话题", ("别的专项的活", "别的专项私密结论 SHARED7", None, "done"))
        self.topic(self.former, 3, "撤销后的普通话题", ("撤销前的活", "撤销后结论 SHARED7", None, "done"))
        self.topic(self.plain, 4, "普通话题", ("普通的活", "普通结论 SHARED7", None, "done"))
        for topic, pid in ((self.mine, self.pid_a), (self.other, self.pid_b), (self.former, self.pid_c)):
            projects.add_member(self.state, pid, topic)
        for topic, pid in ((self.mine, self.pid_a), (self.other, self.pid_b)):
            data = json.loads((self.state / "topics" / topic / "topic.json").read_text())
            write_topic(self.state, {**data, "project": projects.project_field(pid, projects.MEMBER)}, topic_id=topic)
        projects.update(self.state, self.pid_c, lambda record: record.update(state=projects.CANCELLED,
                                                                             state_reason=projects.DOWNGRADED))

    def test_a_lead_lists_searches_and_reads_its_own_projects_and_ordinary_topics_never_another_projects(self):
        from covey.app.butler import butler_topics
        from covey.core import projects

        self.projects_and_topics()
        with mock.patch.dict(os.environ, {projects.ENV: "1"}):
            # The butler sees every topic, another project's too.
            self.assertEqual(self.call("topics_search", clues=["SHARED7"])["data"]["total"], 4)
            self.assertIn("T2", self.call("topics_list", group="all")["text"])
            self.assertIn("别的专项私密结论", self.call("topic_read", topic="T2")["text"])
            with mock.patch.object(butler_topics, "lead_of", return_value=(self.pid_a, "来源专项A")):
                found = self.call("topics_search", clues=["SHARED7"])
                self.assertEqual(found["data"]["total"], 3)
                self.assertNotIn(self.other, found["text"])
                self.assertNotIn("别的专项私密结论", found["text"])
                for topic in (self.mine, self.former, self.plain):
                    self.assertIn(topic, found["text"])
                self.assertIn("不含其他无关专项的子话题", found["text"])

                listed = self.call("topics_list", group="all")
                self.assertEqual(listed["data"]["total"], 3)
                self.assertNotIn(self.other, listed["text"])
                self.assertIn("只含本专项和没归专项的话题", listed["text"])
                self.assertEqual(self.call("topics_list", group="all", query="别的专项")["data"]["total"], 0)

                for ref in ("T2", self.other):
                    with self.assertRaisesRegex(ValueError, "是专项「无关专项B」的话题"):
                        self.call("topic_read", topic=ref)
                for ref, said in (("T1", "本专项结论"), ("T3", "撤销后结论"), ("T4", "普通结论")):
                    self.assertIn(said, self.call("topic_read", topic=ref)["text"])
                with self.assertRaisesRegex(ValueError, "本专项自己的负责人话题"):
                    self.call("topic_read", topic=self.pid_a)

    def test_a_lead_does_not_see_another_projects_topic_in_an_open_group(self):
        """A registered open group's topic stays readable to a lead (read only) unless it is another project's."""
        from covey.app.butler import butler_topics
        from covey.core import projects

        self.projects_and_topics()
        group = "oc_open_group"
        self.topic("e5" * 16, 5, "群里的普通话题", ("群里问", "群里结论 GROUP9", None, "done"), chat=group)
        self.topic("f6" * 16, 6, "群里的别的专项话题", ("群里问", "群里别的专项 GROUP9", None, "done"), chat=group)
        projects.add_member(self.state, self.pid_b, "f6" * 16)
        data = json.loads((self.state / "topics" / ("f6" * 16) / "topic.json").read_text())
        write_topic(self.state, {**data, "project": projects.project_field(self.pid_b, projects.MEMBER)}, topic_id="f6" * 16)
        with mock.patch.dict(os.environ, {projects.ENV: "1"}), \
                mock.patch.object(butler_search, "readable_group_chats", return_value={group}), \
                mock.patch.object(butler_tools, "readable_group_chat", return_value=True), \
                mock.patch.object(butler_topics, "lead_of", return_value=(self.pid_a, "来源专项A")):
            found = self.call("topics_search", clues=["GROUP9"])
            self.assertEqual(found["data"]["total"], 1)
            self.assertIn("e5" * 16, found["text"])
            self.assertIn("群里结论", self.call("topic_read", topic="e5" * 16)["text"])
            with self.assertRaisesRegex(ValueError, "是专项「无关专项B」的话题"):
                self.call("topic_read", topic="f6" * 16)

    def linked_and_unfiled(self):
        """projects_and_topics, B's lead with a turn this project's handover went to (#650) and a private one (#502), and
        project X whose lead has a turn and no topic.json: X's project id."""
        from covey.app.butler import butler_asks
        from covey.core import projects

        self.projects_and_topics()
        lead_b = projects.lead_topic_id(CHAT, self.pid_b)
        write_job(self.state, "lead-b-priv", chat_id=CHAT, topic_id=lead_b, job_id=502, status="done",
                  user_text="B 私密指令", final_text="B 私密结论 PRIV502")
        write_job(self.state, "linked-b-1", chat_id=CHAT, topic_id=lead_b, job_id=650, message_id="main-linked-b-1",
                  status="done", verified_reply_authorized=True, user_text="转来的问题", final_text="关联答复 LINKED650")
        butler_asks.write_json(butler_asks.record_path(self.state, "a-to-b-ask"), {
            "job_key": "a-to-b-ask", "topic_id": projects.lead_topic_id(CHAT, self.pid_a), "chat_id": CHAT,
            "target": "butler", "state": "sent", "from_lead": True, "project_id": self.pid_a, "lifecycle": "done",
            "at": 0.0, "target_projects": [{"project_id": self.pid_b, "project_name": "无关专项B", "lead_topic_id": lead_b,
                                            "job_key": "linked-b-1", "phase": "done"}]})
        pid_x = "xx0000000x04"
        lead_x = projects.create(self.state, projects.new_record(chat_id=CHAT, name="没有话题文件的专项X",
                                                                 project_id=pid_x))[0]["lead_topic_id"]
        write_job(self.state, "lead-x-1", chat_id=CHAT, topic_id=lead_x, job_id=701, status="done",
                  user_text="X 私密指令", final_text="X 私密结论 UNLINKED701")
        return pid_x

    def test_a_lead_with_no_topic_json_shows_a_lead_nothing_unlinked(self):
        from covey.app.butler import butler_topics
        from covey.core import projects

        pid_x = self.linked_and_unfiled()
        with mock.patch.dict(os.environ, {projects.ENV: "1"}), \
                mock.patch.object(butler_topics, "lead_of", return_value=(self.pid_a, "来源专项A")):
            for ref in (pid_x, "没有话题文件的专项X"):
                with self.assertRaisesRegex(ValueError, "和本专项的转交没有关联"):
                    self.call("topic_read", topic=ref)

    def test_a_topic_json_that_cannot_be_read_now_opens_no_more_to_a_lead(self):
        """core/projects.py topic_project says None for a read that failed (a network disk's passing error): the project
        records say where the topic is, so another project's lead still shows only the turns this project's handover went
        to and another project's topic nothing; its own and ordinary topics read as before."""
        from covey.app.butler import butler_topics
        from covey.core import projects

        self.linked_and_unfiled()
        with mock.patch.dict(os.environ, {projects.ENV: "1"}), \
                mock.patch.object(butler_topics, "lead_of", return_value=(self.pid_a, "来源专项A")):
            with mock.patch.object(projects, "topic_project", return_value=None):
                read = self.call("topic_read", topic=self.pid_b, turns=5)
                self.assertIn("LINKED650", read["text"])
                self.assertNotIn("PRIV502", read["text"])
                self.assertTrue(read["data"].get("linked_lead"))
                with self.assertRaisesRegex(ValueError, "是专项「无关专项B」的话题"):
                    self.call("topic_read", topic="T2")
                with self.assertRaisesRegex(ValueError, "本专项自己的负责人话题"):
                    self.call("topic_read", topic=self.pid_a)
                for ref, said in (("T1", "本专项结论"), ("T3", "撤销后结论"), ("T4", "普通结论")):
                    self.assertIn(said, self.call("topic_read", topic=ref)["text"])

    def test_a_leads_list_and_search_read_the_project_records_once(self):
        """topics_list takes every lead and the other projects' topics from one pass over the records; topics_search
        decides which topics it searches once for the turns in jobs/ and the archived ones."""
        from types import SimpleNamespace

        from covey.app.butler import butler_topics
        from covey.core import projects

        self.projects_and_topics()
        with mock.patch.dict(os.environ, {projects.ENV: "1"}), \
                mock.patch.object(butler_topics, "lead_of", return_value=(self.pid_a, "来源专项A")):
            with mock.patch.object(projects, "records", wraps=projects.records) as records:
                self.assertEqual(self.call("topics_list", group="all")["data"]["total"], 3)
            self.assertEqual(records.call_count, 1)
            with mock.patch.object(job_archive, "max_job_id", return_value=1), \
                    mock.patch.object(turn_index, "older", return_value=SimpleNamespace(turns=[], missing="")), \
                    mock.patch.object(butler_search, "scope", wraps=butler_search.scope) as scope, \
                    mock.patch.object(projects, "records", wraps=projects.records) as records:
                self.assertEqual(self.call("topics_search", clues=["SHARED7"])["data"]["total"], 3)
            self.assertEqual((scope.call_count, records.call_count), (1, 1))


if __name__ == "__main__":
    unittest.main()
