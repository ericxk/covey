"""编号总账 (app/web/web_ledger.py): every number from 1 to the latest lands in exactly one row, and the kind of a topic is
read from its topic.json alone."""
from __future__ import annotations

import unittest
from pathlib import Path

from support.records import state_dir, write_topic

from covey.app.web import web_ledger
from covey.app.web.web_ledger import TopicFacts
from covey.core import projects

OWNER = "oc_owner"
PID = "0123456789ab"


def fact(topic, number, kind=web_ledger.PRIVATE):
    return TopicFacts(topic, number, kind)


class CountTest(unittest.TestCase):
    def test_each_number_in_one_row_and_the_rows_add_up_to_the_latest(self):
        facts = [
            fact("board", 1), fact("old", 2), fact("archived", 3), fact("empty", 4), fact("lead", 5, web_ledger.LEAD),
            fact("group", 6, web_ledger.GROUP), fact("proxy", 7, web_ledger.PROXY), fact("lost", 8),
            fact("before", 0), fact("butler", 0, web_ledger.BUTLER), fact("later", 11),
        ]
        ledger = web_ledger.count(facts, 10, on_page={"board", "before", "butler", "lead"},
                                  in_directory={"old", "archived"},
                                  with_jobs={"board", "old", "archived", "lead", "group", "proxy", "lost", "before"})
        self.assertEqual(dict(ledger.rows), {
            "board": (1,), "archive": (2, 3), "lead": (5,), "empty": (4,), "outside": (6, 7), "unlisted": (8,),
            "missing": (9, 10)})
        self.assertEqual(ledger.total(), 10)  # T11 was made after the counter was read: the next count has it.
        self.assertEqual(dict(ledger.outside), {"group": 1, "proxy": 1})
        self.assertEqual(ledger.old_on_board, 1)  # The butler is on the page too, but no topic from before numbering.

    def test_a_number_two_topics_share_counts_once(self):
        ledger = web_ledger.count([fact("b", 1), fact("a", 1)], 1, on_page={"a"}, in_directory=set(), with_jobs=set())
        self.assertEqual(dict(ledger.rows)["board"], (1,))
        self.assertEqual(ledger.total(), 1)

    def test_the_item_says_each_row_and_its_numbers(self):
        ledger = web_ledger.count([fact("a", 1), fact("g", 2, web_ledger.ANSWER_ONLY)], 3, on_page={"a"},
                                  in_directory=set(), with_jobs={"a", "g"})
        item = ledger.as_item()
        self.assertEqual(item["latest"], 3)
        self.assertEqual([row["key"] for row in item["rows"]], list(web_ledger.ROWS))
        self.assertEqual({row["key"]: (row["count"], row["numbers"]) for row in item["rows"] if row["count"]},
                         {"board": (1, [1]), "outside": (1, [2]), "missing": (1, [3])})
        self.assertEqual(item["outside"], {"answer_only": 1})


class FactsTest(unittest.TestCase):
    def test_the_kind_comes_from_the_file_not_from_the_process(self):
        state = state_dir(self)
        lead = projects.lead_topic_id(OWNER, PID)
        write_topic(state, topic_id="a" * 64, chat_id=OWNER, topic_number=1)
        write_topic(state, topic_id="b" * 64, chat_id="oc_group", topic_number=2)
        write_topic(state, topic_id="c" * 64, chat_id="oc_other", topic_number=3, answer_only=True)
        write_topic(state, topic_id="d" * 64, chat_id="oc_contact", topic_number=4, proxy={"contact": "x"})
        write_topic(state, topic_id=lead, chat_id=OWNER, topic_number=5, project={"id": PID, "role": projects.LEAD})
        write_topic(state, topic_id="e" * 64, chat_id=OWNER, main_thread=True)
        write_topic(state, topic_id="f" * 64, chat_id=OWNER, project={"id": PID, "role": projects.LEAD})  # Not the lead id of its project.
        (Path(state) / "topics" / ("0" * 64)).mkdir(parents=True)  # A folder with no topic.json: nothing to count.
        facts = {each.topic_id: (each.number, each.kind) for each in web_ledger.read_facts(state, OWNER)}
        self.assertEqual(facts, {
            "a" * 64: (1, web_ledger.PRIVATE), "b" * 64: (2, web_ledger.GROUP), "c" * 64: (3, web_ledger.ANSWER_ONLY),
            "d" * 64: (4, web_ledger.PROXY), lead: (5, web_ledger.LEAD), "e" * 64: (0, web_ledger.BUTLER),
            "f" * 64: (0, web_ledger.PRIVATE)})


if __name__ == "__main__":
    unittest.main()
