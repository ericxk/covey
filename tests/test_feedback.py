"""一键反馈: the records and their states (core/feedback.py), the Bridge's part (app/turns/feedback.py: material, hand-on to
the butler, follow-up, notices, /反馈, the stopped card's 反馈这个问题), the checkpoint's ``feedback`` and the web page's
``feedback_submit`` (app/web/web_ops.py, data contract v107)."""
from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support.records import write_job, write_topic
from test_butler import CHAT as MAIN_CHAT, ButlerUnifiedCase
from test_web_sync import CHAT as WEB_CHAT, TOPIC as WEB_TOPIC, WebCase

from covey.app.turns import diag_summary, feedback as app_feedback
from covey.app.turns.diag_summary import DiagSummary, NOT_OWNER_FEEDBACK
from covey.app.turns.feedback import Feedback
from covey.cards.recovery import FEEDBACK_KIND
from covey.core import butler, checkpoint_write, feedback, turn_source, web_sync
from covey.core.channels import SEND_NOT_SENT, SEND_SENT
from covey.core.state import write_json

SECRET = "password=fake-pass-do-not-log-12345"
OWNER = "ou_owner_feedback"
CHAT = "oc_owner_feedback"
TOPIC = "f" * 32
T0 = 1_765_000_000.0


def draft(**fields) -> feedback.Draft:
    return feedback.Draft(**{"category": "bug", "text": "网页上问题卡点了提交没反应", "via": "web", "reporter": OWNER,
                             "chat_id": CHAT, **fields})


class StateCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)


class RecordTest(StateCase):
    def test_numbers_go_up_and_the_newest_comes_first(self):
        first = feedback.create(self.state, draft(), T0)
        second = feedback.create(self.state, draft(category="idea", text="想要一个导出"), T0 + 1)
        self.assertEqual((first["id"], second["id"]), ("F1", "F2"))
        self.assertEqual([row["id"] for row in feedback.records(self.state)], ["F2", "F1"])
        self.assertEqual(feedback.read(self.state, "F1")["state"], feedback.RECEIVED)
        self.assertEqual(feedback.read(self.state, "F1")["notified"], [feedback.RECEIVED])
        self.assertEqual(feedback.read(self.state, "X1"), {})
        self.assertEqual(feedback.read(self.state, "F9"), {})

    def test_what_looks_like_a_secret_never_reaches_the_record_and_long_words_say_they_were_cut(self):
        record = feedback.create(self.state, draft(text=f"出错了 {SECRET}", diag=f"Covey 诊断摘要\n{SECRET}",
                                                   steps=(f"10:00:00 跑命令 {SECRET}（done）",)), T0)
        saved = feedback.path(self.state, record["id"]).read_text(encoding="utf-8")
        self.assertNotIn("fake-pass-do-not-log", saved)
        long = feedback.create(self.state, draft(text="字" * (feedback.TEXT_CHARS + 50)), T0)
        self.assertEqual(len(long["text"]), feedback.TEXT_CHARS + 1)  # Its first TEXT_CHARS, then "…".
        self.assertTrue(long["text"].endswith("…"))

    def test_a_report_without_words_needs_a_topic_and_the_category_and_way_in_are_checked(self):
        with self.assertRaisesRegex(feedback.Refused, "写一句"):
            feedback.create(self.state, draft(text="  "), T0)
        self.assertEqual(feedback.create(self.state, draft(text="", topic_id=TOPIC), T0)["text"], "")
        with self.assertRaisesRegex(feedback.Refused, "分类只能是"):
            feedback.create(self.state, draft(category="crash"), T0)
        with self.assertRaisesRegex(feedback.Refused, "来路"):
            feedback.create(self.state, draft(via="mail"), T0)

    def test_pictures_are_moved_into_the_reports_folder_and_at_most_three(self):
        staged = []
        for index in range(4):
            picture = self.state / f"in-{index}.PNG"
            picture.write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(index))
            staged.append(picture)
        with self.assertRaisesRegex(feedback.Refused, "最多带 3 张"):
            feedback.create(self.state, draft(), T0, staged)
        record = feedback.create(self.state, draft(), T0, staged[:2])
        self.assertEqual([row["name"] for row in record["images"]], ["image-1.png", "image-2.png"])
        self.assertTrue((feedback.files_dir(self.state, record["id"]) / "image-2.png").is_file())
        self.assertFalse(staged[0].exists())


