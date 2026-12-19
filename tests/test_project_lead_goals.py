"""The lead answers for the project's goal (docs/projects.md 负责人对照目标跟进 and 分流的依据, COVEY_COLLAB=1; T634 包 D).

- L1: a 目标检查表 the lead keeps (core/project_checklist.py, project_checklist) and project_finish's gate on an item not met
  or a 协作 gap not dealt with: two topics say they are done while the baseline check of the goal is missing, the finish is
  refused naming it, the lead arranges it, and only then may it finish.
- L2: ordinary receipts that come close together wake the lead once, a start, a choice, a question or a gap at once, a
  consult's receipt never; a wake-up turn that read only results the owner was sent and consults' receipts does not retell
  them; a consult's tokens count in its project's budget once.
- M5: project_answer stands on grounds the Bridge checks: the lead's notes (待核对参考), a line voided, done, superseded or
  only for that once, a line with no origin and a made-up one are refused and the lead is told to escalate; the owner's own
  line that still holds, or his own message in the project, answers, and the grounds are on the answer and its row.

- 简报 (docs/projects.md 项目简报): the lead writes the project's background and the actions its goal is split into
  (core/project_actions.py, project_goal's ``background``, project_checklist's ``actions``), opens topics on an action or an
  item, and reads it as a short block of its pack; an action's state is read off its items and topics, never kept.

With COVEY_COLLAB off none of it changes anything: each part says so here, and the older tests of each part still pass."""
from __future__ import annotations

import copy
import json
import os
import shutil
import sys
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import make_job
from support.records import state_dir, write_job, write_topic
from support import legacy_memory

from covey.app.project import project_facts, project_lead, project_loop, triage as flow
from covey.core import butler, butler_mcp, butler_tool_specs, collab, collab_records, project_library, project_memory
from covey.core import projects, triage, turn_source
from covey.core.jobs import job_key
from covey.core.state import read_object, write_json
from covey.core.turn_words import RESULTS

from test_project_lead import CHAT, LEAD, LEAD_NAMES, NOW, PID, Case, ToolsCase, butler_topics_token
from test_project_loop import Loop
from test_project_triage import CHOICE, TOKEN, question

THREAD = "b" * 32
COLLAB = {turn_source.SWITCH: "1"}
# A 目标检查表 as project_checklist leaves it in the record (core/project_checklist.py): c1 not met, delivered by THREAD; c2 met
# while it needs c1.
CHECKLIST = {"items": [
    {"id": "c1", "criterion": "导出 2024 年账单", "topic": THREAD, "needs": [], "evidence": "", "gap": "", "state": "open",
     "at": NOW, "job": "lead-1"},
    {"id": "c2", "criterion": "对账一致", "topic": "", "needs": ["c1"], "evidence": "对账报告", "gap": "", "state": "done",
     "at": NOW, "job": "lead-1"}], "closed": {}, "next": "c3", "at": NOW, "job": "lead-1"}
TRIAGE = {triage.ENV: "1"}


def checklist():
    """core/project_checklist.py, imported where a test uses it (scripts/test_map.py prove runs this module on the code
    before it, where the other tests fail on what they check, not on an import)."""
    from covey.core import project_checklist
    return project_checklist


def actions():
    """core/project_actions.py, imported where a test uses it (see ``checklist``)."""
    from covey.core import project_actions
    return project_actions


def label_of(state, topic) -> str:
    return "T" + str(json.loads((Path(state) / "topics" / topic / "topic.json").read_text())["topic_number"])


class ChecklistTest(unittest.TestCase):
    """core/project_checklist.py on a record of its own: what an item is, what a change may do, the gaps, what is not met."""

    def setUp(self):
        self.pc = checklist()

    def test_items_get_ids_in_order_and_a_change_replaces_only_what_it_names(self):
        record = {"id": PID}
        touched = self.pc.apply(record, [{"criterion": "导出 2024 年账单"}, {"criterion": "对账一致", "needs": ["c1"]}],
                                          job="j1", now=NOW)
        self.assertEqual(touched, ["c1", "c2"])
        self.assertEqual([(item["id"], item["state"], item["needs"], item["job"]) for item in self.pc.items(record)],
                         [("c1", "open", [], "j1"), ("c2", "open", ["c1"], "j1")])
        self.pc.apply(record, [{"id": "c1", "state": "done", "evidence": "提交 abc1234"}], job="j2", now=NOW + 1)
        first, second = self.pc.items(record)
        self.assertEqual((first["state"], first["evidence"], first["criterion"], first["job"], second["state"]),
                         ("done", "提交 abc1234", "导出 2024 年账单", "j2", "open"))
        self.assertEqual(record["checklist"]["next"], "c3")
        self.assertTrue(self.pc.kept(record))
        self.assertFalse(self.pc.kept({"id": PID}))

    def test_what_does_not_fit_is_refused_and_nothing_changes(self):
        record = {"id": PID}
        self.pc.apply(record, [{"criterion": "导出"}], now=NOW)
        before = copy.deepcopy(record)
        for rows, words in (([{"id": "c1", "state": "done"}], "能核对的凭据"),
                            ([{"id": "c1", "state": "blocked"}], "要写卡在哪"),
                            ([{"id": "c1", "state": "dropped"}], "为什么不做了"),
                            ([{"id": "c9", "gap": "x"}], "没有条目 c9"),
                            ([{"criterion": "对账", "needs": ["c7"]}], "c7 不在检查表里"),
                            ([{"id": "c1", "needs": ["c1"]}], "不能依赖自己"),
                            ([{"gap": "没写标准"}], "要写 criterion"),
                            ([{"id": "c1", "state": "finished"}], "state 要是"),
                            ([{"criterion": f"第 {n} 条"} for n in range(self.pc.MAX_ITEMS)], "最多 20 条"),
                            ([{"criterion": "好的一条"}, {"id": "c1", "state": "done"}], "能核对的凭据")):
            with self.subTest(words=words), self.assertRaisesRegex(ValueError, words):
                self.pc.apply(record, rows, now=NOW + 1)
            self.assertEqual(record, before)  # The good row of a refused call is not written either.

    def test_an_item_turned_done_names_something_a_reader_can_check(self):
        """A lead marked items met on "已完成" and the project finished with the work not done: an item that turns done names
        a commit, a file or path, a topic, its turn or a merge request, the owner's word or a link, a test, a measured result,
        or when the owner said it. Words that only say it is done are refused and nothing is written."""
        record = {"id": PID}
        self.pc.apply(record, [{"criterion": "导出"}], now=NOW)
        before = copy.deepcopy(record)
        for vague in ("已完成", "改好了", "OK", "done", "Done.", "测试通过", "单测全过", "已上线，烟测正常", "见报告", "同 c3",
                      "话题交付了，已核对检查点", "3 个话题都做完了", "做了 3 条", "done/ok", "e.g. 都好了", "100%完成",
                      "进度 100% 已搞定", "2026/12/15 改好了", "有报错已修"):
            with self.subTest(vague=vague), self.assertRaisesRegex(ValueError, "c1 标 done 的 evidence 要带至少一项能核对的凭据"):
                self.pc.apply(record, [{"id": "c1", "state": "done", "evidence": vague}], now=NOW + 1)
            self.assertEqual(record, before)
        for proof in ("提交 94e5a91d", "commit 0a7119e", "r1/report.md", "/absolute/runs/x/", "T1272 交付，审查话题放行",
                      "#11486 检查点自检", "MR !574 已合入", "ask:f1ddaf6ddb48d0ae", "https://example.com/doc",
                      "test_project_lead_goals 全过", "全量 5380 项过", "18/18 单测通过", "127 passed", "首屏快了 82.3%",
                      "升到第 279 代", "spec 共 619 行", "用户 12-11 12:31 确认", "用户 12 月 11 日 12:31 确认",
                      "用户 12 月 15 号 14:20 确认", "全量 5380 个单测通过", "新增 12 条回归用例全过", "pyflakes 0 告警",
                      "健康检查返回 200", "HTTP 200 正常", "验收截图.png 已核对", "P99 从 1.2s 降到 0.4s", "包从 820 KB 降到 312 KB"):
            with self.subTest(proof=proof):
                self.assertTrue(self.pc.checkable(proof))
                done = copy.deepcopy(record)
                self.pc.apply(done, [{"id": "c1", "state": "done", "evidence": proof}], now=NOW + 1)
                self.assertEqual(self.pc.items(done)[0]["state"], "done")

    def test_a_long_run_of_digits_or_letters_is_read_in_linear_time(self):
        """``checkable`` is public and does not cut what it is given (``apply`` reads 200 characters): each form is tried only
        where a run of its characters begins. Tried from each digit again, 8,000 digits took seconds and 50,000 never ended."""
        for text in ("1" * 8000, "a" * 8000, "a" * 4000 + "/" + "a" * 4000, "中" * 8000, "1." * 4000):
            with self.subTest(head=text[:2], size=len(text)):
                started = time.perf_counter()
                self.assertFalse(self.pc.checkable(text))
                self.assertLess(time.perf_counter() - started, 1.0)

    def test_an_item_done_before_keeps_its_evidence_until_it_is_rewritten(self):
        """Like a drop from before: an item done on words written before they were checked is left as it is when the lead
        changes something else of it; new evidence, or turning it done again, is checked."""
        record = {"id": PID, "checklist": copy.deepcopy(CHECKLIST)}  # c2 is done on "对账报告".
        self.pc.apply(record, [{"id": "c2", "title": "对账", "gap": "补一张截图"}], now=NOW + 1)
        self.assertEqual(self.pc.items(record)[1]["evidence"], "对账报告")
        with self.assertRaisesRegex(ValueError, "c2 标 done 的 evidence 要带至少一项能核对的凭据"):
            self.pc.apply(record, [{"id": "c2", "evidence": "对账报告补齐了"}], now=NOW + 2)
        self.pc.apply(record, [{"id": "c2", "state": "open"}], now=NOW + 3)
        with self.assertRaisesRegex(ValueError, "c2 标 done 的 evidence"):
            self.pc.apply(record, [{"id": "c2", "state": "done"}], now=NOW + 4)
        self.pc.apply(record, [{"id": "c2", "state": "done", "evidence": "对账报告 r2/reconcile.md"}], now=NOW + 5)
        self.assertEqual(self.pc.items(record)[1]["state"], "done")

    def test_only_the_items_not_met_count_against_the_limit_and_the_whole_list_has_a_ceiling(self):
        """W2-C: twenty items done leave room for twenty more not met; the 21st not met is refused. Past MAX_TOTAL in all the
        oldest met make room (``test_past_the_ceiling_...``); only when none can is the call refused, and then it writes nothing."""
        record = {"id": PID}
        self.pc.apply(record, [{"criterion": f"做完的 {n}", "state": "done", "evidence": f"提交 {n:07x}"}
                               for n in range(self.pc.MAX_ITEMS)], now=NOW)
        self.pc.apply(record, [{"criterion": f"没做的 {n}"} for n in range(self.pc.MAX_ITEMS)], now=NOW + 1)
        self.assertEqual(len(self.pc.items(record)), 2 * self.pc.MAX_ITEMS)
        with self.assertRaisesRegex(ValueError, "没满足的条目最多 20 条，这次会有 21 条"):
            self.pc.apply(record, [{"criterion": "再一条"}], now=NOW + 2)
        record = {"id": PID}
        self.pc.apply(record, [{"criterion": f"第 {n} 条", "state": "done", "evidence": "x.md"} for n in range(self.pc.MAX_TOTAL)],
                      now=NOW)
        before = copy.deepcopy(record)
        # Every item met is touched by the call itself: none may go, so the 301st is refused.
        with self.assertRaisesRegex(ValueError, f"一共最多 {self.pc.MAX_TOTAL} 条，这次会有 {self.pc.MAX_TOTAL + 1} 条，"
                                                "做完了又没被等着的旧条目只能挪走 0 条"):
            self.pc.apply(record, [*({"id": item["id"]} for item in self.pc.items(record)),
                                   {"criterion": "多一条", "state": "done", "evidence": "x.md"}], now=NOW + 1)
        self.assertEqual(record, before)

    def test_past_the_ceiling_the_oldest_done_items_no_open_item_waits_on_move_to_the_archive(self):
        """A long project's checklist reaches MAX_TOTAL: the oldest done items (by when they were done) that no item not met waits
        on and the call does not touch leave the record, counted and held for the archive; a dropped one stays (what the owner
        let go is named at the finish); their ids are not given again and read back as ``archived``, which a ``needs`` may
        still name."""
        pc, record = self.pc, {"id": PID}
        total = pc.MAX_TOTAL

        def row(n):
            if n == 2:
                return {"criterion": f"第 {n} 条"}
            if n == 3:
                return {"criterion": f"第 {n} 条", "state": "dropped", "gap": "用户说不做了"}
            return {"criterion": f"第 {n} 条", "state": "done", "evidence": f"提交 {n:07x}"}
        pc.apply(record, [row(n) for n in range(1, total - 1)], now=NOW)  # c1..c298: c2 open, c3 dropped, the rest done.
        pc.apply(record, [{"criterion": "等 c1", "needs": ["c1"]}], now=NOW + 1)  # c299 waits on c1.
        pc.apply(record, [{"id": "c2", "state": "done", "evidence": "提交 abc1234"}], now=NOW + 5)  # c2 done later than the rest.
        pc.apply(record, [{"criterion": "第 300 条"}], now=NOW + 6)
        self.assertEqual((len(pc.items(record)), pc.archived(record), pc.archived_count(record)), (total, frozenset(), 0))
        self.assertFalse({"archived", "archiving"} & set(record["checklist"]))  # Nothing moved: the record as before.
        self.assertEqual(pc.apply(record, [{"criterion": "新一条"}, {"criterion": "再一条"}], now=NOW + 7), [f"c{total + 1}", f"c{total + 2}"])
        ids = [item["id"] for item in pc.items(record)]
        # c1 is waited on, c2 was done last, c3 was let go: c4 and c5 go, the oldest done (same time, then the order written).
        self.assertEqual((len(ids), ids[:4], ids[-2:]), (total, ["c1", "c2", "c3", "c6"], [f"c{total + 1}", f"c{total + 2}"]))
        field = record["checklist"]
        self.assertEqual((field["archived"], field["next"], pc.archived(record)), (2, f"c{total + 3}", frozenset({"c4", "c5"})))
        self.assertEqual(pc.archived_count(record), 2)
        self.assertEqual([(row["id"], row["state"], row["archived_at"], row["done_at"]) for row in field["archiving"]],
                         [("c4", "done", NOW + 7, NOW), ("c5", "done", NOW + 7, NOW)])
        # c299 met: c1 waits for nobody now and is the oldest done; c299 itself is touched by the call and stays.
        pc.apply(record, [{"id": "c299", "state": "done", "evidence": "提交 abc1234"}, {"criterion": "第三条"}], now=NOW + 8)
        self.assertEqual((record["checklist"]["archived"], pc.archived(record)), (3, frozenset({"c1", "c4", "c5"})))
        self.assertEqual([row["id"] for row in record["checklist"]["archiving"]], ["c4", "c5", "c1"])  # Still waiting for the file.
        self.assertIn("c299", [item["id"] for item in pc.items(record)])
        # An item archived was done: a ``needs`` naming it is taken; an id never given out is not.
        pc.apply(record, [{"id": "c300", "needs": ["c4"]}], now=NOW + 9)
        with self.assertRaisesRegex(ValueError, "依赖的 c999 不在检查表里"):
            pc.apply(record, [{"id": "c300", "needs": ["c999"]}], now=NOW + 10)
        self.assertEqual(pc.conflicts(record), [])
        # Only dropped ones left to go besides what is waited on or touched: the call is refused.
        everything = [{"id": item["id"]} for item in pc.items(record) if item["state"] == "done"]
        with self.assertRaisesRegex(ValueError, "做完了又没被等着的旧条目只能挪走 0 条"):
            pc.apply(record, [*everything, {"criterion": "挤不下"}], now=NOW + 11)

    def test_the_items_moved_out_are_appended_to_the_archive_beside_the_record_and_leave_it(self):
        state = state_dir(self)
        record = projects.create(state, projects.new_record(chat_id="oc_x", name="长专项", goal="目标", project_id=PID, now=NOW))[0]
        self.assertEqual(self.pc.flush_archive(state, PID, record), [])  # Nothing waits: no file.
        self.assertFalse(self.pc.archive_path(state, PID).exists())

        def change(data):
            self.pc.apply(data, [{"criterion": f"第 {n} 条", "state": "done", "evidence": "x.md"} for n in range(self.pc.MAX_TOTAL)],
                          now=NOW)
            self.pc.apply(data, [{"criterion": "第 301 条"}], now=NOW + 1)
        record = projects.update(state, PID, change)
        updated = record["updated_at"]
        self.assertEqual(self.pc.flush_archive(state, PID, record), ["c1"])
        lines = self.pc.archive_path(state, PID).read_text(encoding="utf-8").splitlines()
        self.assertEqual([(row["id"], row["criterion"], row["archived_at"]) for row in map(json.loads, lines)], [("c1", "第 0 条", NOW + 1)])
        record = projects.read_record(state, PID)
        self.assertNotIn("archiving", record["checklist"])
        self.assertEqual((record["checklist"]["archived"], record["updated_at"]), (1, updated))  # Bookkeeping: the time stays.
        self.assertEqual(self.pc.archived(record), frozenset({"c1"}))
        # Appended, never rewritten: the next one goes below it.
        record = projects.update(state, PID, lambda data: self.pc.apply(data, [{"criterion": "第 302 条"}], now=NOW + 2))
        self.assertEqual(self.pc.flush_archive(state, PID, record), ["c2"])
        self.assertEqual([json.loads(line)["id"] for line in self.pc.archive_path(state, PID).read_text(encoding="utf-8").splitlines()],
                         ["c1", "c2"])

    def test_a_flush_appends_under_the_archives_own_lock_and_writes_the_record_after_letting_it_go(self):
        """Two of the lead's tool calls run in two threads: their appends to one project's archive file go one at a time
        (lines interleaved on a network disk would spoil it for good), and the record is not written under that lock."""
        from covey.core import locks
        state = state_dir(self)
        projects.create(state, projects.new_record(chat_id="oc_x", name="长专项", goal="目标", project_id=PID, now=NOW))

        def change(data):
            self.pc.apply(data, [{"criterion": f"第 {n} 条", "state": "done", "evidence": "x.md"} for n in range(self.pc.MAX_TOTAL)],
                          now=NOW)
            self.pc.apply(data, [{"criterion": "第 301 条"}], now=NOW + 1)
        record = projects.update(state, PID, change)
        path = self.pc.archive_path(state, PID)
        lock = locks.resource_lock(self.pc.ARCHIVE_LOCK, str(path))
        free = []
        update = projects.update

        def watched(*args, **kwargs):
            probe = threading.Thread(target=lambda: free.append(lock.acquire(blocking=False) and (lock.release() or True)))
            probe.start()
            probe.join(5)
            return update(*args, **kwargs)
        found = []
        with mock.patch.object(projects, "update", side_effect=watched):
            with lock:  # Another flush of the same project is appending.
                flusher = threading.Thread(target=lambda: found.append(self.pc.flush_archive(state, PID, record)))
                flusher.start()
                flusher.join(0.3)
                self.assertTrue(flusher.is_alive())
                self.assertFalse(path.exists())  # It waits for the lock before it writes a byte.
            flusher.join(5)
        self.assertEqual((found, free), ([["c1"]], [True]))  # Written once the lock was let go; the record after it was free.
        self.assertEqual([json.loads(line)["id"] for line in path.read_text(encoding="utf-8").splitlines()], ["c1"])
        self.assertNotIn("archiving", projects.read_record(state, PID)["checklist"])

    def test_an_item_turned_dropped_names_one_of_the_owners_words_the_bridge_found(self):
        """W2-C: ``bases`` (what the lead's tool checked) holds the owner's words; a drop names one of them in its evidence. One
        dropped before is left alone when it is changed again; with ``bases`` None (no tool) nothing is checked."""
        self.assertEqual(self.pc.bases_of("用户说不做了，依据msg:om_abc1、ask:0123abcd；ask:pause-1700000000 x:no"),
                         ["msg:om_abc1", "ask:0123abcd", "ask:pause-1700000000"])
        record = {"id": PID}
        self.pc.apply(record, [{"criterion": "导出"}, {"criterion": "旧格式", "state": "dropped", "gap": "用户说不要了"}], now=NOW)
        for evidence in ("", "用户说过", "msg:om_other"):
            with self.subTest(evidence=evidence), self.assertRaisesRegex(ValueError, "c1 标 dropped 要带用户的依据"):
                self.pc.apply(record, [{"id": "c1", "state": "dropped", "gap": "用户说不做", "evidence": evidence}],
                              bases={"msg:om_said"}, now=NOW + 1)
        self.assertEqual(self.pc.items(record)[0]["state"], "open")
        self.pc.apply(record, [{"id": "c1", "state": "dropped", "gap": "用户说不做", "evidence": "msg:om_said"}],
                      bases={"msg:om_said"}, now=NOW + 2)
        self.assertEqual(self.pc.items(record)[0]["state"], "dropped")
        # Dropped before (c2, with no basis at all): a later change of its words is not checked again.
        self.pc.apply(record, [{"id": "c2", "gap": "用户说这期不要了"}], bases=set(), now=NOW + 3)
        self.pc.apply(record, [{"criterion": "新的", "state": "dropped", "gap": "用户说不做", "evidence": "ask:0123abcd"}],
                      bases={"ask:0123abcd"}, now=NOW + 4)
        self.assertEqual([item["state"] for item in self.pc.items(record)], ["dropped", "dropped", "dropped"])

    def test_a_gap_is_a_collab_gap_receipt_until_it_is_closed_with_how(self):
        receipts = [{"id": "0001-aa", "kind": collab.RECEIPT_GAP, "thread": THREAD, "text": "缺原版基线数据", "at": NOW},
                    {"id": "0002-bb", "kind": "thread_end", "text": "T41 做完了", "at": NOW},
                    {"id": "0003-cc", "kind": collab.RECEIPT_GAP, "thread": THREAD, "text": "两份结果冲突", "at": NOW + 1}]
        record = {"id": PID}
        gaps = self.pc.gaps(record, receipts)
        self.assertEqual([gap["text"] for gap in gaps], ["缺原版基线数据", "两份结果冲突"])
        gap = gaps[0]["id"]
        self.assertRegex(gap, r"^g[0-9a-f]{6}$")
        self.assertEqual(gap, self.pc.gap_id("0001-aa"))
        with self.assertRaisesRegex(ValueError, "要写 how"):
            self.pc.apply(record, close=[{"gap": gap}], receipts=receipts, now=NOW)
        with self.assertRaisesRegex(ValueError, "没有没处理的缺口 g000000"):
            self.pc.apply(record, close=[{"gap": "g000000", "how": "补了"}], receipts=receipts, now=NOW)
        self.assertEqual(self.pc.apply(record, close=[{"gap": gap, "how": "T7 补了基线，提交 d4e5"}], receipts=receipts,
                                                 now=NOW), [gap])
        self.assertEqual([row["text"] for row in self.pc.gaps(record, receipts)], ["两份结果冲突"])
        self.assertEqual(record["checklist"]["closed"][gap]["how"], "T7 补了基线，提交 d4e5")
        items, left = self.pc.unmet(record, receipts)
        self.assertEqual((items, [row["id"] for row in left]), ([], [self.pc.gap_id("0003-cc")]))

    def test_an_item_met_while_what_it_needs_is_not_is_a_conflict_and_what_is_not_met_is_listed(self):
        record = {"id": PID}
        self.pc.apply(record, [{"criterion": "原版基线"},
                                         {"criterion": "对比报告", "needs": ["c1"], "state": "done", "evidence": "报告 r1/report.md"},
                                         {"criterion": "旧格式", "state": "dropped", "gap": "用户说不要了"}], now=NOW)
        [(item, waiting)] = self.pc.conflicts(record)
        self.assertEqual((item["id"], waiting), ("c2", ["c1"]))
        self.assertEqual([row["id"] for row in self.pc.unmet(record, [])[0]], ["c1"])  # dropped counts as met.

    def test_a_record_without_one_or_with_bad_rows_reads_what_it_can(self):
        self.assertEqual(self.pc.items({}), [])
        rows = [{"id": "x1", "criterion": "不是我们的 id"}, {"id": "c1"}, "c2", {"id": "c3", "criterion": "好", "state": "weird",
                                                                               "needs": ["c1", 7, "zz"]}]
        [item] = self.pc.items({"checklist": {"items": rows}})
        self.assertEqual((item["id"], item["state"], item["needs"]), ("c3", "open", ["c1"]))


