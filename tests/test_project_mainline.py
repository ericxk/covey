"""核心主线 (docs/projects.md 核心主线, core/project_actions.py ``mainline``): a long project's core actions on the mainline
track, how long each has stood still, where its work was left, the block of the lead's pack that no budget trims, the soft
reminder a dispatch off every mainline gets while one is stalled, the loop's nudge (at most once in two hours, whatever
small fixes run, and not counted for ``wake_idle``), the folding of a long project's done actions, and what the web page is
sent. Each test reads what it checks inside it, so ``scripts/test_map.py prove`` runs them on the code before this."""
from __future__ import annotations

import copy
import json
import os
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support.records import write_job

from covey.app.project import project_lead, project_loop
from covey.app.web import web_collect
from covey.core import projects, triage
from covey.core.jobs import job_key, job_path
from covey.core.state import write_json

from test_project_lead import CHAT, LEAD, NOW, PID, Case, ToolsCase
from test_project_lead_goals import COLLAB, actions, checklist
from test_project_loop import Loop

HOUR = 3600
MAIN, FIX = "1" * 32, "2" * 32


def collab_on(case) -> None:
    mock.patch.dict(os.environ, COLLAB).start()
    case.addCleanup(mock.patch.stopall)


def mainline(record, topics, at, **fields) -> None:
    """``record`` gets a1, a mainline action on ``topics`` put on the track at ``at``."""
    actions().apply(record, [{"title": "推进重设计", "topics": topics, "track": "mainline", "next_step": "派话题合入返工",
                              **fields}], now=at)


