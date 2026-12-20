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
from covey.core import board_read, butler, butler_tracks, collab, desk_state, job_archive, look, projects, topic_gist, topic_pins, topic_seen, turn_index
from covey.core.jobs import job_file, jobs_dir, topic_job_records
from covey.core.state import read_object
from covey.core.store import directory_store
from covey.core.text import no_paths
from covey.core.topics import topic_file, topic_number, topic_title

# web/shared/search.ts SEARCH_TERMS_MOST, SEARCH_TERM_CHARS, SEARCH_QUERY_CHARS: the words the page's search takes.
TERMS_MOST, TERM_CHARS, QUERY_CHARS = 6, 64, 200
WORD_CHARS = 1  # Single-character words are allowed; short-needle archive scans are bounded by SHORT_SCAN_ROWS / SHORT_SCAN_MS.
# web/shared/api.interface.ts HISTORY_SEARCH_LIMIT, HISTORY_SEARCH_LIMIT_MOST, HISTORY_SEARCH_HITS_SHOWN.
LIMIT, LIMIT_MOST, HITS_SHOWN = 20, 50, 3
OFFSET_MOST = 500
SHORT_SCAN_ROWS, SHORT_SCAN_MS = 6000, 2500
FUZZY_SCAN_ROWS, FUZZY_SCAN_MS = 3000, 1200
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
COMPACT_SEP = re.compile(r"[-_./:\s]+")
COMPACT_SEP_CHAR = re.compile(r"[-_./:\s]")
COMMIT_RE = re.compile(r"^[0-9a-f]{6,40}$", re.ASCII)
COMMIT_TOKEN_RE = re.compile(r"[0-9a-f]{6,40}", re.ASCII)
ASCII_WORD_RE = re.compile(r"^[a-z][a-z0-9]{3,}$", re.ASCII)
ASCII_TOKEN_RE = re.compile(r"[a-z0-9]+", re.ASCII)
ASCII_IDENT_RE = re.compile(r"[a-z0-9]+(?:[-_./:][a-z0-9]+)*", re.ASCII)
CJK_RE = re.compile(r"[\u4e00-\u9fff]")
# Control characters (but tab and line breaks) and lone surrogates: refused (workbench.outbox-check.ts the same), a lone surrogate
# can be neither stored by the page's database nor asked of the 老对话全文索引.
UNFIT = re.compile(r"[\x00-\x08\x0e-\x1f\x7f-\x9f\ud800-\udfff]")
OWNER_WORDS = "用户的话"
SAID = ("结果", OWNER_WORDS)  # Of a turn's words (core/turn_index.py ``words``), those of its conversation.
# What ``archive`` says of the turns 按月归档 put away: searched, being built (a while after a start), not on this machine
# (a network disk without COVEY_LOCK_ROOT, a SQLite without trigram, no Keeper), or nothing was ever archived.
SEARCHED, BUILDING, UNAVAILABLE, NONE = "searched", "building", "unavailable", "none"
SCOPES = frozenset({"", "all", "butler"})
LAYERS = frozenset({"", "all", "project", "topic", "project_topic", "butler"})
STATUSES = frozenset({"", "all", "waiting", "running", "result", "stopped"})
TIME_RANGES = frozenset({"", "all", "today", "7d", "30d"})
DESK_STATES = frozenset({"", "all", "open", "closed"})
PAYLOAD_KEYS = frozenset({"query", "project_key", "limit", "scope", "layer", "status", "time", "after", "desk", "offset"})
WAITING_STATUSES = look.WAITS
RUNNING_STATUSES = look.RUNS | frozenset({"queued"})
FINISHED_STATUSES = look.FINISHED
STOPPED_STATUSES = look.STOPPED | frozenset({"cancelled"})
TIME_SECONDS = {"today": 86400, "7d": 7 * 86400, "30d": 30 * 86400}
MAX_AFTER = 4_102_444_800  # 2100-01-01T00:00:00Z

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
    scope: str = ""
    layer: str = ""
    status: str = ""
    time_range: str = ""
    after: int = 0
    desk: str = ""
    offset: int = 0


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
    """The page's ``history_search`` payload checked: ``query``, optional ``project_key``, ``limit``, ``scope``, ``layer``,
    ``status``, ``time``, ``after``, ``desk`` and ``offset``, nothing else. ValueError says what is wrong
    (web/server/modules/workbench/workbench.outbox-check.ts historySearchShape says the same)."""
    extra = sorted(set(payload) - PAYLOAD_KEYS)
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
        raise ValueError("搜更早的对话至少要带一个不是 T 号的词（只写 T 号的直接按号找）")
    project = payload.get("project_key", "")
    if project != "" and not (isinstance(project, str) and PROJECT_ID.fullmatch(project)):
        raise ValueError("history_search 的 project_key 不对")
    limit = payload.get("limit", LIMIT)
    if type(limit) is not int or not 1 <= limit <= LIMIT_MOST:
        raise ValueError(f"history_search 的 limit 要是 1 到 {LIMIT_MOST} 的整数")
    scope = payload.get("scope", "")
    if not isinstance(scope, str) or scope not in SCOPES:
        raise ValueError("history_search 的 scope 不对")
    layer = payload.get("layer", "")
    if not isinstance(layer, str) or layer not in LAYERS:
        raise ValueError("history_search 的 layer 不对")
    status = payload.get("status", "")
    if not isinstance(status, str) or status not in STATUSES:
        raise ValueError("history_search 的 status 不对")
    time_range = payload.get("time", "")
    if not isinstance(time_range, str) or time_range not in TIME_RANGES:
        raise ValueError("history_search 的 time 不对")
    after = payload.get("after", 0)
    if type(after) is not int or not 0 <= after <= MAX_AFTER:
        raise ValueError("history_search 的 after 不对")
    desk = payload.get("desk", "")
    if not isinstance(desk, str) or desk not in DESK_STATES:
        raise ValueError("history_search 的 desk 不对")
    offset = payload.get("offset", 0)
    if type(offset) is not int or not 0 <= offset <= OFFSET_MOST:
        raise ValueError(f"history_search 的 offset 要是 0 到 {OFFSET_MOST} 的整数")
    return Request(
        terms,
        project,
        limit,
        scope="" if scope == "all" else scope,
        layer="" if layer == "all" else layer,
        status="" if status == "all" else status,
        time_range="" if time_range == "all" else time_range,
        after=after,
        desk="" if desk == "all" else desk,
        offset=offset,
    )