class StateMoveTest(StateCase):
    def setUp(self):
        super().setUp()
        self.fid = feedback.create(self.state, draft(), T0)["id"]

    def test_states_go_forward_only_and_may_skip(self):
        _, moved = feedback.advance(self.state, self.fid, feedback.MERGED, T0 + 1, note="T7")
        self.assertTrue(moved)
        for back in (feedback.RECEIVED, feedback.INVESTIGATING, feedback.CONCLUDED, feedback.WONTFIX):
            self.assertFalse(feedback.advance(self.state, self.fid, back, T0 + 2)[1], back)
        record, moved = feedback.advance(self.state, self.fid, feedback.RELEASED, T0 + 3)
        self.assertTrue(moved)
        self.assertEqual([row["state"] for row in record["history"]], ["received", "merged", "released"])
        self.assertEqual(record["history"][1]["note"], "T7")
        self.assertEqual(feedback.open_records(self.state), [])

    def test_wontfix_ends_it_with_its_reason_and_a_late_conclusion_is_kept_once(self):
        record, moved = feedback.advance(self.state, self.fid, feedback.WONTFIX, T0 + 1, conclusion="是设计如此")
        self.assertTrue(moved)
        self.assertEqual(record["conclusion"], "是设计如此")
        self.assertFalse(feedback.advance(self.state, self.fid, feedback.INVESTIGATING, T0 + 2)[1])
        other = feedback.create(self.state, draft(), T0)["id"]
        feedback.advance(self.state, other, feedback.MERGED, T0 + 1)
        record, moved = feedback.advance(self.state, other, feedback.CONCLUDED, T0 + 2, conclusion="根因是锁")
        self.assertFalse(moved)
        self.assertEqual((record["state"], record["conclusion"]), (feedback.MERGED, "根因是锁"))
        self.assertEqual(feedback.advance(self.state, other, feedback.CONCLUDED, T0 + 3, conclusion="别的")[0]["conclusion"],
                         "根因是锁")

    def test_a_topic_is_linked_once(self):
        self.assertTrue(feedback.link(self.state, self.fid, TOPIC, "T7", "opened", T0)[1])
        self.assertFalse(feedback.link(self.state, self.fid, TOPIC, "T7", "checkpoint", T0)[1])
        self.assertEqual(len(feedback.read(self.state, self.fid)["links"]), 1)

    def test_a_state_is_told_once_and_the_ones_it_jumped_past_are_never_told(self):
        feedback.advance(self.state, self.fid, feedback.MERGED, T0 + 1)
        self.assertEqual(feedback.due_notice(feedback.read(self.state, self.fid)), feedback.MERGED)
        self.assertFalse(feedback.claim_notice(self.state, self.fid, feedback.RELEASED))
        self.assertTrue(feedback.claim_notice(self.state, self.fid, feedback.MERGED))
        self.assertFalse(feedback.claim_notice(self.state, self.fid, feedback.MERGED))
        record = feedback.read(self.state, self.fid)
        self.assertEqual(record["notified"], ["received", "investigating", "concluded", "merged"])
        self.assertEqual(feedback.due_notice(record), "")


