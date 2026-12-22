"""What a build of a lead's page and a look at the board ask of the disk: the project's inbox once however many cards the lead
asked (app/web/web_collect.py question_sources), no topic.json for the owner's last read of the top level (core/board_read.py
top_read), and what a touch that skipped a topic says of it (app/web/web_sync.py touch_once)."""
from __future__ import annotations

import os
import threading
import time
from unittest import mock

from support.records import write_topic

from covey.app.project import project_lead
from covey.app.web import web_collect as app_collect, web_pairing
from covey.core import board_read, butler, butler_tracks, desk_state, file_cache, projects
from covey.core.jobs import job_file, topic_window
from covey.core.state import read_object, write_json

from test_project_lead import CHAT, LEAD, PID, Case
from test_web_sync import OTHER, T0, TOPIC, WebCase


class LeadCardsTest(WebCase):
    """A lead that asked eight cards, each in a turn that took two receipts of two members' ends."""
    CARDS = 8

    def setUp(self):
        super().setUp()
        file_cache.reset()
        self.addCleanup(file_cache.reset)
        self.members = [f"{n:x}" * 32 for n in range(1, 5)]
        for n, member in enumerate(self.members):
            self.thread(member, f"子话题 {n}", 40 + n, status="done")
        for n in range(self.CARDS):
            self.lead_job(f"lead-{n}", job_id=n + 1, status="continued", message_id=f"om_l{n}")
            for m in (0, 1):
                self.receipt(f"end-{n}{m}", self.members[(n + m) % 4], f"lead-{n}", T0 - 500 + n * 10 + m)
            self.card(n)

    def receipt(self, rid, member, taker, at=T0):
        write_json(project_lead.inbox_dir(self.state, PID) / f"{rid}.json",
                   {"id": rid, "kind": "thread_end", "thread": member, "text": "做完了", "at": at, "taken_by": taker})

    def card(self, n, status="answered", **fields):
        row = {"token": f"tok{n:013d}", "chat_id": CHAT, "topic_id": LEAD, "status": status, "created_at": T0 - 400 + n, "revision": 3,
               "job_id": n + 1, "job_key": f"lead-{n}", "origin": "project_ask", "question_message_id": f"om_q{n}",
               "questions": [{"id": "q1", "question": "继续？", "options": [{"label": "继续"}, {"label": "停"}]}],
               **({"answers": {"q1": {"answers": ["继续"]}}, "answered_at": T0 - 300} if status == "answered" else {}), **fields}
        write_json(self.state / "questions" / f"{row['token']}.json", row)
        return row

    def built(self):
        """({token: the card's item} of one build of the lead's page, how often it went over the inbox)."""
        collector = self.sync.collector
        state = collector.look_begins(CHAT, T0)
        records = topic_window(state, LEAD, chat_id=CHAT)
        with mock.patch.object(project_lead, "_inbox_records", wraps=project_lead._inbox_records) as scans:
            items = collector.topic_items(state, CHAT, LEAD, records, T0)
        return {item["key"]: item["data"] for item in items if item["type"] == "question"}, scans.call_count

    def sources(self, item):
        return [each["topic_key"] for each in item.get("source_topics") or ()]

    def test_the_cards_are_told_from_one_read_of_the_inbox_as_they_were_one_by_one(self):
        cards, scans = self.built()
        self.assertEqual((len(cards), scans), (self.CARDS, 1))
        records = topic_window(self.state, LEAD, chat_id=CHAT)
        for n in range(self.CARDS):
            row = read_object(self.state / "questions" / f"tok{n:013d}.json")
            alone = web_pairing.question(row, LEAD, 0, PID, 0, records, [row], state=self.state, now=T0)
            self.assertEqual(sorted(self.sources(alone)), sorted({self.members[n % 4], self.members[(n + 1) % 4]}))
            for field in ("source_topic_key", "source_topics"):
                self.assertEqual(cards[row["token"]][field], alone[field])
        again, scans = self.built()
        self.assertEqual((again, scans), (cards, 0))  # Settled, and their turns ended: kept.

    def test_a_kept_card_shows_its_topics_as_they_are_now(self):
        token, member = f"tok{0:013d}", self.members[0]
        self.assertEqual({each["title"] for each in self.built()[0][token]["source_topics"]}, {"子话题 0", "子话题 1"})
        path = self.state / "topics" / member / "topic.json"
        write_json(path, {**read_object(path), "custom_title": "新名字"})
        desk_state.set_custody(self.state, member, desk_state.CUSTODY_OWNER, by="owner_takeover")
        cards, scans = self.built()
        shown = next(each for each in cards[token]["source_topics"] if each["topic_key"] == member)
        self.assertEqual((shown["title"], shown["custody"], scans), ("新名字", desk_state.CUSTODY_OWNER, 0))

    def test_a_card_written_again_and_one_kept_too_long_are_looked_for_again(self):
        self.built()
        self.card(0, revision=4, source_topics=[self.members[3]])
        cards, scans = self.built()
        self.assertEqual((self.sources(cards[f"tok{0:013d}"])[0], scans), (self.members[3], 1))
        self.assertEqual(self.built()[1], 0)
        self.receipt("end-late", self.members[3], "lead-1")  # As if the read before had failed on this one.
        self.assertEqual(self.built()[1], 0)
        with mock.patch.object(app_collect, "QUESTION_REFS_SECONDS", 0.0):
            cards, scans = self.built()
        self.assertEqual(scans, 1)
        self.assertIn(self.members[3], self.sources(cards[f"tok{1:013d}"]))

    def test_an_open_card_and_one_whose_turn_gives_its_receipts_back_are_not_kept(self):
        self.card(0, status="pending")
        job_file(self.state, "lead-1").unlink()
        self.lead_job("lead-1", job_id=2, status="failed", message_id="om_l1")
        for gone in ("end-10", "end-11"):  # The next turn took what the failed one had been given.
            self.assertEqual(self.built()[1], 1)
            path = project_lead.inbox_dir(self.state, PID) / f"{gone}.json"
            write_json(path, {**read_object(path), "taken_by": "lead-next"})
        self.receipt("end-more", self.members[3], "lead-0")  # The turn of the open card reads on.
        cards, scans = self.built()
        self.assertEqual(scans, 1)
        self.assertEqual(self.sources(cards[f"tok{1:013d}"]), [])
        self.assertIn(self.members[3], self.sources(cards[f"tok{0:013d}"]))

    def test_no_turn_asked_for_reads_nothing(self):
        with mock.patch.object(project_lead, "_inbox_records", side_effect=AssertionError("the inbox was read")), \
                mock.patch.object(project_lead, "archived", side_effect=AssertionError("the archive was read")):
            self.assertEqual(project_lead.taken_by_turn(self.state, PID, ()), {})
            self.assertEqual(project_lead.taken_by_turn(self.state, PID, ("", None)), {})


