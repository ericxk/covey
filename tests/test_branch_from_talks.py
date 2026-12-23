"""带上下文另开话题 from the butler's conversation and from a project lead's (app/butler/branching.py), from the page
(app/web/web_launch.py) and from Feishu (topic_fork, project_topic_fork): one check of the source, one format of what the new
topic reads, no wider reach for either of them, and the conclusion taken back to where it came from."""
from __future__ import annotations

import contextlib
import json
import os
import re
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import test_project_lead
from support import enter_context
from support.processes import leftover_check
from support.records import write_job, write_topic
from support.state_db import db_home, file_home
from test_project_lead import CHAT, LEAD, PID

from covey.app.butler import branching, butler_tools, butler_topics, config_basis
from covey.app.project import lead_thread
from covey.app.launch import switch_handoff
from covey.app.launch.switch_handoff import LONG_SOURCE_ROUNDS
from covey.app.turns import worker
from covey.app.web import web_branch, web_collect, web_launch
from covey.core import branch_context, butler, butler_tracks, projects
from covey.core.butler_requests import Request
from covey.core.jobs import BridgeReplyJob, topic_job_records
from covey.core.state import read_object
from covey.core.topic_repos import job_key_of
from covey.core.topics import load_topic

setUpModule, tearDownModule = leftover_check(timeout=5)

BUTLER = butler.butler_topic_id(CHAT)
TRACK = butler_tracks.track_topic_id(CHAT, 1)
MENU = {"claude:claude-sonnet": {"harness": "claude", "model": "claude-sonnet", "label": "Claude Sonnet",
                                 "levels": ["low", "medium", "high"], "recommended": "high", "work_modes": []}}


def said(state, topic, *rounds):
    """``rounds`` (minute, what he said, the answer) on ``topic``'s history at those times (``append_history`` stamps now)."""
    path = Path(state) / "topics" / topic / "history.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as out:
        for minute, *texts in rounds:
            at = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(1_790_000_000 + 60 * minute))
            for role, text in zip(("user", "assistant"), texts):
                out.write(json.dumps({"time": at, "role": role, "content": text, "message_id": f"om-{topic[:4]}-{minute}-{role}"},
                                     ensure_ascii=False) + "\n")


class Talks(test_project_lead.ToolsCase):
    """The butler with a parallel track, a project's lead, both with something said."""

    def setUp(self):
        super().setUp()
        enter_context(self, mock.patch.dict(os.environ, {"COVEY_BUTLER_TRACKS": "1"}))
        for topic in (BUTLER, TRACK):
            write_topic(self.state, {"topic_id": topic}, topic_id=topic, chat_id=CHAT, harness_id="claude")
        said(self.state, BUTLER, (1, "先把账单迁走", "好，先迁账单"), (3, "对账放周五", "记下了，周五对账"))
        said(self.state, TRACK, (2, "顺便看看缓存", "缓存命中率 40%"))
        said(self.state, LEAD, (1, "负责人先出方案", "方案一：双写"), (2, "按方案一", "开始派活"))

    def web(self, op, source, **more):
        with mock.patch("covey.app.launch_models.available_models", return_value=MENU), mock.patch("covey.app.card_lanes.after_ack"):
            answer = web_launch.launch(self.env, op, CHAT, {"text": "单独查缓存", "model": "claude:claude-sonnet", "effort": "high",
                                                             "work_mode": "", "from_topic": source, **more})
        return answer, read_object(web_launch.record_path(self.state, op))["topic_id"]

    def files(self, topic):
        folder = self.state / "topics" / topic / "handoff"
        context = json.loads((folder / "branch-context.json").read_text(encoding="utf-8"))
        return context, {path.name: path.read_text(encoding="utf-8") for path in folder.glob("*.md")}


    def page(self, key) -> list:
        """The lines of the page of ``key``, as it has them (app/web/web_collect.py): each with its ``seq`` and ``body``."""
        collector = web_collect.Collector(self.env, shared=web_collect.Shared(), log=lambda _: None)
        collector.leads = {LEAD: self.reload()}
        return [item["data"] for item in collector.topic_items(self.state, CHAT, key, topic_job_records(self.state, key), time.time())
                if item["type"] == "turn"]


