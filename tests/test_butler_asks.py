"""话题转交管家 (app/butler/butler_asks.py, docs/architecture.md 话题转交管家): the owner's own turn of a topic carries the rule, a
turn that wrote ``ask_butler`` is handed to the butler once (a message at the top level, then a queued butler turn with
the turn source ``handover``), and what cannot be handed on is said in the topic."""
from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support.records import write_topic
from test_butler import BUTLER as MAIN_BUTLER, CHAT as MAIN_CHAT, ButlerUnifiedCase

from covey.app.butler import butler_asks as asks
from covey.app import prompts
from covey.app.turns import detached
from covey.app.app import BridgeApp
from covey.core import butler, projects, schedules, turn_source
from covey.core.jobs import BridgeReplyJob, find_job_record, upsert_job_record
from covey.core.state import read_object
from covey.core.topics import message_topic, topic_file

CHAT, OWNER, TOPIC = "oc_owner", "ou_owner", "a1" * 16


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.enterContext(mock.patch.dict(os.environ, {projects.ENV: "1"}))
        self.enterContext(mock.patch.object(butler, "enabled", return_value=True))
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, topic_number=12, title="迁移订单库")
        self.logs = []
        self.access = SimpleNamespace(owner_turn=lambda chat, sender: sender in ("", OWNER) and chat == CHAT,
                                      agent_chat=lambda chat, group=None: chat == CHAT,
                                      spaces=SimpleNamespace(personal_groups=()))
        base = SimpleNamespace(profile="prof", state_dir=self.state)
        root = butler.butler_topic_id(CHAT)
        self.enqueue = mock.Mock(side_effect=lambda ctx, text, chat, message, **kwargs: SimpleNamespace(message_id=message))
        self.butler_app = SimpleNamespace(
            harness=SimpleNamespace(context=base),
            submission=SimpleNamespace(
                event_context=lambda context, event: SimpleNamespace(
                    topic_id=root, history_path=self.state / "topics" / root / "history.jsonl"),
                enqueue_chat_job=self.enqueue))
        self.app_for = mock.Mock(return_value=self.butler_app)
        self.send_text = mock.Mock(return_value="om_handed")
        self.send_message = mock.Mock(return_value="om_note")
        self.gateway = SimpleNamespace(
            runtime=SimpleNamespace(access=self.access, log=self.logs.append, owner_open_id=OWNER, in_runner=False),
            topics=SimpleNamespace(apps={"claude": SimpleNamespace(harness=SimpleNamespace(context=base))}, default="claude"),
            butler=SimpleNamespace(app_for=self.app_for, keep_topic=lambda ctx, app, chat: "claude-butler"),
            messenger=SimpleNamespace(send_text=self.send_text, send_message=self.send_message),
            voice=SimpleNamespace(safe_key=lambda key: key, key=lambda *parts: "-".join(map(str, parts))))
        self.ctx = SimpleNamespace(state_dir=self.state, profile="prof")
        self.enterContext(mock.patch.object(asks, "context_for_job", return_value=SimpleNamespace(
            profile="prof", reply_to_message_id="om_thread")))

    def turn(self, key="om_turn1", ask=None, **fields):
        """A finished turn of the topic whose checkpoint has ``ask`` as its ask_butler; the job the Bridge has of it."""
        checkpoint = self.state / f"{key}.cp.json"
        checkpoint.write_text(json.dumps({"phase": "完成", **({asks.FIELD: ask} if ask is not None else {})}, ensure_ascii=False))
        upsert_job_record(self.state, key, **{"status": "done", "verified_reply_authorized": True, "job_id": 7,
                                              "topic_id": TOPIC, "chat_id": CHAT, "message_id": key, "sender_id": OWNER,
                                              "user_text": "开个专项推进这件事", "checkpoint_path": str(checkpoint), **fields})
        return SimpleNamespace(message_id=key, job_id=7, topic_id=TOPIC, chat_id=CHAT)


