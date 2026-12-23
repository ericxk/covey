"""The owner's words are handed on whole, or with the start of them and the file that has the rest; never cut without a word.
Receipts, the project record's ``relayed`` rows, the state pack and its budget, the asks between topics, the butler and the
leads; and no hand-on tells its reader to leave part of his words alone (app/butler/butler_handoff.py CHECK_WORDS)."""
from __future__ import annotations

import dataclasses
import datetime
import re
import time
import unittest
from pathlib import Path
from unittest import mock

from support.processes import leftover_check
from support.records import write_job
from support.state_db import db_home, file_home
import test_butler_asks
import test_dispatch_cards
import test_project_lead
import test_project_peers
import test_project_upgrade
from test_project_lead import CHAT, LEAD, PID

from covey.app.butler import butler_asks, butler_handoff, butler_projects, butler_tools
from covey.app.project import member_asks, project_lead, project_loop, projects as upgrades
from covey.core import butler, project_library, projects, turn_source
from covey.core.attachments import ATTACHMENTS_HEADER
from covey.core.butler_requests import Request
from covey.core.jobs import find_job_record, upsert_job_record

setUpModule, tearDownModule = leftover_check(timeout=5)

LAST = "最后一条：不许删旧库"
LONG = "先把账单表迁过去，" * 1200 + LAST  # Past every limit there was: 200, 240, 600, 1600 and 8000 characters.
MODES = (("file", file_home), ("db", db_home))


def named_file(text) -> str:
    """What the file a text names has in it."""
    return Path(re.search(r"(/[^\s（）`]+\.md)", text)[1]).read_text(encoding="utf-8")


class ReceiptTest(test_project_lead.Case):
    def words(self, words, **fields):
        return project_lead.receipt_words(self.state, PID, words, before="用户说：", after="（在 T3）", name="said", **fields)

    def test_words_that_fit_are_all_there_and_longer_ones_name_the_file_that_has_them(self):
        self.assertEqual(self.words("按方案一做"), "用户说：按方案一做（在 T3）")
        text = self.words(LONG)
        self.assertLessEqual(len(text), project_lead.RECEIPT_CHARS)
        self.assertIn("（在 T3）", text)
        self.assertEqual(named_file(text).strip(), LONG)
        self.assertEqual(project_lead.clip_receipt(text), text)  # Written to the inbox as it is.

    def test_what_he_says_in_a_topic_reaches_the_lead_with_all_of_it(self):
        member = "c" * 32
        self.thread(member, "迁移账单", 3, status="running", message_id="om_m")
        project_loop.heard(self.state, member, LONG)
        item = next(item for item in project_loop.unread(self.state, PID) if item["kind"] == "owner_said")
        self.assertEqual(named_file(item["text"]).strip(), LONG)

    def test_the_goal_of_a_project_taken_in_keeps_its_last_line(self):
        self.thread("c" * 32, "迁移账单", 3)
        record = {**projects.read_record(self.state, PID), "goal": LONG, "origin": {"kind": "upgrade", "topic_id": "c" * 32}}
        for told in (upgrades.Projects.gathered, upgrades.Projects.handover):
            with self.subTest(told.__name__):
                text = told(self.state, record)
                self.assertLessEqual(len(text), project_lead.RECEIPT_CHARS)
                self.assertEqual(named_file(text).strip(), LONG)
                self.assertIn("按方案一做", told(self.state, {**record, "goal": "按方案一做"}))


    def test_what_is_around_his_words_never_takes_the_receipt_past_its_size(self):
        topics = "；".join(f"T{number}「迁移账单第 {number} 批」在做" for number in range(1, 80))
        ends = "；收尾说明在最后"
        for name, around in (("after", {"after": topics + ends}), ("before", {"before": "开头说明；" + topics}),
                             ("both", {"before": "开头说明；" + topics, "after": topics + ends})):
            for words in (LONG, "按方案一做"):
                with self.subTest(name, words=words[:5]):
                    text = project_lead.receipt_words(self.state, PID, words, name="around", **around)
                    self.assertLessEqual(len(text), project_lead.RECEIPT_CHARS)
                    self.assertEqual(project_lead.clip_receipt(text), text)  # Nothing is left for the inbox to cut unsaid.
                    self.assertRegex(text, r"…（中间省略 \d+ 字）…")
                    self.assertIn("开头说明" if "before" in around else "T1「", text)
                    if "after" in around:
                        self.assertIn(ends, text)
                    self.assertIn(words[:60], text)
                    if words is LONG:
                        self.assertEqual(named_file(text).strip(), LONG)
                    else:
                        self.assertNotIn("原话全文见", text)  # They are all here.

    def test_a_request_file_that_cannot_be_read_is_said_whatever_the_goal_takes(self):
        gone = "/nonexistent/kickoff.md"
        many = [f"{number:032x}" for number in range(1, 46)]
        for number, topic in enumerate(many, 1):
            self.thread(topic, f"迁移账单第 {number} 批", number)
        kept = projects.read_record(self.state, PID)
        record = {**kept, "goal": LONG, "threads": many,
                  "origin": {"kind": "upgrade", "topic_id": many[0], "request_file": gone, "text": LONG[:900], "topics": many}}
        for told in (upgrades.Projects.handover, upgrades.Projects.started):
            with self.subTest(told.__name__):
                text = told(self.state, record)
                self.assertLessEqual(len(text), project_lead.RECEIPT_CHARS)
                self.assertIn(projects.unreadable_full_text_notice(gone), text)
                self.assertEqual(project_lead.clip_receipt(text), text)
        text = upgrades.Projects.gathered(self.state, record)
        self.assertLessEqual(len(text), project_lead.RECEIPT_CHARS)
        self.assertIn(upgrades.GATHERED_NOTE, text)
        self.assertEqual(named_file(text).strip(), LONG)