class WordsTest(unittest.TestCase):
    def test_the_web_request_is_checked_once_at_the_edge(self):
        files = [{"id": "a" * 32, "name": "x.png", "mime": "image/png", "size": 10}]
        asked = feedback.request({"category": "ux", "text": " 太绕 ", "job_id": 3, "files": files, "masked": True})
        self.assertEqual((asked.category, asked.text, asked.job_id, len(asked.files)), ("ux", "太绕", 3, 1))
        for bad, words in (({"category": "ux", "text": "x", "files": files}, "打过码"),
                           ({"category": "ux", "text": "x", "files": files * 4, "masked": True}, "3 张"),
                           ({"category": "ux", "text": "x", "files": [{**files[0], "mime": "image/gif"}], "masked": True},
                            "PNG"),
                           ({"category": "ux", "text": "x", "files": [{**files[0], "size": feedback.IMAGE_BYTES + 1}],
                             "masked": True}, "MB"),
                           ({"category": "ux", "text": "x", "who": 1}, "who"),
                           ({"category": "ux", "text": "x", "job_id": "3"}, "job_id"),
                           ({"category": "nope", "text": "x"}, "分类")):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, words):
                feedback.request(bad)

    def test_a_picture_is_known_by_its_first_bytes(self):
        self.assertEqual(feedback.image_kind(b"\x89PNG\r\n\x1a\n...."), "image/png")
        self.assertEqual(feedback.image_kind(b"\xff\xd8\xff\xe0...."), "image/jpeg")
        self.assertEqual(feedback.image_kind(b"RIFF\x10\x00\x00\x00WEBPVP8 "), "image/webp")
        self.assertEqual(feedback.image_kind(b"GIF89a.........."), "")
        self.assertEqual(feedback.image_kind(b"<svg xmlns=..."), "")

    def test_a_checkpoints_feedback_is_read_as_a_topic_may_write_it(self):
        self.assertEqual(feedback.wanted({"feedback": {"id": "F3"}}), feedback.Ask("F3", "", ""))
        self.assertEqual(feedback.wanted({"feedback": {"id": "F3", "state": "concluded", "summary": "锁内发了网络请求"}}),
                         feedback.Ask("F3", "concluded", "锁内发了网络请求"))
        for bad in ({}, {"feedback": "F3"}, {"feedback": {"id": "3"}}, {"feedback": {"id": "F3", "state": "released"}}):
            self.assertIsNone(feedback.wanted(bad), bad)
        errors = lambda value: checkpoint_write.checked({"feedback": value}, ["feedback"], T0).errors  # noqa: E731
        self.assertEqual(errors({"id": "F3"}), ())
        self.assertEqual(errors({"id": "F3", "state": "wontfix", "summary": "设计如此"}), ())
        self.assertTrue(any("反馈编号" in line for line in errors({"id": "3"})))
        self.assertTrue(any("summary" in line for line in errors({"id": "F3", "state": "concluded"})))
        self.assertTrue(any("state 只能是" in line for line in errors({"id": "F3", "state": "merged", "summary": "x"})))

    def test_the_page_sees_no_chat_no_open_id_no_diagnosis_and_no_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            record = feedback.create(Path(tmp), draft(diag="Covey 诊断摘要\n…", topic_id=TOPIC, topic_label="T7", job_id=4),
                                     T0)
            shown = feedback.view(record)
            listing = feedback.listing(Path(tmp))
        self.assertEqual(set(shown), {"id", "n", "state", "state_words", "category", "category_words", "text", "via", "topic",
                                      "job_id", "images", "conclusion", "links", "handed", "history", "created_at",
                                      "updated_at"})
        self.assertEqual(shown["topic"], {"key": TOPIC, "label": "T7"})
        self.assertNotIn(OWNER, json.dumps(listing))
        self.assertNotIn(CHAT, json.dumps(listing))
        self.assertNotIn(tmp, json.dumps(listing))
        self.assertEqual(listing["limits"]["image_mimes"], list(feedback.IMAGE_MIMES))


class Voice:
    def key(self, name, suffix):
        return f"{name}:{suffix}"

    def safe_key(self, key):
        return key


class Messenger:
    def __init__(self):
        self.texts, self.messages, self.replies = [], [], []
        self.answer, self.sent, self.outcome = "om_line", "om_notice", None

    def send_text(self, profile, chat, text, key):
        self.texts.append((chat, text, key))
        return self.answer

    def send_message(self, profile, chat, text, key, voice=None):
        self.messages.append((chat, text, key))
        return self.sent

    def reply(self, ctx, chat, text, key, voice=None):
        self.replies.append((chat, text, key))

    def last_outcome(self):
        return self.outcome


