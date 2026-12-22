"""Data contract v106: a 直答话题 a channel plugin opened in someone else's chat is gone on with from the web page. The page's words
keep their reply on the page by default (``web_reply`` page: the owner's own rules, nothing sent to that chat, none of its reactions
touched, its question shown on the page alone and waiting for the owner, no revisit) and, asked to (``reply_external``), go as that
chat's own turns go: in someone else's chat only the finished answer goes back, as a new message quoting nothing of that chat, its
failure, stop or question to the owner alone. Every turn after one (a supplement queued apart, a retry, an answer's continuation,
拆小再试, a 先问一句 on its draft) keeps where its reply goes, 看原因 stays on the page, and a redelivery never sends a page's reply out.
The page pins, renames and follows such a topic live as one of the owner's; it never pulls others in to collaborate on it."""
from __future__ import annotations

import dataclasses
import json
import os
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import make_job
from support.proxy import lark
from support.records import write_job, write_topic

from covey.app import runner_ipc
from covey.app.channels.plain_presenter import is_external_channel, is_isolated_external, resolve_plain_channel
from covey.app.submission import Submission
from covey.app.answers import SPOKEN, ask_id
from covey.app.panels import revisits
from covey.app.turns import detached, outbox, reply_polish, runner_spawn, saved_send
from covey.app.turns.turn_delivery import TurnDelivery
from covey.app.web import web_collect
from covey.core import (agent_command, autonomy_scope, board_read, channel_ids, failure, owner_send as drafts, topic_pins,
                        topic_wake, waiting, web_sync)
from covey.core.history_storage import append_history
from covey.core.jobs import find_job_record, upsert_job_record
from covey.core.result import ExecutionOutcome
from covey.core.saved_results import authorize_verified_reply, observe_verified_reply
from covey.core.state import write_json
from covey.core.topics import load_topic, message_topic, topic_title
from covey.feishu.transport import last_failure, set_failure

from test_external_agent_isolation import _FakeChannelAdapter, _IsolationBase
from test_owner_send import KEY, TOPIC, ZHANG, OwnerSendCase
from test_web_sync import CHAT, T0, Ctx, WebCase

ACCOUNT = "acct1"
SPACE = channel_ids.make_chat_id("chat-im", ACCOUNT, "c_colleague")
AGENT_TOPIC = "e" * 32
PAGE, EXTERNAL = agent_command.PAGE, agent_command.EXTERNAL
WEB_ONLY = "web_only_display"  # A question record's field: shown on the page alone (core/waiting.py WEB_ONLY).
PLAIN_SHOWN = "plain_display"  # And: said in its chat of another channel, the owner's own (core/waiting.py PLAIN_SHOWN).


def _outside_topic(state, chat_type="p2p", title="张三", audience="external"):
    write_topic(state, topic_id=AGENT_TOPIC, chat_id=SPACE, harness_id="claude", topic_number=2048, answer_only=True,
                root_id="om_agent_1",
                external_session={"channel": "chat-im", "account_id": ACCOUNT, "chat_id": SPACE, "raw_peer_id": "c_colleague",
                                  "chat_type": chat_type, "audience": audience, "chat_title": title,
                                  "isolated": audience == "external", "source_raw_message_id": "om_agent_1"})


class WebReplyFieldTest(unittest.TestCase):
    def test_only_the_two_values_count_on_a_job_or_a_record(self):
        self.assertEqual(agent_command.web_reply({"web_reply": "page"}), PAGE)
        self.assertEqual(agent_command.web_reply(make_job(web_reply="external")), EXTERNAL)
        self.assertEqual(agent_command.web_reply({"web_reply": "PAGE"}), "")
        self.assertEqual(agent_command.web_reply(make_job()), "", "a turn the page did not start in such a topic")
        self.assertEqual(agent_command.web_reply(None), "")

    def test_a_task_runner_gets_it_and_a_redelivery_rebuilds_it(self):
        dumped = runner_spawn.dump_job(make_job(web_reply=PAGE))
        self.assertEqual(dumped["extras"]["web_reply"], PAGE)
        self.assertEqual(runner_spawn.load_job(dumped).web_reply, PAGE)
        self.assertNotIn("web_reply", runner_spawn.dump_job(make_job())["extras"], "an old runner reads no new key")
        from covey.core.jobs import saved_job

        self.assertEqual(saved_job({"job_id": 3, "key": "k", "web_reply": EXTERNAL}, SPACE, AGENT_TOPIC, "").web_reply, EXTERNAL)

    def test_a_runners_continuation_asks_its_bridge_with_it_and_the_bridge_queues_it_so(self):
        with tempfile.TemporaryDirectory() as tmp:
            link = runner_ipc.RunnerLink(Path(tmp))
            ctx = SimpleNamespace(topic_id=AGENT_TOPIC, model="opus", effort="", work_mode="")
            with mock.patch.object(runner_ipc, "post", return_value="op1") as post, \
                    mock.patch.object(runner_ipc, "await_reply", return_value={"ok": True, "job_id": 7}), \
                    mock.patch.object(runner_ipc.live, "signal"):
                link.enqueue("claude", ctx, "答案", SPACE, "answer-t", None, web_reply=PAGE)
                link.enqueue("claude", ctx, "答案", "oc_owner", "answer-u", None)
            self.assertEqual(post.call_args_list[0][0][1]["web_reply"], PAGE)
            self.assertNotIn("web_reply", post.call_args_list[1][0][1])
            payload = {**post.call_args_list[0][0][1], "id": "op1", "deadline": time.time() + 60}
            owner = SimpleNamespace(submission=SimpleNamespace(enqueue_chat_job=mock.Mock(return_value=SimpleNamespace(job_id=8))))
            gateway = SimpleNamespace(apps={"claude": owner}, runtime=SimpleNamespace(log=mock.Mock()))
            target = SimpleNamespace(model="", effort="", work_mode="")
            with mock.patch.object(runner_ipc, "requested", return_value=False), \
                    mock.patch.object(runner_ipc, "take", return_value=[payload]), \
                    mock.patch.object(runner_ipc, "load_topic", return_value={}), \
                    mock.patch.object(runner_ipc, "topic_target", return_value=target), \
                    mock.patch.object(runner_ipc.dataclasses, "replace", side_effect=lambda obj, **kw: obj), \
                    mock.patch.object(runner_ipc, "ack") as ack:
                runner_ipc.serve_requests(gateway, None, make_job(), SimpleNamespace(state_dir=tmp), Path(tmp))
            self.assertEqual(owner.submission.enqueue_chat_job.call_args.kwargs["web_reply"], PAGE)
            self.assertTrue(ack.call_args[0][2])


class PlainRouteTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        _outside_topic(self.state)
        self.adapter = _FakeChannelAdapter("chat-im")
        self.runtime = SimpleNamespace(channels=SimpleNamespace(get=lambda slug: self.adapter if slug == "chat-im" else None),
                                       log=mock.Mock(), access=None)
        self.ctx = SimpleNamespace(state_dir=self.state, topic_id=AGENT_TOPIC)

    def job(self, reply, reply_to="web-op-1"):
        return make_job(topic_id=AGENT_TOPIC, chat_id=SPACE, message_id="web-op-1", reply_to_message_id=reply_to,
                        reply_channel="chat-im", reply_account=ACCOUNT, reply_chat_id=SPACE, reply_peer_id="c_colleague",
                        web_reply=reply)

    def test_a_page_turn_is_no_turn_of_that_chat(self):
        page = self.job(PAGE)
        self.assertEqual(is_external_channel(page, self.ctx), "")
        self.assertFalse(is_isolated_external(self.runtime, page, self.ctx))
        self.assertIsNone(resolve_plain_channel(self.runtime, page, self.ctx))
        set_failure(None)
        self.assertEqual(saved_send.send_plain_saved(self.runtime, self.ctx, page, "答复", "k-1"), (False, ""))
        self.assertEqual(last_failure().category, "web_only")
        self.assertFalse(last_failure().retryable)
        self.assertEqual(self.adapter.sends, [])
        self.assertTrue(saved_send.settle_plain_reaction(self.runtime, self.ctx, page, status="done"))
        self.assertEqual((self.adapter.reacts, self.adapter.unreacts), ([], []))

    def test_an_external_turn_is_isolated_and_quotes_no_message_of_that_chat(self):
        out = self.job(EXTERNAL)
        self.assertEqual(is_external_channel(out, self.ctx), "chat-im")
        self.assertTrue(is_isolated_external(self.runtime, out, self.ctx))
        route = resolve_plain_channel(self.runtime, out, self.ctx)
        self.assertEqual((route[1].chat_id, route[1].reply_to_message_id), (SPACE, ""), "web-op-1 is no message of that chat")
        # A result sent again later quotes the topic's first message (core/topics.py resolve_reply_target): not a page's turn.
        quoted = resolve_plain_channel(self.runtime, self.job(EXTERNAL, reply_to="om_agent_1"), self.ctx)
        self.assertEqual(quoted[1].reply_to_message_id, "", "the /agent message is not quoted either")
        chats_own = resolve_plain_channel(self.runtime, self.job("", reply_to="om_agent_1"), self.ctx)
        self.assertEqual(chats_own[1].reply_to_message_id, "om_agent_1", "the chat's own turn quotes as before")
        self.assertTrue(saved_send.settle_plain_reaction(self.runtime, self.ctx, out, status="done"))
        self.assertEqual((self.adapter.reacts, self.adapter.unreacts), ([], []), "the /agent message's reactions are not its")
        self.assertTrue(is_isolated_external(self.runtime, self.job(""), self.ctx), "the chat's own turn: as the session says")

    def test_an_external_turn_in_the_owners_own_chat_is_as_its_own_turns_are(self):
        _outside_topic(self.state, audience="self")
        self.assertFalse(is_isolated_external(self.runtime, self.job(EXTERNAL), self.ctx), "audience self: as runs.py's rules")
        self.assertFalse(is_isolated_external(self.runtime, self.job(""), self.ctx))
        self.assertFalse(is_isolated_external(self.runtime, self.job(PAGE), self.ctx))


class FollowUpTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        _outside_topic(self.state)
        self.ctx = SimpleNamespace(topic_id=AGENT_TOPIC, history_path=self.state / "topics" / AGENT_TOPIC / "history.jsonl")

    def follow(self, record, name, chat=SPACE):
        queued = mock.Mock(return_value=SimpleNamespace(job_id=12))
        owner = SimpleNamespace(runtime=SimpleNamespace(jobs=SimpleNamespace(topic_jobs=lambda topic, chat: [])),
                                harness=SimpleNamespace(topic_records=lambda ctx, chat: [record]), enqueue_chat_job=queued)
        said, job_id = Submission.follow_up_job(owner, self.ctx, chat, "follow-1", 5, name)
        self.assertEqual((said, job_id), ("", 12))
        return queued.call_args.kwargs["web_reply"]

    def test_why_stays_on_the_page_and_a_smaller_try_goes_where_its_turn_went(self):
        hung = {"job_id": 5, "topic_id": AGENT_TOPIC, "status": "interrupted", "user_text": "整理", "web_reply": EXTERNAL}
        self.assertEqual(self.follow(hung, failure.DIAGNOSE), PAGE, "看原因 is the owner's, whoever's turn stopped")
        self.assertEqual(self.follow({**hung, "web_reply": ""}, failure.DIAGNOSE), PAGE)
        refused = {"job_id": 5, "topic_id": AGENT_TOPIC, "status": "failed", "policy_stop": {"kind": "refusal"}, "user_text": "整理"}
        self.assertEqual(self.follow({**refused, "web_reply": EXTERNAL}, failure.SPLIT), EXTERNAL)
        self.assertEqual(self.follow({**refused, "web_reply": PAGE}, failure.SPLIT), PAGE)
        self.assertEqual(self.follow(refused, failure.SPLIT), "", "the chat's own turn: tried again as that chat's")
        self.assertEqual(self.follow({**hung, "web_reply": PAGE}, failure.DIAGNOSE, chat="oc_owner"), "", "not such a topic")


