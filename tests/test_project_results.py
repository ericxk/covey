"""A project's 有结果 is one entry, its lead's topic id (core/board_read.py groups and unseen): a thread of it done and not
seen stays 有结果未看 while another thread runs or the lead asks, reading the lead (its messages, the project's page, 记为看过)
sees it, and every reader (the 看板, 手上的事, the butler's snapshot and topics_list, the web page) lists it once."""
from __future__ import annotations

import os
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import UNSET_OFF, enter_context
from support.records import state_dir, write_job, write_topic
from test_project_lead import CHAT as WEB_CHAT, LEAD as WEB_LEAD, PID as WEB_PID
from test_web_sync import T0, WebCase

from covey.app.butler import butler, butler_tools
from covey.app.butler.butler_env import ButlerEnv
from covey.app.panels import digest, overview, pins
from covey.app.web import web_collect
from covey.core import board_read, butler as core_butler, butler_requests, projects
from covey.core.history_storage import append_history
from covey.core.state import DAY, write_json
from covey.core.topic_seen import read_seen

CHAT = "oc_dm"
PID = "a1b2c3d4e5f6"
LEAD = projects.lead_topic_id(CHAT, PID)
T1, T2, T3 = "a1" * 16, "a2" * 16, "a3" * 16
LOOSE = "cd" * 16
HOUR = 3600


def job(number, topic, status, ended, *, card=True):
    return {"job_id": number, "topic_id": topic, "chat_id": CHAT, "status": status, "updated_at": "2026-12-10T00:00:00Z",
            "card_message_id": f"om_card{number}" if card else "",
            "timings": {"backend_started": ended - 60, **({} if status in ("running", "queued") else {"execution_finished": ended})}}


def question(topic, at, number=1):
    return {"topic_id": topic, "created_at": at, "question_message_id": f"om_q{number}", "token": f"q{number}"}


class GroupsTest(unittest.TestCase):
    """Project unread rules on records: delegated children never leak done into LEAD; lead_attentions drives LEAD."""

    NOW = 10_000.0
    CELLS = {T1: LEAD, T2: LEAD, T3: LEAD}
    ATT = {LEAD: board_read.LeadAttention(at=9000.0, kind="report")}

    def groups(self, jobs, questions=(), seen=None, cells=CELLS, lead_attentions=None):
        return board_read.groups(list(questions), jobs, seen or {}, self.NOW, board_read.Rules(), cells,
                                 lead_attentions=lead_attentions)

    def test_a_thread_done_never_lights_lead_while_lead_attention_stays_behind_running(self):
        # Delegated child done alone produces no LEAD unseen.
        plain = self.groups([job(1, T1, "done", 9000), job(2, T2, "running", 9500)])
        self.assertEqual(board_read.unseen(plain), {})
        self.assertEqual(plain.running[LEAD]["job_id"], 2)
        # Explicit lead_attention stays in behind[LEAD] even while T2 runs.
        found = self.groups([job(1, T1, "done", 9000), job(2, T2, "running", 9500)], lead_attentions=self.ATT)
        self.assertEqual(list(board_read.unseen(found)), [LEAD])
        self.assertEqual(board_read.unseen(found, off={LEAD}), {})
        self.assertEqual(found.running[LEAD]["job_id"], 2)
        self.assertEqual(found.results, {})
        self.assertIn(LEAD, found.behind)

    def test_nor_does_the_leads_question_hide_lead_attention(self):
        found = self.groups([job(1, T1, "done", 9000)], [question(LEAD, 9500)], lead_attentions=self.ATT)
        self.assertEqual(list(found.waiting), [LEAD])
        self.assertEqual(list(board_read.unseen(found)), [LEAD])

    def test_an_ordinary_topic_waiting_or_running_keeps_no_result(self):
        found = self.groups([job(1, LOOSE, "done", 9000), job(2, "ef" * 16, "done", 9000), job(3, "ef" * 16, "running", 9500)],
                            [question(LOOSE, 9500)])
        self.assertEqual(board_read.unseen(found), {})

    def test_reading_the_lead_after_attention_sees_it_and_before_does_not(self):
        jobs = [job(1, T1, "done", 9000), job(2, T2, "running", 9500)]
        self.assertEqual(board_read.unseen(self.groups(jobs, seen={LEAD: 9100}, lead_attentions=self.ATT)), {})
        self.assertEqual(list(board_read.unseen(self.groups(jobs, seen={LEAD: 8900}, lead_attentions=self.ATT))), [LEAD])
        idle = self.groups([job(1, T1, "done", 9000)], seen={LEAD: 9100}, lead_attentions=self.ATT)
        self.assertNotIn(LEAD, idle.results)

    def test_a_done_ordinary_topic_comes_before_nothing_and_delegated_never_leaks(self):
        found = self.groups([job(1, T1, "done", 9000), job(2, T3, "failed", 9500)])
        self.assertEqual(found.results, {})

    def test_without_cells_nothing_is_behind(self):
        found = self.groups([job(1, T1, "done", 9000), job(2, T2, "running", 9500)], cells=None)
        self.assertEqual((list(board_read.unseen(found)), list(found.results)), ([T1], [T1]))


