"""A topic stopped on the web page, by a card's 停止, by its 派发卡's or by a stop word is left the same (app/project/topic_stop.py): in
Feishu a stop once ended the task alone, and the topic went on standing in 等你, or by itself with a retry."""
from __future__ import annotations

import os
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from support.records import write_job
from support.world import UnifiedCase

from covey.app.panels import bg_commands
from covey.app.project import custody, dispatch_cards
from covey.app.turns import auto_retry
from covey.app.web import web_ops
from covey.cards.question_cards import CANCEL_REASONS
from covey.core import revisits
from covey.core.jobs import BridgeReplyJob, find_job_record, job_stop_action_value, upsert_job_record
from covey.core.state import read_object, write_json
from covey.core.store import invalidate_directory
from covey.core.topics import remember_topic_message

CHAT = "chat"
TOKEN = "0123456789abcdef"


class SameStopTest(UnifiedCase):
    def setUp(self):
        super().setUp()
        self.state = self.ctx.state_dir
        self.harness_app, self.target = self.route("om_1")
        self.topic = self.target.topic_id
        access = self.app.runtime.access
        for patcher in (mock.patch.object(access, "owner_space", return_value=CHAT), mock.patch.object(access, "owner_chat", return_value=CHAT),
                        mock.patch.object(auto_retry, "show"), mock.patch.dict(os.environ, {revisits.SWITCH: "1"})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def busy(self, started=True):
        """A topic with a task at work, a question of an earlier turn that waits for the owner, a retry and a 到点回来看 to come."""
        now = time.time()
        self.job = BridgeReplyJob(job_id=900, user_text="修一下重试", chat_id=CHAT, message_id="om_1", timeout=60, topic_id=self.topic)
        self.app.runtime.jobs.register(self.job)
        self.harness_app.controls.record_job_state(self.target, self.job, "running" if started else "queued", "")
        if started:
            self.job.execution_started, self.job.backend_control = True, SimpleNamespace(pause_for_question="")
        remember_topic_message(self.state, self.topic, CHAT, "card-om_1")
        write_job(self.state, "asked", topic_id=self.topic, chat_id=CHAT, job_id=801, status="waiting_user", backend="claude",
                  message_id="om_asked")
        write_json(self.state / "questions" / f"{TOKEN}.json", {
            "token": TOKEN, "chat_id": CHAT, "topic_id": self.topic, "status": "pending", "created_at": now, "job_id": 801, "job_key": "asked",
            "questions": [{"id": "q1", "header": "库", "question": "用哪个库？", "options": [{"label": "A", "description": ""}]}]})
        write_job(self.state, "retry", topic_id=self.topic, chat_id=CHAT, job_id=802, status="failed", backend="claude", message_id="om_retry",
                  auto_retry_state="pending", auto_retry_kind="rate_limited", auto_retry_at=now + 600)
        revisits.change(self.state, self.topic, lambda record: revisits.armed(
            self.topic, CHAT, {"minutes": 30, "look": "看看"}, by="k", round_=1, now=now))

    def left(self) -> dict:
        question = read_object(self.state / "questions" / f"{TOKEN}.json")
        self.reason = question.get("cancel_reason")
        return {"asked to stop": self.job.cancel_event.is_set(), "question": question["status"],
                "turn waiting on it": find_job_record(self.state, "asked")["status"],
                "retry": find_job_record(self.state, "retry")["auto_retry_state"], "revisit": bool(revisits.read(self.state, self.topic))}

    STOPPED = {"asked to stop": True, "question": "cancelled", "turn waiting on it": "cancelled", "retry": "cancelled", "revisit": False}
    TASK_ALONE = {"asked to stop": True, "question": "pending", "turn waiting on it": "waiting_user", "retry": "pending", "revisit": True}

    def click(self, value, operator="owner"):
        self.app.handle_card_action_event({"operator_id": operator, "chat_id": CHAT, "message_id": "card-om_1", "event_id": "click-1",
                                           "action_tag": "button", "action_value": value}, self.ctx)

    def test_the_page_stops_the_task_and_puts_away_what_waits(self):
        self.busy()
        done = web_ops.Ops(self.app.butler_env, self.app.web_message).run(
            {"kind": "stop", "op_id": "op-1", "topic_key": self.topic, "payload": {}})
        self.assertEqual(done[0], "done", done)
        self.assertEqual(self.left(), self.STOPPED)
        self.assertEqual(self.reason, "web_stop")

    def test_the_task_cards_stop_leaves_the_topic_as_the_pages_does(self):
        self.busy()
        self.click(job_stop_action_value(self.job))
        self.assertEqual(self.left(), self.STOPPED)
        self.assertEqual(CANCEL_REASONS[self.reason], "你停了这个话题")

    def test_a_dispatch_cards_stop_too(self):
        self.busy()
        self.click({"kind": dispatch_cards.STOP_KIND, "topic_id": self.topic, "job_id": str(self.job.job_id)})
        self.assertEqual(self.left(), self.STOPPED)

    def test_a_task_in_its_runner_too(self):
        """The runner stops the task; the rest of the topic is this process's, whichever has the task."""
        self.busy()
        with mock.patch("covey.app.runner_ipc.forward_card_action", return_value=True) as forward:
            self.click(job_stop_action_value(self.job))
        forward.assert_called_once()
        self.assertEqual(self.left(), {**self.STOPPED, "asked to stop": False})

    def test_a_stop_word_too(self):
        self.busy()
        self.word("owner")
        self.assertEqual(self.left(), self.STOPPED)

    def word(self, actor):
        event = SimpleNamespace(message_id="m_word", actor_id=actor, chat_id=CHAT, chat_type="p2p", chat_title="", channel="wechat")
        with mock.patch.object(self.app, "_send_plain_reply"), \
                mock.patch("covey.app.clicks.card_routing.is_isolated_external", return_value=False):
            self.app._handle_plain_stop(self.ctx, event, SimpleNamespace(topic_label=""))

    def test_a_group_members_stop_ends_the_task_alone(self):
        for how in (lambda: self.click(job_stop_action_value(self.job), operator="member"), lambda: self.word("member")):
            with self.subTest(how=how), mock.patch.object(self.app.runtime.access, "allows", return_value=True):
                self.busy()
                how()
                self.assertEqual(self.left(), self.TASK_ALONE)
                self.app.runtime.jobs.unregister(self.job)

    def test_a_queued_message_taken_back_leaves_what_waits(self):
        self.busy(started=False)
        self.click(job_stop_action_value(self.job))
        self.assertTrue(self.job.cancelled_before_start)
        self.assertEqual(self.left(), self.TASK_ALONE)

    def test_target_job_id_redo_clears_waiting_and_recognizes_as_shown_cancelled(self):
        # (a) Job already cancelled by old Bridge/runner, but waiting items remain: redo must still run topic_stop.clear().
        self.busy()
        self.app.runtime.jobs.unregister(self.job)
        upsert_job_record(self.state, self.job.message_id, job_id=self.job.job_id, topic_id=self.topic, chat_id=CHAT,
                          status="cancelled", cancel_requested_by="web", backend="claude")
        res_a = web_ops.Ops(self.app.butler_env, self.app.web_message).run(
            {"kind": "stop", "op_id": "op-redo-a", "topic_key": self.topic, "payload": {"target_job_id": str(self.job.job_id)}}
        )
        self.assertEqual(res_a, ("done", f"#{self.job.job_id} 已经停下；等你的题已收起；排着的自动重试和到点回来看已撤掉"))
        self.assertEqual(self.left(), {**self.STOPPED, "asked to stop": False})

        # (b) Pre-backend stop mid-state (status=cancel_requested, execution_status=cancelled) recognized via as_shown.
        revisits.change(self.state, self.topic, lambda record: revisits.armed(
            self.topic, CHAT, {"minutes": 30, "look": "再看看"}, by="k2", round_=2, now=time.time()))
        upsert_job_record(self.state, "om_mid", job_id=905, topic_id=self.topic, chat_id=CHAT,
                          status="cancel_requested", execution_status="cancelled", cancel_requested_by="web", backend="claude")
        res_b = web_ops.Ops(self.app.butler_env, self.app.web_message).run(
            {"kind": "stop", "op_id": "op-redo-b", "topic_key": self.topic, "payload": {"target_job_id": "905"}}
        )
        self.assertEqual(res_b, ("done", "#905 已经停下；排着的自动重试和到点回来看已撤掉"))
        self.assertFalse(bool(revisits.read(self.state, self.topic)))

    def page_stop(self, job_id="900"):
        """What the page is answered for 停止 of turn ``job_id``."""
        return web_ops.Ops(self.app.butler_env, self.app.web_message).run(
            {"kind": "stop", "op_id": "op-late", "topic_key": self.topic, "payload": {"target_job_id": job_id}})

    def ended_unseen(self, **record):
        """``busy``, its task in a runner that has written ``record`` as its end and gone: this Bridge has yet to look."""
        self.busy()
        self.job.detached_run_dir = self.state / "runs" / "om_1"
        upsert_job_record(self.state, "om_1", **record)

    ENDS = (("stopped by covey-hub", {"status": "cancelled", "cancel_requested_by": "web"}, "已经停下"),
            ("its card not closed yet", {"status": "cancel_requested", "execution_status": "cancelled", "cancel_requested_by": "web"}, "已经停下"),
            ("done", {"status": "done"}, "已结束"), ("asking", {"status": "waiting_user"}, "已结束"))

    def test_a_task_its_runner_has_ended_is_not_asked_to_stop_again(self):
        """covey-hub hands the page's stop to the task runner itself, so it can be over before this Bridge has seen it end: 正在停止
        written then went over the card's 已停止 for good, and a stop on the card left what waits in the topic."""
        for way in ("page", "card", "dispatch card"):
            for name, record, says in self.ENDS:
                with self.subTest(way=way, end=name), mock.patch.object(self.harness_app.cards, "show_stopping") as drawn, \
                        mock.patch.object(self.harness_app.cards, "update_job_streaming_reply") as body, \
                        mock.patch.object(custody, "on_owner_engage") as engaged:
                    self.ended_unseen(**record)
                    if way == "page":
                        self.assertEqual(self.page_stop(), ("done", f"#900 {says}；等你的题已收起；排着的自动重试和到点回来看已撤掉"))
                    elif way == "card":
                        self.click(job_stop_action_value(self.job))
                    else:
                        self.click({"kind": dispatch_cards.STOP_KIND, "topic_id": self.topic, "job_id": "900"})
                    drawn.assert_not_called()
                    body.assert_not_called()
                    self.assertFalse(self.job.cancel_event.is_set())
                    self.assertEqual(self.left(), {**self.STOPPED, "asked to stop": False})
                    if way != "page":  # The task was over: his click took no project's topic from its lead.
                        engaged.assert_not_called()
                    self.app.runtime.jobs.unregister(self.job)
                    self.forget()

    def forget(self):
        """The records of ``busy``, for another round of it."""
        for key in ("om_1", "asked", "retry"):
            (self.state / "jobs" / f"{key}.json").unlink()
        invalidate_directory(self.state / "jobs")

    def test_a_stop_taken_late_leaves_the_turns_after_it_alone(self):
        """A stop given while no Bridge ran is taken after the new one has started what was queued behind the task: the question,
        the retry and the 到点回来看 are that turn's by then, and so is the topic."""
        def ran_after(**fields):
            write_job(self.state, "after", job_id=950, topic_id=self.topic, chat_id=CHAT, message_id="om_after", backend="claude", **fields)

        def runs_now():
            later = BridgeReplyJob(job_id=950, user_text="接着", chat_id=CHAT, message_id="om_after", timeout=60, topic_id=self.topic)
            later.execution_started = True  # Taken by the scheduler, its record queued still.
            self.app.runtime.jobs.register(later)
            self.addCleanup(self.app.runtime.jobs.unregister, later)
            ran_after(status="queued")

        for name, record, after in (
                ("one that starts", {}, runs_now), ("one that ran", {}, lambda: ran_after(status="done")),
                ("one that asks", {}, lambda: ran_after(status="waiting_user")),
                ("never ran itself", {"never_started": True}, lambda: None),
                ("went into another as a supplement", {"merged_into_job_id": 899}, lambda: None)):
            with self.subTest(name), mock.patch.object(custody, "on_owner_engage") as engaged:
                self.busy()
                self.app.runtime.jobs.unregister(self.job)
                upsert_job_record(self.state, "om_1", status="cancelled", cancel_requested_by="web", **record)
                after()
                self.assertEqual(self.page_stop(), ("done", "#900 已经停下"))
                self.assertEqual(self.left(), {**self.TASK_ALONE, "asked to stop": False})
                engaged.assert_not_called()
                (self.state / "jobs" / "after.json").unlink(missing_ok=True)
                self.forget()

    def test_a_message_still_queued_behind_the_stopped_task_changes_nothing_of_the_stop(self):
        """As for a stop the Bridge gives itself: the message runs next, and the page is told so."""
        self.busy()
        self.app.runtime.jobs.unregister(self.job)
        upsert_job_record(self.state, "om_1", status="cancelled", cancel_requested_by="web")
        behind = BridgeReplyJob(job_id=950, user_text="接着", chat_id=CHAT, message_id="om_after", timeout=60, topic_id=self.topic)
        self.app.runtime.jobs.register(behind)
        write_job(self.state, "after", job_id=950, topic_id=self.topic, chat_id=CHAT, message_id="om_after", backend="claude", status="queued")
        with mock.patch.object(bg_commands, "remaining_stop_note", return_value="还有 1 个长命令在跑。") as note:
            self.assertEqual(self.page_stop(), (
                "done", "#900 已经停下；后面还有 1 条排着的消息会接着做；等你的题已收起；排着的自动重试和到点回来看已撤掉；还有 1 个长命令在跑"))
        self.assertEqual(note.call_args.args[1:], (self.topic, self.state / "runs" / "om_1"))  # Its own go with it: not counted.
        self.assertEqual(self.left(), {**self.STOPPED, "asked to stop": False})

    def test_web_stop_empty_waiting_record_raises_instead_of_claiming_collab_stopped(self):
        # A malformed waiting_user record without 'key' leaves nothing clearable: must fail instead of falsely saying collab stopped.
        write_json(self.state / "jobs" / "nokey.json", {
            "job_id": 999, "topic_id": self.topic, "chat_id": CHAT, "status": "waiting_user", "backend": "claude",
        })
        res = web_ops.Ops(self.app.butler_env, self.app.web_message).run(
            {"kind": "stop", "op_id": "op-empty-stop", "topic_key": self.topic, "payload": {}}
        )
        self.assertEqual(res[0], "failed")
        self.assertIn("没有在做、排队或等你的任务", res[1])

    def test_card_stop_refused_or_errored_does_not_clear_topic_waiting(self):
        # 1. Permission refusal inside handle_card_action_event must not clear waiting question/retry/revisit.
        self.busy()
        untouched = {**self.TASK_ALONE, "asked to stop": False}
        with mock.patch.object(self.app.runtime.access, "allows", return_value=False):
            self.click(job_stop_action_value(self.job))
        self.assertFalse(self.job.cancel_event.is_set())
        self.assertEqual(self.left(), untouched)

        # 2. An exception raised inside cancel_reply_job_from_card must not clear waiting items either.
        with mock.patch.object(self.harness_app.controls, "cancel_reply_job_from_card", side_effect=RuntimeError("boom")):
            self.click(job_stop_action_value(self.job))
        self.assertFalse(self.job.cancel_event.is_set())
        self.assertEqual(self.left(), untouched)
        self.app.runtime.jobs.unregister(self.job)


if __name__ == "__main__":
    unittest.main()