class FeatureCase(StateCase):
    """A Feedback with stand-ins: the butler's app is there, the turn it queues is ``queued``."""

    def setUp(self):
        super().setUp()
        self.logs = []
        self.messenger = Messenger()
        self.base = SimpleNamespace(profile="profile")
        self.butler_app = SimpleNamespace(harness=SimpleNamespace(context=self.base))
        self.runtime = SimpleNamespace(
            log=self.logs.append, shutdown=threading.Event(), owner_open_id=OWNER, in_runner=False,
            script_path=str(Path(__file__).resolve().parents[1] / "bin" / "covey_bridge.py"),
            access=SimpleNamespace(owner_id=lambda: OWNER, owner_space=lambda: CHAT, notify_chat=lambda: CHAT))
        topics = SimpleNamespace(apps={"claude": self.butler_app}, default="claude")
        self.butler = SimpleNamespace(app_for=mock.Mock(return_value=self.butler_app))
        self.feature = Feedback(self.runtime, topics, self.messenger, Voice(), self.butler)
        self.changes = []
        self.feature.on_change = lambda: self.changes.append(1)
        self.enterContext(mock.patch.object(Feedback, "release", return_value=("abc1234 (2026-12-18)", "3")))
        self.queued = mock.patch.object(Feedback, "queue", return_value="om_line")
        self.queue = self.enterContext(self.queued)
        self.ctx = SimpleNamespace(state_dir=self.state, topic_id=TOPIC, profile="profile")
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="codex", topic_number=7)
        self.job = write_job(self.state, "om_task", topic_id=TOPIC, chat_id=CHAT, job_id=4, status="interrupted",
                             harness_id="codex", model="gpt-5", effort="high", message_id="om_task",
                             status_message=f"连接断了 {SECRET}")


class SubmitTest(FeatureCase):
    def test_a_report_on_a_turn_collects_its_material_writes_its_brief_and_goes_to_the_butler(self):
        with mock.patch.object(diag_summary, "summary", return_value=f"Covey 诊断摘要\n错误：{SECRET}"):
            record = self.feature.submit(self.state, "stuck", "任务停住了", "card", chat=CHAT, topic_id=TOPIC, job=self.job)
        self.assertEqual((record["id"], record["job_id"], record["harness"], record["model"]), ("F1", 4, "codex", "gpt-5 high"))
        self.assertEqual(record["topic_label"], "T7")
        self.assertIn("Bridge abc1234 (2026-12-18)（第 3 代）", record["version"])
        self.assertEqual(record["handoff"]["state"], "sent")
        brief = (feedback.files_dir(self.state, "F1") / feedback.BRIEF).read_text(encoding="utf-8")
        self.assertIn("## 诊断摘要", brief)
        self.assertNotIn("fake-pass-do-not-log", brief + json.dumps(record, ensure_ascii=False))
        [(chat, line, key)] = self.messenger.texts
        self.assertEqual((chat, key), (CHAT, "feedback-F1"))
        self.assertTrue(line.startswith("📮 反馈 F1 · 停住了\n任务停住了\n来自 T7 · 任务 #4，"))
        prompt, source = self.queue.call_args.args[6], self.queue.call_args.args[8]
        self.assertIn("project_send", prompt)
        self.assertIn(str(feedback.files_dir(self.state, "F1") / feedback.BRIEF), prompt)
        self.assertIn('"feedback": {"id": "F1"}', prompt)
        self.assertEqual((source["kind"], source["asserted_by"], source["via"]),
                         (turn_source.HANDOVER, turn_source.PARTY_OWNER, "card"))
        self.assertEqual(self.changes, [1])
        self.assertEqual(self.feature.receipt(record), "📮 已记下反馈 F1，转给管家安排只读排查；有进展会私聊告诉你。")

    def test_what_came_of_the_hand_on_is_kept_and_none_is_sent_again(self):
        self.butler.app_for.return_value = None
        self.assertEqual(self.feature.submit(self.state, "bug", "a", "slash", chat=CHAT)["handoff"]["state"], "no_butler")
        self.butler.app_for.return_value = self.butler_app
        self.messenger.answer = ""
        with mock.patch("covey.feishu.transport.last_failure", return_value=SimpleNamespace(ambiguous=False)):
            self.assertEqual(self.feature.submit(self.state, "bug", "b", "slash", chat=CHAT)["handoff"]["state"], "failed")
        with mock.patch("covey.feishu.transport.last_failure", return_value=SimpleNamespace(ambiguous=True)):
            self.assertEqual(self.feature.submit(self.state, "bug", "c", "slash", chat=CHAT)["handoff"]["state"], "uncertain")
        self.messenger.answer = "om_line"
        self.queue.return_value = ""
        record = self.feature.submit(self.state, "bug", "d", "slash", chat=CHAT)
        self.assertEqual(record["handoff"]["state"], "not_queued")
        self.assertIn("没排上", self.feature.receipt(record))
        self.queue.side_effect = RuntimeError("boom")
        self.assertEqual(self.feature.submit(self.state, "bug", "e", "slash", chat=CHAT)["handoff"]["state"], "not_queued")
        self.assertEqual(len(self.messenger.texts), 4)  # Sent once each where it was tried; the tick sends none again.
        self.feature.tick(self.ctx, now=time.time())
        self.assertEqual(len(self.messenger.texts), 4)

    def test_a_handoff_left_sending_by_a_bridge_that_stopped_is_never_sent_again(self):
        record = feedback.create(self.state, draft(), T0)
        feedback.handed(self.state, record["id"], T0, state="sending")
        self.feature.tick(self.ctx, now=T0 + 60)
        self.assertEqual(feedback.read(self.state, "F1")["handoff"]["state"], "sending")  # Maybe still going in this one.
        self.feature.tick(self.ctx, now=T0 + app_feedback.STALE_SENDING + 1)
        handoff = feedback.read(self.state, "F1")["handoff"]
        self.assertEqual((handoff["state"], handoff["why"]), ("uncertain", app_feedback.HANDED_WORDS["uncertain"]))
        self.assertEqual(self.messenger.texts, [])
        self.queue.assert_not_called()