class Case(unittest.TestCase):
    """A state with the board on, 专项 on, a project with delegated T1 done + T2 running plus an explicit lead report
    note (lead_attention), and an ordinary topic done and not seen."""

    def setUp(self):
        self.state = Path(state_dir(self))
        self.addCleanup(core_butler.configure_state, core_butler.configure_state(self.state))
        env = {name: value for name, value in os.environ.items() if not name.startswith(("COVEY_", "LARK_BRIDGE_"))}
        enter_context(self, mock.patch.dict(os.environ, {**env, **UNSET_OFF, projects.ENV: "1",
                                                          "COVEY_PINNED_OVERVIEW": "1"}, clear=True))
        self.now = now = time.time()
        projects.create(self.state, {
            **projects.new_record(chat_id=CHAT, name="推理服务", project_id=PID),
            "threads": [T1, T2],
            "notes": [{"at": now - 500, "text": "阶段进展已汇总", "report": True, "kind": "milestone"}],
        })
        write_topic(self.state, topic_id=LEAD, chat_id=CHAT, harness_id="claude", project=projects.project_field(PID, projects.LEAD))
        for number, topic, status, ended in ((1, T1, "done", now - 600), (2, T2, "running", None), (3, LOOSE, "done", now - 300)):
            write_topic(self.state, topic_id=topic, chat_id=CHAT, harness_id="claude", topic_number=number, root_id=f"om_r{number}",
                        **({"origin": {"kind": "main", "by": "lead"}, "project": projects.project_field(PID, projects.MEMBER)}
                           if topic != LOOSE else {}))
            write_job(self.state, f"om_job{number}-{number}", chat_id=CHAT, topic_id=topic, job_id=number, status=status,
                      card_message_id=f"om_card{number}", harness_id="claude", final_text="实测完成，结论见下",
                      timings={"backend_started": now - 900, **({"execution_finished": ended} if ended else {})})
        long_ago = now - 30 * DAY
        write_json(self.state / pins.RECORD, {"schema_version": 1, "chat_id": CHAT, "since": long_ago, "keep_since": long_ago,
                                              "stopped_since": long_ago, "pins": [], "dismissed": {}, "results": {}})
        self.seen(LEAD, now - HOUR)  # The owner read the lead an hour ago: before the report note.

    def seen(self, topic, at):
        write_json(self.state / "topic-seen.json", {**read_seen(self.state), topic: at})

    def unseen(self):
        return set(pins.board_results(self.state, CHAT, self.now)[0])


