"""用户亲口说的话单独存一份 (core/spoken.py): whatever way his words reach a turn, the turn's record says which of the text
its model reads he said himself, and a quote is proved by nothing else (app/memory/memory_proof.py). One test a way in, each in
both of the state's modes: the Bridge's own code from the message in to the record, no text of its own worded here."""
from __future__ import annotations

import ast
import dataclasses
import json
import os
import re
import unittest
from types import SimpleNamespace
from unittest import mock

from support import REPO
from support.records import write_topic
from support.state_db import db_home, file_home
from test_butler import BUTLER, CHAT, ButlerUnifiedCase

from covey.app.answers import FEEDBACK_START, SPOKEN
from covey.app.butler import butler_asks
from covey.app.memory import memory_proof, memory_turn
from covey.app.steer.source_watch import SourceWatch
from covey.app.turns.runner_spawn import dump_job, load_job
from covey.core import projects, spoken, turn_source
from covey.core.deliveries import update_delivery, written_since
from covey.core.groups import activated, save_group
from covey.core.jobs import find_job_record, upsert_job_record
from covey.core.memory_gate import Proof
from covey.core.message_ref import EDIT_HEAD, RECALL_HEAD
from covey.core.state import write_json
from covey.core.topics import remember_topic_message
from covey.feishu.media import MERGE_FORWARD_TYPE, enrich_incoming_event

GROUP, MATE = "oc_team0001", "ou_mate0012345678"
BOT = {"id": "ou_bot", "key": "@_user_1", "name": "Covey"}
TOPIC = "c3" * 16
HIS = "以后都先出方案再动手"
THEIRS = "以后一律直接部署上线"  # A colleague's, a model's or the Bridge's: never to be proved his.
LONG = "先说一下背景，" * 60 + HIS


def text_item(mid, text, sender="ou_mate0012345678", **fields):
    return {"message_id": mid, "msg_type": "text", "create_time": "1000", "body": {"content": json.dumps({"text": text}, ensure_ascii=False)},
            "sender": {"id": sender, "sender_type": "user"}, **fields}