class FollowTest(FeatureCase):
    def setUp(self):
        super().setUp()
        self.record = feedback.create(self.state, draft(), T0)
        self.fid = self.record["id"]
        self.other = "e" * 32
        write_topic(self.state, topic_id=self.other, chat_id=CHAT, harness_id="claude", topic_number=8)

    def test_a_topic_writing_feedback_in_its_checkpoint_links_and_moves_it_and_the_reporter_is_told(self):
        checkpoint = self.state / "cp.json"
        write_json(checkpoint, {"feedback": {"id": self.fid, "state": "concluded", "summary": "根因是锁内发请求"}})
        write_job(self.state, "om_look", topic_id=self.other, chat_id=CHAT, job_id=1, status="done",
                        message_id="om_look", checkpoint_path=str(checkpoint))
        self.feature.collect(SimpleNamespace(message_id="om_look", job_id=1), self.ctx)
        record = feedback.read(self.state, self.fid)
        self.assertEqual((record["state"], record["conclusion"]), (feedback.CONCLUDED, "根因是锁内发请求"))
        self.assertEqual([(row["topic_id"], row["label"], row["role"]) for row in record["links"]],
                         [(self.other, "T8", "checkpoint")])
        [(chat, text, key)] = self.messenger.messages
        self.assertEqual((chat, key), (CHAT, f"feedback-{self.fid}-concluded"))
        self.assertEqual(text, f"📮 反馈 {self.fid}「网页上问题卡点了提交没反应」有结论：根因是锁内发请求")
        self.feature.collect(SimpleNamespace(message_id="om_look", job_id=1), self.ctx)
        self.assertEqual(len(self.messenger.messages), 1)

    def test_an_opened_topic_moves_it_to_investigating_and_its_done_answer_is_the_conclusion(self):
        with mock.patch.object(Feedback, "opened", return_value=[{"topic_id": self.other, "label": "T8"}]):
            self.feature.tick(self.ctx, now=T0 + 10)
            self.assertEqual(feedback.read(self.state, self.fid)["state"], feedback.INVESTIGATING)
            self.assertEqual(self.messenger.messages[-1][1],
                             f"📮 反馈 {self.fid}「网页上问题卡点了提交没反应」排查中：T8在看。")
            write_job(self.state, "om_answer", topic_id=self.other, chat_id=CHAT, job_id=1, status="done",
                      created_at=T0 + 20, final_text=f"根因：锁里发了请求。{SECRET}")
            self.feature.tick(self.ctx, now=T0 + 30)
        record = feedback.read(self.state, self.fid)
        self.assertEqual(record["state"], feedback.CONCLUDED)
        self.assertTrue(record["conclusion"].startswith("根因：锁里发了请求。"))
        self.assertNotIn("fake-pass-do-not-log", record["conclusion"])
        self.assertEqual(len(self.messenger.messages), 2)

    def test_a_linked_topics_delivery_moves_it_to_merged_then_released(self):
        feedback.link(self.state, self.fid, self.other, "T8", "checkpoint", T0)
        stages = iter(["landed", "live"])
        looker = SimpleNamespace(stage=lambda key: {"stage": next(stages)}, look=mock.Mock())
        write_job(self.state, "om_fix", topic_id=self.other, chat_id=CHAT, job_id=2, status="done",
                  delivery={"commit": "abc1234", "deployed": ""})
        with mock.patch.object(app_feedback.delivery_state, "looker", return_value=looker), \
                mock.patch.object(app_feedback.delivery_state, "topic_key", return_value="k"):
            self.feature.tick(self.ctx, now=T0 + 10)
            self.assertEqual(feedback.read(self.state, self.fid)["state"], feedback.MERGED)
            self.feature.tick(self.ctx, now=T0 + 20)
        record = feedback.read(self.state, self.fid)
        self.assertEqual(record["state"], feedback.RELEASED)
        self.assertEqual([row["state"] for row in record["history"]], ["received", "investigating", "merged", "released"])
        self.assertEqual([text.split("」")[1] for _, text, _ in self.messenger.messages][-1], "的修复已上线（T8），可以再试试。")

    def test_notices_wait_out_the_quiet_hours_and_one_surely_not_sent_goes_at_a_later_look(self):
        feedback.advance(self.state, self.fid, feedback.INVESTIGATING, T0)
        with mock.patch.object(app_feedback.quiet_hours, "quiet", return_value=True):
            self.feature.tick(self.ctx, now=T0 + 10)
        self.assertEqual(self.messenger.messages, [])
        self.messenger.sent, self.messenger.outcome = "", "not_sent"
        with mock.patch.object(app_feedback, "feishu_outcome", return_value=SEND_NOT_SENT):
            self.feature.tick(self.ctx, now=T0 + 20)
        self.assertEqual(feedback.due_notice(feedback.read(self.state, self.fid)), feedback.INVESTIGATING)
        with mock.patch.object(app_feedback, "feishu_outcome", return_value=SEND_SENT):
            self.feature.tick(self.ctx, now=T0 + 30)
        self.assertEqual(len(self.messenger.messages), 2)
        self.assertEqual(feedback.due_notice(feedback.read(self.state, self.fid)), "")

    def test_a_notice_whose_send_raised_is_never_sent_again(self):
        feedback.advance(self.state, self.fid, feedback.INVESTIGATING, T0)
        self.messenger.send_message = mock.Mock(side_effect=OSError("timeout"))
        self.feature.tick(self.ctx, now=T0 + 10)
        self.feature.tick(self.ctx, now=T0 + 20)
        self.assertEqual(self.messenger.send_message.call_count, 1)


