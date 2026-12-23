"""What building the web page's projects asks of the disk and of the interpreter (app/web/web_collect.py project_items): the
supplements' folder gone over once at the most, nothing read of a mainline's topics that it does not show, how many members are
托管 not counted at every look, the receipts not kept twice; and that what is shown is what it was. The quick look did these
again for each topic of a project of a thousand, every second, and was left behind as stuck at: projects. And of a machine with more
topics than the page's copy has places (core/file_cache.py MAX_ENTRIES): its old topics take none of them."""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
import unittest

from support.records import write_job, write_topic
from support.state_db import db_home, file_home

from covey.app.project import project_facts, project_lead
from covey.app.web import web_collect as app_collect
from covey.core import (ask_kinds, board_read, checkpoint, deliveries, desk_state, file_cache, projects, state_adapter, state_router,
                        store, topics)
from covey.core.jobs import job_key, topic_window
from covey.core.state import write_json

from test_project_lead import CHAT, LEAD, PID
from test_project_lead_goals import COLLAB, actions
from test_web_sync import WebCase

HOUR = 3600


class LongProjectTest(WebCase):
    """A project of six topics, each on its mainline: two run with supplements sent into them, the rest ended."""
    MEMBERS = tuple(f"{n:x}" * 32 for n in range(1, 7))

    def setUp(self):
        super().setUp()
        mock.patch.dict(os.environ, COLLAB).start()
        self.addCleanup(mock.patch.stopall)
        file_cache.reset()
        self.addCleanup(file_cache.reset)
        file_cache.enable()
        self.base = time.time()
        for n, topic in enumerate(self.MEMBERS):
            path = self.state / "checkpoints" / f"c{n}.json"
            write_json(path, {"phase": "收尾", "artifacts": [f"报告 {n}"]})
            fields = ({"status": "running", "phase": "改代码", "timings": {"backend_started": self.base - HOUR + n}} if n < 2 else
                      {"status": "done", "timings": {"execution_finished": self.base - n * HOUR},
                       "delivery": {"commit": f"abc123{n}", "deployed": "", "verified": "单测通过"}})
            self.thread(topic, f"子话题 {n}", 40 + n, message_id=f"om_{n}", checkpoint_path=str(path), **fields)
        projects.update(self.state, PID, lambda record: actions().apply(record, [
            {"title": "推进重设计", "topics": list(self.MEMBERS), "track": "mainline", "next_step": "合入返工"}], now=self.base - 5 * HOUR))
        for n in (0, 0, 1):  # Two into the first, one into the second.
            self.supplement(n)
        self.supplement(0, merged=True)
        self.supplement(1, status="failed")

    def supplement(self, n, status="sent", **fields):
        self.sent = getattr(self, "sent", 0) + 1
        deliveries.save_delivery(deliveries.delivery_path(self.state, self.MEMBERS[n], f"om_s{self.sent}"),
                                 {"status": status, "job_key": f"k-{self.MEMBERS[n][:4]}", "topic_id": self.MEMBERS[n], "text": "补充", **fields})

    def built(self, force=True):
        """The project's item of one quick look's step."""
        collector = self.sync.collector
        with file_cache.reading():
            state = collector.look_begins(CHAT, time.time())
            collector.desk = None
            [item] = [item for item in collector.project_items(state, CHAT, force=force) if item["key"] == PID]
        return item["data"]

    def test_a_build_goes_over_the_supplements_once_at_the_most_and_reads_no_checkpoint(self):
        seen = []

        def reads(path, *args, **kwargs):
            seen.append(str(path))
            return checkpoint.read_checkpoint(path, *args, **kwargs)
        with mock.patch.object(deliveries, "written_since", wraps=deliveries.written_since) as scans, \
                mock.patch.object(project_lead, "read_checkpoint", side_effect=reads):
            item = self.built()
        self.assertEqual([row["mainline"]["running"] for row in item["actions"] if row.get("mainline")], [2])
        self.assertLessEqual(scans.call_count, 1)
        self.assertEqual(seen, [])  # What it shows of a mainline is in the job records.

    def test_the_packs_rows_share_one_scan_and_count_what_each_topic_was_sent(self):
        with mock.patch.object(deliveries, "written_since", wraps=deliveries.written_since) as scans, \
                mock.patch.object(desk_state, "_parse_map", wraps=desk_state._parse_map) as parses:
            rows = project_lead.member_rows(self.state, self.reload())
        self.assertEqual([row["steers"] for row in rows], [2, 1, 0, 0, 0, 0])
        self.assertEqual((scans.call_count, parses.call_count), (1, 1))
        self.assertEqual(rows, [project_lead.member_row(self.state, topic) for topic in self.MEMBERS])
        self.assertEqual(project_lead.member_rows(self.state, {**self.reload(), "threads": []}), [])

    def test_a_mainline_read_alone_says_what_it_says_from_the_packs_rows(self):
        topic, now = self.MEMBERS[0], self.base
        question = {"token": "q-1", "topic_id": topic, "chat_id": CHAT, "job_id": 90, "status": "pending", "created_at": now,
                    "questions": [{"id": "q1", "question": "选 A 还是 B"}]}
        held = {"triage": {"state": "held", "at": now, "deadline": now + 60, "project": PID}}
        ended = {"timings": {"execution_finished": now - HOUR}}
        for number, (name, job, asked) in enumerate((("running", {"status": "running"}, {}), ("running and asking", {"status": "running"}, question),
                                 ("queued", {"status": "queued"}, {}), ("asking", {"status": "waiting_user"}, question),
                                 ("asking the lead", {"status": "waiting_user"}, {**question, **held}),
                                 ("set aside", {"status": "waiting_user"}, {**question, "status": "set_aside"}),
                                 ("workspace", {"status": "waiting_workspace"}, {}), ("done", {"status": "done", **ended}, {}),
                                 ("failed", {"status": "failed", **ended}, {}),
                                 ("retry to come", {"status": "failed", "auto_retry_state": "pending", **ended}, {}),
                                 ("continued", {"status": "continued", **ended}, {}), ("cancelled", {"status": "cancelled", **ended}, {})), 90):
            with self.subTest(name):
                write_job(self.state, f"k-{number}", topic_id=topic, chat_id=CHAT, job_id=number, **job)
                (self.state / "questions").mkdir(exist_ok=True)
                write_json(self.state / "questions" / "q-1.json", {**(asked or {**question, "status": "answered"}), "job_id": number})
                record = self.reload()
                rows = project_lead.member_rows(self.state, record)
                self.assertEqual(project_lead.mainline_view(self.state, record, now=now), project_lead.mainline_view(self.state, record, rows, now=now))

    def test_the_delivered_turns_are_one_query_in_the_projects_order(self):
        record = {**self.reload(), "threads": [self.MEMBERS[4], self.MEMBERS[2], self.MEMBERS[0], self.MEMBERS[5], self.MEMBERS[3]]}
        with mock.patch.object(project_lead, "topic_job_records", wraps=project_lead.topic_job_records) as reads:
            turns = [(topic, job["job_id"], delivery["commit"]) for topic, job, delivery in project_lead.delivered_turns(self.state, record)]
        self.assertEqual(turns, [(self.MEMBERS[n], 40 + n, f"abc123{n}") for n in (4, 2, 5, 3)])
        self.assertEqual(reads.call_count, 1)

    def test_the_members_custody_is_counted_again_only_when_it_may_have_changed(self):
        shared, started = self.sync.collector.shared, len(self.MEMBERS)

        def look(aged=None):
            """(托管 of the item, how many topics it was worked out for) of a look ``aged`` = (seconds since the last change, since the count)."""
            if aged is not None:
                basis, _, _, count = shared.custody_counts[PID]
                clock = time.monotonic()
                shared.custody_counts[PID] = (basis, clock - aged[0], clock - aged[1], count)
            with mock.patch.object(desk_state, "effective_custody", wraps=desk_state.effective_custody) as asked:
                item = self.built(force=False)
            return item["delegated_count"], item["owner_driven_count"], asked.call_count
        self.assertEqual(look(), (6, 0, started))
        self.assertEqual(look(), (6, 0, started))  # A moment after the start the topics may still be being written.
        self.assertEqual(look((10, 1)), (6, 0, 0))  # Settled: as counted.
        self.assertEqual(look((10, 1)), (6, 0, 0))
        desk_state.set_custody(self.state, self.MEMBERS[3], desk_state.CUSTODY_OWNER, by="owner_takeover", now=self.base)
        self.assertEqual(look(), (5, 1, started))  # Handed over on the desk: at the next look.
        self.assertEqual(look((10, 1)), (5, 1, 0))
        self.thread("7" * 32, "新加入", 47, status="done")
        self.assertEqual(look(), (6, 1, started + 1))  # A member more: at the next look.
        self.assertEqual(look((100, 1)), (6, 1, 0))
        self.assertEqual(look((100, app_collect.CUSTODY_SECONDS + 1)), (6, 1, started + 1))  # And now and then anyhow.
        self.assertGreater(app_collect.CUSTODY_SECONDS / 2, file_cache.HOT_FOR)  # Else the copy's thread looks at each file every second.

    def test_the_receipts_are_kept_as_read_and_not_once_more_as_bytes(self):
        folder = project_lead.inbox_dir(self.state, PID)
        for n in range(5):
            write_json(folder / f"end-{n}.json", {"id": f"end-{n}", "kind": "thread_end", "thread": self.MEMBERS[2], "text": "做完了", "at": self.base + n})
        self.built()
        kept = [str(path) for path in file_cache._cache.entries]
        self.assertIn(str(projects.record_path(self.state, PID)), kept)
        self.assertEqual([path for path in kept if path.startswith(str(folder) + os.sep)], [])
        with file_cache.reading():
            self.assertEqual([item["id"] for item in self.sync.collector.inbox_of(self.state, PID)], [f"end-{n}" for n in range(5)])
            write_json(folder / "end-2.json", {"id": "end-2", "kind": "thread_end", "thread": self.MEMBERS[2], "text": "改过", "at": self.base + 2,
                                               "taken_by": "lead-1"})
            self.assertEqual(self.sync.collector.inbox_of(self.state, PID)[2]["text"], "改过")  # A new inode: read again.

    def test_the_leads_wake_ups_find_their_turns_without_going_over_them_all_for_each(self):
        def look(count):
            """({body of each 派出了 line: when it began}, how many job keys were made) of a build of the lead's page with ``count`` wake-ups."""
            wakes = {}
            for n in range(count):
                self.lead_job(f"k-wake-{n}", job_id=100 + n, status="done", message_id=f"om_w{n}", timings={"backend_started": self.base - 5000 + n})
                wakes[job_key(f"om_w{n}", 100 + n)] = [{"key": self.MEMBERS[0], "number": n + 1, "title": "小修"}]
            wakes["gone"] = [{"key": self.MEMBERS[0], "number": 0, "title": "记录没了"}]
            collector = self.sync.collector
            state = collector.look_begins(CHAT, time.time())
            records = topic_window(state, LEAD, chat_id=CHAT)
            with mock.patch.object(app_collect.Collector, "_lead_starts", return_value=wakes), \
                    mock.patch.object(app_collect, "job_key", wraps=job_key) as made:
                items = collector.topic_items(state, CHAT, LEAD, records, time.time())
            return {item["data"]["body"]: item["data"]["started_at"] for item in items
                    if item["type"] == "turn" and str(item["data"].get("body")).startswith("负责人派出了")}, made.call_count
        shown, few = look(20)
        self.assertEqual(shown, {**{f"负责人派出了 T{n + 1} 小修": self.base - 5000 + n for n in range(20)}, "负责人派出了 记录没了": 0})
        _, many = look(60)
        self.assertLess(many, few * 4)  # As many again as there are turns, not turns times wake-ups.

    def test_a_quick_look_goes_by_the_storage_mode_of_a_moment_ago(self):
        """``state_adapter.is_db_mode`` looks at mode.json every time: what the quick look reads only to show it goes by recent_mode_of."""
        asked = set()

        def mode(state_dir):
            frame = sys._getframe(1)
            while frame.f_code.co_name == "_mock_call" or "mock.py" in frame.f_code.co_filename:
                frame = frame.f_back
            asked.add(f"{Path(frame.f_code.co_filename).stem}.{frame.f_code.co_name}")
            return state_adapter.mode_of(state_dir) == "db"
        self.topic()
        write_json(project_lead.inbox_dir(self.state, PID) / "end-1.json",
                   {"id": "end-1", "kind": "thread_end", "thread": self.MEMBERS[2], "text": "做完了", "at": self.base})
        with mock.patch.object(state_adapter, "is_db_mode", side_effect=mode), file_cache.reading():
            self.sync.collector.collect_hot(CHAT, time.time())
        self.assertEqual(sorted(asked), [])

    def test_the_minutes_line_has_the_panels_time_and_a_look_given_up_is_at_nothing(self):
        collector, now = self.sync.collector, [100.0]
        self.topic()

        def panels():
            self.assertEqual(collector.doing, "panels")
            now[0] += 7.0
            return 0
        with mock.patch.object(app_collect.time, "monotonic", lambda: now[0]), mock.patch.object(self.sync, "push_panels", panels):
            self.sync.push_hot(self.base)
            self.assertEqual(collector.doing, "")
            now[0] += 50.0  # The wait after the step is no part of it.
            self.assertEqual(collector.phases().get("panels"), 7.0)

        def busy(state, chat, include_quiet=False):
            now[0] += 3.0
            raise store.Busy("jobs")
        with mock.patch.object(app_collect.time, "monotonic", lambda: now[0]), mock.patch.object(board_read, "running_jobs", busy):
            self.assertEqual(self.sync.push_hot(self.base), 0)
            self.assertEqual((collector.gave_up, collector.doing), (True, ""))
            now[0] += 50.0
            self.assertEqual(collector.phases(), {"room and collaborations": 0.0, "indexes": 3.0})


    def test_a_closed_projects_files_take_no_place_and_a_change_of_one_still_shows(self):
        """Looked at once a minute, five of each: a few thousand closed projects' pushed out what is read every second."""
        project_memory = app_collect.project_memory
        collector, state, closed = self.sync.collector, self.state, "c0ffee654321"
        for state_word, places in ((projects.DONE, False), (projects.ACTIVE, True)):  # One in progress keeps its places: looked at every second.
            record = {"id": closed, "chat_id": CHAT, "name": "做完的", "state": state_word, "threads": [], "created_at": 1.0, "updated_at": 2.0}

            def look():
                with file_cache.reading():
                    collector.look_begins(CHAT, time.time())
                    [item] = collector.project_items(state, CHAT, [record])
                return item["data"]
            with self.subTest(state=state_word), mock.patch.object(app_collect, "PROJECTS_SECONDS", -1):  # Every look is the minute's.
                file_cache.reset()
                cache = file_cache.enable()
                first = look()
                with cache.lock:
                    for key in list(cache.entries):
                        cache._pop(key)
                with mock.patch.object(project_memory, "entries", side_effect=AssertionError("built again")):
                    self.assertIs(look(), first)
                folder = os.path.dirname(str(project_memory.memory_path(state, closed))) + os.sep
                self.assertEqual(any(key.startswith(folder) for key in cache.entries), places)
                write_json(project_memory.meta_path(state, closed), {"revision": state_word})
                self.assertIsNot(look(), first)