class Scope:
    """The turns the page may be told of: of ``owner``'s private chat and of the groups ``shown`` (chat id -> its view on the
    page, app/web/web_sync.py group_scope), never a 咨询通道 nor a 代答 contact's. Butler slots are searched when ``scope`` or
    ``layer`` asks for ``butler`` (normalised onto the owner's main butler topic key so the page opens ``/butler`` cleanly);
    with ``project`` (a project id), only that project's topics and its lead; ``layer`` and ``desk`` narrow further."""

    def __init__(self, state, owner, shown, project, scope="", layer="", desk="") -> None:
        self.state, self.owner, self.shown, self.project = Path(state), owner, shown, project
        self.scope, self.layer, self.desk = scope, layer, desk
        self.butler_key = butler.butler_topic_id(owner)
        # Default scope="all" + layer="all" includes the owner's butler hall to align with /api/search?v=2;
        # narrowing by project or non-butler layer keeps butler turns out.
        self.include_butler = (not project) and (scope in ("", "butler")) and (layer in ("", "butler"))
        self.chats = frozenset({owner}) if (scope == "butler" or layer == "butler") else frozenset({owner, *shown})
        self.kept: dict[str, bool] = {}
        self.topic_data: dict[str, dict] = {}
        self.wanted: dict[str, bool] = {}
        self.project_names: dict[str, str] = {}
        self.project_is_group: dict[str, bool] = {}
        self.meta_words: dict[str, tuple[tuple[str, str, bool], ...]] = {}
        self.now = time.time()
        self.desk_entries = desk_state.read_all(self.state) if desk else {}
        self.seen_map = topic_seen.read_seen(self.state) if desk else {}
        self.pinned_topics = topic_pins.all_pinned(self.state) if desk else set()
        self.active_revisits = desk_state.active_revisit_topics(self.state) if desk else frozenset()
        self.active_bgs = desk_state.active_bg_topics(self.state) if desk else frozenset()
        dismissed_rec = read_object(self.state / "pinned-topics.json") if desk else {}
        raw_off = dismissed_rec.get("dismissed") if dismissed_rec.get("chat_id") == owner else {}
        self.dismissed_at: dict[str, float] = {
            k: float(v.get("at") or 0.0) if isinstance(v, dict) else float("inf")
            for k, v in (raw_off.items() if isinstance(raw_off, dict) else ())
            if isinstance(k, str)
        }

    def canonical_topic(self, record) -> str:
        topic = str(record.get("topic_id") or "")
        chat = str(record.get("chat_id") or "")
        if chat == self.owner and butler_tracks.slot_of(topic, chat) is not None:
            return self.butler_key
        return topic

    def keeps(self, record) -> bool:
        """Whether ``record``'s topic is one the page shows for the requested scope/layer."""
        topic, chat = record.get("topic_id"), str(record.get("chat_id") or "")
        if not (isinstance(topic, str) and topic and chat in self.chats) or collab.is_channel(topic):
            return False
        if chat == self.owner:
            is_butler = butler_tracks.slot_of(topic, chat) is not None
            if self.layer == "butler":
                return is_butler
            if is_butler:
                return self.include_butler
            if topic not in self.kept:
                self.kept[topic] = not bool(self.read_topic(topic).get("proxy"))
            return self.kept[topic]
        if self.layer == "butler":
            return False
        if topic not in self.kept:  # A group's: read once a search, as topics_search reads it (app/butler/butler_search.py scope).
            self.kept[topic] = not (butler.is_butler_topic(topic, chat) or self.read_topic(topic).get("proxy"))
        return self.kept[topic]

    def read_topic(self, topic) -> dict:
        if topic not in self.topic_data:
            self.topic_data[topic] = read_object(topic_file(self.state, topic))
        return self.topic_data[topic]

    def project_name(self, project_id) -> str:
        if project_id not in self.project_names:
            rec = projects.read_record(self.state, project_id, readonly=True)
            self.project_names[project_id] = " ".join(str(rec.get("name") or "").split())
            self.project_is_group[project_id] = projects.is_group(rec)
        return self.project_names[project_id]

    def is_group_project(self, project_id) -> bool:
        if project_id not in self.project_is_group:
            rec = projects.read_record(self.state, project_id, readonly=True)
            self.project_is_group[project_id] = projects.is_group(rec)
            self.project_names.setdefault(project_id, " ".join(str(rec.get("name") or "").split()))
        return self.project_is_group[project_id]

    def wants(self, topic) -> bool:
        """Whether ``topic`` satisfies ``project``, ``scope``, ``layer`` and ``desk`` filters."""
        if topic in self.wanted:
            return self.wanted[topic]
        is_butler = topic == self.butler_key
        projects_on = projects.enabled()
        found = None if is_butler else projects.topic_project(self.state, topic)
        # A light group (mode="group") has no active lead; a downgraded group's sealed former lead and every lead
        # when COVEY_PROJECTS=0 are sealed (projects.SEALED_LEAD) and hidden on the page.
        is_group = found is not None and self.is_group_project(found.id)
        if found is not None and found.role == projects.LEAD:
            if (not projects_on or is_group
                    or projects.lead_standing(self.state, topic, self.owner) == projects.SEALED_LEAD):
                self.wanted[topic] = False
                return False
        # Mirror web_collect.py: with COVEY_PROJECTS=0, member topics of managed projects show as ordinary topics.
        if found is not None and not projects_on and not is_group:
            found = None
        ok = (found is not None and found.id == self.project) if self.project else True
        if ok and self.scope == "butler":
            ok = is_butler or found is None
        if ok and self.layer:
            if self.layer == "butler":
                ok = is_butler
            elif self.layer == "project":
                ok = found is not None and found.role == projects.LEAD and not is_group
            elif self.layer == "project_topic":
                ok = found is not None and found.role != projects.LEAD and not is_group
            elif self.layer == "topic":
                ok = (not is_butler) and (found is None or (found.role != projects.LEAD and is_group))
        if ok and self.desk:
            ok = self._effective_desk_for(topic) == self.desk
        self.wanted[topic] = ok
        return ok

    def _effective_desk_for(self, topic: str) -> str:
        """Compute effective desk_state including 3-day auto-settle to match web Postgres snapshot semantics."""
        if topic == self.butler_key:
            return desk_state.STATE_OPEN
        entry = self.desk_entries.get(topic)
        data = self.read_topic(topic)
        found = projects.project_in(data)
        if found is not None and found.role == projects.LEAD:
            return desk_state.STATE_OPEN
        if entry is None:
            raw_desk = data.get("desk_state")
            if raw_desk in ("closed", "ephemeral"):
                return str(raw_desk)
        default_st = desk_state.STATE_OPEN if entry is not None else desk_state.default_desk_state(
            self.state, topic, topic_data=data
        )
        t_jobs = topic_job_records(self.state, topic, readonly=True)
        running = False
        has_waiting = False
        last_ended_at = 0.0
        latest_ended = None
        for rec in t_jobs:
            status = rec.get("status")
            if status in board_read.RUNNING:
                running = True
            elif status == "waiting_user":
                has_waiting = True
            elif not board_read.unrun(rec):
                end = board_read.ended_at(rec)
                if end > last_ended_at:
                    last_ended_at = end
                    latest_ended = rec
        t_qs = ([q for _, q in directory_store(self.state / "questions").query(topic_id=topic, readonly=True)]
                if has_waiting else ())
        waiting_non_idle = has_waiting and any(
            rec.get("status") == "waiting_user" and not board_read.set_aside(rec, t_qs)
            for rec in t_jobs
        )
        dismissed_at = self.dismissed_at.get(topic, -1.0)
        stopped_unignored = (
            latest_ended is not None
            and look.record_tone(latest_ended) == "stopped"
            and last_ended_at > dismissed_at
        )
        seen_at = float(self.seen_map.get(topic, 0.0))
        manual = desk_state.is_manual_unseen(topic, self.seen_map, entry)
        recent_unseen = (
            latest_ended is not None
            and last_ended_at > 0
            and last_ended_at > dismissed_at
            and latest_ended.get("status") != "cancelled"
            and (self.now - last_ended_at) <= board_read.RESULT_AGE
            and seen_at < last_ended_at
        )
        unseen = manual or recent_unseen
        created_at = desk_state.topic_created_at(self.state, topic, topic_data=data) if last_ended_at <= 0 else 0.0
        signals = desk_state.DeskSignals(
            last_ended_at=last_ended_at,
            topic_created_at=created_at,
            seen_at=seen_at,
            pinned=topic in self.pinned_topics,
            unseen=unseen,
            running=running,
            waiting_non_idle=waiting_non_idle,
            stopped_unignored=stopped_unignored,
            has_revisit=topic in self.active_revisits,
            has_bg=topic in self.active_bgs,
        )
        return desk_state.effective_desk(entry, signals, now=self.now, default_state=default_st).state

    def topic_words(self, topic) -> tuple[tuple[str, str, bool], ...]:
        """Topic-level engineering clues (title, topic_gist, repos, workspace, project name) read once per topic per search."""
        if topic in self.meta_words:
            return self.meta_words[topic]
        if topic == self.butler_key:
            items = (("标题", "大厅 · 管家", True),)
            self.meta_words[topic] = items
            return items
        data = self.read_topic(topic)
        out: list[tuple[str, str, bool]] = []
        found = projects.project_in(data)
        if found is not None and found.role == projects.LEAD:
            pname = self.project_name(found.id) or "专项"
            out.append(("标题", f"{pname} · 负责人", True))
        else:
            title = topic_title(self.state, topic)
            if title:
                out.append(("标题", title, True))
        gist = read_object(topic_gist.path(self.state, topic))
        if gist:
            gist_parts = [turn_index.plain(gist[k]) for k in topic_gist.FIELDS if gist.get(k)]
            gist_text = " · ".join(part for part in gist_parts if part)
            if gist_text:
                out.append(("话题要点", gist_text, True))
        repo_parts: list[str] = []
        for entry in data.get("repos") or ():
            if not isinstance(entry, dict):
                continue
            for key in ("name", "branch", "worktree_tail"):
                val = str(entry.get(key) or "").strip()
                if val and val not in repo_parts:
                    repo_parts.append(val)
        ws = str(data.get("workspace_name") or "").strip()
        if ws:
            if ws.lower().startswith("file://"):
                ws = ws[7:]
                if ws.lower().startswith("localhost/"):
                    ws = ws[len("localhost"):]
            if ws.startswith(("/", "~")) or "/" in ws or "\\" in ws or (
                len(ws) == 2 and ws[0].isalpha() and ws[1] == ":"
            ):
                tail = ws.rstrip("/\\")
                if not tail or tail == "~" or (len(tail) == 2 and tail[0].isalpha() and tail[1] == ":"):
                    ws = ""
                else:
                    ws = tail.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
            ws = no_paths(ws).strip()
        if ws and ws not in repo_parts:
            repo_parts.append(ws)
        if repo_parts:
            out.append(("仓库", " ".join(repo_parts), True))
        if found is not None and found.role != projects.LEAD:
            pname = self.project_name(found.id)
            if pname:
                out.append(("专项名", pname, True))
        items = tuple(out)
        self.meta_words[topic] = items
        return items