class TrackTest(unittest.TestCase):
    """The mainline fields of an action on a record of its own: kept, checked, written back only when they say something."""

    def setUp(self):
        self.pa, self.pc = actions(), checklist()
        self.record = {"id": PID, "threads": ["t1", "t2", "t3"]}
        self.pc.apply(self.record, [{"criterion": "导出", "topic": "t1"}, {"criterion": "上线"}], now=NOW)

    def test_an_action_from_before_reads_as_normal_and_is_written_back_as_it_was(self):
        self.pa.apply(self.record, [{"title": "导出", "items": ["c1"]}], now=NOW)
        self.assertEqual(set(self.record["actions"]["items"][0]), {"id", "title", "note", "items", "topics", "state", "at", "job"})
        [action] = self.pa.items(self.record)
        self.assertEqual((action["track"], action["next_step"], action["paused_reason"], action["track_at"]), ("normal", "", "", 0))
        self.assertEqual(self.pa.open_mainline(self.record), [])

    def test_the_track_its_next_step_and_a_pause_are_kept_checked_and_the_clock_starts_on_the_track_and_after_a_pause(self):
        self.pa.apply(self.record, [{"title": "迁库主线", "items": ["c2"], "track": "mainline", "next_step": "派话题跑对账"}], now=NOW)
        [action] = self.pa.items(self.record)
        self.assertEqual((action["track"], action["next_step"], action["track_at"]), ("mainline", "派话题跑对账", NOW))
        self.pa.apply(self.record, [{"id": "a1", "note": "在做", "track": "mainline"}], now=NOW + 50)
        self.assertEqual(self.pa.items(self.record)[0]["track_at"], NOW)  # Already on it: the clock stays.
        self.pa.apply(self.record, [{"id": "a1", "paused_reason": "等底座合入"}], now=NOW + 100)
        self.assertEqual(self.pa.items(self.record)[0]["track_at"], NOW)
        self.pa.apply(self.record, [{"id": "a1", "paused_reason": ""}], now=NOW + 200)
        action = self.pa.items(self.record)[0]
        self.assertEqual((action["paused_reason"], action["track_at"]), ("", NOW + 200))  # Out of the pause: no stall for it.
        self.assertNotIn("paused_reason", self.record["actions"]["items"][0])
        before = copy.deepcopy(self.record)
        for rows, words in (([{"id": "a1", "track": "core"}], "track 要是 mainline、normal 之一"),
                            ([{"id": "a1", "next_step": "步" * 121}], "next_step 超过 120 字"),
                            ([{"id": "a1", "paused_reason": "停" * 81}], "paused_reason 超过 80 字")):
            with self.subTest(words=words), self.assertRaisesRegex(ValueError, words):
                self.pa.apply(self.record, rows, now=NOW + 300)
            self.assertEqual(self.record, before)
        self.assertEqual([action["id"] for action in self.pa.open_mainline(self.record)], ["a1"])
        self.pa.apply(self.record, [{"id": "a1", "track": "normal"}], now=NOW + 400)
        self.assertEqual(self.pa.open_mainline(self.record), [])

    def test_a_mainline_stalls_two_hours_after_it_last_moved_unless_a_topic_runs_it_is_paused_or_waits_for_the_owner(self):
        pa = self.pa
        mainline(self.record, ["t1", "t2"], NOW, items=["c2"])
        ended = {"t1": pa.TopicFact(pa.ENDED, NOW + 600), "t2": pa.TopicFact(pa.ENDED, NOW + 1200)}
        before = NOW + 1200 + pa.STALL_SECONDS - 1
        [line] = pa.mainline(self.record, ended, before)
        self.assertEqual((line.running, line.last_at, line.stall_at, line.stalled(before)), (0, NOW + 1200, before + 1, 0))
        later = NOW + 1200 + 3 * HOUR
        [line] = pa.mainline(self.record, ended, later)
        self.assertEqual((line.stalled(later), pa.since_words(line.stalled(later))), (3 * HOUR, "3 小时"))
        [line] = pa.mainline(self.record, {**ended, "t2": pa.TopicFact(pa.RUNNING, later)}, later)
        self.assertEqual((line.running, line.stall_at, line.stalled(later)), (1, 0, 0))  # A topic runs: it moves.
        [line] = pa.mainline(self.record, {**ended, "t2": pa.TopicFact(pa.WAITING, NOW)}, later)
        self.assertEqual((line.state, line.stall_at), (pa.OWNER, 0))  # The owner's turn: not the lead's stall.
        pa.apply(self.record, [{"id": "a1", "paused_reason": "等用户定方案"}], now=NOW + 5)
        [line] = pa.mainline(self.record, ended, later)
        self.assertEqual((line.paused_reason, line.stall_at, line.stalled(later)), ("等用户定方案", 0, 0))
        self.pc.apply(self.record, [{"id": "c2", "state": "done", "evidence": "/absolute/report.md"}], now=NOW + 6)
        self.assertEqual(pa.mainline(self.record, ended, later), [])  # Done: off the 核心主线.
        self.assertEqual([pa.since_words(n) for n in (30, 45 * 60, 25 * HOUR + 60)], ["不到 1 分", "45 分", "1 天 1 小时"])

    def test_where_a_stalled_mainline_was_left_its_newest_end_and_the_commits_no_later_deploy_took(self):
        pa = self.pa
        mainline(self.record, ["t1", "t2", "t3"], NOW)
        later, deploy = NOW + 10 * HOUR, NOW + 2 * HOUR  # The project's last deploy began between t1's end and t3's.
        facts = {"t1": pa.TopicFact(pa.ENDED, NOW + HOUR, undeployed=True),  # That deploy took the trunk as it was.
                 "t2": pa.TopicFact(pa.ENDED, NOW + 2 * HOUR),
                 "t3": pa.TopicFact(pa.ENDED, NOW + 3 * HOUR, undeployed=True)}
        [line] = pa.mainline(self.record, facts, later, deploy)
        self.assertEqual([(left.topic, left.kind) for left in line.leftovers], [("t3", pa.UNDEPLOYED)])
        [line] = pa.mainline(self.record, facts, later)  # No deploy yet: both, the newest first.
        self.assertEqual([(left.topic, left.kind) for left in line.leftovers], [("t3", pa.UNDEPLOYED), ("t1", pa.UNDEPLOYED)])
        facts["t3"] = pa.TopicFact(pa.ENDED, NOW + 3 * HOUR)
        [line] = pa.mainline(self.record, facts, later, deploy)
        self.assertEqual([(left.topic, left.kind, left.at) for left in line.leftovers], [("t3", pa.LEFT, NOW + 3 * HOUR)])
        [line] = pa.mainline(self.record, facts, NOW + 3 * HOUR + 60, deploy)
        self.assertEqual(line.leftovers, ())  # Quiet a minute only.

    def test_a_topic_named_only_on_the_actions_checklist_item_is_the_mainlines_too(self):
        pa = self.pa  # c1 (setUp) is delivered by t1: the action names the item, not the topic (the web page's 在推 reads both).
        pa.apply(self.record, [{"title": "导出主线", "items": ["c1"], "track": "mainline"}], now=NOW)
        self.assertEqual(pa.mainline_topics(self.record), ["t1"])
        later = NOW + 5 * HOUR
        [line] = pa.mainline(self.record, {"t1": pa.TopicFact(pa.RUNNING, later)}, later)
        self.assertEqual((line.state, line.running, line.stall_at), (pa.DOING, 1, 0))
        [line] = pa.mainline(self.record, {"t1": pa.TopicFact(pa.ENDED, NOW + HOUR)}, later)
        self.assertEqual((line.last_at, [left.topic for left in line.leftovers]), (NOW + HOUR, ["t1"]))
        [action] = pa.items(self.record)
        self.assertEqual(pa.state(action, self.pc.items(self.record), {"t1": pa.RUNNING}), pa.DOING)

    def test_a_mainline_put_back_on_the_normal_track_leaves_its_pause_there(self):
        pa = self.pa
        pa.apply(self.record, [{"title": "迁库主线", "items": ["c2"], "track": "mainline", "paused_reason": "等老底座"}], now=NOW)
        pa.apply(self.record, [{"id": "a1", "track": "normal"}], now=NOW + 60)
        self.assertNotIn("paused_reason", self.record["actions"]["items"][0])
        pa.apply(self.record, [{"id": "a1", "track": "mainline"}], now=NOW + 120)
        [line] = pa.mainline(self.record, {}, NOW + 10 * HOUR)
        self.assertEqual((line.paused_reason, line.stalled(NOW + 10 * HOUR)), ("", 10 * HOUR - 120))  # Not immune for ever.

    def test_a_topic_hung_on_a_mainline_moves_it(self):
        pa = self.pa
        mainline(self.record, ["t1"], NOW)
        pa.attach(self.record, "t2", "a1", now=NOW + 3 * HOUR)
        [action] = pa.items(self.record)
        self.assertEqual((action["topics"], action["track_at"]), (["t1", "t2"], NOW + 3 * HOUR))
        [line] = pa.mainline(self.record, {}, NOW + 4 * HOUR)
        self.assertEqual((line.last_at, line.stalled(NOW + 4 * HOUR)), (NOW + 3 * HOUR, 0))  # The new topic has no turn yet.
        pa.attach(self.record, "t3", "a1", now=NOW + 5 * HOUR)  # Off the track: as before, no clock.
        pa.apply(self.record, [{"id": "a1", "track": "normal"}], now=NOW + 5 * HOUR)
        pa.attach(self.record, "t4", "a1", now=NOW + 6 * HOUR)
        self.assertEqual(pa.items(self.record)[0]["track_at"], NOW + 5 * HOUR)