class ReadsOnceTest(unittest.TestCase):
    """The small reads a page repeats: for one topic of the desk, of a topic.json that did not move, of the same words."""

    def test_one_topics_desk_entry_is_made_without_the_others(self):
        state = file_home(self).state
        for n in range(1, 9):
            desk_state.set_custody(state, f"{n}" * 32, desk_state.CUSTODY_OWNER, by="owner_takeover", now=1000.0 + n)
        whole = desk_state.read_all(state)
        with mock.patch.object(desk_state, "_parse_entry", wraps=desk_state._parse_entry) as made:
            self.assertEqual(desk_state.read_entry(state, "3" * 32), whole["3" * 32])
        self.assertEqual(made.call_count, 1)
        self.assertIsNone(desk_state.read_entry(state, "f" * 32))
        write_json(desk_state.path(state), {"schema_version": 1, "topics": {"3" * 32: "坏的"}})
        self.assertIsNone(desk_state.read_entry(state, "3" * 32))
        write_json(desk_state.path(state), {"schema_version": 1, "topics": []})
        self.assertIsNone(desk_state.read_entry(state, "3" * 32))

    def test_a_topics_branch_is_parsed_again_only_when_its_file_changed(self):
        state, topic = file_home(self).state, "a" * 32
        write_topic(state, topic_id=topic, chat_id=CHAT, delivery_mode=topics.BRANCH_QUIET, branch={"state": "open", "mode": "quiet"})
        self.assertTrue(topics.is_branch_quiet(state, topic))
        with mock.patch.object(json, "loads", wraps=json.loads) as parses:
            for _ in range(5):
                self.assertTrue(topics.is_branch_quiet(state, topic))
                self.assertEqual(topics.topic_delivery_mode(state, topic), topics.BRANCH_QUIET)
                self.assertEqual(topics.topic_branch_meta(state, topic), {"state": "open", "mode": "quiet"})
        self.assertEqual(sum("branch" in str(call.args[0]) for call in parses.call_args_list), 0)
        topics.topic_branch_meta(state, topic)["state"] = "mine"  # A copy: what is kept stays as read.
        self.assertEqual(topics.topic_branch_meta(state, topic)["state"], "open")
        write_topic(state, topic_id=topic, chat_id=CHAT, delivery_mode=topics.BRANCH_QUIET, root_id="om_root", branch={"state": "merged"})
        self.assertFalse(topics.is_branch_quiet(state, topic))
        self.assertEqual(topics.topic_branch_meta(state, topic), {"state": "merged"})

    def test_the_same_words_are_told_apart_once(self):
        text, searched = f"是否部署上线，{time.time()}", []
        kind = ask_kinds.classify(text + "。")
        first = ask_kinds.ORDER[0]
        real = ask_kinds.PATTERNS[first]
        with mock.patch.dict(ask_kinds.PATTERNS, {first: SimpleNamespace(search=lambda words: (searched.append(words), real.search(words))[1])}):
            self.assertEqual([ask_kinds.classify(text) for _ in range(4)], [kind] * 4)
        self.assertEqual(searched, [text])
        self.assertEqual([ask_kinds.classify(each) for each in ("", "  ", None, 3)], [""] * 4)