@dataclasses.dataclass
class Found:
    """A turn with every word: its record's fields, where the words were and the snippet there, whether it is archived,
    best match quality (0 exact, 1 compact/commit prefix, 2 fuzzy) and whether it matched only via topic-level metadata."""
    record: dict
    where: str
    owner: bool
    snippet: str
    archived: bool
    quality: int = 0
    meta_only: bool = False
    topic_key: str = ""


def snippet(text, at, terms=()) -> str:
    """SNIP_CHARS characters of ``text`` (scrubbed of absolute local paths first so slicing never exposes half a path),
    from SNIP_BEFORE before the match position, its white space one space, "…" where it is cut."""
    clean = no_paths(text)
    if clean != text and terms:
        clean_low = turn_index.fold(clean)
        clean_comp = COMPACT_SEP.sub("", clean_low)
        best_at = len(clean_low)
        for term in terms:
            if term.code:
                continue
            q, pos = term_match_pos(term.text, clean_low, clean_comp, COMPACT_SEP.sub("", term.text))
            if q >= 0 and pos < best_at:
                best_at = pos
        at = best_at if best_at < len(clean_low) else min(at, len(clean))
    else:
        at = min(at, len(clean))
    left = max(0, at - SNIP_BEFORE)
    right = min(len(clean), left + SNIP_CHARS)
    return ("…" if left else "") + " ".join(clean[left:right].split()) + ("…" if right < len(clean) else "")