class PackTest(Case):
    """The pack's 核心主线 block: every turn, never trimmed, and what to do when one is stalled while small fixes run."""

    def setUp(self):
        super().setUp()
        collab_on(self)
        self.base = time.time()
        self.thread(MAIN, "主线返工", 41, status="done", timings={"execution_finished": self.base - 3 * HOUR},
                    delivery={"commit": "abc1234", "deployed": "", "verified": "单测通过"})
        self.thread(FIX, "小修", 42, status="running", phase="修按钮")
        projects.update(self.state, PID, lambda record: mainline(record, [MAIN], self.base - 4 * HOUR))

    def test_the_block_names_each_mainline_how_long_it_stalled_its_next_step_where_it_was_left_and_who_takes_the_room(self):
        pack = project_lead.state_pack(self.state, self.reload(), "lead-1", full=True, receipts=[])
        block = pack[pack.index("核心主线（"):].split("\n\n")[0].splitlines()
        self.assertEqual(block[0], "核心主线（1 条没做完，每轮都列、不折叠；断档超 2 小时的先补派）：")
        self.assertRegex(block[1], r"^- a1 推进重设计 · 在跑 0 · 断档 (2 小时 59 分|3 小时) · 下一步：派话题合入返工 · "
                                   r"遗留：T41 有提交没部署 (2 小时 59 分|3 小时)$")
        self.assertTrue(block[2].startswith("提醒：主线 a1 断档超 2 小时：这一轮先补派一条"))
        self.assertEqual(block[3], "现在在跑的 1 个话题不在主线上（T42）：小修先别再加，空出的并发先给断档的主线；紧急的照派，不拦。")
        self.assertIn("- a1 [主线] 推进重设计 · 待核对", pack)  # The 简报 says which actions are the mainline.

    def test_a_pack_over_its_budget_trims_other_blocks_but_never_the_mainline(self):
        projects.update(self.state, PID, lambda record: record.update(decisions=[
            {"id": f"d{n}", "text": f"第 {n} 条决定：" + "先迁旧账再对新账，" * 8, "at": NOW + n} for n in range(10)]))
        record = self.reload()
        whole = project_lead.state_pack(self.state, record, "lead-1", full=True, receipts=[])
        block = whole[whole.index("核心主线（"):].split("\n\n")[0]
        trimmed = project_lead.state_pack(self.state, record, "lead-1", full=True, receipts=[], budget=1024)
        self.assertIn("[状态已按预算裁剪", trimmed)
        self.assertIn(block, trimmed)

    def test_a_running_mainline_says_so_and_a_paused_one_is_no_stall(self):
        write_job(self.state, "k-main-2", topic_id=MAIN, chat_id=CHAT, job_id=43, status="running", phase="返工")
        pack = project_lead.state_pack(self.state, self.reload(), "lead-1", full=False, receipts=[])
        self.assertIn("- a1 推进重设计 · 在跑 1 · 在推进 · 下一步：派话题合入返工", pack)
        self.assertNotIn("提醒：主线", pack)
        write_job(self.state, "k-main-2", topic_id=MAIN, chat_id=CHAT, job_id=43, status="done",
                  timings={"execution_finished": self.base - 3 * HOUR})
        projects.update(self.state, PID, lambda record: actions().apply(record, [{"id": "a1", "paused_reason": "等底座合入"}]))
        pack = project_lead.state_pack(self.state, self.reload(), "lead-1", full=False, receipts=[])
        self.assertIn("- a1 推进重设计 · 在跑 0 · 暂停：等底座合入（不算断档） · 下一步：派话题合入返工", pack)
        self.assertNotIn("提醒：主线", pack)

    def test_a_deploy_by_any_member_after_the_turn_ended_took_its_commits(self):
        other = "3" * 32
        self.thread(other, "上线", 44, status="done", timings={"execution_finished": self.base - 90 * 60},
                    delivery={"commit": "def5678", "deployed": "已部署到本机", "verified": "线上核验通过"})
        path = job_path(self.state, f"k-{other[:4]}")  # The deploy began after T41 ended (upsert_job_record writes its own).
        began = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.base - 2 * HOUR))
        path.write_text(json.dumps({**json.loads(path.read_text()), "created_at": began}))
        pack = project_lead.state_pack(self.state, self.reload(), "lead-1", full=True, receipts=[])
        self.assertRegex(pack, r"遗留：T41 结束后没人接 (2 小时 59 分|3 小时)\n")

    def test_a_topic_on_its_way_or_waiting_for_a_workspace_is_no_stall_and_one_moved_out_is_not_counted(self):
        # Each a newer turn of the mainline's topic (the newest speaks for it).
        for number, (name, fields) in enumerate((("retry to come", {"status": "failed", "auto_retry_state": "pending"}),
                                                 ("workspace to pick", {"status": "waiting_workspace"})), 43):
            with self.subTest(name):
                write_job(self.state, f"k-main-{number}", topic_id=MAIN, chat_id=CHAT, job_id=number, **fields)
                [line] = project_lead.mainline_view(self.state, self.reload(), now=self.base)
                self.assertEqual(line.stall_at, 0)
                self.assertNotIn("提醒：主线", project_lead.state_pack(self.state, self.reload(), "lead-1", full=False, receipts=[]))
        write_job(self.state, "k-main-45", topic_id=MAIN, chat_id=CHAT, job_id=45, status="cancelled",
                  timings={"execution_finished": self.base - 3 * HOUR})
        [line] = project_lead.mainline_view(self.state, self.reload(), now=self.base)
        self.assertGreater(line.stall_at, 0)  # Neither any more: it stalls again.
        write_job(self.state, "k-main-46", topic_id=MAIN, chat_id=CHAT, job_id=46, status="running", phase="返工")
        projects.update(self.state, PID, lambda record: record.update(threads=[FIX]))  # Moved out: not the project's work.
        [line] = project_lead.mainline_view(self.state, self.reload(), now=self.base)
        self.assertEqual((line.running, line.last_at), (0, self.base - 4 * HOUR))

    def test_a_topic_whose_question_waits_for_the_leads_triage_is_not_running(self):
        write_job(self.state, "k-main-43", topic_id=MAIN, chat_id=CHAT, job_id=43, status="waiting_user",
                  status_message="等负责人确认")
        questions = Path(self.state) / "questions"
        questions.mkdir(parents=True, exist_ok=True)
        write_json(questions / "q-held.json", {
            "token": "q-held", "topic_id": MAIN, "chat_id": CHAT, "job_id": 43, "status": "pending", "created_at": self.base,
            "questions": [{"id": "q1", "question": "选方案 A 还是 B"}],
            "triage": {"state": triage.HELD, "at": self.base, "deadline": self.base + 60, "project": PID}})
        self.assertEqual(project_lead.member_row(self.state, MAIN)["status"], "等负责人分流")
        [line] = project_lead.mainline_view(self.state, self.reload(), now=self.base)
        self.assertEqual(line.running, 0)
        pack = project_lead.state_pack(self.state, self.reload(), "lead-1", full=False, receipts=[])
        self.assertIn("- a1 推进重设计 · 在跑 0 · ", pack)
        self.assertNotIn("在推进", pack)
        self.assertIn("- a1 [主线] 推进重设计 · 待核对", pack)  # The 简报 reads the topic as the block does: one reading.

    def test_the_pack_reads_the_delivered_turns_once_and_without_copying_them(self):
        with mock.patch.object(project_lead, "delivered_turns", wraps=project_lead.delivered_turns) as turns:
            pack = project_lead.state_pack(self.state, self.reload(), "lead-1", full=True, receipts=[])
        self.assertIn("遗留：T41 有提交没部署", pack)
        self.assertIn("合进待部署", pack)
        self.assertEqual(turns.call_count, 1)  # The 核心主线 and 合进待部署 blocks share it.
        with mock.patch.object(project_lead, "topic_job_records", wraps=project_lead.topic_job_records) as records:
            list(project_lead.delivered_turns(self.state, self.reload()))
        self.assertTrue(records.call_args_list)
        self.assertTrue(all(call.kwargs.get("readonly") for call in records.call_args_list))  # A long project has hundreds.

    def test_the_tools_detail_says_a_mainlines_next_step_and_its_pause(self):
        projects.update(self.state, PID, lambda record: actions().apply(record, [{"id": "a1", "paused_reason": "等底座合入"}]))
        detail = project_lead.brief_block(self.state, self.reload(), [], full=False, detail=True)
        self.assertRegex(detail, r"- a1 \[主线\] 推进重设计 · .* · 下一步：派话题合入返工 · 暂停：等底座合入 · 条目 ")

    def test_no_mainline_no_block_and_with_collab_off_none_at_all(self):
        projects.update(self.state, PID, lambda record: actions().apply(record, [{"id": "a1", "track": "normal"}]))
        self.assertNotIn("核心主线", project_lead.state_pack(self.state, self.reload(), "lead-1", full=True, receipts=[]))
        projects.update(self.state, PID, lambda record: actions().apply(record, [{"id": "a1", "track": "mainline"}]))
        mock.patch.dict(os.environ, {"COVEY_COLLAB": "0"}).start()
        self.assertNotIn("核心主线", project_lead.state_pack(self.state, self.reload(), "lead-1", full=True, receipts=[]))

    def test_a_long_projects_older_done_actions_fold_to_a_count_and_the_latest_done_ids_and_the_tools_detail_lists_all(self):
        pc, pa = checklist(), actions()
        count = project_lead.BRIEF_DONE_SHOWN + project_lead.BRIEF_FOLDED_IDS + 8

        def change(record):
            for n in range(1, count + 1):  # Done the other way round from how they were written: c1 the latest.
                pc.apply(record, [{"criterion": f"第 {n} 件", "title": f"第 {n} 件", "state": "done", "evidence": f"提交 {n:07x}"}],
                         now=NOW + count + 1 - n)
            pa.apply(record, [{"title": f"动作 {n}", "items": [f"c{n}"]} for n in range(1, count + 1)], now=NOW + 100)
        projects.update(self.state, PID, change)
        record = self.reload()
        folded, shown = count - project_lead.BRIEF_DONE_SHOWN, project_lead.BRIEF_DONE_SHOWN  # a1 is the mainline: a2… done.
        pack = project_lead.brief_block(self.state, record, [], full=False)
        self.assertIn("- a2 动作 1 · 做完", pack)  # The latest done.
        self.assertNotIn(f"- a{count + 1} ", pack)
        ids = "、".join(f"a{2 + shown + n}" for n in range(project_lead.BRIEF_FOLDED_IDS))
        self.assertIn(f"- 更早做完的 {folded} 个：{ids} 等 {folded} 个", pack)
        detail = project_lead.brief_block(self.state, record, [], full=False, detail=True)
        self.assertNotIn("更早做完的", detail)
        self.assertIn(f"- a{count + 1} 动作 {count} · 做完 · 条目 c{count}", detail)  # The lead reads them all before a rewrite.