class RuleTest(Case):
    def offered(self, message_id="om_1", sender=OWNER, topic=TOPIC, chat=CHAT, **fields):
        job = {"message_id": message_id, "chat_id": chat, "sender_id": sender, "topic_id": topic, **fields}
        return asks.offered(self.access, self.state, job)

    def test_the_owners_own_turn_of_a_topic_carries_the_rule(self):
        self.assertTrue(self.offered())
        self.assertTrue(self.offered("web-op1"))  # His words from the web page.
        self.assertTrue(self.offered(sender=""))  # A record without a sender, in his private chat.

    def test_hand_ons_wake_ups_answers_retries_and_other_peoples_turns_do_not(self):
        for message in ("main-abc", "lead-p1-3", "revisit-a1a1-1-0", "answer-q1"):  # q1: no question on record.
            self.assertFalse(self.offered(message), message)
        self.assertFalse(self.offered(sender="ou_colleague"))
        self.assertFalse(self.offered(chat="oc_somewhere"))  # No butler in that chat.
        self.assertFalse(self.offered(auto_retry=1))  # An automatic retry (app/turns/auto_retry.py COUNTS).
        self.assertFalse(self.offered(policy_retry={"of": "k"}))
        ask = turn_source.make(turn_source.ASK, asserted_by="topic", collab="c1")
        self.assertFalse(self.offered(turn_source=ask))  # A 协作 turn.

    def question(self, token, **fields):
        path = self.state / "questions" / f"{token}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"token": token, "topic_id": TOPIC, "chat_id": CHAT, "status": "answered", **fields}))

    def test_the_owners_answer_on_the_question_card_is_his_own_words(self):
        self.question("qcard", answer_event="evt-click-1")  # His click on the card.
        self.question("qweb", answer_event="web-op9")  # His answer from the web page.
        self.question("qsaid", answer_event="om_said")  # A message of the topic taken as the answer.
        for token in ("qcard", "qweb", "qsaid"):
            self.assertTrue(self.offered(f"answer-{token}"), token)
        self.assertFalse(self.offered("answer-qcard", sender="ou_colleague"))
        self.assertFalse(self.offered("answer-qcard", auto_retry=1))

    def test_an_answer_the_butler_or_a_lead_gave_for_him_is_not(self):
        self.question("qbutler", answer_event="main-req1")  # The butler's question_answer.
        self.question("qlead", answer_event="lead-req2", triage={"state": "answered_by_lead"})  # A lead's project_answer.
        self.question("qlead2", answer_event="evt", triage={"state": "answered_by_lead"})
        for token in ("qbutler", "qlead", "qlead2", "../qcard", ".hidden"):
            self.assertFalse(self.offered(f"answer-{token}"), token)

    def test_the_butlers_family_and_a_proxy_topic_do_not(self):
        self.assertFalse(self.offered(topic=butler.butler_topic_id(CHAT)))
        self.assertFalse(self.offered(topic=projects.lead_topic_id(CHAT, "p1p1p1")))
        write_topic(self.state, topic_id="b2" * 16, chat_id=CHAT, proxy={"contact": "x"})
        self.assertFalse(self.offered(topic="b2" * 16))

    def test_off_without_projects_or_the_butler(self):
        with mock.patch.dict(os.environ, {projects.ENV: "0"}):
            self.assertFalse(self.offered())
        with mock.patch.object(butler, "enabled", return_value=False):
            self.assertFalse(self.offered())

    def test_the_rule_is_put_after_the_checkpoint_file_of_the_owners_turn_only(self):
        from covey.app.turns.runs import Runs

        runs = SimpleNamespace(runtime=SimpleNamespace(access=self.access))
        ctx = SimpleNamespace(state_dir=self.state, topic_id=TOPIC)
        job = SimpleNamespace(topic_id="", chat_id=CHAT, message_id="om_1", sender_id=OWNER)
        self.assertEqual(Runs._ask_note(runs, ctx, job), "\n\n" + asks.rule())  # The context's topic when the job has none.
        self.assertEqual(Runs._ask_note(runs, ctx, SimpleNamespace(**{**vars(job), "message_id": "main-tok"})), "")

    def test_the_butlers_rule_reads_the_handed_message(self):
        self.assertIn(prompts.ASKED_RULE, "\n".join(prompts.project_rules()))
        self.assertIn(asks.HEAD.format(label="T12"), prompts.ASKED_RULE)
        with mock.patch.dict(os.environ, {projects.ENV: "0"}):
            self.assertEqual(prompts.project_rules(), ())

    def test_with_schedules_on_a_topic_hands_a_schedule_to_the_butler_and_off_the_rules_are_as_before(self):
        # T1127: a topic could not set a 周期任务 (the butler's tool alone) and spent half an hour looking for a way.
        with mock.patch.dict(os.environ, {schedules.SWITCH: "1"}):
            self.assertEqual(asks.rule(), asks.SCHEDULE_RULE)
            for words in ("建或改、停周期任务", "\"background\"", "crontab", "到点回来看"):
                self.assertIn(words, asks.rule())
            self.assertIn(prompts.ASKED_RULE + prompts.ASKED_SCHEDULE, "\n".join(prompts.project_rules()))
            self.assertIn("schedule_set", prompts.ASKED_SCHEDULE)
        with mock.patch.dict(os.environ, {schedules.SWITCH: "0"}):
            self.assertEqual(asks.rule(), asks.RULE)
            self.assertNotIn("周期任务", asks.rule())
            self.assertIn(prompts.ASKED_RULE, prompts.project_rules()[-1])
            self.assertNotIn("schedule_set", prompts.project_rules()[-1])

    def test_the_checkpoint_field_is_read_as_written_and_cut(self):
        self.assertEqual(asks.wanted({asks.FIELD: "开专项「X」"}), {"ask": "开专项「X」", "why": ""})
        self.assertEqual(asks.wanted({asks.FIELD: {"ask": "  开专项\n「X」 ", "why": "话题开不了"}}),
                         {"ask": "开专项 「X」", "why": "话题开不了"})
        self.assertEqual(len(asks.wanted({asks.FIELD: {"ask": "长" * 900}})["ask"]), asks.ASK_CHARS)
        for raw in (None, "", {"why": "x"}, ["开专项"], {"ask": "  "}):
            self.assertIsNone(asks.wanted({asks.FIELD: raw}), raw)
        self.assertIsNone(asks.wanted({}))
        got = asks.wanted({asks.FIELD: {"ask": "建周期任务", "background": " 看 /logs 下的 loss \n\n 异常就停  "}})
        self.assertEqual(got["background"], "看 /logs 下的 loss\n\n异常就停")  # Its lines kept, each on one line.
        self.assertNotIn("background", asks.wanted({asks.FIELD: {"ask": "建周期任务", "background": "  "}}))
        self.assertEqual(len(asks.wanted({asks.FIELD: {"ask": "x", "background": "长" * 3000}})["background"]),
                         asks.BACKGROUND_CHARS)