class ChecklistItemTest(unittest.TestCase):
    """The newer fields of an item (title, waiting_on, done_at, topics) and what is read off ``needs`` and the fields
    (core/project_checklist.py): the same on a record from before, which has none of them."""

    def setUp(self):
        self.pc = checklist()

    def test_waiting_since_starts_when_the_next_step_turns_the_owners_and_stays_through_rewrites_until_it_is_not(self):
        record = {"id": PID}
        self.pc.apply(record, [{"criterion": "合入主干"}], now=NOW)
        self.assertEqual(self.pc.items(record)[0]["waiting_since"], 0)
        self.assertNotIn("waiting_since", record["checklist"]["items"][0])  # Not kept for an item that has none.
        self.pc.apply(record, [{"id": "c1", "waiting_on": "owner", "gap": "去 T586 说 !248 要改哪里"}], now=NOW + 10)
        self.assertEqual(self.pc.items(record)[0]["waiting_since"], NOW + 10)
        # The lead rewrites the gap: the owner has waited since the first time, not since the rewrite.
        self.pc.apply(record, [{"id": "c1", "gap": "去 T586 说 !248 要改哪里；双审结果也看一眼"}], now=NOW + 99)
        item = self.pc.items(record)[0]
        self.assertEqual((item["waiting_since"], item["at"]), (NOW + 10, NOW + 99))
        self.pc.apply(record, [{"id": "c1", "waiting_on": "none"}], now=NOW + 120)
        self.assertEqual(self.pc.items(record)[0]["waiting_since"], 0)
        # Read off the gap's words (no waiting_on written) counts the same; met is nobody's.
        self.pc.apply(record, [{"criterion": "验收", "gap": "只差用户试玩"}], now=NOW + 130)
        self.assertEqual(self.pc.items(record)[1]["waiting_since"], NOW + 130)
        self.pc.apply(record, [{"id": "c2", "state": "done", "evidence": "用户 12-01 08:04 试过了"}], now=NOW + 140)
        self.assertEqual(self.pc.items(record)[1]["waiting_since"], 0)

    def test_an_item_already_the_owners_before_waiting_since_was_kept_counts_from_when_it_was_last_written(self):
        record = {"id": PID, "checklist": {"items": [{"id": "c1", "criterion": "合入主干", "waiting_on": "owner",
                                                      "gap": "去 T586 说改哪里", "state": "open", "at": NOW, "job": "k"}],
                                           "next": "c2"}}
        self.pc.apply(record, [{"id": "c1", "gap": "去 T586 说改哪里，再看一眼文档"}], now=NOW + 50)
        self.assertEqual(self.pc.items(record)[0]["waiting_since"], NOW)

    def test_done_at_is_written_when_an_item_turns_done_kept_while_it_stays_and_cleared_when_it_turns_back(self):
        record = {"id": PID}
        self.pc.apply(record, [{"criterion": "导出"}, {"criterion": "对账", "state": "done", "evidence": "报告 r1/report.md"}], now=NOW)
        first, second = self.pc.items(record)
        self.assertEqual((first["done_at"], second["done_at"]), (0, NOW))
        self.assertNotIn("done_at", record["checklist"]["items"][0])  # Not kept for an item that has none.
        self.pc.apply(record, [{"id": "c1", "state": "done", "evidence": "提交 abc1234"}], now=NOW + 5)
        self.pc.apply(record, [{"id": "c1", "gap": "补一句"}, {"id": "c2", "evidence": "新报告 r2/report.md"}], now=NOW + 9)
        first, second = self.pc.items(record)
        self.assertEqual((first["done_at"], first["at"], second["done_at"], second["at"]), (NOW + 5, NOW + 9, NOW, NOW + 9))
        self.pc.apply(record, [{"id": "c1", "state": "open"}, {"id": "c2", "state": "dropped", "gap": "用户说不要了"}], now=NOW + 20)
        self.assertEqual([item["done_at"] for item in self.pc.items(record)], [0, 0])
        self.assertFalse(any("done_at" in row for row in record["checklist"]["items"]))

    def test_waiting_on_is_the_owner_or_not_and_the_owner_needs_a_gap_to_say_what_he_is_to_do(self):
        record = {"id": PID}
        self.pc.apply(record, [{"criterion": "上线", "gap": "只差用户点头"}, {"criterion": "对账"}], now=NOW)
        before = copy.deepcopy(record)
        for rows, words in (([{"id": "c1", "waiting_on": "me"}], "waiting_on 要是 owner"),
                            ([{"id": "c2", "waiting_on": "owner"}], "要在 gap 里写要用户做什么")):
            with self.subTest(words=words), self.assertRaisesRegex(ValueError, words):
                self.pc.apply(record, rows, now=NOW + 1)
            self.assertEqual(record, before)
        first, second = self.pc.items(record)
        self.assertEqual((first["waiting_on"], self.pc.owners(first)), (None, (True, True)))  # Not written: the gap's words are read.
        self.assertEqual(self.pc.owners(second), (False, False))
        self.pc.apply(record, [{"id": "c1", "waiting_on": ""}, {"id": "c2", "waiting_on": "owner", "gap": "要用户给账号"}], now=NOW + 2)
        first, second = self.pc.items(record)
        self.assertEqual((self.pc.owners(first), self.pc.owners(second)), ((False, False), (True, False)))  # Written: not guessed.
        self.assertEqual(record["checklist"]["items"][0]["waiting_on"], "")  # '' is written: it says not the owner's.
        self.pc.apply(record, [{"criterion": "迁移", "waiting_on": "none"}], now=NOW + 2)  # What the tool says now (T839).
        self.assertEqual((record["checklist"]["items"][2]["waiting_on"], self.pc.owners(self.pc.items(record)[2])), ("", (False, False)))
        self.pc.apply(record, [{"id": "c2", "state": "done", "evidence": "账号给了 msg:om_account"}], now=NOW + 3)
        self.assertEqual(self.pc.owners(self.pc.items(record)[1]), (False, False))  # Met: nobody's.

    def test_a_gap_read_as_the_owners_says_用户_or_主人_as_gaps_written_before_the_rename_do(self):
        """The lead now calls the owner 用户; gaps it wrote before say 主人. With no ``waiting_on`` written both are his next
        step, the same as the web page's progressData.ts OWNER_GAP reads them (web/scripts/progress.test.mjs)."""
        cases = (("只差用户点头", True), ("等用户试玩", True), ("要用户在话题卡点换配置", True), ("需要用户拍板", True),
                 ("只差主人点头", True), ("等主人试玩", True), ("要主人在话题卡点换配置", True), ("需要主人拍板", True),
                 ("用户说不要了", False), ("主人 11-25 定排进下一批", False), ("等外部接口", False), ("", False))
        for gap, his in cases:
            with self.subTest(gap=gap):
                record = {"id": PID}
                self.pc.apply(record, [{"criterion": "上线", "gap": gap}], now=NOW)
                item = self.pc.items(record)[0]
                self.assertEqual(self.pc.owners(item), (his, his))
                self.assertEqual(self.pc.column(item, {item["id"]: item}), "owner" if his else "next")

    def test_a_title_is_cut_and_topics_are_a_group_beside_the_main_topic_replaced_whole(self):
        record = {"id": PID}
        self.pc.apply(record, [{"criterion": "导出", "title": "标" * 30, "topic": "t1", "topics": ["t2", "t3", "t2", ""]}], now=NOW)
        [item] = self.pc.items(record)
        self.assertEqual((item["title"], item["topics"], self.pc.topics_of(item)), ("标" * 24, ["t2", "t3"], ["t1", "t2", "t3"]))
        self.pc.apply(record, [{"id": "c1", "topics": ["t1", "t4"]}], now=NOW + 1)
        [item] = self.pc.items(record)
        self.assertEqual((item["topics"], self.pc.topics_of(item)), (["t1", "t4"], ["t1", "t4"]))  # The main one counts once.
        self.pc.apply(record, [{"id": "c1", "topics": []}], now=NOW + 2)
        self.assertEqual(self.pc.items(record)[0]["topics"], [])
        self.assertNotIn("topics", record["checklist"]["items"][0])
        before = copy.deepcopy(record)
        with self.assertRaisesRegex(ValueError, "c1 的 topics 最多 6 个"):
            self.pc.apply(record, [{"id": "c1", "topics": [f"t{n}" for n in range(7)]}], now=NOW + 3)
        self.assertEqual(record, before)
        self.assertEqual(self.pc.topics_of({"topic": "", "topics": []}), [])

    def test_a_new_item_must_have_a_short_title_when_the_tool_asks_and_a_long_one_is_taken_and_named(self):
        """T1003: the lead's tool asks a new item for a short title (``titled``); a long one is taken, to be cut, not refused."""
        record = {"id": PID}
        for rows in ([{"criterion": "导出"}], [{"criterion": "导出", "title": "  "}]):
            with self.subTest(rows=rows), self.assertRaisesRegex(ValueError, "新加的条目要写 title（不超过 14 字的短标题"):
                self.pc.apply(record, rows, titled=True, now=NOW)
        self.assertEqual(record, {"id": PID})  # Nothing written.
        long = "导出 2024 年全部账单并核对金额"
        self.pc.apply(record, [{"criterion": "导出", "title": long}, {"criterion": "对账", "title": "对账"}], titled=True, now=NOW)
        entries = self.pc.items(record)
        self.assertEqual([item["title"] for item in entries], [long, "对账"])  # Within what the record keeps: as written.
        self.assertEqual((self.pc.long_titles(entries), self.pc.long_titles(entries, ["c2"]), self.pc.untitled(entries)),
                         (["c1"], [], []))
        # An item from before with no title is changed as before; its title, once given, is not cleared.
        kept = {"id": PID, "checklist": copy.deepcopy(CHECKLIST)}
        self.assertEqual(self.pc.untitled(self.pc.items(kept)), ["c1", "c2"])
        self.pc.apply(kept, [{"id": "c1", "gap": "等 T41 重跑"}], titled=True, now=NOW + 1)
        self.pc.apply(kept, [{"id": "c1", "title": "导出账单"}], titled=True, now=NOW + 2)
        self.assertEqual(self.pc.untitled(self.pc.items(kept)), ["c2"])
        before = copy.deepcopy(kept)
        with self.assertRaisesRegex(ValueError, "c1 的 title 不能清空"):
            self.pc.apply(kept, [{"id": "c1", "title": ""}], titled=True, now=NOW + 3)
        self.assertEqual(kept, before)
        # Not asked (the record's own callers before): as it was.
        self.pc.apply(kept, [{"criterion": "上线"}, {"id": "c1", "title": ""}], now=NOW + 4)
        self.assertEqual(self.pc.untitled(self.pc.items(kept)), ["c1", "c2", "c3"])

    def test_a_record_from_before_reads_with_none_of_them_and_is_written_back_as_it_was(self):
        old = {"id": "c1", "criterion": "导出", "topic": "t1", "needs": [], "evidence": "", "gap": "", "state": "open", "at": NOW, "job": "j"}
        record = {"id": PID, "checklist": {"items": [old], "closed": {}, "next": "c2", "at": NOW, "job": "j"}}
        [item] = self.pc.items(record)
        self.assertEqual((item["title"], item["waiting_on"], item["done_at"], item["topics"]), ("", None, 0, []))
        self.pc.apply(record, [{"criterion": "对账"}], now=NOW + 1)
        self.assertEqual(record["checklist"]["items"][0], old)
        self.assertEqual(set(record["checklist"]["items"][1]), set(old))

    def test_what_waits_on_an_item_directly_is_read_from_needs(self):
        record = {"id": PID}
        self.pc.apply(record, [{"criterion": "A"}, {"criterion": "B", "needs": ["c1"]}, {"criterion": "C", "needs": ["c1", "c4"]},
                               {"criterion": "D"}, {"criterion": "E", "needs": ["c1"], "state": "done", "evidence": "x.md"},
                               {"criterion": "F", "needs": ["c2"]}], now=NOW)
        entries = self.pc.items(record)
        self.assertEqual(self.pc.rev(entries)["c1"], ["c2", "c3", "c5"])
        # c5 is met already and c6 lies further on (it waits on c2): only c2 and c3 begin or wait for what c1 gives.
        self.assertEqual(self.pc.unlocks(entries, ["c1"]), [("c2", []), ("c3", ["c4"])])
        self.assertEqual(self.pc.unlocks(entries, ["c1", "c4"]), [("c2", []), ("c3", [])])
        self.assertEqual(self.pc.unlocks(entries, ["c6"]), [])

    def test_the_column_an_item_is_in_and_the_count_of_each(self):
        record = {"id": PID}
        self.pc.apply(record, [
            {"criterion": "A", "state": "done", "evidence": "x.md"},
            {"criterion": "B", "gap": "只差用户点头"},
            {"criterion": "C", "gap": "只差用户点头", "waiting_on": "", "topic": "t1"},
            {"criterion": "D", "needs": ["c5"]},
            {"criterion": "E", "topics": ["t2"]},
            {"criterion": "F", "state": "blocked", "gap": "卡着", "topic": "t1"},
            {"criterion": "G"},
            {"criterion": "H", "state": "dropped", "gap": "用户说不要了"}], now=NOW)
        entries = self.pc.items(record)
        by_id = {item["id"]: item for item in entries}
        self.assertEqual([self.pc.column(item, by_id) for item in entries],
                         ["done", "owner", "doing", "next", "doing", "next", "next", "done"])