class OutsideTurnDeliveryTest(_IsolationBase):
    """A page's turn and one sent back, through the real enqueue, prompt, delivery, question and recovery paths."""

    def setUp(self):
        super().setUp()
        self.adapter = _FakeChannelAdapter("extchat", impersonates_owner=True, reactions=True)
        self.owner_chat = self._wire_adapter(self.adapter, feishu_enabled=True)
        self.app.runtime.access.active = lambda chat: False  # No group of the owner's team: the real access says so for these.
        ev = self._inbound(raw_peer="oc_peer_web", raw_msg="om_ext_1", text="/agent 帮我看看这份数据")
        self.chat = ev.chat_id
        self.adapter.remember_peer(self.chat, "oc_peer_web", ACCOUNT)
        self.jobs = []
        with mock.patch.object(self.app.runtime, "enqueue_reply_job", side_effect=lambda job, name: self.jobs.append(job)):
            self.app.handle_channel_event(ev, self.ctx)
        self.topic = self.jobs[0].topic_id
        self.claude = self.app.apps[self.jobs[0].harness_id or self.app.topics.default]
        self.where = self.app.topics.target(self.state, self.topic, self.chat)[1]
        self.reacts, self.unreacts = list(self.adapter.reacts), list(self.adapter.unreacts)

    def said(self, text, message, reply):
        with mock.patch.object(self.app.runtime, "enqueue_reply_job", side_effect=lambda job, name: self.jobs.append(job)):
            job = self.claude.submission.enqueue_chat_job(self.where, text, self.chat, message, web_reply=reply)
        self.assertIs(job, self.jobs[-1])
        return job

    def run_ctx(self, job):
        return dataclasses.replace(self.claude.harness.context, topic_id=job.topic_id, channel="extchat", account_id=ACCOUNT,
                                   workdir=job.workdir, history_path=job.history_path, session_path=job.session_path,
                                   reply_to_message_id=job.reply_to_message_id,
                                   options={**self.claude.harness.context.options, "raw_message_id": job.raw_message_id})

    def finish(self, job, status, text, *, in_runner=False, offline=False):
        """``job``'s turn ended with ``text`` and delivered as the real paths do; ``in_runner``: by a task runner apart (its result goes
        out from the Bridge after it, detached.settle_plain_turn); ``offline``: its plugin not running then."""
        ctx = self.run_ctx(job)
        job.bridge_run_id = run = str(uuid.uuid4())
        verified = self._verified(job.harness_id or "claude", text, run_id=run, mid="m-" + job.message_id)
        # Authorized as a finished run's is (core/saved_results.py): what the outbox sends again when it did not go out.
        ended = status != "failed"
        outcome = ExecutionOutcome("completed", "", identity_confirmed=True, cleanup_confirmed=True, protection_confirmed=True,
                                   resume_allowed=ended, reply_fingerprint=verified.fingerprint if ended else "")
        observe_verified_reply(ctx, job, job.harness_id or "claude", verified)
        turn = SimpleNamespace(status=status, status_message="", final_text=text, allow_resume=True, verified_delivery=verified,
                               verified_outcome=outcome, outcome=outcome, failure_detail="", failure_said="")
        if status != "failed":
            authorize_verified_reply(ctx, job, job.harness_id or "claude", verified, outcome)
        claude = self.claude
        channels = claude.runtime.channels
        if in_runner or offline:  # A task runner apart has no plugin; one not running is not registered.
            claude.runtime.channels = SimpleNamespace(get=lambda slug: None, list_channels=lambda: [])
        try:
            with mock.patch.object(type(claude.runtime), "in_runner", new_callable=mock.PropertyMock, return_value=in_runner):
                TurnDelivery(job, ctx, turn, prefix=job.harness_id or "claude", cards=claude.cards, runtime=claude.runtime,
                             artifacts=claude.artifacts, questions=claude.questions, steering=claude.steering,
                             record_job_state=claude.record_job_state,
                             send_text=lambda c, chat, body, key, **kw: claude.messenger.reply(c, chat, body, key,
                                                                                                voice=claude.voice, **kw)
                             ).deliver(None)
        finally:
            claude.runtime.channels = channels
        return ctx

    def untouched(self):
        self.assertEqual(self.adapter.sends, [])
        self.assertEqual((self.adapter.reacts, self.adapter.unreacts), (self.reacts, self.unreacts))

    def test_a_page_turn_has_the_owners_rules_and_leaves_that_chat_alone(self):
        job = self.said("再按月份汇总一下", "web-op-page-1", PAGE)
        self.assertEqual((job.web_reply, job.raw_message_id), (PAGE, ""), "it answers no message of that chat")
        self.assertEqual(find_job_record(self.state, job.message_id)["web_reply"], PAGE)
        rules = self.claude.runs.bridge_rules(self.run_ctx(job), job, fresh=True)
        self.assertNotIn("以用户本人的名义统一发回", rules)
        out = self.said("整理好发回去", "web-op-out-1", EXTERNAL)
        self.assertIn("以用户本人的名义统一发回", self.claude.runs.bridge_rules(self.run_ctx(out), out, fresh=True))
        ctx = self.finish(job, "done", "按月汇总：一月 3 项，二月 5 项。")
        self.untouched()
        record = find_job_record(self.state, job.message_id)
        self.assertTrue(record.get("delivery_ok"), record)
        self.assertTrue(saved_send.settle_plain_reaction(self.claude.runtime, ctx, record, status="done"))
        self.untouched()

    def test_an_external_turn_sends_its_finished_answer_alone(self):
        failed = self.said("发回去", "web-op-out-2", EXTERNAL)
        self.finish(failed, "failed", "内部错误：读不到表格")
        self.untouched()  # Its failure is the owner's alone.
        job = self.said("整理好发回去", "web-op-out-3", EXTERNAL)
        self.assertEqual((job.web_reply, job.raw_message_id, job.reply_channel), (EXTERNAL, "", "extchat"))
        self.finish(job, "done", "数据核对过了，共 12 项都正常。")
        self.assertEqual(len(self.adapter.sends), 1)
        target, _, outbound = self.adapter.sends[0]
        self.assertEqual((target.chat_id, outbound.kind), (self.chat, "answer"))
        self.assertIn("共 12 项都正常", outbound.text)
        self.assertEqual((self.adapter.reacts, self.adapter.unreacts), (self.reacts, self.unreacts), "the /agent message's own")

    def ask(self, reply):
        job = self.said("要不要写进共享文档", f"web-op-ask-{reply}", reply)
        ctx = self.run_ctx(job)
        cp = self.state / f"cp-{reply}.json"
        questions = [{"id": "q1", "header": "确认", "question": "写进共享文档吗？",
                      "options": [{"label": "写（推荐）", "description": "现在写"}, {"label": "先不写", "description": "留草稿"}]}]
        cp.write_text(json.dumps({"requires_user": True, "question": "写进共享文档吗？", "questions": questions}), encoding="utf-8")
        job.checkpoint_path = str(cp)
        self.claude.questions.defer_checkpoint_question(ctx, job, questions)
        self.finish(job, "waiting_user", "草稿：准备写入表格。")
        found = [json.loads(path.read_text(encoding="utf-8")) for path in (self.state / "questions").glob("*.json")]
        record = next(row for row in found if row.get("job_key") == job.message_id)
        with mock.patch.object(self.app.runtime, "enqueue_reply_job", side_effect=lambda queued, name: self.jobs.append(queued)):
            self.claude.questions.submit_answer(ctx, self.chat, record["token"], {"option_0": "0"}, "web-op-answer-" + reply)
        return record, self.jobs[-1]

    def test_a_page_turns_question_is_the_pages_and_its_answer_goes_on_there(self):
        record, after = self.ask(PAGE)
        self.assertEqual(record["web_reply"], PAGE)
        self.assertFalse(record.get("display_pending"))
        self.assertNotIn("delivery_chat_id", record, "no card in the owner's chat either: the page has it")
        # Shown on the page alone, it waits for the owner as a card's question does: 等你, never a queue held by no one.
        self.assertEqual((record.get("question_message_id"), record.get(WEB_ONLY)), (None, True))
        self.assertTrue(waiting.classify_question(record).asks_owner)
        self.assertTrue(board_read.asks(record))
        self.untouched()
        self.assertTrue(after.message_id.startswith("answer-"))
        self.assertEqual((after.web_reply, after.raw_message_id), (PAGE, ""))
        self.assertEqual(waiting.WEB_ONLY, WEB_ONLY)

    def test_an_external_turns_question_goes_to_the_owner_alone_and_its_answer_back_out(self):
        record, after = self.ask(EXTERNAL)
        self.assertEqual((record["web_reply"], record.get("delivery_chat_id")), (EXTERNAL, self.owner_chat))
        self.untouched()
        self.assertEqual((after.web_reply, after.raw_message_id), (EXTERNAL, ""))

    def test_a_long_draft_before_an_external_turns_question_goes_on_cards_of_its_own(self):
        job = self.said("整理好再问我", "web-op-ask-long", EXTERNAL)
        ctx = self.run_ctx(job)
        cp = self.state / "cp-long.json"
        questions = [{"id": "q1", "header": "确认", "question": "要发吗？",
                      "options": [{"label": "发（推荐）", "description": "现在发"}, {"label": "不发", "description": "取消"}]}]
        cp.write_text(json.dumps({"requires_user": True, "question": "要发吗？", "questions": questions}), encoding="utf-8")
        job.checkpoint_path = str(cp)
        draft = "这是一段很长的草稿，问题前面的输出放不进问题的副本。\n" * 600
        job.polished_final_text = draft  # What the owner's copy reads first (question_display.py _private_draft_text).
        self.claude.questions.defer_checkpoint_question(ctx, job, questions)
        messenger = self.claude.messenger
        # The digest of a long reply would ask the assist model (app/turns/reply_polish.py): kept as it is, as when it fails.
        kept = reply_polish.PolishOutcome(False, draft, "skipped:assist")
        with mock.patch.object(messenger, "publish_card", wraps=messenger.publish_card) as publish, \
                mock.patch.object(reply_polish, "maybe_polish_delivery", return_value=kept):
            self.finish(job, "waiting_user", draft)
        record = find_job_record(self.state, job.message_id)
        self.assertTrue(record.get("question_delivery_ok"), record.get("status_message"))
        pages = [call for call in publish.call_args_list if str(call.args[2]).startswith("ext-question-out-")]
        self.assertGreater(len(pages), 1, "the draft on cards of its own, in the owner's private chat")
        self.assertEqual({call.args[1] for call in pages}, {self.owner_chat})
        self.assertTrue(all(isinstance(call.args[3], dict) and call.args[3] for call in pages), "each page's card")
        found = [json.loads(path.read_text(encoding="utf-8")) for path in (self.state / "questions").glob("*.json")]
        asked = next(row for row in found if row.get("job_key") == job.message_id)
        self.assertEqual((asked.get("delivery_chat_id"), bool(asked.get("question_message_id"))), (self.owner_chat, True))
        self.untouched()

    def test_an_external_answer_a_task_runner_apart_left_quotes_no_message_of_that_chat(self):
        apart = self.said("整理好发回去", "web-op-out-5", EXTERNAL)
        ctx = self.finish(apart, "done", "任务进程里做完的答复。", in_runner=True)
        self.assertEqual(self.adapter.sends, [], "the runner apart has no plugin: the Bridge sends it after the run")
        detached.settle_plain_turn(self.app, self.claude, apart, ctx)
        self.assertEqual(len(self.adapter.sends), 1)
        self.assertEqual((self.adapter.sends[0][0].reply_to_message_id, self.adapter.sends[0][2].text.split("\n")[0]),
                         ("", "任务进程里做完的答复。"), "a new message: not under the /agent one")
        self.assertEqual((self.adapter.reacts, self.adapter.unreacts), (self.reacts, self.unreacts))

    def test_an_external_answer_the_outbox_sends_again_quotes_no_message_of_that_chat(self):
        later = self.said("整理好再发回去", "web-op-out-6", EXTERNAL)
        ctx = self.finish(later, "done", "插件回来以后才发出的答复。", offline=True)
        self.claude.runtime.unregister_reply_job(later)
        self.assertFalse(find_job_record(self.state, later.message_id).get("delivery_ok"))
        upsert_job_record(self.state, later.message_id, outbox_next_at=0)
        outbox.tick(self.app, ctx, now=time.time() + 10)
        self.assertTrue(find_job_record(self.state, later.message_id).get("delivery_ok"))
        self.assertEqual(len(self.adapter.sends), 1)
        self.assertEqual(self.adapter.sends[0][0].reply_to_message_id, "", "its plugin back: a new message all the same")
        self.assertEqual((self.adapter.reacts, self.adapter.unreacts), (self.reacts, self.unreacts))

    def test_no_revisit_wakes_such_a_topic_and_one_left_from_before_keeps_its_reply_on_the_page(self):
        with mock.patch.dict(os.environ, {"COVEY_REVISIT": "1"}):  # On by default in a deployment (tests clear it).
            self.assertTrue(revisits.records.enabled())
            self.assertFalse(topic_wake.ordinary(self.state, self.topic, self.chat))
            self.assertFalse(revisits.may_revisit(self.state, self.topic, self.chat))
            job = self.said("盯一下内部任务", "web-op-rev-1", PAGE)
            self.assertEqual(self.claude.runs._revisit_note(self.run_ctx(job), job, system=False), "", "no revisit rule told")
            cp = self.state / "cp-revisit.json"
            cp.write_text(json.dumps({"revisit": {"minutes": 5, "look": "看内部进度"}}, ensure_ascii=False), encoding="utf-8")
            job.checkpoint_path = str(cp)
            upsert_job_record(self.state, job.message_id, checkpoint_path=str(cp))
            self.finish(job, "done", "已约 5 分钟后回来看。")
            revisits.after_runner(self.claude.runtime.log, self.state, job)
            self.assertEqual(revisits.records.read(self.state, self.topic), {}, "its checkpoint's revisit is not set")
            left = revisits.records.armed(self.topic, self.chat, {"minutes": 5, "look": "看内部进度"}, by=job.message_id,
                                          round_=1, now=time.time() - 600)
            revisits.records.change(self.state, self.topic, lambda data: left)
            woken = []
            with mock.patch.object(self.app.runtime, "enqueue_reply_job", side_effect=lambda queued, name: woken.append(queued)):
                revisits.Revisits(self.app.runtime, self.app.topics).fire(self.state, left, time.time())
            self.assertEqual((woken[0].web_reply, woken[0].raw_message_id), (PAGE, ""))
            self.finish(woken[0], "done", "【仅内部】回看完成：发现内部告警 3 条。")
        self.untouched()

    def test_an_ask_about_a_page_turns_draft_goes_on_on_the_page(self):
        with mock.patch.object(self.app.runtime, "enqueue_reply_job", side_effect=lambda queued, name: self.jobs.append(queued)):
            job = self.claude.questions.queue_ask(self.where, self.chat, "先核对日期", "先问一句：先核对日期",
                                                  ask_id("d" * 32, "ev-ask"), web_reply=PAGE)
        self.assertEqual((job.web_reply, job.raw_message_id), (PAGE, ""))

    def own_chat(self):
        """The topic's chat made the owner's own (``audience`` self, not isolated): its turns' words are said in it."""
        path = self.state / "topics" / self.topic / "topic.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["external_session"] = {**data["external_session"], "audience": "self", "isolated": False}
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def test_a_question_said_in_the_owners_own_chat_waits_for_the_owner_there_and_on_the_page(self):
        from covey.app.web import web_pairing

        self.own_chat()
        job = self.said("确认发回自己私聊", "web-op-self-q", EXTERNAL)
        ctx = self.run_ctx(job)
        questions = [{"id": "q1", "header": "确认", "question": "要继续吗？",
                      "options": [{"label": "继续（推荐）", "description": "是"}, {"label": "停", "description": "否"}]}]
        cp = self.state / "cp-self-q.json"
        cp.write_text(json.dumps({"requires_user": True, "question": "要继续吗？", "questions": questions}), encoding="utf-8")
        job.checkpoint_path = str(cp)
        self.claude.questions.defer_checkpoint_question(ctx, job, questions)
        self.finish(job, "waiting_user", "请确认是否继续。")
        self.assertIn("要继续吗", " ".join(outbound.text for _, _, outbound in self.adapter.sends), "said in that chat")
        record = next(row for row in (json.loads(path.read_text(encoding="utf-8"))
                                      for path in (self.state / "questions").glob("*.json"))
                      if row.get("job_key") == job.message_id)
        self.assertEqual((record.get("question_message_id"), record.get(PLAIN_SHOWN), record.get(WEB_ONLY)),
                         (None, True, None), "no Feishu card, and not the page's alone")
        self.assertTrue(board_read.question_state(self.state, record).asks_owner)
        jobs = [find_job_record(self.state, job.message_id)]
        self.assertEqual(web_collect.Collector.tone(jobs, jobs[0], [record], False, None, False), "waiting")
        self.assertIsNotNone(web_pairing.question(record, self.topic, 1, "", 2048, jobs, [record]))
        from covey.app.clicks.interaction import asked_elsewhere

        self.assertEqual(waiting.PLAIN_SHOWN, PLAIN_SHOWN)
        self.assertFalse(asked_elsewhere(record, channel_ids.make_message_id("extchat", ACCOUNT, "om_t1"), self.chat),
                         "the words of that chat answer it")

    def test_a_refused_ask_or_revisit_of_a_page_turn_says_nothing_in_that_chat(self):
        left = revisits.records.armed(self.topic, self.chat, {"minutes": 5, "look": "看内部进度"}, by="web-op-rev-2",
                                      round_=1, now=time.time() - 600)
        for own in (False, True):
            if own:
                self.own_chat()
            told = []
            with mock.patch.object(self.claude.submission.models, "prepare_submission_context",
                                   side_effect=ValueError("模型不可用")), \
                    mock.patch.object(self.claude.messenger, "reply", side_effect=lambda *a, **kw: told.append(a)), \
                    mock.patch.object(self.app.runtime, "enqueue_reply_job", side_effect=lambda queued, name: self.jobs.append(queued)):
                self.assertIsNone(self.claude.questions.queue_ask(self.where, self.chat, "先核对日期", "先问一句：先核对日期",
                                                                  ask_id("d" * 32, f"ev-ask-{own}"), web_reply=PAGE))
                self.assertFalse(revisits.Revisits(self.app.runtime, self.app.topics).enqueue(
                    self.state, {**left, "message": f"rev-{own}"}), "refused")
            self.assertEqual(told, [], "nothing said in Feishu")
            self.untouched()

    def test_the_owners_words_in_that_chat_never_answer_a_question_on_their_private_card(self):
        token = "9988776655443322"
        write_job(self.state, "web-op-ext-q", topic_id=self.topic, chat_id=self.chat, job_id=2, status="waiting_user",
                  execution_status="waiting_user", delivery_ok=True, model="opus", message_id="web-op-ext-q",
                  web_reply=EXTERNAL)
        # As an isolated chat's question is left (app/questions/question_display.py publish_private_external): its card in the
        # owner's private chat alone.
        write_json(self.state / "questions" / f"{token}.json", {
            "token": token, "job_id": 2, "job_key": "web-op-ext-q", "topic_id": self.topic, "chat_id": self.chat,
            "delivery_chat_id": self.owner_chat, "question_message_id": "om_private_q", "request_id": "checkpoint-web-op-ext-q",
            "status": "pending", "display_pending": False, "body_delivery_required": True, "body_delivery_confirmed": True,
            "blocking": True, "web_reply": EXTERNAL, "created_at": time.time(),
            "questions": [{"id": "q1", "header": "确认", "question": "要对外发吗？",
                           "options": [{"label": "发（推荐）", "description": "发出"}, {"label": "不发", "description": "取消"}]}]})
        theirs = channel_ids.make_message_id("extchat", ACCOUNT, "om_owner_t")
        with mock.patch.object(self.claude.questions, "submit_answer") as submit:
            handled = self.claude.interaction.interactive_command(self.where, "回头再说", self.chat, theirs)
        self.assertFalse(handled, "a turn of its own")
        submit.assert_not_called()

    def test_a_retry_keeps_where_its_reply_goes_and_a_redelivery_never_sends_a_page_reply(self):
        job = self.said("再按月份汇总一下", "web-op-page-2", PAGE)
        record = find_job_record(self.state, job.message_id)
        with mock.patch.object(self.app.runtime, "enqueue_reply_job", side_effect=lambda queued, name: self.jobs.append(queued)):
            self.claude.controls.requeue(self.where, self.chat, "retry-1", {**record, "status": "failed"})
        self.assertEqual((self.jobs[-1].web_reply, self.jobs[-1].raw_message_id), (PAGE, ""))
        self.finish(job, "done", "按月汇总：一月 3 项。")
        from covey.core.jobs import upsert_job_record

        upsert_job_record(self.state, job.message_id, delivery_ok=False, status="failed", execution_status="done")
        said = self.claude.controls.redeliver_failed_delivery(self.where, self.chat, job.message_id,
                                                               find_job_record(self.state, job.message_id))
        self.assertIn("重新投递", said)
        self.untouched()
        self.assertTrue(find_job_record(self.state, job.message_id)["delivery_ok"])