class OneFormatTest(Talks):
    def test_the_page_and_feishu_hand_a_new_topic_the_same_of_the_butlers_conversation(self):
        _, web = self.web("op-b", BUTLER)
        answer = self.call("topic_fork", "f1", topic="管家", title="查缓存", prompt="单独查缓存命中率")
        self.assertTrue(answer["ok"], answer)
        self.assertIn("已从管家对话分叉出", answer["text"])
        self.same(web, answer["data"]["topic_id"], "from-butler.md", ("先把账单迁走", "顺便看看缓存", "对账放周五"), "管家对话",
                  "# 管家对话只读会话记录（来自管家对话）",
                  {"key": BUTLER, "number": None, "title": "", "kind": "butler"})

    def test_the_page_and_feishu_hand_a_new_topic_the_same_of_a_leads_conversation(self):
        _, web = self.web("op-l", LEAD, project_key=PID)
        answer = self.tool("project_topic_fork", request_id="f2", thread="负责人", title="查缓存", prompt="单独查缓存命中率")
        self.assertTrue(answer["ok"], answer)
        feishu = answer["data"]["topic_id"]
        self.same(web, feishu, "from-lead.md", ("负责人先出方案", "按方案一"), "负责人对话",
                  "# 负责人对话只读会话记录（来自专项「迁移账单」）",
                  {"key": LEAD, "number": None, "title": "迁移账单", "kind": "lead", "project_key": PID})
        for topic in (web, feishu):  # Both are the project's, neither is its lead.
            self.assertIn(topic, self.reload()["threads"])
            self.assertEqual(load_topic(self.state, topic)["project"], projects.project_field(PID, projects.MEMBER))

    def same(self, web, feishu, name, order, called, heading, branched):
        contexts, records = [], []
        for topic in (web, feishu):
            context, files = self.files(topic)
            self.assertEqual(list(files), [name])
            text = files[name]
            self.assertEqual(text.partition("\n")[0], heading)
            self.assertNotIn("原话题", text)  # Neither is a topic to the owner.
            self.assertEqual([words for words in order if words not in text], [], text)
            places = [text.index(words) for words in order]
            self.assertEqual(places, sorted(places))  # One conversation in the order it was held, the butler's tracks together.
            data = load_topic(self.state, topic)
            self.assertEqual({key: value for key, value in data["branched_from"].items() if key != "at"}, branched)
            self.assertEqual(data["branch"]["state"], "exploring")  # Either may be taken back or dropped (web_branch.py).
            self.assertNotIn("forked_from", data)  # No session of the butler's or a lead's is copied.
            contexts.append({key: value for key, value in context.items() if key not in ("transcript_path", "at", "created_at")})
            records.append([line for line in text.splitlines() if not line.startswith("生成时间：")])
        self.assertEqual(contexts[0], contexts[1])
        self.assertEqual(records[0], records[1])
        note = switch_handoff.branch_note(self.files(feishu)[0], 2)
        self.assertIn(f"本话题是从{called}", note)
        self.assertIn(f"由你处理用户的新问题；{called}保持原样不受影响", note)
        self.assertNotIn("原话题", note)

    def test_its_first_turn_in_feishu_says_where_it_comes_from_and_the_source_is_not_touched(self):
        before = {topic: (self.state / "topics" / topic / "history.jsonl").read_bytes() for topic in (BUTLER, TRACK)}
        topic = json.dumps(load_topic(self.state, BUTLER), sort_keys=True)
        answer = self.call("topic_fork", "f1", topic="管家对话", title="查缓存", prompt="单独查缓存命中率")
        job = self.job("f1")
        self.assertIn("从 管家对话 分叉出这个话题", job.prompt_text)
        self.assertEqual(job.topic_id, answer["data"]["topic_id"])
        self.assertEqual({name: (self.state / "topics" / name / "history.jsonl").read_bytes() for name in before}, before)
        self.assertEqual(json.dumps(load_topic(self.state, BUTLER), sort_keys=True), topic)

    def test_the_same_request_again_opens_one_topic(self):
        for call in (lambda: self.call("topic_fork", "f1", topic="管家", title="查缓存", prompt="单独查缓存命中率"),
                     lambda: self.tool("project_topic_fork", request_id="f2", thread="负责人", title="查账单", prompt="单独查账单")):
            first = call()
            threads = list(self.reload().get("threads") or ())
            again = call()
            self.assertEqual(first["data"]["topic_id"], again["data"]["topic_id"])
            self.assertEqual(list(self.reload().get("threads") or ()), threads)
            self.assertEqual(len(topic_job_records(self.state, first["data"]["topic_id"])), 1)