class BothModesTest(unittest.TestCase):
    """Files and the state database answer alike, and a read only for show looks at mode.json no more than a second ago."""

    def check(self, state):
        topic, other, began = "a" * 32, "b" * 32, time.time()
        for n, name in enumerate((topic, other, topic)):
            write_job(state, f"k-{n}", topic_id=name, chat_id=CHAT, job_id=n + 1, status="done", delivery={"commit": f"abc{n}", "verified": "单测通过"})
            deliveries.save_delivery(deliveries.delivery_path(state, name, f"om_{n}"), {"status": "sent", "job_key": f"k-{n % 2}", "topic_id": name})
        names = [path.name for path in deliveries.written_since(state, began - 60)]
        self.assertEqual(len(names), 3)
        self.assertEqual(deliveries.written_since(state, began + HOUR, read=True), [])
        with mock.patch.object(state_adapter, "MODE_KEPT", 3600.0), file_cache.reading():
            state_adapter.recent_mode_of(state)
            with mock.patch.object(state_adapter, "mode_of", wraps=state_adapter.mode_of) as looks:
                self.assertEqual([path.name for path in deliveries.written_since(state, began - 60, read=True)], names)
                self.assertEqual(looks.call_count, 0)
                self.assertEqual([path.name for path in deliveries.written_since(state, began - 60)], names)
                self.assertGreaterEqual(looks.call_count, 1)  # What a write is based on asks the disk, inside the scope too.
        running = [{"key": "k-0", "timings": {}}, {"key": "k-1", "timings": {}}, {"key": "k-9", "timings": {}}]
        self.assertEqual(project_lead.steer_counts(state, running), {"k-0": 2, "k-1": 1, "k-9": 0})
        self.assertEqual(project_lead.steer_counts(state, [{}]), {})
        turns = [(name, job["job_id"]) for name, job, _ in project_lead.delivered_turns(state, {"threads": [other, topic, "c" * 32]})]
        self.assertEqual(turns, [(other, 2), (topic, 1), (topic, 3)])

    def test_files(self):
        self.check(file_home(self).state)

    def test_the_state_database(self):
        self.check(db_home(self).state)