class ActionsTest(unittest.TestCase):
    """core/project_actions.py on a record of its own: what an action is, what a change may do, the state read off its items
    and topics, the topics no item names."""

    def setUp(self):
        self.pa, self.pc = actions(), checklist()
        self.record = {"id": PID, "threads": ["t1", "t2", "t3"]}
        self.pc.apply(self.record, [{"criterion": "导出", "topic": "t1"}, {"criterion": "对账", "needs": ["c1"], "topic": "t2"},
                                    {"criterion": "上线"}], now=NOW)

    def test_actions_get_ids_in_order_and_a_change_replaces_only_what_it_names_and_its_groups_whole(self):
        touched = self.pa.apply(self.record, [{"title": "导出和对账", "note": "在做", "items": ["c1", "c2"], "topics": ["t1"]},
                                              {"title": "上线"}], job="j1", now=NOW)
        self.assertEqual(touched, ["a1", "a2"])
        first, second = self.pa.items(self.record)
        self.assertEqual((first["id"], first["title"], first["note"], first["items"], first["topics"], first["state"], first["job"]),
                         ("a1", "导出和对账", "在做", ["c1", "c2"], ["t1"], "open", "j1"))
        self.assertEqual((second["items"], second["topics"], second["note"]), ([], [], ""))
        self.assertEqual(self.record["actions"]["next"], "a3")
        self.pa.apply(self.record, [{"id": "a1", "note": "做完了"}], job="j2", now=NOW + 1)
        first = self.pa.items(self.record)[0]
        self.assertEqual((first["note"], first["items"], first["topics"], first["title"], first["at"], first["job"]),
                         ("做完了", ["c1", "c2"], ["t1"], "导出和对账", NOW + 1, "j2"))
        self.pa.apply(self.record, [{"id": "a1", "items": ["c2"], "topics": ["t2", "t3"]}], now=NOW + 2)
        first = self.pa.items(self.record)[0]
        self.assertEqual((first["items"], first["topics"]), (["c2"], ["t2", "t3"]))  # The group is replaced, not added to.
        self.assertTrue(self.pa.kept(self.record))
        self.assertFalse(self.pa.kept({"id": PID}))
        self.pa.apply(self.record, [{"id": "a1", "title": "标" * 40, "note": "写" * 100}], now=NOW + 3)
        first = self.pa.items(self.record)[0]
        self.assertEqual((len(first["title"]), len(first["note"])), (self.pa.TITLE, self.pa.NOTE))

    def test_what_does_not_fit_is_refused_and_nothing_changes(self):
        self.pa.apply(self.record, [{"title": "导出", "items": ["c1"]}], now=NOW)
        before = copy.deepcopy(self.record)
        for rows, words in (([{"note": "没有名字"}], "新加的动作要写 title"),
                            ([{"id": "a9", "note": "x"}], "没有动作 a9"),
                            ([{"title": "对账", "items": ["c1", "c7"]}], "条目 c7 不在目标检查表里"),
                            ([{"title": "对账", "topics": ["t9"]}], "不是这个专项的话题"),
                            ([{"id": "a1", "state": "finished"}], "state 要是 open、dropped 之一"),
                            ([{"id": "a1", "title": ""}], "title 不能为空"),
                            (["a1"], "要是一个对象"),
                            ([{"title": f"第 {n} 个"} for n in range(self.pa.MAX_OPEN)], "最多 10 个"),
                            ([{"title": "好的一个"}, {"id": "a9"}], "没有动作 a9")):
            with self.subTest(words=words), self.assertRaisesRegex(ValueError, words):
                self.pa.apply(self.record, rows, now=NOW + 1)
            self.assertEqual(self.record, before)  # The good row of a refused call is not written either.

    def test_only_the_actions_not_done_count_against_the_limit_and_a_done_one_needs_no_drop(self):
        """A long project goes on taking new work: an action whose items are all met is done and leaves room, so the lead
        does not drop what was delivered to make room (the 简报 kept that apart from what the owner let go)."""
        pa, pc = self.pa, self.pc
        pa.apply(self.record, [{"title": f"第 {n} 个", "items": ["c1"]} for n in range(1, pa.MAX_OPEN + 1)], now=NOW)
        with self.assertRaisesRegex(ValueError, f"没做完的动作最多 {pa.MAX_OPEN} 个，这次会有 {pa.MAX_OPEN + 1} 个：先核对做完的"):
            pa.apply(self.record, [{"title": "多一个", "items": ["c3"]}], now=NOW + 1)
        pc.apply(self.record, [{"id": "c1", "state": "done", "evidence": "提交 abc1234"}], now=NOW + 2)
        entries = pc.items(self.record)
        first = pa.items(self.record)[0]
        self.assertEqual((pa.finished(first, entries), pa.done_at(first, entries)), (True, NOW + 2))
        # Done, not dropped: ten more not done fit, the eleventh does not.
        added = pa.apply(self.record, [{"title": f"新 {n} 个", "items": ["c3"]} for n in range(pa.MAX_OPEN)], now=NOW + 3)
        self.assertEqual(added[-1], f"a{2 * pa.MAX_OPEN}")
        with self.assertRaisesRegex(ValueError, "没做完的动作最多"):
            pa.apply(self.record, [{"title": "再多一个"}], now=NOW + 4)  # One with no item is never done.
        lone = pa.items(self.record)[-1]
        self.assertEqual((pa.finished(lone, entries), pa.done_at(lone, entries)), (False, 0))
        # Its items all met but one: not done; the latest done_at of them once they all are.
        both = {**first, "items": ["c1", "c2"]}
        self.assertFalse(pa.finished(both, entries))
        pc.apply(self.record, [{"id": "c2", "state": "done", "evidence": "提交 abc1234"}], now=NOW + 5)
        self.assertEqual(pa.done_at(both, pc.items(self.record)), NOW + 5)
        # Met before done_at was kept, or dropped: the action's own ``at``.
        self.assertEqual(pa.done_at({**first, "items": ["c1"]}, [{**pc.items(self.record)[0], "done_at": 0}]), first["at"])

    def test_an_action_whose_items_were_all_let_go_is_finished_but_delivered_nothing(self):
        """The owner gives a thing up: the lead drops its items and the action together. It leaves room (``finished``) and
        reads 做完 as the page reads it, but has no ``done_at``: the 简报 must not show it as delivered, and the pack counts it
        among those let go. One item done beside the dropped ones is a delivery."""
        pa, pc = self.pa, self.pc
        pc.apply(self.record, [{"id": "c1", "state": "dropped", "gap": "用户说不做了"}, {"id": "c3", "state": "dropped", "gap": "用户说不做了"}],
                 now=NOW + 1)
        pa.apply(self.record, [{"title": "放弃的", "items": ["c1", "c3"], "state": "dropped"}], now=NOW + 2)
        entries = pc.items(self.record)
        given_up = pa.items(self.record)[0]
        self.assertEqual((pa.finished(given_up, entries), pa.done_at(given_up, entries)), (True, 0))
        self.assertEqual(pa.state({**given_up, "state": "open"}, entries, {}), pa.DONE)  # As briefData.ts reads it.
        pc.apply(self.record, [{"id": "c2", "state": "done", "evidence": "提交 abc1234"}], now=NOW + 3)
        mixed = {**given_up, "items": ["c1", "c2"]}
        self.assertEqual(pa.done_at(mixed, pc.items(self.record)), NOW + 3)
        # Its done item archived (only done ones go): still a delivery, at the action's own time.
        archived = {**given_up, "items": ["c1", "c9"]}
        self.assertEqual((pa.done_at(archived, entries), pa.done_at(archived, entries, frozenset({"c9"}))), (0, NOW + 2))

    def test_an_item_moved_to_the_archive_reads_as_met_for_the_actions_that_name_it(self):
        pa, pc = self.pa, self.pc
        pc.apply(self.record, [{"id": "c1", "state": "done", "evidence": "提交 abc1234"}], now=NOW + 1)
        pa.apply(self.record, [{"title": "导出", "items": ["c1"]}], now=NOW + 2)
        # The checklist moved c1 out (``project_checklist.apply`` past MAX_TOTAL): the record no longer has it.
        field = self.record["checklist"]
        self.record["checklist"] = {**field, "items": field["items"][1:], "archived": 1}
        entries, gone = pc.items(self.record), pc.archived(self.record)
        self.assertEqual(gone, frozenset({"c1"}))
        action = pa.items(self.record)[0]
        self.assertFalse(pa.finished(action, entries))  # Without the archive in hand it would be read as never done.
        self.assertEqual((pa.finished(action, entries, gone), pa.done_at(action, entries, gone)), (True, NOW + 2))
        self.assertEqual(pa.state(action, entries, {}, gone), pa.DONE)
        self.assertEqual(pa.state(action, entries, {}), pa.NEXT)
        # A new action may still name it; one never given out is refused.
        self.assertEqual(pa.apply(self.record, [{"title": "回看", "items": ["c1", "c3"]}], now=NOW + 3), ["a2"])
        with self.assertRaisesRegex(ValueError, "条目 c9 不在目标检查表里"):
            pa.apply(self.record, [{"title": "错号", "items": ["c9"]}], now=NOW + 4)

    def test_a_dropped_action_stays_with_its_id_and_does_not_count_against_the_limit(self):
        self.pa.apply(self.record, [{"title": f"第 {n} 个"} for n in range(1, 11)], now=NOW)
        with self.assertRaisesRegex(ValueError, "最多 10 个"):
            self.pa.apply(self.record, [{"title": "多一个"}], now=NOW + 1)
        self.pa.apply(self.record, [{"id": "a3", "state": "dropped", "note": "用户说不做了"}], now=NOW + 2)
        self.assertEqual(self.pa.apply(self.record, [{"title": "替它的"}], now=NOW + 3), ["a11"])  # Not a3 again.
        rows = self.pa.items(self.record)
        self.assertEqual((len(rows), rows[2]["id"], rows[2]["state"], rows[-1]["id"]), (11, "a3", "dropped", "a11"))
        with self.assertRaisesRegex(ValueError, "最多 10 个"):
            self.pa.apply(self.record, [{"id": "a3", "state": "open"}], now=NOW + 4)

    def test_a_topic_is_hung_on_an_action_and_an_item_and_what_is_full_is_left_alone(self):
        self.pa.apply(self.record, [{"title": "导出", "items": ["c1"]}, {"title": "也含 c1", "items": ["c1", "c2"]},
                                    {"title": "不做的", "items": ["c1"], "state": "dropped"}], now=NOW)
        for words, args in (("没有动作 a9", {"action": "a9"}), ("没有条目 c9", {"item": "c9"}), ("已经不做了", {"action": "a3"})):
            with self.subTest(words=words), self.assertRaisesRegex(ValueError, words):
                self.pa.check(self.record, **args)
        self.pa.check(self.record, "a1", "c2")
        self.pa.check(self.record)
        self.assertEqual(self.pa.attach(self.record, "t3", item="c1", job="j", now=NOW + 1), (["a1", "a2", "c1"], []))
        self.assertEqual({row["id"]: row["topics"] for row in self.pa.items(self.record)}, {"a1": ["t3"], "a2": ["t3"], "a3": []})
        self.assertEqual(self.pc.items(self.record)[0]["topics"], ["t3"])
        self.assertEqual(self.pa.attach(self.record, "t3", "a1", "c1", now=NOW + 2), ([], []))  # Already there: nothing new.
        # Naming the action hangs it on that one alone; the item's own main topic is not put in its group.
        self.assertEqual(self.pa.attach(self.record, "t1", action="a2", item="c1", now=NOW + 3), (["a2"], []))
        self.assertEqual({row["id"]: row["topics"] for row in self.pa.items(self.record)}, {"a1": ["t3"], "a2": ["t3", "t1"], "a3": []})
        self.assertEqual(self.pc.items(self.record)[0]["topics"], ["t3"])
        # Full: an item has six beside its main topic, an action TOPICS.
        self.pc.apply(self.record, [{"id": "c3", "topics": [f"x{n}" for n in range(6)]}], now=NOW + 4)
        self.assertEqual(self.pa.attach(self.record, "t3", item="c3", now=NOW + 5), ([], ["c3 已有 6 个参与的话题"]))
        # An action with TOPICS already keeps its first and the latest: the oldest after the first makes room.
        self.record["threads"] = [f"m{n}" for n in range(self.pa.TOPICS)]
        self.pa.apply(self.record, [{"id": "a1", "topics": self.record["threads"]}], now=NOW + 6)
        self.assertEqual(self.pa.attach(self.record, "t3", action="a1", now=NOW + 7), (["a1"], []))
        self.assertEqual(self.pa.items(self.record)[0]["topics"], ["m0", *(f"m{n}" for n in range(2, self.pa.TOPICS)), "t3"])
        self.assertEqual(self.pa.attach(self.record, "t2", action="a1", now=NOW + 8), (["a1"], []))
        topics = self.pa.items(self.record)[0]["topics"]
        self.assertEqual((len(topics), topics[:2], topics[-2:]), (self.pa.TOPICS, ["m0", "m3"], ["t3", "t2"]))

    def test_what_an_action_reads_as_from_its_items_and_the_states_of_its_topics(self):
        pa, pc = self.pa, self.pc
        pc.apply(self.record, [{"id": "c1", "state": "done", "evidence": "x.md"}, {"id": "c3", "gap": "只差用户点头"}], now=NOW)
        entries = pc.items(self.record)

        def action(items, topics):
            return {"id": "a1", "title": "x", "note": "", "items": items, "topics": topics, "state": "open", "at": 0, "job": ""}
        run, wait, end = pa.RUNNING, pa.WAITING, pa.ENDED
        for items, topics, found, words in (
                (["c1"], [], {}, pa.DONE),  # Its items met, no topic.
                (["c1", "c2"], [], {}, pa.NEXT),  # Not met, no topic yet.
                (["c1", "c2"], ["t1"], {"t1": end}, pa.CHECK),  # Not met, its topics ended: what they say is a claim, the lead checks.
                (["c1", "c2"], ["t1", "t2"], {"t1": end, "t2": run}, pa.DOING),
                (["c1"], ["t1"], {"t1": run}, pa.DOING),  # Running beats done.
                (["c1"], ["t1"], {"t1": end}, pa.DONE),
                (["c2"], ["t1", "t2"], {"t1": run, "t2": wait}, pa.OWNER),  # A topic waiting for the owner beats one running.
                (["c3"], ["t1"], {"t1": run}, pa.OWNER),  # An item whose next step is the owner's (read off its gap).
                (["c3"], [], {}, pa.OWNER),
                ([], [], {}, pa.NEXT),  # With no item it is never done.
                ([], ["t1"], {"t1": end}, pa.CHECK),
                (["c1", "c9"], ["t9"], {"t1": run}, pa.DONE)):  # An item gone and a topic not counted are left out.
            with self.subTest(items=items, topics=topics, found=found):
                self.assertEqual(pa.state(action(items, topics), entries, found), words)
        pc.apply(self.record, [{"id": "c3", "waiting_on": ""}], now=NOW + 1)  # The lead says it is not the owner's.
        self.assertEqual(pa.state(action(["c3"], ["t1"]), pc.items(self.record), {"t1": end}), pa.CHECK)
        self.assertEqual(pa.STATE_WORDS, {"owner": "等你", "doing": "在做", "done": "做完", "check": "待核对", "next": "将要做"})

    def test_the_member_topics_no_item_names_are_unmapped(self):
        self.assertEqual(self.pa.unmapped(self.record), ["t3"])  # c1 has t1, c2 has t2.
        self.pc.apply(self.record, [{"id": "c3", "topics": ["t3"]}], now=NOW + 1)
        self.assertEqual(self.pa.unmapped(self.record), [])
        self.assertEqual(self.pa.unmapped({"id": PID}), [])

    def test_a_record_with_bad_rows_reads_what_it_can(self):
        self.assertEqual(self.pa.items({}), [])
        rows = [{"id": "x1", "title": "不是我们的 id"}, {"id": "a1"}, "a2",
                {"id": "a3", "title": "好", "state": "weird", "items": ["c1", 7, "zz"], "topics": ["t1", 5, "t1"]}]
        [action] = self.pa.items({"actions": {"items": rows}})
        self.assertEqual((action["id"], action["state"], action["items"], action["topics"]), ("a3", "open", ["c1"], ["t1"]))


