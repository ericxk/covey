"""Words handed to a topic's running turn (the butler's topic_send, project_send, an edit passed on) that the turn never
takes: the fourth way of app/steer/steering.py end_unread_steers (WAVE12 W2-B). Queued as the topic's next turn with the 轮次来源
they were handed with; held for a question the topic waits on instead; a line in its thread when nothing is queued; the
Bridge's own reminders (``internal``) neither."""

from __future__ import annotations

import dataclasses
import os
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from support.records import write_topic
from support.world import TopicFixture

from covey.app.turns import detached
from covey.core import butler, collab, projects, turn_source
from covey.core.deliveries import delivery_path, on_arrival, read_delivery, save_delivery, update_delivery
from covey.core.jobs import context_for_job, upsert_job_record
from covey.core.spaces import save_space


SOURCE = {"kind": "relay", "asserted_by": "owner", "origin": {"message_id": "om_owner"}, "via": "butler"}
# What app/butler/butler_topics.py next_turn makes of a hand-on, written out: the steering tests below run on a release before it.
HANDED = {"text": "主人说：把文档也改了", "prompt": "NEXT：把文档也改了", "topic": True, "title": "改文档", "source": SOURCE}


class HandedRuleTest(unittest.TestCase):
    """core/deliveries.py: which records are words handed to a topic, queued in it."""

    def test_handed_words_are_queued_in_their_topic_and_the_butlers_are_not(self):
        from covey.core.deliveries import handed, in_topic, marked
        handed_words = {"requeue": {"text": "a", "prompt": "b", "topic": True}, "requeue_next": True}
        butler = {"requeue": {"text": "a", "prompt": "a"}, "requeue_auto": True}
        arrived = {"requeue": {"text": "a"}, "receipt": {"kind": "job", "auto": True}, "requeue_next": True}
        self.assertTrue(handed(handed_words) and in_topic(handed_words) and marked(handed_words))
        self.assertFalse(handed(butler) or in_topic(butler))
        self.assertTrue(marked(butler))
        self.assertTrue(in_topic(arrived) and on_arrival(arrived) and not handed(arrived))
        # A receipt card is a click's or an arrival's: never handed words.
        self.assertFalse(handed({"requeue": {"topic": True}, "receipt": {"kind": "browse"}}))
        # The butler's mark on handed words is not theirs: a release before W2-B reads every requeue_auto as the butler's.
        self.assertFalse(marked({**handed_words, "requeue_next": False, "requeue_auto": True}))

    def test_internal_is_the_bridges_own(self):
        from covey.core.deliveries import internal
        self.assertTrue(internal({"internal": True}))
        self.assertFalse(internal({"internal": "yes"}) or internal({}) or internal(None))

    def test_the_requeue_of_a_hand_on_names_its_source_title_and_address(self):
        from covey.app.butler.butler_topics import next_turn
        self.assertEqual(next_turn(text=HANDED["text"], prompt=HANDED["prompt"], title="改文档", source=SOURCE), HANDED)
        again = next_turn(text="t", prompt="p", title="标题", source=SOURCE, address="project-lead-p1")
        self.assertEqual(again, {"text": "t", "prompt": "p", "topic": True, "title": "标题", "source": SOURCE,
                                 "address": "project-lead-p1"})
        self.assertNotIn("source", next_turn(text="t", prompt="p", title="", source=None))


class HandedCase(TopicFixture):
    """A topic's running turn that takes supplements, and words handed to it."""

    def setUp(self):
        super().setUp()
        self.backend.declare(steering=True, steer_reads=True)
        self.receive("om_run", "第一项任务")
        self.running = self.app.runtime.jobs.queue.get_nowait()
        self.running.execution_started = True
        self.control = SimpleNamespace(steer=mock.Mock(return_value=None), supports_steer=True)
        self.running.backend_control = self.control
        self.running.timings["backend_requested"] = 0
        self.app.runtime.jobs.register(self.running)
        self.ctx_topic = self.topic("om_run")
        self.app.harness.context = self.ctx
        self.app.cards.set_task_element = mock.Mock(return_value=True)
        self.app.messenger.reply = mock.Mock(return_value=True)

    def synchronous(self):
        return mock.patch("covey.app.steer.steering.background.start", side_effect=lambda _, fn, *a: fn(*a))

    def hand(self, mid="main-abc", *, again=True, **extra):
        requeue = dict(HANDED) if again else None
        saved = self.app.steering.deliver_steer(context_for_job(self.ctx, self.running), self.running, "STEER：把文档也改了",
                                                mid, shown="主人说：把文档也改了", requeue=requeue)
        if extra:
            update_delivery(self.path(mid), **extra)
        return saved

    def path(self, mid="main-abc"):
        return delivery_path(self.ctx_topic.state_dir, self.running.topic_id, mid)

    def ended(self):
        with self.synchronous():
            self.app.steering.end_unread_steers(context_for_job(self.ctx, self.running), self.running)

    def others(self):
        return [job for job in self.app.runtime.jobs.topic_jobs(self.running.topic_id, "oc_chat") if job is not self.running]

    def lines(self):
        return [str(call.args[2]) for call in self.app.messenger.reply.call_args_list]