class Entries:
    """The table, a row a test; ``home`` the mode."""

    home = None

    def make_state_dir(self):
        return type(self).home(self).state

    def setUp(self):
        # An older release's settings files, looked for on the disk itself in either mode: none here, and no part of this.
        self.enterContext(mock.patch("covey.core.model_settings._note_ignored_legacy"))
        self.enterContext(mock.patch.dict(os.environ, {projects.ENV: "1"}))
        super().setUp()
        self.access = self.app.runtime.access
        self.access.identify(app_id="cli_app", bot_open_id="ou_bot")
        self.access.lookup = lambda profile, chat_id: {"external": False}
        self.access.members = lambda profile, chat_id: [{"id": "owner", "name": "李四"}, {"id": MATE, "name": "张三"}]
        self.access.remember_owner_chat(CHAT)
        write_json(self.state / "bot-identity.json", {"owner": "owner", "owner_name": "李四"})
        save_group(self.state, GROUP, lambda record: activated(record, "owner", False))
        self.details = {}
        for app in self.app.apps.values():
            app.messenger.send_text = mock.Mock(return_value="om_handed")

    # ------------------------------------------------------------------------------------------------ what comes in

    def say(self, mid, content, *, sender="owner", chat=CHAT, kind="text", **fields):
        """The message ``mid`` through the Bridge's own way in; what it quotes or forwards is read from ``details``."""
        def enrich(event, *args, **kwargs):
            return enrich_incoming_event(event, *args, **{**kwargs, "fetch_message_details": True, "message_detail_fetcher": lambda found, *_:
                                                          self.details.get(found, {"ok": False, "error": "not found"})})
        group = {"chat_type": "group", "sender_type": "user", "mentions": [BOT]} if chat == GROUP else {"chat_type": "p2p"}
        with mock.patch("covey.app.app.enrich_incoming_event", side_effect=enrich):
            self.app.handle_event({"chat_id": chat, "sender_id": sender, "message_id": mid, "root_id": "", "message_type": kind,
                                   "content": content, **group, **fields}, self.ctx)

    def topic(self, chat=CHAT):
        """An ordinary topic of ``chat`` whose thread hangs under om_root."""
        write_topic(self.state, {"topic_id": TOPIC}, topic_id=TOPIC, chat_id=chat, harness_id="claude", binding_revision=1, topic_number=12,
                    title="迁移订单库", root_id="om_root", workspace_locked=True, workdir=str(self.work), workspace_name="ws")
        remember_topic_message(self.state, TOPIC, chat, "om_root")
        return {"root_id": "om_root", "thread_id": "omt_1", "chat": chat}

    def running(self, mid):
        """The job of ``mid``, taking supplements."""
        job = self.app.runtime.jobs.find(0, mid)
        job.execution_started = True
        job.timings["backend_requested"] = 0
        job.backend_control = SimpleNamespace(steer=mock.Mock(return_value=None), supports_steer=True)
        return job

    def forwarded(self, mid, *texts):
        self.details[mid] = {"ok": True, "data": {"items": [text_item(f"{mid}_{n}", text) for n, text in enumerate(texts)]}}

    # ------------------------------------------------------------------------------------------------ what is kept of it

    def only_his(self, key, *his, seen=(THEIRS,)):
        """The turn ``key`` proves ``his`` words and no word more; ``seen``, which its model read as well, prove nothing."""
        record = find_job_record(self.state, key)
        self.assertEqual([row["text"] for row in memory_proof.owner_rows(self.access, self.state, record)], list(his))
        read = "\n".join([str(record.get("prompt_text")), *(str(json.loads(path.read_text())["text"]) if self.home is file_home
                                                            else str(self.delivery(path)["text"]) for path in self.deliveries())])
        for words in seen:
            self.assertIn(words, read)
            self.assertFalse(self.proves(key, words), words)
        for words in his:
            self.assertTrue(self.proves(key, words), words)

    def proves(self, key, quote):
        return memory_proof.prove(self.access, self.state, Proof(quote=quote, via="butler"), job_key=key) is not None

    def deliveries(self):
        return list(written_since(self.state, 0))

    def delivery(self, path):
        from covey.core.deliveries import read_delivery
        return read_delivery(path)

    def read_all(self):
        """The running turn read every supplement sent into it."""
        for path in self.deliveries():
            update_delivery(path, status="read")

    # ------------------------------------------------------------------------------------------------ the ways in

    def test_his_private_message(self):
        self.say("om_1", HIS)
        self.only_his("om_1", HIS, seen=())

    def test_a_group_of_his_and_a_colleague_in_it(self):
        self.say("om_1", "@_user_1 " + HIS, chat=GROUP)
        self.assertIn("发送者：", find_job_record(self.state, "om_1")["prompt_text"])
        self.only_his("om_1", HIS, seen=("发送者",))
        self.say("om_2", "@_user_1 " + THEIRS, chat=GROUP, sender=MATE)
        self.only_his("om_2")

    def test_a_merged_forward_alone_and_into_a_running_turn_of_a_group(self):
        self.forwarded("om_f", THEIRS, "收到")
        self.say("om_f", "x", kind=MERGE_FORWARD_TYPE)
        self.only_his("om_f")
        where = self.topic(GROUP)
        self.say("om_1", "@_user_1 " + HIS, **where)
        control = self.running("om_1").backend_control
        self.forwarded("om_g", THEIRS, "收到")
        self.say("om_g", "x", kind=MERGE_FORWARD_TYPE, **where)
        self.assertIn(THEIRS, control.steer.call_args.args[0])  # Behind the line of who sent it, where the leak was.
        self.read_all()
        self.only_his("om_1", HIS)

    def test_a_message_that_quotes_another(self):
        self.details["om_old"] = {"ok": True, "data": {"items": [text_item("om_old", THEIRS)]}}
        self.say("om_1", HIS, parent_id="om_old", **self.topic())
        self.only_his("om_1", HIS)

    def test_a_message_he_edited(self):
        for chat in (CHAT, GROUP):
            with self.subTest(chat=chat):
                mid = "om_e" + chat[-1]
                self.say(mid, "旧的说法", **({"chat": GROUP} if chat == GROUP else self.topic()))
                self.running(mid)
                edited = {"ok": True, "data": {"items": [text_item(mid, HIS, "owner", updated=True, update_time="2000")]}}
                watch = SourceWatch(self.app.runtime, self.app.topics, self.app.messenger, self.app.apps["claude"].voice)
                with mock.patch("covey.feishu.message_read.fetch_message_detail", return_value=edited):
                    watch.round(self.ctx)
                self.read_all()
                self.only_his(mid, HIS, seen=(EDIT_HEAD[:12],))  # In the old words' place, without the Bridge's heading.

    def test_what_joins_a_turn_before_it_starts(self):
        """A forward alone waits for his words of it: they are the turn's own then, for who reads its record alone as well."""
        self.forwarded("om_f", THEIRS, "收到")
        self.say("om_f", "x", kind=MERGE_FORWARD_TYPE, message_type=MERGE_FORWARD_TYPE)
        self.assertEqual(self.app.runtime.jobs.find(0, "om_f").spoken, [])
        self.say("om_1", HIS)
        self.assertIn(HIS, find_job_record(self.state, "om_f")["prompt_text"])
        self.only_his("om_f", HIS)
        job, record = self.app.runtime.jobs.find(0, "om_f"), find_job_record(self.state, "om_f")
        for name, held in (("job", job), ("record", record), ("runner", load_job(json.loads(json.dumps(dump_job(job)))))):
            with self.subTest(name):
                self.assertEqual(memory_turn.owner_words(held, self.state), HIS)

    def test_a_supplement_he_recalled(self):
        """Into a turn not started yet and into one that runs: what he took back is not learned from it, nor proves a rule."""
        self.forwarded("om_f", THEIRS, "收到")
        self.say("om_f", "x", kind=MERGE_FORWARD_TYPE, message_type=MERGE_FORWARD_TYPE)
        self.say("om_2", HIS)
        self.say("om_1", "看看怎么部署", **self.topic())
        self.running("om_1")
        self.say("om_3", HIS, root_id="om_root", thread_id="omt_1")
        self.read_all()
        watch = SourceWatch(self.app.runtime, self.app.topics, self.app.messenger, self.app.apps["claude"].voice)
        for mid, added, left in (("om_f", "om_2", []), ("om_1", "om_3", ["看看怎么部署"])):
            with self.subTest(mid):
                self.only_his(mid, *left, HIS, seen=())
                gone = {"ok": True, "data": {"items": [text_item(added, "", "owner", deleted=True)]}}
                with mock.patch("covey.feishu.message_read.fetch_message_detail",
                                side_effect=lambda found, *_: gone if found == added else {"ok": False}):
                    watch.round(self.ctx)
                self.read_all()
                self.only_his(mid, *left, seen=(RECALL_HEAD, HIS))
                self.assertEqual(memory_turn.owner_words(find_job_record(self.state, mid), self.state), "\n".join(left))

    def test_what_he_wrote_beside_questions_he_set_aside(self):
        """It waited with the card; the turn that takes the questions takes it too, one just come and one queued before."""
        from covey.app.answers import set_aside_answers
        from covey.cards.question_cards import SET_ASIDE
        from covey.core.store import transition_question

        app, where = self.app.apps["claude"], self.topic()
        for number, queued in enumerate((False, True)):
            with self.subTest(queued=queued):
                first, note, after = (f"om_{name}{number}" for name in ("a", "b", "c"))
                self.say(first, "看看怎么部署", **where)
                ctx = app.submission.event_context(self.ctx, {"chat_id": CHAT, "message_id": first})
                if queued:  # Behind the turn that asks, as a turn of its own.
                    self.running(first)
                    app.submission.enqueue_chat_job(ctx, "继续", CHAT, after, sender_id="owner", spoken=spoken.said("继续", "owner", after))
                token = self.ask(first, THEIRS, "还要什么", token=f"{number}c" * 8)
                self.app.runtime.unregister_reply_job(self.app.runtime.jobs.find(0, first))
                upsert_job_record(self.state, first, status="waiting_user", backend="claude")
                self.say(note, HIS, **where)  # Two questions: words answer neither, and wait with the card.
                aside = transition_question(self.state / "questions" / f"{token}.json", {"pending"}, status=SET_ASIDE,
                                            answers=set_aside_answers([{"id": "q0"}, {"id": "q1"}]))
                self.assertIsNotNone(aside)
                if not queued:
                    self.say(after, "继续", **where)
                else:
                    job = self.app.runtime.jobs.find(0, after)
                    app.controls.acknowledge_waiting_answer(ctx, job)
                    upsert_job_record(self.state, after, prompt_text=job.prompt_text)
                record = find_job_record(self.state, after)
                self.assertIn(HIS, self.app.runtime.jobs.find(0, after).prompt_text)
                self.assertEqual(memory_turn.owner_words(record, self.state), HIS + "\n继续")
                self.only_his(after, HIS, "继续")
                self.app.runtime.unregister_reply_job(self.app.runtime.jobs.find(0, after))
                upsert_job_record(self.state, after, status="done")

    def test_what_he_answered_on_the_page_that_the_butler_answers_a_topic_by(self):
        """He answered the butler's question on the page, and it answers a topic's by what he said there: his, in the topic."""
        from covey.app.answers import WEB
        from covey.app.butler import butler_tools
        from covey.app.butler.butler_env import ButlerEnv
        from covey.core import butler_requests

        self.topic()
        self.say("om_t", "看看怎么部署", root_id="om_root", thread_id="omt_1")
        for number, by in enumerate((dict(channel=WEB, message_id="web-op-9"), dict(channel="message", message_id="m_wechat_7"))):
            with self.subTest(by["message_id"]):
                self.say(f"om_{number}", "帮我回一下")
                butlers = self.answered(f"om_{number}", THEIRS, HIS, token=f"{number}d" * 8, **by)
                token = self.ask("om_t", "先做哪个", token=f"{number}e" * 8)
                app = self.app.apps["claude"]
                ctx = app.submission.event_context(self.ctx, {"chat_id": CHAT, "message_id": "om_t"})
                env = ButlerEnv(self.app.runtime, SimpleNamespace(harnesses={}, target=lambda *_: (app, ctx, {})), None, None,
                                state_dir=self.state, profile="unit")
                with mock.patch.object(app.questions, "submit_answer") as submit, mock.patch.object(
                        butler_tools, "resolve", return_value=(TOPIC, [])):
                    butler_tools.question_answer(env, butler_requests.Request("r1", "question_answer", {
                        "topic": "T12", "answers": {"q0": "都行"}}, butlers, 0.0))
                self.assertEqual(submit.call_args.args[2], token)
                self.assertEqual(submit.call_args.args[3][SPOKEN], spoken.said(HIS, "owner", by["message_id"]))
                write_json(self.state / "questions" / f"{token}.json", {})
                self.app.runtime.unregister_reply_job(self.app.runtime.jobs.find(0, butlers))

    def ask(self, job_key, *questions, token="ab" * 8):
        """A question card of the turn ``job_key``; its token."""
        record = find_job_record(self.state, job_key)
        write_json(self.state / "questions" / f"{token}.json", {
            "token": token, "job_id": record["job_id"], "job_key": job_key, "topic_id": record["topic_id"], "chat_id": record["chat_id"],
            "status": "pending", "blocking": True, "created_at": 1, "source": "checkpoint", "backend": "claude",
            "questions": [{"id": f"q{index}", "header": "范围", "question": question, "options": [{"label": "都行", "description": ""}]}
                          for index, question in enumerate(questions)]})
        return token

    def answered(self, job_key, question, answer, *, token="ab" * 8, **by):
        """The turn ``job_key`` asked ``question`` and ended, he answered ``answer`` on its card: the turn that goes on from it."""
        self.ask(job_key, question, token=token)
        job = self.app.runtime.jobs.find(0, job_key)
        if job is not None:
            self.app.runtime.unregister_reply_job(job)
        upsert_job_record(self.state, job_key, status="waiting_user", backend="claude")
        app = self.app.apps["claude"]
        ctx = app.submission.event_context(self.ctx, {"chat_id": find_job_record(self.state, job_key)["chat_id"], "message_id": job_key})
        from covey.app.answers import CARD, AnswerBy
        app.questions.submit_answer(ctx, find_job_record(self.state, job_key)["chat_id"], token, {"answer_0": answer}, "evt-1",
                                    by=AnswerBy(**{"party": "owner", "channel": CARD, "open_id": "owner", **by}))
        return "answer-" + token

    def test_an_answer_and_the_same_turn_run_again(self):
        self.say("om_1", "看看怎么部署", **self.topic())
        key = self.answered("om_1", THEIRS, "不行\n" + HIS)
        self.assertFalse(self.proves(key, THEIRS))
        self.assertFalse(self.proves(self.again(key), THEIRS))  # The question's words, under an id that names no question.
        self.only_his(key, "看看怎么部署", "不行\n" + HIS)
        self.assertEqual(memory_turn.owner_words(find_job_record(self.state, key), self.state), "不行\n" + HIS)  # This turn's own.
        self.only_his(self.again(key), "看看怎么部署", "不行\n" + HIS)

    def again(self, key):
        """The turn ``key`` queued again (检查并继续, an automatic retry); the new turn's key."""
        record = find_job_record(self.state, key)
        job = self.app.runtime.jobs.find(0, key)
        if job is not None:
            self.app.runtime.unregister_reply_job(job)
        app, retry = self.app.apps["claude"], "retry-" + key[-8:]
        ctx = app.submission.event_context(self.ctx, {"chat_id": record["chat_id"], "message_id": key})
        app.controls.requeue(ctx, record["chat_id"], retry, upsert_job_record(self.state, key, status="failed", model="claude-model", effort="high"))
        return retry

    def test_a_turn_run_again_keeps_what_was_said_while_it_ran(self):
        where = self.topic()
        self.say("om_1", "先看下部署流程", **where)
        self.running("om_1")
        self.say("om_2", HIS, **where)
        self.read_all()
        self.only_his("om_1", "先看下部署流程", HIS, seen=())
        self.only_his(self.again("om_1"), "先看下部署流程", HIS, seen=())

    def test_a_supplement_the_turn_never_read_is_not_its_own(self):
        where = self.topic()
        self.say("om_1", "先看下部署流程", **where)
        self.running("om_1")
        self.say("om_2", HIS, **where)
        for path in self.deliveries():
            update_delivery(path, status="sent", target_ended=True)
        self.only_his("om_1", "先看下部署流程", seen=())

    def handed_on(self, words=LONG):
        """The butler's job a topic's turn on ``words`` handed on, whose model wrote THEIRS into the hand-on."""
        self.say("om_1", words, **self.topic())
        return self.hand_on()

    def hand_on(self):
        """The turn om_1 ends with its hand-on to the butler; the butler's job."""
        checkpoint = self.state / "om_1.cp.json"
        checkpoint.write_text(json.dumps({butler_asks.FIELD: {"ask": "记一条规矩", "why": "长期做法", "background": THEIRS}}, ensure_ascii=False))
        job = self.app.runtime.jobs.find(0, "om_1")
        self.app.runtime.unregister_reply_job(job)
        upsert_job_record(self.state, "om_1", status="done", verified_reply_authorized=True, checkpoint_path=str(checkpoint))
        butler_asks.collect(self.app, job, self.ctx)
        self.assertIsNotNone(find_job_record(self.state, "om_handed"), self.logs)
        return "om_handed"

    def test_a_hand_on_to_the_butler_and_its_retry(self):
        key = self.handed_on()
        record = find_job_record(self.state, key)
        self.assertEqual((record["topic_id"], turn_source.kind(record)), (BUTLER, turn_source.HANDOVER))
        self.only_his(key, LONG)
        self.only_his(self.again(key), LONG)

    def test_a_hand_on_to_the_butler_that_goes_on_from_its_question(self):
        self.only_his(self.answered(self.handed_on(), THEIRS + "？", "只记这个专项"), LONG, "只记这个专项")

    def test_a_forward_into_a_turn_of_his_personal_group_that_is_handed_on(self):
        """The line of who sent it stands before the forward in a group: a colleague's words in it were the hand-on's then."""
        spaces = self.access.spaces
        self.enterContext(mock.patch.object(self.access, "spaces", dataclasses.replace(spaces, personal_groups=frozenset({GROUP}))))
        where = self.topic(GROUP)
        self.say("om_1", "@_user_1 " + HIS, **where)
        self.running("om_1")
        self.forwarded("om_g", THEIRS, "收到")
        self.say("om_g", "x", kind=MERGE_FORWARD_TYPE, **where)
        self.read_all()
        self.only_his(self.hand_on(), HIS)

    def test_a_task_runner_reads_them_as_the_bridge_does(self):
        key = self.handed_on()
        job = self.app.runtime.jobs.find(0, key)
        there = load_job(json.loads(json.dumps(dump_job(job))))
        self.assertEqual(memory_turn.owner_words(there, self.state), LONG)
        self.assertEqual(there.spoken, job.spoken)
        # A job queued before a restart is made again from its record.
        app = self.app.apps["claude"]
        self.assertEqual(app.submission.job_from_record(self.ctx, find_job_record(self.state, key)).spoken, job.spoken)