class DispatchTest(ToolsCase):
    """A dispatch off every mainline while one is stalled goes out, its answer reminding the lead (soft, never refused)."""

    def setUp(self):
        super().setUp()
        collab_on(self)

    def start(self, request, title, **args):
        answer = self.tool("project_topic_start", request_id=request, title=title, prompt=title, workspace="project",
                           readonly=True, why="x", **args)
        self.assertTrue(answer["ok"], answer)
        return answer

    def test_a_small_fix_while_the_mainline_is_stalled_is_handed_out_with_a_reminder_and_the_mainline_one_without(self):
        main = self.start("a", "主线返工")["data"]["topic_id"]
        base = time.time()
        write_job(self.state, "main-stalled", topic_id=main, chat_id=CHAT, job_id=90, status="done",
                  timings={"execution_finished": base - 3 * HOUR})
        projects.update(self.state, PID, lambda record: mainline(record, [main], base - 4 * HOUR))
        for job in project_lead.topic_job_records(self.state, main):
            if job.get("status") != "done":
                write_job(self.state, job["key"], status="done", timings={"execution_finished": base - 3 * HOUR - 60})
        fix = self.start("b", "修一个按钮")
        self.assertIn("提醒：主线 a1 推进重设计（断档 ", fix["text"])
        self.assertIn("这次派的不在主线上，照派不拦", fix["text"])
        self.assertIn(fix["data"]["topic_id"], self.reload()["threads"])  # It went out all the same.
        on_main = self.start("c", "接着合入返工", action="a1")
        self.assertNotIn("提醒：主线", on_main["text"])
        self.assertIn("已挂到 a1", on_main["text"])