def edit_distance_at_most_one(a: str, b: str) -> bool:
    """True when ``a`` and ``b`` have Damerau-Levenshtein distance <= 1 (1 substitution, insertion, deletion or adjacent swap)."""
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return False
    i = 0
    limit = min(la, lb)
    while i < limit and a[i] == b[i]:
        i += 1
    if i == limit:
        return True
    if la == lb:
        if a[i + 1:] == b[i + 1:]:
            return True
        return i + 1 < la and a[i] == b[i + 1] and a[i + 1] == b[i] and a[i + 2:] == b[i + 2:]
    if la + 1 == lb:
        return a[i:] == b[i + 1:]
    return a[i + 1:] == b[i:]


def term_match_pos(term_text: str, low: str, compact: str, term_compact: str) -> tuple[int, int]:
    """Match ``term_text`` against ``low``/``compact``: returns ``(quality, pos)`` where quality is 0 (exact), 1 (separator-free
    compact or short/long commit hash prefix), 2 (typo/ordered-window fuzzy) or -1 (miss)."""
    pos = low.find(term_text)
    if pos >= 0:
        return 0, pos
    if COMMIT_RE.fullmatch(term_text):
        for m in COMMIT_TOKEN_RE.finditer(low):
            tok = m.group(0)
            if tok.startswith(term_text) or term_text.startswith(tok):
                return 1, m.start()
    if len(term_compact) >= 2 and term_compact in compact:
        # Map the compact hit back to its exact start offset in ``low`` so snippets center on the real matched word.
        first = term_compact[0]
        pos = -1
        s = low.find(first)
        while s >= 0:
            li, ti = s, 0
            while li < len(low) and ti < len(term_compact):
                ch = low[li]
                if ch == term_compact[ti]:
                    ti += 1
                    li += 1
                elif COMPACT_SEP_CHAR.fullmatch(ch):
                    li += 1
                else:
                    break
            if ti == len(term_compact):
                pos = s
                break
            s = low.find(first, s + 1)
        return 1, pos if pos >= 0 else 0
    if len(term_compact) >= 4 and ASCII_WORD_RE.fullmatch(term_compact) and not COMMIT_RE.fullmatch(term_text):
        is_plain = term_text == term_compact
        tlen = len(term_compact)
        hay = low if is_plain else compact
        may_hit = (term_compact[:2] in hay or term_compact[-2:] in hay) if tlen >= 5 else (term_compact[0] in hay or term_compact[-1] in hay)
        if may_hit:
            pat = ASCII_TOKEN_RE if is_plain else ASCII_IDENT_RE
            for m in pat.finditer(low):
                raw_tok = m.group(0)
                candidates = [raw_tok]
                if not is_plain and "/" in raw_tok:
                    # Also test each path segment (e.g. basename web_history_search.py inside a/b/web_history_search.py).
                    candidates.extend(seg for seg in raw_tok.split("/") if len(seg) >= 3)
                for cand in candidates:
                    tok = cand if is_plain else COMPACT_SEP.sub("", cand)
                    if abs(len(tok) - tlen) <= 1 and edit_distance_at_most_one(term_compact, tok):
                        return 2, m.start()
                    if tlen >= 5 and len(tok) > tlen + 1 and edit_distance_at_most_one(term_compact, tok[:tlen]):
                        return 2, m.start()
    if len(term_text) >= 3 and CJK_RE.search(term_text):
        first = term_text[0]
        start = low.find(first)
        max_span = len(term_text) + 2
        while start >= 0:
            end_lim = min(len(low), start + max_span)
            cursor = start + 1
            ok = True
            for ch in term_text[1:]:
                nxt = low.find(ch, cursor, end_lim)
                if nxt < 0:
                    ok = False
                    break
                cursor = nxt + 1
            if ok:
                return 2, start
            start = low.find(first, start + 1)
        for idx in range(len(term_text) - 1):
            if term_text[idx] == term_text[idx + 1]:
                continue
            swapped = term_text[:idx] + term_text[idx + 1] + term_text[idx] + term_text[idx + 2:]
            spos = low.find(swapped)
            if spos >= 0:
                return 2, spos
    return -1, -1