class ChecklistToolTest(ToolsCase):
    """project_checklist and project_finish's gate as the lead calls them, 协作 on."""

    def setUp(self):
        super().setUp()
        mock.patch.dict(os.environ, COLLAB).start()
        self.addCleanup(mock.patch.stopall)

    def member(self, request, title):
        topic = self.tool("project_topic_start", request_id=request, title=title, prompt=title, workspace="project",
                          readonly=True, why="x")["data"]["topic_id"]
        return topic, label_of(self.state, topic)

    def ended(self, request, text="做完了"):
        write_job(self.state, "main-" + butler_topics_token(request), status="done", final_text=text)

    def test_past_the_ceiling_the_tool_moves_the_oldest_met_to_the_archive_file_and_says_how_many(self):
        pc = checklist()
        total = pc.MAX_TOTAL
        projects.update(self.state, PID, lambda record: pc.apply(
            record, [{"criterion": f"第 {n} 条", "title": f"第 {n} 条", "state": "done", "evidence": "x.md"} for n in range(1, total + 1)],
            now=NOW))
        answer = self.tool("project_checklist", items=[{"criterion": "新的一条", "title": "新的一条"}])
        self.assertTrue(answer["ok"], answer)
        self.assertIn(f"已更新目标检查表（c{total + 1}）。", answer["text"])
        self.assertIn(f"目标检查表（{total} 条：{total - 1} 条满足或不做了，1 条没满足；另有 1 条更早满足的已归档）：", answer["text"])
        record = self.reload()
        self.assertEqual((record["checklist"]["archived"], "archiving" in record["checklist"]), (1, False))
        rows = [json.loads(line) for line in pc.archive_path(self.state, PID).read_text(encoding="utf-8").splitlines()]
        self.assertEqual([(row["id"], row["title"]) for row in rows], [("c1", "第 1 条")])
        # The file cannot be written: the call still stands, the items wait in the record and go with the next call.
        blocker = Path(self.state) / "not-a-folder"
        blocker.write_text("x", encoding="utf-8")
        with mock.patch.object(pc, "archive_path", return_value=blocker / "x.jsonl"), mock.patch.object(self.env.runtime, "log") as log:
            self.assertTrue(self.tool("project_checklist", items=[{"criterion": "再一条", "title": "再一条"}])["ok"])
        self.assertEqual([row["id"] for row in self.reload()["checklist"]["archiving"]], ["c2"])
        self.assertIn("checklist archive not written", log.call_args.args[0])
        self.assertTrue(self.tool("project_checklist", items=[{"id": f"c{total + 1}", "gap": "等回看"}])["ok"])
        self.assertNotIn("archiving", self.reload()["checklist"])
        self.assertEqual([json.loads(line)["id"] for line in pc.archive_path(self.state, PID).read_text(encoding="utf-8").splitlines()],
                         ["c1", "c2"])
        # An item that waits on one archived says so, not that it is gone; the head counts the record's own number.
        answer = self.tool("project_checklist", items=[{"id": f"c{total + 1}", "needs": ["c1"]}])
        self.assertIn("依赖 c1（已归档）", answer["text"])
        self.assertIn("；另有 2 条更早满足的已归档）：", answer["text"])

    def test_two_topics_say_done_but_the_baseline_check_is_missing_so_the_finish_waits_until_it_is_met(self):
        """L1: both members claim done; the goal also asked for a check against the original baseline, which nobody did."""
        _, first = self.member("a", "导出新版结果")
        _, second = self.member("b", "跑新版对比")
        self.ended("a")
        self.ended("b")
        answer = self.tool("project_checklist", items=[
            {"criterion": "新版结果导出", "title": "新版结果导出", "topic": first, "state": "done", "evidence": "/absolute/out.csv"},
            {"criterion": "新版对比报告", "title": "新版对比报告", "topic": second, "state": "done", "evidence": "提交 abc1234"},
            {"criterion": "和原版基线对照", "title": "基线对照", "gap": "还没有话题做"}])
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(answer["data"]["unmet"], ["c3"])
        self.assertIn("- c3 · 没满足 · 「基线对照」 · 和原版基线对照 · 还没有话题 · 缺口：还没有话题做", answer["text"])
        self.assertNotIn("缺短标题", answer["text"])
        refused = self.tool("project_finish", summary="两个话题都做完了")
        self.assertFalse(refused["ok"])
        self.assertEqual((refused["data"]["gate"], refused["data"]["unmet"], refused["data"]["gaps"]), ("checklist", ["c3"], []))
        for words in ("c3「和原版基线对照」没满足", "project_topic_start 开新话题", "project_topic_send 返工"):
            self.assertIn(words, refused["text"])
        self.assertEqual(self.reload()["state"], projects.ACTIVE)
        # The lead arranges it: a topic for the baseline, named on the item.
        _, third = self.member("c", "跑原版基线")
        self.assertTrue(self.tool("project_checklist", items=[{"id": "c3", "topic": third, "gap": f"{third} 在跑"}])["ok"])
        self.ended("c", "基线跑完了")
        pack = project_lead.state_pack(self.state, self.reload(), "lead-job", full=False, receipts=[])
        self.assertIn(f"⚠️ {third} 已经结束（{RESULTS['done']}），它交付的 c3 还没满足", pack)  # Its claim, to check.
        self.assertFalse(self.tool("project_finish", summary="都做完了")["ok"])  # Ended is not met.
        self.assertTrue(self.tool("project_checklist", items=[{"id": "c3", "state": "done", "evidence": "/absolute/base.md"}])["ok"])
        done = self.tool("project_finish", summary="新版对比做完，含原版基线对照")
        self.assertTrue(done["ok"], done)
        self.assertEqual(self.reload()["state"], projects.DONE)

    def test_an_item_not_met_in_the_record_holds_the_finish(self):
        projects.update(self.state, PID, lambda record: record.update(checklist=CHECKLIST))
        refused = self.tool("project_finish", summary="做完了")
        self.assertFalse(refused["ok"], refused)
        self.assertEqual(refused["data"]["unmet"], ["c1"])  # c2 is met (its own need not being so is the pack's warning).
        self.assertEqual(self.reload()["state"], projects.ACTIVE)

    def test_a_collab_gap_holds_the_finish_until_the_lead_says_how_it_was_dealt_with(self):
        project_lead.add_receipt(self.state, PID, collab.RECEIPT_GAP, "T3 协作里补不上的缺口：缺原版基线数据", thread=THREAD)
        project_lead.take_receipts(self.state, PID, "lead-job")  # Read already: still not dealt with.
        refused = self.tool("project_finish", summary="做完了")
        self.assertFalse(refused["ok"])
        [gap] = refused["data"]["gaps"]
        self.assertIn("协作里还有没处理的缺口", refused["text"])
        self.assertIn("缺原版基线数据", refused["text"])
        pack = project_lead.state_pack(self.state, self.reload(), "lead-job", full=False, receipts=[])
        self.assertIn(project_lead.GAPS_HEAD, pack)
        self.assertIn(f"- {gap} · ", pack)
        self.assertIn("要写 how", self.refused("project_checklist", close_gaps=[{"gap": gap}]))
        closed = self.tool("project_checklist", close_gaps=[{"gap": gap, "how": "用户说这次不用补"}])
        self.assertTrue(closed["ok"], closed)
        self.assertEqual(closed["data"]["gaps"], [])
        self.assertTrue(self.tool("project_finish", summary="做完了")["ok"])

    def test_the_topic_of_an_item_is_one_of_the_projects_and_reading_changes_nothing(self):
        outside = "a" * 32  # An ordinary topic of the owner's, in no project.
        write_topic(self.state, {"topic_id": outside}, topic_id=outside, chat_id=CHAT, harness_id="claude", topic_number=88,
                    root_id="om_root88", workspace_name="project", workdir=str(self.state))
        refused = self.tool("project_checklist", items=[{"criterion": "导出", "title": "导出", "topic": "T88"}])
        self.assertFalse(refused["ok"])
        self.assertIn("不是这个专项的话题", refused["text"])
        self.assertNotIn("checklist", self.reload())
        self.assertIn("没有找到话题 T999", self.tool("project_checklist", items=[{"criterion": "导出", "title": "导出", "topic": "T999"}])["text"])
        before = self.reload()
        shown = self.tool("project_checklist")
        self.assertTrue(shown["ok"])
        self.assertIn(project_lead.CHECKLIST_EMPTY, shown["text"])
        self.assertEqual(self.reload(), before)

    def test_a_new_item_needs_a_short_title_a_long_one_is_taken_with_a_word_to_cut_it_and_the_old_ones_are_named(self):
        """T1003: the web page calls an item by its short title. The tool refuses a new item without one, takes a long one and
        says to cut it, and names the items from before that have none until the lead gives each one."""
        spec = next(row for row in butler_tool_specs.CHECKLIST_TOOLS if row["name"] == "project_checklist")
        words = spec["input_schema"]["properties"]["items"]["items"]["properties"]["title"]["description"]
        for part in ("14 字内", "新建必填"):
            self.assertIn(part, words)
        self.assertIn("不超 14 字短标题", project_lead.lead_rules())
        refused = self.tool("project_checklist", items=[{"criterion": "导出"}])
        self.assertFalse(refused["ok"])
        self.assertIn("目标检查表没有改：新加的条目要写 title（不超过 14 字的短标题", refused["text"])
        self.assertNotIn("checklist", self.reload())
        answer = self.tool("project_checklist", items=[{"criterion": "导出", "title": "导出 2024 年全部账单并核对金额"}])
        self.assertTrue(answer["ok"], answer)
        self.assertIn("c1 的短标题超过 14 字，先收下了；下次改检查表时缩到 14 字以内", answer["text"])
        self.assertIn("- c1 · 没满足 · 「导出 2024 年全部账单并核对金额」 · 导出", answer["text"])
        again = self.tool("project_checklist", items=[{"id": "c1", "gap": "等话题"}])
        self.assertIn("c1 的短标题超过 14 字", again["text"])  # Changed again and still long: said again.
        cut = self.tool("project_checklist", items=[{"id": "c1", "title": "导出账单"}])
        self.assertNotIn("超过 14 字", cut["text"])
        # A record from before titles were asked for: its items are changed as before and named until each has one.
        projects.update(self.state, PID, lambda record: record.update(checklist=copy.deepcopy(CHECKLIST)))
        changed = self.tool("project_checklist", items=[{"id": "c1", "gap": "等 T41 重跑"}])
        self.assertTrue(changed["ok"], changed)
        self.assertIn("缺短标题 2 条（c1、c2），下次改检查表时一并补上 title", changed["text"])
        filled = self.tool("project_checklist", items=[{"id": "c1", "title": "导出账单"}, {"id": "c2", "title": "对账"}])
        self.assertTrue(filled["ok"], filled)
        self.assertNotIn("缺短标题", filled["text"])
        self.assertEqual([item["title"] for item in checklist().items(self.reload())], ["导出账单", "对账"])

    def test_a_refused_change_writes_nothing_and_says_why(self):
        self.tool("project_checklist", items=[{"criterion": "导出", "title": "导出"}])
        before = self.reload()
        answer = self.tool("project_checklist", items=[{"criterion": "对账", "title": "对账"}, {"id": "c1", "state": "done"}])
        self.assertFalse(answer["ok"])
        self.assertIn("目标检查表没有改：c1 标 done 的 evidence 要带至少一项能核对的凭据", answer["text"])
        self.assertEqual(self.reload()["checklist"], before["checklist"])

    def test_what_the_owner_let_go_is_named_when_the_project_is_finished(self):
        write_job(self.state, "om_said1", topic_id=LEAD, chat_id=CHAT, job_id=9, message_id="om_said1", status="done",
                  user_text="原版基线这次不做了")
        written = self.tool("project_checklist", items=[{"criterion": "导出", "title": "导出", "state": "done", "evidence": "/absolute/x.csv"},
                                                        {"criterion": "原版基线", "title": "原版基线", "state": "dropped", "gap": "用户说这次不做",
                                                         "evidence": "msg:om_said1"}])
        self.assertTrue(written["ok"], written)
        done = self.tool("project_finish", summary="导出做完")
        self.assertTrue(done["ok"], done)
        self.assertIn("用户说不做的：c2「原版基线」（用户说这次不做）", done["text"])

    def owner_question(self, token, *, party="owner", topic=LEAD, status="answered", origin="project_ask"):
        write_json(self.state / "questions" / f"{token}.json",
                   {"token": token, "topic_id": topic, "chat_id": CHAT, "job_id": 2, "status": status, "origin": origin,
                    "questions": CHOICE, "answers": {"0": {"answers": ["不做了"]}},
                    "answer_by": {"party": party, "channel": "card"}}, ensure_ascii=False)

    def test_a_drop_stands_only_on_the_owners_own_word_in_the_project(self):
        """W2-C: an item turned dropped names his message in the project (msg:) or a question of the project he answered himself
        (ask:), which the Bridge checks; anything else, or nothing, is refused and nothing is written."""
        self.tool("project_checklist", items=[{"criterion": "导出", "title": "导出"}, {"criterion": "原版基线", "title": "原版基线"}])
        write_job(self.state, "om_them", topic_id=LEAD, chat_id=CHAT, job_id=10, message_id="om_them", status="done",
                  user_text="不做了", sender_id="ou_someone_else")
        write_job(self.state, "om_mine", topic_id=LEAD, chat_id=CHAT, job_id=11, message_id="om_mine", status="done",
                  user_text="基线不做了")
        self.owner_question("a1b2c3d4e5f60001")
        self.owner_question("a1b2c3d4e5f60002", party="lead")  # The lead answered it in his place.
        self.owner_question("a1b2c3d4e5f60003", status="pending")  # Not answered yet.
        self.owner_question("a1b2c3d4e5f60004", topic="a" * 32)  # A topic of no project's.
        before = self.reload()["checklist"]
        for evidence in ("", "用户说的", "msg:om_them", "msg:nothing1", "ask:a1b2c3d4e5f60002", "ask:a1b2c3d4e5f60003",
                         "ask:a1b2c3d4e5f60004", "ask:pause-1700000000"):
            with self.subTest(evidence=evidence):
                answer = self.tool("project_checklist", items=[{"id": "c2", "state": "dropped", "gap": "用户说不做",
                                                                "evidence": evidence}])
                self.assertFalse(answer["ok"], answer)
                self.assertIn("c2 标 dropped 要带用户的依据", answer["text"])
                if evidence.startswith(("msg:", "ask:")):
                    self.assertIn(f"Bridge 核对不上（不是用户在这个专项里说的话或他本人答过的题）：{evidence}", answer["text"])
                self.assertEqual(self.reload()["checklist"], before)
        for row, evidence in (("c2", "msg:om_mine"), ("c1", "用户在卡上答了 ask:a1b2c3d4e5f60001")):
            answer = self.tool("project_checklist", items=[{"id": row, "state": "dropped", "gap": "用户说不做", "evidence": evidence}])
            self.assertTrue(answer["ok"], answer)
        self.assertEqual([item["state"] for item in checklist().items(self.reload())], ["dropped", "dropped"])

    def test_the_owners_finish_on_the_pause_card_is_the_ground_its_receipt_names(self):
        self.tool("project_checklist", items=[{"criterion": "导出", "title": "导出"}])
        ask = {"reason": "wakes", "why": "叫醒太多", "at": NOW + 5, "choice": "finish", "chosen_at": NOW + 9}
        projects.update(self.state, PID, lambda data: data.update(pause_ask=ask))
        project_loop.pause_receipt(self.state, PID, "finish", ask)
        [receipt] = [item for item in project_lead.inbox_items(self.state, PID) if item["kind"] == "owner_choice"]
        ref = f"ask:pause-{int(NOW + 5)}"
        self.assertIn(f"evidence 写 {ref}", receipt["text"])
        answer = self.tool("project_checklist", items=[{"id": "c1", "state": "dropped", "gap": "用户选了收尾，没做完：导出",
                                                        "evidence": ref}])
        self.assertTrue(answer["ok"], answer)
        projects.update(self.state, PID, lambda data: data["pause_ask"].update(choice="continue"))
        self.tool("project_checklist", items=[{"criterion": "再一条", "title": "再一条"}])
        refused = self.tool("project_checklist", items=[{"id": "c2", "state": "dropped", "gap": "x", "evidence": ref}])
        self.assertFalse(refused["ok"])  # He chose to go on: no ground for a drop.

    def test_the_owners_answer_to_a_leads_question_names_itself_as_a_ground(self):
        from covey.app.questions.questions import with_approvals

        record = {"token": "a1b2c3d4e5f60001", "topic_id": LEAD, "origin": "project_ask",
                  "answer_by": {"party": "owner", "channel": "card"}}
        self.assertIn("evidence 写 ask:a1b2c3d4e5f60001", with_approvals(self.state, record, "用户补充回答"))
        for other in ({**record, "answer_by": {"party": "butler", "channel": "tool"}}, {**record, "origin": ""}):
            self.assertEqual(with_approvals(self.state, other, "用户补充回答"), "用户补充回答")
        os.environ[turn_source.SWITCH] = "0"
        self.assertEqual(with_approvals(self.state, record, "用户补充回答"), "用户补充回答")

    def test_a_finished_project_cannot_have_its_checklist_changed_but_it_can_be_read(self):
        self.assertTrue(self.tool("project_finish", summary="做完")["ok"])
        self.assertIn("不能改目标检查表", self.refused("project_checklist", items=[{"criterion": "x", "title": "x"}]))
        self.assertTrue(self.tool("project_checklist")["ok"])

    def test_off_there_is_no_checklist_and_the_finish_is_as_it_was(self):
        os.environ[turn_source.SWITCH] = "0"
        off = self.tool("project_checklist", items=[{"criterion": "导出", "title": "导出"}])
        self.assertFalse(off["ok"])
        self.assertIn("协作没有开", off["text"])
        project_lead.add_receipt(self.state, PID, collab.RECEIPT_GAP, "缺口", thread=THREAD)
        projects.update(self.state, PID, lambda record: record.update(
            checklist={"items": [{"id": "c1", "criterion": "导出", "state": "open"},
                                 {"id": "c2", "criterion": "基线", "state": "dropped", "gap": "不做"}]}))
        done = self.tool("project_finish", summary="账单迁完")
        self.assertTrue(done["ok"], done)
        self.assertEqual(done["text"], "专项已记为完成：账单迁完")


