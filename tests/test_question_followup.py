"""What follows an answer, and messages held while questions wait.

The answer saved before the click's ack with the continuation in the follow-up lane, held
notes (card, buttons, a click during the follow-up), a restart during the follow-up and
resuming from a saved answer.
"""

from __future__ import annotations

import json
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from support.cards import text_of
from support.world import TopicFixture, acknowledging_lanes, wait_for

from covey.app.questions.questions import recover_question_delivery
from covey.app.card_lanes import CardLanes
from covey.cards.held_note import ANSWER_REQUIRED, note_card
from covey.app.answers import SKIPPED, TITLE_CHARS, UNANSWERED_NOTE
from covey.cards.question_cards import SKIP_ALL_KIND, question_element
from covey.core.jobs import upsert_job_record
from covey.core.state import write_private_text


class HeldNoteCardLookTest(unittest.TestCase):
    """P4 of the UI review: a held note says what it waits for; sending it as feedback comes first."""

    def test_a_held_note_names_the_questions_it_waits_for_and_offers_feedback_first(self):
        # T182: the note did not say it waited for #1106's two questions; the owner sent it again 18 min later.
        from covey.app.questions.held_notes import waiting_for
        from covey.cards.held_note import FEEDBACK_LABEL
        asked = time.mktime(time.localtime()[:3] + (20, 24, 0, 0, 0, -1))
        pending = [{"job_id": 1106, "created_at": asked, "questions": [{}, {}]},
                   {"job_id": 1106, "created_at": asked + 60, "questions": [{}]},
                   {"job_id": 1084, "created_at": asked, "questions": [{}]}]
        note = {"token": "n" * 32, "topic_id": "t", "status": "held", "text": "感觉意思不大",
                "waiting": waiting_for(pending)}
        card = note_card(note)
        self.assertEqual(card["body"]["elements"][0]["content"],
                         "**这条消息还没发给模型**：20:24 的 3 道题、20:24 的提问还没答，提交回答时会一起带上")  # No task numbers (T666).
        # What its buttons do: one grey line under them that opens on it, not a line between the note and the buttons.
        from covey.cards.held_note import ANSWER_GIST, ANSWER_REQUIRED
        help_line = card["body"]["elements"][-1]
        self.assertEqual((help_line["tag"], help_line["element_id"]), ("collapsible_panel", "note_help"))
        self.assertEqual(help_line["header"]["title"]["content"], f"<font color='grey'>{ANSWER_GIST}</font>")
        self.assertEqual(help_line["elements"][0]["content"], ANSWER_REQUIRED)
        self.assertEqual(card["body"]["elements"][1]["element_id"], "note_text")  # 查看内容, a grey line too.
        row = card["body"]["elements"][-2]  # The buttons, right above that line.
        self.assertEqual(row["flex_mode"], "flow")  # Wraps in the side panel instead of cutting the labels.
        buttons = [c["elements"][0] for c in row["columns"]]
        self.assertEqual([(b["text"]["content"], b["value"]["verb"], b["type"]) for b in buttons],
                         [(FEEDBACK_LABEL, "feedback", "primary"), ("留作下一轮", "next", "default"),
                          ("撤回", "withdraw", "default")])
        self.assertEqual({b["value"]["kind"] for b in buttons}, {"bridge_note"})
        later = note_card({**note, "status": "next_round"})
        self.assertIn("↪ **留作下一轮**：20:24 的 3 道题、20:24 的提问回答后单独排队执行", text_of(later))
        self.assertEqual([c["elements"][0]["value"]["verb"] for c in later["body"]["elements"][-2]["columns"]],
                         ["feedback", "attach", "withdraw"])
        # A note held before it kept what it waits for.
        self.assertIn("话题里的问题还没答", text_of(note_card({k: v for k, v in note.items() if k != "waiting"})))


class AnswerFollowUpFixture(TopicFixture):
    """A finished task's question, answered by clicks through card lanes."""

    def setUp(self):
        super().setUp()
        self.receive("om_q", "task")
        job = self.app.runtime.jobs.queue.get_nowait()
        self.app.runtime.unregister_reply_job(job)
        self.ctx_topic = self.topic("om_q")
        upsert_job_record(self.ctx_topic.state_dir, job.message_id, status="waiting_user", model="m", effort="e")
        self.token = "c" * 16
        self.path = self.ctx_topic.state_dir / "questions" / (self.token + ".json")
        self.path.parent.mkdir(parents=True)
        self.path.write_text(json.dumps({
            "token": self.token, "job_id": job.job_id, "topic_id": job.topic_id, "chat_id": "oc_chat",
            "status": "pending", "blocking": True, "request_id": "r", "created_at": 1,
            "questions": [{"id": "q", "question": "范围？", "header": "范围", "options": []}]}))
        patcher = mock.patch("covey.core.model_settings.strict_recorded_model_settings", return_value=("m", "e"))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.painted = []
        self.app.questions.paint_question_state = lambda ctx, record: self.painted.append(record["status"])
        self.shutdown = threading.Event()
        self.addCleanup(self.shutdown.set)
        self.lane_logs = []
        self.lanes = CardLanes(self.app.handle_card_action_event, lambda event, ctx: "topic:q", self.lane_logs.append,
                               self.shutdown)

    def click(self, event_id):
        self.lanes.submit({"operator_id": "ou_user", "chat_id": "oc_chat", "event_id": event_id, "action_value": {
            "kind": "bridge_question", "topic_id": self.ctx_topic.topic_id, "token": self.token},
            "form_value": {"answer_0": "全部"}}, self.ctx_topic)

    def said(self):
        return [c.args[2] for c in self.app.messenger.send_message.call_args_list]

    def wait(self, predicate):
        end = time.monotonic() + 5
        while time.monotonic() < end and not predicate():
            time.sleep(0.01)
        self.assertTrue(predicate())

    def record(self):
        return json.loads(self.path.read_text())


