"""返工和用户纠正都留下原因 (core/rework.py): when a check against the same problem is asked for and what meets it
(core/criteria.py), the lead told when it was not met, the owner's corrections read after a turn
(app/project/corrections.py), and what the daily scan says of a week of it (core/repeat_scan.py, the 群日报)."""
from __future__ import annotations

import dataclasses
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import test_memory_learn as learn_tests
import test_project_lead as lead_tests
from support.records import write_topic
from test_memory_learn import DM, PID

from covey.app import assist
from covey.app.memory import memory_learn
from covey.app.project import corrections, project_loop
from covey.cards import daily_briefing as cards
from covey.core import criteria, daily_briefing, project_checklist, projects, repeat_scan, rework
from covey.core.jobs import find_job_record
from covey.core.rework import FIXED_BEFORE, SAME_PLACE, THIRD_RETURN, Rework
from covey.core.scan_io import Reads
from covey.core.state import write_json
from covey.core.topics import load_topic


def row(reuse="rework", reason="漏边界", entry="停止按钮", topic="t1", **more) -> Rework:
    return Rework(**{"at": 1.0, "topic": topic, "items": (), "reuse": reuse, "job": "j", "reason": reason, "entry": entry,
                     **more})


def said(reason="漏边界", entry="停止按钮", **more) -> Rework:
    return row("", reason, entry, source=rework.OWNER, **more)


class GuardRuleTest(unittest.TestCase):
    def test_a_topics_third_return_asks_for_a_check_and_a_review_or_routine_send_is_no_return(self):
        other = dict(reason="其他")
        before = [row(**other), row("review", ""), row("routine", ""), row("same_change", ""), row(topic="t2", **other)]
        self.assertEqual(rework.returns(before, "t1"), 1)
        self.assertEqual(rework.guard_of(before, row("fix", "其他")), "")
        self.assertEqual(rework.guard_of([*before, row("fix", "其他")], row("fix", "其他")), THIRD_RETURN)
        self.assertEqual(rework.guard_of([row(**other)] * 5, row("review", "")), "")

    def test_one_reason_at_one_entry_again_asks_for_a_check_a_reason_alone_does_not(self):
        before = [row(topic="t2")]
        self.assertEqual(rework.guard_of(before, row(entry="「停止」按钮")), SAME_PLACE)  # The same words, told apart by no mark.
        self.assertEqual(rework.guard_of(before, row(entry="网页的停止按钮")), SAME_PLACE)
        self.assertEqual(rework.guard_of(before, row(entry="按钮")), "")  # Too short to say which.
        self.assertEqual(rework.guard_of(before, row(entry="问题卡")), "")
        self.assertEqual(rework.guard_of(before, row(reason="并发重启")), "")
        self.assertEqual(rework.guard_of([row(reason="其他", topic="t2")], row(reason="其他")), "")  # 其他 names no cause.
        self.assertEqual(rework.guard_of([row(reason="", entry="", topic="t2")], row(reason="", entry="")), "")

    def test_the_owner_saying_it_was_fixed_before_asks_for_a_check_of_the_return_that_answers_him(self):
        self.assertEqual(rework.guard_of([], said(again=True)), FIXED_BEFORE)
        self.assertEqual(rework.guard_of([], said()), "")
        self.assertEqual(rework.guard_of([row(topic="t2")], said()), FIXED_BEFORE)  # Returned for it once, he meets it again.
        complaint = said(again=True, guard=FIXED_BEFORE)
        answer = row(reason="多处不一致", topic="t3")
        self.assertEqual(rework.guard_of([complaint], answer), FIXED_BEFORE)
        self.assertEqual(rework.guard_of([complaint, answer], row(reason="没真生效", topic="t4")), "")
        # His first word of a problem and the return that answers it are one time, not two.
        self.assertEqual(rework.guard_of([said()], row()), "")

    def test_the_owners_lines_are_not_rework(self):
        rows = [row(), row("review", ""), said(), row("", "", "")]
        self.assertEqual([rework.is_rework(each) for each in rows], [True, False, False, True])

    def test_what_names_a_check_is_a_test_a_script_or_a_reason_for_none(self):
        for evidence in ("新加 test_stop_deadline", "tests/test_steering.py 里 2 例", "scripts/code_map.py --check 会报",
                         "不做，理由是只改一处文案", "这次不做：原因是上游的问题"):
            self.assertTrue(rework.guarded_by(evidence), evidence)
        for evidence in ("", "已修好并自测", "不做", "不做，理由是……", "加了测试"):
            self.assertFalse(rework.guarded_by(evidence), evidence)

    def test_the_top_reasons_leave_out_those_with_none_and_count_them(self):
        rows = [row(reason="漏边界"), row(reason="没真生效"), row("fix", "没真生效"), row(reason=""), row("review", "漏边界"), said()]
        self.assertEqual(rework.top_reasons(rows, 3), ([("没真生效", 2), ("漏边界", 1)], 1))


