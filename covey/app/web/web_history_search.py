"""搜更早的对话 (docs/web.md 数据约定 v105 ``history_search``): the page's search over the words of every turn this machine keeps,
for what the page's own database does not have (topics quiet over 30 days, a long topic's earlier turns, the ones 按月归档 put
away). The page searches its database first and sends this on Enter or 搜更早的对话; its server marks the turns its database has
(their ``seq``), and both lists become one there. Read-only; the answer rides the ack's data (``answer``).

- ``request`` checks the payload once: ``query`` split as the page splits it (web/shared/search.ts searchTerms: NFKC, lower case,
  words between spaces, ``T12`` and ``#12`` a topic's number), with at least one word that is not a number of a topic and two
  characters or more; optional ``project_key`` (a project id) and ``limit`` (topics, 1 to LIMIT_MOST, LIMIT by default).
- Which turns (``Scope``): the owner's private chat and the groups the page shows (app/web/web_sync.py group_scope), neither the
  butler's own nor a 咨询通道's, nor a 代答 contact's topic: what the page itself shows. With ``project_key``, only that project's
  topics and its lead.
- A turn is found when every word is in its words (core/turn_index.py ``words``: the owner's words, the result, each field of
  its checkpoint, the status line; case-insensitive): a ``T12`` only in the turns of T12, a plain ``12`` in the words or as the
  number of the turn's topic, as long as one word is in the words. The turns in jobs/ are read from the store's cache and the
  checkpoints the butler's search keeps (app/butler/butler_search.py); the archived ones come from the 老对话全文索引, asked for
  the longest word (a word of two characters reads every turn of those chats there: about 1.4 s for 17 thousand on a tmpfs).
  When the index cannot answer, ``archive`` says why and the turns in jobs/ are still searched.
- The answer is grouped by topic as the page's own search is (web/shared/api.interface.ts SearchGroup): the topics with the
  newest turn found first, LIMIT of them, each with how many turns were found and the newest HITS_SHOWN; a turn says its task's
  number (``job_id``, what the page's turn of it carries), which turn of its topic it is (``turn``) and where the words were.
- The same request of the same scope within REUSE_SECONDS is answered from the last answer, not searched again (two tabs, a
  double Enter); the page's server also hands out one op for it (workbench.outbox.ts). No record lock, no Feishu call, nothing
  written.
"""
from __future__ import annotations

import bisect
import dataclasses
import re
import threading
import time
import unicodedata
from pathlib import Path

from covey.app.butler import butler_search
from covey.app.butler.butler_tools import when
from covey.core import butler, butler_tracks, collab, job_archive, projects, turn_index
from covey.core.jobs import job_file, jobs_dir
from covey.core.state import read_object
from covey.core.store import directory_store
from covey.core.topics import topic_file, topic_number, topic_title

# web/shared/search.ts SEARCH_TERMS_MOST, SEARCH_TERM_CHARS, SEARCH_QUERY_CHARS: the words the page's search takes.
TERMS_MOST, TERM_CHARS, QUERY_CHARS = 6, 64, 200
WORD_CHARS = 2  # The longest word that is not a topic's number has at least this many characters (topics_search's keyword's).
# web/shared/api.interface.ts HISTORY_SEARCH_LIMIT, HISTORY_SEARCH_LIMIT_MOST, HISTORY_SEARCH_HITS_SHOWN.
LIMIT, LIMIT_MOST, HITS_SHOWN = 20, 50, 3
SNIP_BEFORE, SNIP_CHARS = 40, 120  # Of a snippet, as web/server/modules/workbench/workbench.search.ts cuts the page's.
TITLE_CHARS = 120
UNTITLED = "（话题未知）"  # A topic with neither a number nor a title, as app/web/web_catalog.py names it.
REUSE_SECONDS = 30.0  # web/shared/api.interface.ts HISTORY_SEARCH_REUSE_MS.
REUSE_KEPT = 32  # Answers kept for REUSE_SECONDS at most; the oldest goes first.
JOB_ID = re.compile(r"[1-9][0-9]{0,19}")  # A task number the page's turns carry (workbench.history-search.ts JOB_ID_RE).
PROJECT_ID = re.compile(r"[0-9a-z]{6,32}")  # As core/web_sync.py MEMORY_KEY_RE's p:<id> (core/projects.py valid_id).
# JavaScript's \s, which web/shared/search.ts splits on, and not str.split's: \x1c-\x1f and \x85 are not white space there, U+FEFF
# is. Its \d is ASCII digits only: ``t١٢٣`` is a word there, not a topic's number.
SPACE = "\t\n\v\f\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
APART = re.compile(f"[{SPACE}]+")
CODE = re.compile(r"[t#](\d{1,6})", re.ASCII)
DIGITS = re.compile(r"\d{1,6}", re.ASCII)
JOINED = re.compile(f"(^|[{SPACE}])([t#])[{SPACE}]+(\\d{{1,6}})(?=[{SPACE}]|$)", re.ASCII)
# Control characters (but tab and line breaks) and lone surrogates: refused (workbench.outbox-check.ts the same), a lone surrogate
# can be neither stored by the page's database nor asked of the 老对话全文索引.
UNFIT = re.compile(r"[\x00-\x08\x0e-\x1f\x7f-\x9f\ud800-\udfff]")
OWNER_WORDS = "用户的话"
SAID = ("结果", OWNER_WORDS)  # Of a turn's words (core/turn_index.py ``words``), those of its conversation.
# What ``archive`` says of the turns 按月归档 put away: searched, being built (a while after a start), not on this machine
# (a network disk without COVEY_LOCK_ROOT, a SQLite without trigram, no Keeper), or nothing was ever archived.
SEARCHED, BUILDING, UNAVAILABLE, NONE = "searched", "building", "unavailable", "none"