class NudgeTest(Loop):
    """The loop wakes the lead for a stalled mainline however many small fixes run, at most once in two hours."""

    def setUp(self):
        super().setUp()
        self.autowake()
        collab_on(self)
        self.thread(MAIN, "主线返工", 41, status="done", timings={"execution_finished": NOW})
        self.thread(FIX, "小修", 42, status="running", phase="修按钮")
        projects.update(self.state, PID, lambda record: mainline(record, [MAIN], NOW - 600))
        self.stalled_at = NOW + 2 * HOUR + 61

    def nudges(self):
        return [item for item in project_loop.receipts(self.state, PID) if item.get("kind") == "mainline_stalled"]

    def end_wake(self, number):
        key = job_key(projects.wake_id(PID, number), number)
        project_lead.take_receipts(self.state, PID, key)
        write_job(self.state, key, topic_id=LEAD, chat_id=CHAT, job_id=number, status="done", message_id=projects.wake_id(PID, number))

    def test_a_stalled_mainline_wakes_the_lead_while_a_small_fix_runs_then_not_again_for_two_hours(self):
        self.loop.tick(NOW + 2 * HOUR - project_loop.MAINLINE_EVERY)
        self.assertEqual(self.nudges(), [])  # Not two hours yet.
        self.loop.tick(self.stalled_at)
        [nudge] = self.nudges()
        self.assertTrue(nudge["text"].startswith("核心主线断档：a1 推进重设计 · 在跑 0 · 断档 2 小时 1 分 · 下一步：派话题合入返工"))
        self.assertIn("遗留：T41 结束后没人接 2 小时 1 分", nudge["text"])
        self.loop.tick(self.stalled_at + 30)  # Gathered like any receipt (协作 on), then it wakes the lead.
        self.assertEqual([message for message, _ in self.queued], [projects.wake_id(PID, 1)])
        self.end_wake(1)
        self.loop.tick(self.stalled_at + HOUR)
        self.assertEqual(len(self.nudges()), 1)  # Within the cooldown.
        self.loop.tick(self.stalled_at + 2 * HOUR + 1)
        self.assertEqual(len(self.nudges()), 2)
        self.assertEqual(self.reload()["state"], projects.ACTIVE)

    def test_no_nudge_while_a_mainline_topic_runs_it_waits_for_the_owner_it_is_paused_or_every_receipt_does_not_wake(self):
        before = self.reload()

        def restore():
            projects.update(self.state, PID, lambda record: (record.clear(), record.update(copy.deepcopy(before))))

        def owners(record):
            checklist().apply(record, [{"criterion": "定方案", "waiting_on": "owner", "gap": "等用户定方案"}], now=NOW - 600)
            actions().apply(record, [{"id": "a1", "items": ["c1"]}], now=NOW - 600)
        autowake_off = mock.patch.dict(os.environ, {projects.AUTOWAKE_ENV: "0"})
        cases = (("running", lambda: write_job(self.state, "k-run", job_id=43, status="running", topic_id=MAIN, chat_id=CHAT,
                                               message_id="om_m2"),
                  lambda: write_job(self.state, "k-run", status="cancelled", timings={"execution_finished": NOW})),
                 ("owner", lambda: projects.update(self.state, PID, owners), restore),
                 ("paused", lambda: projects.update(self.state, PID, lambda record: actions().apply(
                     record, [{"id": "a1", "paused_reason": "等用户定方案"}], now=NOW - 600)), restore),
                 ("no autowake", autowake_off.start, autowake_off.stop))
        for name, make, undo in cases:
            with self.subTest(name):
                make()
                self.loop.mainlines.clear()
                self.loop.tick(self.stalled_at + 3 * HOUR)
                self.assertEqual(self.nudges(), [])
                undo()
        self.loop.mainlines.clear()
        self.loop.tick(self.stalled_at + 3 * HOUR)
        self.assertEqual(len(self.nudges()), 1)  # With none of them it does.

    def test_a_wake_up_that_took_more_than_the_nudge_and_did_nothing_counts_idle(self):
        write_job(self.state, f"k-{FIX[:4]}", status="done", timings={"execution_finished": NOW})  # Nothing runs to watch.
        self.update(wakes={"count": 5, "streak": 5, "last_at": NOW, "recent": [], "idle": 5, "idle_recent": []})
        project_lead.add_receipt(self.state, PID, "thread_end", "T41 的任务 #41 做完", thread=MAIN, at=NOW + 5)
        project_lead.add_receipt(self.state, PID, "mainline_stalled", "核心主线断档：a1", at=NOW + 6)
        self.end_wake(6)
        project_loop.after_runner(self.logs.append, self.state, SimpleNamespace(
            topic_id=LEAD, chat_id=CHAT, message_id=projects.wake_id(PID, 6), job_id=6))
        self.assertEqual(project_loop.wakes_of(self.reload())["idle"], 6)

    def test_a_wake_up_that_read_the_nudge_and_did_nothing_is_not_counted_idle(self):
        self.update(wakes={"count": 5, "streak": 5, "last_at": NOW, "recent": [], "idle": 5, "idle_recent": []})
        for number in range(6, 12):
            project_lead.add_receipt(self.state, PID, "mainline_stalled", "核心主线断档：a1", at=NOW + number)
            self.end_wake(number)
            project_loop.after_runner(self.logs.append, self.state, SimpleNamespace(
                topic_id=LEAD, chat_id=CHAT, message_id=projects.wake_id(PID, number), job_id=number))
        wakes = project_loop.wakes_of(self.reload())
        self.assertEqual(wakes["idle"], 5)  # Neither counted nor cleared: the other idle wake-ups still count.
        self.assertEqual(project_loop.hold(self.reload(), time.time()), "")
        self.assertLess(project_loop.last_activity(self.state, self.reload(), project_loop.receipts(self.state, PID)), NOW + 6)