class LogTest(unittest.TestCase):
    def test_a_line_keeps_its_reason_and_one_from_before_reads_as_not_noted(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            new = row("fix", items=("c1",), approach="先写失败的测试", guard=THIRD_RETURN)
            project_checklist.note_rework(state, PID, new)
            project_checklist.note_rework(state, PID, said(again=True))
            with open(project_checklist.rework_path(state, PID), "a", encoding="utf-8") as handle:
                handle.write(json.dumps({"at": 2.0, "topic": "t", "items": [], "reuse": "rework", "job": "old"}) + "\n")
            rows = project_checklist.rework_log(state, PID)
            self.assertEqual((rows[0], rows[1]), (new, said(again=True)))
            self.assertEqual((rows[2].reason, rows[2].entry, rows[2].source), ("", "", rework.LEAD))
            self.assertEqual([each.job for each in project_checklist.reworks(state, PID)], ["j", "old"])  # His is not rework.


class GuardCriterionTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)

    def test_it_comes_after_the_topics_own_four_once_and_is_told_each_turn(self):
        write_topic(self.state, topic_id="t1", topic_number=7, criteria=["一", "二", "三", "四"])
        for _ in range(2):
            criteria.write(self.state, "t1", criteria.guarded)
        items = criteria.read(self.state, "t1")
        self.assertEqual(items, ["一", "二", "三", "四", rework.GUARD_LINE])
        self.assertIn("5. 防错：", criteria.note(items))
        self.assertEqual(load_topic(self.state, "t1")["topic_number"], 7)
        self.assertEqual(criteria.write(self.state, "gone", criteria.guarded), [])

    def test_marked_met_it_still_needs_a_name_or_a_reason(self):
        items = criteria.guarded(["改好"])

        def left(evidence):
            return criteria.unmet(items, {"criteria": [{"item": "改好", "state": "满足", "evidence": ""},
                                                       {"item": items[1], "state": "满足", "evidence": evidence}]})
        self.assertEqual(left("都处理了"), [("没满足", rework.GUARD_LINE)])
        self.assertEqual(left("长" * 300 + " test_stop_deadline"), [])  # Named past what a card shows of it.
        self.assertEqual(left("不做，理由是只改了文案"), [])


class ReceiptTest(unittest.TestCase):
    def receipt(self, evidence, status="done"):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            write_json(state / "projects" / f"{PID}.json", {"id": PID, "name": "停止体验", "chat_id": DM,
                                                            "state": projects.ACTIVE, "threads": ["t1"]})
            write_topic(state, topic_id="t1", topic_number=7, criteria=criteria.guarded(["改好"]))
            write_json(state / "cp.json", {"criteria": [{"item": "改好", "state": "满足"}, {
                "item": rework.GUARD_LINE, "state": "满足", "evidence": evidence}]})
            record = {"status": status, "job_id": 41, "final_text": "改好了", "checkpoint_path": str(state / "cp.json")}
            return project_loop.end_receipt(state, PID, "t1", "k1", record, "/r/a.md")["text"]

    def test_the_lead_is_told_when_the_check_names_nothing(self):
        self.assertEqual(self.receipt("都处理好了"),
                         f"T7 的任务 #41 做完：改好了（完成标准没满足：{rework.GUARD_MISSING}）（全文 /r/a.md）")

    def test_nothing_more_is_said_when_it_names_a_test_or_the_turn_did_not_get_done(self):
        self.assertEqual(self.receipt("新加 test_stop_deadline"), "T7 的任务 #41 做完：改好了（全文 /r/a.md）")
        self.assertNotIn("防错", self.receipt("都处理好了", status="failed"))