class SourceTest(Talks):
    def test_a_track_is_the_butlers_conversation_and_says_no_round(self):
        _, topic = self.web("op-t", TRACK, from_seq=2, excerpt="缓存命中率 40%")
        context, _ = self.files(topic)
        self.assertEqual((context["key"], context["kind"], context.get("from_seq"), context["excerpt"]), (BUTLER, "butler", None, "缓存命中率 40%"))
        _, topic = self.web("op-l", LEAD, from_seq=2)
        self.assertEqual(self.files(topic)[0]["from_seq"], 2)

    def test_a_long_conversation_goes_with_its_newest_rounds_and_says_so(self):
        said(self.state, BUTLER, *((minute, f"第 {minute} 分钟的话", "好") for minute in range(10, 10 + LONG_SOURCE_ROUNDS)))
        _, topic = self.web("op-b", BUTLER)
        context, files = self.files(topic)
        text = files["from-butler.md"]
        self.assertEqual(context["rounds"], LONG_SOURCE_ROUNDS)
        self.assertNotIn("先把账单迁走", text)
        self.assertIn(f"第 {9 + LONG_SOURCE_ROUNDS} 分钟的话", text)
        # Two tracks, each counting its own: no number of either is given for the whole, only the order here.
        self.assertIn(f"这里只有最近 {LONG_SOURCE_ROUNDS} 轮（几路按开始时间排在一起，轮次从这里数起），更早的没有收进来，仍在管家对话里", text)

    def test_a_conversation_left_whole_says_nothing_of_a_window(self):
        for source in (BUTLER, LEAD):
            context, files = self.files(self.web(f"op-{source[:4]}", source)[1])
            self.assertNotIn("first_round", context)
            self.assertNotIn("这里只有最近", "".join(files.values()))

    def test_a_lead_whose_project_ended_or_whose_record_is_gone_is_no_source_and_nothing_goes_back_in_both_modes(self):
        for mode, make in (("file", file_home), ("db", db_home)):
            state = make(self).state
            write_topic(state, {"topic_id": LEAD}, topic_id=LEAD, chat_id=CHAT, harness_id="claude", project=projects.project_field(PID, projects.LEAD))
            projects.create(state, projects.new_record(chat_id=CHAT, name="迁移账单", goal="目标", project_id=PID))
            said(state, LEAD, (1, "负责人先出方案", "方案一"))
            for status in (projects.ACTIVE, projects.PAUSED):
                projects.set_state(state, PID, status)
                with self.subTest(mode=mode, status=status):
                    self.assertEqual(branching.ended(state, CHAT, LEAD), "")
                    self.assertEqual(branching.source(state, CHAT, LEAD).kind, "lead")
                    self.assertEqual(web_branch._validate_origin(state, CHAT, LEAD), "负责人对话")
            for status, why in ((projects.DONE, "原来的专项已经结束"), (projects.CANCELLED, "原来的专项已经结束"), ("", "原来的专项记录找不到或读不出")):
                if status:
                    projects.set_state(state, PID, projects.ACTIVE)
                    projects.set_state(state, PID, status)
                gone = mock.patch.object(projects, "lead_record", return_value={}) if not status else contextlib.nullcontext()
                with self.subTest(mode=mode, status=status or "gone"), gone:
                    with self.assertRaisesRegex(ValueError, f"{why}，不能再从负责人对话另开话题"):
                        branching.source(state, CHAT, LEAD)
                    with self.assertRaisesRegex(ValueError, f"{why}，不能并回"):
                        web_branch._validate_origin(state, CHAT, LEAD)

    def test_only_the_repositories_it_said_it_uses_go_along_all_to_read(self):
        repos = [{"name": "covey", "mode": "write", "worktree": "/w", "source": "declared"}, {"name": "seen", "mode": "read", "source": "cli"}]
        write_topic(self.state, load_topic(self.state, BUTLER), topic_id=BUTLER, repos=repos)
        found = branching.source(self.state, CHAT, BUTLER)
        self.assertEqual(branching.repos(found, [{"name": "docs", "mode": "write"}]),
                         [{"name": "covey", "mode": "read", "source": "declared"}, {"name": "docs", "mode": "read", "source": "declared"}])

    def test_neither_names_the_others_conversation_and_no_other_is_taken_for_one(self):
        for topic in ("负责人", LEAD, "负责人对话", "管家 A"):
            answer = self.call("topic_fork", topic=topic, title="查缓存", prompt="单独查缓存命中率")
            self.assertFalse(answer["ok"], topic)
        for thread in ("管家", BUTLER, TRACK, projects.lead_topic_id(CHAT, "f" * 12)):
            answer = self.tool("project_topic_fork", thread=thread, title="查缓存", prompt="单独查缓存命中率")
            self.assertFalse(answer["ok"], thread)
        self.assertEqual(self.reload().get("threads") or [], [])

    def test_a_conversation_nobody_may_go_on_from_is_refused_in_both_modes(self):
        for mode, make in (("file", file_home), ("db", db_home)):
            state = make(self).state
            with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, "不存在或无法读取"):
                branching.source(state, CHAT, BUTLER)  # Nothing was ever said to it.
            write_topic(state, {"topic_id": BUTLER}, topic_id=BUTLER, chat_id=CHAT, harness_id="claude")
            write_topic(state, {"topic_id": LEAD}, topic_id=LEAD, chat_id=CHAT, harness_id="claude", project=projects.project_field(PID, projects.LEAD))
            projects.create(state, projects.new_record(chat_id=CHAT, name="迁移账单", goal="目标", project_id=PID))
            said(state, BUTLER, (1, "先把账单迁走", "好"))
            with self.subTest(mode=mode):
                self.assertEqual((branching.source(state, CHAT, BUTLER).name, branching.source(state, CHAT, LEAD).name), ("管家对话", "负责人对话"))
                with self.assertRaisesRegex(ValueError, "不在你的私聊里"):
                    branching.source(state, "oc_other", LEAD)
                new = "e" * 32
                write_topic(state, {"topic_id": new}, topic_id=new, chat_id=CHAT, harness_id="claude")
                branching.write(state, {"topic_id": new, "chat_id": CHAT, "plan": {}, **branching.fields(branching.source(state, CHAT, BUTLER), 1.0)})
                self.assertIn("先把账单迁走", (state / "topics" / new / "handoff" / "from-butler.md").read_text(encoding="utf-8"))
                group = projects.new_record(chat_id=CHAT, name="日常", project_id="b" * 12, mode=projects.MODE_GROUP)
                sealed = projects.lead_topic_id(CHAT, "b" * 12)
                projects.create(state, {**group, "former_lead_topic_id": sealed})
                write_topic(state, {"topic_id": sealed}, topic_id=sealed, chat_id=CHAT, harness_id="claude")
                with self.assertRaisesRegex(ValueError, "已经封存"):
                    branching.source(state, CHAT, sealed)