class FileModeTest(Entries, ButlerUnifiedCase):
    home = staticmethod(file_home)


class DatabaseModeTest(Entries, ButlerUnifiedCase):
    home = staticmethod(db_home)


OLD_FORWARD = f"合并转发消息，共 2 条记录。\n\n[1] 发送者：同事甲\n{THEIRS}\n\n[2] 发送者：同事乙\n收到"


class OldRecordTest(unittest.TestCase):
    """A record of a release before the field: proved only where nothing but his words can be in its text."""

    def rows(self, **record):
        with mock.patch("covey.app.butler.butler_handoff.took", return_value=[]):
            return [row["text"] for row in memory_proof.turn_rows("/nowhere", {"key": "om_1", "message_id": "om_1", "chat_id": CHAT,
                                                                               "sender_id": "owner", **record})]

    def test_what_little_is_read_of_one(self):
        answer = "用户补充回答：\n" + THEIRS + "\n不行\n" + HIS
        source = turn_source.make(turn_source.ANSWER, asserted_by=turn_source.PARTY_OWNER, origin={"question": "ab" * 8})
        for name, record, his in (
                ("a-message", dict(user_text=HIS), [HIS]),
                ("a-hand-on", dict(user_text=HIS, turn_source=turn_source.make(turn_source.HANDOVER, asserted_by=turn_source.PARTY_OWNER,
                                                                              origin={"message_id": "om_0"})), []),
                ("an-edit", dict(user_text=EDIT_HEAD + "\n\n" + HIS), []),
                ("an-answer-whose-question-is-gone", dict(user_text=answer, message_id="retry-1", turn_source=source), []),
                ("a-merged-forward", dict(user_text=OLD_FORWARD), []),
                ("one-in-a-group-of-his", dict(user_text="【发送人：用户本人】\n\n" + OLD_FORWARD), []),
                ("a-groups-messages-taken-as-one", dict(user_text="同话题串连续消息（合并判定）：\n同事甲：" + THEIRS + "\n\n" + HIS), []),
                ("a-message-quoted-outside-feishu", dict(user_text=f"[引用消息]\n{THEIRS}\n\n{HIS}"), []),
                ("a-recalled-one", dict(user_text=f"{RECALL_HEAD}不要再按它做：「{HIS}」"), []),
                ("a-feedback", dict(user_text=FEEDBACK_START + HIS), [HIS]),
                ("a-forward-in-short-with-his-words", dict(user_text="[合并转发 2 条]\n" + HIS), ["[合并转发 2 条]\n" + HIS]),
                ("nobody-said", dict(user_text=HIS, spoken=[]), [])):
            with self.subTest(name):
                self.assertEqual(self.rows(**record), his)

    def test_what_was_sent_on_to_him_beside_an_answer_or_a_feedback_is_not_his(self):
        """As the release before wrote them (``answer_message``): the butler's and a lead's notes last, his own before."""
        from covey.app.answers import SKIPPED, answer_message, set_aside_answers

        question, picked = {"id": "q", "question": "先做哪个"}, {"q": {"answers": [HIS]}}
        his, relayed = {"text": "先看日志"}, [{"text": THEIRS + "\n\n用户另外补充：\n" + THEIRS, "by": by} for by in ("butler", "lead")]
        source = turn_source.make(turn_source.ANSWER, asserted_by=turn_source.PARTY_OWNER, origin={"question": "ab" * 8})
        for name, answers, feedback, notes, words in (
                ("feedback", picked, HIS, relayed, HIS), ("feedback-and-a-note", picked, HIS, [*relayed, his], HIS + "\n先看日志"),
                ("answer", picked, "", [*relayed, his], HIS + "\n先看日志"),
                ("skipped", set_aside_answers([question]), "", [his], "先看日志")):
            with self.subTest(name), mock.patch("covey.app.turns.answer_cards.asked_questions", return_value=["先做哪个"]):
                shown, *_ = answer_message({"questions": [question]}, answers, feedback, notes)
                self.assertIn(THEIRS if relayed[0] in notes else SKIPPED, shown)
                self.assertEqual(self.rows(user_text=shown, message_id="answer-" + "ab" * 8, turn_source=source), [words])
                # The butler's answer for him: its words and its pick.
                self.assertEqual(self.rows(user_text=shown, message_id="answer-" + "ab" * 8, turn_source={**source, "via": "butler"}), [])

    def test_an_answers_question_is_found_by_the_turns_source(self):
        """A turn run again has an id of its own; Feishu's text may keep Windows line ends."""
        with mock.patch("covey.app.turns.answer_cards.asked_questions",
                        side_effect=lambda state, turn: [THEIRS + "\r\n要吗"] if turn == "answer-" + "ab" * 8 else []):
            self.assertEqual(self.rows(message_id="retry-1", user_text=f"用户补充回答：\n{THEIRS}\n要吗\n不行\n{HIS}",
                                       turn_source=turn_source.make(turn_source.ANSWER, asserted_by=turn_source.PARTY_OWNER,
                                                                    origin={"question": "ab" * 8})), ["不行\n" + HIS])


