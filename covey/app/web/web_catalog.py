"""话题索引 (docs/web.md 数据约定 v103): one ``catalog`` row a topic for the page's list of every topic and its search.

Every topic of the owner's private chat and of the groups shown that has a job, recent or older (a full pass reads which, its
``catalog``: app/web/web_collect.py collect_pass), but not the butler's, a 咨询通道's, a 代答 contact's nor the lead of a project
the page shows: the page has those whole, or not at all. A lead whose project the page no longer shows (its record gone, or
专项 off) has a row, titled as the 历史话题目录 titled it (``专项名 · 负责人``), so an old project's lead is still found. A row is
``{number, title, project_key, essence, at, chat}``: its number, project and title from one read of the topic's topic.json, its
要点 from its 要点 file (a lead's title from its project's record), never its job records, so ten thousand topics cost a stat or
two each, not a build; a title topic.json does not have comes from the topic's first message (core/topics.py title_of).
``Rows`` keeps the rows built: one is read again when its last job's time moved, and otherwise its files are looked at again at
most every RECHECK_SECONDS (a rename or a new 要点 of a quiet topic shows that much later). A file that is there but cannot be
read now (a network disk's passing error, a file half written, one found and then said not to be there) makes no row: the one
kept stays, and the topic is read again the next time it is asked for, not taken for a topic without a row; so does a row whose
title went empty (the read of the first message failed, as core/topics.py says nothing of it).
"""
from __future__ import annotations

import dataclasses

from covey.app.web import web_ledger
from covey.core import file_cache, projects, state_router, topic_gist, web_sync
from covey.core.state import Unreadable, read_json
from covey.core.topics import title_of, topic_file

ESSENCE_CHARS = 120  # The 要点 a row carries; a longer one is cut and ends in "…".
RECHECK_SECONDS = 600.0  # A row whose last job's time did not move has its topic.json and 要点 file looked at again this often.
LEFT_OUT = frozenset({web_ledger.BUTLER, web_ledger.CHANNEL, web_ledger.PROXY})  # Kinds without a row; a lead: ``row``.
UNTITLED = "（话题未知）"  # The title of a topic with neither a number nor a title yet, as core/board_read.py topic_label says.


@dataclasses.dataclass(frozen=True)
class Member:
    """A topic with a row: its last job's time (seconds) and, for a group's topic, the group's key on the page (``group_scope``)."""
    at: float
    chat: str = ""


@dataclasses.dataclass(frozen=True)
class Kept:
    """A row as built (None: a topic of a kind without one), what it was built from and when its files were last looked at:
    ``stamps`` of its topic.json, its 要点 file and the files of ``also`` (a lead's project record, a stand-in title's history)."""
    at: float
    chat: str
    stamps: tuple
    checked: float
    item: dict | None
    also: tuple = ()


def members(last, archived, elsewhere, where, scope) -> dict:
    """topic -> Member of a full pass's topics with a row: those it read jobs of (``last``: topic -> its last job's time) and those
    whose jobs all went to the archive (``archived``), but the 直答话题 opened in a channel plugin's chat (``elsewhere``). ``where``:
    topic -> the chat it is in, for a group's; ``scope``: the groups shown, chat id -> its view."""
    return {topic: Member(at, scope[where[topic]]["key"] if where.get(topic) in scope else "")
            for topic, at in {**last, **archived}.items() if topic not in elsewhere}


def read_whole(path) -> dict:
    """The JSON object in ``path``, {} when there is no file; Unreadable when it is there but cannot be read now or holds
    anything but an object (core/state.py read_object would say {} for both, and a row built from that would keep no number).
    A file the read says is not there is taken for none only once a stat says so too: one found a moment ago (a network disk
    says so of a file being replaced) is unreadable now."""
    try:
        value = read_json(path)
    except FileNotFoundError as exc:
        if state_router.route_path(path) is not None:
            return {}
        try:
            path.stat()
        except FileNotFoundError:
            return {}
        except OSError:
            pass
        raise Unreadable(f"{path.name} 读的时候说不在，查却还在") from exc
    except (OSError, ValueError) as exc:
        raise Unreadable(f"{path.name} 读不出来：{type(exc).__name__}") from exc
    if not isinstance(value, dict):
        raise Unreadable(f"{path.name} 不是一个对象")
    return value