class ReadersTest(Case):
    def test_every_reader_lists_the_project_once(self):
        self.assertEqual(self.unseen(), {LEAD, LOOSE})
        # 手上的事 over the board: 有结果 counts it and lists it, though the project's cell is pinned as at work.
        reader = overview.Overview(None, None, None, {})
        reader.link = lambda state, topic, card: ""
        board = reader.view(SimpleNamespace(state_dir=self.state), CHAT, self.now)["board"]
        self.assertEqual(board["counts"]["result"], 2)
        self.assertEqual(sorted(row["topic"] for row in board["result"]), sorted([LEAD, LOOSE]))
        # The 看板 (早晚汇总's view): one row each, not seen.
        view = digest.collect(self.state, CHAT, self.now, self.now - HOUR, self.now, board=True)
        self.assertEqual(sorted(row["topic"] for row in view["done"] if not row["seen"]), sorted([LEAD, LOOSE]))
        # The butler's snapshot includes both LEAD (via lead_attention) and LOOSE with real timestamps.
        results = butler.snapshot_groups(SimpleNamespace(state_dir=self.state), CHAT, self.now)["result"]
        self.assertEqual(set(results), {LEAD, LOOSE})
        self.assertNotIn("01-01 08:00", results[LEAD])
        # topics_list(group="result"): the project is one row under its lead's id.
        runtime = SimpleNamespace(log=lambda line: None, access=SimpleNamespace(owner_chat=lambda: CHAT, owner_space=lambda: CHAT))
        env = ButlerEnv(runtime, SimpleNamespace(harnesses={}, default="claude", target=lambda *args: None), None, None,
                        state_dir=self.state, profile="unit")
        answer = butler_tools.topics_list(env, butler_requests.Request("r1", "topics_list", {"group": "result"}, "main-1", self.now))
        self.assertEqual(answer["data"]["total"], 2)
        line = next(line for line in answer["text"].splitlines() if line.endswith(LEAD))
        self.assertTrue(line.startswith("专项 · 推理服务"), line)

    def test_reading_the_lead_sees_it_everywhere(self):
        self.seen(LEAD, self.now)
        self.assertEqual(self.unseen(), {LOOSE})

    def test_the_web_pages_record_and_view(self):
        looked = pins.board_look(self.state, CHAT, self.now)
        cells = projects.cells(self.state, CHAT)
        self.assertEqual(web_collect.unseen_keys(looked.unseen, cells), {LEAD, LOOSE})
        # unseen_keys trusts board_read directly (including blocked lead_attention).
        self.assertEqual(web_collect.unseen_keys({LEAD: {"status": "failed"}, LOOSE: {"status": "failed"}}, cells), {LEAD, LOOSE})
        running = web_collect.topic_view("running", kind="lead", unseen=True)
        self.assertEqual((running["unread_result"], running["group"]), (True, "running"))
        idle = web_collect.topic_view("idle", kind="lead", unseen=True)
        self.assertEqual((idle["unread_result"], idle["group"], idle["live"]), (True, "calm", False))
        self.assertFalse(web_collect.topic_view("idle", kind="lead")["unread_result"])
        self.assertFalse(web_collect.topic_view("done", kind="topic", unseen=True)["unread_result"])


class SeenTest(Case):
    def test_mark_seen_on_the_lead_moves_its_read_though_its_own_turns_ended_long_before(self):
        write_job(self.state, "om_lead-9", chat_id=CHAT, topic_id=LEAD, job_id=9, status="done", card_message_id="om_card9",
                  harness_id="claude", timings={"backend_started": self.now - 3 * HOUR, "execution_finished": self.now - 2 * HOUR})
        self.assertTrue(board_read.mark_seen(self.state, CHAT, LEAD, self.now))
        self.assertGreaterEqual(read_seen(self.state)[LEAD], self.now)
        self.assertEqual(self.unseen(), {LOOSE})

    def test_old_results_the_lead_was_read_after_leave_the_board(self):
        old, pid = self.now - 5 * DAY, "0f9e8d7c6b5a"
        lead, thread = projects.lead_topic_id(CHAT, pid), "b1" * 16
        projects.create(self.state, {**projects.new_record(chat_id=CHAT, name="旧专项", project_id=pid), "threads": [thread]})
        write_topic(self.state, topic_id=lead, chat_id=CHAT, harness_id="claude", project=projects.project_field(pid, projects.LEAD))
        write_topic(self.state, topic_id=thread, chat_id=CHAT, harness_id="claude", topic_number=7, root_id="om_r7",
                    origin={"kind": "main", "by": "lead"}, project=projects.project_field(pid, projects.MEMBER))
        write_job(self.state, "om_old-21", chat_id=CHAT, topic_id=thread, job_id=21, status="done", card_message_id="om_card21",
                  harness_id="claude", timings={"backend_started": old - 60, "execution_finished": old})
        write_json(self.state / pins.RECORD, {**pins.read_object(self.state / pins.RECORD),
                                              "results": {lead: {"at": old, "seen": None}}})
        self.seen(lead, old + HOUR)
        looked = pins.board_look(self.state, CHAT, self.now)
        self.assertNotIn(lead, looked.unseen)
        self.assertNotIn(lead, {row["topic"] for row in looked.rows if row["group"] == "result"})
        self.assertNotIn(lead, looked.results)  # Seen KEEP_SEEN ago: the record lets it go.

    def test_the_board_keeps_a_result_behind_work_and_it_brings_a_project_taken_off_back(self):
        looked = pins.PinnedTopics(None, None)
        looked.look(self.state, CHAT, self.now)
        self.assertIn(LEAD, looked.results)
        self.assertEqual([row["topic"] for row in looked.behind], [LEAD])
        record = pins.read_object(self.state / pins.RECORD)
        write_json(self.state / pins.RECORD, {**record, "dismissed": {LEAD: {"group": "running", "at": self.now - 2 * HOUR}}})
        self.assertIn(LEAD, self.unseen())  # Report arrived after the project was taken off: something new.
        write_json(self.state / pins.RECORD, {**record, "dismissed": {LEAD: {"group": "running", "at": self.now - 60}}})
        self.assertNotIn(LEAD, self.unseen())