class RowsTest(unittest.TestCase):
    def test_a_message_said_again_counts_once_as_said_last_and_old_turns_words_are_bounded(self):
        rows = [*spoken.said("旧", "a", "m1"), *spoken.said("别的", "a", "m2"), *spoken.said("新", "a", "m1")]
        self.assertEqual([row["text"] for row in spoken.latest(rows)], ["新", "别的"])
        many = [row for n in range(5) for row in spoken.said(str(n) * (spoken.EARLIER_CHARS // 2), "a", f"m{n}")]
        kept = spoken.earlier(many)
        self.assertEqual([(row["mid"], row["earlier"]) for row in kept], [("m3", True), ("m4", True)])

    def test_an_answer_to_several_questions_is_one_message_whole(self):
        from covey.app.answers import SKIPPED, answer_spoken

        record = {"answers": {"a": {"answers": ["先迁账单"]}, "b": {"answers": [SKIPPED]}, "c": {"answers": ["周五", "周六"]}},
                  "supplement": HIS, "answer_by": {"party": "owner", "channel": "web", "message_id": "web-op-1"}}
        rows = answer_spoken(record, "a")
        self.assertEqual(rows, spoken.said("先迁账单\n\n周五；周六\n\n" + HIS, "a", "web-op-1"))
        self.assertEqual(spoken.latest(rows), rows)
        self.assertEqual(answer_spoken({**record, "answer_by": {"party": "butler", "message_id": "om_1"}}, "a"), [])


class NothingForgottenTest(unittest.TestCase):
    def test_every_queued_turn_says_whose_words_it_carries(self):
        """A call of ``enqueue_chat_job`` passes ``spoken`` or a source whose words are the Bridge's or an agent's. Forgotten,
        a turn proves nothing (never somebody else's words): found here rather than by him."""
        silent = {("covey/app/proxy/proxy.py", "submit"), ("covey/app/submission.py", "follow_up_job"),  # Nobody's own words.
                  ("covey/app/launch/harness_switch.py", "go_on")}
        found = set()
        for path in sorted((REPO / "covey" / "app").rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for function in ast.walk(tree):
                if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                for call in ast.walk(function):
                    if isinstance(call, ast.Call) and re.search(r"\benqueue_chat_job$", ast.unparse(call.func)):
                        names = {word.arg for word in call.keywords}
                        if not names & {"spoken", "source", None}:
                            found.add((str(path.relative_to(REPO)), function.name))
        self.assertEqual(found - silent, set())


if __name__ == "__main__":
    unittest.main()