class AnswerFollowUpTest(AnswerFollowUpFixture, unittest.TestCase):
    """A 提交回答 click for a finished task is acknowledged once the answer is saved and its card
    says so; the continuation task's card follows in the topic's follow-up lane (S19 review item 6:
    the click waited ~3.4 s for that card)."""

    def test_the_answer_is_saved_before_the_ack_and_a_repeat_click_meanwhile_is_refused(self):
        queuing, release, seen = threading.Event(), threading.Event(), []

        def enqueue(*args, **kwargs):
            seen.append(self.record()["status"])
            queuing.set()
            release.wait(5)
            return SimpleNamespace(job_id=91)
        self.app.questions.enqueue_continuation = mock.Mock(side_effect=enqueue)
        self.click("first")
        self.assertTrue(queuing.wait(5))
        try:
            saved = self.record()
            self.assertEqual((saved["status"], saved["answers"]["q"]["answers"]), ("submitting", ["全部"]))
            self.assertNotIn("answered", self.painted)  # Not before its continuation is queued.
            self.click("again")  # Handled while the continuation is still being queued.
            self.wait(lambda: any("正在创建后续任务" in text for text in self.said()))
        finally:
            release.set()
        self.wait(lambda: self.record()["status"] == "answered")
        self.assertEqual((self.record()["continuation_job_id"], self.record()["delivery_state"]), (91, "queued"))
        self.assertEqual(self.app.questions.enqueue_continuation.call_count, 1)
        self.assertEqual(seen, ["submitting"])
        self.wait(lambda: not self.lanes.lanes)
        self.assertEqual(self.painted[-1], "answered")
        self.wait(lambda: any(line.startswith("card follow-up kind=bridge_question") for line in self.lane_logs))

    def test_the_card_says_the_answer_is_saved_while_its_continuation_is_still_being_queued(self):
        """Before the continuation is queued the answered task's record turns continued, a write in the jobs folder that
        waited 33 s on a busy network disk (2026-12-12), and the card stayed as clicked all that time: it is painted right
        after the ack now, beside the continuation, and once more when the continuation is queued."""
        queuing, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def enqueue(*args, **kwargs):
            queuing.set()
            release.wait(5)
            return SimpleNamespace(job_id=93)
        self.app.questions.enqueue_continuation = mock.Mock(side_effect=enqueue)
        self.click("first")
        self.assertTrue(queuing.wait(5))
        self.wait(lambda: self.painted == ["submitting"])
        self.assertEqual(self.record()["status"], "submitting")
        release.set()
        self.wait(lambda: self.painted == ["submitting", "answered"])
        self.assertEqual(self.app.questions.enqueue_continuation.call_count, 1)

    def test_a_continuation_that_cannot_be_queued_is_unconfirmed_and_told(self):
        self.app.questions.enqueue_continuation = mock.Mock(return_value=None)
        self.click("first")
        self.wait(lambda: self.record()["status"] == "uncertain")
        self.wait(lambda: any(text.startswith("提交回答没办成：回答已保存，但后续任务未能入队") for text in self.said()))
        self.click("again")
        self.wait(lambda: any("送达状态未确认" in text for text in self.said()))
        self.assertEqual(self.app.questions.enqueue_continuation.call_count, 1)


class SkipAllFollowUpTest(AnswerFollowUpFixture, unittest.TestCase):
    def test_the_follow_up_is_titled_by_the_supplement(self):
        # T191 #1183 read "/workspace 键 → 不回答" over the owner's new instruction.
        self.app.questions.enqueue_continuation = mock.Mock(return_value=SimpleNamespace(job_id=92))
        self.lanes.submit({"operator_id": "ou_user", "chat_id": "oc_chat", "event_id": "skip", "action_value": {
            "kind": SKIP_ALL_KIND, "topic_id": self.ctx_topic.topic_id, "token": self.token},
            "form_value": {"answer_0": "全部", "supplement": "你帮我整理到一个飞书文档里，我好去跟季谦同步一下"}},
            self.ctx_topic)
        self.wait(lambda: self.record()["status"] == "answered")
        call = self.app.questions.enqueue_continuation.call_args
        self.assertEqual(call.kwargs["title"], "补充：你帮我整理到一个飞书文档里，我好去跟季谦同步一下")
        self.assertIn("范围？\n" + SKIPPED, call.args[1])
        self.assertIn("用户" + UNANSWERED_NOTE + "\n你帮我整理到一个飞书文档里", call.args[1])


class HeldNoteFixture(AnswerFollowUpFixture):
    """The finished task's question has two parts, and a message sent meanwhile is held."""

    def setUp(self):
        super().setUp()
        self.backend.declare(questions=True, steering=True)
        record = self.record()
        record["questions"].append({"id": "q2", "question": "顺序？", "header": "顺序", "options": []})
        self.path.write_text(json.dumps(record))  # Two questions: a message sent now is held.
        self.app.messenger.publish_card = mock.Mock(side_effect=lambda *a, on_sent=None, **k: (
            on_sent and on_sent("note-card"), True)[-1])
        self.app.cards.repaint_browse_card = mock.Mock(return_value=True)
        self.app.interaction.interactive_command(self.ctx_topic, "另外记得看日志", "oc_chat", "m1")
        self.note_token = self.note()["token"]
        self.enqueued = []

    def note(self):
        note, = (json.loads(p.read_text()) for p in (self.ctx_topic.state_dir / "held-notes").glob("*.json"))
        return note

    def answer(self):
        self.lanes.submit({"operator_id": "ou_user", "chat_id": "oc_chat", "event_id": "first", "action_value": {
            "kind": "bridge_question", "topic_id": self.ctx_topic.topic_id, "token": self.token},
            "form_value": {"answer_0": "全部", "answer_1": "按建议"}}, self.ctx_topic)

    def note_click(self, verb):
        self.lanes.submit({"operator_id": "ou_user", "chat_id": "oc_chat", "event_id": "note-" + verb, "action_value": {
            "kind": "bridge_note", "topic_id": self.ctx_topic.topic_id, "token": self.note_token, "verb": verb}},
            self.ctx_topic)

    def hold_enqueue(self):
        """Each continuation is recorded; the answer's waits in enqueue until the returned event is set."""
        queuing, release = threading.Event(), threading.Event()

        def enqueue(ctx, text, chat, mid, *args, **kwargs):
            self.enqueued.append((mid, "另外记得看日志" in text))
            if mid.startswith("answer-"):
                queuing.set()
                release.wait(30)  # Set by the test, or at its cleanup.
            return SimpleNamespace(job_id=90 + len(self.enqueued))
        self.app.questions.enqueue_continuation = mock.Mock(side_effect=enqueue)
        self.addCleanup(release.set)
        return queuing, release

    def hold_follow_up(self):
        """The answer's follow-up waits before it starts until the returned event is set."""
        _, release = self.hold_enqueue()
        release.set()
        started, go = threading.Event(), threading.Event()
        real = self.app.questions._queue_continuation

        def held(*args, **kwargs):
            started.set()
            go.wait(30)
            return real(*args, **kwargs)
        self.app.questions._queue_continuation = held
        self.addCleanup(go.set)
        return started, go

    def settled(self):
        self.wait(lambda: self.record()["status"] == "answered")
        self.wait(lambda: not self.lanes.lanes)