class RoundTest(Talks):
    """The page names a line of its own (``seq``: a question and its answer are two), the record counts rounds: the round a new
    topic is told is the one its record has at that very message."""

    def line(self, source, words) -> dict:
        return next(turn for turn in self.page(source) if words in turn["body"])

    def opened(self, op, source, line):
        """A topic opened on the page at its ``line`` of ``source``: (its context, its record, what it is told)."""
        context, files = self.files(self.web(op, source, from_seq=line["seq"], excerpt=line["body"])[1])
        self.assertEqual(context["from_seq"], line["seq"])  # The page's own, to go back to the line.
        return context, "".join(files.values()), switch_handoff.branch_note(context, 3)

    def heading(self, text, words) -> int:
        """The round of the record's heading ``words`` stand under."""
        return int(re.findall(r"^## 第 (\d+) 轮", text[:text.index(words)], re.M)[-1])

    def test_a_leads_conversation_past_the_limit_keeps_its_own_round_numbers(self):
        def go_on(first, last):
            said(self.state, LEAD, *((minute, f"第 {minute} 轮怎么定", f"第 {minute} 轮定了方案 {minute}") for minute in range(first, last + 1)))
        go_on(3, 6)
        early = self.line(LEAD, "定了方案 5")  # The page pushes its newest lines only: an older one is from when it was new.
        rounds = LONG_SOURCE_ROUNDS + 28
        go_on(7, rounds)
        first = rounds - LONG_SOURCE_ROUNDS + 1
        context, text, note = self.opened("op-in", LEAD, self.line(LEAD, "定了方案 102"))
        self.assertEqual((context["rounds"], context["first_round"], context["from_round"]), (LONG_SOURCE_ROUNDS, first, 102))
        self.assertEqual(self.heading(text, "定了方案 102"), 102)
        self.assertEqual([self.heading(text, f"定了方案 {at}") for at in (first, rounds)], [first, rounds])
        self.assertNotIn(f"定了方案 {first - 1}\n", text)
        self.assertIn(f"这里只有最近 {LONG_SOURCE_ROUNDS} 轮（第 {first} 到 {rounds} 轮），更早的没有收进来，仍在负责人对话里", text)
        self.assertIn("重点承接内容（负责人对话第 102 轮）：", note)
        self.assertIn(f"第 {first} 到 {rounds} 轮，共 {LONG_SOURCE_ROUNDS} 轮", note)
        for told in (text, note):
            self.assertNotIn("原话题", told)
        # A round before the window: its number, and that the file has no such round.
        context, text, note = self.opened("op-before", LEAD, early)
        self.assertEqual(context["from_round"], 5)
        self.assertIn("重点承接内容（负责人对话第 5 轮，早于下面的记录文件，文件里没有这一轮）：", note)

    def test_a_topics_line_is_told_as_the_round_it_is_in_and_the_same_words_twice_as_the_nearest(self):
        source = "ab" * 16
        write_topic(self.state, {"topic_id": source}, topic_id=source, chat_id=CHAT, harness_id="claude", topic_number=42)
        write_job(self.state, "its-job", topic_id=source, chat_id=CHAT, job_id=42, status="done")
        said(self.state, source, *((minute, f"问题 {minute}", "好的，继续" if minute in (2, 7) else f"答复 {minute}") for minute in range(1, 9)))
        context, text, note = self.opened("op-1", source, self.line(source, "答复 6"))
        self.assertEqual((context["from_seq"], context["from_round"], self.heading(text, "答复 6")), (12, 6, 6))
        self.assertIn("重点承接内容（原话题第 6 轮）：", note)
        for seq, round_ in ((4, 2), (14, 7)):
            with self.subTest(seq=seq):
                context, _ = self.files(self.web(f"op-same-{seq}", source, from_seq=seq, excerpt="好的，继续")[1])
                self.assertEqual(context["from_round"], round_)
        # Words the record does not have (the page cut or drew them): no number is made up. None at all: about that line.
        context, _ = self.files(self.web("op-none", source, from_seq=12, excerpt="页面上另外拼出来的一句")[1])
        self.assertNotIn("from_round", context)
        self.assertIn("- 重点承接内容：\n", switch_handoff.branch_note(context, 3))
        context, _ = self.files(self.web("op-line", source, from_seq=12)[1])
        self.assertIn("- 触发位置：原话题第 6 轮附近。", switch_handoff.branch_note(context, 3))