def match(terms, number, words, archived, record, topic_words=()) -> Found | None:
    """The turn of ``record`` (its topic's ``number``, 0 for none) as Found when every term matches across its words and
    optional ``topic_words`` (title, gist, repos, project name), else None. Exact matches rank before compact and fuzzy ones;
    SAID (result / owner's words) wins ties before checkpoint fields and topic metadata."""
    if any(term.code and term.number != number for term in terms):
        return None
    turn_folded = []
    for where, text, made in words:
        low = turn_index.fold(text)
        turn_folded.append((where, text, made, low, COMPACT_SEP.sub("", low), False))
    meta_folded = []
    for where, text, made in topic_words:
        low = turn_index.fold(text)
        meta_folded.append((where, text, made, low, COMPACT_SEP.sub("", low), True))
    all_fields = [*turn_folded, *meta_folded]
    term_compacts = [COMPACT_SEP.sub("", term.text) for term in terms]

    in_turn = False
    in_own_meta = False
    worst_quality = 0
    for term, tcomp in zip(terms, term_compacts):
        if term.code:
            continue
        best_q = -1
        hit_turn = False
        hit_own_meta = False
        for where, _text, _made, low, comp, is_meta in all_fields:
            q, _pos = term_match_pos(term.text, low, comp, tcomp)
            if q >= 0:
                if best_q < 0 or q < best_q:
                    best_q = q
                if not is_meta:
                    hit_turn = True
                elif where != "专项名":
                    hit_own_meta = True
        if best_q >= 0:
            worst_quality = max(worst_quality, best_q)
            if hit_turn:
                in_turn = True
            elif hit_own_meta:
                in_own_meta = True
        elif term.number is None or term.number != number:
            return None
    if not in_turn and not in_own_meta:
        return None

    pool = turn_folded if in_turn else [item for item in meta_folded if item[0] != "专项名"]
    if not pool:
        return None
    best = None
    best_rank = (-1, -99, -1)  # (matched_count, -worst_quality, is_said)
    best_pos = 0
    for where, text, made, low, comp, is_meta in pool:
        matched_count = 0
        field_q = 0
        first_pos = len(low)
        for term, tcomp in zip(terms, term_compacts):
            if term.code:
                continue
            q, pos = term_match_pos(term.text, low, comp, tcomp)
            if q >= 0:
                matched_count += 1
                field_q = max(field_q, q)
                if pos < first_pos:
                    first_pos = pos
        if matched_count == 0:
            continue
        rank = (matched_count, -field_q, 1 if (not is_meta and where in SAID) else 0)
        if rank > best_rank:
            best_rank = rank
            best = (where, text, made, low, is_meta)
            best_pos = first_pos
    if best is None:
        return None
    where, text, made, low, is_meta = best
    shown = text if len(text) == len(low) else low  # Lower case may change a length (İ): then the snippet is of the folded text.
    return Found(
        record,
        where,
        not is_meta and (not made or where == OWNER_WORDS),
        snippet(shown, best_pos, terms),
        archived,
        quality=worst_quality,
        meta_only=not in_turn,
    )