def member_id(n) -> str:
    return f"{n:032x}"


def reads_of(state, seen):
    """The reads of a topic.json, whichever way the state is stored: file_cache.read_object_cached takes both."""
    real = file_cache.read_object_cached

    def read(path, copy_result=True):
        if str(path).startswith(str(Path(state) / "topics") + os.sep):
            seen.append(Path(path).parent.name)
        return real(path, copy_result=copy_result)
    return mock.patch.object(file_cache, "read_object_cached", side_effect=read)


class HiddenBranchTest(unittest.TestCase):
    """core/topics.py is_branch_hidden: what the lists leave out as a branch, asked in one place and with one read."""
    QUIET = {"delivery_mode": topics.BRANCH_QUIET, "branched_from": {"key": "a" * 32}}
    ORIGIN = {"kind": "main", "by": "lead"}
    ROWS = {  # name: (topic.json, left out, left out where the quiet ones are shown)
        "made as no branch": ({"origin": ORIGIN}, False, False),
        "an old topic of no known origin": ({}, False, False),
        "a quiet branch": ({"origin": ORIGIN, **QUIET, "branch": {"state": "exploring"}}, True, False),
        "a quiet one with a thread in Feishu": ({"origin": ORIGIN, **QUIET, "root_id": "om_root", "branch": {"state": "merged"}}, False, False),
        "a discarded one": ({"origin": ORIGIN, **QUIET, "branch": {"state": "discarded"}}, True, True),
        "a discarded one with a thread": ({"origin": ORIGIN, "root_id": "om_root", "branched_from": {"key": "a" * 32},
                                           "branch": {"state": "discarded"}}, True, True),
        "a branch field that is none": ({"origin": ORIGIN, "branch": "坏的"}, False, False),
    }

    def check(self, state):
        for n, (name, (fields, left_out, with_quiet)) in enumerate(self.ROWS.items(), 1):
            with self.subTest(name):
                topic, seen = member_id(n), []
                write_topic(state, topic_id=topic, chat_id=CHAT, **fields)
                for include_quiet, wanted in ((False, left_out), (True, with_quiet)):
                    del seen[:]
                    with reads_of(state, seen):
                        self.assertIs(topics.is_branch_hidden(state, topic, include_quiet=include_quiet), wanted)
                    self.assertLessEqual(len(seen), 1)
                    self.assertIs(topics.is_branch_discarded(state, topic) or (not include_quiet and topics.is_branch_quiet(state, topic)), wanted)
        for odd in (None, "", 3, "a/b", ".."):
            self.assertFalse(topics.is_branch_hidden(state, odd))
        self.assertFalse(topics.is_branch_hidden(state, "f" * 32))  # No such topic.
        self.assertFalse(topics.is_branch_hidden("", member_id(1)))

    def test_files(self):
        self.check(file_home(self).state)

    def test_the_state_database(self):
        state = db_home(self).state
        self.check(state)
        calls = []
        real = state_router.read_routed_json
        with mock.patch.object(state_router, "read_routed_json", side_effect=lambda path: (calls.append(str(path)), real(path))[1]):
            self.assertTrue(topics.is_branch_hidden(state, member_id(3)))  # Quiet: both questions are asked of it.
        self.assertEqual(len(calls), 1)  # One call to the service, not one a question.

    def test_a_board_asks_the_database_once_about_each_topic(self):
        state = db_home(self).state
        for n in range(1, 4):
            write_topic(state, topic_id=member_id(n), chat_id=CHAT, origin=self.ORIGIN, branched_from={"key": "a" * 32}, branch={"state": "merged"})
            write_json(state / "questions" / f"q-{n}.json", {"token": f"q-{n}", "topic_id": member_id(n), "chat_id": CHAT, "job_id": n,
                       "status": "pending", "created_at": 1000.0 + n, "question_message_id": f"om_q{n}",
                       "questions": [{"id": "q1", "question": "选 A 还是 B"}]})
        calls, real = [], state_router.read_routed_json
        with mock.patch.object(state_router, "read_routed_json", side_effect=lambda path: (calls.append(Path(path).name), real(path))[1]):
            self.assertEqual(sorted(board_read.topic_questions(state, CHAT)), [member_id(n) for n in range(1, 4)])
        self.assertEqual(calls.count("topic.json"), 3)

    def test_only_what_never_changes_is_remembered(self):
        state, seen = file_home(self).state, []
        plain, branch, young = (member_id(n) for n in (1, 2, 3))
        write_topic(state, topic_id=plain, chat_id=CHAT, origin=self.ORIGIN)
        write_topic(state, topic_id=branch, chat_id=CHAT, origin=self.ORIGIN, branched_from={"key": plain}, branch={"state": "merged"})
        write_topic(state, topic_id=young, chat_id=CHAT)  # Being made: its origin and what it branched from are not written yet.
        with reads_of(state, seen):
            self.assertEqual([[topics.is_branch_hidden(state, topic) for topic in (plain, branch, young)] for _ in range(3)], [[False] * 3] * 3)
        self.assertEqual([seen.count(topic) for topic in (plain, branch, young)], [1, 3, 3])
        write_topic(state, topic_id=branch, chat_id=CHAT, origin=self.ORIGIN, branched_from={"key": plain}, branch={"state": "discarded"})
        write_topic(state, topic_id=young, chat_id=CHAT, origin=self.ORIGIN, **self.QUIET)
        self.assertEqual([topics.is_branch_hidden(state, topic) for topic in (plain, branch, young)], [False, True, True])