class SendTest(lead_tests.ToolsCase):
    """project_topic_send of work that came back: what it must say, and what becomes of it."""

    def setUp(self):
        super().setUp()
        self.data = self.tool("project_topic_start", request_id="open", title="停止修复", prompt="修停止按钮",
                              readonly=True, why="修 bug")["data"]
        self.sent = 0

    def send(self, reuse="rework", thread=None, **args):
        self.sent += 1
        return self.tool("project_topic_send", request_id=f"s{self.sent}", thread=thread or self.data["label"],
                         text="停止后还在转圈，再改一下", **({"reuse": reuse} if reuse else {}), **args)

    def rows(self):
        return project_checklist.rework_log(self.state, lead_tests.PID)

    def test_work_sent_back_says_why_and_where(self):
        for args in ({}, {"reason": "漏边界"}, {"entry": "停止按钮"}, {"reason": "没写好", "entry": "停止按钮"}):
            with self.subTest(**args):
                refused = self.send(**args)
                self.assertEqual((refused["ok"], refused["data"].get("refused")), (False, "rework"))
                self.assertIn("没真生效（", refused["text"])
                self.assertIn("reuse=review", refused["text"])
        self.assertEqual(self.rows(), [])
        self.assertTrue(self.send("fix", reason="漏边界", entry="停止按钮")["ok"])
        [line] = self.rows()
        self.assertEqual((line.reuse, line.reason, line.entry, line.source, line.guard),
                         ("fix", "漏边界", "停止按钮", rework.LEAD, ""))

    def test_a_reason_without_reuse_is_not_lost(self):
        refused = self.send("", reason="漏边界", entry="停止按钮")
        self.assertEqual((refused["ok"], refused["data"].get("refused")), (False, "rework"))
        self.assertIn("review 请审查再看一轮", refused["text"])

    def test_a_review_again_needs_no_reason_and_is_no_rework(self):
        for _ in range(4):
            self.assertTrue(self.send("review")["ok"])
        self.assertEqual(([line.reuse for line in self.rows()], project_checklist.reworks(self.state, lead_tests.PID)),
                         (["review"] * 4, []))

    def test_the_third_return_says_what_is_done_another_way(self):
        for number, reason in enumerate(("漏边界", "界面文案"), 1):
            self.assertTrue(self.send(reason=reason, entry=f"入口{number}")["ok"])
        refused = self.send(reason="没真生效", entry="停止按钮")
        self.assertEqual((refused["ok"], refused["data"].get("refused")), (False, "rework"))
        self.assertIn("已经退回过 2 次，这是第 3 次。补填 approach", refused["text"])
        self.assertEqual(len(self.rows()), 2)
        sent = self.send(reason="没真生效", entry="停止按钮", approach="先写能复现的测试再改")
        self.assertTrue(sent["ok"], sent)
        self.assertIn("它的完成标准加了一条“防错”", sent["text"])
        line = self.rows()[-1]
        self.assertEqual((line.approach, line.guard), ("先写能复现的测试再改", THIRD_RETURN))
        self.assertEqual(criteria.read(self.state, self.data["topic_id"])[-1], rework.GUARD_LINE)
        told = "".join(path.read_text(encoding="utf-8")
                       for path in (self.state / "topics" / self.data["topic_id"]).glob("*.jsonl"))
        self.assertIn("这次换的做法：先写能复现的测试再改", told)
        self.assertIn(rework.GUARD_LINE, told)

    def test_one_reason_at_one_entry_of_another_topic_asks_for_a_check(self):
        other = self.tool("project_topic_start", request_id="open2", title="问题卡修复", prompt="修问题卡",
                          readonly=True, why="修 bug")["data"]
        self.assertTrue(self.send(reason="多处不一致", entry="停止按钮")["ok"])
        self.assertEqual(criteria.read(self.state, self.data["topic_id"]), [])
        self.assertIn("同一原因在同一入口又出现", self.send(thread=other["label"], reason="多处不一致", entry="停止按钮")["text"])
        self.assertEqual(criteria.read(self.state, other["topic_id"]), [rework.GUARD_LINE])

    def test_a_call_made_again_is_one_return(self):
        for _ in range(2):  # The answer lost, the same request once more.
            sent = self.tool("project_topic_send", request_id="again", thread=self.data["label"], text="再改一下",
                             reuse="rework", reason="漏边界", entry="停止按钮")
            self.assertTrue(sent["ok"], sent)
        self.assertEqual(len(self.rows()), 1)