class HeldNoteDuringFollowUpTest(HeldNoteFixture, unittest.TestCase):
    """S21 review item 1 (regression of ffb60a0): a click on a held note between the 提交回答 ack and
    its follow-up sent the note twice (留作下一轮 queued it while the follow-up carried it too) or after
    it was withdrawn. A held note now goes out once or not at all, whatever the interleaving."""

    def test_next_round_while_the_answer_is_queued_sends_the_note_once_with_it(self):
        queuing, release = self.hold_enqueue()
        self.answer()
        self.assertTrue(queuing.wait(5))
        self.note_click("next")  # The follow-up has taken the note: the click shows that.
        self.wait(lambda: self.app.cards.repaint_browse_card.called)
        self.assertEqual(self.note()["status"], "attached")
        release.set()
        self.settled()
        self.assertEqual(self.enqueued, [("answer-" + self.token, True)])
        self.wait(lambda: self.note().get("job_id") == 91)
        self.assertEqual(self.note()["status"], "attached")

    def test_withdraw_while_the_answer_is_queued_is_refused_by_showing_the_note_sent(self):
        queuing, release = self.hold_enqueue()
        self.answer()
        self.assertTrue(queuing.wait(5))
        self.note_click("withdraw")
        self.wait(lambda: self.app.cards.repaint_browse_card.called)
        self.assertEqual(self.note()["status"], "attached")  # Never "withdrawn" for a note that is going.
        self.assertIn("已随回答一起发送", text_of(self.app.cards.repaint_browse_card.call_args.args[4]))
        release.set()
        self.settled()
        self.assertEqual(self.enqueued, [("answer-" + self.token, True)])

    def test_next_round_before_the_follow_up_runs_the_note_once_after_the_answer(self):
        started, go = self.hold_follow_up()
        self.answer()
        self.assertTrue(started.wait(5))
        self.note_click("next")
        self.wait(lambda: self.note()["status"] == "next_round")  # The answer is in flight: not queued yet.
        self.assertEqual(self.enqueued, [])
        go.set()
        self.settled()
        self.wait(lambda: self.note()["status"] == "queued")
        self.assertEqual(self.enqueued, [("answer-" + self.token, False), ("note-" + self.note_token, True)])
        self.assertEqual(self.note()["job_id"], 92)

    def test_withdraw_before_the_follow_up_keeps_the_note_out_of_the_answer(self):
        started, go = self.hold_follow_up()
        self.answer()
        self.assertTrue(started.wait(5))
        self.note_click("withdraw")
        self.wait(lambda: self.note()["status"] == "withdrawn")
        go.set()
        self.settled()
        self.assertEqual(self.enqueued, [("answer-" + self.token, False)])
        self.assertEqual(self.note()["status"], "withdrawn")

    def test_feedback_from_a_note_while_an_answer_is_sent_is_refused(self):
        started, go = self.hold_follow_up()
        self.answer()
        self.assertTrue(started.wait(5))
        self.note_click("feedback")
        self.wait(lambda: any("回答正在发送，稍后再操作这条补充" in text for text in self.said()))
        go.set()
        self.settled()
        self.assertEqual(self.enqueued, [("answer-" + self.token, True)])

    def test_a_note_taken_by_an_unconfirmed_answer_stops_offering_withdraw(self):
        self.app.questions.enqueue_continuation = mock.Mock(side_effect=OSError("disk"))
        self.answer()
        self.wait(lambda: self.record()["status"] == "uncertain")
        self.wait(lambda: self.app.cards.repaint_browse_card.called)
        card = self.app.cards.repaint_browse_card.call_args.args[4]
        self.assertIn("送达状态见问题卡片", text_of(card))
        self.assertNotIn("撤回", json.dumps(card, ensure_ascii=False))
        self.note_click("withdraw")  # Too late to take back what may have gone.
        self.wait(lambda: self.app.cards.repaint_browse_card.call_count >= 2)
        self.assertEqual(self.note()["status"], "attached")


class RestartDuringFollowUpTest(HeldNoteFixture, unittest.TestCase):
    """S21 review item 3: a restart between the 提交回答 ack and its follow-up left 正在发送 on the
    question card, with no task behind it. Startup repaints what the record says now."""

    def submitting(self):
        record = self.record()
        record.update(status="submitting", answers={"q": {"answers": ["全部"]}, "q2": {"answers": ["按建议"]}})
        write_private_text(self.path, json.dumps(record))

    def test_a_restart_before_the_continuation_shows_the_answer_unconfirmed(self):
        self.submitting()
        self.app.questions.notes.change_note(self.ctx_topic, self.note_token, status="attached", answer_token=self.token)
        recover_question_delivery(self.ctx_topic, [self.app.questions], self.app.runtime.log)
        self.assertEqual((self.record()["status"], self.painted), ("uncertain", ["uncertain"]))
        shown = json.dumps(question_element(self.record()), ensure_ascii=False)
        self.assertIn("送达未确认，请先核查，不会自动重复发送", shown)
        self.assertIn("检查并继续", shown)
        card = self.app.cards.repaint_browse_card.call_args.args[4]  # The note it took says so too.
        self.assertIn("送达状态见问题卡片", text_of(card))
        self.assertNotIn("撤回", json.dumps(card, ensure_ascii=False))

    def test_a_restart_after_the_continuation_was_queued_shows_it(self):
        self.submitting()
        upsert_job_record(self.ctx_topic.state_dir, "answer-" + self.token, job_id=95, message_id="answer-" + self.token,
                          topic_id=self.ctx_topic.topic_id, chat_id="oc_chat", status="queued")
        recover_question_delivery(self.ctx_topic, [self.app.questions], self.app.runtime.log)
        self.assertEqual((self.record()["status"], self.record()["continuation_job_id"]), ("answered", 95))
        self.assertEqual(self.painted, ["answered"])

    def test_records_settled_before_the_restart_are_not_repainted(self):
        recover_question_delivery(self.ctx_topic, [self.app.questions], self.app.runtime.log)
        self.assertEqual(self.painted, [])


class ResumeSavedAnswerTest(HeldNoteFixture, unittest.TestCase):
    """检查并继续 on an answer whose continuation is unconfirmed."""

    def resume(self):
        action = {"kind": "bridge_question_resume", "topic_id": self.ctx_topic.topic_id, "token": self.token}
        self.app.interaction.interaction_action(self.ctx_topic, {"chat_id": "oc_chat", "action_value": action,
                                                                 "event_id": "recover"})

    def test_a_note_taken_by_an_answer_that_queued_nothing_goes_with_its_resubmission(self):
        texts = []

        def enqueue(ctx, text, chat, mid, *args, **kwargs):
            texts.append(text)
            return None if len(texts) == 1 else SimpleNamespace(job_id=95)  # 1st: the model setting unconfirmed.
        self.app.questions.enqueue_continuation = mock.Mock(side_effect=enqueue)
        self.answer()
        self.wait(lambda: self.record()["status"] == "uncertain")
        self.wait(lambda: not self.lanes.lanes)
        self.assertEqual((self.note()["status"], self.note().get("job_id")), ("attached", None))
        self.assertIn("另外记得看日志", texts[0])
        self.resume()  # The owner fixed the model setting.
        self.wait(lambda: self.record()["status"] == "answered")
        self.assertEqual(len(texts), 2)
        self.assertIn("另外记得看日志", texts[1])  # The note went with the only continuation queued.
        self.assertEqual(self.note().get("job_id"), 95)

    def test_an_answer_whose_continuation_was_queued_after_all_is_not_queued_again(self):
        """The task runner stopped waiting for the Bridge's receipt, but the Bridge did queue it."""
        record = self.record()
        record.update(status="uncertain", answers={"q": {"answers": ["全部"]}, "q2": {"answers": ["按建议"]}})
        write_private_text(self.path, json.dumps(record))
        self.app.questions.notes.change_note(self.ctx_topic, self.note_token, status="attached", answer_token=self.token)
        upsert_job_record(self.ctx_topic.state_dir, "answer-" + self.token, job_id=95, message_id="answer-" + self.token,
                          topic_id=self.ctx_topic.topic_id, chat_id="oc_chat", status="queued")
        self.app.questions.enqueue_continuation = mock.Mock()
        self.resume()
        self.app.questions.enqueue_continuation.assert_not_called()
        self.assertEqual((self.record()["status"], self.record()["continuation_job_id"]), ("answered", 95))
        self.assertEqual(self.painted[-1], "answered")
        self.assertEqual(self.note().get("job_id"), 95)