class OutsideDraftTest(OwnerSendCase):
    """A 代发草稿 of a page's turn whose reply stays on the page: the page's alone, no card sent to that chat's id in Feishu."""

    def test_it_is_kept_for_the_page_and_its_ask_goes_on_where_that_turn_went(self):
        self.finished([{"id": "zs", "to": {"email": "zhangsan@example.com"}, "text": "AK 开好了", "why": "交付"}],
                      chat_id=SPACE, web_reply=PAGE)
        self.app.messenger.send_message.reset_mock()
        api_calls, sends = self.lark.api.call_count, self.lark.send.call_count
        with mock.patch("covey.app.proxy.proxy_commands.user_cli", lark([ZHANG])):
            self.owner.collect(SimpleNamespace(message_id=KEY, job_id=9, topic_id=TOPIC, chat_id=SPACE), self.ctx)
        record = drafts.read(self.state, drafts.record_id(KEY, "zs"))
        self.assertEqual((record["status"], record["web_reply"], record["view"]), ("drafted", PAGE, {"state": "drafted"}))
        self.assertNotIn("card_id", record)
        self.assertEqual((self.lark.api.call_count, self.lark.send.call_count), (api_calls, sends), "no card made or sent")
        self.app.messenger.send_message.assert_not_called()
        queue_ask = mock.Mock(return_value=SimpleNamespace(job_id=77))
        self.proxy.topics = SimpleNamespace(target=mock.Mock(return_value=(SimpleNamespace(questions=SimpleNamespace(
            queue_ask=queue_ask)), self.jctx, None)))
        self.owner.ask(self.jctx, record, "先核对下日期", "ou_me", "ev-1")
        self.assertEqual(queue_ask.call_args.kwargs["web_reply"], PAGE)
        self.owner.tell(self.jctx, record, "这条草稿还在", "k-1")
        self.owner.say(self.jctx, {**record, "status": "sent", "sent_at_text": "10:00"})
        self.app.messenger.send_message.assert_not_called()
        # The page acts on it in that chat (app/web/web_ops.py owner_send_act): no card to repaint, nothing sent.
        self.assertEqual(self.owner.web_act(self.jctx, record["id"], "drop", {}, owner=True, operator_id="ou_me", chat_id=SPACE),
                         (True, "已作废这条代发草稿，不会发出"))
        self.assertEqual(drafts.read(self.state, record["id"])["status"], "declined")
        self.assertEqual((self.lark.api.call_count, self.lark.send.call_count), (api_calls, sends))
        self.app.messenger.send_message.assert_not_called()