def needles(terms) -> list[str]:
    """The words the 老对话全文索引 is asked for (core/turn_index.py ``older``: any turn with one of them, checked here): the longest
    of those that must be in a turn's words; with numbers only, every one of them, since any of them may be met by the topic's
    number instead (``12 56``: T12's turns need hold only 56)."""
    words = [term.text for term in terms if not term.code and term.number is None]
    return [max(words, key=len)] if words else [term.text for term in terms if not term.code]


def fuzzy_recall_needles(terms) -> list[str]:
    """Pigeonhole halves and separator-split pieces for 1-edit / separator-tolerant archive recall without extra DB extensions."""
    out: list[str] = []
    seen: set[str] = set()

    def add(piece: str) -> None:
        if len(piece) >= 2 and piece not in seen:
            seen.add(piece)
            out.append(piece)

    for term in terms:
        if term.code or term.number is not None:
            continue
        text = term.text
        parts = [p for p in COMPACT_SEP.split(text) if len(p) >= 2]
        if len(parts) > 1:
            for p in parts:
                add(p)
        if len(text) >= 4:
            mid = len(text) // 2
            add(text[:mid])
            add(text[mid:])
            # Separator-free long ASCII runs (e.g. ``webhistorysearch`` -> ``web_history_search``): 3-char head/tail
            # anchors ensure FTS5 trigram recall across underscores/hyphens, matching web/shared/search.ts.
            if len(parts) == 1 and len(text) >= 6 and ASCII_WORD_RE.fullmatch(text):
                add(text[:3])
                add(text[-3:])
        elif len(text) == 3 and CJK_RE.search(text):
            # 3-char CJK typo/ordered-window recall: either first 2 or last 2 chars survive.
            add(text[:2])
            add(text[1:])
        if COMMIT_RE.fullmatch(text) and len(text) > 7:
            add(text[:7])
    return out


def status_matches(latest_status: str, wanted: str) -> bool:
    if not wanted:
        return True
    if wanted == "waiting":
        return latest_status in WAITING_STATUSES
    if wanted == "running":
        return latest_status in RUNNING_STATUSES
    if wanted == "result":
        return latest_status in FINISHED_STATUSES
    if wanted == "stopped":
        return latest_status in STOPPED_STATUSES
    return True


def _topic_archive_ids(scope: Scope, topic: str) -> tuple[str, ...]:
    if topic == scope.butler_key:
        return tuple(dict.fromkeys((scope.butler_key, *butler_tracks._slots(scope.owner))))
    return (topic,)