_answers: dict[tuple, tuple[float, dict]] = {}  # Request and scope -> (monotonic time, the answer) for REUSE_SECONDS.
_answers_lock = threading.Lock()


@dataclasses.dataclass(frozen=True)
class Term:
    """One word of the query, as web/shared/search.ts SearchTerm: ``text`` folded; ``number`` the topic's number it can be;
    ``code`` when written as one (T12, #12), which then only matches that topic."""
    text: str
    number: int | None
    code: bool


@dataclasses.dataclass(frozen=True)
class Request:
    terms: tuple[Term, ...]
    project: str
    limit: int


def terms_of(query) -> tuple[Term, ...]:
    """The words of ``query`` as web/shared/search.ts searchTerms splits them: NFKC, lower case, at most QUERY_CHARS characters,
    between white space, each at most TERM_CHARS, the first TERMS_MOST different ones; ``T 12`` is one word."""
    line = unicodedata.normalize("NFKC", str(query)).lower()[:QUERY_CHARS]
    found, seen = [], set()
    for raw in APART.split(JOINED.sub(r"\1\2\3", line)):
        if not raw:
            continue
        word = raw[:TERM_CHARS]
        code = CODE.fullmatch(word)
        text = f"t{code.group(1)}" if code else word
        if text in seen:
            continue
        seen.add(text)
        number = int(code.group(1)) if code else int(word) if DIGITS.fullmatch(word) else None
        found.append(Term(turn_index.fold(text), number if number else None, bool(code)))
        if len(found) >= TERMS_MOST:
            break
    return tuple(found)


def request(payload) -> Request:
    """The page's ``history_search`` payload checked: ``query``, optional ``project_key`` and ``limit``, nothing else.
    ValueError says what is wrong (web/server/modules/workbench/workbench.outbox-check.ts historySearchShape says the same)."""
    extra = sorted(set(payload) - {"query", "project_key", "limit"})
    if extra:
        raise ValueError(f"history_search 不认识 {extra[0]}")
    query = payload.get("query")
    if isinstance(query, str) and UNFIT.search(query):
        raise ValueError("搜的词里有控制字符或不完整的字，删掉再搜")
    terms = terms_of(query) if isinstance(query, str) else ()
    if not terms:
        raise ValueError("搜更早的对话要带要搜的词")
    words = [term for term in terms if not term.code]
    if not words or max(len(term.text) for term in words) < WORD_CHARS:
        raise ValueError(f"搜更早的对话至少要有一个 {WORD_CHARS} 个字以上的词（只写 T 号的直接按号找）")
    project = payload.get("project_key", "")
    if project != "" and not (isinstance(project, str) and PROJECT_ID.fullmatch(project)):
        raise ValueError("history_search 的 project_key 不对")
    limit = payload.get("limit", LIMIT)
    if type(limit) is not int or not 1 <= limit <= LIMIT_MOST:
        raise ValueError(f"history_search 的 limit 要是 1 到 {LIMIT_MOST} 的整数")
    return Request(terms, project, limit)


