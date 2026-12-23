"""带上下文另开话题 from the butler's conversation and from a project lead's (app/butler/branching.py), from the page
(app/web/web_launch.py) and from Feishu (topic_fork, project_topic_fork): one check of the source, one format of what the new
topic reads, no wider reach for either of them, and the conclusion taken back to where it came from."""
from __future__ import annotations

import json
import os
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import test_project_lead
from support import enter_context
from support.processes import leftover_check
from support.records import write_topic
from support.state_db import db_home, file_home
from test_project_lead import CHAT, LEAD, PID

from covey.app.butler import branching
from covey.app.launch import switch_handoff
from covey.app.launch.switch_handoff import LONG_SOURCE_ROUNDS
from covey.app.web import web_branch, web_collect, web_launch
from covey.core import branch_context, butler, butler_tracks, projects
from covey.core.jobs import topic_job_records
from covey.core.state import read_object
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


class OneFormatTest(Talks):
    def test_the_page_and_feishu_hand_a_new_topic_the_same_of_the_butlers_conversation(self):
        _, web = self.web("op-b", BUTLER)
        answer = self.call("topic_fork", "f1", topic="管家", title="查缓存", prompt="单独查缓存命中率")
        self.assertTrue(answer["ok"], answer)
        self.assertIn("已从管家对话分叉出", answer["text"])
        self.same(web, answer["data"]["topic_id"], "from-butler.md", ("先把账单迁走", "顺便看看缓存", "对账放周五"), "管家对话",
                  {"key": BUTLER, "number": None, "title": "", "kind": "butler"})

    def test_the_page_and_feishu_hand_a_new_topic_the_same_of_a_leads_conversation(self):
        _, web = self.web("op-l", LEAD, project_key=PID)
        answer = self.tool("project_topic_fork", request_id="f2", thread="负责人", title="查缓存", prompt="单独查缓存命中率")
        self.assertTrue(answer["ok"], answer)
        feishu = answer["data"]["topic_id"]
        self.same(web, feishu, "from-lead.md", ("负责人先出方案", "按方案一"), "负责人对话",
                  {"key": LEAD, "number": None, "title": "迁移账单", "kind": "lead", "project_key": PID})
        for topic in (web, feishu):  # Both are the project's, neither is its lead.
            self.assertIn(topic, self.reload()["threads"])
            self.assertEqual(load_topic(self.state, topic)["project"], projects.project_field(PID, projects.MEMBER))

    def same(self, web, feishu, name, order, called, branched):
        contexts, records = [], []
        for topic in (web, feishu):
            context, files = self.files(topic)
            self.assertEqual(list(files), [name])
            text = files[name]
            self.assertTrue(text.startswith(f"# 原话题只读会话记录（来自{called}"), text[:60])
            self.assertEqual([words for words in order if words not in text], [], text)
            places = [text.index(words) for words in order]
            self.assertEqual(places, sorted(places))  # One conversation in the order it was held, the butler's tracks together.
            data = load_topic(self.state, topic)
            self.assertEqual({key: value for key, value in data["branched_from"].items() if key != "at"}, branched)
            self.assertEqual(data["branch"]["state"], "exploring")  # Either may be taken back or dropped (web_branch.py).
            self.assertNotIn("forked_from", data)  # No session of the butler's or a lead's is copied.
            contexts.append({key: value for key, value in context.items() if key not in ("transcript_path", "at", "created_at")})
            records.append(text.split("\n", 3)[3])
        self.assertEqual(contexts[0], contexts[1])
        self.assertEqual(records[0], records[1])
        note = switch_handoff.branch_note(self.files(feishu)[0], 2)
        self.assertIn(f"本话题是从{called}", note)
        self.assertNotIn(f"原话题 {called}", note)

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
        self.assertIn(f"这里只有最近 {LONG_SOURCE_ROUNDS} 轮，更早的没有收进来，仍在管家对话里", text)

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