def search(env, owner, shown, req) -> dict:
    """The ``history_search`` answer of ``req`` for the page (web/shared/api.interface.ts HistorySearchResult). ``owner``: the
    owner's private chat; ``shown``: the groups the page shows, chat id -> its view (``key``)."""
    began = time.monotonic()
    state = Path(env.state_dir)
    scope = Scope(state, owner, shown, req.project, scope=req.scope, layer=req.layer, desk=req.desk)
    cutoff = req.after if req.after > 0 else (int(time.time()) - TIME_SECONDS[req.time_range] if req.time_range in TIME_SECONDS else 0)
    found: list[Found] = []
    hot_names: set[str] = set()
    # A topic's number is read (once a process, core/topics.py topic_number) only when a word can be one.
    numbered = any(term.number is not None for term in req.terms)
    numbers: dict[str, dict[str, int]] = {}  # Topic -> {its record file names in jobs/ -> job number}, for ``turn``.
    latest_status: dict[str, tuple[float, int, str]] = {}
    resolved_status: dict[str, str] = {}

    def note_status(topic: str, record: dict) -> None:
        key = (when(record), job_archive.job_number(record))
        prev = latest_status.get(topic)
        if prev is None or key >= (prev[0], prev[1]):
            latest_status[topic] = (key[0], key[1], str(record.get("status") or ""))

    def resolve_latest_status(topic: str) -> str:
        """True latest status of ``topic`` across jobs/ and archive manifests so an older matched failed turn cannot shadow a newer done turn."""
        if topic in resolved_status:
            return resolved_status[topic]
        cur_when, cur_job, cur_st = latest_status.get(topic, (0.0, 0, ""))
        best_job, best_entry = cur_job, None
        for tid in _topic_archive_ids(scope, topic):
            for num, name, month in job_archive.topic_entries(state, tid):
                if num > best_job:
                    best_job = num
                    best_entry = (name, month)
        if best_entry is not None:
            rec = job_archive.read_entry(state, best_entry[0], best_entry[1])
            if isinstance(rec, dict):
                cur_st = str(rec.get("status") or cur_st)
                latest_status[topic] = (max(cur_when, when(rec)), best_job, cur_st)
        resolved_status[topic] = cur_st
        return cur_st

    def status_ok_topics() -> set[str]:
        topics_set = {h.topic_key or h.record["topic_id"] for h in found}
        if not req.status:
            return topics_set
        return {t for t in topics_set if status_matches(resolve_latest_status(t), req.status)}

    def take(record):
        name = job_file(state, str(record.get("key") or "")).name
        hot_names.add(name)
        if not scope.keeps(record):
            return False
        topic = scope.canonical_topic(record)
        numbers.setdefault(topic, {})[name] = job_archive.job_number(record)
        note_status(topic, record)
        if cutoff and when(record) < cutoff:
            return False
        if not scope.wants(topic):
            return False
        tnum = 0 if topic == scope.butler_key else (topic_number(state, topic) if numbered else 0)
        hit = match(req.terms, tnum, butler_search.fields(record), False, record, topic_words=scope.topic_words(topic))
        if hit is not None:
            kept_rec = {key: record.get(key) for key in butler_search.KEPT}
            found.append(dataclasses.replace(hit, record=kept_rec, topic_key=topic))
        return False

    directory_store(jobs_dir(state)).query(take, chat_id=scope.chats if len(scope.chats) > 1 else owner)
    archive, note, archive_truncated = NONE, "", False
    if job_archive.max_job_id(state):
        asked = needles(req.terms)
        has_short = any(len(n) < 3 for n in asked)
        older = turn_index.older(
            state,
            asked,
            scope.chats,
            skip=hot_names,
            max_rows=SHORT_SCAN_ROWS if has_short else 0,
            max_ms=SHORT_SCAN_MS if has_short else 0,
        )
        archive = SEARCHED if not older.missing else BUILDING if older.waiting else UNAVAILABLE
        note = older.missing
        archive_truncated = older.truncated
        seen_archived_keys: set[str] = set()
        for record, words in older.turns:
            rec_key = str(record.get("key") or "")
            if rec_key:
                seen_archived_keys.add(rec_key)
            if not scope.keeps(record):
                continue
            topic = scope.canonical_topic(record)
            note_status(topic, record)
            if cutoff and when(record) < cutoff:
                continue
            if not scope.wants(topic):
                continue
            tnum = 0 if topic == scope.butler_key else (topic_number(state, topic) if numbered else 0)
            hit = match(req.terms, tnum, words, True, record, topic_words=scope.topic_words(topic))
            if hit is not None:
                found.append(dataclasses.replace(hit, topic_key=topic))
        # Check remaining needed topics AFTER applying req.status so status-filtered queries still trigger fuzzy archive recall.
        if archive == SEARCHED and len(status_ok_topics()) < req.offset + req.limit:
            extra_needles = [n for n in fuzzy_recall_needles(req.terms) if n not in asked]
            if extra_needles:
                fuzzy_older = turn_index.older(
                    state,
                    extra_needles,
                    scope.chats,
                    skip=hot_names,
                    max_rows=FUZZY_SCAN_ROWS,
                    max_ms=FUZZY_SCAN_MS,
                )
                archive_truncated = archive_truncated or fuzzy_older.truncated
                for record, words in fuzzy_older.turns:
                    rec_key = str(record.get("key") or "")
                    if rec_key and rec_key in seen_archived_keys:
                        continue
                    if not scope.keeps(record):
                        continue
                    topic = scope.canonical_topic(record)
                    note_status(topic, record)
                    if cutoff and when(record) < cutoff:
                        continue
                    if not scope.wants(topic):
                        continue
                    tnum = 0 if topic == scope.butler_key else (topic_number(state, topic) if numbered else 0)
                    hit = match(req.terms, tnum, words, True, record, topic_words=scope.topic_words(topic))
                    if hit is not None:
                        found.append(dataclasses.replace(hit, topic_key=topic))

    if req.status:
        ok_topics = status_ok_topics()
        found = [h for h in found if (h.topic_key or h.record["topic_id"]) in ok_topics]

    groups, total_topics, total_hits = grouped(state, scope, found, numbers, req.limit, req.offset, req.terms)
    out = {
        "terms": [term.text for term in req.terms],
        "groups": groups,
        "total": total_hits,
        "more": total_topics > req.offset + len(groups),
        "archive": archive,
        "archive_note": note,
        "ms": int((time.monotonic() - began) * 1000),
    }
    if req.offset:
        out["offset"] = req.offset
    if archive_truncated:
        out["truncated"] = True
    return out