class Scope:
    """The turns the page may be told of: of ``owner``'s private chat and of the groups ``shown`` (chat id -> its view on the
    page, app/web/web_sync.py group_scope), not of the butler's own topics, a 咨询通道 nor a 代答 contact's; with ``project``
    (a project id), of that project's topics and its lead only. One search's: what it reads of a topic is kept for it alone."""

    def __init__(self, state, owner, shown, project) -> None:
        self.state, self.owner, self.shown, self.project = Path(state), owner, shown, project
        self.chats = frozenset({owner, *shown})
        self.kept: dict[str, bool] = {}
        self.in_project: dict[str, bool] = {}

    def keeps(self, record) -> bool:
        """Whether ``record``'s topic is one the page shows (the project not looked at)."""
        topic, chat = record.get("topic_id"), str(record.get("chat_id") or "")
        if not (isinstance(topic, str) and topic and chat in self.chats) or collab.is_channel(topic):
            return False
        if chat == self.owner:  # Every slot of the butler's, also those of parallel tracks switched off since (slot_of, not track_of).
            return butler_tracks.slot_of(topic, chat) is None
        if topic not in self.kept:  # A group's: read once a search, as topics_search reads it (app/butler/butler_search.py scope).
            self.kept[topic] = not (butler.is_butler_topic(topic, chat) or read_object(topic_file(self.state, topic)).get("proxy"))
        return self.kept[topic]

    def wants(self, topic) -> bool:
        """Whether ``topic`` is in the project asked for (always without one): a member or its lead (core/projects.py)."""
        if not self.project:
            return True
        if topic not in self.in_project:
            found = projects.topic_project(self.state, topic)
            self.in_project[topic] = found is not None and found.id == self.project
        return self.in_project[topic]


@dataclasses.dataclass
class Found:
    """A turn with every word: its record's fields, where the words were and the snippet there, whether it is archived."""
    record: dict
    where: str
    owner: bool
    snippet: str
    archived: bool


def snippet(text, at) -> str:
    """SNIP_CHARS characters of ``text`` from SNIP_BEFORE before ``at``, its white space one space, "…" where it is cut."""
    left = max(0, at - SNIP_BEFORE)
    right = min(len(text), left + SNIP_CHARS)
    return ("…" if left else "") + " ".join(text[left:right].split()) + ("…" if right < len(text) else "")


def match(terms, number, words, archived, record) -> Found | None:
    """The turn of ``record`` (its topic's ``number``, 0 for none) as Found when every term is in it, else None: a code term only
    in its own topic's, a number term in ``words`` or as ``number``, any other in ``words`` ((where, text, made) each); at least
    one term in ``words``. Where: the field with the most terms; on a tie the result or the owner's words (SAID) before a field
    of the checkpoint or the status line, else the first of them: what was said in the turn is what the page's reader knows it
    by."""
    if any(term.code and term.number != number for term in terms):
        return None
    folded = [(where, text, made, turn_index.fold(text)) for where, text, made in words]
    best, best_count, in_words = None, 0, False
    for where, text, made, low in sorted(folded, key=lambda one: one[0] not in SAID):
        count = sum(1 for term in terms if not term.code and term.text in low)
        if count > best_count:
            best, best_count = (where, text, made, low), count
    for term in terms:
        if term.code:
            continue
        if any(term.text in low for *_, low in folded):
            in_words = True
        elif term.number is None or term.number != number:
            return None
    if not in_words or best is None:
        return None
    where, text, made, low = best
    at = min(low.find(term.text) for term in terms if not term.code and term.text in low)
    shown = text if len(text) == len(low) else low  # Lower case may change a length (İ): then the snippet is of the folded text.
    return Found(record, where, not made or where == OWNER_WORDS, snippet(shown, at), archived)


def needles(terms) -> list[str]:
    """The words the 老对话全文索引 is asked for (core/turn_index.py ``older``: any turn with one of them, checked here): the longest
    of those that must be in a turn's words; with numbers only, every one of them, since any of them may be met by the topic's
    number instead (``12 56``: T12's turns need hold only 56)."""
    words = [term.text for term in terms if not term.code and term.number is None]
    return [max(words, key=len)] if words else [term.text for term in terms if not term.code]


def search(env, owner, shown, req) -> dict:
    """The ``history_search`` answer of ``req`` for the page (web/shared/api.interface.ts HistorySearchResult). ``owner``: the
    owner's private chat; ``shown``: the groups the page shows, chat id -> its view (``key``)."""
    began = time.monotonic()
    state = Path(env.state_dir)
    scope = Scope(state, owner, shown, req.project)
    found: list[Found] = []
    hot_names: set[str] = set()
    # A topic's number is read (once a process, core/topics.py topic_number) only when a word can be one.
    numbered = any(term.number is not None for term in req.terms)
    numbers: dict[str, dict[str, int]] = {}  # Topic -> {its record file names in jobs/ -> job number}, for ``turn``.

    def take(record):
        name = job_file(state, str(record.get("key") or "")).name
        hot_names.add(name)
        if not scope.keeps(record):
            return False
        topic = record["topic_id"]
        numbers.setdefault(topic, {})[name] = job_archive.job_number(record)
        hit = match(req.terms, topic_number(state, topic) if numbered else 0, butler_search.fields(record), False, record)
        if hit is not None and scope.wants(topic):
            found.append(dataclasses.replace(hit, record={key: record.get(key) for key in butler_search.KEPT}))
        return False

    directory_store(jobs_dir(state)).query(take, chat_id=scope.chats if len(scope.chats) > 1 else owner)
    archive, note = NONE, ""
    if job_archive.max_job_id(state):
        older = turn_index.older(state, needles(req.terms), scope.chats, skip=hot_names)
        archive = SEARCHED if not older.missing else BUILDING if older.waiting else UNAVAILABLE
        note = older.missing
        for record, words in older.turns:
            if not scope.keeps(record):
                continue
            topic = record["topic_id"]
            hit = match(req.terms, topic_number(state, topic) if numbered else 0, words, True, record)
            if hit is not None and scope.wants(topic):
                found.append(hit)
    groups = grouped(state, scope, found, numbers, req.limit)
    return {
        "terms": [term.text for term in req.terms],
        "groups": groups,
        "total": len(found),
        "more": len({hit.record["topic_id"] for hit in found}) > len(groups),
        "archive": archive,
        "archive_note": note,
        "ms": int((time.monotonic() - began) * 1000),
    }