class CorrectionCase(learn_tests.Case):
    """One owner's turn in a project: ``self.read(answer)`` is what came of it with the small model's ``answer``."""
    role = projects.MEMBER

    def setUp(self):
        super().setUp()
        write_json(self.state / "projects" / f"{PID}.json", {
            "id": PID, "name": "停止体验", "chat_id": DM, "state": projects.ACTIVE, "threads": ["t1", "t2"],
            "lead_topic_id": "t1" if self.role == projects.LEAD else "lead"})
        for number, topic in enumerate(("t1", "t2"), 7):
            role = self.role if topic == "t1" else projects.MEMBER
            write_topic(self.state, topic_id=topic, topic_number=number, project={"id": PID, "role": role})

    def after(self, job):
        """What ``after_turn`` hands to the reading thread, [] for none."""
        works, topics = [], mock.Mock(apps={})
        with mock.patch.object(assist, "route", return_value=assist.Route(assist.Choice("claude"))), \
                mock.patch.object(memory_learn, "start", side_effect=lambda work: works.append(work) or True):
            corrections.after_turn(mock.Mock(runtime=self.runtime, topics=topics), mock.Mock(), job, self.ctx)
        return works

    def read(self, answer, text="停止还是要点两次，这个之前不是修过么", **turn):
        self.asked = []
        job = self.turn(text, **turn)
        [work] = self.after(job)

        def ask(feature, system, data, **kwargs):
            self.asked.append((feature, json.loads(data)))
            return learn_tests.envelope(answer)
        with mock.patch.object(assist, "ask", side_effect=ask):
            work()
        self.record = find_job_record(self.state, job.message_id)
        return [each for each in project_checklist.rework_log(self.state, PID) if each.source == rework.OWNER]


def found(quote="停止还是要点两次", reason="没真生效", entry="停止按钮", **more) -> dict:
    return {"quote": quote, "reason": reason, "entry": entry, **more}


