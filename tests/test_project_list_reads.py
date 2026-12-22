"""What building the web page's projects asks of the disk and of the interpreter (app/web/web_collect.py project_items): the
supplements' folder gone over once at the most, nothing read of a mainline's topics that it does not show, how many members are
托管 not counted at every look, the receipts not kept twice; and that what is shown is what it was. The quick look did these
again for each topic of a project of a thousand, every second, and was left behind as stuck at: projects."""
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

from covey.app.project import project_lead
from covey.app.web import web_collect as app_collect
from covey.core import ask_kinds, checkpoint, deliveries, desk_state, file_cache, projects, state_adapter, topics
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
        self.assertTrue(any(path.endswith("topic.json") for path in kept), kept)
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


if __name__ == "__main__":
    unittest.main()