class BriefToolTest(ToolsCase):
    """The 简报 as the lead writes it: project_goal's background, project_checklist's actions with the items they name in the same
    call, and a topic opened or fed on an action or an item. 协作 on; off, the new arguments are refused."""

    def setUp(self):
        super().setUp()
        mock.patch.dict(os.environ, COLLAB).start()
        self.addCleanup(mock.patch.stopall)

    def member(self, request, title, **args):
        answer = self.tool("project_topic_start", request_id=request, title=title, prompt=title, workspace="project",
                           readonly=True, why="x", **args)
        self.assertTrue(answer["ok"], answer)
        topic = answer["data"]["topic_id"]
        return topic, label_of(self.state, topic)

    def running(self, request, **fields):
        write_job(self.state, "main-" + butler_topics_token(request), status="running", phase="做事", **fields)

    def test_the_goal_and_the_background_are_written_apart_and_one_of_them_at_least(self):
        self.assertEqual(self.tool("project_goal", text="把账单迁到新库")["text"], "已记下专项的目标：把账单迁到新库")  # As before.
        answer = self.tool("project_goal", background="旧库在老机房，下月到期。\n新库已建好。")
        self.assertEqual(answer["text"], "已记下专项的背景：旧库在老机房，下月到期。 新库已建好。")
        record = self.reload()
        self.assertEqual((record["lead_goal"]["text"], project_lead.lead_background(record)), ("把账单迁到新库", "旧库在老机房，下月到期。 新库已建好。"))
        self.assertEqual(set(record["lead_background"]), {"text", "at", "job"})
        both = self.tool("project_goal", text="迁完", background="背" * 400)
        self.assertEqual(both["text"].count("已记下专项的"), 2)
        record = self.reload()
        self.assertEqual((record["lead_goal"]["text"], len(record["lead_background"]["text"])), ("迁完", 300))
        self.assertIn("text（目标）和 background（背景）至少给一个", self.refused("project_goal"))
        self.assertIn("text（目标）和 background（背景）至少给一个", self.refused("project_goal", text=" ", background=""))

    def test_an_item_that_turns_the_owners_reminds_the_lead_to_ask_him_with_a_card_once(self):
        first, first_label = self.member("a", "导出新版结果")
        answer = self.tool("project_checklist", items=[{"criterion": "合入主干", "title": "合入主干", "topics": [first_label]}])
        self.assertNotIn("只数问题卡", answer["text"])
        answer = self.tool("project_checklist", items=[{"id": "c1", "waiting_on": "owner", "gap": f"去 {first_label} 说要改哪里"}])
        self.assertTrue(answer["ok"], answer)
        self.assertIn("c1 的下一步在用户手上，但看板、飞书和网页的“要你处理”只数问题卡：这一轮就用 project_ask 问他", answer["text"])
        # Rewritten while it stays the owner's: no second reminder.
        again = self.tool("project_checklist", items=[{"id": "c1", "gap": f"去 {first_label} 说要改哪里，顺便看文档"}])
        self.assertNotIn("只数问题卡", again["text"])

    def test_actions_are_written_with_the_items_they_name_and_topics_by_t_number_all_or_nothing(self):
        first, first_label = self.member("a", "导出新版结果")
        second, second_label = self.member("b", "跑新版对比")
        self.running("a")
        answer = self.tool("project_checklist",
                           items=[{"criterion": "新版结果导出", "title": "导出", "topic": first_label},
                                  {"criterion": "对比报告", "title": "对比报告", "topic": second_label, "topics": [first_label], "needs": ["c1"]}],
                           actions=[{"title": "新版导出和对比", "note": "在做导出", "items": ["c1", "c2"], "topics": [first_label, second]}])
        self.assertTrue(answer["ok"], answer)
        record = self.reload()
        [action] = actions().items(record)
        self.assertEqual((action["id"], action["items"], action["topics"], action["note"]), ("a1", ["c1", "c2"], [first, second], "在做导出"))
        self.assertEqual([item["topics"] for item in checklist().items(record)], [[], [first]])  # Topic ids, not T numbers.
        self.assertTrue(answer["text"].startswith("已更新目标检查表和简报（c1、c2、a1）。\n简报（1 个动作）："))
        self.assertIn("- a1 新版导出和对比 · 在做 · 没满足 c1、c2 · 现状：在做导出", answer["text"])
        self.assertEqual(answer["data"]["unmet"], ["c1", "c2"])
        # One bad row refuses the whole call, the items of the same call with it.
        before = self.reload()
        for args, words in (({"items": [{"criterion": "新条目", "title": "新条目"}], "actions": [{"title": "x", "items": ["c9"]}]}, "c9 不在目标检查表里"),
                            ({"items": [{"criterion": "新条目", "title": "新条目"}], "actions": [{"id": "a7", "note": "x"}]}, "没有动作 a7"),
                            ({"actions": [{"title": "x", "topics": ["T9999"]}]}, "没有找到话题 T9999")):
            with self.subTest(words=words):
                refused = self.tool("project_checklist", **args)
                self.assertFalse(refused["ok"])
                self.assertIn(words, refused["text"])
                self.assertEqual(self.reload(), before)
        # A topic that is not the project's is no topic of an action, nor of an item's group.
        outside = "a" * 32
        write_topic(self.state, {"topic_id": outside}, topic_id=outside, chat_id=CHAT, harness_id="claude", topic_number=88,
                    root_id="om_root88", workspace_name="project", workdir=str(self.state))
        for args in ({"actions": [{"title": "x", "topics": ["T88"]}]}, {"items": [{"id": "c1", "topics": ["T88"]}]}):
            self.assertIn("不是这个专项的话题", self.tool("project_checklist", **args)["text"])
        self.assertEqual(self.reload(), before)

    def test_an_action_changed_alone_and_dropped_and_reading_shows_the_brief_with_its_groups(self):
        topic, label = self.member("a", "导出")
        self.assertTrue(self.tool("project_checklist", items=[{"criterion": "导出", "title": "导出"}], actions=[{"title": "导出", "items": ["c1"], "topics": [label]},
                                                                                           {"title": "试试看"}])["ok"])
        before = self.reload()["checklist"]
        answer = self.tool("project_checklist", actions=[{"id": "a2", "state": "dropped", "note": "用户说不做了"}])
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(self.reload()["checklist"], before)  # Actions alone leave the items as they were.
        self.assertTrue(answer["text"].startswith("已更新简报（a2）。\n简报（1 个动作，另有 1 个不做了）："), answer["text"])
        shown = self.tool("project_checklist")["text"]
        self.assertIn(f"- a1 导出 · 在做 · 没满足 c1 · 条目 c1 · 话题 {label}", shown)  # The group a change would replace.
        self.assertNotIn("a2", shown)
        self.assertIn("目标检查表（1 条", shown)
        self.assertEqual(self.reload()["actions"]["items"][0]["topics"], [topic])

    def test_a_topic_opened_on_an_action_or_an_item_is_hung_on_them_once_it_is_a_member(self):
        self.tool("project_checklist", items=[{"criterion": "导出", "title": "导出"}, {"criterion": "对账", "title": "对账", "needs": ["c1"]}],
                  actions=[{"title": "导出和对账", "items": ["c1", "c2"]}, {"title": "对账再核", "items": ["c2"]}])
        topic, _ = self.member("s1", "导出", action="a1", item="c1")
        answer = self.tool("project_topic_start", request_id="s1", title="导出", prompt="导出", workspace="project", readonly=True, why="x",
                           action="a1", item="c1")
        self.assertEqual(answer["data"]["topic_id"], topic)  # The same request again opens nothing new, and hangs nothing twice.
        self.assertNotIn("已挂到", answer["text"])
        record = self.reload()
        self.assertEqual({row["id"]: row["topics"] for row in actions().items(record)}, {"a1": [topic], "a2": []})
        self.assertEqual([item["topics"] for item in checklist().items(record)], [[topic], []])
        self.assertEqual(record["threads"], [topic])
        second, _ = self.member("s2", "对账", item="c2")  # An item alone: every action that has it.
        record = self.reload()
        self.assertEqual({row["id"]: row["topics"] for row in actions().items(record)}, {"a1": [topic, second], "a2": [second]})
        self.assertIn("已挂到 a1、a2、c2", self.tool("project_topic_start", request_id="s3", title="再对一次", prompt="x", workspace="project",
                                                       readonly=True, why="x", item="c2")["text"])
        self.assertEqual(self.tool("project_topic_start", request_id="s4", title="只挂条目", prompt="x", workspace="project",
                                   readonly=True, why="x", action="a2")["text"].count("已挂到 a2"), 1)

    def test_ids_that_are_not_the_records_refuse_the_start_before_a_topic_is_opened(self):
        self.tool("project_checklist", items=[{"criterion": "导出", "title": "导出"}], actions=[{"title": "导出", "items": ["c1"]}, {"title": "弃", "state": "dropped"}])
        for fields, words in (({"action": "a9"}, "没有动作 a9"), ({"item": "c9"}, "没有条目 c9"), ({"action": "a2"}, "已经不做了"),
                              ({"action": "a1", "item": "c9"}, "没有条目 c9")):
            with self.subTest(words=words):
                answer = self.refused("project_topic_start", title="x", prompt="y", workspace="project", readonly=True, why="z", **fields)
                self.assertIn(words, answer)
                self.assertEqual(self.reload()["threads"], [])
                self.assertIsNone(self.job("rx"))
        topic, label = self.member("s1", "导出")
        self.assertIn("没有动作 a9", self.refused("project_topic_send", thread=label, text="再看", action="a9"))
        self.assertIsNone(self.job("rx"))
        self.assertEqual([row["topics"] for row in actions().items(self.reload())], [[], []])

    def test_a_topic_fed_with_an_action_or_an_item_is_hung_on_them_and_a_refused_send_hangs_nothing(self):
        topic, label = self.member("open", "导出")
        job = self.job("open")
        self.app.runtime.unregister_reply_job(job)
        write_job(self.state, job.message_id, status="done")
        self.tool("project_checklist", items=[{"criterion": "导出", "title": "导出"}], actions=[{"title": "导出", "items": ["c1"]}, {"title": "另一个"}])
        answer = self.tool("project_topic_send", request_id="s1", thread=label, text="再核对一遍金额", action="a2", item="c1")
        self.assertTrue(answer["ok"], answer)
        self.assertIn("已挂到 a2、c1", answer["text"])
        record = self.reload()
        self.assertEqual([row["topics"] for row in actions().items(record)], [[], [topic]])
        self.assertEqual(checklist().items(record)[0]["topics"], [topic])
        self.assertEqual(self.job("s1").user_text, "再核对一遍金额")  # The topic's own words carry none of it.
        self.assertNotIn("a2", self.job("s1").prompt_text)

    def test_off_the_brief_arguments_are_refused_and_the_calls_without_them_are_as_before(self):
        os.environ[turn_source.SWITCH] = "0"
        self.assertIn("没有简报", self.refused("project_goal", background="x"))
        self.assertIn("没有简报", self.refused("project_topic_start", title="x", prompt="y", workspace="project", readonly=True, why="z", action="a1"))
        self.assertIn("没有简报", self.refused("project_topic_start", title="x", prompt="y", workspace="project", readonly=True, why="z", item="c1"))
        self.assertEqual(self.reload()["threads"], [])
        self.assertIn("text 不能为空", self.refused("project_goal"))
        self.assertEqual(self.tool("project_goal", text="迁完")["text"], "已记下专项的目标：迁完")
        self.assertNotIn("lead_background", self.reload())
        self.assertTrue(self.tool("project_topic_start", request_id="plain", title="x", prompt="y", workspace="project", readonly=True, why="z")["ok"])
        self.assertNotIn("actions", self.reload())