class HandOnTest(Case):
    ASK = {"ask": "开专项「迁移订单库」，按启动包推进，把 T12 收进去", "why": "话题开不了专项"}
    TEXT = "↪ T12 转给管家\n你在 T12 说：开个专项推进这件事\nT12 转交说明：开专项「迁移订单库」，按启动包推进，把 T12 收进去"

    def test_a_turn_with_an_ask_is_a_message_at_the_top_level_and_a_queued_handover_turn_of_the_butler(self):
        asks.collect(self.gateway, self.turn(ask=self.ASK), self.ctx)
        (profile, chat, text, key), _ = self.send_text.call_args
        self.assertEqual((profile, chat, text), ("prof", CHAT, self.TEXT))
        (target, shown, chat, message), kwargs = self.enqueue.call_args
        self.assertEqual((shown, chat, message, kwargs["prompt_content"], kwargs["sender_id"]),
                         (self.TEXT, CHAT, "om_handed", self.TEXT, OWNER))
        source = kwargs["source"]
        self.assertEqual((source["kind"], source["asserted_by"], source["recorded_by"], source["level"]),
                         (turn_source.HANDOVER, "owner", "bridge", "owner"))
        self.assertEqual(source["origin"], {"topic": TOPIC, "message_id": "om_turn1", "chat": CHAT})
        self.assertEqual(turn_source.refusal({"turn_source": source}), "")  # This release runs it.
        self.assertFalse(turn_source.behavior({"turn_source": source}).steers)  # Queued, never a 补充.
        self.assertEqual(message_topic(self.state, CHAT, "om_handed"), butler.butler_topic_id(CHAT))
        self.assertIn("om_handed", target.history_path.read_text(encoding="utf-8"))
        record = read_object(asks.record_path(self.state, "om_turn1"))
        self.assertEqual((record["state"], record["message_id"], record["butler_job"], record["why"]),
                         ("sent", "om_handed", "om_handed", "话题开不了专项"))
        self.send_message.assert_not_called()

    def test_a_schedules_background_reaches_the_butlers_model_only(self):
        ask = {"ask": "建周期任务：工作日 09:00 看训练 loss，结果交回 T12", "why": "周期任务只有管家能建",
               "background": "看 wandb 上 run-7 的 loss；高于 2.0 算异常，异常时交回 T12 排查"}
        asks.collect(self.gateway, self.turn(ask=ask), self.ctx)
        shown = self.send_text.call_args.args[2]
        self.assertNotIn("wandb", shown)  # The message at the top level is as before: three lines.
        (target, text, chat, message), kwargs = self.enqueue.call_args
        self.assertEqual(text, shown)
        self.assertTrue(kwargs["prompt_content"].startswith(shown + "\n\n"))
        self.assertIn(asks.BACKGROUND_HEAD.format(label="T12") + "\n" + ask["background"], kwargs["prompt_content"])
        self.assertEqual(read_object(asks.record_path(self.state, "om_turn1"))["background"], ask["background"])

    def test_the_butlers_model_reads_the_owners_message_whole_its_message_and_card_the_start(self):
        # W0-3 (T892 P0-2): the butler got 200 characters of the owner's message, a forward as "[合并转发 2 条]".
        whole = "合并转发消息，共 2 条记录。\n\n1. 张三：订单服务 502 了\n2. 李四：先看网关日志"
        asks.collect(self.gateway, self.turn(ask=self.ASK, user_text="[合并转发 2 条]", prompt_text=whole), self.ctx)
        text = self.send_text.call_args.args[2]
        self.assertNotIn("订单服务 502", text)
        (target, shown, chat, message), kwargs = self.enqueue.call_args
        self.assertEqual(shown, text)
        self.assertTrue(kwargs["prompt_content"].startswith(text + "\n\n"), kwargs["prompt_content"])
        self.assertIn("> 1. 张三：订单服务 502 了\n> 2. 李四：先看网关日志", kwargs["prompt_content"])

    def test_the_attachments_of_his_message_reach_the_butlers_model_and_not_the_card(self):
        # W0-3 P1-3: a topic's hand-over left the files behind, and the butler did not even know there were any.
        from covey.core.attachments import ATTACHMENTS_HEADER

        body = "\n".join(f"第 {i} 段：" + "这是一段比较长的原话，" * 6 for i in range(1, 9))
        media = self.state / "topics" / TOPIC / "incoming_media"
        media.mkdir(parents=True)
        image = media / "om_x-1.png"
        image.write_bytes(b"\x89PNG fake")
        prompt = "\n\n".join((body, ATTACHMENTS_HEADER, f"- 图片 1: `{image}`", "请在需要理解图片或文件内容时读取上述本地路径。"))
        asks.collect(self.gateway, self.turn(ask=self.ASK, user_text=body[:40] + "\n附件：图片 1 张", prompt_text=prompt), self.ctx)
        shown = self.send_text.call_args.args[2]
        got = self.enqueue.call_args.kwargs["prompt_content"]
        copy = self.state / "topics" / butler.butler_topic_id(CHAT) / "incoming_media" / "om_x-1.png"
        self.assertFalse(copy.exists())  # Nothing copied: the butler reads the topic's file by its path.
        self.assertIn(f"`{image.resolve()}`", got)
        self.assertIn("图片 1 张", got)
        self.assertTrue(all(f"> 第 {i} 段：" in got for i in range(1, 9)))  # The whole words, line breaks kept.
        self.assertNotIn("incoming_media", shown)  # The card and the history say no path.
        self.assertEqual(self.enqueue.call_args.args[1], shown)

    def test_an_attachment_outside_the_topics_files_is_not_carried(self):
        from covey.core.attachments import ATTACHMENTS_HEADER

        elsewhere = self.state / "elsewhere.png"
        elsewhere.write_bytes(b"x")
        prompt = "\n\n".join(("看这张图", ATTACHMENTS_HEADER, f"- 图片 1: `{elsewhere}`"))
        asks.collect(self.gateway, self.turn(ask=self.ASK, prompt_text=prompt), self.ctx)
        self.assertNotIn(str(elsewhere), self.enqueue.call_args.kwargs["prompt_content"])
        self.assertNotIn("附件", self.enqueue.call_args.kwargs["prompt_content"])

    def test_words_no_more_than_the_message_says_and_a_turn_not_on_his_message_add_nothing(self):
        asks.collect(self.gateway, self.turn(ask=self.ASK, prompt_text="开个专项推进这件事"), self.ctx)
        self.assertEqual(self.enqueue.call_args.kwargs["prompt_content"], self.TEXT)
        self.assertEqual(asks.whole_words({"message_id": "answer-q7", "prompt_text": "用户补充回答：很长的一段"}, "x"), "")

    def test_an_answer_on_the_question_card_is_handed_on_with_the_question_as_its_origin(self):
        questions = self.state / "questions"
        questions.mkdir(parents=True, exist_ok=True)
        (questions / "q7.json").write_text(json.dumps({"token": "q7", "topic_id": TOPIC, "chat_id": CHAT,
                                                       "status": "answered", "answer_event": "evt-click"}))
        asks.collect(self.gateway, self.turn("answer-q7", ask=self.ASK, user_text="用户补充回答：\n怎么推进\n交给管家"),
                     self.ctx)
        self.assertIn("你在 T12 说：用户补充回答： 怎么推进 交给管家", self.send_text.call_args.args[2])
        source = self.enqueue.call_args.kwargs["source"]
        self.assertEqual(source["origin"], {"topic": TOPIC, "message_id": "answer-q7", "chat": CHAT, "question": "q7"})
        self.assertEqual(source["level"], "owner")
        self.assertEqual(read_object(asks.record_path(self.state, "answer-q7"))["state"], "sent")

    def test_the_owners_words_come_from_the_topics_history_by_the_message_id(self):
        from covey.core.history_storage import append_history
        from covey.core.topics import topic_file

        history = topic_file(self.state, TOPIC).parent / "history.jsonl"
        append_history(history, "user", "把这个开成专项吧\n附件：", {"message_id": "om_turn1"})
        append_history(history, "assistant", "好，交给管家", {"message_id": "om_turn1"})
        asks.collect(self.gateway, self.turn(ask=self.ASK), self.ctx)
        self.assertIn("你在 T12 说：把这个开成专项吧", self.send_text.call_args.args[2])

    def test_a_turn_read_twice_and_a_later_turn_with_the_same_words_hand_on_once(self):
        asks.collect(self.gateway, self.turn(ask=self.ASK), self.ctx)
        asks.collect(self.gateway, self.turn(ask=self.ASK), self.ctx)
        asks.collect(self.gateway, self.turn("om_turn2", ask=self.ASK), self.ctx)  # Its checkpoint copied.
        self.assertEqual(self.send_text.call_count, 1)
        self.assertEqual(self.enqueue.call_count, 1)
        self.assertTrue(any("same words" in line for line in self.logs))
        asks.collect(self.gateway, self.turn("om_turn3", ask={"ask": "另开一个话题查 Y"}), self.ctx)
        self.assertEqual(self.send_text.call_count, 2)

    def test_what_is_not_handed_on(self):
        cases = {"om_failed": {"status": "failed"}, "om_unauthorized": {"verified_reply_authorized": False},
                 "main-tok": {}, "om_colleague": {"sender_id": "ou_colleague"}, "answer-q1": {}}
        for key, fields in cases.items():
            asks.collect(self.gateway, self.turn(key, ask=self.ASK, **fields), self.ctx)
        asks.collect(self.gateway, self.turn("om_none"), self.ctx)  # No ask_butler.
        self.send_text.assert_not_called()
        self.enqueue.assert_not_called()
        self.send_message.assert_not_called()
        self.assertEqual(sum("butler ask ignored" in line for line in self.logs), 5)

    def test_an_automatic_retrys_ask_is_not_handed_on_and_its_thread_says_so(self):
        asks.collect(self.gateway, self.turn("om_retry", ask=self.ASK, auto_retry=1, retry_of="om_turn0"), self.ctx)
        self.send_text.assert_not_called()
        (profile, chat, text, key), kwargs = self.send_message.call_args
        self.assertIn("这一轮是自动重试", text)
        self.assertEqual(kwargs["reply_to_message_id"], "om_thread")

    def test_no_butler_to_take_it_is_said_in_the_topic_and_a_later_turn_may_hand_it_on(self):
        self.app_for.return_value = None
        asks.collect(self.gateway, self.turn(ask=self.ASK), self.ctx)
        self.send_text.assert_not_called()
        (profile, chat, text, key), kwargs = self.send_message.call_args
        self.assertEqual((chat, kwargs["reply_to_message_id"]), (CHAT, "om_thread"))
        self.assertIn("没能交给管家：管家现在没有开", text)
        self.assertEqual(read_object(asks.record_path(self.state, "om_turn1"))["state"], "no_butler")
        self.app_for.return_value = self.butler_app  # The owner turned the butler on and asked again.
        asks.collect(self.gateway, self.turn("om_turn2", ask=self.ASK), self.ctx)
        self.assertEqual(self.send_text.call_count, 1)

    def test_a_message_that_did_not_go_out_is_not_sent_again_and_is_said(self):
        self.send_text.return_value = ""
        for ambiguous, word in ((False, "failed"), (True, "uncertain")):
            with self.subTest(word=word), mock.patch("covey.feishu.transport.last_failure",
                                                     return_value=SimpleNamespace(ambiguous=ambiguous)):
                key = f"om_{word}"
                asks.collect(self.gateway, self.turn(key, ask={"ask": f"开专项 {word}"}), self.ctx)
                asks.collect(self.gateway, self.turn(key, ask={"ask": f"开专项 {word}"}), self.ctx)
                self.assertEqual(read_object(asks.record_path(self.state, key))["state"], word)
        self.assertEqual(self.send_text.call_count, 2)  # Once each, never again.
        self.enqueue.assert_not_called()
        texts = [call.args[2] for call in self.send_message.call_args_list]
        self.assertIn("消息没发出去", texts[0])
        self.assertIn("可能没发出去：私聊里没看到“↪ T12 转给管家”", texts[1])

    def test_a_butler_turn_that_was_not_queued_is_said_and_not_handed_again(self):
        self.enqueue.side_effect = None
        self.enqueue.return_value = None
        asks.collect(self.gateway, self.turn(ask=self.ASK), self.ctx)
        self.assertEqual(read_object(asks.record_path(self.state, "om_turn1"))["state"], "not_queued")
        self.assertIn("管家的这一轮没排上", self.send_message.call_args.args[2])
        asks.collect(self.gateway, self.turn("om_turn2", ask=self.ASK), self.ctx)  # The message is there: not sent twice.
        self.assertEqual(self.send_text.call_count, 1)

    def test_a_butler_turn_whose_queueing_raised_is_said_and_never_left_sent(self):
        # T688: a task runner's enqueue_chat_job raised (任务进程不新建任务); collect swallowed it, the record stayed
        # "sent" with no butler turn and nothing said, and the same words were then taken as handed on for 7 days.
        self.enqueue.side_effect = RuntimeError("任务进程不新建任务")
        asks.collect(self.gateway, self.turn(ask=self.ASK), self.ctx)
        record = read_object(asks.record_path(self.state, "om_turn1"))
        self.assertEqual((record["state"], record["message_id"]), ("not_queued", "om_handed"))
        self.assertNotIn("butler_job", record)
        self.assertIn("管家的这一轮没排上", self.send_message.call_args.args[2])
        self.assertEqual(self.send_message.call_args.kwargs["reply_to_message_id"], "om_thread")
        self.assertTrue(any("butler ask raised" in line and "RuntimeError" in line for line in self.logs))
        asks.collect(self.gateway, self.turn("om_turn2", ask=self.ASK), self.ctx)  # The message is there: not again.
        self.assertEqual(self.send_text.call_count, 1)

    def test_a_step_that_raised_before_or_in_the_send_is_said_as_what_it_left(self):
        self.app_for.side_effect = OSError("topics unreadable")  # Nothing sent: a later turn may hand it on.
        asks.collect(self.gateway, self.turn("om_a", ask={"ask": "开专项 A"}), self.ctx)
        self.assertEqual(read_object(asks.record_path(self.state, "om_a"))["state"], "failed")
        self.assertIn("消息没发出去", self.send_message.call_args.args[2])
        self.send_text.assert_not_called()
        self.app_for.side_effect = None
        self.send_text.side_effect = TimeoutError("lark-cli")  # It may have gone: never sent again (rule 1).
        asks.collect(self.gateway, self.turn("om_b", ask={"ask": "开专项 B"}), self.ctx)
        self.assertEqual(read_object(asks.record_path(self.state, "om_b"))["state"], "uncertain")
        self.assertIn("可能没发出去", self.send_message.call_args.args[2])
        self.send_text.side_effect = None
        asks.collect(self.gateway, self.turn("om_a2", ask={"ask": "开专项 A"}), self.ctx)
        asks.collect(self.gateway, self.turn("om_b2", ask={"ask": "开专项 B"}), self.ctx)
        self.assertEqual([call.args[2].splitlines()[-1] for call in self.send_text.call_args_list[1:]],
                         ["T12 转交说明：开专项 A"])  # A again, B not.
        self.enqueue.assert_called_once()

    def test_a_task_runner_hands_nothing_on_and_its_bridge_does_once(self):
        # T688: a runner's process_reply_job reached collect too, sent "↪ T12 转给管家", could not queue the butler's
        # turn and left the record "sent"; its Bridge then skipped it as handed on.
        self.gateway.runtime.in_runner = True
        asks.collect(self.gateway, self.turn(ask=self.ASK), self.ctx)
        self.send_text.assert_not_called()
        self.enqueue.assert_not_called()
        self.send_message.assert_not_called()
        self.assertFalse((self.state / asks.FOLDER).exists())
        self.gateway.runtime.in_runner = False  # Its Bridge, once the runner has exited.
        asks.collect(self.gateway, self.turn(ask=self.ASK), self.ctx)
        self.assertEqual((self.send_text.call_count, self.enqueue.call_count), (1, 1))
        self.assertEqual(read_object(asks.record_path(self.state, "om_turn1"))["butler_job"], "om_handed")

    def test_nothing_at_all_with_the_switch_off(self):
        with mock.patch.dict(os.environ, {projects.ENV: "0"}):
            asks.collect(self.gateway, self.turn(ask=self.ASK), self.ctx)
        self.send_text.assert_not_called()
        self.assertFalse((self.state / asks.FOLDER).exists())

    def test_a_later_turn_may_hand_on_the_same_words_after_the_days(self):
        asks.collect(self.gateway, self.turn(ask=self.ASK), self.ctx)
        with mock.patch.object(asks.time, "time", return_value=time.time() + (asks.SAME_DAYS + 1) * 86400):
            asks.collect(self.gateway, self.turn("om_turn2", ask=self.ASK), self.ctx)
        self.assertEqual(self.send_text.call_count, 2)