class HandedSteerTest(HandedCase, unittest.TestCase):
    def test_handed_words_its_turn_never_read_become_its_next_turn_with_their_source(self):
        self.assertEqual(self.hand()["status"], "sent")
        self.ended()
        again, = self.others()
        self.assertTrue(again.message_id.startswith("requeue-"))
        self.assertEqual((again.user_text, again.prompt_text, again.topic_id), ("主人说：把文档也改了", "NEXT：把文档也改了",
                                                                               self.running.topic_id))
        self.assertEqual(turn_source.of(again), SOURCE)  # Still the butler's hand-on of the owner's words, never his message.
        self.assertEqual(again.title, "改文档")
        record = read_delivery(self.path())
        self.assertEqual((record["requeue_state"], record["requeued_job_id"]), ("queued", again.job_id))
        self.assertNotIn("requeue_auto", record)  # Its own mark: never the butler's.
        # Once: the end again, the Bridge after a runner, a restart queue nothing more.
        self.ended()
        detached.queue_lost(self.app, self.running, self.ctx)
        self.assertEqual(self.others(), [again])
        self.assertFalse([line for line in self.lines() if "没赶上" in line])

    def test_words_waiting_on_a_question_are_held_for_its_answer_not_a_turn(self):
        self.hand()
        self.app.steering.hold = mock.Mock(return_value=True)  # app/app.py workspace_command: a held note.
        self.ended()
        self.assertEqual(self.others(), [])
        target, words, chat, mid, source, attachments, spoken = self.app.steering.hold.call_args.args
        self.assertEqual((target.topic_id, words, chat, source, attachments, spoken),
                         (self.running.topic_id, "主人说：把文档也改了", "oc_chat", SOURCE, "", []))  # The butler's words: nobody's own.
        self.assertTrue(mid.startswith("requeue-"))
        record = read_delivery(self.path())
        self.assertEqual((record["requeue_state"], record.get("requeue_next")), ("held", False))
        detached.queue_lost(self.app, self.running, self.ctx)
        self.assertEqual(self.others(), [])  # Held once, never queued after.

    def test_the_apps_hold_keeps_them_as_a_note_while_a_question_waits(self):
        self.hand()
        held = []
        self.app.interaction.interactive_command = mock.Mock(side_effect=lambda *a, **k: held.append((a, k)) or True)
        self.ended()
        self.assertEqual(self.others(), [])
        (args, kwargs), = held
        self.assertEqual((args[1], kwargs["note_only"], kwargs["source"]), ("主人说：把文档也改了", True, SOURCE))

    def test_no_question_waiting_queues_them(self):
        self.hand()
        self.app.interaction.interactive_command = mock.Mock(return_value=False)
        self.ended()
        self.assertEqual(len(self.others()), 1)

    def test_the_owners_stop_queues_nothing_and_says_it_in_the_thread(self):
        self.hand()
        self.running.cancel_event.set()
        self.ended()
        self.assertEqual(self.others(), [])
        line, = [line for line in self.lines() if "没赶上" in line]
        self.assertIn(f"任务 #{self.running.job_id}", line)
        self.assertIn("没有自动接着做", line)

    def test_words_handed_before_w2b_get_a_line_in_the_thread(self):
        self.hand(again=False)
        self.ended()
        self.assertEqual(self.others(), [])
        self.assertEqual(len([line for line in self.lines() if "没赶上" in line]), 1)

    def test_the_bridges_own_reminder_is_neither_queued_nor_said(self):
        self.hand(internal=True)
        self.ended()
        self.assertEqual(self.others(), [])
        self.assertEqual(self.lines(), [])

    def test_a_late_refusal_queues_them_too(self):
        self.running.backend_control = None  # Started, its backend not up yet: held.
        self.assertEqual(self.hand()["status"], "held")
        with self.synchronous():
            self.app.steering.settle_held_at_end(context_for_job(self.ctx, self.running), self.running)
        again, = self.others()
        self.assertEqual(turn_source.of(again), SOURCE)

    def test_a_late_uncertain_one_is_said_never_sent_again(self):
        self.running.backend_control = None  # Held, then sent from the hold with no answer of the backend's (_send_held).
        self.assertEqual(self.hand()["status"], "held")
        with self.synchronous():
            self.app.steering.settle_steer(context_for_job(self.ctx, self.running), self.running, "main-abc",
                                           status="uncertain", error="后端没有确认收到")
        self.assertEqual(self.others(), [])
        line, = self.lines()
        self.assertIn("不确定有没有送到", line)

    def test_a_task_runner_marks_them_and_its_bridge_queues_them_whatever_the_topic_steer_switch(self):
        self.hand()
        with mock.patch.object(type(self.app.runtime), "in_runner", new_callable=mock.PropertyMock, return_value=True):
            self.ended()
        self.assertEqual(self.others(), [])
        self.assertTrue(read_delivery(self.path())["requeue_next"])
        with mock.patch.dict(os.environ, {"COVEY_TOPIC_STEER": "0"}), self.synchronous():
            detached.queue_lost(self.app, self.running, self.ctx)
        self.assertEqual(len(self.others()), 1)

    def test_sigterm_interrupted_turn_still_requeues_pending_handed_supplement(self):
        self.hand()
        self.running.interrupted = True
        self.running.cancel_event.set()
        self.ended()
        self.assertEqual(len(self.others()), 1)

    def test_transient_disk_error_or_harness_change_keeps_requeue_mark_and_cardless_failure_notifies(self):
        from covey.app.submission import HarnessChanged
        self.hand("main-transient")
        update_delivery(self.path("main-transient"), target_ended=True, requeue_next=True)
        with mock.patch("covey.app.steer.steering.load_topic", side_effect=OSError("nas busy")):
            self.app.steering.queue_lost(context_for_job(self.ctx, self.running), self.running)
        rec = read_delivery(self.path("main-transient"))
        self.assertTrue(rec["requeue_next"])
        self.assertEqual(rec.get("requeue_state", ""), "")
        with mock.patch.object(self.app.steering, "_requeue", side_effect=HarnessChanged("switched")):
            self.app.steering.queue_lost(context_for_job(self.ctx, self.running), self.running)
        rec = read_delivery(self.path("main-transient"))
        self.assertTrue(rec["requeue_next"])
        self.assertEqual(rec.get("requeue_state", ""), "")
        # Permanent refusal on a cardless handed record notifies the topic thread instead of silently dropping.
        with mock.patch.object(self.app.steering, "_requeue", side_effect=ValueError("bad requeue")):
            self.app.steering.queue_lost(context_for_job(self.ctx, self.running), self.running)
        rec = read_delivery(self.path("main-transient"))
        self.assertFalse(rec["requeue_next"])
        self.assertTrue(any("没能自动重新排队" in line for line in self.lines()), self.lines())

    def test_requeue_persists_queued_state_before_post_enqueue_reaction_failure(self):
        self.hand("main-reactfail")
        update_delivery(self.path("main-reactfail"), requeue={**read_delivery(self.path("main-reactfail"))["requeue"],
                                                              "top": "om_top_fail"})
        with mock.patch("covey.app.steer.steer_receipts_flow.butler_reactions.clear",
                        side_effect=OSError("api failed")):
            self.ended()
        rec = read_delivery(self.path("main-reactfail"))
        self.assertEqual(rec["requeue_state"], "queued")
        self.assertIsNotNone(rec.get("requeued_job_id"))

    def test_requeuing_a_handed_supplement_links_the_opened_ledger_and_marks_lead_owner_turn(self):
        from covey.core import butler_opened, projects
        from covey.core.state import write_json
        from covey.core.topics import set_topic_project

        token = "abc"
        opened_path = butler_opened.folder(self.ctx_topic.state_dir) / f"{token}.json"
        write_json(opened_path, {"request": "r1", "job_key": "om_owner:1", "topic_id": self.running.topic_id,
                                 "answer": {"ok": True, "data": {"topic_id": self.running.topic_id, "steered": True}}})
        with mock.patch.dict(os.environ, {projects.ENV: "1"}), \
                mock.patch.object(projects, "lead_topic_id", return_value=self.running.topic_id):
            pid = "p" * 16
            self.assertTrue(set_topic_project(self.ctx_topic.state_dir, self.running.topic_id, pid, projects.LEAD))
            projects.create(self.ctx_topic.state_dir,
                            projects.new_record(chat_id="oc_chat", name="回传修复", goal="修复", project_id=pid, now=1.0))
            projects.update(self.ctx_topic.state_dir, pid,
                            lambda rec: rec.update(lead_topic_id=self.running.topic_id, state=projects.PAUSED,
                                                   state_reason="wakes",
                                                   wakes={"count": 4, "streak": 4, "recent": [1.0]}))
            self.hand(f"main-{token}")
            self.ended()
            again, = self.others()
            saved = butler_opened.by_token(self.ctx_topic.state_dir, token)
            self.assertEqual((saved["requeued_job_id"], saved["requeued_message_id"]), (again.job_id, again.message_id))
            proj = projects.read_record(self.ctx_topic.state_dir, pid)
            self.assertEqual((proj["state"], proj["wakes"]["streak"]), (projects.ACTIVE, 0))
            self.assertFalse(butler_opened.record_requeued(self.ctx_topic.state_dir, "om_direct", 99, "requeue-x"))

    def test_requeue_persists_queued_state_before_post_enqueue_ledger_failure(self):
        self.hand("main-ledgerfail")
        with mock.patch("covey.app.steer.steer_receipts_flow.butler_opened.record_requeued",
                        side_effect=OSError("disk full")):
            self.ended()
        rec = read_delivery(self.path("main-ledgerfail"))
        self.assertEqual(rec["requeue_state"], "queued")
        self.assertIsNotNone(rec.get("requeued_job_id"))

    def test_web_supplement_requeue_preserves_source_op_on_job_and_history(self):
        import json
        from covey.core.jobs import find_job_record

        op_id = "op-web-requeue-1"
        mid = f"web-{op_id}"
        self.hand(mid)
        # Simulate history without the original web-<op_id> user row so _requeue writes the requeued user row itself.
        if self.ctx_topic.history_path.exists():
            self.ctx_topic.history_path.write_text("", encoding="utf-8")
        self.ended()
        again, = self.others()
        self.assertTrue(again.message_id.startswith("requeue-"))
        saved = find_job_record(self.ctx_topic.state_dir, again.message_id)
        self.assertEqual((saved or {}).get("source_op"), op_id)
        rows = [json.loads(line) for line in self.ctx_topic.history_path.read_text(encoding="utf-8").splitlines() if line]
        user_rows = [row for row in rows if row.get("role") == "user" and row.get("message_id") == again.message_id]
        self.assertEqual(len(user_rows), 1)
        self.assertEqual(user_rows[0].get("source_op"), op_id)