class HeldNoteTest(TopicFixture, unittest.TestCase):
    """A message sent while several questions wait goes with the first answer, or after it."""

    def setUp(self):
        super().setUp()
        self.receive("om_q", "task")
        job = self.app.runtime.jobs.queue.get_nowait()
        self.job_id = job.job_id
        self.ctx_topic = self.topic("om_q")
        upsert_job_record(self.ctx_topic.state_dir, job.message_id, status="waiting_user", model="m", effort="e")
        folder = self.ctx_topic.state_dir / "questions"
        folder.mkdir(parents=True)
        self.tokens = []
        for i, question in enumerate(("范围？", "顺序？")):
            token = f"{i:x}" * 16
            self.tokens.append(token)
            (folder / (token + ".json")).write_text(json.dumps({
                "token": token, "job_id": job.job_id, "topic_id": job.topic_id, "chat_id": "oc_chat",
                "status": "pending", "blocking": True, "request_id": f"r{i}", "created_at": i,
                "questions": [{"id": "q", "question": question, "header": question, "options": []}]}))
        self.cards = []
        self.app.messenger.publish_card = mock.Mock(side_effect=lambda *a, on_sent=None, **k: (
            self.cards.append(a[3]), on_sent and on_sent(f"note-card-{len(self.cards)}"), True)[-1])
        self.app.cards.repaint_browse_card = mock.Mock(return_value=True)
        self.app.questions.enqueue_continuation = mock.Mock(side_effect=lambda *a, **k: SimpleNamespace(job_id=90 + len(
            self.app.questions.enqueue_continuation.call_args_list)))
        patcher = mock.patch("covey.core.model_settings.strict_recorded_model_settings", return_value=("m", "e"))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.backend.declare(questions=True, steering=True)

    def say(self, mid, text):
        self.app.interaction.interactive_command(self.ctx_topic, text, "oc_chat", mid)

    def answer(self, index, text):
        self.app.questions.submit_answer(self.ctx_topic, "oc_chat", self.tokens[index], {"answer_0": text}, f"answer-{index}")

    def notes(self):
        return {r["message_id"]: r for r in (json.loads(p.read_text()) for p in
                                             (self.ctx_topic.state_dir / "held-notes").glob("*.json"))}

    def test_a_held_message_goes_with_the_first_answer_and_a_next_round_one_after_the_last(self):
        self.say("m1", "另外记得看日志")
        self.say("m2", "下一轮再做性能对比")
        self.assertIn("这条消息还没发给模型", text_of(self.cards[-1]))
        self.assertIn(ANSWER_REQUIRED, text_of(self.cards[-1]))
        self.assertTrue(self.app.runtime.jobs.queue.empty())
        token = self.notes()["m2"]["token"]
        self.app.interaction.interaction_action(self.ctx_topic, {"chat_id": "oc_chat", "event_id": "next", "action_value": {
            "kind": "bridge_note", "topic_id": self.ctx_topic.topic_id, "token": token, "verb": "next"}})
        self.assertEqual({k: v["status"] for k, v in self.notes().items()}, {"m1": "held", "m2": "next_round"})
        self.answer(0, "全部")
        text = self.app.questions.enqueue_continuation.call_args.args[1]
        self.assertIn("全部", text)
        self.assertIn("用户另外补充：\n另外记得看日志", text)
        self.assertNotIn("性能对比", text)
        self.assertEqual(self.app.questions.enqueue_continuation.call_args.kwargs["title"], "范围？ → 全部")
        self.assertEqual(self.notes()["m1"]["status"], "attached")
        self.assertEqual(self.notes()["m2"]["status"], "next_round")  # A question still waits.
        self.answer(1, "按建议")
        calls = self.app.questions.enqueue_continuation.call_args_list
        self.assertIn("按建议", calls[-2].args[1])
        self.assertEqual(calls[-1].args[1:4], ("下一轮再做性能对比", "oc_chat", "note-" + token))  # Queued after it.
        self.assertEqual(self.notes()["m2"]["status"], "queued")

    def test_failed_note_card_keeps_the_form_requirement_in_the_text_fallback(self):
        self.app.messenger.publish_card = mock.Mock(return_value=False)
        self.say("m1", "都按建议")
        text = self.app.messenger.send_message.call_args.args[2]
        self.assertIn("这条消息还没发给模型", text)
        self.assertIn(ANSWER_REQUIRED, text)
        self.app.questions.enqueue_continuation.assert_not_called()
        self.assertEqual(self.notes()["m1"]["status"], "held")

    def test_feedback_selects_one_question_group_and_preserves_the_full_message(self):
        text = "问题前提不对\n" * 180
        self.say("m1", text)
        note = self.notes()["m1"]
        action = {"token": note["token"], "verb": "feedback"}
        self.app.questions.note_action(self.ctx_topic, "oc_chat", action, "choose-question")
        self.app.questions.enqueue_continuation.assert_not_called()
        card = self.cards[-1]
        self.assertIn("请选择要反馈的一组问题", text_of(card))
        buttons = [e for e in card["body"]["elements"] if e["tag"] == "button"]
        self.assertEqual(len(buttons), 2)
        target = buttons[1]["behaviors"][0]["value"]
        self.app.questions.note_action(self.ctx_topic, "oc_chat", target, "submit-feedback")
        self.app.questions.enqueue_continuation.assert_called_once()
        call = self.app.questions.enqueue_continuation.call_args
        self.assertIn(text.strip(), call.args[1])
        self.assertIn("不表示同意或授权", call.args[1])
        self.assertTrue(call.kwargs["title"].startswith("问题反馈：问题前提不对"))  # The card title stays short.
        self.assertLessEqual(len(call.kwargs["title"]), TITLE_CHARS)
        records = [json.loads((self.ctx_topic.state_dir / "questions" / (token + ".json")).read_text())
                   for token in self.tokens]
        self.assertEqual([r["status"] for r in records], ["pending", "answered"])
        self.assertEqual(records[1]["response_kind"], "feedback")
        self.assertEqual(self.notes()["m1"]["response_kind"], "feedback")

    def test_next_round_note_changed_to_feedback_is_not_queued_again(self):
        self.say("m1", "这些问题不需要回答")
        note = self.notes()["m1"]
        self.app.questions.notes.update_note(self.ctx_topic, note["token"], status="next_round")
        self.app.questions.note_action(self.ctx_topic, "oc_chat", {
            "token": note["token"], "verb": "feedback", "question_token": self.tokens[0]}, "feedback")
        self.assertEqual(self.notes()["m1"]["status"], "attached")
        self.answer(1, "先检查")
        self.assertEqual(self.app.questions.enqueue_continuation.call_count, 2)  # Feedback and the remaining answer.

    def test_a_live_answer_carries_the_note_so_the_model_replies_once(self):
        # #262: the note used to follow a native answer as a supplement, and Claude answered twice.
        control = SimpleNamespace(answer=mock.Mock(), steer=mock.Mock(), user_requests={"r0", "r1"},
                                  control_lock=threading.RLock())
        checkpoint = self.root / "cp.json"
        checkpoint.write_text("{}")
        live = mock.MagicMock(job_id=self.job_id, topic_id=self.ctx_topic.topic_id, chat_id="oc_chat",
                              backend_control=control, cancel_event=threading.Event(), checkpoint_path=str(checkpoint))
        self.app.runtime.jobs.live_job = mock.Mock(return_value=live)
        self.say("m1", "另外记得看日志")
        self.answer(0, "全部")
        control.answer.assert_called_once_with("r0", {"q": {"answers": ["全部", "另外补充：另外记得看日志"]}})
        control.steer.assert_not_called()
        self.app.questions.enqueue_continuation.assert_not_called()
        self.assertEqual(self.notes()["m1"]["status"], "attached")
        self.assertIn("已随回答一起提交", text_of(self.app.cards.repaint_browse_card.call_args.args[4]))

    def test_a_missing_answer_shows_on_one_card_that_turns_into_the_success(self):
        def press(event_id, fields):
            self.app.interaction.interaction_action(self.ctx_topic, {"chat_id": "oc_chat", "event_id": event_id, "message_id": "",
                "action_value": {"kind": "bridge_question", "topic_id": self.ctx_topic.topic_id, "token": self.tokens[0]},
                "form_value": fields})
        press("e1", {})
        self.assertIn("回答还没提交", text_of(self.cards[-1]))
        self.assertIn("还有 1 题没回答：范围？", text_of(self.cards[-1]))
        published = len(self.cards)
        press("e2", {"answer_0": ""})  # Still missing: the same card is repainted, no second one.
        self.assertEqual(len(self.cards), published)
        source = self.app.cards.repaint_browse_card.call_args.args[3]
        self.assertEqual(source, f"note-card-{published}")
        press("e3", {"answer_0": "全部"})
        self.assertEqual(self.app.cards.repaint_browse_card.call_args.args[3], source)
        done = text_of(self.app.cards.repaint_browse_card.call_args.args[4])
        self.assertIn("✓ **回答已提交**", done)
        self.assertNotIn("漏答", done)  # The earlier refusal may have been a conflict, not a missing answer.
        sent = " ".join(str(c) for c in self.app.messenger.send_message.call_args_list)
        self.assertNotIn("没回答", sent)  # No stray error text left behind.

    def test_withdrawn_notes_are_never_sent(self):
        self.say("m1", "算了")
        token = self.notes()["m1"]["token"]
        self.app.interaction.interaction_action(self.ctx_topic, {"chat_id": "oc_chat", "event_id": "w", "action_value": {
            "kind": "bridge_note", "topic_id": self.ctx_topic.topic_id, "token": token, "verb": "withdraw"}})
        self.answer(0, "全部")
        self.assertNotIn("算了", self.app.questions.enqueue_continuation.call_args.args[1])
        self.assertEqual(self.notes()["m1"]["status"], "withdrawn")

    def test_next_round_with_nothing_left_to_answer_is_acknowledged_before_its_task_card(self):
        # REVIEW2 item 9: the note's task card was made inside the click (1.8 s).
        self.say("m1", "下一轮再做性能对比")
        for token in self.tokens:  # Both were answered since: nothing is left to answer.
            path = self.ctx_topic.state_dir / "questions" / (token + ".json")
            write_private_text(path, json.dumps({**json.loads(path.read_text()), "status": "answered"}))
        queuing, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        self.app.questions.enqueue_continuation = mock.Mock(side_effect=lambda *a, **k: (
            queuing.set(), release.wait(30), SimpleNamespace(job_id=95))[-1])
        lanes, acknowledged = acknowledging_lanes(self, self.app.handle_card_action_event)
        lanes.submit({"operator_id": "ou_user", "chat_id": "oc_chat", "event_id": "next", "action_value": {
            "kind": "bridge_note", "topic_id": self.ctx_topic.topic_id, "token": self.notes()["m1"]["token"],
            "verb": "next"}}, self.ctx_topic)
        self.assertTrue(queuing.wait(5))
        wait_for(self, lambda: acknowledged == ["next"])
        self.assertEqual(self.notes()["m1"]["status"], "queued")  # Taken: a second click cannot queue it again.
        release.set()
        wait_for(self, lambda: self.notes()["m1"].get("job_id") == 95)
        self.assertEqual(self.app.questions.enqueue_continuation.call_count, 1)