class EntryTest(FeatureCase):
    def event(self, text, chat_type="p2p"):
        return {"chat_id": CHAT, "message_id": "om_slash", "chat_type": chat_type, "message_type": "text",
                "content": json.dumps({"text": text})}

    def test_the_slash_command_is_the_owners_at_the_top_and_takes_their_words(self):
        owner, member = SimpleNamespace(owner=True, group=False), SimpleNamespace(owner=False, group=False)
        group = SimpleNamespace(owner=True, group=True)
        with mock.patch.object(app_feedback.threading, "Thread") as thread:
            self.assertTrue(self.feature.handle_event(self.ctx, self.event("/反馈 网页卡住了"), owner))
            self.assertEqual(thread.call_args.kwargs["args"][2], "网页卡住了")
            self.assertTrue(self.feature.handle_event(self.ctx, self.event("/feedback"), owner))
            self.assertTrue(self.feature.handle_event(self.ctx, self.event("/反馈 x"), group, personal_group=True))
            self.assertFalse(self.feature.handle_event(self.ctx, self.event("/反馈 x"), member))
            self.assertFalse(self.feature.handle_event(self.ctx, self.event("/反馈 x"), group))
            self.assertFalse(self.feature.handle_event(self.ctx, self.event("/反馈员 x"), owner))
            self.assertFalse(self.feature.handle_event(self.ctx, self.event("反馈 x"), owner))

    def test_the_slash_command_without_words_says_how_and_a_report_that_went_on_says_nothing_more(self):
        self.feature.from_slash(self.ctx, CHAT, "", "om_slash")
        self.assertEqual(self.messenger.texts, [(CHAT, app_feedback.HELP, "feedback-slash-om_slash")])
        self.feature.from_slash(self.ctx, CHAT, "网页卡住了", "om_slash2")
        self.assertEqual(len(self.messenger.texts), 2)  # The bot's line at the top: the hand-on's own.
        self.assertEqual(self.queue.call_args.args[8]["origin"]["message_id"], "om_slash2")
        self.butler.app_for.return_value = None
        self.feature.from_slash(self.ctx, CHAT, "又卡住了", "om_slash3")
        self.assertIn("管家没开", self.messenger.texts[-1][1])

    def test_the_stopped_cards_button_reports_that_turn_once(self):
        component = DiagSummary(SimpleNamespace(voice=Voice(), topic_record=lambda ctx, chat, job: self.job if job == 4 else None),
                                runtime=SimpleNamespace(access=SimpleNamespace(is_owner=lambda who: who == OWNER),
                                                        log=self.logs.append, script_path=self.runtime.script_path),
                                messenger=self.messenger)
        click = lambda who: {"event_id": f"ev_{who}", "chat_id": CHAT, "operator_id": who,  # noqa: E731
                             "action_value": json.dumps({"kind": FEEDBACK_KIND, "topic_id": TOPIC, "job_id": 4})}
        with self.assertRaisesRegex(ValueError, "收不了反馈"):
            component.feedback_action(self.ctx, click(OWNER))
        component.feedback = self.feature
        with self.assertRaisesRegex(ValueError, NOT_OWNER_FEEDBACK):
            component.feedback_action(self.ctx, click("ou_member"))
        with mock.patch.object(diag_summary, "after_ack", side_effect=lambda work: work()):
            self.assertTrue(component.feedback_action(self.ctx, click(OWNER)))
            self.assertTrue(component.feedback_action(self.ctx, {**click(OWNER), "event_id": "ev_again"}))
        [record] = feedback.records(self.state)
        self.assertEqual((record["category"], record["via"], record["job_id"]), ("stuck", "card", 4))
        self.assertTrue(record["text"].startswith("任务 #4 停住了：连接断了"))
        self.assertEqual([key for _, _, key in self.messenger.replies], ["feedback-card:ev_ou_owner_feedback",
                                                                           "feedback-card:ev_again"])
        self.assertIn("这一轮已经反馈过了：反馈 F1", self.messenger.replies[1][1])