class ClaimTest(Talks):
    """The butler's tracks read one conversation's notes: each note is in one turn's prompt, and in the next one's when that
    turn never delivered."""

    def note(self, state, text="结论：命中率低是键没归一", topic="c" * 32):
        return branch_context.add_pending(state, BUTLER, kind="merge", source_key=topic, source_number=7, source_title="查缓存", text=text)

    def take(self, state, job, topic=BUTLER):
        return branch_context.prompt_block(state, topic, chat_id=CHAT, job_key=job)

    def homes(self):
        """A state directory with one note waiting for the butler, of either mode."""
        for mode, make in (("file", file_home), ("db", db_home)):
            state = make(self).state
            for topic in (BUTLER, TRACK):
                write_topic(state, {"topic_id": topic}, topic_id=topic, chat_id=CHAT, harness_id="claude")
            self.note(state)
            yield mode, state

    def test_two_tracks_at_once_give_a_note_to_one_of_them_in_both_modes(self):
        for mode, state in self.homes():
            with self.subTest(mode=mode):
                for at in range(4):
                    write_job(state, f"t{at}", topic_id=TRACK if at % 2 else BUTLER, chat_id=CHAT, job_id=at + 1, status="running")
                found, gate = {}, threading.Barrier(4)
                def turn(at):
                    gate.wait(10)
                    found[at] = self.take(state, f"t{at}", TRACK if at % 2 else BUTLER)
                threads = [threading.Thread(target=turn, args=(at,)) for at in range(4)]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join(30)
                told = [at for at, (block, ids) in found.items() if ids]
                self.assertEqual((len(found), len(told)), (4, 1), found)
                self.assertIn("键没归一", found[told[0]][0])
                self.assertEqual(self.take(state, f"t{told[0]}"), found[told[0]])  # Its prompt made again: the same notes.
                self.assertEqual(len(branch_context.snapshot_pending(state, BUTLER)), 1)  # On the page until it is delivered.

    def test_a_note_whose_turn_never_delivered_goes_to_the_next_one_in_both_modes(self):
        for mode, state in self.homes():
            with self.subTest(mode=mode):
                write_job(state, "t1", topic_id=BUTLER, chat_id=CHAT, job_id=1, status="running")
                ids = self.take(state, "t1")[1]
                self.assertEqual(self.take(state, "t2", TRACK), ("", []))
                for status in ("failed", "cancelled", "interrupted"):  # Ended without settling: nobody waits for it.
                    write_job(state, f"x-{status}", topic_id=BUTLER, chat_id=CHAT, job_id=1, status="running")
                    branch_context.release_pending(state, TRACK, "t1")
                    self.assertEqual(self.take(state, f"x-{status}")[1], ids)
                    write_job(state, f"x-{status}", topic_id=BUTLER, chat_id=CHAT, job_id=1, status=status)
                    self.assertEqual(self.take(state, "t1", TRACK)[1], ids, status)
                write_job(state, "t1", topic_id=BUTLER, chat_id=CHAT, job_id=1, status="done")
                self.assertEqual(self.take(state, "t3"), ("", []))  # Delivered: it is about to take the note out.
                with mock.patch.object(branch_context, "CLAIM_GRACE", -1):
                    self.assertEqual(self.take(state, "t3")[1], ids)  # It never did.
                branch_context.consume_pending(state, BUTLER, ids)
                self.assertEqual(self.take(state, "t4"), ("", []))

    def test_words_changed_while_a_turn_has_them_are_new_to_the_next(self):
        for mode, state in self.homes():
            with self.subTest(mode=mode):
                write_job(state, "t1", topic_id=BUTLER, chat_id=CHAT, job_id=1, status="running")
                self.take(state, "t1")
                self.note(state)  # The same words again: still that turn's.
                self.assertEqual(self.take(state, "t2"), ("", []))
                self.note(state, "结论改了：是过期时间太短")
                self.assertIn("过期时间太短", self.take(state, "t2")[0])

    def test_the_turn_settles_what_it_took_by_whether_its_answer_went_out(self):
        self.note(self.state)
        runtime = SimpleNamespace(log=self.fail)
        for delivered in (False, True):
            job = BridgeReplyJob(job_id=5, chat_id=CHAT, message_id="om_five", user_text="x", prompt_text="x", timeout=60, topic_id=TRACK)
            _, job.pending_branch_ids = self.take(self.state, job_key_of(job), TRACK)
            self.assertTrue(job.pending_branch_ids, delivered)
            worker.settle_branch_notes(self.ctx, job, runtime, delivered=delivered)
            self.assertEqual(bool(self.take(self.state, "om_next")[1]), not delivered)
            branch_context.release_pending(self.state, BUTLER, "om_next")

    def test_a_turn_with_no_note_reads_one_file_and_takes_no_lock(self):
        with mock.patch.object(branch_context, "resource_lock", side_effect=AssertionError("locked")), \
                mock.patch.object(branch_context, "topic_file", side_effect=AssertionError("topic.json read")):
            for topic in (LEAD, BUTLER, "ab" * 16):
                self.assertEqual(self.take(self.state, "t1", topic), ("", []))