def row(state, owner_chat, topic, member, stamp=None) -> tuple:
    """(the ``catalog`` item's data of ``topic``, None for a kind without one (LEFT_OUT, a lead the page has whole); the files
    it was also read from, each (path, stamp before the read): a lead's project record, the history.jsonl a stand-in title was
    worked out from). ``stamp``: its topic.json's, taken before this read (core/topics.py title_of). Unreadable when one of its
    files cannot be read now."""
    data = read_whole(topic_file(state, topic))
    kind = web_ledger.kind_of(topic, data, owner_chat)
    if kind in LEFT_OUT:
        return None, ()
    number = data.get("topic_number")
    found = projects.project_in(data)  # As app/web/web_collect.py project_of reads it for the topic's item.
    also = ()
    if kind == web_ledger.LEAD:  # kind_of checked its project id.
        path = projects.record_path(state, found.id)
        also = ((path, file_cache.stamp(path)),)
        record = read_whole(path)
        # The page has it whole while its project's record (专项 on) names it in the owner's chat: web_collect.py known_leads.
        # A light group's sealed former lead (mode="group") is hidden everywhere and never listed in topic_catalog either.
        if projects.is_group(record) or (
            projects.enabled() and record.get("lead_topic_id") == topic and record.get("chat_id") == owner_chat
        ):
            return None, also
        title = f"{' '.join(str(record.get('name') or '').split()) or '专项'} · 负责人"
    else:
        # The title of the same read: another of topic.json that fails says "" (core/topics.py topic_title). A stand-in (no first
        # message yet) is looked at again once history.jsonl changes, whether or not the topic's last job moves.
        named = title_of(state, topic, data, stamp)
        title, also = named.text or ("" if type(number) is int else UNTITLED), named.history
    essence = str(read_whole(topic_gist.path(state, topic)).get("essence") or "").strip()
    return {
        "number": number if type(number) is int and number > 0 else None,
        "title": title,
        "project_key": found.id if found else "",
        "essence": essence if len(essence) <= ESSENCE_CHARS else essence[:ESSENCE_CHARS - 1] + "…",
        "at": member.at,
        "chat": member.chat,
    }, also


class Rows:
    """The rows built so far, by topic (one thread: the full pass's, app/web/web_sync.py push_catalog)."""

    def __init__(self) -> None:
        self.kept = {}

    def item(self, state, owner_chat, topic, member, ver, clock) -> tuple:
        """(the ``catalog`` item of ``topic``, or None for a kind without one; whether its files were looked at). A kept one is
        given again while ``member`` is the same and its files were looked at less than RECHECK_SECONDS ago (``clock``,
        monotonic) or have not changed; otherwise it is built again, stamped ``ver``. A file that cannot be read now leaves the
        kept one as it was, to be read again the next time (no stamps: they match none), and raises Unreadable when there is
        none: the page keeps what it has of the topic, neither a row with no number nor a deletion. A history the title is read
        from (core/topics.py title_of) is one of those files; a row whose title went empty is taken for one too (a topic does
        not lose its title)."""
        kept = self.kept.get(topic)
        same = kept is not None and (kept.at, kept.chat) == (member.at, member.chat)
        if same and clock - kept.checked < RECHECK_SECONDS:
            return kept.item, False
        stamps = (file_cache.stamp(topic_file(state, topic)), file_cache.stamp(topic_gist.path(state, topic)))
        if same and kept.stamps == stamps + tuple(file_cache.stamp(path) for path in kept.also):
            self.kept[topic] = dataclasses.replace(kept, checked=clock)
            return kept.item, True
        try:
            data, also = row(state, owner_chat, topic, member, stamps[0])
            if (data is not None and data["title"] in ("", UNTITLED) and kept is not None and kept.item
                    and kept.item["data"]["title"] not in ("", UNTITLED)):
                raise Unreadable("标题读成了空的")
        except Unreadable:
            if kept is None:
                raise
            self.kept[topic] = dataclasses.replace(kept, stamps=())
            return kept.item, True
        each = None if data is None else web_sync.item("catalog", topic, data, ver=ver)
        self.kept[topic] = Kept(member.at, member.chat, stamps + tuple(stamp for _, stamp in also), clock, each,
                                tuple(path for path, _ in also))
        return each, True

    def forget(self, topics) -> None:
        """The rows of ``topics`` (gone from the page) are not kept."""
        for topic in topics:
            self.kept.pop(topic, None)
