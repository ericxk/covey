"""编号总账: where every T number went, in rows that always add up to the latest number.

A T number comes from one counter for the whole state directory (core/topics.py _next_topic_number), given when a topic
is made, whatever made it: a message in the private chat or in a group, a 代答 contact, a 直答话题, a topic the butler or a
lead opened, a fork. The 看板 shows far fewer: only the topics with a job of the last TOPIC_DAYS days
(app/web/web_collect.py), and the 历史话题目录 the older ones. Without the rest said anywhere, a latest number of 2150
beside 1787 topics on the page read as lost topics. ``count`` puts each number in exactly one row, and a number no
topic.json has (the counter is written before the file, so a crash in between leaves a gap) in ``missing``, so the rows
add up to ``latest`` by construction. Topics from before numbering have no number and are counted apart (``old_on_board``).

``read_facts`` reads each topic.json through the file cache; everything else is pure.
"""
from __future__ import annotations

import dataclasses
from pathlib import Path

from covey.core import agent_command, collab, file_cache, projects
from covey.core.topics import topic_files

# Which kind of topic a topic.json is, read from the file alone (not from the process's state: a script outside the
# Bridge must count the same).
PRIVATE, GROUP, PROXY, ANSWER_ONLY, LEAD, BUTLER, CHANNEL = "private", "group", "proxy", "answer_only", "lead", "butler", "channel"
# The rows, in the order the page lists them. ``unlisted`` is a private topic with jobs that is neither on the page nor in
# the 历史话题目录: none is expected, so one there says the page lost track of it.
BOARD, ARCHIVE, LEADS, EMPTY, OUTSIDE, UNLISTED, MISSING = "board", "archive", "lead", "empty", "outside", "unlisted", "missing"
ROWS = (BOARD, ARCHIVE, LEADS, EMPTY, OUTSIDE, UNLISTED, MISSING)


@dataclasses.dataclass(frozen=True)
class TopicFacts:
    topic_id: str
    number: int  # 0: no number.
    kind: str  # PRIVATE, GROUP, PROXY, ANSWER_ONLY, LEAD, BUTLER or CHANNEL.


@dataclasses.dataclass(frozen=True)
class Ledger:
    latest: int
    rows: tuple  # (row, numbers) for each of ROWS, numbers ascending.
    outside: tuple  # (kind, count) of the ``outside`` row by kind: groups not shown, 代答, 直答.
    old_on_board: int  # Topics from before numbering on the page.

    def total(self) -> int:
        return sum(len(numbers) for _, numbers in self.rows)

    def as_item(self) -> dict:
        """The page's 编号总账: ``latest``, each row's count and numbers, the ``outside`` row by kind, ``old_on_board``."""
        return {"latest": self.latest, "rows": [{"key": row, "count": len(numbers), "numbers": list(numbers)}
                                                for row, numbers in self.rows],
                "outside": dict(self.outside), "old_on_board": self.old_on_board}


def kind_of(topic_id: str, data: dict, owner_chat: str) -> str:
    """The kind of the topic whose topic.json is ``data``."""
    chat = str(data.get("chat_id") or "")
    if collab.is_channel(topic_id):
        return CHANNEL
    if data.get("main_thread") is True:
        return BUTLER
    field = data.get("project")
    if (isinstance(field, dict) and field.get("role") == projects.LEAD and projects.valid_id(field.get("id"))
            and projects.lead_topic_id(chat, field["id"]) == topic_id):
        return LEAD
    if data.get(agent_command.FIELD) is True:
        return ANSWER_ONLY
    if data.get("proxy"):
        return PROXY
    return PRIVATE if chat == owner_chat else GROUP


def read_facts(state, owner_chat: str) -> list[TopicFacts]:
    """TopicFacts of every topic folder of ``state`` (core/topics.py topic_files), its topic.json read through the file
    cache. A folder whose topic.json cannot be read is left out: it has no number to account for."""
    facts = []
    for path in topic_files(state):
        data = file_cache.read_object_cached(path, copy_result=False)
        if not data:
            continue
        topic = Path(path).parent.name
        number = data.get("topic_number")
        facts.append(TopicFacts(topic, number if type(number) is int and number > 0 else 0, kind_of(topic, data, owner_chat)))
    return facts


def count(facts, latest: int, *, on_page, in_directory, with_jobs) -> Ledger:
    """Each number 1..``latest`` in one row. ``on_page``: the topics the page has; ``in_directory``: those of the
    历史话题目录; ``with_jobs``: every topic with a job record, kept or archived. A number above ``latest`` (a topic
    made after the counter was read) is left for the next count; one two topics share (never seen: the counter is written
    before the file) counts once, for the first in id order."""
    rows = {row: [] for row in ROWS}
    outside = {}
    seen = set()
    old_on_board = 0
    for fact in sorted(facts, key=lambda each: each.topic_id):
        if not fact.number:
            if fact.topic_id in on_page and fact.kind in (PRIVATE, GROUP, ANSWER_ONLY, PROXY):
                old_on_board += 1
            continue
        if fact.number > latest or fact.number in seen:
            continue
        seen.add(fact.number)
        if fact.kind == LEAD:
            row = LEADS
        elif fact.topic_id in on_page:
            row = BOARD
        elif fact.topic_id in in_directory:
            row = ARCHIVE
        elif fact.topic_id not in with_jobs:
            row = EMPTY
        elif fact.kind in (GROUP, PROXY, ANSWER_ONLY):
            row = OUTSIDE
            outside[fact.kind] = outside.get(fact.kind, 0) + 1
        else:
            row = UNLISTED
        rows[row].append(fact.number)
    rows[MISSING] = [number for number in range(1, latest + 1) if number not in seen]
    return Ledger(latest, tuple((row, tuple(sorted(rows[row]))) for row in ROWS),
                  tuple(sorted(outside.items())), old_on_board)