class ForkToolTest(Talks):
    """topic_fork and project_topic_fork on the model's side: what they take, what they say, and the same call again."""

    def test_a_configuration_named_for_a_fork_needs_the_owners_words_as_for_a_start(self):
        self.assertLessEqual({"topic_start", "project_topic_start", "topic_fork"}, config_basis.CHECKED)
        ran = []
        tools = butler_tools.ButlerTools(self.env, {"topic_fork": lambda env, request: ran.append(request.id) or {"ok": True, "text": "ok", "data": {}}})
        write_job(self.state, "main-job", topic_id=BUTLER, chat_id=CHAT, job_id=7, status="running", user_text="单独查缓存，用 codex", prompt_text="单独查缓存，用 codex")
        def call(name, **args):
            return tools.execute(Request(name, "topic_fork", {"topic": "管家", "title": "查缓存", "prompt": "查缓存", **args}, "main-job", time.time()))
        self.assertEqual(call("r1", harness="codex")["text"], config_basis.MISSING)
        self.assertFalse(call("r2", harness="codex", basis="我说过都用 codex")["ok"])
        self.assertTrue(call("r3", harness="codex", basis="用 codex")["ok"])
        self.assertTrue(call("r4")["ok"])
        self.assertEqual(ran, ["r3", "r4"])

    def test_one_that_waits_for_the_owner_does_not_say_it_started(self):
        real = butler_topics.plan_start
        with mock.patch.object(butler_topics, "plan_start", lambda *args: {**real(*args), "worktree_wanted": True}):
            answer = self.call("topic_fork", "f1", topic="管家", title="查缓存", prompt="单独查缓存命中率")
        self.assertIn("已从管家对话分叉出", answer["text"])
        self.assertIn("启动卡在话题里，等用户点开始", answer["text"])
        self.assertNotIn("直接开工", answer["text"])
        self.assertFalse(answer["data"]["started"])

    def test_a_lead_is_told_what_its_fork_does_not_take(self):
        for name, value in (("harness", "codex"), ("model", "gpt-5"), ("effort", "high"), ("repos", ["covey"]), ("readonly", True), ("why", "独立任务")):
            answer = self.tool("project_topic_fork", thread="负责人", title="查缓存", prompt="单独查缓存命中率", **{name: value})
            with self.subTest(name=name):
                self.assertFalse(answer["ok"])
                self.assertIn(f"project_topic_fork 不收 {name}", answer["text"])
                self.assertIn("project_topic_start", answer["text"])
        self.assertEqual(self.reload().get("threads") or [], [])

    def test_the_leads_same_call_again_says_and_does_nothing_twice(self):
        with mock.patch.object(lead_thread, "handed", wraps=lead_thread.handed) as handed:
            first, again = (self.tool("project_topic_fork", request_id="f2", thread="负责人", title="查账单", prompt="单独查账单") for _ in range(2))
        self.assertTrue(first["ok"] and again["ok"], again)
        self.assertEqual(handed.call_count, 1)
        self.assertEqual(self.reload()["threads"], [first["data"]["topic_id"]])

    def test_a_fork_whose_first_turn_was_not_queued_is_said_to_be_there(self):
        real = butler_topics.topic_fork
        def half(env, request):
            answer = real(env, request)
            return {**answer, "ok": False, "text": "T9 已开，但第一轮没有排上：队列满了。用 topic_send 再发一次。"}
        with mock.patch.object(butler_topics, "topic_fork", half):
            answer = self.tool("project_topic_fork", thread="负责人", title="查账单", prompt="单独查账单")
        self.assertNotIn("没有分叉", answer["text"])
        self.assertIn(answer["data"]["topic_id"], self.reload()["threads"])
        with mock.patch.object(butler_topics, "topic_fork", return_value={"ok": False, "text": "没有分叉：原因。", "data": {}}):
            self.assertEqual(self.tool("project_topic_fork", thread="负责人", title="查账单二", prompt="单独查账单二")["text"], "没有分叉：原因。")