class BridgeTest(ButlerUnifiedCase):
    """The Bridge as it runs: its ``feedback`` part sends the line and queues the butler's turn on it."""

    def test_the_butlers_turn_is_queued_on_the_line_as_the_owners_handover(self):
        state = self.ctx.state_dir
        self.app.runtime.owner_open_id = "owner"
        self.app.runtime.access.remember_owner_chat(MAIN_CHAT)
        self.app.messenger.send_text = mock.Mock(return_value="om_line")
        self.assertIn(self.app.feedback.name, [name for name, _ in self.app.feedback.threads()])
        with mock.patch.object(Feedback, "release", return_value=("abc1234", "1")):
            record = self.app.feedback.submit(state, "bug", "网页上问题卡点了提交没反应", "web", chat=MAIN_CHAT)
        self.assertEqual(record["handoff"]["state"], "sent")
        turn = self.job_of("om_line")
        self.assertIsNotNone(turn)
        self.assertEqual((turn.topic_id, turn_source.kind(turn)), (butler.butler_topic_id(MAIN_CHAT), turn_source.HANDOVER))
        self.assertEqual(record["handoff"]["butler_job"], "om_line")


class WebSubmitTest(WebCase):
    def setUp(self):
        super().setUp()
        self.runtime.access.is_owner = lambda uid: True
        self.runtime.script_path = str(Path(__file__).resolve().parents[1] / "bin" / "covey_bridge.py")
        self.runtime.access.notify_chat = lambda: WEB_CHAT
        self.messenger = Messenger()
        self.butler = SimpleNamespace(app_for=mock.Mock(return_value=None))
        topics = SimpleNamespace(apps={"claude": SimpleNamespace(harness=SimpleNamespace(context=SimpleNamespace(profile="p")))},
                                 default="claude")
        self.env.feedback = Feedback(self.runtime, topics, self.messenger, Voice(), self.butler)
        self.enterContext(mock.patch.object(Feedback, "release", return_value=("abc1234", "1")))
        self.seq = 0

    def upload(self, upload_id, data, mime="image/png"):
        self.web.uploads[upload_id] = ({"name": "shot.png", "mime": mime, "size": len(data), "done": True}, [data])
        return {"id": upload_id, "name": "shot.png", "mime": mime, "size": len(data)}

    def send(self, topic="", **payload) -> dict:
        self.seq += 1
        self.web.op("feedback_submit", self.seq, f"op-fb{self.seq}", topic, **payload)
        self.sync.inbox_once()
        return self.web.acks[-1]

    def test_a_report_with_masked_pictures_is_taken_and_its_row_rides_the_ack(self):
        picture = self.upload("a" * 32, b"\x89PNG\r\n\x1a\n" + b"\0" * 64)
        ack = self.send(category="ux", text="设置页的开关找不到", files=[picture], masked=True)
        self.assertEqual(ack["state"], "done", ack)
        [record] = feedback.records(self.state)
        self.assertEqual((record["via"], len(record["images"])), ("web", 1))
        self.assertEqual(ack["data"]["feedback"]["id"], record["id"])
        self.assertEqual(ack["data"]["feedback"]["handed"], "no_butler")
        self.assertIn("管家没开", ack["message"])
        self.assertFalse((feedback.folder(self.state) / "incoming").exists() and any((feedback.folder(self.state) / "incoming").iterdir()))

    def test_a_picture_that_is_not_one_unmasked_ones_and_a_project_are_refused(self):
        fake = self.upload("b" * 32, b"<svg xmlns='http://www.w3.org/2000/svg'/>")
        ack = self.send(category="ux", text="x", files=[fake], masked=True)
        self.assertEqual(ack["state"], "failed")
        self.assertIn("不是 PNG", ack["message"])
        ack = self.send(category="ux", text="x", files=[self.upload("c" * 32, b"\x89PNG\r\n\x1a\n")])
        self.assertEqual(ack["state"], "failed")
        self.assertIn("打过码", ack["message"])
        self.seq += 1
        self.web.op("feedback_submit", self.seq, f"op-fb{self.seq}", "", "p1", category="ux", text="x")
        self.sync.inbox_once()
        self.assertEqual(self.web.acks[-1]["state"], "failed")
        self.assertEqual(feedback.records(self.state), [])
        self.assertFalse(any((feedback.folder(self.state) / "incoming").glob("*")))

    def test_a_turn_named_must_be_the_topics(self):
        self.topic()
        self.app.harness.topic_record = lambda ctx, chat, job: None
        ack = self.send(WEB_TOPIC, category="stuck", text="", job_id=99)
        self.assertEqual(ack["state"], "failed")
        self.assertIn("没有任务 #99", ack["message"])

    def test_a_report_left_sending_shows_on_the_page_as_maybe_sent_after_a_restart(self):
        record = feedback.create(self.state, draft(chat_id=WEB_CHAT), T0)
        feedback.handed(self.state, record["id"], T0, state="sending")
        self.env.feedback.tick(SimpleNamespace(state_dir=self.state, profile="p"), now=T0 + app_feedback.STALE_SENDING + 1)
        self.assertEqual(feedback.view(feedback.read(self.state, record["id"]))["handed"], "uncertain")
        self.assertEqual(self.messenger.texts, [])

    def test_my_feedback_is_pushed_to_a_page_that_speaks_v107(self):
        self.assertEqual(self.sync.push_feedback(full=True), 0)  # An older page: it would refuse the key.
        self.sync.page_contract = web_sync.FEEDBACK_FROM
        self.assertEqual(self.sync.push_feedback(full=True), 0)  # None ever: nothing pushed, the page draws it empty.
        feedback.create(self.state, draft(chat_id=WEB_CHAT), T0)
        self.env.feedback.on_change = self.sync.feedback_changed
        self.env.feedback.changed()
        self.assertEqual(self.sync.push_feedback(), 1)
        self.assertEqual(self.sync.push_feedback(), 0)
        [item] = [row for row in self.web.items("settings") if row["key"] == web_sync.FEEDBACK_KEY][-1:]
        self.assertEqual([row["id"] for row in item["data"]["items"]], ["F1"])
        self.assertNotIn(OWNER, json.dumps(item))


if __name__ == "__main__":
    unittest.main()
