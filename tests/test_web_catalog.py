"""话题索引 (data contract v103, app/web/web_catalog.py): one ``catalog`` row a topic, recent or older, goes to a page that says v103
or newer (app/web/web_sync.py push_catalog) for its list of every topic and its search; such a page has its 历史话题目录
(``topic_archive``) deleted once it holds every row, and an older one keeps getting the 目录 alone."""
from __future__ import annotations

import datetime
import errno
import json
import os
from pathlib import Path
from unittest import mock

from covey.app.web import web_catalog, web_sync as app_web
from covey.app.web.web_sync import WebSync
from covey.core import file_cache, http_upstream, job_archive, projects, store, topic_gist, topics, web_sync
from covey.core.history_storage import append_history
from covey.core.jobs import job_file
from covey.core.state import Unreadable, write_private_text
from support.records import write_job, write_topic

from test_project_lead import LEAD, PID
from test_web_sync import BUTLER, CHAT, OTHER, T0, TOPIC, WebCase

STEP = 100.0  # Seconds between two passes: past FULL_SECONDS.
MEMBER = "e" * 32


class CatalogCase(WebCase):
    def age(self, topic, days=31):
        """The topic's only task last moved ``days`` before T0: out of the TOPIC_DAYS window, in the 历史话题目录's."""
        path = job_file(self.state, f"k-{topic[:4]}")
        old = datetime.datetime.fromtimestamp(T0 - days * 86400, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        write_private_text(path, json.dumps({**json.loads(path.read_text()), "updated_at": old}))

    def fresh(self):
        sync = WebSync(self.runtime, self.env)
        sync.client.opener = http_upstream.opener(direct=True)
        return sync

    def passes(self, first, count=1):
        """``count`` full passes, the first at T0 + ``first`` STEPs, each run out over a few steps."""
        for n in range(first, first + count):
            for step in range(4):
                self.sync.push_once(T0 + n * STEP + step)

    def rows(self):
        """The last ``catalog`` item sent of each topic: its data."""
        return {item["key"]: item["data"] for item in self.web.items("catalog")}

    def archive_sent(self):
        return [item["data"] for item in self.web.items("settings") if item["key"] == web_sync.ARCHIVE_KEY]

    def deleted(self, kind):
        return [row["key"] for batch in self.web.upserts for row in batch["deleted"] if row["type"] == kind]

    def failing(self, path, times=1, code=errno.EIO):
        """``path`` read ``times`` times with a network disk's passing error (``code``: EIO, or ENOENT of a file a stat finds),
        then as it is."""
        read, left = Path.read_text, [times]

        def read_text(target, *args, **kwargs):
            if target == path and left[0]:
                left[0] -= 1
                raise OSError(code, "simulated")
            return read(target, *args, **kwargs)
        return mock.patch.object(Path, "read_text", read_text)

    def history_failing(self, topic, times=1):
        """``topic``'s history.jsonl read ``times`` times with a network disk's passing error, then as it is; each read counted
        in ``history_reads``."""
        lines, left, path = topics.history_lines, [times], self.state / "topics" / topic / "history.jsonl"
        self.history_reads = 0

        def history_lines(target, *args, **kwargs):  # A generator, as history_storage.history_lines: fails once it is read.
            if Path(target) == path:
                self.history_reads += 1
                if left[0]:
                    left[0] -= 1
                    raise OSError(errno.EIO, "simulated")
            yield from lines(target, *args, **kwargs)
        return mock.patch.object(topics, "history_lines", history_lines)

    def titled_by_history(self, task_title=None):
        """OTHER, quiet a month: no title in topic.json, its first message 从历史来的账单, its task titled ``task_title``."""
        write_topic(self.state, topic_id=OTHER, chat_id=CHAT, harness_id="claude", topic_number=8)
        write_job(self.state, f"k-{OTHER[:4]}", topic_id=OTHER, chat_id=CHAT, job_id=8, status="done",
                  **({"title": task_title} if task_title else {}))
        append_history(self.state / "topics" / OTHER / "history.jsonl", "user", "从历史来的账单", {"message_id": "m1"})
        self.age(OTHER)

    def two_topics(self):
        """TOPIC, recent, and OTHER, quiet a month with a long 要点: one on the page, one in the 历史话题目录."""
        self.topic()
        self.topic(OTHER, number=8, title="对账")
        topic_gist.save(self.state, OTHER, {"essence": "核对上月账目" + "账" * 150, "goal": "对上"})
        self.age(OTHER)


class CatalogPushTest(CatalogCase):
    def test_a_new_enough_page_gets_a_row_of_every_topic_and_loses_its_archive(self):
        self.two_topics()
        self.web.contract = web_sync.CATALOG_FROM
        self.passes(1)
        rows = self.rows()
        self.assertEqual(sorted(rows), sorted([TOPIC, OTHER]), "the recent topic and the quiet one alike")
        quiet = rows[OTHER]
        self.assertEqual((quiet["number"], quiet["title"], quiet["project_key"], quiet["chat"]), (8, "对账", "", ""))
        self.assertEqual(quiet["at"], int(T0) - 31 * 86400)
        self.assertEqual(quiet["essence"], topic_gist.read(self.state, OTHER)["essence"], "its 要点, as kept (80 characters at most)")
        self.assertEqual((rows[TOPIC]["number"], rows[TOPIC]["title"], rows[TOPIC]["essence"]), (7, "整理账单", ""))
        self.assertEqual(self.archive_sent(), [], "the page searches the rows: the 目录 is never built for it")
        self.assertEqual(self.deleted("settings").count(web_sync.ARCHIVE_KEY), 1, "the one it may have from before goes, once")
        sent = len(self.web.items("catalog"))
        self.passes(2, count=2)
        self.assertEqual(len(self.web.items("catalog")), sent, "nothing moved: no row sent again")
        self.assertEqual(self.deleted("settings").count(web_sync.ARCHIVE_KEY), 1)

    def test_an_older_page_gets_the_archive_and_no_row(self):
        self.two_topics()
        self.web.contract = web_sync.CATALOG_FROM - 1
        self.passes(1)
        self.assertEqual(self.web.items("catalog"), [], "a v102 page refuses the type, and the batch with it")
        self.assertEqual([row["key"] for row in self.archive_sent()[-1]["topics"]], [OTHER])
        self.assertNotIn(web_sync.ARCHIVE_KEY, self.deleted("settings"))

    def test_a_page_without_the_table_keeps_its_archive_until_it_has_one(self):
        """The code can go live before the hosted database is migrated: the page says ``catalog_missing``, nothing it was sent
        counts as taken and its 目录 stays; asked again after CATALOG_WAIT, it takes every row and the 目录 goes."""
        self.two_topics()
        self.web.contract = web_sync.CATALOG_FROM
        self.web.catalog_table = False
        with mock.patch.object(app_web, "CATALOG_WAIT", 0.0):
            self.passes(1)
            self.assertEqual([row["key"] for row in self.archive_sent()[-1]["topics"]], [OTHER], "the 目录 still goes up")
            self.assertNotIn(web_sync.ARCHIVE_KEY, self.deleted("settings"))
            self.assertEqual(len([line for line in self.logs if line.startswith("web topic catalog waits")]), 1, "said once")
            self.assertNotIn(("catalog", OTHER), self.sync.sent)
            self.web.catalog_table = True
            self.passes(2)
        self.assertIn(("catalog", OTHER), self.sync.sent)
        self.assertEqual(self.deleted("settings").count(web_sync.ARCHIVE_KEY), 1, "every row taken: the 目录 goes")
        archived = len(self.archive_sent())
        self.passes(3)
        self.assertEqual(len(self.archive_sent()), archived, "and is not built again")

    def test_the_butler_a_lead_and_a_contact_have_no_row(self):
        self.butler_topic()
        self.topic()
        write_private_text(job_file(self.state, "k-lead"), json.dumps({"key": "k-lead", "topic_id": LEAD, "chat_id": CHAT,
                                                                       "job_id": 2, "status": "done"}))
        write_topic(self.state, topic_id=MEMBER, chat_id=CHAT, harness_id="claude", topic_number=9, origin={"title": "迁库"},
                    project=projects.project_field(PID, projects.MEMBER))
        write_private_text(job_file(self.state, "k-memb"), json.dumps({"key": "k-memb", "topic_id": MEMBER, "chat_id": CHAT,
                                                                       "job_id": 9, "status": "done"}))
        self.web.contract = web_sync.CATALOG_FROM
        self.passes(1)
        rows = self.rows()
        self.assertEqual(sorted(rows), sorted([TOPIC, MEMBER]))
        self.assertEqual(rows[MEMBER]["project_key"], PID)
        self.assertNotIn(BUTLER, rows)
        self.assertNotIn(LEAD, rows)

    def test_a_topic_that_turns_into_a_contact_s_has_its_row_deleted(self):
        self.two_topics()
        self.web.contract = web_sync.CATALOG_FROM
        self.passes(1)
        self.assertIn(OTHER, self.rows())
        write_topic(self.state, topic_id=OTHER, chat_id=CHAT, harness_id="claude", topic_number=8, proxy={"name": "张三"})
        with mock.patch.object(web_catalog, "RECHECK_SECONDS", 0.0):
            self.passes(2)
        self.assertIn(OTHER, self.deleted("catalog"))
        self.assertNotIn(TOPIC, self.deleted("catalog"))
        self.assertNotIn(("catalog", OTHER), self.sync.sent)

    def test_a_topic_no_longer_read_has_its_row_deleted_when_the_pass_knows_every_group(self):
        self.two_topics()
        self.web.contract = web_sync.CATALOG_FROM
        self.passes(1)
        path = job_file(self.state, f"k-{OTHER[:4]}")  # Its task now in a group not shown: the pass reads it no more.
        write_private_text(path, json.dumps({**json.loads(path.read_text()), "chat_id": "oc_not_shown"}))
        self.passes(2)
        # The day's sweep counted every topic folder as sent: the lead's, without a row, goes too (deleting what the page does
        # not have changes nothing there).
        self.assertEqual(sorted(self.deleted("catalog")), sorted([OTHER, LEAD]))

    def test_a_retitled_quiet_topic_is_sent_again_after_its_files_are_looked_at(self):
        self.two_topics()
        self.web.contract = web_sync.CATALOG_FROM
        self.passes(1)
        write_topic(self.state, topic_id=OTHER, chat_id=CHAT, harness_id="claude", topic_number=8, origin={"title": "核对账目"})
        self.passes(2)
        self.assertEqual(self.rows()[OTHER]["title"], "对账", "looked at again only RECHECK_SECONDS on")
        with mock.patch.object(web_catalog, "RECHECK_SECONDS", 0.0):
            self.passes(3)
        self.assertEqual(self.rows()[OTHER]["title"], "核对账目")

    def test_a_day_on_every_row_goes_once_more(self):
        """``sent`` starts empty once a day (SENT_KEEP_SECONDS): a page whose table was emptied fills again."""
        self.two_topics()
        self.web.contract = web_sync.CATALOG_FROM
        self.passes(1)
        sent = len(self.web.items("catalog"))
        day = int(app_web.SENT_KEEP_SECONDS // STEP) + 2
        self.passes(day)
        self.assertEqual(len(self.web.items("catalog")), sent + 2)

    def test_a_step_reads_a_bounded_share_and_a_new_pass_does_not_start_it_over(self):
        """Ten thousand topics do not hold the pass's thread up: CATALOG_READS rows read a step, the newest first. On a slow disk
        that takes longer than a pass: the next pass goes on where the look was, or the oldest rows would never be read."""
        self.two_topics()
        self.web.contract = web_sync.CATALOG_FROM
        with mock.patch.object(app_web, "CATALOG_READS", 1), mock.patch.object(web_catalog, "RECHECK_SECONDS", 0.0):
            step = 0
            while not self.web.items("catalog") and step < 4:  # Until the page has said its contract.
                self.sync.push_once(T0 + STEP + step)
                step += 1
            self.assertEqual([item["key"] for item in self.web.items("catalog")], [TOPIC], "the newest row first, one a step")
            self.assertNotIn(web_sync.ARCHIVE_KEY, self.deleted("settings"), "not every row yet: the 目录 stays")
            self.sync.push_once(T0 + 3 * STEP)  # A new pass, whose topics are the same.
        self.assertEqual([item["key"] for item in self.web.items("catalog")], [TOPIC, OTHER])
        self.assertIn(web_sync.ARCHIVE_KEY, self.deleted("settings"))


    def test_a_topic_not_read_is_neither_sent_bare_nor_deleted(self):
        """A process that starts while the network disk fails a topic.json now and then: the page keeps the row it has (its
        number and project), the topic is read again the next pass and nothing goes until it is read whole."""
        self.two_topics()
        self.web.contract = web_sync.CATALOG_FROM
        self.passes(1)
        sent = self.rows()[OTHER]
        self.sync = self.fresh()  # A new process: no row kept, the page's rows counted as pushed.
        with self.failing(self.state / "topics" / OTHER / "topic.json"):
            self.passes(2)
        self.assertEqual(self.rows()[OTHER], sent, "not sent again without its number")
        self.assertNotIn(OTHER, self.deleted("catalog"))
        self.assertTrue(any(line.startswith("web topic catalog rows not read (1)") for line in self.logs), self.logs)
        write_topic(self.state, topic_id=OTHER, chat_id=CHAT, harness_id="claude", topic_number=8, origin={"title": "核对账目"})
        self.passes(3)
        self.assertEqual((self.rows()[OTHER]["number"], self.rows()[OTHER]["title"]), (8, "核对账目"), "read whole the next pass")

    def test_a_topic_said_not_to_be_there_but_found_is_neither_sent_bare_nor_deleted(self):
        """The read says topic.json is not there (a network disk while the file is replaced) and a stat finds it: no row with
        no number goes, and the next pass reads it whole."""
        self.two_topics()
        self.web.contract = web_sync.CATALOG_FROM
        self.passes(1)
        sent = self.rows()[OTHER]
        self.sync = self.fresh()
        with self.failing(self.state / "topics" / OTHER / "topic.json", code=errno.ENOENT):
            self.passes(2)
        self.assertEqual(self.rows()[OTHER], sent)
        self.assertNotIn(OTHER, self.deleted("catalog"))
        self.assertTrue(any("读的时候说不在" in line for line in self.logs), self.logs)

    def test_a_renamed_topic_s_title_comes_from_the_read_of_its_number(self):
        """Renamed: the row's title is the one topic.json has, not that of another read of it that fails (core/topics.py
        topic_title says "" then)."""
        self.two_topics()
        self.web.contract = web_sync.CATALOG_FROM
        self.passes(1)
        topics.set_topic_title(self.state, OTHER, "新账单")
        path, read = self.state / "topics" / OTHER / "topic.json", file_cache.read_text

        def read_text(target, *args, **kwargs):
            if Path(target) == path:
                raise OSError(errno.EIO, "simulated EIO")
            return read(target, *args, **kwargs)
        with mock.patch.object(web_catalog, "RECHECK_SECONDS", 0.0), mock.patch.object(file_cache, "read_text", read_text):
            self.passes(2)
        self.assertEqual((self.rows()[OTHER]["number"], self.rows()[OTHER]["title"]), (8, "新账单"))

    def test_a_title_from_the_first_message_is_not_the_task_s_while_that_message_cannot_be_read(self):
        """Titled by its first message, its task by another title: its last job moving reads no history (topic.json as it was:
        the title kept under its stamp); topic.json changed while the history cannot be read sends nothing, deletes nothing and
        leaves the task's title out of the title kept for everyone (core/topics.py topic_title); read again, it has its own."""
        self.titled_by_history(task_title="任务里的别名")
        self.web.contract = web_sync.CATALOG_FROM
        self.passes(1)
        self.assertEqual(self.rows()[OTHER]["title"], "从历史来的账单")
        with self.history_failing(OTHER, times=99):
            self.age(OTHER, days=30)
            self.passes(2)
            self.assertEqual(self.history_reads, 0)
            self.assertEqual((self.rows()[OTHER]["title"], self.rows()[OTHER]["at"]), ("从历史来的账单", int(T0) - 30 * 86400))
            sent = len(self.web.items("catalog"))
            write_topic(self.state, topic_id=OTHER, chat_id=CHAT, harness_id="claude", topic_number=8, workspace_name="ws2")
            self.age(OTHER, days=29)
            self.passes(3)
            self.assertEqual(len(self.web.items("catalog")), sent, "nothing sent while its first message cannot be read")
            self.assertGreater(self.history_reads, 0)
        self.assertNotIn(OTHER, self.deleted("catalog"))
        self.assertEqual(topics.topic_title(self.state, OTHER), "从历史来的账单", "the task's title was not kept")
        self.passes(4)
        self.assertEqual((self.rows()[OTHER]["title"], self.rows()[OTHER]["at"]), ("从历史来的账单", int(T0) - 29 * 86400))

    def test_a_new_process_that_cannot_read_a_first_message_sends_no_empty_title(self):
        """A process that starts while a topic titled by its first message (nothing else to title it) cannot have its history
        read: the page keeps the row it has, nothing is deleted, and the row is read whole the next pass."""
        self.titled_by_history()
        self.web.contract = web_sync.CATALOG_FROM
        self.passes(1)
        sent = self.rows()[OTHER]
        self.assertEqual(sent["title"], "从历史来的账单")
        self.sync = self.fresh()  # A new process: no row, no title kept.
        topics._titles.clear()
        with self.history_failing(OTHER, times=99):
            self.passes(2)
        self.assertEqual(self.rows()[OTHER], sent, "no row with an empty title")
        self.assertNotIn(OTHER, self.deleted("catalog"))
        self.assertTrue(any(line.startswith("web topic catalog rows not read (1)") for line in self.logs), self.logs)
        self.age(OTHER, days=30)
        self.passes(3)
        self.assertEqual((self.rows()[OTHER]["title"], self.rows()[OTHER]["at"]), ("从历史来的账单", int(T0) - 30 * 86400))

    def test_a_first_message_after_a_task_s_title_stood_in_titles_the_topic(self):
        """No title and no first message yet: its task's title stands in. A first message written since titles the row once its
        last job moves, and a quiet one's once its files are looked at again (history.jsonl among them); every card's too."""
        for topic, number in ((TOPIC, 7), (OTHER, 8)):
            write_topic(self.state, topic_id=topic, chat_id=CHAT, harness_id="claude", topic_number=number)
            write_job(self.state, f"k-{topic[:4]}", topic_id=topic, chat_id=CHAT, job_id=number, status="done",
                      title=f"别名{number}")
            self.age(topic, days=40)
        self.web.contract = web_sync.CATALOG_FROM
        self.passes(1)
        self.assertEqual((self.rows()[TOPIC]["title"], self.rows()[OTHER]["title"]), ("别名7", "别名8"))
        self.assertEqual(topics.topic_title(self.state, OTHER), "别名8")
        for topic in (TOPIC, OTHER):
            append_history(self.state / "topics" / topic / "history.jsonl", "user", f"第一条{topic[:4]}", {"message_id": "m1"})
        self.age(TOPIC, days=39)  # Its last job moved, not OTHER's.
        self.passes(2)
        self.assertEqual((self.rows()[TOPIC]["title"], self.rows()[OTHER]["title"]), (f"第一条{TOPIC[:4]}", "别名8"))
        with mock.patch.object(web_catalog, "RECHECK_SECONDS", 0.0):
            self.passes(3)
        self.assertEqual(self.rows()[OTHER]["title"], f"第一条{OTHER[:4]}")
        self.assertEqual(topics.topic_title(self.state, OTHER), f"第一条{OTHER[:4]}")

    def test_a_history_said_not_to_be_there_but_found_is_not_read_as_none(self):
        """The read of history.jsonl passes over it, said not to be there, while a stat finds it: no stand-in takes the place of
        its first message, in a new process too; the next pass reads it."""
        self.titled_by_history(task_title="任务里的别名")
        self.web.contract = web_sync.CATALOG_FROM
        self.passes(1)
        sent = self.rows()[OTHER]
        history, exists = self.state / "topics" / OTHER / "history.jsonl", Path.exists
        self.sync = self.fresh()  # A new process: no row, no title kept.
        topics._titles.clear()
        with mock.patch.object(Path, "exists", lambda target: target != history and exists(target)):
            self.passes(2)
        self.assertEqual(self.rows()[OTHER], sent, "no row with the task's title")
        self.assertNotIn(OTHER, self.deleted("catalog"))
        self.assertTrue(any("读的时候说不在" in line for line in self.logs), self.logs)
        self.age(OTHER, days=30)
        self.passes(3)
        self.assertEqual((self.rows()[OTHER]["title"], self.rows()[OTHER]["at"]), ("从历史来的账单", int(T0) - 30 * 86400))

    def test_a_topic_all_archived_keeps_its_row_while_the_archive_is_not_read_whole(self):
        """Its jobs all in jobs/archive/: while the archive cannot be looked at now, or a manifest a stat finds is said not there
        when read, no pass deletes its row, a new process's first neither; read whole again, it is there as it was."""
        self.topic()
        self.topic(OTHER, number=8, title="秋季对账")
        self.age(OTHER, days=65)
        self.assertTrue(job_archive.archive_one(self.state, job_file(self.state, f"k-{OTHER[:4]}").name, "2026-10",
                                                lambda current: True))
        store.flush_notes()
        self.web.contract = web_sync.CATALOG_FROM
        root, stat, read = job_archive.folder(self.state), os.stat, Path.read_text
        manifest = root / "2026-10" / job_archive.MANIFEST

        def root_fails(target, *args, **kwargs):
            if os.fspath(target) == os.fspath(root):
                raise OSError(errno.EIO, "simulated")
            return stat(target, *args, **kwargs)

        def manifest_said_gone(target, *args, **kwargs):
            if target == manifest:
                raise FileNotFoundError(errno.ENOENT, "simulated")
            return read(target, *args, **kwargs)
        with mock.patch.object(job_archive, "CACHE_SECONDS", 0.0):
            self.passes(1)
            sent = self.rows()[OTHER]
            self.sync = self.fresh()  # A new process: every topic folder may have a row on the page.
            job_archive._forget(self.state)
            with mock.patch.object(os, "stat", root_fails):
                self.passes(2)
            self.assertNotIn(OTHER, self.deleted("catalog"))
            job_archive._append(manifest, {"op": "out", "name": "else.json"})  # Changed: read again.
            with mock.patch.object(Path, "read_text", manifest_said_gone):
                self.passes(3)
            self.assertNotIn(OTHER, self.deleted("catalog"))
            self.passes(4)
        self.assertNotIn(OTHER, self.deleted("catalog"))
        self.assertEqual(self.rows()[OTHER], sent)

    def test_a_lead_whose_project_the_page_no_longer_has_gets_a_row(self):
        """The 历史话题目录 listed an old project's lead as 专项名 · 负责人; the 话题索引 does too once the page no longer has the
        lead whole (its record gone, or 专项 off), and still leaves out a lead whose project it shows (a closed one too)."""
        self.topic()
        gone = projects.lead_topic_id(CHAT, "b1b2c3d4e5f6")
        write_topic(self.state, topic_id=gone, chat_id=CHAT, harness_id="claude",
                    project=projects.project_field("b1b2c3d4e5f6", projects.LEAD))
        for topic, key, job in ((LEAD, "k-lead", 2), (gone, "k-gone", 3)):
            write_job(self.state, key, topic_id=topic, chat_id=CHAT, job_id=job, status="done")
        projects.update(self.state, PID, lambda record: record.update(state=projects.DONE))
        self.web.contract = web_sync.CATALOG_FROM
        self.passes(1)
        rows = self.rows()
        self.assertNotIn(LEAD, rows, "its project is on the page, done or not: the page has it whole")
        self.assertIn(LEAD, [item["key"] for item in self.web.items("topic")])
        self.assertEqual((rows[gone]["title"], rows[gone]["project_key"], rows[gone]["number"]),
                         ("专项 · 负责人", "b1b2c3d4e5f6", None))
        with mock.patch.dict("os.environ", {projects.ENV: "0"}):
            row, also = web_catalog.row(self.state, CHAT, LEAD, web_catalog.Member(1.0))
        self.assertEqual([path.name for path, _ in also], [f"{PID}.json"], "its project's record: a rename shows")
        self.assertEqual((row["title"], row["project_key"]), ("迁移账单 · 负责人", PID), "专项 off: no page has it")

    def test_downgraded_group_former_lead_has_no_catalog_row(self):
        """A project downgraded into a light group (mode='group') seals its former lead; web_catalog must omit it so it never
        leaks into topic_catalog or layer='topic' archived search results."""
        self.topic()
        write_job(self.state, "k-lead-down", topic_id=LEAD, chat_id=CHAT, job_id=12, status="done")
        projects.update(self.state, PID, lambda record: record.update(
            mode=projects.MODE_GROUP, lead_topic_id="", former_lead_topic_id=LEAD,
        ))
        row, also = web_catalog.row(self.state, CHAT, LEAD, web_catalog.Member(1.0))
        self.assertIsNone(row)
        self.assertEqual([path.name for path, _ in also], [f"{PID}.json"])


class MembersTest(CatalogCase):
    def test_a_group_s_topic_carries_its_key_and_a_channel_s_is_left_out(self):
        scope = {"oc_group": {"key": "g-1"}}
        found = web_catalog.members({TOPIC: 10.0, OTHER: 20.0}, {MEMBER: 5.0, "f" * 32: 1.0}, {"f" * 32},
                                    {OTHER: "oc_group", MEMBER: "oc_gone"}, scope)
        self.assertEqual(found, {TOPIC: web_catalog.Member(10.0), OTHER: web_catalog.Member(20.0, "g-1"),
                                 MEMBER: web_catalog.Member(5.0)})


class RowsTest(CatalogCase):
    def test_a_kept_row_is_read_again_only_when_due(self):
        self.topic()
        rows, member = web_catalog.Rows(), web_catalog.Member(10.0)
        first, read = rows.item(self.state, CHAT, TOPIC, member, 1, 0.0)
        self.assertTrue(read)
        self.assertEqual(first["data"]["title"], "整理账单")
        topic_gist.save(self.state, TOPIC, {"essence": "把账单理清", "goal": "理清"})
        self.assertEqual(rows.item(self.state, CHAT, TOPIC, member, 2, 1.0), (first, False), "not looked at again yet")
        again, read = rows.item(self.state, CHAT, TOPIC, member, 3, web_catalog.RECHECK_SECONDS + 1)
        self.assertTrue(read)
        self.assertEqual((again["data"]["essence"], again["ver"]), ("把账单理清", 3), "its 要点 changed: built again")
        self.assertEqual(rows.item(self.state, CHAT, TOPIC, member, 4, 2 * web_catalog.RECHECK_SECONDS + 2), (again, True),
                         "looked at, nothing changed: the same row")
        moved, _ = rows.item(self.state, CHAT, TOPIC, web_catalog.Member(11.0), 5, 2 * web_catalog.RECHECK_SECONDS + 3)
        self.assertEqual((moved["data"]["at"], moved["ver"]), (11.0, 5), "its last job moved: built at once")
        rows.forget([TOPIC])
        self.assertEqual(rows.kept, {})

    def test_a_row_not_read_is_kept_and_read_again(self):
        """A passing read error is no row with no number kept until the topic changes: the first time the topic is not taken
        (Unreadable), a kept row stays as it was and is read again the next time it is asked for."""
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=7, origin={"title": "账单"},
                    project=projects.project_field(PID, projects.MEMBER))
        rows, member, path = web_catalog.Rows(), web_catalog.Member(10.0), self.state / "topics" / TOPIC / "topic.json"
        with self.failing(path), self.assertRaises(Unreadable):
            rows.item(self.state, CHAT, TOPIC, member, 1, 0.0)
        first, _ = rows.item(self.state, CHAT, TOPIC, member, 2, 1.0)
        self.assertEqual((first["data"]["number"], first["data"]["project_key"]), (7, PID), "read at once, whole")
        moved = web_catalog.Member(11.0)
        with self.failing(path):
            self.assertEqual(rows.item(self.state, CHAT, TOPIC, moved, 3, 2.0), (first, True), "the kept row, as it was")
        again, read = rows.item(self.state, CHAT, TOPIC, moved, 4, 3.0)
        self.assertTrue(read)
        self.assertEqual((again["data"]["number"], again["data"]["at"], again["ver"]), (7, 11.0, 4), "read again the next time")
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=7, origin={"title": "对账单"},
                    project=projects.project_field(PID, projects.MEMBER))
        with self.failing(path):
            self.assertEqual(rows.item(self.state, CHAT, TOPIC, moved, 5, 3.0 + web_catalog.RECHECK_SECONDS), (again, True),
                             "renamed, then not read: the kept row")
        latest, _ = rows.item(self.state, CHAT, TOPIC, moved, 6, 4.0 + web_catalog.RECHECK_SECONDS)
        self.assertEqual((latest["data"]["title"], latest["ver"]), ("对账单", 6), "its stamps were not kept: built again")

    def test_a_title_that_went_empty_keeps_the_row(self):
        """A topic titled by its first message (topic.json has no title), topic.json changed: a read of that message that fails
        gives no title; the kept row stays and is read again the next time."""
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=7)
        append_history(self.state / "topics" / TOPIC / "history.jsonl", "user", "核对十一月的账单", {"message_id": "m1"})
        rows = web_catalog.Rows()
        first, _ = rows.item(self.state, CHAT, TOPIC, web_catalog.Member(10.0), 1, 0.0)
        self.assertEqual(first["data"]["title"], "核对十一月的账单")
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=7, workspace_name="ws2")
        moved = web_catalog.Member(11.0)
        with self.history_failing(TOPIC):
            self.assertEqual(rows.item(self.state, CHAT, TOPIC, moved, 2, 1.0), (first, True))
        again, _ = rows.item(self.state, CHAT, TOPIC, moved, 3, 2.0)
        self.assertEqual((again["data"]["title"], again["data"]["at"]), ("核对十一月的账单", 11.0))

    def test_a_rename_between_the_stamp_and_the_read_titles_the_row_by_that_read(self):
        """topic.json changes after its stamp is taken, before its read: renamed and put in a project, or its name taken back.
        The row's title and project are both of that read, never a title kept under the stamp."""
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=7)
        append_history(self.state / "topics" / TOPIC / "history.jsonl", "user", "从历史来的账单", {"message_id": "m1"})
        rows, path, real, edits = web_catalog.Rows(), self.state / "topics" / TOPIC / "topic.json", file_cache.stamp, []
        first, _ = rows.item(self.state, CHAT, TOPIC, web_catalog.Member(10.0), 1, 0.0)
        self.assertEqual((first["data"]["title"], first["data"]["project_key"]), ("从历史来的账单", ""))

        def stamp(target):
            value = real(target)
            if Path(target) == path and edits:
                edits.pop(0)()
            return value

        def rename():
            topics.set_topic_title(self.state, TOPIC, "新账单名")
            topics.set_topic_project(self.state, TOPIC, PID, projects.MEMBER)
        with mock.patch.object(file_cache, "stamp", stamp):
            edits.append(rename)
            again, _ = rows.item(self.state, CHAT, TOPIC, web_catalog.Member(11.0), 2, 1.0)
            self.assertEqual((again["data"]["title"], again["data"]["project_key"]), ("新账单名", PID))
            self.assertEqual(topics.topic_title(self.state, TOPIC), "新账单名")
            edits.append(lambda: topics.set_topic_title(self.state, TOPIC, ""))  # Its name taken back.
            back, _ = rows.item(self.state, CHAT, TOPIC, web_catalog.Member(12.0), 3, 2.0)
        self.assertEqual((back["data"]["title"], back["data"]["project_key"]), ("从历史来的账单", PID))

    def test_a_topic_with_no_first_message_has_its_task_s_title(self):
        """No user message in its history (none at all, or only the reply): its task's title, as before."""
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=7)
        write_job(self.state, f"k-{TOPIC[:4]}", topic_id=TOPIC, chat_id=CHAT, job_id=7, status="done", title="任务里的别名")
        first, _ = web_catalog.Rows().item(self.state, CHAT, TOPIC, web_catalog.Member(10.0), 1, 0.0)
        self.assertEqual(first["data"]["title"], "任务里的别名")
        append_history(self.state / "topics" / TOPIC / "history.jsonl", "assistant", "好的", {"message_id": "m1"})
        topics._titles.clear()
        again, _ = web_catalog.Rows().item(self.state, CHAT, TOPIC, web_catalog.Member(10.0), 2, 0.0)
        self.assertEqual(again["data"]["title"], "任务里的别名")

    def test_a_lead_s_row_is_read_again_when_its_project_is_renamed(self):
        """专项 off: a lead's row is titled by its project's record, whose rename alone changes nothing of the lead's files."""
        rows, member = web_catalog.Rows(), web_catalog.Member(10.0)
        with mock.patch.dict("os.environ", {projects.ENV: "0"}):
            first, _ = rows.item(self.state, CHAT, LEAD, member, 1, 0.0)
            self.assertEqual(first["data"]["title"], "迁移账单 · 负责人")
            projects.set_name(self.state, PID, "迁移后账单")
            again, read = rows.item(self.state, CHAT, LEAD, member, 2, web_catalog.RECHECK_SECONDS + 1)
        self.assertTrue(read)
        self.assertEqual((again["data"]["title"], again["ver"]), ("迁移后账单 · 负责人", 2))

    def test_a_long_essence_is_cut_and_says_so(self):
        self.topic()
        topic_gist.save(self.state, TOPIC, {"essence": "把账单理清楚", "goal": "理清"})
        with mock.patch.object(web_catalog, "ESSENCE_CHARS", 4):
            self.assertEqual(web_catalog.row(self.state, CHAT, TOPIC, web_catalog.Member(1.0))[0]["essence"], "把账单…")