def grouped(state, scope, found, numbers, limit, offset=0, terms=()) -> tuple[list[dict], int, int]:
    """The turns ``found`` by topic: exact T-number and higher match quality first, then newest hit first; sliced by
    ``offset``/``limit``. Returns ``(page_groups, total_topic_count, total_hit_count)``."""
    by_topic: dict[str, list[Found]] = {}
    for hit in sorted(found, key=lambda one: (when(one.record), job_archive.job_number(one.record)), reverse=True):
        key = hit.topic_key or hit.record["topic_id"]
        by_topic.setdefault(key, []).append(hit)

    exact_nums = {term.number for term in terms if term.number is not None}
    collapsed: list[tuple[str, list[Found], int, bool, float]] = []
    total_hits = 0
    for topic, hits in by_topic.items():
        # If a topic matched only via topic-level metadata (title/gist/repos), keep its single newest turn as representative.
        if all(h.meta_only for h in hits):
            kept_hits = [hits[0]]
        else:
            kept_hits = [h for h in hits if not h.meta_only]
        total_hits += len(kept_hits)
        best_q = min(h.quality for h in kept_hits)
        tnum = None if topic == scope.butler_key else scope.read_topic(topic).get("topic_number")
        is_exact = type(tnum) is int and tnum in exact_nums
        collapsed.append((topic, kept_hits, best_q, is_exact, when(kept_hits[0].record)))

    collapsed.sort(key=lambda row: (0 if row[3] else 1, row[2], -row[4], row[0]))
    page = collapsed[offset:offset + limit]
    groups = []
    for topic, hits, _q, _exact, _at in page:
        data = {} if topic == scope.butler_key else scope.read_topic(topic)
        ordinals = ordinals_of(state, topic, numbers.get(topic, {}), scope=scope)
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
    return groups, len(collapsed), total_hits


def ordinals_of(state, topic, hot, scope: Scope | None = None) -> list[int]:
    """The job numbers of every turn of ``topic``, in jobs/ (``hot``: file name -> number) and in the archive's manifests, sorted:
    the turn of a number is how many are not above it."""
    ids = _topic_archive_ids(scope, topic) if scope is not None else (topic,)
    archived = [number for tid in ids for number, name, _ in job_archive.topic_entries(state, tid) if name not in hot]
    return sorted([*hot.values(), *archived])


def heading(state, topic, data, scope, record) -> dict:
    """What a group says of its topic (as SearchGroup): number, title, kind (``butler`` for the owner's butler, ``lead`` for a
    project's lead, whose title is its project's name), project and the group's key on the page (the private chat's is ''). The
    chat is that of ``record`` (a turn of it, which Scope.keeps let in by that chat): a group's topic whose topic.json is gone
    is not taken for one of the private chat."""
    if topic == scope.butler_key:
        return {
            "topic_key": topic,
            "number": None,
            "title": "大厅 · 管家",
            "kind": "butler",
            "project_key": None,
            "chat": "",
        }
    number = data.get("topic_number")
    found = projects.project_in(data)
    if found is not None and not projects.enabled() and not scope.is_group_project(found.id):
        found = None
    chat = record["chat_id"]
    if found is not None and found.role == projects.LEAD:
        name = scope.project_name(found.id) or "专项"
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
