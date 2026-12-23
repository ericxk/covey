"""What came in and what went out stays findable afterwards: a merged forward up to 500 messages with what Feishu returned
for it kept whole beside the topic's history (feishu/forward.py keep_original), where the owner's message stood in Feishu on
the turn or the supplement it became (core/jobs.py ANCHOR_FIELDS), and every message a turn's answer went out as
(feishu/transport.py collect_sent, app/turns/saved_send.py answer_fields)."""
from __future__ import annotations

import functools
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import make_context
from support.fake_lark import FakeCardKit
from support.final_delivery import FinalDeliveryHarness, make_reply_job
from support.processes import leftover_check
from support.state_db import db_home, file_home
from test_butler import BUTLER, CHAT, ButlerUnifiedCase, Control

from covey.app.artifacts import Artifacts, artifact_key
from covey.app.butler import butler_handoff
from covey.app.turns import runner_spawn, saved_send
from covey.app.web import web_collect, web_images, web_said
from covey.cards.review import question_display_text, recent_user_questions
from covey.cards.steer_receipts import receipt_card
from covey.core import page_copy, state_router
from covey.core.attachments import message_words
from covey.core.deliveries import shown_preview
from covey.core.jobs import find_job_record, record_bridge_job_state, upsert_job_record
from covey.core.state import read_json
from covey.feishu import delivery, transport
from covey.feishu.forward import (MAX_MERGE_FORWARD_ITEMS, ORIGINAL_HEAD, ORIGINAL_PARTLY, ORIGINAL_WITHOUT, keep_original,
                                  new_forward_state)
from covey.feishu.media import enrich_incoming_event
from covey.feishu.messenger import Messenger, Voice

setUpModule, tearDownModule = leftover_check(timeout=5)

MODES = (("file", file_home), ("db", db_home))


def child(number, kind="text", content=None, **fields):
    """A forwarded message as Feishu's detail lists it."""
    return {"message_id": f"om_child_{number}", "msg_type": kind, "create_time": "1700000000000",
            "sender": {"id": f"ou_{number % 3}", "sender_type": "user"}, "body": {"content": json.dumps(
                {"text": f"第 {number} 条原话"} if content is None else content, ensure_ascii=False)}, **fields}


def detail(count):
    return {"ok": True, "data": {"items": [child(number) for number in range(1, count + 1)]}}


def forwards(*numbers):
    """What Feishu returns for a forward of a message and of the forwards ``numbers``, each to be asked for apart."""
    return {"ok": True, "data": {"items": [child(1), *(child(number, "merge_forward", "Merged") for number in numbers)]}}


def layered(layers):
    """A forward ``layers`` deep as Feishu returns it at once: each layer's message, then the next forward."""
    items, above = [], "om_fwd"
    for number in range(1, layers + 1):
        items += [child(number, content={"text": f"第 {number} 层的话"}, upper_message_id=above),
                  child(100 + number, "merge_forward", "Merged", upper_message_id=above)]
        above = f"om_child_{100 + number}"
    return {"ok": True, "data": {"items": items[:-1]}}


REFUSED = {"ok": False, "error": {"message": "无权查看"}}


class ForwardOriginalTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.topic = Path(tmp.name) / "topics" / "t1"
        self.media = self.topic / "incoming_media"
        self.media.mkdir(parents=True)

    def read(self, answer, message="om_fwd"):
        """The merged forward ``message`` read as it came in; Feishu answers ``answer`` (one, or by message id)."""
        answers = answer if isinstance(answer, dict) and "om_fwd" in answer else {message: answer}
        return enrich_incoming_event({"message_id": message, "message_type": "merge_forward", "content": "{}"}, self.media,
                                     message_detail_fetcher=lambda mid, *_, **__: answers[mid])

    def kept(self, message="om_fwd"):
        return json.loads((self.topic / "messages" / f"{message}-forward.json").read_text(encoding="utf-8"))

    def test_a_forward_past_fifty_messages_reaches_the_model_whole(self):
        said = self.read(detail(120))
        self.assertIn("共 120 条记录", said.text)
        self.assertIn("第 1 条原话", said.text)
        self.assertIn("第 120 条原话", said.text)
        self.assertNotIn("已省略", said.text)
        self.assertNotIn(ORIGINAL_HEAD, said.text)  # Nothing left out: nothing more to read.
        self.assertIn("[合并转发 120 条", said.display_text)
        self.assertNotIn("未完整展开", said.display_text)
        kept = self.kept()
        self.assertEqual((kept["message_id"], kept["total_children"], kept["omitted"], kept["failed"]), ("om_fwd", 120, [], []))
        self.assertEqual(kept["detail"], detail(120))

    def test_past_five_hundred_the_rest_is_said_and_the_original_has_it(self):
        self.assertEqual(MAX_MERGE_FORWARD_ITEMS, 500)
        said = self.read(detail(503))
        self.assertIn("仅解析前 500 条", said.text)
        self.assertIn("第 500 条原话", said.text)
        self.assertNotIn("第 501 条原话", said.text)
        self.assertIn("未完整展开：超过 500 条", said.display_text)
        path = self.topic / "messages" / "om_fwd-forward.json"
        self.assertIn(f"{ORIGINAL_HEAD}`{path}`", said.text)
        kept = self.kept()
        self.assertEqual(kept["omitted"], ["超过 500 条（message_id=om_fwd）"])
        self.assertEqual(kept["detail"]["data"]["items"][-1]["message_id"], "om_child_503")

    def test_a_nested_forward_read_apart_is_kept_with_it(self):
        inner = {"ok": True, "data": {"items": [child(7, content={"text": "里层原话"})]}}
        outer = {"ok": True, "data": {"items": [child(1), child(2, "merge_forward", "Merged and Forwarded Message")]}}
        said = self.read({"om_fwd": outer, "om_child_2": inner})
        self.assertIn("里层原话", said.text)
        self.assertEqual(self.kept()["nested_details"], {"om_child_2": inner})

    def test_the_line_says_whether_the_file_has_what_was_left_out(self):
        path = self.topic / "messages" / "om_fwd-forward.json"
        inside = self.read(layered(6))  # Past the depth, but Feishu gave every layer at once.
        self.assertNotIn("第 6 层的话", inside.text)
        self.assertIn(f"{ORIGINAL_HEAD}`{path}`", inside.text)
        self.assertIn("第 6 层的话", path.read_text(encoding="utf-8"))
        path.unlink()
        hidden = detail(2)
        hidden["data"]["items"][1] = child(2, content={"text": "转发层数过多"})
        for name, answers in (("refused", {"om_fwd": forwards(2), "om_child_2": REFUSED}), ("hidden by Feishu", {"om_fwd": hidden})):
            with self.subTest(name):
                said = self.read(answers)
                self.assertIn(f"{ORIGINAL_WITHOUT}`{path}`", said.text)
                self.assertNotIn("含上面省略的部分", said.text)  # The file has no more of it than the text.
                path.unlink()
        many = {"ok": True, "data": {"items": [child(1), child(2, "merge_forward", "Merged"),
                                              *(child(number) for number in range(3, 504))]}}
        said = self.read({"om_fwd": many, "om_child_2": REFUSED})  # The rest past 500 is there, the refused forward is not.
        self.assertIn(f"{ORIGINAL_PARTLY.format(count=1)}`{path}`", said.text)

    def test_a_damaged_original_is_written_anew_by_a_reading_that_got_the_messages(self):
        path = self.topic / "messages" / "om_fwd-forward.json"
        path.parent.mkdir()
        for damaged in ("{corrupt", "[]", '{"message_id": "om_fwd"}'):
            with self.subTest(damaged):
                path.write_text(damaged, encoding="utf-8")
                with self.assertLogs("covey.feishu.forward", "WARNING"):
                    self.assertNotIn(ORIGINAL_HEAD, self.read(REFUSED).text)
                self.assertEqual(path.read_text(encoding="utf-8"), damaged)  # Nothing better to put there.
                with self.assertLogs("covey.feishu.forward", "WARNING"):
                    self.assertIn(f"{ORIGINAL_HEAD}`{path}`", self.read(detail(501)).text)
                self.assertEqual(self.kept()["detail"], detail(501))

    def test_two_readings_that_missed_different_nested_forwards_make_one_whole(self):
        inner = {f"om_child_{number}": {"ok": True, "data": {"items": [child(10 + number, content={"text": f"里层 {number}"})]}}
                 for number in (2, 3)}
        self.read({"om_fwd": forwards(2, 3), "om_child_2": inner["om_child_2"], "om_child_3": REFUSED})
        self.assertEqual(self.kept()["failed"], ["om_child_3"])
        said = self.read({"om_fwd": forwards(2, 3), "om_child_2": REFUSED, "om_child_3": inner["om_child_3"]})
        self.assertEqual((self.kept()["nested_details"], self.kept()["failed"]), (inner, []))
        self.assertIn(ORIGINAL_HEAD, said.text)  # What this reading was refused, the first one had put there.
        self.read(detail(1))  # Fewer messages: what is kept stays.
        self.assertEqual((self.kept()["detail"], self.kept()["nested_details"]), (forwards(2, 3), inner))
        self.read(detail(9))
        self.assertEqual((self.kept()["detail"], self.kept()["total_children"], self.kept()["nested_details"]), (detail(9), 9, inner))

    def test_no_message_id_leads_out_of_the_folder(self):
        for message in ("../escaped", "a/b", "..", ".hidden", ""):
            with self.subTest(message):
                self.assertEqual(keep_original(self.media, message, detail(1), new_forward_state()), "")
        self.assertEqual([each for each in self.topic.parent.rglob("*.json")], [])

    def test_a_later_reading_replaces_the_original_only_when_it_got_more(self):
        said = self.read(REFUSED)
        self.assertIn("展开失败：无权查看", said.text)
        self.assertNotIn(ORIGINAL_HEAD, said.text)  # The file has nothing the text does not say.
        self.assertEqual(self.kept()["failed"], ["om_fwd"])
        self.read(detail(3))
        self.assertEqual((self.kept()["failed"], self.kept()["total_children"]), ([], 3))
        self.read(REFUSED)
        self.assertEqual((self.kept()["failed"], self.kept()["total_children"]), ([], 3))

    def test_the_original_of_a_quoted_forward_is_kept_under_its_own_id(self):
        quoted = {"ok": True, "data": {"items": [{**child(0, "merge_forward", "Merged"), "message_id": "om_fwd"},
                                                *(child(number) for number in range(1, 502))]}}
        asked = {"message_id": "om_ask", "message_type": "text", "parent_id": "om_fwd", "content": json.dumps({"text": "看看这段"})}
        answers = {"om_fwd": quoted, "om_ask": {"ok": True, "data": {"items": [
            child(0, content={"text": "看看这段"}, message_id="om_ask", parent_id="om_fwd")]}}}
        said = enrich_incoming_event(asked, self.media, fetch_message_details=True,
                                     message_detail_fetcher=lambda mid, *_, **__: answers[mid])
        self.assertIn("看看这段", said.text)
        self.assertIn(ORIGINAL_HEAD, said.text)
        self.assertEqual(self.kept()["total_children"], 501)

    def test_nothing_is_written_outside_a_topics_folder_and_a_full_disk_costs_no_message(self):
        elsewhere = self.topic / "other"
        elsewhere.mkdir()
        with mock.patch.object(self, "media", elsewhere):
            self.assertIn("共 2 条记录", self.read(detail(2)).text)
        self.assertFalse((self.topic / "messages").exists())
        with mock.patch("covey.feishu.forward.write_json", side_effect=OSError("disk full")), \
                self.assertLogs("covey.feishu.forward", "WARNING"):
            said = self.read(detail(501))
        self.assertIn("第 500 条原话", said.text)
        self.assertNotIn(ORIGINAL_HEAD, said.text)  # No file: no path is promised.

    def test_nobody_is_shown_the_local_path_with_or_without_a_text_to_show(self):
        """An owner line of before ``display_content``, a supplement's: every place that shows it leaves the file's name out."""
        quoted = {"ok": True, "data": {"items": [{**child(0, "merge_forward", "Merged"), "message_id": "om_fwd"},
                                                *detail(501)["data"]["items"]]}}
        asked = {"message_id": "om_ask", "message_type": "text", "parent_id": "om_fwd", "content": json.dumps({"text": "看看这段"})}
        quote = enrich_incoming_event(asked, self.media, fetch_message_details=True,
                                      message_detail_fetcher=lambda mid, *_, **__: {"om_fwd": quoted, "om_ask": {
                                          "ok": True, "data": {"items": [child(0, content={"text": "看看这段"}, message_id="om_ask",
                                                                               parent_id="om_fwd")]}}}[mid])
        deep, refused = self.read(layered(6)), self.read({"om_fwd": forwards(2), "om_child_2": REFUSED})
        state = self.topic.parent.parent
        collector = web_collect.Collector(SimpleNamespace(state_dir=state))

        def page(row):
            return [data for _, data, _ in collector.entries([row], [], topic="t1", state=state)]
        ways = {
            "page": lambda text: page({"role": "user", "content": text, "message_id": "om_s", "time": 1}),
            "page, a text to show": lambda text: page({"role": "user", "content": text, "display_content": "看看", "message_id": "om_s",
                                                       "time": 1}),
            "page's words": web_images.scrub,
            "page copy": page_copy._scrub_text,
            "task card": lambda text: recent_user_questions([{"role": "user", "content": text}], "别的"),
            "question": lambda text: [question_display_text({"content": text}), question_display_text({"display_content": text})],
            "his words": message_words,
            "latest supplement": lambda text: shown_preview({"text": text}),
            "receipt": lambda text: receipt_card({"status": "sent", "job_id": 7, "text": text}),
            "hand-on's record": lambda text: butler_handoff.build_handoff(
                "topic_send", by="butler", task_text=text, owner=butler_handoff.Asked(said=((text, 1.0),), full=(text,))),
        }
        for name, text in (("quoted", quote.text), ("deep", deep.text), ("refused", refused.text)):
            self.assertIn(str(self.topic), text)
            for way, shown in ways.items():
                with self.subTest(message=name, way=way):
                    shown = json.dumps(shown(text), ensure_ascii=False)
                    self.assertNotIn("-forward.json", shown)
                    self.assertNotIn("合并转发原始记录", shown)
        self.assertIn("第 1 层的话", json.dumps(ways["page"](deep.text), ensure_ascii=False))  # The rest of it is all there.
        self.assertIn(str(self.topic), butler_handoff.model_words(deep.text))  # The model it is handed to can still find it.

    def test_the_page_does_not_show_the_local_path(self):
        said = self.read(detail(501))
        origins = web_said.Origins(self.topic.parent.parent, CHAT)
        shown = json.dumps(web_said.said({"role": "user", "content": said.text, "display_content": said.display_text,
                                          "message_id": "om_fwd"}, None, origins), ensure_ascii=False)
        self.assertNotIn(ORIGINAL_HEAD, shown)
        self.assertNotIn(str(self.topic), shown)