class PackTest(Case):
    """What the lead's rules and pack say, 协作 on and off."""

    def receipts(self):
        made = [project_lead.add_receipt(self.state, PID, kind, text, thread=THREAD, at=NOW + n) for n, (kind, text) in enumerate((
            ("thread_end", "T41 的任务 #41 做完：导出好了"),
            (collab.RECEIPT_ANSWERED, "T41 请 T55 协助：已答复：一"),
            (collab.RECEIPT_ANSWERED, "T41 请 T55 协助：已答复：二"),
            ("stalled", "专项还有要做的事"),
            (collab.RECEIPT_ANSWERED, "T41 请 T56 协助：已答复：三"),
            (collab.RECEIPT_GAP, "T41 协作里补不上的缺口：缺原版基线"),
            (collab.RECEIPT_ANSWERED, "T41 请 T57 协助：未接手：在等用户回答"),
            ("start", "接手一个已在进行的事")))]
        return made

    def world(self):
        self.thread(THREAD, "导出旧账单", 41, status="done", final_text="做完了")
        entry, _ = project_memory.add(self.state, PID, "先迁 2024 年", "decision", "lead")
        projects.update(self.state, PID, lambda record: record.update(checklist=CHECKLIST))
        write_job(self.state, "om_own1", topic_id=LEAD, chat_id=CHAT, job_id=7, message_id="om_own1", status="done",
                  user_text="先迁 2024 年的，其余下周再说")
        write_job(self.state, f"lead-{PID}-1", topic_id=LEAD, chat_id=CHAT, job_id=8, message_id=f"lead-{PID}-1", status="done",
                  user_text=project_loop.WAKE_TEXT)
        return entry, self.receipts()

    def test_off_the_rules_and_the_pack_are_as_they_were(self):
        _, receipts = self.world()
        record = self.reload()
        pack = project_lead.state_pack(self.state, record, "lead-1", full=True, receipts=receipts)
        rules = project_lead.lead_rules()
        with mock.patch.dict(os.environ, {turn_source.SWITCH: "0"}):
            self.assertEqual(project_lead.state_pack(self.state, record, "lead-1", full=True, receipts=receipts), pack)
            self.assertEqual(project_lead.lead_rules(), rules)
        with mock.patch.dict(os.environ, TRIAGE):
            triaged = project_lead.state_pack(self.state, record, "lead-1", full=True, receipts=receipts)
            triaged_rules = project_lead.lead_rules()
        for words in ("目标检查表", "先看：", "没处理的协作缺口", "简报"):
            self.assertNotIn(words, pack)
            self.assertNotIn(words, triaged)
        self.assertIn("自上次唤醒以来的收件箱：\n" + "\n".join(map(project_lead.receipt_line, receipts)), pack)
        for words in ("project_checklist", "目标检查表", "collab_answered"):
            self.assertNotIn(words, rules)
        # With the triage on, project_answer names its grounds with 协作 off too (W0-2): the owner's words and the rule for them.
        self.assertIn(project_lead.OWNER_WORDS_HEAD, triaged)
        self.assertIn("用 project_answer 代答，evidence 写专项记忆短码或 msg:<消息 id>", triaged_rules)
        with mock.patch.dict(os.environ, {"COVEY_PROJECT_TRIAGE": "0"}):
            self.assertNotIn("evidence", project_lead.lead_rules())
            self.assertNotIn(project_lead.OWNER_WORDS_HEAD, project_lead.state_pack(self.state, record, "lead-1", full=True, receipts=receipts))

    def test_on_the_pack_shows_the_checklist_the_gaps_the_ids_the_owners_words_and_the_inbox_in_groups(self):
        mock.patch.dict(os.environ, {**COLLAB, **TRIAGE}).start()
        self.addCleanup(mock.patch.stopall)
        entry, receipts = self.world()
        pack = project_lead.state_pack(self.state, self.reload(), "lead-1", full=True, receipts=receipts)
        self.assertIn("目标检查表（2 条：1 条满足或不做了，1 条没满足）：\n缺短标题 2 条（c1、c2），下次改检查表时一并补上 title", pack)
        self.assertIn(f"- c1 · 没满足 · （缺短标题） · 导出 2024 年账单 · T41（{RESULTS['done']}）", pack)
        self.assertIn("- c2 · 满足 · （缺短标题） · 对账一致 · 还没有话题 · 依赖 c1（没满足） · 证据：对账报告", pack)
        self.assertIn("⚠️ c2 标了满足，但它依赖的 c1 还没满足", pack)
        self.assertIn(f"⚠️ T41 已经结束（{RESULTS['done']}），它交付的 c1 还没满足", pack)
        self.assertIn(project_lead.GAPS_HEAD, pack)
        self.assertIn("先迁 2024 年", pack)
        self.assertIn(f" [{project_lead.memory_codes(self.state, PID)[entry['id']]}]", pack)  # Its short code, at the end.
        self.assertIn(project_lead.OWNER_WORDS_HEAD + "\n- msg:om_own1 · ", pack)
        self.assertIn("先迁 2024 年的，其余下周再说", pack)
        self.assertNotIn(f"msg:lead-{PID}-1", pack)  # A wake-up is no word of the owner's.
        inbox = pack[pack.index("自上次唤醒以来的收件箱："):]
        heads = ["先看：", "话题的交付和结束（1 条", "其他：", "协作咨询的回执（4 条"]
        self.assertEqual([inbox.index(head) for head in heads], sorted(inbox.index(head) for head in heads))
        first = inbox[inbox.index("先看："):inbox.index("话题的交付和结束")]
        self.assertIn("- ⚠️ ", first)
        self.assertIn("collab_gap（T41）", first)
        self.assertIn("start（T41）", first)
        self.assertIn("（它交付的 c1 还没满足）", inbox)
        self.assertIn("另有 1 条更早的", inbox)
        self.assertNotIn("已答复：一", inbox)  # Folded: the newest three are shown.
        self.assertIn("未接手：在等用户回答", inbox)
        rules = project_lead.lead_rules()
        for words in ("project_checklist", "collab_gap", "不复述话题或汇总方结论", "evidence 写专项记忆短码或 msg:<消息 id>"):
            self.assertIn(words, rules)
        consult = project_lead.read_only_pack(self.state, self.reload())
        self.assertIn("目标检查表（2 条", consult)
        self.assertIn(project_lead.GAPS_HEAD, consult)

    def test_without_the_triage_the_owners_words_are_not_listed_and_the_rules_ask_no_evidence(self):
        mock.patch.dict(os.environ, COLLAB).start()
        self.addCleanup(mock.patch.stopall)
        _, receipts = self.world()
        pack = project_lead.state_pack(self.state, self.reload(), "lead-1", full=True, receipts=receipts)
        self.assertNotIn("用户在专项里说过的话", pack)
        self.assertIn("目标检查表（2 条", pack)
        self.assertNotIn("evidence 写专项记忆短码或 msg:<消息 id>", project_lead.lead_rules())
        self.assertIn("project_checklist", project_lead.lead_rules())

    def test_the_new_words_retire_nothing_the_owner_retired(self):
        from test_glossary import RETIRED, strings
        mock.patch.dict(os.environ, {**COLLAB, **TRIAGE}).start()
        self.addCleanup(mock.patch.stopall)
        texts = [*project_lead.COLLAB_RULES, *project_lead.TRIAGE_RULES, project_lead.CHECKLIST_EMPTY, project_lead.GAPS_HEAD,
                 project_lead.OWNER_WORDS_HEAD, project_lead.BRIEF_EMPTY, project_loop.CHOICE_CHECKLIST,
                 *strings(butler_tool_specs.lead_tools({**COLLAB, **TRIAGE}))]
        self.assertEqual([text[:40] for text in texts if RETIRED.search(text)], [])

    def brief(self, background="用户用 Covey 跑本机飞书机器人，要迁账单到新库。"):
        """A project with a 目标检查表, a background and three actions: 导出 met and its topic ended, 对账 running, 下线旧库 for the owner."""
        done, running, loose = "1" * 32, "2" * 32, "3" * 32
        self.thread(done, "导出账单", 41, status="done", final_text="做完了")
        self.thread(running, "对账", 42, status="running", phase="核对金额")
        self.thread(loose, "旧库迁移", 43, status="done", final_text="做完了")
        pc, pa = checklist(), actions()

        def change(record):
            pc.apply(record, [{"criterion": "导出 2024 年账单", "title": "导出账单", "topic": done, "state": "done", "evidence": "/absolute/out.csv"},
                              {"criterion": "对账一致", "title": "对账", "topic": running, "needs": ["c1"]},
                              {"criterion": "旧库下线", "needs": ["c1"], "gap": "等用户点头", "waiting_on": "owner"}], now=NOW)
            pa.apply(record, [{"title": "导出", "items": ["c1"], "topics": [done], "note": "做完了"},
                              {"title": "对账", "items": ["c2"], "topics": [running], "note": "核对中：金额"},
                              {"title": "下线旧库", "items": ["c3"], "note": "等你定日期"},
                              {"title": "不做的", "state": "dropped"}], now=NOW)
            if background:
                record["lead_background"] = {"text": background, "at": NOW, "job": "lead-1"}
        projects.update(self.state, PID, change)
        return done, running, loose

    def test_the_pack_has_a_short_brief_before_the_checklist_and_only_with_collab_on(self):
        self.brief()
        record = self.reload()
        full = project_lead.state_pack(self.state, record, "lead-1", full=True, receipts=[])
        self.assertNotIn("简报", full)  # Off: the pack is as it was.
        mock.patch.dict(os.environ, COLLAB).start()
        self.addCleanup(mock.patch.stopall)
        full = project_lead.state_pack(self.state, record, "lead-1", full=True, receipts=[])
        block = full[full.index("简报（"):full.index("目标检查表（")]
        self.assertEqual(block.strip().splitlines(), [
            "简报（3 个动作，另有 1 个不做了）：",
            "背景：用户用 Covey 跑本机飞书机器人，要迁账单到新库。",
            "- a1 导出 · 做完",
            "- a2 对账 · 在做 · 没满足 c2 · 现状：核对中：金额",
            "- a3 下线旧库 · 等你 · 没满足 c3 · 现状：等你定日期",
            "还没挂到条目上的话题：T43"])
        self.assertLess(full.index("话题（3 个"), full.index("简报（"))
        resumed = project_lead.state_pack(self.state, record, "lead-1", full=False, receipts=[])
        self.assertNotIn("背景：", resumed)  # The background is said once, in a new session.
        self.assertIn("- a3 下线旧库 · 等你", resumed)
        self.assertIn("简报（3 个动作", project_lead.read_only_pack(self.state, record))

    def test_the_background_is_cut_in_the_pack_the_unmapped_topics_are_eight_and_a_count_and_no_brief_is_one_line(self):
        mock.patch.dict(os.environ, COLLAB).start()
        self.addCleanup(mock.patch.stopall)
        empty = project_lead.state_pack(self.state, self.reload(), "lead-1", full=True, receipts=[])
        self.assertIn(project_lead.BRIEF_EMPTY, empty)
        self.assertEqual(empty.count("简报"), 1)  # One sentence and nothing else.
        for number in range(10):
            self.thread(f"{number:x}" * 32, f"话题 {number}", 50 + number, status="done", final_text="好")
        projects.update(self.state, PID, lambda record: record.update(lead_background={"text": "背" * 200, "at": NOW, "job": "j"}))
        pack = project_lead.state_pack(self.state, self.reload(), "lead-1", full=True, receipts=[])
        self.assertIn("背景：" + "背" * 119 + "…\n", pack)
        self.assertIn("动作：还没写（project_checklist 的 actions 拆 3–8 个）", pack)
        self.assertIn("还没挂到条目上的话题：T50、T51、T52、T53、T54、T55、T56、T57 等 10 个", pack)
        self.assertNotIn(project_lead.BRIEF_EMPTY, pack)
        # Actions and no background: the lead is asked for one in a new session, not in a resumed one.
        projects.update(self.state, PID, lambda record: (record.pop("lead_background"), actions().apply(record, [{"title": "导出"}], now=NOW)))
        self.assertIn("背景：还没写（project_goal 的 background）", project_lead.state_pack(self.state, self.reload(), "lead-1", full=True, receipts=[]))
        self.assertNotIn("背景：", project_lead.state_pack(self.state, self.reload(), "lead-1", full=False, receipts=[]))

    def test_the_pack_lists_the_latest_done_actions_folds_the_older_and_counts_only_what_the_owner_let_go(self):
        """A long project's done actions stay (no drop to make room): the pack gives the BRIEF_DONE_SHOWN latest a line each
        (done at the same time: the one written later) and the older one line of ids; the tool's detail folds none. The head's
        不做了 counts what delivered nothing: an action dropped with no item, or dropped with its items (the owner gave it up);
        not one dropped once an item of it was done."""
        pc, pa = checklist(), actions()
        count = project_lead.BRIEF_DONE_SHOWN + 3

        def change(record):
            for n in range(1, count + 1):
                pc.apply(record, [{"criterion": f"第 {n} 件", "title": f"第 {n} 件", "state": "done", "evidence": f"提交 {n:07x}"}],
                         now=NOW + min(n, 3))  # c3..c8 done at the same time.
            pc.apply(record, [{"criterion": "放弃的", "title": "放弃的", "state": "dropped", "gap": "用户说不做了"}], now=NOW + 9)
            pa.apply(record, [{"title": f"动作 {n}", "items": [f"c{n}"]} for n in range(1, count + 1)], now=NOW + 20)
            pa.apply(record, [{"title": "做完后标了不做了", "items": ["c1"], "state": "dropped"},
                              {"title": "用户说不做", "state": "dropped"},
                              {"title": "条目一起不做了", "items": [f"c{count + 1}"], "state": "dropped"}], now=NOW + 21)
        projects.update(self.state, PID, change)
        record = self.reload()
        block = project_lead.brief_block(self.state, record, [], full=False)
        older = count - project_lead.BRIEF_DONE_SHOWN
        self.assertEqual(block.splitlines(), [
            f"简报（{count} 个动作，另有 2 个不做了）：",
            *(f"- a{n} 动作 {n} · 做完" for n in range(older + 1, count + 1)),
            f"- 更早做完的 {older} 个：" + "、".join(f"a{n}" for n in range(1, older + 1))])
        detail = project_lead.brief_block(self.state, record, [], full=False, detail=True)
        self.assertNotIn("更早做完的", detail)
        self.assertIn("- a1 动作 1 · 做完 · 条目 c1 · 话题 没有", detail)
        self.assertEqual(project_lead.id_list(["a1", "a2", "a3"], 2, "个"), "a1、a2 等 3 个")

    def test_a_resumed_session_folds_the_items_met_into_one_line(self):
        # W2-C: a resumed session has had them whole; a new one, a consult and the tool's answer still get each line.
        mock.patch.dict(os.environ, COLLAB).start()
        self.addCleanup(mock.patch.stopall)
        self.world()
        record = self.reload()
        resumed = project_lead.state_pack(self.state, record, "lead-1", full=False, receipts=[])
        # The items with no short title are named under the head, a folded one too.
        self.assertIn("目标检查表（2 条：1 条满足或不做了，1 条没满足）：\n缺短标题 2 条（c1、c2），下次改检查表时一并补上 title"
                      "（不超过 14 字，网页上就用它叫这一条）。\n- 满足或不做了：c2（续接的会话里只列 id）", resumed)
        self.assertNotIn("- c2 · 满足 · （缺短标题） · 对账一致", resumed)
        self.assertIn("- c1 · 没满足 · （缺短标题） · 导出 2024 年账单", resumed)
        self.assertIn("⚠️ c2 标了满足，但它依赖的 c1 还没满足", resumed)  # What to look into stays.
        whole = project_lead.state_pack(self.state, record, "lead-1", full=True, receipts=[])
        self.assertIn("- c2 · 满足 · （缺短标题） · 对账一致", whole)
        self.assertNotIn("满足或不做了：c2", whole)
        rows = project_lead.member_rows(self.state, record)
        self.assertIn("- c2 · 满足 · （缺短标题） · 对账一致", project_lead.checklist_block(self.state, record, rows, detail=True))

    def test_an_item_says_the_topics_that_took_part_when_the_tool_shows_the_checklist_in_detail(self):
        mock.patch.dict(os.environ, COLLAB).start()
        self.addCleanup(mock.patch.stopall)
        done, running, _ = self.brief()
        projects.update(self.state, PID, lambda record: checklist().apply(record, [{"id": "c2", "topics": [done]}], now=NOW + 1))
        record = self.reload()
        rows = project_lead.member_rows(self.state, record)
        self.assertNotIn("参与的话题", project_lead.checklist_block(self.state, record, rows))
        self.assertIn("- c2 · 没满足 · 「对账」 · 对账一致 · T42（在做） · 参与的话题 T41 · 依赖 c1（满足）",
                      project_lead.checklist_block(self.state, record, rows, detail=True))
        # An item with no main topic names the first that took part, and still says the others.
        projects.update(self.state, PID, lambda record: checklist().apply(record, [{"id": "c3", "topics": [done, running]}], now=NOW + 2))
        record = self.reload()
        self.assertIn("- c3 · 没满足 · （缺短标题） · 旧库下线 · T41（做完） · 参与的话题 T42",
                      project_lead.checklist_block(self.state, record, rows, detail=True))
        self.assertIn("- c3 · 没满足 · （缺短标题） · 旧库下线 · T41（做完） · 依赖 c1", project_lead.checklist_block(self.state, record, rows))
        self.assertIn("缺短标题 1 条（c3），下次改检查表时一并补上 title（不超过 14 字", project_lead.checklist_block(self.state, record, rows))

    def test_a_delivery_that_ends_says_what_its_item_unlocks_and_what_those_still_wait_on(self):
        mock.patch.dict(os.environ, COLLAB).start()
        self.addCleanup(mock.patch.stopall)
        checkpoint = "c" * 32
        projects.update(self.state, PID, lambda record: checklist().apply(record, [
            {"criterion": "导出", "topic": THREAD}, {"criterion": "对账", "needs": ["c1"]}, {"criterion": "上线", "needs": ["c1", "c4"]},
            {"criterion": "审批"}, {"criterion": "归档", "needs": ["c2"]}, {"criterion": "已做", "needs": ["c1"], "state": "done", "evidence": "x.md"},
            {"criterion": "另一个话题的", "topics": [checkpoint]}], now=NOW))
        receipts = [project_lead.add_receipt(self.state, PID, "thread_end", "T41 的任务 #41 做完：导出好了", thread=THREAD),
                    project_lead.add_receipt(self.state, PID, "thread_end", "T9 做完", thread=checkpoint)]
        inbox = project_lead.inbox_block(self.state, receipts, self.reload())
        self.assertIn("（它交付的 c1 还没满足；满足后 c2 可开始、c3 还在等 c4）", inbox)  # c6 is met, c5 lies further on.
        self.assertIn("（它交付的 c7 还没满足）", inbox)  # Nothing waits on c7: as before.
        projects.update(self.state, PID, lambda record: checklist().apply(record, [{"id": "c1", "state": "done", "evidence": "y.md"}], now=NOW + 1))
        self.assertNotIn("它交付的 c1", project_lead.inbox_block(self.state, receipts, self.reload()))  # Met: no hint.
        mock.patch.dict(os.environ, {turn_source.SWITCH: "0"}).start()
        self.assertEqual(project_lead.inbox_block(self.state, receipts, self.reload()),
                         "自上次唤醒以来的收件箱：\n" + "\n".join(map(project_lead.receipt_line, receipts)))  # Off: a line each, as before.

    def test_the_rules_say_the_brief_in_two_sentences_with_collab_on_only(self):
        rules = project_lead.lead_rules()
        for words in ("简报", "background", "actions", "action/item"):
            self.assertNotIn(words, rules)
        mock.patch.dict(os.environ, COLLAB).start()
        self.addCleanup(mock.patch.stopall)
        on = project_lead.lead_rules()
        self.assertEqual([line for line in on.splitlines() if line in rules.splitlines()], rules.splitlines())  # What was there stays.
        self.assertEqual(project_lead.COLLAB_RULES[-1][:5], "- 简报：")
        added = [rule for rule in project_lead.COLLAB_RULES if rule.startswith("- 简报：")]
        self.assertEqual(len(added), 1)
        for words in ("project_goal 的 background", "project_checklist 的 actions", "3–8 个动作", "action/item"):
            self.assertIn(words, added[0])