class BackTest(Case):
    """交回 (T1142): an ask with ``back`` keeps it, the butler's model is told the result goes back by itself, and the
    butler's handover turn finds the asking topic (``back_of``) for the topics it opens or hands work to; its answer is one
    line in the asking topic's thread (``answered``)."""

    ASK = {"ask": "另开一个 Claude Code 只读话题，让 Fable 审这道题还该问哪些问题", "why": "另开话题只有管家能办", "back": True}
    OTHER = "b2" * 16

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ, {turn_source.SWITCH: "1"}))

    def handed(self, ask=None):
        """The topic's turn handed on, and the butler's turn on it as the Bridge recorded it: its job key."""
        asks.collect(self.gateway, self.turn(ask=ask or self.ASK), self.ctx)
        _, kwargs = self.enqueue.call_args
        upsert_job_record(self.state, "om_handed", status="running", job_id=8, topic_id=butler.butler_topic_id(CHAT),
                          chat_id=CHAT, message_id="om_handed", turn_source=kwargs["source"])
        return kwargs

    def test_the_ask_keeps_back_and_the_butlers_model_is_told_it_goes_back(self):
        kwargs = self.handed()
        self.assertTrue(read_object(asks.record_path(self.state, "om_turn1"))["back"])
        self.assertIn(asks.BACK_NOTE.format(label="T12"), kwargs["prompt_content"])
        self.assertNotIn("交回 T12", kwargs.get("content", ""))
        self.assertIsNone(asks.wanted({asks.FIELD: {"ask": "x", "back": "yes"}}).get("back"))
        self.assertIn(asks.BACK_RULE, asks.rule())
        with mock.patch.dict(os.environ, {turn_source.SWITCH: "0"}):
            self.assertNotIn(asks.BACK_RULE, asks.rule())
            self.assertNotIn("Bridge 会把结论交回", asks.butler_prompt("t", "T12", "", back=True))

    def test_the_butlers_handover_turn_finds_the_asking_topic_only_for_an_ask_with_back(self):
        self.handed()
        back = asks.back_of(self.state, "om_handed")
        self.assertEqual((back["topic"], back["chat"], back["message_id"], back["job_key"], back["job_id"]),
                         (TOPIC, CHAT, "om_turn1", "om_turn1", 7))
        self.assertEqual(back["words"], "开个专项推进这件事")
        self.assertEqual(asks.back_of(self.state, "om_turn1"), {})  # Not a handover turn.
        self.assertEqual(asks.back_of(self.state, "om_nothing"), {})

    def test_an_ask_without_back_hands_nothing_back(self):
        self.handed({k: v for k, v in self.ASK.items() if k != "back"})
        self.assertEqual(asks.back_of(self.state, "om_handed"), {})

    def test_the_butlers_topic_start_or_send_links_the_topic_it_opened_or_handed_to(self):
        from covey.app.butler import butler_topics

        self.handed()
        write_topic(self.state, topic_id=self.OTHER, chat_id=CHAT, topic_number=40, title="Fable 审题")
        upsert_job_record(self.state, "om_other", status="done", job_id=3, topic_id=self.OTHER, chat_id=CHAT,
                          message_id="om_other")
        flow = SimpleNamespace(hand_back=mock.Mock(return_value={"collab": {"id": "c"}}))
        env = SimpleNamespace(collab=flow, state_dir=self.state, chat=lambda: CHAT)
        request = SimpleNamespace(job_key="om_handed", args={})
        said = butler_topics.link_back(env, request, self.ctx, self.OTHER, text="只读审一遍")
        self.assertIn("交回 T12", said)
        _, kwargs = flow.hand_back.call_args
        self.assertEqual((kwargs["integrator"], kwargs["helper"], kwargs["text"], kwargs["after"]),
                         (TOPIC, self.OTHER, "只读审一遍", 3))  # Its task that ended before is not the answer.
        self.assertEqual((kwargs["root"]["message_id"], kwargs["root"]["job_id"]), ("om_turn1", 7))
        # The asking topic itself, a call of no handover turn, and 协作 off (no feature): nothing linked.
        flow.hand_back.reset_mock()
        self.assertEqual(butler_topics.link_back(env, request, self.ctx, TOPIC, text="x"), "")
        self.assertEqual(butler_topics.link_back(env, SimpleNamespace(job_key="om_turn1", args={}), self.ctx,
                                                 self.OTHER, text="x"), "")
        self.assertEqual(butler_topics.link_back(SimpleNamespace(collab=None, state_dir=self.state), request, self.ctx,
                                                 self.OTHER, text="x"), "")
        flow.hand_back.assert_not_called()
        self.assertEqual(butler_topics.joined("已开 T40：直接开工", "它做完会交回"), "已开 T40：直接开工。它做完会交回。")
        self.assertEqual(butler_topics.joined("已转给 T40。", ""), "已转给 T40。")

    def test_the_butlers_answer_is_one_line_in_the_asking_topics_thread(self):
        self.handed()
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, topic_number=12, title="迁移订单库", root_id="om_root12")
        upsert_job_record(self.state, "om_handed", status="done", verified_reply_authorized=True)
        job = SimpleNamespace(message_id="om_handed", job_id=8)
        with mock.patch.object(asks, "saved_reply", return_value="放到 T40「Fable 审题」里用 Claude Code 只读审。"):
            asks.answered(self.gateway, job, self.ctx)
            (profile, chat, text, key), kwargs = self.send_message.call_args
            self.assertEqual((chat, kwargs["reply_to_message_id"]), (CHAT, "om_root12"))
            self.assertEqual(text, "↩ 管家回复（T12 转的事）：放到 T40「Fable 审题」里用 Claude Code 只读审。")
            # Not the butler's handover turn, or not done: nothing.
            self.send_message.reset_mock()
            asks.answered(self.gateway, SimpleNamespace(message_id="om_turn1", job_id=7), self.ctx)
            source = find_job_record(self.state, "om_handed")["turn_source"]
            upsert_job_record(self.state, "om_handed2", status="failed", job_id=9, topic_id=butler.butler_topic_id(CHAT),
                              chat_id=CHAT, message_id="om_handed2", turn_source=source)
            asks.answered(self.gateway, SimpleNamespace(message_id="om_handed2", job_id=9), self.ctx)
            self.send_message.assert_not_called()