class AnchorTest(ButlerUnifiedCase):
    """Where the owner's message stood in Feishu: on the record of the turn it started, on the history line of the
    supplement it became."""

    def history(self):
        return [json.loads(line) for line in (self.state / "topics" / BUTLER / "history.jsonl").read_text().splitlines()]

    def test_the_turn_a_message_starts_keeps_what_it_quotes_and_its_thread(self):
        self.send("om_1", root="om_root", parent_id="om_quoted", thread_id="omt_1")
        record = self.record("om_1")
        self.assertEqual([record.get(f"incoming_{name}") for name in ("parent_id", "root_id", "thread_id")],
                         ["om_quoted", "om_root", "omt_1"])
        job = self.job_of("om_1")
        if job is not None:  # What its task runner is handed is as it was.
            self.assertFalse([name for name in json.dumps(runner_spawn.dump_job(job)).split('"') if name.startswith("incoming_")])

    def test_a_message_that_quotes_nothing_says_nothing_of_it(self):
        self.send("om_1")
        self.assertFalse([name for name in self.record("om_1") if name.startswith("incoming_")])

    def test_a_supplement_of_the_butlers_running_turn_keeps_them_on_its_history_line(self):
        self.send("om_1")
        job = self.job_of("om_1")
        job.execution_started, job.backend_control = True, Control()
        self.send("om_2", "also this", root="om_1", parent_id="om_1", thread_id="omt_1")
        self.assertEqual(job.backend_control.sent, [("also this", "om_2")])
        line = self.history()[-1]
        self.assertEqual({name: line.get(name) for name in ("message_id", "parent_id", "root_id", "thread_id")},
                         {"message_id": "om_2", "parent_id": "om_1", "root_id": "om_1", "thread_id": "omt_1"})
        self.assertNotIn("display_content", line)  # The model read what he wrote: nothing else to show.

    def test_a_supplement_the_model_reads_more_of_keeps_what_is_shown_of_it(self):
        self.send("om_1")
        job = self.job_of("om_1")
        job.execution_started, job.backend_control = True, Control()
        read = f"合并转发消息，共 505 条记录。\n[1] 第一条\n\n{ORIGINAL_HEAD}`{self.state}/topics/t/messages/om_2-forward.json`"
        self.send("om_2", "[合并转发 500 条；未完整展开：超过 500 条]", model_text=read)
        self.assertEqual(job.backend_control.sent, [(read, "om_2")])
        line = self.history()[-1]
        self.assertEqual((line["content"], line["display_content"]), (read, "[合并转发 500 条；未完整展开：超过 500 条]"))
        self.assertEqual(question_display_text(line), "[合并转发 500 条；未完整展开：超过 500 条]")