class FeishuQuestionDeferredPaintTest(AnswerFollowUpFixture, unittest.TestCase):
    """Feishu question clicks defer card repaints past the ack: the card says saved beside the continuation, then answered."""

    def test_feishu_answer_click_defers_paint_and_ends_answered(self):
        paint_gate = threading.Event()
        self.addCleanup(paint_gate.set)
        painted = []

        def slow_paint(ctx, record):
            paint_gate.wait(5)
            painted.append(record["status"])

        self.app.questions.paint_question_state = slow_paint
        self.app.questions.enqueue_continuation = mock.Mock(return_value=SimpleNamespace(job_id=97))
        lanes, acknowledged = acknowledging_lanes(self, self.app.handle_card_action_event)
        started = time.monotonic()
        lanes.submit({
            "operator_id": "ou_user", "chat_id": "oc_chat", "event_id": "feishu-ans-1", "message_id": "om_qcard",
            "action_value": {"kind": "bridge_question", "topic_id": self.ctx_topic.topic_id, "token": self.token},
            "form_value": {"answer_0": "全部"},
        }, self.ctx_topic)
        wait_for(self, lambda: acknowledged == ["feishu-ans-1"])
        ack_elapsed = time.monotonic() - started
        self.assertLess(ack_elapsed, 1.0)
        self.assertEqual(painted, [])
        self.assertIn(self.record()["status"], {"submitting", "answered"})
        paint_gate.set()
        wait_for(self, lambda: self.record()["status"] == "answered" and not lanes.lanes)
        # The paint beside the continuation reads the record when it gets the card's lock: still submitting, or answered.
        self.assertEqual((len(painted), painted[-1]), (2, "answered"))
        self.assertEqual(self.app.questions.enqueue_continuation.call_count, 1)

    def test_feishu_live_answer_click_defers_paint_and_paints_once_answered(self):
        paint_gate = threading.Event()
        self.addCleanup(paint_gate.set)
        painted = []

        def slow_paint(ctx, record):
            paint_gate.wait(5)
            painted.append(record["status"])

        control = SimpleNamespace(answer=mock.Mock(), steer=mock.Mock(), user_requests={"r"},
                                  control_lock=threading.RLock())
        checkpoint = self.root / "live-cp.json"
        checkpoint.write_text("{}")
        live = mock.MagicMock(job_id=self.record()["job_id"], topic_id=self.ctx_topic.topic_id, chat_id="oc_chat",
                              backend_control=control, cancel_event=threading.Event(), checkpoint_path=str(checkpoint),
                              device="")
        self.app.runtime.jobs.live_job = mock.Mock(return_value=live)
        self.app.questions.paint_question_state = slow_paint
        lanes, acknowledged = acknowledging_lanes(self, self.app.handle_card_action_event)
        lanes.submit({
            "operator_id": "ou_user", "chat_id": "oc_chat", "event_id": "feishu-live-1", "message_id": "om_qcard",
            "action_value": {"kind": "bridge_question", "topic_id": self.ctx_topic.topic_id, "token": self.token},
            "form_value": {"answer_0": "全部"},
        }, self.ctx_topic)
        wait_for(self, lambda: acknowledged == ["feishu-live-1"])
        control.answer.assert_called_once()
        self.assertEqual(self.record()["status"], "answered")
        self.assertEqual(painted, [])
        paint_gate.set()
        wait_for(self, lambda: painted == ["answered"] and not lanes.lanes)

    def test_concurrent_repeat_clicks_stay_idempotent_and_do_not_block_ack(self):
        queuing, release_enqueue = threading.Event(), threading.Event()
        paint_gate = threading.Event()
        self.addCleanup(release_enqueue.set)
        self.addCleanup(paint_gate.set)
        painted = []

        def slow_paint(ctx, record):
            paint_gate.wait(5)
            painted.append(record["status"])

        def slow_enqueue(*args, **kwargs):
            queuing.set()
            release_enqueue.wait(5)
            return SimpleNamespace(job_id=98)

        self.app.questions.paint_question_state = slow_paint
        self.app.questions.enqueue_continuation = mock.Mock(side_effect=slow_enqueue)
        lanes, acknowledged = acknowledging_lanes(self, self.app.handle_card_action_event)

        def press(ev):
            lanes.submit({
                "operator_id": "ou_user", "chat_id": "oc_chat", "event_id": ev, "message_id": "om_qcard",
                "action_value": {"kind": "bridge_question", "topic_id": self.ctx_topic.topic_id, "token": self.token},
                "form_value": {"answer_0": "全部"},
            }, self.ctx_topic)

        press("ev-c1")
        self.assertTrue(queuing.wait(5))
        wait_for(self, lambda: "ev-c1" in acknowledged)
        # Concurrent repeat clicks must ack immediately without waiting on blocked card repaints or enqueue.
        threads = [threading.Thread(target=press, args=(f"ev-c{n}",)) for n in (2, 3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(5)
        wait_for(self, lambda: set(acknowledged) == {"ev-c1", "ev-c2", "ev-c3"})
        self.assertEqual(painted, [])
        release_enqueue.set()
        paint_gate.set()
        wait_for(self, lambda: self.record()["status"] == "answered" and not lanes.lanes)
        self.assertEqual(self.app.questions.enqueue_continuation.call_count, 1)
        # One paint beside the continuation (saved, or answered when it got the card's lock last), one once it is queued.
        self.assertEqual((len(painted), painted[-1]), (2, "answered"))

        # After settling, consecutive repeat clicks must also ack without waiting on an in-flight repaint lock.
        paint_gate.clear()
        press("ev-after-1")
        press("ev-after-2")
        wait_for(self, lambda: {"ev-after-1", "ev-after-2"}.issubset(set(acknowledged)))
        self.assertEqual(len(painted), 2)
        paint_gate.set()
        wait_for(self, lambda: len(painted) == 4 and not lanes.lanes)
        self.assertEqual(self.app.questions.enqueue_continuation.call_count, 1)

    def test_set_aside_restore_and_turn_page_defer_paint_after_ack(self):
        from covey.cards.question_cards import FORM_PAGE, RESTORE_KIND, SET_ASIDE, SET_ASIDE_KIND

        # Multi-page question form (6 questions -> 2 pages) so turn_page moves to page 1.
        record = self.record()
        record["questions"] = [
            {"id": f"q{i}", "question": f"问题 {i}？", "header": f"题{i}", "options": []}
            for i in range(6)
        ]
        self.path.write_text(json.dumps(record, ensure_ascii=False))

        paint_gate = threading.Event()
        self.addCleanup(paint_gate.set)
        painted = []

        def gated_paint(ctx, rec):
            paint_gate.wait(5)
            painted.append((rec["status"], rec.get(FORM_PAGE, 0)))

        self.app.questions.paint_question_state = gated_paint
        lanes, acknowledged = acknowledging_lanes(self, self.app.handle_card_action_event)

        # 1. turn_page
        lanes.submit({
            "operator_id": "ou_user", "chat_id": "oc_chat", "event_id": "ev-page", "message_id": "om_qcard",
            "action_value": {"kind": "bridge_question", "topic_id": self.ctx_topic.topic_id, "token": self.token, "page": 1},
            "form_value": {"answer_0": "第一页答案"},
        }, self.ctx_topic)
        wait_for(self, lambda: "ev-page" in acknowledged)
        self.assertEqual(self.record().get(FORM_PAGE), 1)
        self.assertEqual(painted, [])
        paint_gate.set()
        wait_for(self, lambda: painted == [("pending", 1)] and not lanes.lanes)

        # 2. set_aside
        paint_gate.clear()
        lanes.submit({
            "operator_id": "ou_user", "chat_id": "oc_chat", "event_id": "ev-aside", "message_id": "om_qcard",
            "action_value": {"kind": SET_ASIDE_KIND, "topic_id": self.ctx_topic.topic_id, "token": self.token},
        }, self.ctx_topic)
        wait_for(self, lambda: "ev-aside" in acknowledged)
        self.assertEqual(self.record()["status"], SET_ASIDE)
        self.assertEqual(len(painted), 1)
        paint_gate.set()
        wait_for(self, lambda: len(painted) == 2 and painted[-1][0] == SET_ASIDE and not lanes.lanes)

        # 3. restore
        paint_gate.clear()
        lanes.submit({
            "operator_id": "ou_user", "chat_id": "oc_chat", "event_id": "ev-restore", "message_id": "om_qcard",
            "action_value": {"kind": RESTORE_KIND, "topic_id": self.ctx_topic.topic_id, "token": self.token},
        }, self.ctx_topic)
        wait_for(self, lambda: "ev-restore" in acknowledged)
        self.assertEqual(self.record()["status"], "pending")
        self.assertEqual(len(painted), 2)
        paint_gate.set()
        wait_for(self, lambda: len(painted) == 3 and painted[-1][0] == "pending" and not lanes.lanes)

    def test_commit_answer_advances_status_without_waiting_for_slow_card_paint(self):
        """A slow beside repaint holding question_card_lock must never block _commit_answer from persisting answered."""
        paint_started, paint_gate = threading.Event(), threading.Event()
        self.addCleanup(paint_gate.set)
        painted = []

        def blocked_paint(ctx, rec):
            paint_started.set()
            paint_gate.wait(5)
            painted.append(rec["status"])

        self.app.questions.paint_question_state = blocked_paint
        self.app.questions.enqueue_continuation = mock.Mock(return_value=SimpleNamespace(job_id=101))
        lanes, acknowledged = acknowledging_lanes(self, self.app.handle_card_action_event)
        lanes.submit({
            "operator_id": "ou_user", "chat_id": "oc_chat", "event_id": "ev-decouple-1", "message_id": "om_qcard",
            "action_value": {"kind": "bridge_question", "topic_id": self.ctx_topic.topic_id, "token": self.token},
            "form_value": {"answer_0": "全部"},
        }, self.ctx_topic)
        self.assertTrue(paint_started.wait(5))
        # While the beside paint is still blocked inside question_card_lock, status must advance to answered immediately.
        wait_for(self, lambda: self.record()["status"] == "answered")
        self.assertEqual(self.record().get("continuation_job_id"), 101)
        self.assertNotIn(self.token, self.app.questions.answering)
        paint_gate.set()
        wait_for(self, lambda: len(painted) == 2 and painted[-1] == "answered" and not lanes.lanes)

    def test_repeat_click_across_answer_actions_returns_friendly_notice_without_failure_prefix(self):
        """Repeat clicks while submitting or after answered return clear friendly notices across all card action kinds
        without prefixing '没办成', while genuine refusals (e.g. cancelled) still report refusal."""
        from covey.cards.question_cards import DELEGATE_KIND, RECOMMEND_ALL_KIND

        queuing, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def hold_enqueue(*args, **kwargs):
            queuing.set()
            release.wait(5)
            return SimpleNamespace(job_id=105)

        self.app.questions.enqueue_continuation = mock.Mock(side_effect=hold_enqueue)
        self.click("ev-first")
        self.assertTrue(queuing.wait(5))

        # 1. Repeat click while submitting: friendly notice, no "没办成".
        before_submitting = len(self.said())
        self.click("ev-repeat-submitting")
        self.wait(lambda: len(self.said()) > before_submitting)
        submitting_reply = self.said()[-1]
        self.assertIn("回答已提交", submitting_reply)
        self.assertIn("正在创建后续任务", submitting_reply)
        self.assertNotIn("没办成", submitting_reply)

        release.set()
        self.wait(lambda: self.record()["status"] == "answered")
        self.wait(lambda: not self.lanes.lanes)

        # 2. Repeat clicks after answered across every answer button kind + feedback button: friendly notice with #job_id.
        repeat_events = [
            ("ev-after-submit", {"kind": "bridge_question", "topic_id": self.ctx_topic.topic_id, "token": self.token},
             {"answer_0": "全部"}),
            ("ev-after-feedback", {"kind": "bridge_question", "mode": "feedback", "topic_id": self.ctx_topic.topic_id,
                                   "token": self.token}, {}),
            ("ev-after-delegate", {"kind": DELEGATE_KIND, "topic_id": self.ctx_topic.topic_id, "token": self.token}, {}),
            ("ev-after-recommend", {"kind": RECOMMEND_ALL_KIND, "topic_id": self.ctx_topic.topic_id, "token": self.token}, {}),
            ("ev-after-skip", {"kind": SKIP_ALL_KIND, "topic_id": self.ctx_topic.topic_id, "token": self.token},
             {"supplement": "补充"}),
        ]
        for event_id, action_val, form_val in repeat_events:
            before = len(self.said())
            self.lanes.submit({
                "operator_id": "ou_user", "chat_id": "oc_chat", "event_id": event_id,
                "action_value": action_val, "form_value": form_val,
            }, self.ctx_topic)
            self.wait(lambda n=before: len(self.said()) > n)
            reply_text = self.said()[-1]
            with self.subTest(event_id=event_id):
                self.assertIn("已经提交", reply_text)
                self.assertIn("#105", reply_text)
                self.assertIn("不会重复提交", reply_text)
                self.assertNotIn("没办成", reply_text)
        self.assertEqual(self.app.questions.enqueue_continuation.call_count, 1)

        # 3. Genuine refusal (cancelled question) still reports refusal with "没办成".
        cancelled_token = "d" * 16
        cancelled_path = self.ctx_topic.state_dir / "questions" / (cancelled_token + ".json")
        cancelled_path.write_text(json.dumps({
            **self.record(), "token": cancelled_token, "status": "cancelled",
        }))
        before = len(self.said())
        self.lanes.submit({
            "operator_id": "ou_user", "chat_id": "oc_chat", "event_id": "ev-cancelled",
            "action_value": {"kind": "bridge_question", "topic_id": self.ctx_topic.topic_id, "token": cancelled_token},
            "form_value": {"answer_0": "全部"},
        }, self.ctx_topic)
        self.wait(lambda: len(self.said()) > before)
        self.assertIn("提交回答没办成：该问题已取消", self.said()[-1])
        self.wait(lambda: not self.lanes.lanes)

    def test_runner_ipc_propagates_card_notice_and_falls_back_for_old_runner(self):
        from covey.app import runner_ipc
        from covey.app.card_actions import CardNotice
        from covey.core.run_dir import ACKS, INBOX, ack, post

        run_dir = self.root / "runner-dir"
        (run_dir / INBOX).mkdir(parents=True, exist_ok=True)
        (run_dir / ACKS).mkdir(parents=True, exist_ok=True)
        notice_msg = "该问题已经提交（后续任务 #105 正在执行），不会重复提交；如需补充，请直接在话题里说。"
        op_id = post(run_dir / INBOX, {
            "kind": "answer", "chat_id": "oc_chat", "token": self.token,
            "fields": {"answer_0": "全部"}, "event_id": "ev-ipc-1",
        })
        fake_job = SimpleNamespace(job_id=self.record()["job_id"], topic_id=self.ctx_topic.topic_id, chat_id="oc_chat",
                                   message_id="om_ask", model="m", effort="", work_mode="")
        fake_gateway = SimpleNamespace(runtime=SimpleNamespace(log=lambda _m: None))
        fake_app = SimpleNamespace(
            harness=SimpleNamespace(context=self.ctx_topic),
            questions=SimpleNamespace(submit_answer=mock.Mock(side_effect=CardNotice(notice_msg))),
        )
        with mock.patch.object(runner_ipc, "context_for_job", return_value=self.ctx_topic):
            runner_ipc.take_inbox(fake_gateway, fake_app, fake_job, self.ctx_topic, run_dir)

        ack_data = json.loads((run_dir / ACKS / f"{op_id}.json").read_text())
        self.assertFalse(ack_data["ok"])
        self.assertTrue(ack_data["notice"])

        # forward_answer turns notice=True ack back into CardNotice.
        with (
            mock.patch.object(runner_ipc, "runner_for", return_value=run_dir),
            mock.patch.object(runner_ipc, "write_inbox", return_value=op_id),
        ):
            with self.assertRaises(CardNotice) as caught:
                runner_ipc.forward_answer(self.app.runtime, self.ctx_topic, "oc_chat", self.token, {}, "ev-ipc-1")
            self.assertEqual(str(caught.exception), notice_msg)

        # Older runner ack without notice key remains plain ValueError (not CardNotice).
        legacy_op = "legacy-op"
        ack(run_dir, legacy_op, False, "旧版拒绝")
        with (
            mock.patch.object(runner_ipc, "runner_for", return_value=run_dir),
            mock.patch.object(runner_ipc, "write_inbox", return_value=legacy_op),
        ):
            with self.assertRaises(ValueError) as caught_old:
                runner_ipc.forward_answer(self.app.runtime, self.ctx_topic, "oc_chat", self.token, {}, "ev-ipc-2")
            self.assertNotIsInstance(caught_old.exception, CardNotice)

    def test_feedback_click_on_settled_question_uses_readonly_check_and_handles_concurrent_restore(self):
        from covey.app import runner_ipc
        from covey.app.card_actions import CardNotice
        from covey.cards.question_cards import SET_ASIDE

        # 1. Answered question: feedback & feedback_submit must NEVER call submit_answer or forward_answer.
        self.path.write_text(json.dumps({
            **self.record(), "status": "answered", "continuation_job_id": 106, "delivery_state": "running",
        }, ensure_ascii=False))
        with (
            mock.patch.object(self.app.questions, "submit_answer", side_effect=AssertionError("must not submit")) as sub_spy,
            mock.patch.object(runner_ipc, "forward_answer", side_effect=AssertionError("must not forward")) as fwd_spy,
        ):
            for mode in ("feedback", "feedback_submit"):
                with self.assertRaises(CardNotice) as caught:
                    self.app.interaction.interaction_action(self.ctx_topic, {
                        "operator_id": "ou_user", "chat_id": "oc_chat", "event_id": f"ev-{mode}",
                        "action_value": {"kind": "bridge_question", "mode": mode,
                                         "topic_id": self.ctx_topic.topic_id, "token": self.token},
                        "form_value": {"feedback": "反馈内容"} if mode == "feedback_submit" else {},
                    })
                self.assertIn("#106", str(caught.exception))
            sub_spy.assert_not_called()
            fwd_spy.assert_not_called()

        # 2. TOCTOU race: initially set_aside, concurrently restored to pending before check_settled_click locks.
        self.path.write_text(json.dumps({**self.record(), "status": SET_ASIDE}, ensure_ascii=False))
        real_check = self.app.questions.check_settled_click

        def restore_then_check(ctx, chat, tok, by=None):
            self.path.write_text(json.dumps({**self.record(), "status": "pending"}, ensure_ascii=False))
            return real_check(ctx, chat, tok, by=by)

        with (
            mock.patch.object(self.app.questions, "check_settled_click", side_effect=restore_then_check),
            mock.patch.object(self.app.questions, "submit_answer", side_effect=AssertionError("must not submit feedback")),
        ):
            self.app.interaction.interaction_action(self.ctx_topic, {
                "operator_id": "ou_user", "chat_id": "oc_chat", "event_id": "ev-fb-race",
                "action_value": {"kind": "bridge_question", "mode": "feedback",
                                 "topic_id": self.ctx_topic.topic_id, "token": self.token},
                "form_value": {},
            })

    def test_set_aside_and_resume_saved_answer_raise_card_notice_when_already_settled(self):
        from covey.app.card_actions import CardNotice
        from covey.cards.question_cards import SET_ASIDE_KIND
        from covey.core import triage

        # 1. set_aside on answered question raises CardNotice (no "没办成" in reply).
        self.path.write_text(json.dumps({
            **self.record(), "status": "answered", "continuation_job_id": 108,
        }, ensure_ascii=False))
        with self.assertRaises(CardNotice):
            self.app.interaction.interaction_action(self.ctx_topic, {
                "operator_id": "ou_user", "chat_id": "oc_chat", "event_id": "ev-aside-settled",
                "action_value": {"kind": SET_ASIDE_KIND, "topic_id": self.ctx_topic.topic_id, "token": self.token},
            })
        before = len(self.said())
        self.lanes.submit({
            "operator_id": "ou_user", "chat_id": "oc_chat", "event_id": "ev-aside-settled-lane",
            "action_value": {"kind": SET_ASIDE_KIND, "topic_id": self.ctx_topic.topic_id, "token": self.token},
        }, self.ctx_topic)
        self.wait(lambda: len(self.said()) > before)
        self.assertNotIn("没办成", self.said()[-1])

        # 2. resume_saved_answer on already answered question raises CardNotice (no "没办成" in reply).
        with self.assertRaises(CardNotice):
            self.app.questions.resume_saved_answer(self.ctx_topic, "oc_chat", self.token, "ev-resume-done")
        before = len(self.said())
        self.lanes.submit({
            "operator_id": "ou_user", "chat_id": "oc_chat", "event_id": "ev-resume-done-lane",
            "action_value": {"kind": "bridge_question_resume", "topic_id": self.ctx_topic.topic_id, "token": self.token},
        }, self.ctx_topic)
        self.wait(lambda: len(self.said()) > before)
        self.assertNotIn("没办成", self.said()[-1])

        # 3. set_aside while lead is answering raises CardNotice.
        self.path.write_text(json.dumps({**self.record(), "status": "pending"}, ensure_ascii=False))
        with mock.patch.object(triage, "answering", return_value=True):
            with self.assertRaises(CardNotice):
                self.app.questions.set_aside(self.ctx_topic, "oc_chat", self.token, "ev-aside-triage")
        self.wait(lambda: not self.lanes.lanes)