class BackTest(Talks):
    """The conclusion taken back (app/web/web_branch.py) to the butler's or the lead's conversation."""

    def merge(self, topic, mode="next_turn", text="结论：命中率低是键没归一"):
        ops = SimpleNamespace(runtime=SimpleNamespace(log=lambda _line: None), say=mock.Mock(return_value="已发出"))
        words, touched = web_branch.merge(ops, self.state, CHAT, {"topic_key": topic, "op_id": "m"}, {"mode": mode, "text": text})
        return words, touched, ops

    def test_the_butlers_next_turn_reads_it_on_whichever_track_it_runs_and_only_once(self):
        _, topic = self.web("op-b", BUTLER)
        words, touched, _ = self.merge(topic)
        self.assertIn("附入 管家对话 下一轮背景", words)
        self.assertIn(BUTLER, touched)
        block, ids = branch_context.prompt_block(self.state, TRACK)
        self.assertIn("键没归一", block)
        branch_context.consume_pending(self.state, TRACK, ids)
        self.assertEqual(branch_context.prompt_block(self.state, BUTLER), ("", []))
        self.assertEqual(branch_context.prompt_block(self.state, LEAD), ("", []))

    def test_one_opened_in_feishu_goes_back_and_is_dropped_the_same_way(self):
        topic = self.call("topic_fork", "f1", topic="管家", title="查缓存", prompt="单独查缓存命中率")["data"]["topic_id"]
        self.assertIn("附入 管家对话 下一轮背景", self.merge(topic)[0])
        self.assertEqual(load_topic(self.state, topic)["branch"]["state"], "merged")
        self.assertIn("键没归一", branch_context.prompt_block(self.state, BUTLER)[0])

    def test_the_lead_gets_it_while_its_project_is_on(self):
        _, topic = self.web("op-l", LEAD, project_key=PID)
        self.assertIn("附入 负责人对话 下一轮背景", self.merge(topic)[0])
        self.assertIn("键没归一", branch_context.prompt_block(self.state, LEAD)[0])
        words, _, ops = self.merge(topic, "immediate", "结论：改键")
        self.assertIn("负责人对话", words)
        self.assertEqual(ops.say.call_args.args[2]["topic_key"], LEAD)
        projects.set_state(self.state, PID, projects.DONE)
        with self.assertRaisesRegex(ValueError, "专项已经结束"):
            self.merge(topic)

    def test_the_page_is_told_where_it_came_from_and_what_waits_there(self):
        _, topic = self.web("op-l", LEAD, project_key=PID)
        self.merge(topic)
        collector, now = web_collect.Collector(self.env, shared=web_collect.Shared(), log=lambda _: None), time.time()
        collector.leads = {LEAD: self.reload()}
        def shown(key):
            return next(item["data"] for item in collector.topic_items(self.state, CHAT, key, topic_job_records(self.state, key), now)
                        if item["type"] == "topic")
        self.assertEqual(shown(topic)["branched_from"], {"key": LEAD, "number": None, "title": "迁移账单", "kind": "lead", "project_key": PID})
        self.assertEqual([note["text"] for note in shown(LEAD)["pending_branch_notes"]], ["结论：命中率低是键没归一"])

    def test_the_catalog_says_what_may_be_branched_from(self):
        found = web_launch.catalog(self.env, SimpleNamespace(state_dir=self.state, profile=self.ctx.profile, default_workdir=self.ctx.workdir),
                                   CHAT, choices=MENU)
        self.assertEqual((found["supports_branch"], found["branch_sources"]), (True, ["topic", "butler", "lead"]))


if __name__ == "__main__":
    unittest.main()