class TopReadTest(Case):
    """``top_read`` against the rule it was before: every topic of topic-seen.json asked its ``traits``."""

    def setUp(self):
        super().setUp()
        self.topics = {"butler": butler.butler_topic_id(CHAT), "lead": LEAD, "topic": TOPIC, "unwritten": OTHER, "channel": "ch-" + "a" * 29,
                       "track": butler_tracks.track_topic_id(CHAT, 1)}
        self.thread("e" * 32, "成员", 9)
        self.topics["member"] = "e" * 32
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=7)
        for name, chat, fields in (("done", CHAT, {"state": projects.DONE}), ("cancelled", CHAT, {"state": projects.CANCELLED}),
                                   ("elsewhere", "oc_other", {}), ("group", CHAT, {"mode": projects.MODE_GROUP, "lead_topic_id": ""})):
            pid = projects.new_id()
            lead = projects.lead_topic_id(chat, pid)
            projects.create(self.state, {**projects.new_record(chat_id=chat, name=name, project_id=pid), **fields,
                                         **({"former_lead_topic_id": lead} if name == "group" else {})})
            write_topic(self.state, topic_id=lead, chat_id=chat, harness_id="claude", project=projects.project_field(pid, projects.LEAD))
            self.topics[name] = lead

    def test_it_counts_the_topics_of_the_top_level_and_no_other_whatever_is_on(self):
        for env in ({}, {projects.ENV: "0"}, {butler_tracks.ENV: "0"}, {butler_tracks.ENV: "1"}, {butler.ENV: "0"}):
            with self.subTest(env=env), mock.patch.dict(os.environ, env):
                counted = {name for name, topic in self.topics.items() if board_read.top_read({topic: 5.0}, CHAT)}
                self.assertEqual(counted, {name for name, topic in self.topics.items() if butler.traits(topic, CHAT).top_level})
                self.assertLessEqual({"butler", "lead", "done", "cancelled", "group"}, counted)
                self.assertFalse({"topic", "unwritten", "member", "elsewhere", "channel"} & counted)
        self.assertEqual(board_read.top_read({}, CHAT), 0.0)
        self.assertEqual(board_read.top_read({LEAD: 3.0, self.topics["butler"]: 4.0, TOPIC: 9.0}, CHAT), 4.0)

    def test_it_asks_no_topic_json_however_many_topics_were_read(self):
        seen = {**{f"{n:032x}": float(n) for n in range(2000)}, LEAD: 7.0}
        with mock.patch.object(projects, "topic_project", side_effect=AssertionError("a topic was asked")):
            self.assertEqual(board_read.top_read(seen, CHAT), 7.0)

    def test_an_ordinary_topic_is_asked_of_the_disk_once_and_a_track_goes_by_its_switch(self):
        with mock.patch.object(projects, "topic_project", wraps=projects.topic_project) as asked:
            self.assertIs(butler.traits(TOPIC, CHAT), butler.TOPIC)
        self.assertEqual(asked.call_count, 1)
        for on, row in (("1", butler.BUTLER_TRACK), ("0", butler.TOPIC)):
            with mock.patch.dict(os.environ, {butler_tracks.ENV: on}):
                self.assertIs(butler.traits(self.topics["track"], CHAT), row)


class SkippedTouchTest(WebCase):
    def test_an_operations_touch_is_not_said_done_while_its_topic_was_left_to_the_quick_look(self):
        self.topic()
        self.topic(OTHER, number=8, title="写周报")
        self.sync.push_once(T0)
        hang = threading.Event()
        self.addCleanup(hang.set)
        reader = threading.Thread(target=hang.wait, args=(10,), daemon=True)
        reader.start()
        self.sync.touch_hung[TOPIC] = reader
        self.sync.touch_marks.update({TOPIC: ("say", 1, time.monotonic()), OTHER: ("say", 2, time.monotonic())})
        self.sync.next_marks[TOPIC] = ("answer", 1, time.monotonic(), 0.1)
        self.sync.touch_soon([TOPIC, OTHER])
        self.sync.touch_once(T0 + 1)
        said = [line for line in self.logs if line.startswith("web op ")]
        self.assertEqual([line.split(" touch=")[0] for line in said], ["web op say seq=2"])
        self.assertEqual((set(self.sync.touch_marks), set(self.sync.next_marks)), ({TOPIC}, {TOPIC}))
        hang.set()
        reader.join(5)
        self.sync.touch_soon([TOPIC])
        self.sync.touch_once(T0 + 2)
        self.assertTrue(any(line.startswith("web op say seq=1 touch=") for line in self.logs))
        self.assertEqual((self.sync.touch_marks, self.sync.next_marks), ({}, {}))
