"""话题索引 (docs/web.md 数据约定 v103): one ``catalog`` row a topic for the page's list of every topic and its search.

Every topic of the owner's private chat and of the groups shown that has a job, recent or older (a full pass reads which, its
``catalog``: app/web/web_collect.py collect_pass), but not the butler's, a 咨询通道's, a 代答 contact's nor a project's lead: the
page has those whole, or not at all. A row is ``{number, title, project_key, essence, at, chat}``: read from the topic's
topic.json and 要点 file alone, never its job records nor its history, so ten thousand topics cost a stat or two each, not a
build. ``Rows`` keeps the rows built: one is read again when its last job's time moved, and otherwise its two files are looked
at again at most every RECHECK_SECONDS (a rename or a new 要点 of a quiet topic shows that much later).
"""
from __future__ import annotations

import dataclasses

from covey.app.web import web_ledger
from covey.core import board_read, file_cache, projects, topic_gist, web_sync
from covey.core.state import read_object
from covey.core.topics import topic_file

ESSENCE_CHARS = 120  # The 要点 a row carries; a longer one is cut and ends in "…".
RECHECK_SECONDS = 600.0  # A row whose last job's time did not move has its topic.json and 要点 file looked at again this often.
LEFT_OUT = frozenset({web_ledger.BUTLER, web_ledger.CHANNEL, web_ledger.LEAD, web_ledger.PROXY})  # Kinds without a row.


@dataclasses.dataclass(frozen=True)
class Member:
    """A topic with a row: its last job's time (seconds) and, for a group's topic, the group's key on the page (``group_scope``)."""
    at: float
    chat: str = ""


@dataclasses.dataclass(frozen=True)
class Kept:
    """A row as built (None: a topic of a kind without one), what it was built from and when its files were last looked at."""
    at: float
    chat: str
    stamps: tuple
    checked: float
    item: dict | None


def members(last, archived, elsewhere, where, scope) -> dict:
    """topic -> Member of a full pass's topics with a row: those it read jobs of (``last``: topic -> its last job's time) and those
    whose jobs all went to the archive (``archived``), but the 直答话题 opened in a channel plugin's chat (``elsewhere``). ``where``:
    topic -> the chat it is in, for a group's; ``scope``: the groups shown, chat id -> its view."""
    return {topic: Member(at, scope[where[topic]]["key"] if where.get(topic) in scope else "")
            for topic, at in {**last, **archived}.items() if topic not in elsewhere}


def row(state, owner_chat, topic, member) -> dict | None:
    """The ``catalog`` item's data of ``topic``, None for a kind without one (LEFT_OUT)."""
    data = read_object(topic_file(state, topic))
    if web_ledger.kind_of(topic, data, owner_chat) in LEFT_OUT:
        return None
    number = data.get("topic_number")
    project = data.get("project")  # As app/web/web_collect.py project_of reads it for the topic's item.
    in_project = isinstance(project, dict) and projects.valid_id(project.get("id")) and project.get("role") in projects.ROLES
    essence = str(topic_gist.read(state, topic).get("essence") or "").strip()
    return {
        "number": number if type(number) is int and number > 0 else None,
        "title": board_read.topic_label(state, topic)[1],
        "project_key": project["id"] if in_project else "",
        "essence": essence if len(essence) <= ESSENCE_CHARS else essence[:ESSENCE_CHARS - 1] + "…",
        "at": member.at,
        "chat": member.chat,
    }


class Rows:
    """The rows built so far, by topic (one thread: the full pass's, app/web/web_sync.py push_catalog)."""

    def __init__(self) -> None:
        self.kept = {}

    def item(self, state, owner_chat, topic, member, ver, clock) -> tuple:
        """(the ``catalog`` item of ``topic``, or None for a kind without one; whether its files were looked at). A kept one is
        given again while ``member`` is the same and its files were looked at less than RECHECK_SECONDS ago (``clock``,
        monotonic) or have not changed; otherwise it is built again, stamped ``ver``."""
        kept = self.kept.get(topic)
        same = kept is not None and (kept.at, kept.chat) == (member.at, member.chat)
        if same and clock - kept.checked < RECHECK_SECONDS:
            return kept.item, False
        stamps = (file_cache.stamp(topic_file(state, topic)), file_cache.stamp(topic_gist.path(state, topic)))
        if same and kept.stamps == stamps:
            self.kept[topic] = dataclasses.replace(kept, checked=clock)
            return kept.item, True
        data = row(state, owner_chat, topic, member)
        each = None if data is None else web_sync.item("catalog", topic, data, ver=ver)
        self.kept[topic] = Kept(member.at, member.chat, stamps, clock, each)
        return each, True

    def forget(self, topics) -> None:
        """The rows of ``topics`` (gone from the page) are not kept."""
        for topic in topics:
            self.kept.pop(topic, None)