class TaskRunnerTest(ButlerUnifiedCase):
    """T688 through the Bridge's own parts: a topic's turn that wrote ask_butler ran in a task runner (its
    process_reply_job reaches the turn's end as a turn run in the Bridge does, runtime.detached() being False there);
    then its Bridge ends it once the runner has exited (app/turns/detached.py after_job, as finish_detached calls it)."""

    TOPIC = "c3" * 16

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ, {projects.ENV: "1"}))
        self.app.runtime.access.remember_owner_chat(MAIN_CHAT)
        self.app.messenger.send_text = mock.Mock(return_value="om_handed")
        write_topic(self.state, topic_id=self.TOPIC, chat_id=MAIN_CHAT, harness_id="claude", binding_revision=1,
                    topic_number=12, title="迁移订单库", workspace_locked=True)
        checkpoint = self.state / "om_turn.cp.json"
        checkpoint.write_text(json.dumps({asks.FIELD: HandOnTest.ASK}, ensure_ascii=False))
        upsert_job_record(self.state, "om_turn", status="done", verified_reply_authorized=True, job_id=7,
                          topic_id=self.TOPIC, chat_id=MAIN_CHAT, message_id="om_turn", sender_id="owner",
                          user_text="开个专项推进这件事", checkpoint_path=str(checkpoint), backend="claude")
        self.job = BridgeReplyJob(job_id=7, user_text="开个专项推进这件事", chat_id=MAIN_CHAT, message_id="om_turn",
                                  timeout=60, topic_id=self.TOPIC, sender_id="owner",
                                  history_path=topic_file(self.state, self.TOPIC).parent / "history.jsonl")
        self.job.harness_id = "claude"

    def run_turn(self, runner):
        """The job's process_reply_job, its turn already ended (done, the checkpoint written): ``runner`` is the
        runtime's link to its Bridge, None in the Bridge itself."""
        self.app.runtime.runner = runner
        try:
            with mock.patch("covey.app.turns.job_dispatch.check_or_raise"), \
                    mock.patch.object(BridgeApp, "process_reply_job", autospec=True) as turn:
                self.app.process_reply_job(self.job, self.ctx)
            turn.assert_called_once()
        finally:
            self.app.runtime.runner = None

    def test_the_runner_hands_nothing_on_and_leaves_no_queued_job_and_its_bridge_hands_it_on_once(self):
        self.run_turn(object())
        # Live on 2026-11-23 (T682's turn #6205): "↪ T682 转给管家" went out from the runner, its job #1 (the runner's
        # own count) was recorded queued and refused, the record said "sent", and the next deploy waited on job #1.
        self.app.messenger.send_text.assert_not_called()
        self.assertEqual(read_object(asks.record_path(self.state, "om_turn")), {})
        self.assertIsNone(find_job_record(self.state, "om_handed"))
        self.assertEqual(detached.restart_blockers(self.state), [])
        self.assertEqual(self.butler_jobs(), [])
        detached.after_job(self.app, self.app.apps["claude"], self.job, self.ctx)  # finish_detached's, in the Bridge.
        (profile, chat, text, key), _ = self.app.messenger.send_text.call_args
        self.assertEqual((chat, text.splitlines()[0]), (MAIN_CHAT, "↪ T12 转给管家"))
        (butler_job,) = self.butler_jobs()
        self.assertEqual((butler_job.message_id, butler_job.topic_id), ("om_handed", MAIN_BUTLER))
        self.assertEqual(turn_source.kind(butler_job), turn_source.HANDOVER)
        self.assertEqual(find_job_record(self.state, "om_handed")["status"], "queued")
        record = read_object(asks.record_path(self.state, "om_turn"))
        self.assertEqual((record["state"], record["butler_job"]), ("sent", "om_handed"))
        detached.after_job(self.app, self.app.apps["claude"], self.job, self.ctx)  # Read twice: handed on once.
        self.assertEqual((self.app.messenger.send_text.call_count, len(self.butler_jobs())), (1, 1))

    def test_a_turn_run_in_the_bridge_itself_is_handed_on_at_its_end_as_before(self):
        self.run_turn(None)  # No task runners (a test app): process_reply_job ends the turn here.
        self.assertEqual(self.app.messenger.send_text.call_count, 1)
        self.assertEqual([job.message_id for job in self.butler_jobs()], ["om_handed"])