class ManyTopicsTest(unittest.TestCase):
    """More member topics than the page's copy has places: a look over them all pushes nothing out of it."""
    PLACES = 60
    MEMBERS = [member_id(n) for n in range(1, 201)]
    # By place in ``threads``: a discarded branch, a quiet one, one whose file says no project, one handed to the owner on the desk.
    DISCARDED, QUIET, STRAY, TAKEN = 195, 198, 5, 100

    def setUp(self):
        mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_TOPIC_FIRST": "1"}).start()
        self.addCleanup(mock.patch.stopall)

    def build(self, state):
        lead = projects.lead_topic_id(CHAT, PID)
        write_json(projects.record_path(state, PID), {"id": PID, "chat_id": CHAT, "name": "大专项", "state": "active", "lead_topic_id": lead,
                                                      "threads": self.MEMBERS, "created_at": 1.0, "updated_at": 2.0})
        for n, topic in enumerate(self.MEMBERS):
            write_topic(state, topic_id=topic, chat_id=CHAT, topic_number=n + 1, origin={"kind": "main", **({} if n % 4 == 0 else {"by": "lead"}),
                                                                                         **({"message_id": f"om_{n}"} if n % 4 == 0 else {})},
                        **({} if n == self.STRAY else {"project": {"id": PID, "role": "thread"}}),
                        **({"branched_from": {"key": member_id(1)}, "branch": {"state": "discarded"}} if n == self.DISCARDED else {}),
                        **({"branched_from": {"key": member_id(1)}, "delivery_mode": topics.BRANCH_QUIET} if n == self.QUIET else {}))
        desk_state.set_custody(state, self.MEMBERS[self.TAKEN + 1], desk_state.CUSTODY_OWNER, by="owner_takeover", now=1000.0)
        write_job(state, "k-run", topic_id=self.MEMBERS[3], chat_id=CHAT, job_id=1, status="running")
        write_job(state, "k-wait", topic_id=self.MEMBERS[7], chat_id=CHAT, job_id=2, status="waiting_user")
        shown = [n for n in range(len(self.MEMBERS)) if n not in (self.DISCARDED, self.QUIET)]
        self.shown = [self.MEMBERS[n] for n in (3, 7, *shown[-(project_facts.MEMBER_CAP - 2):])]
        self.total = len(shown)
        # As the general way tells each, every topic.json read for it.
        self.delegated = [topic for topic in self.MEMBERS if desk_state.effective_custody(state, topic) == desk_state.CUSTODY_DELEGATED]
        self.assertEqual(len(self.delegated), 150 - 2)  # The stray one and the one taken over are the owner's.
        return projects.read_record(state, PID)

    def looks(self, state, record):
        """{what is asked: (its answer, how many topic.json it reads)} of each reader of all the members, one after the other."""
        collector = app_collect.Collector(SimpleNamespace(state_dir=str(state), topics=None, runtime=None))
        found = {}

        def ask(name, step):
            seen = []
            with reads_of(state, seen):
                answer = step()
            found[name] = (answer, len(seen))
        for turn in ("first", "again"):
            collector.shared.custody_counts.clear()  # As once CUSTODY_SECONDS are over.
            entries = desk_state.read_all(state)
            ask(f"shown {turn}", lambda: project_facts.member_topics(state, record, need_total=False))
            ask(f"counted {turn}", lambda: project_facts.member_topics(state, record))
            ask(f"custody {turn}", lambda: collector.delegated_count(state, PID, record["threads"], entries))
            ask(f"cells {turn}", lambda: sorted(projects.cells(state, CHAT, read=True)))
        return found

    def check(self, state):
        record = self.build(state)
        with mock.patch.object(file_cache, "MAX_ENTRIES", self.PLACES):
            cache = file_cache.enable()
            with file_cache.reading():
                hot = [topics.topic_file(state, topic) for topic in self.MEMBERS[-20:]]  # What the quick look reads every second.
                for path in hot:
                    file_cache.read_bytes(path)
                before, evicted = set(cache.entries), cache.evicted
                found = self.looks(state, record)
                self.assertEqual(cache.evicted, evicted)
                self.assertLessEqual(before, set(cache.entries))
        again = {name: reads for name, (_, reads) in found.items()}
        for turn in ("first", "again"):
            self.assertEqual(found[f"shown {turn}"][0], (self.shown, None))
            self.assertEqual(found[f"counted {turn}"][0], (self.shown, self.total))
            self.assertEqual(found[f"custody {turn}"][0], len(self.delegated))
            self.assertLessEqual(set(self.delegated), set(found[f"cells {turn}"][0]))
        self.assertLessEqual(again["shown first"], project_facts.MEMBER_CAP + 2)  # Those shown and the two branches passed over.
        self.assertEqual(again["custody first"], len(self.MEMBERS) - 1)  # Not the one the desk says.
        # From then on only what may change: the branches, and the stray one until its file says the project.
        self.assertEqual([again[f"{name} again"] for name in ("shown", "counted", "custody", "cells")], [2, 2, 1, 1])

    def test_files(self):
        self.check(file_home(self).state)

    def test_the_state_database(self):
        self.check(db_home(self).state)

    def test_what_the_page_and_the_card_say_of_a_project_pushes_nothing_out(self):
        """Through the entries that were there before, again and again as the quick look and the card's thread go."""
        state = file_home(self).state
        record = self.build(state)
        collector = app_collect.Collector(SimpleNamespace(state_dir=str(state), topics=None, runtime=None))
        with mock.patch.object(file_cache, "MAX_ENTRIES", 120):  # Room for the forty topics drawn with their folders, not for all 200.
            cache = file_cache.enable()
            with file_cache.reading():
                for _ in range(3):
                    collector.shared.custody_counts.clear()
                    said = project_facts.progress_line(state, record, 1100.0)
                    shown = project_facts.facts(state, record, 1100.0)
                    count = collector.delegated_count(state, PID, record["threads"], desk_state.read_all(state))
                    projects.cells(state, CHAT, read=True)
                self.assertEqual((said["state"], [member.topic_id for member in shown.members], shown.member_total, count),
                                 ("waiting", self.shown, self.total, len(self.delegated)))
                self.assertEqual(cache.evicted, 0)

    def test_a_small_projects_members_are_all_asked_and_counted_either_way(self):
        state = file_home(self).state
        record = self.build(state)
        few = {**record, "threads": [*self.MEMBERS[190:], self.MEMBERS[190], ""]}
        wanted = [self.MEMBERS[n] for n in range(190, 200) if n not in (self.DISCARDED, self.QUIET)]
        self.assertEqual(project_facts.member_topics(state, few), (wanted, 8))
        self.assertEqual(project_facts.member_topics(state, few, need_total=False), (wanted, 8))

    def test_past_the_cap_with_most_left_out_every_one_left_is_found(self):
        state = file_home(self).state
        record = self.build(state)
        for topic in self.MEMBERS[:-10]:
            write_topic(state, topic_id=topic, chat_id=CHAT, origin={"kind": "web"}, branched_from={"key": member_id(1)}, branch={"state": "discarded"})
        wanted = [self.MEMBERS[n] for n in range(190, 200) if n not in (self.DISCARDED, self.QUIET)]
        self.assertEqual(project_facts.member_topics(state, record, need_total=False)[0], wanted)
        self.assertEqual(project_facts.member_topics(state, record), (wanted, 8))

    def test_only_the_card_that_says_the_count_counts_them_all(self):
        state = file_home(self).state
        record, asked = self.build(state), []
        real = project_facts.member_topics

        def member_topics(state_dir, given, need_total=True):
            asked.append(need_total)
            return real(state_dir, given, need_total)
        with mock.patch.object(project_facts, "member_topics", side_effect=member_topics):
            project_facts.progress_line(state, record, 1100.0)
            self.assertEqual(asked, [False])
            self.assertEqual(project_facts.facts(state, record, 1100.0).member_total, self.total)
            self.assertEqual(asked, [False, True])

    def test_a_topic_that_joined_is_told_from_its_file_until_that_says_so(self):
        state, topic, seen = file_home(self).state, member_id(1), []
        write_topic(state, topic_id=topic, chat_id=CHAT, origin={"kind": "main", "by": "lead"})
        with reads_of(state, seen):
            self.assertEqual([projects.member_custody(state, PID, topic) for _ in range(2)], [(projects.CUSTODY_DELEGATED, False)] * 2)
            write_topic(state, topic_id=topic, chat_id=CHAT, origin={"kind": "main", "by": "lead"}, project={"id": PID, "role": "thread"})
            self.assertEqual([projects.member_custody(state, PID, topic) for _ in range(3)], [(projects.CUSTODY_DELEGATED, True)] * 3)
        self.assertEqual(len(seen), 3)
        write_topic(state, topic_id=topic, chat_id=CHAT, origin={"kind": "main", "by": "lead"}, project={"id": PID, "role": "lead"})
        self.assertEqual(projects.member_custody(state, "p-other", topic), (projects.CUSTODY_DELEGATED, False))
        self.assertEqual(desk_state.effective_custody(state, "f" * 32, member_of=PID), desk_state.CUSTODY_OWNER)
        with mock.patch.dict(os.environ, {"COVEY_PROJECTS": "0"}):
            self.assertEqual(desk_state.effective_custody(state, topic, member_of=PID), desk_state.CUSTODY_OWNER)


if __name__ == "__main__":
    unittest.main()