class AnswerMessagesTest(unittest.TestCase):
    """The messages a turn's answer went out as, through the real Messenger over a fake Feishu that numbers its messages."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.sent, self.refuse = [], lambda argv: False
        self.enterContext(mock.patch.object(delivery, "_send", side_effect=self.feishu))
        self.voice = Voice("unit", "话题")
        self.messenger = Messenger(lambda _line: None)

    def feishu(self, argv, key, _log):
        if self.refuse(argv):
            transport.set_failure(transport.Failure("api_rejected"))
            return None
        self.sent.append(key)
        return {"ok": True, "data": {"message_id": f"om_out{len(self.sent)}"}}

    def reply(self, ctx, chat, text, key, card=None, on_card=None):
        return self.messenger.reply(ctx, chat, text, key, voice=self.voice, **({"card": card} if card else {}),
                                    **({"on_card": on_card} if on_card else {}))

    def deliver(self, outgoing, text="答案"):
        ctx = make_context(self.root, profile=None, state_dir=self.root / ".state")
        job = make_reply_job("chat", root=self.root, with_progress=False)
        with transport.collect_sent() as sent:
            delivered, message = saved_send.send_saved(ctx, job, text, outgoing, send=self.reply, artifacts=None, log=lambda *_: None)
        self.assertTrue(delivered)
        return saved_send.answer_fields(message, sent)

    def test_every_page_and_the_small_card_after_them_are_named_in_order(self):
        pages = [{"card": {"elements": [], "n": n}, "text": f"第 {n} 页"} for n in (1, 2, 3)]
        fields = self.deliver(saved_send.Outgoing("k", answer=pages[0]["card"], pages=pages, tail={"elements": []}))
        self.assertEqual(fields, {"answer_message_id": "om_out1", "answer_message_ids": ["om_out1", "om_out2", "om_out3", "om_out4"]})

    def test_a_page_that_went_as_markdown_is_named_too(self):
        cards = iter((False, True))  # The second page's card is refused; its Markdown goes.
        self.refuse = lambda argv: any("interactive" in str(part) for part in argv) and next(cards, False)
        pages = [{"card": {"elements": [], "n": n}, "text": f"第 {n} 页"} for n in (1, 2)]
        self.assertEqual(self.deliver(saved_send.Outgoing("k", answer=pages[0]["card"], pages=pages))["answer_message_ids"],
                         ["om_out1", "om_out2"])

    def test_a_turns_record_and_its_history_line_name_them(self):
        harness = FinalDeliveryHarness(self.root, card_update_ok=False, overflow=False)
        harness.app.messenger = self.messenger
        harness.app.harness.voice = self.voice
        harness.app.record_job_state = lambda ctx, job, status, message="", **fields: record_bridge_job_state(
            state_dir=ctx.state_dir, backend="unit", job=job, status=status, status_message=message, **fields)
        job = make_reply_job("chat", root=self.root, with_progress=False)
        harness.run(job)
        record = find_job_record(harness.ctx.state_dir, "om_msg")
        self.assertEqual(record["answer_message_ids"], ["om_out1"])
        line = json.loads(harness.ctx.history_path.read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual((line["role"], line["job_key"], line["answer_message_ids"]), ("assistant", "om_msg", ["om_out1"]))
        self.assertNotIn("message_id", line)  # Readers take that for the message it answers.

    def test_an_answer_shown_on_the_task_card_names_that_card(self):
        harness = FinalDeliveryHarness(self.root, card_update_ok=True, overflow=False)
        records = []
        harness.app.record_job_state = lambda *_args, **fields: records.append(fields)
        job = make_reply_job("chat", root=self.root, with_progress=True)
        job.progress.message_id = "om_task_card"
        harness.run(job)
        self.assertEqual([fields["answer_message_ids"] for fields in records if "answer_message_ids" in fields], [["om_task_card"]])

    def test_a_later_send_adds_to_what_the_first_one_named_and_a_notice_is_not_an_answer(self):
        before = {"answer_message_ids": ["om_first", "om_second"]}
        self.assertEqual(saved_send.answer_fields("om_second", ["om_second", "om_third"], before),
                         {"answer_message_id": "om_second", "answer_message_ids": ["om_first", "om_second", "om_third"]})
        self.assertEqual(saved_send.answer_fields("", []), {})
        with transport.collect_sent() as answer:
            transport.note_sent("om_answer")
            with transport.collect_sent():
                transport.note_sent("om_notice")
            transport.note_sent("om_answer")
        self.assertEqual(answer, ["om_answer"])
        transport.note_sent("om_outside")  # Nobody collects: nothing to keep.

    def test_an_answer_sent_as_a_file_is_named_from_the_send_and_later_from_its_ledger_in_both_modes(self):
        upload = subprocess.CompletedProcess([], 0, '{"data":{"file_key":"file-test"}}', "")
        for mode, make in MODES:
            with self.subTest(mode=mode):
                state = make(self).state
                ctx = make_context(self.root / mode, profile=None, state_dir=state)
                Path(ctx.workdir).mkdir(parents=True, exist_ok=True)
                source = Path(ctx.workdir) / "result.md"
                source.write_text("很长的回答", encoding="utf-8")
                record = {"key": "om_msg", "topic_id": "", "workdir": str(ctx.workdir), "result_file_path": str(source),
                          "reply_to_message_id": "", "chat_id": "oc_chat"}
                artifacts = Artifacts.__new__(Artifacts)
                artifacts.voice, artifacts.messenger = self.voice, self.messenger
                send = functools.partial(artifacts.send_artifact, ctx, record, artifact_key(str(source)), version="k")
                with mock.patch("covey.feishu.drive.subprocess.run", return_value=upload), \
                        FakeCardKit({"code": 0, "data": {"message_id": "om_file"}}) as api:
                    with transport.collect_sent() as first:
                        self.assertEqual(send(), "")
                    with transport.collect_sent() as again:
                        self.assertIn("无需重复发送", send())
                self.assertEqual((first, again, api.api.call_count), (["om_file"], ["om_file"], 1))
                ledger = state / "artifact-deliveries" / (self.voice.safe_key(f"om_msg-{artifact_key(str(source))}-k") + ".json")
                self.assertTrue(state_router.exists(ledger))
                self.assertEqual(read_json(ledger)["message_id"], "om_file")

    def test_a_record_keeps_the_new_fields_in_both_modes(self):
        fields = {"incoming_parent_id": "om_q", "incoming_root_id": "om_r", "incoming_thread_id": "omt_1",
                  "answer_message_ids": ["om_a", "om_b"]}
        for mode, make in MODES:
            with self.subTest(mode=mode):
                state = make(self).state
                upsert_job_record(state, "om_turn", job_id=1, topic_id="t1", chat_id="oc_chat", message_id="om_turn",
                                  status="done", **fields)
                record = find_job_record(state, "om_turn")
                self.assertEqual({name: record.get(name) for name in fields}, fields)


if __name__ == "__main__":
    unittest.main()