class CorrectionTest(CorrectionCase):
    def test_what_he_says_is_wrong_is_noted_with_its_reason_and_entry_and_never_his_words(self):
        [line] = self.read({"corrections": [found()]})
        self.assertEqual((line.topic, line.job, line.reason, line.entry, line.again, line.guard),
                         ("t1", self.record["key"], "没真生效", "停止按钮", False, ""))
        self.assertEqual(self.record[corrections.READ]["state"], "done")
        kept = project_checklist.rework_path(self.state, PID).read_text(encoding="utf-8") + "".join(map(str, self.logs))
        self.assertNotIn("点两次", kept)
        self.assertEqual(criteria.read(self.state, "t1"), [])

    def test_a_problem_fixed_before_puts_the_check_on_his_topic_and_tells_the_lead(self):
        [line] = self.read({"corrections": [found(again=True)]})
        self.assertEqual(line.guard, FIXED_BEFORE)
        self.assertEqual(criteria.read(self.state, "t1"), [rework.GUARD_LINE])
        [receipt] = [item for item in project_loop.receipts(self.state, PID) if item["kind"] == corrections.RECEIPT]
        self.assertIn("“停止按钮”", receipt["text"])
        self.assertIn("T7 的完成标准已加“防错”一条", receipt["text"])
        self.assertTrue(receipt["passive"])

    def test_a_line_the_model_made_up_or_worded_its_own_way_is_dropped(self):
        self.assertEqual(self.read({"corrections": [found(quote="停止要点三次"), found(reason="不好用"), found(entry=" "),
                                                    "停止"]}), [])
        self.assertEqual(self.record[corrections.READ]["count"], 0)

    def test_one_place_said_twice_in_one_message_is_one_line_and_no_earlier_time(self):
        lines = self.read({"corrections": [found(), found(quote="这个之前不是修过么")]})
        self.assertEqual([(line.entry, line.guard) for line in lines], [("停止按钮", "")])

    def test_what_the_model_is_given(self):
        text = "> 引用 负责人：\n> 停止修好了\n停止还是要点两次\n\n收到的附件（已下载到本地）：\n- 图片 1: `/x/y.png`"
        project_checklist.note_rework(self.state, PID, row(entry="问题卡"))
        self.read({"corrections": []}, text)
        [(feature, data)] = self.asked
        self.assertEqual(feature, assist.CORRECTION)
        self.assertEqual(data, {"said": "停止还是要点两次 [附图]", "quoted": "引用 负责人： 停止修好了", "reply": "结论：可以",
                                "entries": ["问题卡"]})

    def test_only_his_own_message_in_a_project_is_read_and_once(self):
        job = self.turn("停止还是要点两次")
        self.assertEqual(len(self.after(job)), 1)
        self.assertEqual(self.after(job), [])  # Its end seen again (the Bridge restarted).
        for fields in (dict(status="failed"), dict(sender="ou_other"), dict(key="main-tok9"), dict(key="revisit-ab-1-0"),
                       dict(user_text="[Bridge 叫醒] 停止还是要点两次"), dict(key="answer-0123456789abcdef"),
                       dict(turn_source={"v": 1, "kind": "answer", "asserted_by": "owner"}),
                       dict(turn_source={"v": 1, "kind": "lead", "asserted_by": "lead"}),
                       dict(user_text="收到的附件（已下载到本地）：\n- 图片 1: `/x/y.png`")):
            with self.subTest(**fields):
                self.assertEqual(self.after(self.turn(**{"user_text": "停止还是要点两次", **fields})), [])
        write_topic(self.state, topic_id="t1", topic_number=7)  # In no project.
        self.assertEqual(self.after(self.turn("停止还是要点两次")), [])

    def test_an_answer_of_no_such_shape_leaves_the_turn_unread_and_says_so(self):
        self.assertEqual(self.read({"route": "new"}), [])
        self.assertEqual(self.record[corrections.READ]["state"], "failed")
        self.assertTrue(any("reason=bad_output" in line for line in self.logs))


class CorrectionToLeadTest(CorrectionCase):
    role = projects.LEAD

    def test_the_check_goes_where_the_lead_sent_the_work_in_that_turn(self):
        text = "停止还是要点两次，这个之前不是修过么"
        with mock.patch.object(project_checklist, "rework_log", return_value=[row(topic="t2", job="om_5")]):
            self.read({"corrections": [found(again=True)]}, text)
        self.assertEqual(self.record["key"], "om_5")
        self.assertEqual((criteria.read(self.state, "t1"), criteria.read(self.state, "t2")), ([], [rework.GUARD_LINE]))

    def test_not_sent_yet_the_lead_is_told_to_write_it(self):
        self.read({"corrections": [found(again=True)]})
        [receipt] = [item for item in project_loop.receipts(self.state, PID) if item["kind"] == corrections.RECEIPT]
        self.assertIn("派人修时 entry 写“停止按钮”，完成标准里要写新加的测试名、检查脚本或不做的理由", receipt["text"])


class RepeatScanTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root, self.now = Path(tmp.name), time.time()
        self.repo = self.root / "repo"
        self.landed = self.repo / ".git" / "covey-land" / "results"
        self.landed.mkdir(parents=True)

    def land(self, topics, flaky, days=1.0):
        names = [f"topic-{topic}-0123abcd" for topic in topics]
        at = time.strftime("%Y-%m-%dT%H:%M:%S+0800", time.gmtime(self.now - days * 86400 + 8 * 3600))
        for name in names:
            write_json(self.landed / f"{name}.json", {"name": name, "batch": names, "at": at, "flaky": flaky})

    def release(self, stamp, batch, flaky):
        folder = self.root / "deploy-runs" / f"20261222-{stamp}-1-autorelease"
        folder.mkdir(parents=True)
        write_json(folder / "result.json", {"flaky": flaky, "request": {"batch": batch}})

    def part(self, state=None):
        with mock.patch.object(repeat_scan.paths, "main_checkout", side_effect=lambda path: path):
            return repeat_scan.part(state or self.root, PID, self.root, [self.repo], self.now, Reads(30))

    def test_a_module_retried_in_five_runs_is_named_with_its_topics_one_batch_being_one_run(self):
        self.land(["T11", "T12"], ["test_stop.StopTest.test_a", "test_stop.StopTest.test_b", "test_card.CardTest.test_c"])
        for number in range(13, 16):
            self.land([f"T{number}"], ["test_stop"])
        self.assertEqual(self.part()["flaky"], [])  # Four runs, though five branches say it.
        self.release("010203", "topic-T16-0123abcd,topic-T11-0123abcd", ["ERROR: test_a (test_stop.StopTest.test_a)"])
        [found_one] = self.part()["flaky"]
        self.assertEqual((found_one["module"], found_one["times"]), ("test_stop", 5))
        self.assertEqual(sorted(found_one["topics"]), ["T11", "T12", "T13", "T14", "T15", "T16"])

    def test_a_run_of_before_the_week_does_not_count(self):
        for number in range(11, 16):
            self.land([f"T{number}"], ["test_stop"], days=8 if number == 11 else 1)
        self.assertEqual(self.part()["flaky"], [])

    def test_the_rework_of_the_week_goes_on_the_day_card_as_reasons_and_counts_alone(self):
        for reason, times in (("没真生效", 3), ("漏边界", 2), ("界面文案", 1), ("并发重启", 1), ("", 2)):
            for _ in range(times):
                project_checklist.note_rework(self.root, PID, row(reason=reason, entry="工资表", at=self.now - 60))
        project_checklist.note_rework(self.root, PID, row(at=self.now - 8 * 86400))
        project_checklist.note_rework(self.root, PID, said(entry="工资表", at=self.now - 60))
        for number in range(11, 17):
            self.land([f"T{number}"], ["test_stop"])
        found_part = self.part()
        self.assertEqual(found_part["rework"], {"returns": 9, "missing": 2, "corrected": 1, "top": [
            {"reason": "没真生效", "times": 3}, {"reason": "漏边界", "times": 2}, {"reason": "并发重启", "times": 1}]})
        day = {"version": 1, "date": "2026-12-22", "circuit_breaker": {"paused": False, "reasons": []}, "repeats": found_part}
        briefing = daily_briefing.parse(day)
        self.assertEqual(daily_briefing.parse(daily_briefing.dump(briefing)), briefing)
        view = cards.View(briefing, daily_briefing.Offer((), 0, 0), daily_briefing.NOTHING)
        drawn = json.dumps(cards.briefing_card(view, "2026-12-22"), ensure_ascii=False)
        for words in ("返工 **9** 次：没真生效 3 次 · 漏边界 2 次 · 并发重启 1 次", "2 次返工没记原因", "用户指出问题 1 次",
                      "`test_stop` 6 次", "等 6 个话题"):
            self.assertIn(words, drawn)
        self.assertNotIn("工资表", drawn)
        self.assertNotIn("返工", json.dumps(cards.briefing_card(dataclasses.replace(
            view, briefing=dataclasses.replace(briefing, repeats=None)), "2026-12-22"), ensure_ascii=False))

    def test_a_section_out_of_shape_is_refused(self):
        good = self.part()
        for wrong in ([], {**good, "rework": None}, {**good, "flaky": [{"module": "工资表", "times": 5, "topics": []}]},
                      {**good, "flaky": [{"module": "test_x", "times": 5, "topics": ["om_1"]}]}):
            with self.subTest(wrong=wrong), self.assertRaises(daily_briefing.Unusable):
                daily_briefing.parse({"version": 1, "date": "2026-12-22", "circuit_breaker": {"paused": False, "reasons": []},
                                      "repeats": wrong})


if __name__ == "__main__":
    unittest.main()