class OutsideTopicWebTest(WebCase):
    """The page's operations on such a topic: what each does in that topic's own chat."""

    def setUp(self):
        super().setUp()
        _outside_topic(self.state, chat_type="group", title="项目群")
        write_job(self.state, "k-agent", topic_id=AGENT_TOPIC, chat_id=SPACE, job_id=1, status="done", model="opus",
                  message_id=channel_ids.make_message_id("chat-im", ACCOUNT, "om_agent_1"))
        web_sync.fetch(self.state, AGENT_TOPIC, time.time())
        self.adapter = _FakeChannelAdapter("chat-im")
        self.runtime.channels = SimpleNamespace(get=lambda slug: self.adapter if slug == "chat-im" else None,
                                                list_channels=lambda: [self.adapter])
        self.runtime.access.feishu_deliverable = lambda chat: channel_ids.parse_channel(chat) in ("", channel_ids.FEISHU)
        self.runtime.access.is_owner = lambda uid: True
        self.web.contract = web_sync.CONTRACT_VERSION
        self.queued = []
        self.app.submission.enqueue_chat_job = self.enqueue
        self.app.submission.event_context = lambda base, event: Ctx(
            message_topic(self.state, event["chat_id"], event["message_id"]), self.state,
            self.state / "topics" / AGENT_TOPIC / "history.jsonl")
        targets = self.env.topics.target

        def target(state, topic, chat):
            if (topic, chat) == (AGENT_TOPIC, SPACE):
                return self.app, Ctx(topic, state, state / "topics" / topic / "history.jsonl"), {}
            return targets(state, topic, chat)
        self.env.topics.target = target

    def enqueue(self, ctx, content, chat, message, **fields):
        self.queued.append((ctx.topic_id, chat, content, fields))
        return SimpleNamespace(job_id=9)

    def run_op(self, kind, seq, topic=AGENT_TOPIC, **payload):
        self.web.op(kind, seq, f"op-{seq}", topic, **payload)
        self.assertEqual(self.sync.inbox_once(), 1)
        return self.web.acks[-1]

    def item(self):
        self.sync.touch_once(T0 + 10)
        return [row for row in self.web.items("topic") if row["key"] == AGENT_TOPIC][-1]["data"]

    def test_its_item_says_the_chat_and_whether_a_reply_can_go_back(self):
        self.sync.push_once(T0)
        item = self.item()
        self.assertEqual(item["ops"], list(web_sync.OUTSIDE_TOPIC_OPS))
        self.assertEqual(item["outside"], {"title": "项目群", "chat_type": "group", "can_reply_external": True})
        for kind in ("say", "answer", "switch", "recover", "queue_edit", "topic_pin", "topic_rename",
                     "note_op", "share_doc", "revisit_cancel", "bg_stop"):
            self.assertIn(kind, web_sync.OUTSIDE_TOPIC_OPS)
        self.assertNotIn("topic_move", web_sync.OUTSIDE_TOPIC_OPS)
        self.assertNotIn("topic_autonomy", web_sync.OUTSIDE_TOPIC_OPS)  # Refused on a 直答话题 (its 托管 test below).
        self.adapter.status = lambda: SimpleNamespace(ready=False)
        self.web.op("seen", 950, "op-950", AGENT_TOPIC)
        self.sync.inbox_once()
        self.assertFalse(self.item()["outside"]["can_reply_external"], "the plugin went away: its item is built again")
        looker = SimpleNamespace(env=self.env, log=None)
        self.assertIsNone(web_collect.Collector.reply_ready(looker, "oc_owner"), "no plugin's chat")
        self.runtime.channels = SimpleNamespace(get=lambda slug: None, list_channels=lambda: [])
        self.assertFalse(web_collect.Collector.reply_ready(looker, SPACE), "its plugin not running")

    def test_words_on_the_page_stay_there_unless_asked_to_go_back(self):
        self.assertEqual(self.run_op("say", 901, text="接着整理")["state"], "done")
        self.assertEqual(self.queued[-1][:3], (AGENT_TOPIC, SPACE, "接着整理"))
        self.assertEqual(self.queued[-1][3]["web_reply"], PAGE)
        self.assertEqual(self.run_op("say", 902, text="整理好发回去", reply_external=True)["state"], "done")
        self.assertEqual(self.queued[-1][3]["web_reply"], EXTERNAL)
        self.assertEqual(self.run_op("say", 903, text="接着", reply_external=False)["state"], "done")
        self.assertEqual(self.queued[-1][3]["web_reply"], PAGE)
        bad = self.run_op("say", 904, text="接着", reply_external="yes")
        self.assertEqual((bad["state"], bad["message"]), ("failed", "reply_external 要是布尔"))
        self.assertEqual(len(self.queued), 3)

    def test_words_whose_reply_goes_elsewhere_than_the_running_turns_are_a_turn_of_their_own(self):
        steered = []
        self.app.steering.deliver_steer = lambda ctx, job, text, message, **fields: steered.append((job.job_id, fields))
        self.jobs[AGENT_TOPIC] = [SimpleNamespace(job_id=4, message_id="om_x", web_reply="", cancelled_before_start=False)]
        apart = self.run_op("say", 905, text="这条只给我看")
        self.assertEqual(apart["state"], "done")
        self.assertIn("排在它后面单独执行", apart["message"])
        self.assertEqual((steered, self.queued[-1][3]["web_reply"]), ([], PAGE))
        self.assertEqual(self.run_op("say", 906, text="一起发回去", reply_external=True)["state"], "done")
        self.assertEqual(steered[-1][0], 4, "the chat's own turn sends its answer there: merged in")
        self.assertEqual(steered[-1][1]["requeue"]["web_reply"], EXTERNAL, "queued apart if refused, it still goes back")
        self.jobs[AGENT_TOPIC] = [SimpleNamespace(job_id=6, message_id="web-x", web_reply=PAGE, cancelled_before_start=False)]
        self.assertEqual(self.run_op("say", 907, text="再补一句")["state"], "done")
        self.assertEqual(steered[-1][0], 6)
        self.assertEqual(self.run_op("say", 908, text="这条发回去", reply_external=True)["state"], "done")
        self.assertEqual((len(steered), self.queued[-1][3]["web_reply"]), (2, EXTERNAL))

    def test_no_one_else_is_pulled_in_and_the_butler_is_still_the_owners(self):
        refused = self.run_op("say", 910, text="一起看看", to=["butler", "topic:" + AGENT_TOPIC])
        self.assertEqual(refused["state"], "failed")
        self.assertEqual(self.queued, [])
        row = {"topic_key": AGENT_TOPIC, "payload": {"target_room": "butler", "text": "问问管家"}}
        self.assertEqual(self.sync.ops.chat_for(self.state, CHAT, "say", row), CHAT)
        self.assertEqual(self.sync.ops.chat_for(self.state, CHAT, "say", {"topic_key": AGENT_TOPIC, "payload": {}}), SPACE)
        self.assertEqual(self.sync.ops.chat_for(self.state, CHAT, "topic_move", {"topic_key": AGENT_TOPIC, "payload": {}}), CHAT)

    def test_the_one_picked_cannot_move_the_words_to_another_topic_of_that_chat(self):
        other = "2" * 32
        write_topic(self.state, topic_id=other, chat_id=SPACE, harness_id="claude", topic_number=2049, proxy=True)
        refused = self.run_op("say", 912, text="发给那个", room=True, to=[other], reply_external=True)
        self.assertEqual(refused["state"], "failed")
        self.assertIn("不能转给别的话题", refused["message"])
        self.assertEqual(self.queued, [], "chat_for checked this topic alone: nothing goes to one not fetched")
        self.assertEqual(self.run_op("say", 913, text="就说给它", room=True, to=[AGENT_TOPIC])["state"], "done")
        self.assertEqual(self.queued[-1][:2], (AGENT_TOPIC, SPACE))

    def test_a_question_shown_on_the_page_alone_waits_for_the_owner_and_their_words_answer_it(self):
        token = "1122334455667788"
        write_job(self.state, "web-op-ask", topic_id=AGENT_TOPIC, chat_id=SPACE, job_id=2, status="waiting_user",
                  execution_status="waiting_user", delivery_ok=True, model="opus", message_id="web-op-ask", web_reply=PAGE)
        # As a page's turn leaves its question (app/questions/question_display.py shown_on_page): no card's message id.
        write_json(self.state / "questions" / f"{token}.json", {
            "token": token, "job_id": 2, "job_key": "web-op-ask", "topic_id": AGENT_TOPIC, "chat_id": SPACE,
            "request_id": "checkpoint-web-op-ask", "status": "pending", "display_pending": False,
            "body_delivery_required": True, "body_delivery_confirmed": True, "blocking": True, "web_reply": PAGE,
            WEB_ONLY: True, "created_at": time.time(),
            "questions": [{"id": "q1", "header": "确认", "question": "继续吗？",
                           "options": [{"label": "继续（推荐）", "description": "是"}, {"label": "停", "description": "否"}]}]})
        self.sync.push_once(T0)
        self.assertEqual([item["data"]["state"] for item in self.web.items("question") if item["key"] == token], ["open"])
        self.assertEqual(self.item()["tone"], "waiting")
        asks = next(item["data"] for item in self.web.items("settings") if item["key"] == web_sync.ASKS_KEY)
        self.assertEqual(asks["waiting"], 1, "要你处理 counts it as the owner's chat's")
        said = self.run_op("say", 940, text="继续")
        self.assertEqual((said["state"], said["message"]), ("done", "已作为这道题的回答交给任务"))
        self.assertEqual(self.queued, [], "an answer, not a turn queued behind the question it waits for")
        said = [{"text": "继续", "by": "ou_owner", "mid": "web-op-940"}]
        self.assertEqual(self.app.answers[-1][:3], (AGENT_TOPIC, token, {"answer_0": "继续", SPOKEN: said}))
        self.assertEqual(self.run_op("answer", 941, token=token, answers={"q1": "停"})["state"], "done")
        # Words of that chat (a ``T<号>`` its plugin routes to the topic) neither answer it nor are refused for it.
        from covey.app.clicks.interaction import asked_elsewhere

        record = json.loads((self.state / "questions" / f"{token}.json").read_text(encoding="utf-8"))
        theirs = channel_ids.make_message_id("chat-im", ACCOUNT, "om_t2048")
        self.assertTrue(asked_elsewhere(record, theirs, SPACE))
        self.assertFalse(asked_elsewhere(record, "web-op-942", SPACE))
        said_there = {**record, "web_reply": EXTERNAL, WEB_ONLY: False}
        self.assertFalse(asked_elsewhere(said_there, theirs, SPACE), "said in that chat: its words answer it")
        self.assertTrue(asked_elsewhere({**said_there, WEB_ONLY: True}, theirs, SPACE))
        self.assertTrue(asked_elsewhere({**said_there, "delivery_chat_id": "oc_owner_dm"}, theirs, SPACE))
        self.assertFalse(asked_elsewhere({**said_there, "delivery_chat_id": SPACE}, theirs, SPACE))

    def test_its_page_draft_and_网页签_work_in_its_own_chat(self):
        acted, browsed = [], []
        self.env.owner_send = SimpleNamespace(web_act=lambda ctx, draft, action, payload, **kw: acted.append(
            (ctx.topic_id, draft, action, kw["chat_id"])) or (True, "已作废这条代发草稿，不会发出"))
        self.sync.ops.browser = SimpleNamespace(op=lambda topic, payload: browsed.append((topic, payload)) or "已接管")
        draft = "d" * 32
        done = self.run_op("owner_send_act", 950, draft_id=draft, action="drop")
        self.assertEqual((done["state"], acted), ("done", [(AGENT_TOPIC, draft, "drop", SPACE)]))
        self.assertEqual(self.run_op("browser_op", 951, action="takeover")["state"], "done")
        self.assertEqual(browsed, [(AGENT_TOPIC, {"action": "takeover"})])

    def test_its_chat_is_not_looked_at_twice_as_the_owners_own_or_a_shown_group(self):
        looker = self.sync.collector
        looker.look_inputs(self.state, CHAT)
        self.assertEqual(looker.outside_chats(CHAT), {SPACE: {AGENT_TOPIC}})
        self.assertEqual(looker.outside_chats(SPACE), {}, "the owner's own chat: its questions are counted as its")
        with mock.patch.object(looker.shared, "scope", {SPACE: {}}):
            self.assertEqual(looker.outside_chats(CHAT), {}, "a group the page shows: counted as the group's")

    def test_a_look_reads_every_chats_pins_once(self):
        topic_pins.set_pin(self.state, SPACE, AGENT_TOPIC, True)
        looker = self.sync.collector
        with mock.patch.object(topic_pins, "by_chat", wraps=topic_pins.by_chat) as by_chat, \
                mock.patch.object(topic_pins, "read", wraps=topic_pins.read) as read:
            looker.look_inputs(self.state, CHAT)
        self.assertEqual((by_chat.call_count, read.call_count), (1, 0))
        self.assertIn(AGENT_TOPIC, looker.pinned)

    def test_it_is_pinned_and_renamed_in_its_own_chat_and_stays_while_pinned(self):
        self.sync.push_once(T0)
        self.assertEqual(self.run_op("topic_pin", 920, pinned=True)["state"], "done")
        self.assertIn(AGENT_TOPIC, topic_pins.read(self.state, SPACE))
        write_json(web_sync.fetched_path(self.state), {})  # Its fetch long gone: the pin keeps it.
        self.assertIn(AGENT_TOPIC, web_sync.on_page(self.state, time.time()))
        self.assertIn("pinned_at", self.item())
        self.assertEqual(self.run_op("topic_rename", 921, title="张三的数据")["state"], "done")
        self.assertEqual(topic_title(self.state, AGENT_TOPIC), "张三的数据")
        pinned_at = topic_pins.read(self.state, SPACE)[AGENT_TOPIC]
        self.assertEqual(self.run_op("topic_pin", 922, pinned=False)["state"], "done")
        self.assertNotIn(AGENT_TOPIC, topic_pins.read(self.state, SPACE))
        # Unpinned it stays on the page as fetched now, so its 撤销 still runs in its chat and pins it back where it was.
        self.assertIn(AGENT_TOPIC, web_sync.fetched(self.state, time.time()))
        self.assertEqual(self.sync.ops.chat_for(self.state, CHAT, "topic_pin", {"topic_key": AGENT_TOPIC, "payload": {}}), SPACE)
        self.assertEqual(self.run_op("topic_pin", 923, pinned=True, at=pinned_at)["state"], "done")
        self.assertEqual(topic_pins.read(self.state, SPACE)[AGENT_TOPIC], pinned_at)
        topic_pins.set_pin(self.state, CHAT, "f" * 32, True)
        self.assertNotIn("f" * 32, web_sync.on_page(self.state, time.time()), "the owner's own pins are read as ever")

    def test_its_托管_is_refused_as_any_直答话题s_and_its_长命令_can_be_stopped(self):
        # Not one of its ops (core/web_sync.py OUTSIDE_TOPIC_OPS): taken as the owner's chat's, where it is no topic.
        refused = self.run_op("topic_autonomy", 930, mode="manual")
        self.assertEqual(refused["state"], "failed")
        self.assertEqual(refused["message"], "这个话题不认识，或不在你的私聊里")
        self.assertTrue(autonomy_scope.excluded(AGENT_TOPIC, load_topic(self.state, AGENT_TOPIC)))
        from covey.app.panels import bg_commands
        from covey.core import bg

        bg_id = "bg-" + "a" * 12
        self.assertTrue(bg.valid_id(bg_id))
        with mock.patch.object(bg_commands, "stop_command", return_value=SimpleNamespace(ok=True, message="已停掉")) as stop:
            done = self.run_op("bg_stop", 931, bg_id=bg_id)
        self.assertEqual(done["state"], "done", done)
        self.assertEqual(stop.call_args[0][1:3], (AGENT_TOPIC, bg_id))

    def test_the_quick_look_follows_its_running_turn_and_its_question_is_the_pages(self):
        self.sync.push_once(T0)
        write_job(self.state, "k-agent-2", topic_id=AGENT_TOPIC, chat_id=SPACE, job_id=2, status="running", model="opus",
                  message_id="web-op-run", web_reply=PAGE)
        append_history(self.state / "topics" / AGENT_TOPIC / "history.jsonl", "user", "接着整理", {"message_id": "web-op-run"})
        before = len(self.web.items("topic"))
        self.sync.push_hot(T0 + 20)
        self.assertGreater(len([row for row in self.web.items("topic")[before:] if row["key"] == AGENT_TOPIC]), 0)
        token = "abcdef0123456789"
        write_json(self.state / "questions" / (token + ".json"),
                   {"token": token, "topic_id": AGENT_TOPIC, "chat_id": SPACE, "status": "pending", "web_reply": PAGE,
                    "questions": [{"question": "写吗？"}]})
        self.assertEqual(self.sync.asked_topics({token}, CHAT), {AGENT_TOPIC})
        write_json(web_sync.fetched_path(self.state), {})
        self.assertEqual(self.sync.asked_topics({token}, CHAT), set(), "one the page no longer keeps")


if __name__ == "__main__":
    unittest.main()