class WebPageTest(WebCase):
    """The page's side: lead_attention drives lead unseen, delegated children stay unseen=False, and seen on lead clears it."""

    def test_the_lead_carries_the_projects_result_and_seen_on_it_clears_it(self):
        done, busy = "e1" * 16, "e2" * 16
        write_json(self.state / "projects" / f"{WEB_PID}.json", {
            "id": WEB_PID, "chat_id": WEB_CHAT, "name": "回归专项", "goal": "验证", "state": projects.ACTIVE,
            "lead_topic_id": WEB_LEAD, "threads": [done, busy],
            "notes": [{"at": T0 - 60, "text": "里程碑汇总已完成", "report": True, "kind": "milestone"}]})
        write_job(self.state, "k-lead", topic_id=WEB_LEAD, chat_id=WEB_CHAT, job_id=1, status="done", model="opus", message_id="om_l1",
                  timings={"backend_started": T0 - 7200, "execution_finished": T0 - 7000})
        append_history(self.state / "topics" / WEB_LEAD / "history.jsonl", "assistant", "派了两个话题", {"job_id": 1})
        for number, topic, status in ((41, done, "done"), (42, busy, "running")):
            write_topic(self.state, topic_id=topic, chat_id=WEB_CHAT, harness_id="claude", topic_number=number,
                        origin={"kind": "main", "by": "lead"},
                        project=projects.project_field(WEB_PID, projects.MEMBER), workspace_name="ws1")
            write_job(self.state, f"k-{number}", topic_id=topic, chat_id=WEB_CHAT, job_id=number, status=status, model="opus",
                      card_message_id=f"om_card{number}",
                      timings={"backend_started": T0 - 600, **({"execution_finished": T0 - 60} if status == "done" else {})})
        self.sync.push_once(T0)

        def latest(key):
            return next(item for item in reversed(self.web.items("topic")) if item["key"] == key)["data"]

        lead = latest(WEB_LEAD)
        self.assertEqual((lead["unseen"], lead["view"]["unread_result"]), (True, True))
        self.assertFalse(latest(done)["unseen"])  # Delegated child has no independent unseen.
        self.web.op("seen", 1, "op-lead-seen", WEB_LEAD)
        self.sync.inbox_once()
        self.assertEqual([(row["state"], row["message"]) for row in self.web.acks], [("done", "已记为看过")])
        self.assertGreaterEqual(read_seen(self.state)[WEB_LEAD], T0 - 60)
        self.sync.push_once(T0 + 1)
        lead = latest(WEB_LEAD)
        self.assertEqual((lead["unseen"], lead["view"]["unread_result"]), (False, False))


if __name__ == "__main__":
    unittest.main()