class LeadHandOnTest(Case):
    """Project lead hand-on to the butler: allowed in owner-direct turns via project_ask_butler, header
    '↪ 专项「名称」负责人 转给管家', lossless full words/quotes/forwards/attachments, anti-bounce note, phase-1
    no back_of, and Feishu + Web receipt via answered() without waking the lead."""

    PID = "a1b2c3d4e5f6"
    ASK = {"ask": "另开新专项「报表升级」，把月报和周报统一重构", "why": "超出本专项范围，需要另开新专项"}

    def setUp(self):
        super().setUp()
        self.lead = projects.lead_topic_id(CHAT, self.PID)
        projects.create(self.state, projects.new_record(chat_id=CHAT, name="迁移订单库", goal="迁订单库",
                                                        project_id=self.PID, now=time.time()))
        projects.update_card(self.state, self.PID, message_id="om_project_card")
        write_topic(self.state, topic_id=self.lead, chat_id=CHAT, root_id="", thread_id="",
                    project=projects.project_field(self.PID, projects.LEAD))

    def lead_turn(self, key="om_lead1", ask=None, **fields):
        checkpoint = self.state / f"{key}.cp.json"
        checkpoint.write_text(json.dumps({"phase": "完成", **({asks.FIELD: ask} if ask is not None else {})}, ensure_ascii=False))
        upsert_job_record(self.state, key, **{"status": "done", "verified_reply_authorized": True, "job_id": 11,
                                              "topic_id": self.lead, "chat_id": CHAT, "message_id": key, "sender_id": OWNER,
                                              "user_text": "顺便另开一个报表升级专项", "checkpoint_path": str(checkpoint), **fields})
        return SimpleNamespace(message_id=key, job_id=11, topic_id=self.lead, chat_id=CHAT)

    def test_lead_is_allowed_in_topic_ok_but_never_offered_checkpoint_rule(self):
        from covey.core import butler_tracks

        owner_job = {"message_id": "om_l1", "chat_id": CHAT, "sender_id": OWNER, "topic_id": self.lead}
        self.assertTrue(asks.topic_ok(self.state, self.lead, CHAT, self.access))
        self.assertFalse(asks.offered(self.access, self.state, owner_job))  # Leads use Bridge tool, not checkpoint rules.
        self.assertFalse(asks.topic_ok(self.state, butler.butler_topic_id(CHAT), CHAT, self.access))
        self.assertFalse(asks.topic_ok(self.state, butler_tracks.track_topic_id(CHAT, 1), CHAT, self.access))
        write_topic(self.state, topic_id="d4" * 16, chat_id=CHAT, proxy={"contact": "colleague"})
        self.assertFalse(asks.topic_ok(self.state, "d4" * 16, CHAT, self.access))

    def test_lead_handover_uses_lead_header_carries_full_context_and_adds_anti_bounce_note(self):
        from covey.app.butler import butler_topics
        from covey.core.attachments import ATTACHMENTS_HEADER

        media = self.state / "topics" / self.lead / "incoming_media"
        media.mkdir(parents=True)
        image = media / "om_lead1-1.png"
        image.write_bytes(b"\x89PNG fake")
        whole = ("引用的消息：月报接口老超时\n\n合并转发消息，共 2 条记录。\n\n1. 王五：报表要重构\n2. 赵六：另立项目\n\n"
                 + "\n".join((ATTACHMENTS_HEADER, f"- 图片 1: `{image}`", "请在需要理解图片或文件内容时读取上述本地路径。")))
        ask = {**self.ASK, "background": "财务报表独立仓库在 reports-svc"}
        asks.collect(self.gateway, self.lead_turn("om_lead1", ask=ask, user_text="顺便另开报表专项\n附件：图片 1 张",
                                                  prompt_text=whole), self.ctx)
        (_, chat, text, _), _ = self.send_text.call_args
        self.assertEqual(chat, CHAT)
        self.assertEqual(text.splitlines()[0], "↪ 专项「迁移订单库」负责人 转给管家")
        self.assertIn("你在 专项「迁移订单库」负责人 说：顺便另开报表专项", text)
        self.assertIn("专项「迁移订单库」负责人 转交说明：另开新专项「报表升级」", text)
        self.assertNotIn("incoming_media", text)
        self.assertEqual(butler_topics.handover_words(text), "顺便另开报表专项")
        _, kwargs = self.enqueue.call_args
        prompt = kwargs["prompt_content"]
        self.assertIn("1. 王五：报表要重构", prompt)
        self.assertIn("引用的消息：月报接口老超时", prompt)
        self.assertIn(f"`{image.resolve()}`", prompt)
        self.assertIn("财务报表独立仓库在 reports-svc", prompt)
        self.assertIn("来源专项：「迁移订单库」", prompt)
        self.assertIn(self.PID, prompt)
        self.assertIn("不要用 project_send 弹回「迁移订单库」", prompt)
        self.assertNotIn("Bridge 会把结论交回", prompt)
        self.assertEqual(kwargs["source"]["origin"],
                         {"topic": self.lead, "message_id": "om_lead1", "chat": CHAT})
        self.assertEqual(kwargs["handoff"]["by"], "lead")
        self.assertEqual(kwargs["handoff"]["project_id"], self.PID)
        saved = read_object(asks.record_path(self.state, "om_lead1"))
        self.assertEqual((saved["state"], saved["from_lead"], saved["project_id"], saved["project_name"]),
                         ("sent", True, self.PID, "迁移订单库"))
        self.assertIn("↪ 专项「名称」负责人 转给管家", prompts.ASKED_RULE)
        self.assertIn("不要用 project_send 弹回来源专项", prompts.ASKED_RULE)

    def test_lead_talk_card_and_question_answer_pass_direct_and_carry_whole_words(self):
        talk_src = turn_source.make(turn_source.OWNER, asserted_by=turn_source.PARTY_OWNER,
                                    origin={"message_id": "om_card_src"}, via="card")
        asks.collect(self.gateway, self.lead_turn(
            "talk-card1", ask=self.ASK, turn_source=talk_src,
            user_text="另建周期任务", prompt_text="另建周期任务\n\n详细要求：每个工作日 09:00 汇总报错并检查队列",
        ), self.ctx)
        self.assertEqual(self.send_text.call_count, 1)
        self.assertIn("每个工作日 09:00 汇总报错", self.enqueue.call_args.kwargs["prompt_content"])

        questions = self.state / "questions"
        questions.mkdir(parents=True, exist_ok=True)
        (questions / "qlead1.json").write_text(json.dumps({
            "token": "qlead1", "topic_id": self.lead, "chat_id": CHAT, "status": "answered", "answer_event": "evt-1",
        }))
        asks.collect(self.gateway, self.lead_turn(
            "answer-qlead1", ask={"ask": "另开独立话题调研监控", "why": "独立需求"},
            user_text="用户补充回答：\n顺便另开一个监控调研话题",
        ), self.ctx)
        self.assertEqual(self.send_text.call_count, 2)
        self.assertEqual(self.enqueue.call_args.kwargs["source"]["origin"]["question"], "qlead1")

    def test_lead_non_direct_turns_are_rejected_and_retry_notifies_project_card_thread(self):
        wake_src = turn_source.make(turn_source.WAKE, asserted_by="bridge", origin={"project": self.PID})
        relay_src = turn_source.make(turn_source.RELAY, asserted_by="butler", origin={"message_id": "om_orig"})
        for key, fields in (
            (projects.wake_id(self.PID, 1), {"turn_source": wake_src}),
            ("main-req1", {"turn_source": relay_src}),
            ("revisit-lead-1", {}),
            ("om_other_user", {"sender_id": "ou_colleague"}),
        ):
            asks.collect(self.gateway, self.lead_turn(key, ask=self.ASK, **fields), self.ctx)
        self.send_text.assert_not_called()
        self.enqueue.assert_not_called()

        with mock.patch.object(asks, "context_for_job", return_value=SimpleNamespace(profile="prof", reply_to_message_id="")):
            asks.collect(self.gateway, self.lead_turn("om_lead_retry", ask=self.ASK, auto_retry=1, retry_of="om_lead0"), self.ctx)
        self.send_text.assert_not_called()
        (_, chat, text, _), kwargs = self.send_message.call_args
        self.assertEqual((chat, kwargs["reply_to_message_id"]), (CHAT, "om_project_card"))
        self.assertIn("自动重试", text)

    def test_lead_phase_one_ignores_back_and_blocks_back_of(self):
        with mock.patch.dict(os.environ, {turn_source.SWITCH: "1"}):
            asks.collect(self.gateway, self.lead_turn("om_lead_back", ask={**self.ASK, "back": True}), self.ctx)
            _, kwargs = self.enqueue.call_args
            self.assertNotIn("Bridge 会把结论交回", kwargs["prompt_content"])
            saved = read_object(asks.record_path(self.state, "om_lead_back"))
            self.assertNotIn("back", saved)
            upsert_job_record(self.state, "om_handed", status="running", job_id=12, topic_id=butler.butler_topic_id(CHAT),
                              chat_id=CHAT, message_id="om_handed", turn_source=kwargs["source"])
            self.assertEqual(asks.back_of(self.state, "om_handed"), {})
            # Even if a record on disk has back=True, back_of refuses lead topics.
            asks.write_json(asks.record_path(self.state, "om_lead_back"), {**saved, "back": True})
            self.assertEqual(asks.back_of(self.state, "om_handed"), {})

    def test_answered_writes_receipt_to_lead_card_thread_and_web_without_waking_lead(self):
        from covey.app.project import project_lead as lead_mod
        from covey.app.web import web_collect

        asks.collect(self.gateway, self.lead_turn("om_lead_ans", ask=self.ASK), self.ctx)
        _, kwargs = self.enqueue.call_args
        upsert_job_record(self.state, "om_handed", status="done", verified_reply_authorized=True, job_id=12,
                          topic_id=butler.butler_topic_id(CHAT), chat_id=CHAT, message_id="om_handed",
                          turn_source=kwargs["source"])
        sent_callbacks = []

        def fake_send(*args, **kw):
            cb = kw.get("on_sent")
            if cb is not None:
                cb("om_receipt_1")
                sent_callbacks.append("om_receipt_1")
            return "om_receipt_1"

        self.send_message.side_effect = fake_send
        with mock.patch.object(asks, "saved_reply", return_value="已另开专项「报表升级」并由负责人推进。"):
            asks.answered(self.gateway, SimpleNamespace(message_id="om_handed", job_id=12), self.ctx)

        (_, chat, text, _), kw = self.send_message.call_args
        self.assertEqual((chat, kw["reply_to_message_id"]), (CHAT, "om_project_card"))
        self.assertEqual(text, "↩ 管家回复（专项「迁移订单库」负责人 转的事）：已另开专项「报表升级」并由负责人推进。")
        self.assertEqual(sent_callbacks, ["om_receipt_1"])
        self.assertEqual(message_topic(self.state, CHAT, "om_receipt_1"), self.lead)
        # Must not write to project inbox or lead history.jsonl (zero re-wake / re-handover).
        self.assertEqual(lead_mod.inbox_items(self.state, self.PID), [])
        self.assertFalse((topic_file(self.state, self.lead).parent / "history.jsonl").exists())
        saved = read_object(asks.record_path(self.state, "om_lead_ans"))
        self.assertEqual(saved["answered_line"], text)
        self.assertGreater(saved["answered_at"], 0)
        # Web workbench lead timeline surfaces the receipt as a read-only event entry.
        collector = web_collect.Collector(SimpleNamespace(state_dir=self.state))
        collector.look_inputs(self.state, CHAT)
        entries = collector.lead_entries(self.state, self.lead, projects.read_record(self.state, self.PID), [], [], {})
        self.assertTrue(any(data["role"] == "event" and data["body"] == text for _, data, _ in entries))

        # Without a Feishu card message yet, answered() still records for Web and skips Feishu send cleanly.
        self.send_message.reset_mock()
        projects.update(self.state, self.PID, lambda rec: rec.pop("card", None))
        with mock.patch.object(asks, "saved_reply", return_value="已建好周期任务。"):
            asks.answered(self.gateway, SimpleNamespace(message_id="om_handed", job_id=12), self.ctx)
        self.send_message.assert_not_called()
        self.assertIn("已建好周期任务", read_object(asks.record_path(self.state, "om_lead_ans"))["answered_line"])


if __name__ == "__main__":
    unittest.main()