class WordsFileTest(unittest.TestCase):
    """``projects/<id>/requests/``: a file of its own for each, never elsewhere and never hidden."""

    def test_a_name_or_an_id_that_leads_elsewhere_is_refused(self):
        for mode, make in MODES:
            state = make(self).state
            projects.create(state, projects.new_record(chat_id=CHAT, name="迁移账单", goal="对账一致", project_id=PID))
            before = set(state.rglob("*.md"))
            for pid, name in ((PID, ""), (PID, "../../escaped"), (PID, "a/b"), (PID, ".."), (PID, ".hidden"), (PID, "x" * 97),
                              (PID, "said\n"), (PID, None), ("../" + PID, "goal"), ("", "goal"), (None, "goal")):
                with self.subTest(mode=mode, pid=pid, name=name), self.assertLogs(projects.logger, "WARNING"):
                    self.assertEqual(projects.save_request_words(state, pid, name, "原话"), "")
            self.assertEqual(set(state.rglob("*.md")), before)
            self.assertTrue(projects.save_request_words(state, PID, "said-0a1b", "原话").endswith(f"/{PID}/requests/said-0a1b.md"))


class RelayedTest(unittest.TestCase):
    """The words the butler hands a lead, on the project's record in either mode."""

    def test_the_record_keeps_the_start_and_the_file_all_of_it(self):
        for mode, make in MODES:
            with self.subTest(mode=mode):
                state = make(self).state
                projects.create(state, projects.new_record(chat_id=CHAT, name="迁移账单", goal="对账一致", project_id=PID))
                owner = butler_handoff.Asked(said=((LONG, 1.0),), full=(LONG + "\n引用的一段",), message_id="om_owner")
                butler_projects.relayed(state, PID, owner, "main-1", steer=False)
                butler_projects.relayed(state, PID, butler_handoff.Asked(said=(("短的一句", 2.0),), message_id="om_short"), "main-2",
                                        steer=False)
                long, short = projects.read_record(state, PID)["relayed"]
                self.assertLessEqual(len(long["text"]), butler_projects.RELAYED_INLINE)
                self.assertTrue(long["text"].endswith("…"))
                self.assertEqual(projects.relayed_words(long), (LONG, LONG + "\n引用的一段"))
                self.assertEqual(projects.relayed_words(short), ("短的一句", ""))
                self.assertNotIn("text_file", short)
                Path(long["text_file"]).unlink()
                said, _ = projects.relayed_words(long)
                self.assertIn(long["text"][:40], said)
                self.assertIn(long["text_file"], said)  # Gone: said so, not passed off as all he said.