class WebTest(Case):
    """What a project item's actions carry for the page's 核心主线 rows; an action off the track carries what it did before."""

    def test_a_mainline_action_carries_its_fields_and_the_facts_and_a_normal_one_nothing_new(self):
        collab_on(self)
        base = time.time()
        self.thread(MAIN, "主线返工", 41, status="done", timings={"execution_finished": base - 3 * HOUR},
                    delivery={"commit": "abc1234", "deployed": "", "verified": "单测通过"})

        def change(record):
            mainline(record, [MAIN], base - 4 * HOUR)
            actions().apply(record, [{"title": "小修", "note": "顺手修"}], now=base)
        projects.update(self.state, PID, change)
        record = self.reload()
        fields = web_collect.progress_fields(record, (), mainline=project_lead.mainline_view(self.state, record, now=base))
        main, fix = fields["actions"]
        self.assertEqual(set(fix), {"id", "title", "note", "items", "topics", "state", "at"})
        self.assertEqual((main["track"], main["next_step"]), ("mainline", "派话题合入返工"))
        self.assertNotIn("paused_reason", main)
        wire = main["mainline"]
        self.assertEqual((wire["running"], wire["last_at"], wire["stall_at"]), (0, base - 3 * HOUR, base - HOUR))
        self.assertEqual(wire["leftovers"], [{"topic": MAIN, "kind": "undeployed", "at": base - 3 * HOUR}])
        self.assertNotIn("mainline", web_collect.progress_fields(record, ())["actions"][0])  # No view given: no facts.


if __name__ == "__main__":
    unittest.main()