class LostNoticeTest(TopicFixture, unittest.TestCase):
    """app/steer/lost_notice.py: every way a supplement is lost says so through the one line, its place and words the same
    whichever way it was. Its words are the owner's: never at the top level of a chat others read."""

    PID = "b1c2d3e4f5a6"
    CHAT = "oc_chat"
    WORDS = "把漏掉的补跑完"
    # How it is lost: it may have arrived, the owner stopped its turn, it could not be queued, queuing it raised.
    MAYBE = ("uncertain", "maybe-queued")  # These two may run already.
    WAYS = ("uncertain", "stopped", "not-queued", "maybe-queued")

    def setUp(self):
        super().setUp()
        for name in (projects.ENV, butler.ENV):
            patcher = mock.patch.dict(os.environ, {name: "1"})
            patcher.start()
            self.addCleanup(patcher.stop)
        self.state = self.ctx.state_dir
        self.app.harness.context = self.ctx
        self.butler = butler.butler_topic_id(self.CHAT)
        self.lead = self.a_lead(self.CHAT, self.PID)
        self.sent = self.app.messenger.send_message = mock.Mock(return_value=True)

    def a_lead(self, chat, pid, **fields):
        lead = projects.lead_topic_id(chat, pid)
        write_topic(self.state, topic_id=lead, chat_id=chat, harness_id="claude", workdir=str(self.root),
                    workspace_name="unit", project=projects.project_field(pid, projects.LEAD))
        projects.create(self.state, projects.new_record(chat_id=chat, name="集成交付", goal="交付", project_id=pid, now=1.0))
        projects.update(self.state, pid, lambda record: record.update(lead_topic_id=lead, **fields))
        return lead

    def a_topic(self, root, chat=CHAT, **fields):
        topic = f"topic-{root or 'none'}-{chat}"
        write_topic(self.state, topic_id=topic, chat_id=chat, harness_id="claude", workdir=str(self.root),
                    workspace_name="unit", root_id=root, **fields)
        return topic

    def lost(self, topic, mid, how="uncertain", chat=CHAT, reply_to="", job=None):
        """The supplement ``mid`` of ``topic`` lost as ``how`` says, the way the Bridge loses one: [(where it was said, the
        line)]. ``reply_to``: what the turn's own context answers."""
        path = delivery_path(self.state, topic, mid)
        key = f"om_run_{how}:88"
        thread = butler.traits_at(self.state, topic, chat).has_thread
        save_delivery(path, {"schema_version": 1, "token": path.stem, "mid": mid, "topic_id": topic, "chat_id": chat,
                             "job_id": 88, "job_key": key, "status": "held", "shown": self.WORDS, "saved_at": time.time(),
                             "requeue": {"text": self.WORDS, "prompt": self.WORDS, **({"topic": True} if thread else {})}})
        upsert_job_record(self.state, key, topic_id=topic, chat_id=chat, status="done", **(job or {}))
        ctx = dataclasses.replace(self.ctx, topic_id=topic, reply_to_message_id=reply_to)
        turn = SimpleNamespace(job_id=88, topic_id=topic, chat_id=chat, message_id=key, timings={}, cancel_event=threading.Event())
        steering = self.app.steering
        raised = {"not-queued": ValueError("没有排上"), "maybe-queued": RuntimeError("写到一半")}.get(how)
        self.sent.reset_mock()
        with mock.patch("covey.app.steer.steering.background.start", side_effect=lambda _, fn, *a: fn(*a)), \
                mock.patch.object(steering, "_requeue", side_effect=raised), \
                mock.patch.object(steering, "_requeue_target_state", return_value=(ctx, "")):
            if how == "stopped":
                turn.cancel_event.set()
            steering.settle_steer(ctx, turn, mid, status="uncertain" if how == "uncertain" else "refused", error="没有送到")
        return [(call.kwargs.get("reply_to_message_id"), call.args[2]) for call in self.sent.call_args_list]

    def test_the_butlers_and_a_leads_from_the_page_are_said_at_the_top_level_by_name(self):
        for topic, who in ((self.lead, "专项「集成交付」负责人"), (self.butler, "管家")):
            for how in self.WAYS:
                for mid in ("web-op-99", "edit-web-99", "edit-web-op-99-1796458598020", "requeue-1f2e", "main-abc"):
                    with self.subTest(who=who, how=how, mid=mid):
                        (where, line), = self.lost(topic, mid, how, reply_to="om_older")
                        self.assertEqual(where, "")  # Never under the older message its turn answers.
                        self.assertTrue(line.startswith(f"{who}有一条补充"), line)
                        self.assertIn(f"（「{self.WORDS}」）", line)

    def test_one_he_sent_in_feishu_is_said_under_that_message(self):
        for topic in (self.lead, self.butler):
            for how in self.WAYS:
                for mid in ("om_his", "edit-om_his-1796458598020"):
                    with self.subTest(how=how, mid=mid):
                        (where, line), = self.lost(topic, mid, how, reply_to="om_older")
                        self.assertEqual(where, "om_his")
                        self.assertTrue(line.startswith("这条补充"), line)

    def test_a_topics_is_said_in_its_thread(self):
        topic = self.a_topic("om_root")
        for how in self.WAYS:
            for reply_to in ("om_root", "", "web-topic-root"):  # The turn's context lost it: its topic.json still has it.
                with self.subTest(how=how, reply_to=reply_to):
                    (where, line), = self.lost(topic, "web-op-1", how, reply_to=reply_to)
                    self.assertEqual(where, "om_root")
                    self.assertTrue(line.startswith("有一条补充"), line)

    def test_with_no_real_message_of_its_thread_nothing_reaches_the_groups_top_level(self):
        team = "oc_team_group"
        for root in ("", "web-topic-root"):
            topic = self.a_topic(root, team)
            for how in self.WAYS:
                for reply_to in ("", root):
                    with self.subTest(root=root, how=how, reply_to=reply_to):
                        self.assertEqual(self.lost(topic, "web-op-1", how, chat=team, reply_to=reply_to), [])

    def test_a_coordinators_is_never_said_at_the_top_level_of_a_chat_others_read(self):
        team = "oc_team_group"
        save_space(self.state, team, "team")
        lead = self.a_lead(team, "c1c2c3c4c5c6")
        for how in self.WAYS:
            with self.subTest(how=how):
                self.assertEqual(self.lost(lead, "web-op-1", how, chat=team), [])
                self.assertEqual([where for where, _ in self.lost(lead, "om_his", how, chat=team)], ["om_his"])

    def test_a_lead_whose_project_is_over_or_gone_says_nothing(self):
        for number, fields in enumerate(({"state": projects.DONE}, {"state": projects.CANCELLED, "state_reason": projects.DOWNGRADED},
                                         {"state": projects.CANCELLED, "state_reason": projects.MERGED})):
            lead = self.a_lead(self.CHAT, f"d1d2d3d4d5d{number}", **fields)
            for how in self.WAYS:
                with self.subTest(fields=fields, how=how):
                    self.assertEqual(self.lost(lead, "web-op-1", how), [])
        gone = projects.lead_topic_id(self.CHAT, "e1e2e3e4e5e6")
        write_topic(self.state, topic_id=gone, chat_id=self.CHAT, project=projects.project_field("e1e2e3e4e5e6", projects.LEAD))
        self.assertEqual([line for how in self.WAYS for line in self.lost(gone, "web-op-1", how)], [])

    def test_a_lead_with_no_name_is_called_the_projects_lead(self):
        projects.update(self.state, self.PID, lambda record: record.update(name=" "))
        (_, line), = self.lost(self.lead, "web-op-1")
        self.assertTrue(line.startswith("专项负责人有一条补充"), line)

    def test_nothing_is_said_where_nobody_reads_it(self):
        helper = collab.channel_id("c1", "helper-1")
        write_topic(self.state, topic_id=helper, chat_id=self.CHAT, root_id="om_root")
        contact = self.a_topic("om_contact", proxy={"contact": "ou_friend"})
        page = self.a_topic("om_page")
        for how in self.WAYS:
            with self.subTest(how=how):
                self.assertEqual(self.lost(helper, "web-op-1", how), [])
                self.assertEqual(self.lost(contact, "web-op-1", how, reply_to="om_contact"), [])  # The contact would read it.
                self.assertEqual(self.lost(page, "web-op-1", how, reply_to="om_page", job={"web_reply": "page"}), [])
                with mock.patch.dict(os.environ, {projects.ENV: "0"}):  # The lead is sealed (core/butler.py LEAD_SEALED).
                    self.assertEqual(self.lost(self.lead, "web-op-1", how), [])
                with mock.patch.dict(os.environ, {butler.ENV: "0"}):
                    self.assertEqual(self.lost(self.lead, "web-op-1", how) + self.lost(self.butler, "web-op-1", how), [])
                with mock.patch.object(self.app.runtime.access, "feishu_deliverable", return_value=False):  # The page's alone.
                    self.assertEqual(self.lost(self.lead, "web-op-1", how) + self.lost(self.butler, "web-op-1", how), [])

    def test_one_that_may_run_already_is_not_asked_for_again_outright(self):
        """A second copy of what may have arrived, or may be queued, would run twice."""
        topic = self.a_topic("om_root")
        for how in self.WAYS:
            for where, mid in ((topic, "web-op-1"), (self.lead, "web-op-1"), (self.butler, "web-op-1"), (self.butler, "om_his"),
                               (self.lead, "om_his")):
                with self.subTest(how=how, where=where, mid=mid):
                    (_, line), = self.lost(where, mid, how)
                    self.assertEqual("没看到回应的话" in line, how in self.MAYBE, line)

    def test_two_topics_that_lost_one_edit_each_say_so(self):
        keys = set()
        for root in ("om_one", "om_two"):
            self.lost(self.a_topic(root), "edit-om_his-1796458598020")
            keys.add(self.sent.call_args.args[3])
        self.assertEqual(len(keys), 2)  # One message id, passed on to both (app/steer/source_watch.py).


if __name__ == "__main__":
    unittest.main()