class BatchTest(Loop):
    """L2: what wakes the lead, 协作 on (COVEY_PROJECT_AUTOWAKE=1, so every ordinary receipt may)."""

    def setUp(self):
        super().setUp()
        self.autowake()
        mock.patch.dict(os.environ, COLLAB).start()

    def reset(self):
        shutil.rmtree(project_lead.inbox_dir(self.state, PID), ignore_errors=True)
        self.queued.clear()

    def test_topics_that_end_together_wake_the_lead_once(self):
        self.receipt(at=NOW)
        self.receipt(text="T42 做完了", at=NOW + 5)
        self.loop.tick(NOW + 10)
        self.assertEqual(self.queued, [])
        self.loop.tick(NOW + 5 + 19)
        self.assertEqual(self.queued, [])
        self.loop.tick(NOW + 5 + 20)  # COVEY_PROJECT_BATCH_SECONDS unset: 20.
        self.assertEqual([message for message, _ in self.queued], [f"lead-{PID}-1"])
        self.assertEqual(len(project_lead.take_receipts(self.state, PID, f"lead-{PID}-1")), 2)  # One turn reads both.

    def test_a_steady_trickle_waits_no_longer_than_the_stretch(self):
        for n in range(6):  # One every 15 s: each comes within the 20 s window of the one before.
            self.receipt(text=f"T4{n} 做完了", at=NOW + 15 * n)
            self.loop.tick(NOW + 15 * n + 1)
        self.assertEqual(self.queued, [])
        self.loop.tick(NOW + 20 * 4)  # The newest came 5 s ago; the oldest waited four windows.
        self.assertEqual(len(self.queued), 1)

    def test_a_start_or_a_choice_wakes_at_once_a_question_or_a_gap_after_a_moment(self):
        # W2-C: questions held and 协作 gaps that come together wake once, QUICK_SECONDS after the newest.
        for kind, wait in (("start", 0), ("owner_choice", 0), ("question", project_loop.QUICK_SECONDS),
                           (collab.RECEIPT_GAP, project_loop.QUICK_SECONDS)):
            with self.subTest(kind=kind):
                self.reset()
                self.receipt(at=NOW)
                self.receipt(kind, "要看的", at=NOW)
                self.loop.tick(NOW + 1)
                self.assertEqual(len(self.queued), 0 if wait else 1)
                if wait:
                    self.loop.tick(NOW + wait)
                    self.assertEqual(len(self.queued), 1)  # Not the ordinary window: the urgent one's.

    def test_a_consults_receipt_wakes_nobody_and_does_not_hold_the_others_back(self):
        project_lead.add_receipt(self.state, PID, collab.RECEIPT_ANSWERED, "T41 请 T55 协助：已答复：好", thread=THREAD, at=NOW)
        self.loop.tick(NOW + 300)
        self.assertEqual(self.queued, [])
        self.receipt(at=NOW + 300)
        project_lead.add_receipt(self.state, PID, collab.RECEIPT_ANSWERED, "T41 请 T56 协助：已答复：好", thread=THREAD, at=NOW + 315)
        self.loop.tick(NOW + 300 + 20)
        self.assertEqual(len(self.queued), 1)

    def test_the_window_can_be_set_and_zero_or_the_switch_off_wakes_at_the_next_look(self):
        self.assertEqual(project_loop.batch_seconds(), float(project_loop.BATCH_SECONDS))
        with mock.patch.dict(os.environ, {turn_source.SWITCH: "0"}):
            self.assertEqual(project_loop.batch_seconds(), 0.0)
            self.reset()
            self.receipt(at=NOW)
            self.loop.tick(NOW + 1)
            self.assertEqual(len(self.queued), 1)
        with mock.patch.object(project_loop, "BATCH_SECONDS", 0):
            self.reset()
            self.receipt(at=NOW)
            self.loop.tick(NOW + 1)
            self.assertEqual(len(self.queued), 1)


class RetellTest(Case):
    """L2: one result, told once, with consults in the inbox."""

    def wake_reported(self, kind="thread", acted=False):
        wake = f"lead-{PID}-1"
        project_lead.take_receipts(self.state, PID, wake)
        note = {"id": "n1", "at": NOW, "text": "T41 出了报告，T55 也确认了", "report": True, "kind": kind, "job": wake}
        projects.update(self.state, PID, lambda record: record.update(
            style={"report": "verbose"}, notes=[note], **({"acted": [{"job": wake, "what": "send", "at": NOW}]} if acted else {})))
        return project_loop.reported(self.state, LEAD, wake)

    def test_a_wake_that_read_a_result_the_owner_was_sent_and_a_consults_receipt_does_not_retell_them(self):
        project_lead.add_receipt(self.state, PID, "thread_end", "T41 的任务 #41 做完：报告写好了", thread=THREAD, relayed=True)
        project_lead.add_receipt(self.state, PID, collab.RECEIPT_ANSWERED, "T41 请 T55 协助：已答复：一致", thread=THREAD)
        self.assertFalse(self.wake_reported("thread"))
        self.assertTrue(project_loop.told_already(self.state, PID, f"lead-{PID}-1"))
        self.assertTrue(self.wake_reported("note"))  # Under verbose, general notes go through.
        self.assertTrue(self.wake_reported("milestone"))  # Its own judgment goes.
        # Work handed out no longer sends anything of its own (W1-A C4: report notes and questions are the channels).
        self.assertFalse(self.wake_reported("thread", acted=True))

    def test_a_wake_that_read_only_consults_receipts_retells_none_of_them(self):
        project_lead.add_receipt(self.state, PID, collab.RECEIPT_ANSWERED, "T41 请 T55 协助：已答复：一致", thread=THREAD)
        self.assertFalse(self.wake_reported("thread"))

    def test_a_result_the_owner_was_not_sent_beside_a_consults_receipt_is_the_leads_to_tell(self):
        project_lead.add_receipt(self.state, PID, "thread_end", "T41 的任务 #41 做完：报告写好了", thread=THREAD)
        project_lead.add_receipt(self.state, PID, collab.RECEIPT_ANSWERED, "T41 请 T55 协助：已答复：一致", thread=THREAD)
        self.assertTrue(self.wake_reported("thread"))


class ConsultTokensTest(Case):
    """L2: a consult's turn spends its project's budget (package C's handoff 7.1)."""

    def setUp(self):
        super().setUp()
        self.thread(THREAD, "汇总", 41)
        self.outside = "f" * 32
        write_topic(self.state, topic_id=self.outside, chat_id=CHAT, harness_id="claude", topic_number=55)

    def consult(self, integrator, helper, collab_id="c0ffee12", status="done"):
        channel = collab.channel_id(collab_id, helper)
        ask = collab_records.new_ask(collab_id, to=helper, frm=integrator, number=1, text="基线是哪版？", channel=channel, now=NOW)
        record = collab_records.new_record(collab_id, CHAT, root={"message_id": "om_root", "job_key": "om_root", "job_id": 40,
                                                                  "topic": integrator},
                                           integrator=collab_records.participant(integrator, collab.TOPIC),
                                           helpers=[collab_records.participant(helper, collab.TOPIC)], goal_rev=40, source={}, now=NOW)
        collab_records.change(self.state, collab_id, lambda current: {**record, "asks": [ask]})
        write_topic(self.state, topic_id=channel, chat_id=CHAT, harness_id="claude",
                    collab_channel={"collab": collab_id, "helper": helper, "integrator": integrator})
        message = collab.ask_message(ask["id"])
        source = turn_source.make(turn_source.ASK, asserted_by=turn_source.PARTY_TOPIC, origin={"topic": integrator},
                                  collab=collab_id, ask=ask["id"])
        write_job(self.state, job_key(message, 77), topic_id=channel, chat_id=CHAT, job_id=77, message_id=message, status=status,
                  input_tokens=2000, output_tokens=100, turn_source=source, final_text="基线是 v1.8")
        return make_job(job_id=77, chat_id=CHAT, message_id=message, topic_id=channel)

    def after(self, job):
        project_loop.after_runner(self.logs.append, self.state, job)

    def test_a_consults_tokens_count_once_in_its_integrators_project_and_leave_no_receipt(self):
        job = self.consult(THREAD, self.outside)
        self.after(job)
        self.after(job)
        self.assertEqual(self.reload()["tokens_used"], 2100)
        self.assertEqual(project_loop.unread(self.state, PID), [])
        self.assertEqual(project_library.entries(self.state, PID), [])

    def test_an_integrator_in_no_project_charges_the_helpers(self):
        self.after(self.consult(self.outside, THREAD))
        self.assertEqual(self.reload()["tokens_used"], 2100)

    def test_neither_in_a_project_a_turn_not_ended_or_a_record_gone_counts_nothing(self):
        self.after(self.consult(self.outside, "e" * 32))
        self.assertNotIn("tokens_used", self.reload())
        self.after(self.consult(THREAD, self.outside, collab_id="c0ffee13", status="running"))
        self.assertNotIn("tokens_used", self.reload())
        job = self.consult(THREAD, self.outside, collab_id="c0ffee14")
        (self.state / "collab" / "c0ffee14.json").unlink()
        self.after(job)
        self.assertNotIn("tokens_used", self.reload())

    def test_the_budget_counts_them(self):
        with mock.patch.dict(os.environ, {projects.BUDGET_ENV: "2000"}):
            self.after(self.consult(THREAD, self.outside))
            self.assertEqual(project_loop.hold(self.reload(), NOW), "tokens")