class SentFilesTest(test_project_upgrade.UpCase):
    """project_send: every file he sent goes into the project's library, not the first five."""

    def test_all_of_seven_pictures_are_kept(self):
        self.long()
        self.dispatched()
        project = self.project(self.record())
        media = self.state / "topics" / butler.butler_topic_id(test_project_upgrade.CHAT) / "incoming_media"
        media.mkdir(parents=True, exist_ok=True)
        images = [media / f"om_ask-{number}.png" for number in range(1, 8)]
        for image in images:
            image.write_bytes(b"\x89PNG " + image.name.encode())
        upsert_job_record(self.state, "main-job", user_text="照这七张改", prompt_text="\n\n".join(
            ("照这七张改", ATTACHMENTS_HEADER, "\n".join(f"- 图片 {number}: `{image}`" for number, image in enumerate(images, 1)))))
        with mock.patch.object(projects, "memory_enabled", return_value=True):
            answer = butler_projects.TOOLS["project_send"](self.env, Request(
                "send-seven", "project_send", {"pid": project["id"][:6], "text": "照截图改"}, "main-job", 0.0))
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(len(project_library.entries(self.state, project["id"])), 7)


class StatePackTest(test_project_lead.Case):
    def owner_turns(self, *texts):
        for number, text in enumerate(texts, 1):
            write_job(self.state, f"om_o{number}", topic_id=LEAD, chat_id=CHAT, job_id=number, message_id=f"om_o{number}",
                      user_text=text, status="done", created_at=datetime.datetime.fromtimestamp(time.time() - 600 + number).astimezone().isoformat())

    def test_long_words_name_the_file_and_older_ones_are_counted(self):
        self.owner_turns(*(f"第 {number} 句" for number in range(1, project_lead.OWNER_WORDS_SHOWN + 3)), LONG)
        lines = project_lead.owner_word_lines(self.state, projects.read_record(self.state, PID))
        self.assertIn("msg:om_o" + str(project_lead.OWNER_WORDS_SHOWN + 3), lines[0])
        self.assertEqual(named_file(lines[0]).strip(), LONG)
        self.assertRegex(lines[-1], r"更早的至少还有 3 条没列出：原文在 .*history\.jsonl")

    def test_a_reader_that_is_not_the_lead_writes_nothing(self):
        self.owner_turns("短的一句", LONG)
        record = projects.read_record(self.state, PID)
        kept = self.state / "topics" / LEAD / "messages" / "om_o2.md"

        def files():
            return {path: path.stat().st_mtime_ns for path in self.state.rglob("*") if path.is_file() and path.suffix != ".lock"}
        before = files()
        pack = project_lead.read_only_pack(self.state, record)
        self.assertEqual(files(), before)
        self.assertRegex(pack, r"msg:om_o2 .*…（完整原文见 .*history\.jsonl）")
        project_lead.owner_word_lines(self.state, record)  # The lead's own turn keeps them; then every reader is told where.
        self.assertIn(str(kept), project_lead.read_only_pack(self.state, record))

    def test_a_small_budget_drops_other_blocks_before_his_words_and_the_mainline(self):
        said = [f"第 {number} 条要求：" + "账单要逐条对，" * 12 + f"第 {number} 条到此为止" for number in range(1, project_lead.OWNER_WORDS_SHOWN + 1)]
        self.owner_turns(*said)
        origin = self.state / "projects" / PID / "requests" / "kickoff.md"
        projects.update(self.state, PID, lambda record: record.update(
            origin={"request_file": str(origin)},
            decisions=[{"id": f"d{number}", "at": number, "text": f"决定 {number}：" + "按方案一做" * 20} for number in range(1, 9)]))
        with mock.patch.object(project_lead, "mainline_block", return_value="[核心主线]\n- 迁移账单"), \
                mock.patch.object(project_lead.turn_source, "enabled", return_value=True):
            pack = project_lead.state_pack(self.state, projects.read_record(self.state, PID), "k", full=True, receipts=[], budget=600)
        self.assertIn("状态已按预算裁剪", pack)
        for words in said:
            self.assertIn(words, pack)
        self.assertIn(str(origin), pack)
        self.assertIn("[核心主线]\n- 迁移账单", pack)


