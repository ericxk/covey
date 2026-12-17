"""Data contract v106: a 直答话题 a channel plugin opened in someone else's chat is gone on with from the web page. The page's words
keep their reply on the page by default (``web_reply`` page: the owner's own rules, nothing sent to that chat, none of its reactions
touched) and, asked to (``reply_external``), send only the finished answer back to that chat as a new message, its failure, stop or
question to the owner alone. Every turn after one (a supplement queued apart, a retry, an answer's continuation, 拆小再试) keeps where
its reply goes, 看原因 stays on the page, and a redelivery never sends a page's reply out. The page pins, renames and follows such a
topic live as one of the owner's; it never pulls others in to collaborate on it."""
from __future__ import annotations

import dataclasses
import json
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import make_job
from support.records import write_job, write_topic

from covey.app import runner_ipc
from covey.app.channels.plain_presenter import is_external_channel, is_isolated_external, resolve_plain_channel
from covey.app.submission import Submission
from covey.app.turns import runner_spawn, saved_send
from covey.app.turns.turn_delivery import TurnDelivery
from covey.app.web import web_collect
from covey.core import agent_command, autonomy_scope, channel_ids, failure, topic_pins, web_sync
from covey.core.history_storage import append_history
from covey.core.jobs import find_job_record
from covey.core.result import ExecutionOutcome
from covey.core.saved_results import authorize_verified_reply, observe_verified_reply
from covey.core.state import write_json
from covey.core.topics import message_topic, topic_title
from covey.feishu.transport import last_failure, set_failure

from test_external_agent_isolation import _FakeChannelAdapter, _IsolationBase
from test_web_sync import CHAT, T0, Ctx, WebCase

ACCOUNT = "acct1"
SPACE = channel_ids.make_chat_id("chat-im", ACCOUNT, "c_colleague")
AGENT_TOPIC = "e" * 32
PAGE, EXTERNAL = agent_command.PAGE, agent_command.EXTERNAL


def _outside_topic(state, chat_type="p2p", title="张三"):
    write_topic(state, topic_id=AGENT_TOPIC, chat_id=SPACE, harness_id="claude", topic_number=2048, answer_only=True,
                external_session={"channel": "chat-im", "account_id": ACCOUNT, "chat_id": SPACE, "raw_peer_id": "c_colleague",
                                  "chat_type": chat_type, "audience": "external", "chat_title": title, "isolated": True,
                                  "source_raw_message_id": "om_agent_1"})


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

    def test_an_external_turn_is_isolated_and_quotes_no_message_of_the_page(self):
        out = self.job(EXTERNAL)
        self.assertEqual(is_external_channel(out, self.ctx), "chat-im")
        self.assertTrue(is_isolated_external(self.runtime, out, self.ctx))
        route = resolve_plain_channel(self.runtime, out, self.ctx)
        self.assertEqual((route[1].chat_id, route[1].reply_to_message_id), (SPACE, ""), "web-op-1 is no message of that chat")
        quoted = resolve_plain_channel(self.runtime, self.job(EXTERNAL, reply_to="om_agent_1"), self.ctx)
        self.assertEqual(quoted[1].reply_to_message_id, "om_agent_1", "a message of that chat is quoted as before")
        self.assertTrue(saved_send.settle_plain_reaction(self.runtime, self.ctx, out, status="done"))
        self.assertEqual((self.adapter.reacts, self.adapter.unreacts), ([], []), "the /agent message's reactions are not its")
        self.assertTrue(is_isolated_external(self.runtime, self.job(""), self.ctx), "the chat's own turn: as the session says")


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

    def finish(self, job, status, text):
        ctx = self.run_ctx(job)
        job.bridge_run_id = run = str(uuid.uuid4())
        outcome = ExecutionOutcome("completed", "", cleanup_confirmed=True, protection_confirmed=True)
        verified = self._verified(job.harness_id or "claude", text, run_id=run, mid="m-" + job.message_id)
        observe_verified_reply(ctx, job, job.harness_id or "claude", verified)
        turn = SimpleNamespace(status=status, status_message="", final_text=text, allow_resume=True, verified_delivery=verified,
                               verified_outcome=outcome, outcome=outcome, failure_detail="", failure_said="")
        if status != "failed":
            authorize_verified_reply(ctx, job, job.harness_id or "claude", verified, outcome)
        claude = self.claude
        TurnDelivery(job, ctx, turn, prefix=job.harness_id or "claude", cards=claude.cards, runtime=claude.runtime,
                     artifacts=claude.artifacts, questions=claude.questions, steering=claude.steering,
                     record_job_state=claude.record_job_state,
                     send_text=lambda c, chat, body, key, **kw: claude.messenger.reply(c, chat, body, key, voice=claude.voice, **kw)
                     ).deliver(None)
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
        self.untouched()
        self.assertTrue(after.message_id.startswith("answer-"))
        self.assertEqual((after.web_reply, after.raw_message_id), (PAGE, ""))

    def test_an_external_turns_question_goes_to_the_owner_alone_and_its_answer_back_out(self):
        record, after = self.ask(EXTERNAL)
        self.assertEqual((record["web_reply"], record.get("delivery_chat_id")), (EXTERNAL, self.owner_chat))
        self.untouched()
        self.assertEqual((after.web_reply, after.raw_message_id), (EXTERNAL, ""))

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
        for kind in ("say", "answer", "switch", "recover", "queue_edit", "topic_pin", "topic_rename", "topic_autonomy",
                     "note_op", "share_doc", "revisit_cancel", "bg_stop"):
            self.assertIn(kind, web_sync.OUTSIDE_TOPIC_OPS)
        self.assertNotIn("topic_move", web_sync.OUTSIDE_TOPIC_OPS)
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

    def test_it_is_pinned_and_renamed_in_its_own_chat_and_stays_while_pinned(self):
        self.sync.push_once(T0)
        self.assertEqual(self.run_op("topic_pin", 920, pinned=True)["state"], "done")
        self.assertIn(AGENT_TOPIC, topic_pins.read(self.state, SPACE))
        write_json(web_sync.fetched_path(self.state), {})  # Its fetch long gone: the pin keeps it.
        self.assertIn(AGENT_TOPIC, web_sync.on_page(self.state, time.time()))
        self.assertIn("pinned_at", self.item())
        self.assertEqual(self.run_op("topic_rename", 921, title="张三的数据")["state"], "done")
        self.assertEqual(topic_title(self.state, AGENT_TOPIC), "张三的数据")
        self.assertEqual(self.run_op("topic_pin", 922, pinned=False)["state"], "done")
        self.assertNotIn(AGENT_TOPIC, web_sync.on_page(self.state, time.time()))
        topic_pins.set_pin(self.state, CHAT, "f" * 32, True)
        self.assertNotIn("f" * 32, web_sync.on_page(self.state, time.time()), "the owner's own pins are read as ever")

    def test_its_托管_is_refused_as_any_直答话题s_and_its_长命令_can_be_stopped(self):
        refused = self.run_op("topic_autonomy", 930, mode="manual")
        self.assertEqual(refused["state"], "failed")
        self.assertIn(autonomy_scope.SYSTEM_WORDS["answer_only"], refused["message"])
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