class GroundsTest(ToolsCase):
    """M5: project_answer's grounds, 协作 and the triage on; a member topic's choice question held for the lead."""

    def setUp(self):
        super().setUp()
        mock.patch.dict(os.environ, {**COLLAB, **TRIAGE}).start()
        self.addCleanup(mock.patch.stopall)
        self.topic = self.tool("project_topic_start", request_id="m1", title="导出旧账单", prompt="把旧库账单导出", workspace="project",
                               readonly=True, why="脚本在这个仓库")["data"]["topic_id"]
        self.path = self.state / "questions" / (TOKEN + ".json")
        write_json(self.path, question(topic=self.topic, job_key="x-1"), ensure_ascii=False)
        # Asked while the lead was idle (W1-A C4 ③: a busy lead's question goes to the owner at once); the wake-up's turn,
        # ``lead-job``, answers it.
        mock.patch.object(project_loop, "lead_busy", return_value=False).start()
        flow.Triage(runtime=SimpleNamespace(log=print), cards=mock.Mock())._route(SimpleNamespace(state_dir=self.state),
                                                                                 read_object(self.path))
        self.label = label_of(self.state, self.topic)
        app = self.env.topics.target(self.state, self.topic, CHAT)[0]
        self.submit = mock.patch.object(app.questions, "submit_answer", side_effect=self.landed).start()

    def landed(self, ctx, chat, token, fields, event_id, *, by=None):
        path = self.state / "questions" / (token + ".json")
        write_json(path, {**read_object(path), "status": "answered", "answers": {"0": {"answers": ["旧版"]}}}, ensure_ascii=False)

    def hold(self, token):
        """Another choice question of the topic, held for the lead."""
        path = self.state / "questions" / (token + ".json")
        write_json(path, question(topic=self.topic, job_key="x-" + token[:4], token=token), ensure_ascii=False)
        flow.Triage(runtime=SimpleNamespace(log=print), cards=mock.Mock())._route(SimpleNamespace(state_dir=self.state),
                                                                                 read_object(path))
        return path

    def answer(self, evidence=None):
        args = {"thread": self.label, "answers": {"0": "旧版"}}
        if evidence is not None:
            args["evidence"] = evidence
        return self.tool("project_answer", **args)

    def owner_answer(self, token="d" * 16, text="主人答：用哪个库版本？→旧版") -> str:
        """A line of the owner's answer to an earlier question card: his, with its origin (level owner), a 当前决定."""
        record = {"token": token, "topic_id": self.topic, "job_id": 3, "questions": CHOICE, "answers": {"0": {"answers": ["旧版"]}}}
        [(entry, _)] = legacy_memory.note_answers(self.state, PID, record, [{"index": 1, "item": "0", "text": text}])
        return entry["id"]

    def meta(self, entry, **fields):
        project_memory._edit(self.state, PID, lambda rows, meta: meta.__setitem__(entry, {**meta.get(entry, {}), **fields}))

    def still_held(self):
        self.submit.assert_not_called()
        self.assertEqual(triage.state(read_object(self.path)), triage.HELD)

    def test_without_evidence_nothing_is_answered_and_the_question_stays_the_leads(self):
        answer = self.answer()
        self.assertFalse(answer["ok"])
        self.assertEqual(answer["data"]["refused"], "evidence")
        self.assertIn("要写 evidence", answer["text"])
        self.still_held()

    def test_the_leads_own_notes_alone_are_refused_and_it_is_told_to_escalate(self):
        lead, _ = project_memory.add(self.state, PID, "这个专项一律用旧版", "decision", "lead")
        answer = self.answer([lead["id"]])
        self.assertFalse(answer["ok"])
        for words in ("没有替用户答", "负责人记的", "project_escalate"):
            self.assertIn(words, answer["text"])
        self.still_held()

    def test_an_owners_older_line_with_no_origin_is_no_ground_alone(self):
        old, _ = project_memory.add(self.state, PID, "以后都用旧版", "constraint", "owner")  # No origin: level agent.
        answer = self.answer([old["id"]])
        self.assertFalse(answer["ok"])
        self.assertIn("无出处", answer["text"])
        self.still_held()

    def test_a_voided_done_superseded_once_only_or_made_up_line_is_refused(self):
        voided, done, superseded, once, good = (self.owner_answer(token * 16) for token in "12345")
        project_memory.delete(self.state, PID, voided)
        self.meta(done, valid="done")
        self.meta(superseded, valid="superseded", superseded_by=good)
        project_memory.fix(self.state, PID, once, "once", origin={"message_id": "om_fix1"})
        for evidence, words in (([voided], "已作废"), ([done], "收起了"), ([superseded], "收起了"),
                                ([once], "只限当次"), (["0123456789abcdef-9"], "不在这个专项的记忆里"),
                                ([good, "0123456789abcdef-9"], "不在这个专项的记忆里"), ([good, voided], "已作废")):
            with self.subTest(evidence=evidence):
                answer = self.answer(evidence)
                self.assertFalse(answer["ok"])
                self.assertIn(words, answer["text"])
                self.assertIn("project_escalate", answer["text"])
                self.still_held()

    def test_the_owners_line_that_holds_answers_and_the_grounds_are_on_the_answer_and_its_row(self):
        owner = self.owner_answer()
        lead, _ = project_memory.add(self.state, PID, "旧版兼容现有脚本", "fact", "lead")
        answer = self.answer([f"〔{owner}〕", lead["id"]])  # Copied from the pack with its brackets.
        self.assertTrue(answer["ok"], answer)
        note = self.submit.call_args.args[3]["supplement"]
        self.assertTrue(note.startswith("（负责人替用户答的，依据："), note)
        self.assertIn(f"{owner} 你定的·决定「主人答：用哪个库版本？→旧版」", note)
        self.assertIn(f"{lead['id']} 负责人记的·资料", note)
        row = self.reload()["triage"][-1]
        self.assertTrue(row["text"].startswith("答了（依据 你定的·决定、负责人记的·资料）："), row["text"])
        self.assertEqual([(item["ref"], item["level"]) for item in row["evidence"]],
                         [(owner, turn_source.LEVEL_OWNER), (lead["id"], turn_source.LEVEL_AGENT)])
        self.assertEqual(project_facts.triage_lines(self.reload())[0][1], TOKEN)  # The 不对 button as before.
        # A 规矩 of the owner's (his own words, the message they came in kept as its origin) answers alone.
        rule, _ = project_memory.add(self.state, PID, "以后版本都选旧版，兼容现有脚本", "constraint", "owner",
                                     origin={"message_id": "om_rule1"})
        second = self.hold("e" * 16)
        answer = self.answer([rule["id"]])
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(triage.state(read_object(second)), triage.ANSWERED)
        self.assertIn(f"{rule['id']} 你定的·规矩「以后版本都选旧版", self.submit.call_args.args[3]["supplement"])
        self.assertTrue(self.reload()["triage"][-1]["text"].startswith("答了（依据 你定的·规矩）："))

    def test_the_owners_own_message_in_the_project_is_a_ground(self):
        write_job(self.state, "om_said1", topic_id=LEAD, chat_id=CHAT, job_id=9, message_id="om_said1", status="done",
                  user_text="这一批都用旧版")
        for message, why in ((f"lead-{PID}-3", "a wake-up"), ("om_other", "another topic's"), ("om_them", "someone else's")):
            topic = self.outside_topic() if why == "another topic's" else LEAD
            write_job(self.state, message, topic_id=topic, chat_id=CHAT, job_id=10, message_id=message, status="done",
                      user_text="用旧版", **({"sender_id": "ou_someone_else"} if why == "someone else's" else {}))
            with self.subTest(why=why):
                answer = self.answer([f"msg:{message}"])
                self.assertFalse(answer["ok"], answer)
                self.assertIn("不是用户在这个专项里说的话", answer["text"])
                self.still_held()
        answer = self.answer(["msg:om_said1"])
        self.assertTrue(answer["ok"], answer)
        self.assertIn("msg:om_said1 用户原话「这一批都用旧版」", self.submit.call_args.args[3]["supplement"])
        self.assertTrue(self.reload()["triage"][-1]["text"].startswith("答了（依据 用户原话）："))

    def outside_topic(self):
        topic = "a" * 32
        write_topic(self.state, {"topic_id": topic}, topic_id=topic, chat_id=CHAT, harness_id="claude", topic_number=77)
        return topic

    def test_off_and_without_evidence_nothing_is_answered_either(self):
        # W0-2 (T892 P1-5): with 协作 off the answer went through on nothing; the grounds are checked whatever 协作 says.
        os.environ.pop(turn_source.SWITCH)
        answer = self.answer()
        self.assertFalse(answer["ok"])
        self.assertEqual(answer["data"]["refused"], "evidence")
        self.still_held()
        self.assertTrue(self.answer([self.owner_answer()])["ok"])  # On the owner's grounds it goes, as with 协作 on.

    def test_off_evidence_given_is_still_checked(self):
        os.environ.pop(turn_source.SWITCH)
        answer = self.answer(["0123456789abcdef-9"])
        self.assertFalse(answer["ok"])
        self.assertIn("不在这个专项的记忆里", answer["text"])
        self.still_held()


class ListingTest(Case):
    """What the lead's MCP server lists, 协作 on and off."""

    def test_off_the_leads_tools_are_as_they_were(self):
        off_first = {"COVEY_TOPIC_FIRST": "0", turn_source.SWITCH: "0"}
        self.assertEqual([tool["name"] for tool in butler_tool_specs.lead_tools({**off_first, "COVEY_PROJECT_TRIAGE": "0"})], LEAD_NAMES)
        # project_answer asks for its evidence with 协作 off too (W0-2).
        self.assertEqual(butler_tool_specs.lead_tools({**off_first, **TRIAGE})[-2:], tuple(map(butler_tool_specs.with_evidence, butler_tool_specs.TRIAGE_TOOLS)))
        self.assertNotIn("project_checklist", [tool["name"] for tool in butler_mcp.tool_list({butler.LEAD_ENV: PID, turn_source.SWITCH: "0"})])
        self.assertNotIn("project_answer", [tool["name"] for tool in butler_tool_specs.lead_tools(off_first)])  # Triage unset is off.

    def test_on_the_lead_has_project_checklist_and_project_answer_asks_for_evidence(self):
        off_first = {"COVEY_TOPIC_FIRST": "0"}
        tools = butler_tool_specs.lead_tools({**off_first, **COLLAB, **TRIAGE})
        self.assertEqual([tool["name"] for tool in tools], [*LEAD_NAMES, "project_checklist", "project_answer", "project_escalate"])
        answer = next(tool for tool in tools if tool["name"] == "project_answer")
        self.assertEqual(answer["input_schema"]["required"], ["thread", "answers", "evidence"])
        self.assertIn("evidence", answer["input_schema"]["properties"])
        self.assertIn(butler_tool_specs.EVIDENCE_NOTE, answer["description"])
        self.assertNotIn("evidence", butler_tool_specs.TRIAGE_TOOLS[0]["input_schema"]["properties"])  # Not changed in place.
        self.assertEqual([tool["name"] for tool in butler_tool_specs.lead_tools({**off_first, **COLLAB, "COVEY_PROJECT_TRIAGE": "0"})], [*LEAD_NAMES, "project_checklist"])
        listed = [tool["name"] for tool in butler_mcp.tool_list({butler.LEAD_ENV: PID, **COLLAB})]
        self.assertIn("project_checklist", listed)
        self.assertNotIn("project_checklist", [tool["name"] for tool in butler_tool_specs.listed({**COLLAB, projects.ENV: "1"})])

    def test_the_brief_arguments_are_listed_with_collab_on_only_and_the_shared_specs_are_not_changed(self):
        woken = {butler_tool_specs.AUTOWAKE_ENV: "1"}
        off = {tool["name"]: tool for tool in butler_tool_specs.lead_tools({**woken, turn_source.SWITCH: "0"})}
        for tool in butler_tool_specs.PROJECT_TOOLS:
            self.assertEqual(off[tool["name"]], tool)  # Off: as they were.
        on = {tool["name"]: tool for tool in butler_tool_specs.lead_tools({**COLLAB, **woken})}
        for name in ("project_topic_start", "project_topic_send"):
            self.assertEqual(sorted(set(on[name]["input_schema"]["properties"]) - set(off[name]["input_schema"]["properties"])), ["action", "item"])
            self.assertEqual(on[name]["input_schema"]["required"], off[name]["input_schema"]["required"])
            self.assertEqual(on[name]["description"], off[name]["description"])
        goal = on["project_goal"]["input_schema"]
        self.assertEqual((sorted(goal["properties"]), "required" in goal, off["project_goal"]["input_schema"]["required"]),
                         (["background", "text"], False, ["text"]))
        checklist_schema = on["project_checklist"]["input_schema"]["properties"]
        self.assertEqual(sorted(checklist_schema), ["actions", "close_gaps", "items"])
        self.assertEqual(sorted(checklist_schema["actions"]["items"]["properties"]), ["id", "items", "note", "state", "title", "topics"])
        self.assertTrue({"title", "topics", "waiting_on"} <= set(checklist_schema["items"]["items"]["properties"]))
        self.assertEqual(checklist_schema["items"]["items"]["properties"]["waiting_on"]["enum"], ["owner", "none"])  # No '' (T839).
        for tool in butler_tool_specs.PROJECT_TOOLS:  # Not changed in place.
            self.assertFalse({"action", "item", "background"} & set(tool["input_schema"]["properties"]))

    def test_a_call_to_project_checklist_on_a_server_without_the_switch_is_refused(self):
        server = butler_mcp.Server({butler.STATE_ENV: str(self.state), butler.JOB_ENV: "k", butler.LEAD_ENV: PID,
                                    turn_source.SWITCH: "0"},
                                   submit=mock.Mock())
        answer = server.call({"name": "project_checklist", "arguments": {}})
        self.assertTrue(answer["isError"])
        self.assertIn("没有开 project_checklist", answer["content"][0]["text"])
        server.submit.assert_not_called()

    def test_the_leads_server_is_handed_the_switch_and_the_butlers_is_not(self):
        with mock.patch.dict(os.environ, COLLAB):
            lead = butler.mcp_config(Path("/r"), self.state, "k", sys.executable, lead=PID)
            plain = butler.mcp_config(Path("/r"), self.state, "k", sys.executable)
        self.assertEqual(lead["mcpServers"][butler.MCP_SERVER]["env"][turn_source.SWITCH], "1")
        self.assertNotIn(turn_source.SWITCH, plain["mcpServers"][butler.MCP_SERVER]["env"])
        with mock.patch.dict(os.environ, {turn_source.SWITCH: "0"}):
            off = butler.mcp_config(Path("/r"), self.state, "k", sys.executable, lead=PID)
        self.assertEqual(off["mcpServers"][butler.MCP_SERVER]["env"][turn_source.SWITCH], "0")
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(turn_source.SWITCH, None)
            default = butler.mcp_config(Path("/r"), self.state, "k", sys.executable, lead=PID)
        self.assertNotIn(turn_source.SWITCH, default["mcpServers"][butler.MCP_SERVER]["env"])


if __name__ == "__main__":
    unittest.main()
