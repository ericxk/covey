"""A topic stopped on the web page, by a card's 停止, by its 派发卡's or by a stop word is left the same (app/project/topic_stop.py): in
Feishu a stop once ended the task alone, and the topic went on standing in 等你, or by itself with a retry."""
from __future__ import annotations

import os
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from support.records import write_job, write_topic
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


class StopOrderingAcrossRolesTest(UnifiedCase):
    """cancel_reply_job_from_card sets cancel_event and arms hard_stop_later before any topic.json, card or record I/O
    across ordinary topics, butler, project lead, group chats, quiet stops and silent-switch takeovers."""

    def _running_job(self, *, topic_id: str, chat_id: str, job_id: int, key: str, with_card: bool) -> BridgeReplyJob:
        from covey.app.clicks.task_card import StreamingReply

        job = BridgeReplyJob(
            job_id=job_id, user_text="排查停止顺序", chat_id=chat_id, message_id=key,
            timeout=60, topic_id=topic_id, harness_id=self.harness_app.spec.name,
        )
        job.execution_started = True
        job.runtime.backend_begun = True
        if with_card:
            job.progress = StreamingReply(card_id=f"cid-{job_id}", message_id=f"card-{job_id}", sequence=1)
        self.app.runtime.jobs.register(job)
        self.addCleanup(self.app.runtime.jobs.unregister, job)
        return job

    def setUp(self):
        super().setUp()
        self.state = self.ctx.state_dir
        self.harness_app, self.target = self.route("om_ord")

    def test_cancel_and_hard_stop_always_precede_deliverable_card_and_record_io_across_roles(self):
        import dataclasses
        from covey.app import access as app_access
        from covey.app.clicks import task_controls
        from covey.core import projects
        from covey.core.butler import butler_topic_id

        butler_tid = butler_topic_id(CHAT)
        lead_tid = "b" * 32
        write_topic(self.state, topic_id=lead_tid, chat_id=CHAT, harness_id=self.harness_app.spec.name,
                    project={"id": "p1", "role": projects.LEAD})
        group_chat = "oc_group_stop"
        group_tid = "c" * 32
        write_topic(self.state, topic_id=group_tid, chat_id=group_chat, harness_id=self.harness_app.spec.name)

        cases = (
            ("ordinary_carded", self.target.topic_id, CHAT, "", "owner", True, False),
            ("ordinary_cardless", self.target.topic_id, CHAT, "", "owner", False, False),
            ("butler_cardless", butler_tid, CHAT, "word", "owner", False, False),
            ("project_lead_quiet", lead_tid, CHAT, "project", "owner", False, False),
            ("project_lead_cardless", lead_tid, CHAT, "", "owner", False, False),
            ("group_owner", group_tid, group_chat, "", "owner", False, False),
            ("group_member", group_tid, group_chat, "", "member", False, False),
            ("web_quiet", self.target.topic_id, CHAT, "web", "owner", True, False),
            ("after_silent_switch", self.target.topic_id, CHAT, "web", "owner", True, True),
        )
        for idx, (name, tid, chat_id, by, operator, with_card, silent_first) in enumerate(cases, start=1):
            with self.subTest(name):
                job = self._running_job(topic_id=tid, chat_id=chat_id, job_id=700 + idx, key=f"k-{idx}", with_card=with_card)
                ctx = dataclasses.replace(self.target, topic_id=tid)
                if silent_first:
                    with mock.patch.object(task_controls, "hard_stop_later", return_value=None):
                        self.harness_app.controls.cancel_reply_job_from_card(
                            ctx, {"job_id": str(job.job_id), "message_id": job.message_id, "silence": "1", "by": "web"},
                            chat_id, f"ev-sil-{idx}", operator="owner",
                        )
                    self.assertTrue(getattr(job, "hung_stop", None))

                events: list[str] = []
                real_set = job.cancel_event.set

                def tracked_set(real=real_set, evs=events):
                    evs.append("cancel_event.set")
                    return real()

                def tracked_hard_stop(j, _log, evs=events):
                    self.assertTrue(j.cancel_event.is_set(), f"{name}: cancel_event not set before hard_stop_later")
                    evs.append("hard_stop_later")
                    return None

                def tracked_deliverable(*_a, j=job, evs=events, **_k):
                    self.assertTrue(j.cancel_event.is_set(), f"{name}: topic_feishu_deliverable before cancel_event")
                    self.assertIn("hard_stop_later", evs, f"{name}: topic_feishu_deliverable before hard_stop_later")
                    evs.append("topic_feishu_deliverable")
                    return True

                def tracked_show(*_a, j=job, evs=events, **_k):
                    self.assertTrue(j.cancel_event.is_set(), f"{name}: show_stopping before cancel_event")
                    self.assertIn("hard_stop_later", evs, f"{name}: show_stopping before hard_stop_later")
                    evs.append("show_stopping")
                    return True

                def tracked_record(*_a, j=job, evs=events, **_k):
                    self.assertTrue(j.cancel_event.is_set(), f"{name}: record_job_state before cancel_event")
                    self.assertIn("hard_stop_later", evs, f"{name}: record_job_state before hard_stop_later")
                    evs.append("record_job_state")

                job.cancel_event.set = tracked_set
                action = {"job_id": str(job.job_id), "message_id": job.message_id, **({"by": by} if by else {})}
                with mock.patch.object(task_controls, "hard_stop_later", side_effect=tracked_hard_stop), \
                        mock.patch.object(app_access, "topic_feishu_deliverable", side_effect=tracked_deliverable), \
                        mock.patch.object(self.harness_app.cards, "show_stopping", side_effect=tracked_show), \
                        mock.patch.object(self.harness_app.controls, "record_job_state", side_effect=tracked_record), \
                        mock.patch.object(self.harness_app.steering, "close_task_controls", return_value=True), \
                        mock.patch.object(self.harness_app.messenger, "reply", return_value=True):
                    ok = self.harness_app.controls.cancel_reply_job_from_card(
                        ctx, action, chat_id, f"ev-{idx}", operator=operator,
                    )
                self.assertTrue(ok)
                self.assertEqual(events[:2], ["cancel_event.set", "hard_stop_later"], f"{name}: {events}")
                if by in ("web", "project") or with_card:
                    self.assertNotIn("topic_feishu_deliverable", events, f"{name}: unnecessary topic.json read")

    def test_failures_or_blocking_in_downstream_io_never_prevent_cancel_or_hard_stop(self):
        import threading
        from covey.app import access as app_access
        from covey.app.clicks import task_controls

        for fail_at, with_card in (("show_stopping", True), ("record_job_state", True), ("topic_feishu_deliverable", False)):
            with self.subTest(fail_at=fail_at):
                job = self._running_job(topic_id=self.target.topic_id, chat_id=CHAT, job_id=750, key=f"kf-{fail_at}", with_card=with_card)
                armed = []
                patches = [
                    mock.patch.object(task_controls, "hard_stop_later", side_effect=lambda j, _l: armed.append(j.job_id)),
                    mock.patch.object(self.harness_app.steering, "close_task_controls", return_value=True),
                    mock.patch.object(self.harness_app.messenger, "reply", return_value=True),
                ]
                if fail_at == "show_stopping":
                    patches.append(mock.patch.object(self.harness_app.cards, "show_stopping", side_effect=RuntimeError("card down")))
                elif fail_at == "record_job_state":
                    patches.append(mock.patch.object(self.harness_app.cards, "show_stopping", return_value=True))
                    patches.append(mock.patch.object(self.harness_app.controls, "record_job_state", side_effect=OSError("nfs down")))
                else:
                    patches.append(mock.patch.object(app_access, "topic_feishu_deliverable", side_effect=OSError("topic.json down")))
                with patches[0], patches[1], patches[2]:
                    stack = patches[3:]
                    with stack[0]:
                        if len(stack) == 2:
                            with stack[1], self.assertRaises((RuntimeError, OSError)):
                                self.harness_app.controls.cancel_reply_job_from_card(
                                    self.target, {"job_id": str(job.job_id), "message_id": job.message_id}, CHAT, "ev-fail",
                                )
                        else:
                            with self.assertRaises((RuntimeError, OSError)):
                                self.harness_app.controls.cancel_reply_job_from_card(
                                    self.target, {"job_id": str(job.job_id), "message_id": job.message_id}, CHAT, "ev-fail",
                                )
                self.assertTrue(job.cancel_event.is_set())
                self.assertEqual(armed, [job.job_id])
                self.app.runtime.jobs.unregister(job)

        # Blocking topic_feishu_deliverable (simulated 30 s NFS hang) still sets cancel_event & arms hard_stop in < 100 ms.
        job = self._running_job(topic_id=self.target.topic_id, chat_id=CHAT, job_id=760, key="kf-block", with_card=False)
        release = threading.Event()
        entered = threading.Event()
        armed_at = []

        def slow_deliverable(*_a, **_k):
            entered.set()
            release.wait(timeout=5)
            return False

        def mark_armed(j, _l):
            armed_at.append(time.perf_counter())
            return None

        t0 = time.perf_counter()
        with mock.patch.object(task_controls, "hard_stop_later", side_effect=mark_armed), \
                mock.patch.object(app_access, "topic_feishu_deliverable", side_effect=slow_deliverable), \
                mock.patch.object(self.harness_app.controls, "record_job_state"):
            worker = threading.Thread(
                target=self.harness_app.controls.cancel_reply_job_from_card,
                args=(self.target, {"job_id": str(job.job_id), "message_id": job.message_id}, CHAT, "ev-block"),
            )
            worker.start()
            try:
                self.assertTrue(job.cancel_event.wait(timeout=0.1))
                self.assertTrue(entered.wait(timeout=1.0))
                self.assertEqual(len(armed_at), 1)
                self.assertLess((armed_at[0] - t0) * 1000.0, 100.0)
            finally:
                release.set()
                worker.join(timeout=5)

    def test_late_click_after_sigusr2_finalized_does_not_overwrite_card_and_early_queued_sets_cancelled_before_start(self):
        from covey.app.clicks import task_controls

        # 1. SIGUSR2 stopped the job and the turn already finalized -> a late inbox click must NOT arm hard_stop,
        # repaint the finalized card as 正在停止, or write cancel_requested back to a terminal job record.
        done_job = self._running_job(topic_id=self.target.topic_id, chat_id=CHAT, job_id=771, key="kf-fin", with_card=True)
        done_job.cancel_event.set()
        done_job.runtime.signal_stopped = True
        done_job.answer_finalized = True
        done_job.progress.outcome = "done"
        with mock.patch.object(task_controls, "hard_stop_later") as armed, \
                mock.patch.object(self.harness_app.controls.cards, "show_stopping") as show_stopping, \
                mock.patch.object(self.harness_app.controls, "record_job_state") as rec:
            self.harness_app.controls.cancel_reply_job_from_card(
                self.target, {"job_id": str(done_job.job_id), "message_id": done_job.message_id, "by": "web"}, CHAT, "ev-late",
            )
        armed.assert_not_called()
        show_stopping.assert_not_called()
        rec.assert_not_called()
        self.assertEqual(done_job.progress.outcome, "done")

        # 2. Early SIGUSR2 before execution_started=True, refined by inbox click -> queued_cancel MUST set cancelled_before_start.
        early_job = self._running_job(topic_id=self.target.topic_id, chat_id=CHAT, job_id=772, key="kf-early", with_card=False)
        early_job.execution_started = False
        early_job.cancel_event.set()
        early_job.runtime.signal_stopped = True
        with mock.patch.object(self.harness_app.controls, "record_job_state"), \
                mock.patch.object(self.harness_app.controls, "close_unstarted_job"):
            self.harness_app.controls.cancel_reply_job_from_card(
                self.target, {"job_id": str(early_job.job_id), "message_id": early_job.message_id, "by": "web"}, CHAT, "ev-early",
            )
        self.assertTrue(early_job.cancelled_before_start)


if __name__ == "__main__":
    unittest.main()