def grouped(state, scope, found, numbers, limit) -> list[dict]:
    """The turns ``found`` by topic: the ``limit`` topics with the newest of them first, each with its count and its newest
    HITS_SHOWN turns, newest first."""
    by_topic: dict[str, list[Found]] = {}
    for hit in sorted(found, key=lambda one: (when(one.record), job_archive.job_number(one.record)), reverse=True):
        by_topic.setdefault(hit.record["topic_id"], []).append(hit)
    groups = []
    for topic, hits in list(by_topic.items())[:limit]:
        data = read_object(topic_file(state, topic))
        ordinals = ordinals_of(state, topic, numbers.get(topic, {}))
        shown = []
        for hit in hits[:HITS_SHOWN]:
            # The page matches a turn by its task number; an old record without a sound one says '' and is not matched.
            job = str(hit.record.get("job_id") or "")
            shown.append({"job_id": job if JOB_ID.fullmatch(job) else "",
                          "turn": bisect.bisect_right(ordinals, job_archive.job_number(hit.record)),
                          "role": "owner" if hit.owner else "agent", "where": hit.where, "snippet": hit.snippet,
                          "at": when(hit.record), "archived": hit.archived})
        groups.append({**heading(state, topic, data, scope, hits[0].record), "count": len(hits), "at": when(hits[0].record),
                       "hits": shown})
    return groups


def ordinals_of(state, topic, hot) -> list[int]:
    """The job numbers of every turn of ``topic``, in jobs/ (``hot``: file name -> number) and in the archive's manifests, sorted:
    the turn of a number is how many are not above it."""
    archived = [number for number, name, _ in job_archive.topic_entries(state, topic) if name not in hot]
    return sorted([*hot.values(), *archived])


def heading(state, topic, data, scope, record) -> dict:
    """What a group says of its topic (as SearchGroup): number, title, kind (``lead`` for a project's lead, whose title is its
    project's name), project and the group's key on the page (the private chat's is ''). The chat is that of ``record`` (a turn of
    it, which Scope.keeps let in by that chat): a group's topic whose topic.json is gone is not taken for one of the private chat."""
    number = data.get("topic_number")
    found = projects.project_in(data)
    chat = record["chat_id"]
    if found is not None and found.role == projects.LEAD:
        name = " ".join(str(projects.read_record(state, found.id).get("name") or "").split()) or "专项"
        title = f"{name} · 负责人"
    else:
        title = topic_title(state, topic) or ("" if type(number) is int else UNTITLED)
    return {
        "topic_key": topic,
        "number": number if type(number) is int and number > 0 else None,
        "title": title if len(title) <= TITLE_CHARS else title[:TITLE_CHARS - 1] + "…",
        "kind": "lead" if found is not None and found.role == projects.LEAD else "topic",
        "project_key": found.id if found is not None else None,
        "chat": scope.shown[chat]["key"] if chat != scope.owner and chat in scope.shown else "",
    }


def answer(env, owner, shown, req) -> dict:
    """``search``'s answer, or the one given for the same request and scope less than REUSE_SECONDS ago (not one made while the
    老对话全文索引 was still being built)."""
    key = (str(env.state_dir), owner, tuple(sorted(shown)), req)
    now = time.monotonic()
    with _answers_lock:
        kept = _answers.get(key)
        if kept is not None and now - kept[0] < REUSE_SECONDS:
            return kept[1]
    data = search(env, owner, shown, req)
    if data["archive"] == BUILDING:  # Without the archived turns: the next search, once the index is built, searches them.
        return data
    with _answers_lock:
        for old in [old for old, (at, _) in _answers.items() if now - at >= REUSE_SECONDS]:
            del _answers[old]
        _answers[key] = (now, data)
        while len(_answers) > REUSE_KEPT:
            del _answers[next(iter(_answers))]
    return data