class AskTest(test_butler_asks.Case):
    def test_an_ask_to_the_butler_keeps_all_he_said_and_hands_it_on(self):
        full = LONG + "\n\n引用上下文：另一段"
        self.assertEqual(butler_asks.summarize_words(LONG, None), LONG)
        self.assertFalse(hasattr(butler_asks, "OWNER_WORDS_MAX"))
        self.assertIn(LAST, butler_asks.butler_prompt("转给管家", "T12", full))

    def test_an_ask_to_the_lead_keeps_all_he_said_beside_the_receipt(self):
        pid = "b" * 12
        projects.create(self.state, projects.new_record(chat_id=CHAT, name="迁移订单库", goal="迁完", project_id=pid))
        requests = projects.folder(self.state) / pid / "requests"

        def receipt(full_file):
            text = member_asks._build_receipt_text(self.state, pid, "T12", {"ask": "请安排审查", "why": "同专项"}, LONG,
                                                   name="member-1", full_file=full_file, back=False, items=[])
            self.assertIn("请安排审查", text)
            self.assertLessEqual(len(text), project_lead.RECEIPT_CHARS)
            return text
        failed = receipt("")  # The disk refused them a moment ago: said, not tried again.
        self.assertTrue(failed.endswith(project_lead.WORDS_UNSAVED))
        self.assertFalse(requests.exists())
        text = receipt(None)
        self.assertEqual(named_file(text).strip(), LONG)
        self.assertEqual([path.name for path in requests.iterdir()], ["member-1.md"])


class HandOnWordsTest(unittest.TestCase):
    """What a hand-on says of his words: all of them count, the task text beside them included."""

    def test_no_hand_on_tells_its_reader_to_leave_part_of_his_words_alone(self):
        owner = butler_handoff.Asked(said=((LONG, 0),), full=(LONG,))
        for lead in ("", "迁移账单"):
            for head in (butler_handoff.START, butler_handoff.FORK, butler_handoff.NEXT, butler_handoff.STEER):
                prompt = butler_handoff.handoff_prompt(head, label="T3", title="迁移", task="修账单",
                                                       owner=dataclasses.replace(owner, lead=lead))
                self.assertIn(LAST, prompt)
                self.assertIn(butler_handoff.CHECK_WORDS, prompt)
                self.assertNotRegex(prompt, "你只做任务说明里的|另有安排")
        prompt = butler_projects.lead_prompt("迁移账单", "修账单", owner)
        self.assertIn(LAST, prompt)
        self.assertNotRegex(prompt, "你只管这个专项里说明的|另有安排")

    def test_what_came_with_his_words_is_read_whole_when_the_shown_text_is_its_start(self):
        said = "先迁账单，再对账，" + LAST
        words, extra = butler_handoff.materials("先迁账单…", said + "\n\n回复上下文：\n- parent_id: `om_q`\n别人说的一段")
        self.assertEqual(words, said)
        self.assertIn("别人说的一段", extra)

    def test_an_answer_the_butler_gives_on_his_words_carries_them_all(self):
        self.assertIn(LAST, butler_tools.proxy_note(butler_handoff.Asked(said=((LONG, 0),))))


class PeerWordsTest(test_project_peers.PeerCase):
    """A lead reaching another lead: his words whole when he is in the turn, none when he is not (``owner_present``)."""

    def test_his_words_go_whole_and_a_turn_he_is_not_in_quotes_none(self):
        key = self.lead_turn("om_long", user_text=LONG, prompt_text=LONG)
        there = find_job_record(self.state, self.peer(key, ask="上限多少", back=True)["data"]["job_key"])
        self.assertIn(LAST, there["prompt_text"])
        self.assertTrue(there["handoff"]["cross_project_ask"]["owner_present"])
        away = find_job_record(self.state, self.peer(self.wake_turn(9), ask="峰值多少", back=True)["data"]["job_key"])
        self.assertNotIn("那一轮的原话", away["prompt_text"])
        self.assertIn("用户不在场", away["prompt_text"])
        self.assertFalse(away["handoff"]["cross_project_ask"]["owner_present"])

    def test_the_first_turn_of_a_project_he_opened_quotes_what_he_opened_it_with(self):
        upsert_job_record(self.state, "main-job", user_text=LONG, prompt_text=LONG)
        started = turn_source.stamp(turn_source.WAKE, origin={"message_id": test_dispatch_cards.OWNER})
        key = self.wake_turn(1, user_text=project_loop.WAKE_TEXT, prompt_text=project_loop.WAKE_TEXT, turn_source=started)
        with mock.patch.object(butler_asks, "owner_words", side_effect=AssertionError("a wake-up's own text is the Bridge's")):
            there = find_job_record(self.state, self.peer(key, ask="上限多少", back=True)["data"]["job_key"])["prompt_text"]
        self.assertIn("那一轮的原话（和上面的说明一起核对）：\n", there)
        self.assertIn(LAST, there)
        self.assertNotIn("[Bridge 唤醒]", there)
        self.assertNotIn(project_loop.WAKE_TEXT.split("\n", 1)[0], there)



if __name__ == "__main__":
    unittest.main()
