"""话题索引 (data contract v103, app/web/web_catalog.py): one ``catalog`` row a topic, recent or older, goes to a page that says v103
or newer (app/web/web_sync.py push_catalog) for its list of every topic and its search; such a page has its 历史话题目录
(``topic_archive``) deleted once it holds every row, and an older one keeps getting the 目录 alone."""
from __future__ import annotations

import datetime
import json
from unittest import mock

from covey.app.web import web_catalog, web_sync as app_web
from covey.app.web.web_sync import WebSync
from covey.core import http_upstream, projects, topic_gist, web_sync
from covey.core.jobs import job_file
from covey.core.state import write_private_text
from support.records import write_topic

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

    def test_a_long_essence_is_cut_and_says_so(self):
        self.topic()
        topic_gist.save(self.state, TOPIC, {"essence": "把账单理清楚", "goal": "理清"})
        with mock.patch.object(web_catalog, "ESSENCE_CHARS", 4):
            self.assertEqual(web_catalog.row(self.state, CHAT, TOPIC, web_catalog.Member(1.0))["essence"], "把账单…")
