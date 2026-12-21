"""老对话全文索引: a SQLite file with full-text search (FTS5, its trigram tokenizer) over the words of every job record, those
in jobs/ and those 按月归档 put away (core/job_archive.py), so the butler's topics_search (app/butler/butler_search.py) finds a
turn that left jobs/ long ago without reading the archive. Only the Bridge opens it: ``Keeper`` keeps it up, ``older`` reads
it; task runners and commands never do.

Where (``place``): ``<COVEY_LOCK_ROOT>/turn-index-<state key>/`` when the lock directory is set (one writing host, usually a
tmpfs: lost with the container, built again); without one ``<state>/turn-index/`` when the state directory is on a local
disk; on a network disk nowhere (SQLite's locks and its WAL are not for one), which service/doctor.py says.

Each build is a generation of its own, ``v<SCHEMA>-g<N>.sqlite``, a name no file there has nor had (``next_generation``), so
no -wal or -shm left of an earlier file is taken up. A child process at low priority writes it (``python3 -B -m covey.core.turn_index build``: it reads
every record and checkpoint, a minute or so, and the Bridge's threads do not share its interpreter) and marks it built last;
only then does the pointer ``current-v<SCHEMA>`` name it, and every other generation goes. A build killed half way leaves a
file no pointer names, deleted when the next build starts. A release with another SCHEMA has its own pointer and builds its
own; its files go when this one's build is done, and whatever such a sweep did not get to (it failed, the Bridge stopped) goes
once the Keeper, under its lock, has opened a good generation.

Kept up by the Bridge's thread: jobs/.journal is only a list of the names to look at again, read from the cursor the index
keeps (the journal's inode, the offset read up to, a digest of what was before it); a name's file is read only when its
fingerprint (inode, mtime_ns, size), its folder or its checkpoint's fingerprint (``checkpoints/<name>``, or its .gz) changed,
and the cursor is committed with the rows it brought, in one transaction. A journal gone, replaced, shorter than the cursor or
with a RELIST line, and every RECONCILE_SECONDS anyway, the folders are compared with the index by fingerprint (``reconcile``),
which is also how a build fills a new generation: what task runners and maintenance wrote while the Bridge was away is found
either way, and so is a checkpoint written after its turn ended (the owner's answers the Bridge keeps there), which the journal
does not note.

A record or a checkpoint that is there but cannot be read now (the disk's passing error, a file changing while it is read: not
one moved or removed, which the journal notes) is not taken for one without words: its name goes into ``retry`` in the
transaction of the cursor, and every follow reads those names again first, up to RETRY_TRIES times; a row made without its
checkpoint keeps no checkpoint fingerprint, so a reconcile reads it again whatever the journal said. A name a stat cannot say
of (an error but "no such file") is not taken for gone either: its row stays as it was and the name goes into ``retry`` too.

A turn's words are indexed once its job has ended (its checkpoint changes no more); a running job, whose record is written
many times a minute, has a row with its fingerprint alone, and a row's words go into the index again only when they changed.
The words (``words``: what topics_search reads, each with where it is and whether the turn made it) are kept zlib-compressed
with a few fields of the record (RECORD); the full-text index has them folded to lower case (``fold``) and no copy of them
(content='', detail=none): a needle is looked for by its trigrams, which finds a superset, and the caller checks the kept
words. Kept so, the file is about two thirds of one holding the words plain, and a search reads no record again from the
state directory's disk. Standard library only."""
from __future__ import annotations

import dataclasses
import fcntl
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import covey.core.env as cenv
from covey.core import file_cache, file_lock, job_archive, procfs, state_adapter, state_router
from covey.core.checkpoint import load_checkpoint
from covey.core.process import service_key
from covey.core.state import Unreadable
from covey.core.statuses import ENDED
from covey.core.store import JOURNAL, RELIST
from covey.core.text import cut
from covey.state import client as state_client

# In each generation's name, its user_version and its pointer's name: a release with another one builds its own. 2: each row
# keeps its checkpoint's fingerprint and the names to read again are kept (``retry``); a generation of 1 may hold a row whose
# checkpoint a passing error kept out, so it is built again. 3: a checkpoint field that is a dict or holds one is kept as its
# values (``plain``); a generation of 2 kept Python's dict literal of it ("{'essence': …}"), braces, quotes and keys, which a
# search showed and matched, so it is built again and not read meanwhile.
SCHEMA = 4  # v4: index words() also captures workspace_name, artifact basenames and old-turn delivery fields.
DIR = "turn-index"  # <state>/turn-index/ on a local disk, turn-index-<state key>/ in COVEY_LOCK_ROOT, or host-local cache.
LOCK_ROOT, LOCAL, LOCAL_CACHE = "lock_root", "local", "local_cache"  # Where (``place``).
LOCK = ".lock"  # Held by the one Bridge that keeps the index (in COVEY_LOCK_ROOT when set, core/file_lock.py).
BUILD_LOG = "build.log"  # What the last build child said.
GENERATION = re.compile(r"v(\d+)-g(\d+)\.sqlite(?:-wal|-shm|-journal)?")
FOLLOW_SECONDS = 30.0  # How often the journal is read. topics_search reads jobs/ itself: only the archive waits on this.
TAIL_PAGES = 20  # Pages of the 状态服务's changes one follow reads at most (DB mode); more, and it reconciles instead.
RECONCILE_SECONDS = 6 * 3600.0  # A reconcile at least this often, for what the journal missed (core/store.py LIST_SECONDS).
BUILD_DELAY = 120.0  # After the Bridge starts, before a build: its own first reads of every record and checkpoint go first.
RETRY_SECONDS = 600.0  # After a build that failed, or an index that could not be read.
RETRY_TRIES = 20  # Follows that read a name that could not be read again (``retry``), before only a reconcile does.
BATCH = 200  # Rows one transaction writes: a search waits for none (WAL), and a kill loses at most these.
NICE = 10
READ_SECONDS, WRITE_SECONDS = 1.0, 5.0  # How long a search and the keeper wait for SQLite's lock.
GRAMS_MAX = 32  # Trigrams of one needle asked for at most: any of them finds a superset.
CHUNK = 500  # Row ids one statement asks for.
READERS = 8  # Records and checkpoints read at a time (core/store.py SCAN_THREADS).
LOG_CHARS = 300  # A log line of this module at most, "…" at its end when cut.
CHECKPOINTS = "checkpoints"  # The checkpoints' folder in the state directory (core/jobs.py checkpoint_file).
# Of a job record, what a turn found in the index carries (app/butler/butler_search.py reads it as it reads a record).
RECORD = ("key", "topic_id", "chat_id", "sender_id", "job_id", "status", "updated_at", "created_at", "workspace_name")
# The Bridge's own checkpoint fields, not the turn's: ``origin`` marks the questions a lead asked with project_ask
# (app/project/project_tools.py ASK_ORIGIN).
SKIPPED = frozenset({"bridge_preflight", "updated_at", "origin"})
OWNERS = frozenset({"saved_user_answers"})  # Checkpoint fields with the owner's words: the answers the Bridge keeps.
CHECKPOINT_NAMES = {"phase": "阶段", "completed": "做完的步骤", "artifacts": "产物", "external_tasks": "外部任务",
                    "next_step": "下一步", "question": "在问", "questions": "问题", "saved_user_answers": "用户的回答",
                    "topic_gist": "话题要点", "steps": "步骤", "criteria": "完成标准", "delivery": "交付", "acceptance": "验收",
                    "revisit": "到点回来看", "show_images": "给用户看的图", "memory_used": "用到的记忆",
                    "ask_butler": "转给管家", "ask_lead": "要负责人办的事", "collab_ask": "咨询", "send_as_owner": "代发",
                    "repo_purposes": "仓库用途"}
APART = " · "  # Between the values ``plain`` takes out of a dict or a list.
DDL = """
CREATE TABLE IF NOT EXISTS turns(rid INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, place TEXT NOT NULL, ino INT, mtime INT,
  size INT, chat TEXT NOT NULL, job INT NOT NULL, digest TEXT, data BLOB, checkpoint TEXT);
CREATE INDEX IF NOT EXISTS turns_chat ON turns(chat);
CREATE TABLE IF NOT EXISTS retry(name TEXT PRIMARY KEY, place TEXT NOT NULL, tries INT NOT NULL);
CREATE VIRTUAL TABLE IF NOT EXISTS words USING fts5(text, content='', detail=none, tokenize='trigram case_sensitive 1');
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT NOT NULL);
"""
ROOT = Path(__file__).resolve().parents[2]  # Where ``covey`` is imported from, for the build child.

_status: dict[str, str] = {}  # State directory -> why its index cannot answer now ('' once it can), as its Keeper says.
# State directories whose index cannot answer now but will without anyone doing anything: being built here, or by the Bridge that
# holds its lock. Not in it while ``_status`` says why it never will on this machine (no place, no trigram, its folder unusable).
_waiting: set[str] = set()


class Stopped(Exception):
    """A build or reconcile asked to stop (the Bridge stops, or the build child's Bridge is gone)."""


@dataclasses.dataclass(frozen=True)
class Older:
    """What the index found: ``turns``, each (its record's RECORD fields, its words), or why it could not look (``missing``);
    ``waiting`` when that is only for now (being built), not for good on this machine; ``truncated`` when a caller's scan budget
    cut a short-needle scan short so newer turns were checked without reading every archived row."""
    turns: tuple = ()
    missing: str = ""
    waiting: bool = False
    truncated: bool = False


@dataclasses.dataclass(frozen=True)
class Seen:
    """A record file as a listing or a stat found it: its folder (``place``: '' jobs/, else the archive's month), fingerprint and
    its checkpoint's (``checkpoint_mark``; None in a row made without its checkpoint, which no file's mark is)."""
    name: str
    place: str
    fingerprint: tuple
    checkpoint: str | None = ""

    def path(self, state) -> Path:
        jobs = Path(state) / "jobs"
        return jobs / self.name if not self.place else jobs / job_archive.ARCHIVE / self.place / self.name


@dataclasses.dataclass(frozen=True)
class Row:
    """What the index keeps of one record: ``digest`` and ``data`` None while its job runs (no words yet), ``text`` its folded
    words; ``whole`` False when its checkpoint could not be read now (its words are the record's alone, read again later)."""
    chat: str
    job: int
    digest: str | None
    data: bytes | None
    text: str
    whole: bool = True


def place(state_dir, environ=None) -> tuple[Path | None, str]:
    """(folder, where) of the index of ``state_dir``: LOCK_ROOT, LOCAL_CACHE, LOCAL, or (None, why not) when no local
    disk is available. ``environ``: the service's (doctor reads its manifest's); this process's by default."""
    from covey.core import local_paths
    from covey.state import fs

    root = cenv.get(file_lock.LOCK_ROOT_ENV, None, environ)
    if root:
        return Path(root) / f"{DIR}-{service_key(Path(state_dir))}", LOCK_ROOT
    kind = procfs.filesystem(state_dir)
    is_network = bool(kind and procfs.network(kind))
    if kind is None and sys.platform == "darwin":
        info = fs.inspect(state_dir)
        if info.tier == "network":
            is_network = True
            kind = info.fstype or "network"
    if is_network:
        try:
            return local_paths.state_cache_dir(state_dir, DIR, environ=environ, probe_write=False), LOCAL_CACHE
        except OSError as exc:
            return None, f"状态目录在网络盘（{kind}）上，本机缓存目录也不可用（{exc}）"
    return Path(state_dir) / DIR, LOCAL


def missing_fts() -> str:
    """Why this Python's SQLite cannot have the index ('' when it can): FTS5 with the trigram tokenizer, SQLite 3.34 or later."""
    try:
        conn = sqlite3.connect(":memory:")
        try:
            conn.execute("CREATE VIRTUAL TABLE t USING fts5(x, content='', detail=none, tokenize='trigram case_sensitive 1')")
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return f"这台机器 Python 的 SQLite（{sqlite3.sqlite_version}）没有全文索引的 trigram 分词（要 3.34 以上）：{exc}"
    return ""


def fold(text) -> str:
    """``text`` in lower case, with Σ's two lower forms made one: a needle folded is in a text folded whenever the needle is in
    the text, as it is or in lower case (str.lower gives Σ the final form by its place in the word)."""
    return text.lower().replace("ς", "σ")


def plain(value) -> str:
    """The words of a checkpoint's value (JSON): a string as it is, a number in digits, the values of a dict and the items of a
    list, at any depth, in their order with APART between. Not a dict's keys: they name a field ("essence", "id"), which a
    search would otherwise find in every turn that has one; nor True, False or null, which say nothing without their key; nor a
    string of white space in a dict or a list, which would only leave two APART side by side."""
    if isinstance(value, str):
        return value
    parts, stack = [], [value]
    # A stack, not a call a level: json.loads takes nesting ten times as deep as Python's recursion limit lets calls go, and
    # one checkpoint that deep must not stop a build or a search.
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            stack.extend(reversed(item.values()))
        elif isinstance(item, list):
            stack.extend(reversed(item))
        elif isinstance(item, str):
            if item.strip():
                parts.append(item)
        elif isinstance(item, (int, float)) and not isinstance(item, bool):  # True is an int.
            parts.append(str(item))
    return APART.join(parts)


def words(record, checkpoint) -> list[tuple[str, str, bool]]:
    """(where, text, made) of each field topics_search reads of a turn: its result, each field of its checkpoint but SKIPPED
    (``checkpoint``: the file's fields; a list's items one by one, each as ``plain`` has it), its status line, the owner's
    words, and engineering fields on the record (workspace/repo name, artifact file names, delivery summary fallback); made is
    True for what the turn wrote, False for the owner's words (user_text, and the checkpoint's OWNERS). Not prompt_text: that
    is what the Harness got, the owner's words with what the Bridge put around them."""
    found = [("结果", str(record.get("final_text") or ""), True)]
    cp_artifacts: set[str] = set()
    has_cp_delivery = False
    for key, value in checkpoint.items():
        if key in SKIPPED:
            continue
        if key == "delivery" and value:
            has_cp_delivery = True
        name = "检查点" + CHECKPOINT_NAMES.get(key, key)
        for item in value if isinstance(value, list) else [value]:
            text = plain(item)
            if key == "artifacts" and text:
                cp_artifacts.add(Path(text).name)
            found.append((name, text, key not in OWNERS))
    found.append(("状态", str(record.get("status_message") or ""), True))
    found.append(("用户的话", str(record.get("user_text") or ""), False))
    workspace = str(record.get("workspace_name") or "").strip()
    if workspace:
        if workspace.lower().startswith("file://"):
            workspace = workspace[7:]
            if workspace.lower().startswith("localhost/"):
                workspace = workspace[len("localhost"):]
        if workspace.startswith(("/", "~")) or "/" in workspace or "\\" in workspace or (
            len(workspace) == 2 and workspace[0].isalpha() and workspace[1] == ":"
        ):
            tail = workspace.rstrip("/\\")
            if not tail or tail == "~" or (len(tail) == 2 and tail[0].isalpha() and tail[1] == ":"):
                workspace = ""
            else:
                workspace = tail.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
        if workspace:
            found.append(("仓库", workspace, True))
    for field in ("result_file_path", "diff_artifact_path", "raw_reply_artifact_path"):
        raw_path = str(record.get(field) or "").strip()
        if not raw_path:
            continue
        base = Path(raw_path).name
        if base and base not in cp_artifacts:
            cp_artifacts.add(base)
            found.append(("产物", base, True))
    if not has_cp_delivery:
        delivery = record.get("delivery")
        if isinstance(delivery, dict) and delivery:
            delivery_text = plain(delivery)
            if delivery_text:
                found.append(("交付", delivery_text, True))
    return [(where, text, made) for where, text, made in found if text]


def row(record) -> Row:
    """What the index keeps of ``record``: its words (with its checkpoint, read now) once its job has ended. A lone surrogate
    (``\\ud83d`` in a JSON file, an emoji cut in half) cannot be written as UTF-8, to SQLite or anywhere: the words kept have
    "?" for it, so one such checkpoint does not stop a build or the journal's cursor. A checkpoint that cannot be read now
    leaves its words out of a row that is not ``whole``."""
    chat, job = str(record.get("chat_id") or "").encode("utf-8", "replace").decode("utf-8"), job_archive.job_number(record)
    if record.get("status") not in ENDED:
        return Row(chat, job, None, None, "")
    path = record.get("checkpoint_path")
    try:
        checkpoint, whole = (load_checkpoint(Path(path)) if isinstance(path, str) and path else {}), True
    except Unreadable:
        checkpoint, whole = {}, False
    found = [(where, text.encode("utf-8", "replace").decode("utf-8"), made) for where, text, made in words(record, checkpoint)]
    text = "\n".join(fold(text) for _, text, _ in found)
    data = json.dumps({"record": {key: record[key] for key in RECORD if key in record}, "words": found}, ensure_ascii=False,
                      separators=(",", ":")).encode("utf-8", "replace")
    return Row(chat, job, hashlib.sha1(text.encode()).hexdigest(), zlib.compress(data, 6), text, whole)


def _stamp(path) -> tuple | None:
    """(inode, mtime_ns, size) of the file at ``path``, None when a stat says there is none; Unreadable when it fails otherwise
    (a network disk's passing error: the file may well be there, and taking it for gone would drop its row)."""
    try:
        st = file_cache.retry_transient(lambda: os.stat(path, follow_symlinks=False))
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as exc:
        raise Unreadable(f"{Path(path).name}: stat {type(exc).__name__}") from exc
    return st.st_ino, st.st_mtime_ns, st.st_size


def _record_name(name) -> bool:
    """A job record's file name: one that is not valid UTF-8 (a surrogate escape, not printable) cannot be a row's name."""
    return name.endswith(".json") and not name.startswith(".") and name.isprintable()


def _stats(folder, names) -> dict:
    """file name -> its fingerprint (inode, mtime_ns, size), of the files in ``folder`` whose names pass ``names``; {} without
    the folder."""
    found = {}
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                if not names(entry.name):
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                except FileNotFoundError:  # Moved or removed since the listing.
                    continue
                found[entry.name] = (st.st_ino, st.st_mtime_ns, st.st_size)
    except FileNotFoundError:
        return {}
    return found


def _checkpoint_mark(stats, name) -> str:
    """The fingerprint, as a row keeps it ("inode:mtime_ns:size"), of the checkpoint of the record ``name`` (core/jobs.py
    checkpoint_file: checkpoints/<name>, or its .gz once maintenance compressed it) in ``stats`` (checkpoints/' ``_stats``);
    '' without one."""
    stamp = next((stats[each] for each in (name, name + ".gz") if each in stats), None)
    return "" if stamp is None else ":".join(map(str, stamp))


def _db_fingerprint(row) -> tuple:
    """A row's fingerprint in DB mode, standing for a file's (inode, mtime_ns, size): 0 (so a switch of mode reads every record
    again), its revision and its updated_at in microseconds."""
    return 0, int(row.get("revision") or 0), round(float(row.get("updated_at") or 0.0) * 1_000_000)


def _db_unread(state, exc) -> Unreadable:
    return Unreadable(f"state service did not answer: {type(exc).__name__}: {exc}")


def _db_listed(state) -> dict:
    """DB mode's listing: every turns row (jobs/ and each archived month), with its checkpoint row's mark."""
    try:
        # Paged by key: a turn ended or dropped while they are listed must not take another out of the listing (a turn
        # missing from it is taken for one gone, and its rows leave the index).
        marks = {row["job_key"]: ":".join(map(str, _db_fingerprint(row)))
                 for row in state_adapter.list_by_key(state, "checkpoints", "job_key", columns="summary")}
        rows = state_adapter.list_by_key(state, "turns", "job_key", columns="summary")
    except state_adapter.UNAVAILABLE as exc:
        raise _db_unread(state, exc) from exc
    found = {}
    for row in rows:
        name = f"{row['job_key']}.json"
        if _record_name(name):
            found[name] = Seen(name, str(row.get("archived_month") or ""), _db_fingerprint(row), marks.get(row["job_key"], ""))
    return found


def _listed(folder, place_, checkpoints) -> list[Seen]:
    """The records in ``folder`` (``place_``), each with its checkpoint's mark from ``checkpoints`` (``_stats``)."""
    return [Seen(name, place_, stamp, _checkpoint_mark(checkpoints, name))
            for name, stamp in _stats(folder, _record_name).items()]


def _made(path) -> Row | None:
    """The row of the record at ``path``; None when it is gone (moved or removed since it was found: the journal notes that) or
    holds no object. Unreadable when it is there but cannot be read now."""
    try:
        handled, value = state_router.read_routed_json(path)  # A row of the 状态服务 in DB mode, by its month.
        if not handled:
            value = json.loads(file_cache.retry_transient(path.read_bytes))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, state_client.Refused) as exc:  # The service not answering (Unreachable is an OSError).
        raise Unreadable(f"{path.name}: {type(exc).__name__}") from exc
    return row(value) if isinstance(value, dict) else None


def _journal(state) -> Path:
    return Path(state) / "jobs" / JOURNAL


def _first(handle) -> bytes:
    """The journal's first bytes, whose digest is in the cursor: the same journal still, under a reused inode."""
    handle.seek(0)
    return handle.read(256)


def _digest(first, length) -> str:
    return hashlib.sha1(first[:min(length, 256)]).hexdigest()


def position(state) -> list:
    """The cursor at the journal's end now, taken before a listing: what is noted after it is read next. [0, 0, ""] without one.
    In DB mode ["db", generation, seq]: the 状态服务's change stream at its last change."""
    if state_adapter.is_db_mode(state):
        try:
            info = state_adapter.call(state, "status")
        except state_adapter.UNAVAILABLE as exc:
            raise _db_unread(state, exc) from exc
        return ["db", str(info["generation"]), int(info["last_change_seq"] or 0)]
    try:
        with open(_journal(state), "rb") as handle:
            stat = os.fstat(handle.fileno())
            return [stat.st_ino, stat.st_size, _digest(_first(handle), stat.st_size)]
    except OSError:
        return [0, 0, ""]


def _tail(state, cursor) -> tuple[set, list] | None:
    """(names noted since ``cursor``, the cursor after them); None when the journal cannot say: another file, cut, or a RELIST
    (in DB mode the change stream: another generation, trimmed past the cursor, or a cursor of the other mode)."""
    if state_adapter.is_db_mode(state) != (cursor[0] == "db"):
        return None
    if cursor[0] == "db":
        return _db_tail(state, cursor)
    inode, offset, head = cursor
    try:
        with open(_journal(state), "rb") as handle:
            stat = os.fstat(handle.fileno())
            if not inode:  # There was none when the cursor was taken: all of this one came after.
                offset = 0
            elif stat.st_ino != inode or stat.st_size < offset:
                return None
            first = _first(handle)
            if offset and _digest(first, offset) != head:
                return None
            handle.seek(offset)
            data = handle.read(max(stat.st_size - offset, 0))
    except FileNotFoundError:
        return (set(), cursor) if not inode else None
    except OSError:
        return None
    end = data.rfind(b"\n") + 1  # A line still being appended is read next time, whole.
    lines = data[:end].decode("utf-8", "replace").splitlines()
    if RELIST in lines:
        return None
    moved = offset + end
    return {name for name in lines if _record_name(name) and "/" not in name}, [stat.st_ino, moved, _digest(first, moved)]


def _db_tail(state, cursor) -> tuple[set, list] | None:
    """``_tail`` in DB mode: the records whose turns or checkpoints row changed after ``cursor``; None when the stream cannot
    say (another generation, trimmed) or more than TAIL_PAGES pages changed."""
    _, generation, seq = cursor
    noted = set()
    for _ in range(TAIL_PAGES):
        try:
            page = state_adapter.call(state, "changes.since", {"generation": generation, "after_seq": int(seq)})
        except state_client.Refused as exc:
            if exc.code in ("generation_changed", "cursor_expired"):
                return None
            raise _db_unread(state, exc) from exc
        except state_client.Unreachable as exc:
            raise _db_unread(state, exc) from exc
        for change in page["rows"]:
            if change["entity_type"] in ("turns", "checkpoints") and _record_name(f"{change['entity_id']}.json"):
                noted.add(f"{change['entity_id']}.json")
            seq = int(change["seq"])
        if not page["more"]:
            return noted, ["db", generation, seq]
    return None


def _db_locate(state, name) -> Seen | None:
    """``_locate`` in DB mode: the record's turns row (its month) and its checkpoint row's mark; None without the row."""
    key = name.removesuffix(".json")
    try:
        turn = state_adapter.call(state, "table.get", {"table": "turns", "key": {"job_key": key}, "columns": "summary"})
        mark = state_adapter.call(state, "table.get", {"table": "checkpoints", "key": {"job_key": key}, "columns": "summary"})
    except state_adapter.UNAVAILABLE as exc:
        raise _db_unread(state, exc) from exc
    if not turn.get("found"):
        return None
    return Seen(name, str(turn["row"].get("archived_month") or ""), _db_fingerprint(turn["row"]),
                ":".join(map(str, _db_fingerprint(mark["row"]))) if mark.get("found") else "")


def _locate(state, name, hint) -> Seen | None:
    """Where the record ``name`` is now: jobs/, the month the index had it in (``hint``), else wherever the archive has it; with
    its checkpoint's mark. None only when every stat said it is not there; Unreadable when one could not say."""
    if state_adapter.is_db_mode(state):
        return _db_locate(state, name)
    stats = {each: _stamp(Path(state) / CHECKPOINTS / each) for each in (name, name + ".gz")}
    mark = _checkpoint_mark({each: stamp for each, stamp in stats.items() if stamp is not None}, name)
    for month in dict.fromkeys(("", hint)):
        seen = Seen(name, month, ())
        stamp = _stamp(seen.path(state))
        if stamp is not None:
            return Seen(name, month, stamp, mark)
    try:
        found = job_archive.locate(state, name, strict=True)
    except OSError as exc:  # A stat or a listing of a month that failed, but for no such file.
        raise Unreadable(f"{name}: archive {type(exc).__name__}") from exc
    stamp = _stamp(found) if found is not None else None
    return Seen(name, found.parent.name, stamp, mark) if stamp is not None else None


class Index:
    """One generation, open for writing: by a build child (``build``) or by the Bridge's Keeper, never by both."""

    def __init__(self, path, timeout=WRITE_SECONDS):
        self.path = Path(path)
        self.conn = sqlite3.connect(str(path), timeout=timeout)
        try:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=NORMAL")
        except sqlite3.Error:
            self.conn.close()  # A file that is no database: closed now, not when the collector gets to it.
            raise

    def close(self):
        self.conn.close()

    def meta(self, key, default=None):
        found = self.conn.execute("SELECT v FROM meta WHERE k=?", (key,)).fetchone()
        return json.loads(found[0]) if found else default

    def _set(self, key, value):
        self.conn.execute("INSERT OR REPLACE INTO meta(k, v) VALUES(?, ?)", (key, json.dumps(value)))

    def valid(self) -> str:
        """Why this generation cannot be used ('' when it can): not built to the end, another SCHEMA, or a boot since (a file
        on a disk that a crash may have left half written)."""
        if self.conn.execute("PRAGMA user_version").fetchone()[0] != SCHEMA:
            return "another schema"
        built, boot = self.meta("built"), self.meta("boot")
        if not built:
            return "not built"
        return "" if boot == _boot() else "built before this boot"

    def counts(self) -> tuple[int, int]:
        """(rows, rows with words)."""
        return self.conn.execute("SELECT count(*), count(digest) FROM turns").fetchone()

    def retries(self) -> dict:
        """name -> its folder, of the names to read again (``retry``)."""
        return dict(self.conn.execute("SELECT name, place FROM retry").fetchall())

    def _known(self, names=None) -> dict:
        """name -> Seen of the rows (of ``names``; all of them by default)."""
        sql = "SELECT name, place, ino, mtime, size, checkpoint FROM turns"
        if names is None:
            rows = self.conn.execute(sql).fetchall()
        else:
            rows, names = [], sorted(names)
            for start in range(0, len(names), CHUNK):
                part = names[start:start + CHUNK]
                rows += self.conn.execute(f"{sql} WHERE name IN ({','.join('?' * len(part))})", part).fetchall()
        return {name: Seen(name, place_, (ino, mtime, size), checkpoint)
                for name, place_, ino, mtime, size, checkpoint in rows}

    def _drop(self, name):
        found = self.conn.execute("SELECT rid, digest, data FROM turns WHERE name=?", (name,)).fetchone()
        if found is None:
            return
        rid, digest, data = found
        if digest is not None:
            self.conn.execute("INSERT INTO words(words, rowid, text) VALUES('delete', ?, ?)", (rid, _text(data)))
        self.conn.execute("DELETE FROM turns WHERE rid=?", (rid,))

    def _put(self, seen: Seen, made: Row | None):
        """``seen`` as it is now: ``made`` its row read again, None when only its folder changed (a move keeps the file). A row
        that is not ``whole`` keeps no checkpoint mark."""
        if made is None:
            self.conn.execute("UPDATE turns SET place=? WHERE name=?", (seen.place, seen.name))
            return
        ino, mtime, size = seen.fingerprint
        checkpoint = seen.checkpoint if made.whole else None
        found = self.conn.execute("SELECT rid, digest, data FROM turns WHERE name=?", (seen.name,)).fetchone()
        if found is None:
            rid = self.conn.execute("INSERT INTO turns(name, place, ino, mtime, size, chat, job, digest, data, checkpoint) "
                                    "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                    (seen.name, seen.place, ino, mtime, size, made.chat, made.job, made.digest, made.data,
                                     checkpoint)).lastrowid
            old = None
        else:
            rid, old, old_data = found
            self.conn.execute("UPDATE turns SET place=?, ino=?, mtime=?, size=?, chat=?, job=?, digest=?, data=?, checkpoint=? "
                              "WHERE rid=?", (seen.place, ino, mtime, size, made.chat, made.job, made.digest, made.data,
                                              checkpoint, rid))
            if old is not None and old != made.digest:
                self.conn.execute("INSERT INTO words(words, rowid, text) VALUES('delete', ?, ?)", (rid, _text(old_data)))
        if made.digest is not None and old != made.digest:
            self.conn.execute("INSERT INTO words(rowid, text) VALUES(?, ?)", (rid, made.text))

    def apply(self, state, seen: list, gone, known, cursor=None, stop=None, retry=None, unsure=None) -> int:
        """Bring the rows of ``seen`` (as found now) and ``gone`` (no file any more) up to date, BATCH a transaction, ``cursor``
        and the time of a reconcile (``cursor`` given with ``known`` whole) committed with the last. ``known``: the rows as the
        index has them. A record is read only when its fingerprint or its checkpoint's changed. One that could not be read
        whole now goes into ``retry`` with its batch (``retry``: the names there before, name -> folder; one read whole, found
        as the index has it or gone leaves; RETRY_TRIES tries and it waits for a reconcile), and so does each of ``unsure``
        (name -> folder: not found where it was, a stat failing), its row kept as it was. How many rows changed."""
        retry, unsure = retry or {}, unsure or {}
        work = [item for item in seen if known.get(item.name) != item] + [name for name in sorted(gone) if name in known]
        settled = set(retry) - {item if isinstance(item, str) else item.name for item in work} - set(unsure)

        def outcome(item):  # In a reader thread: what it could not read is noted, not raised (pool.map would stop at it).
            try:
                return _made(item.path(state))
            except Unreadable as exc:
                return exc
        changed = 0
        for start in range(0, max(len(work), 1), BATCH):
            if stop is not None and stop():
                raise Stopped()
            moved, read = [], []
            for item in work[start:start + BATCH]:
                # A name gone, or a file moved into the archive or back (the same fingerprints), is not read.
                if isinstance(item, str) or (item.name in known and (known[item.name].fingerprint, known[item.name].checkpoint)
                                             == (item.fingerprint, item.checkpoint)):
                    moved.append((item, None))
                else:
                    read.append(item)
            with ThreadPoolExecutor(READERS) as pool:  # The network disk answers several reads at once.
                rows = list(pool.map(outcome, read))
            # One moved or removed since it was found has no row here: it is looked at when that is noted.
            made = moved + [(item, one) for item, one in zip(read, rows) if isinstance(one, Row)]
            again = [item for item, one in zip(read, rows)
                     if isinstance(one, Unreadable) or (isinstance(one, Row) and not one.whole)]
            # Read whole, moved, gone, or no record now (another kind of file, gone while read): nothing to read again.
            done = [item if isinstance(item, str) else item.name for item, one in made if one is None or one.whole]
            done += [item.name for item, one in zip(read, rows) if one is None]
            last = start + BATCH >= len(work)
            with self.conn:
                for item, one in made:
                    if isinstance(item, str):
                        self._drop(item)
                    else:
                        self._put(item, one)
                self.conn.executemany("DELETE FROM retry WHERE name=?", [(name,) for name in (*done, *settled)])
                failed = [(item.name, item.place) for item in again] + list(unsure.items())
                settled, unsure = set(), {}
                self.conn.executemany("INSERT INTO retry(name, place, tries) VALUES(?, ?, 1) ON CONFLICT(name) DO UPDATE SET "
                                      "place=excluded.place, tries=tries + 1", failed)
                self.conn.execute("DELETE FROM retry WHERE tries>=?", (RETRY_TRIES,))
                if last and cursor is not None:
                    self._set("cursor", cursor)
            changed += len(made)
        return changed

    def reconcile(self, state, stop=None) -> int:
        """Compare jobs/ and the archive's months with the index by fingerprint (theirs and their checkpoints') and bring the
        index to them, the cursor at the journal's end before the listing: what is written meanwhile comes by the journal. How
        many rows changed."""
        cursor = position(state)
        if state_adapter.is_db_mode(state):  # The turns table, not what a disk may still hold from before the import.
            found = _db_listed(state)
        else:
            found = self._disk_listed(state)
        known, retry = self._known(), self.retries()
        changed = self.apply(state, list(found.values()), (set(known) | set(retry)) - set(found), known, cursor, stop, retry)
        with self.conn:
            self._set("reconciled_at", time.time())
        return changed

    @staticmethod
    def _disk_listed(state) -> dict:
        """name -> Seen of every record file in jobs/ and the archive's months, with its checkpoint's mark."""
        jobs = Path(state) / "jobs"
        checkpoints = _stats(Path(state) / CHECKPOINTS, lambda name: name.endswith((".json", ".json.gz")))
        found = {}
        months = sorted(entry for entry in os.listdir(jobs / job_archive.ARCHIVE)
                        if job_archive.MONTH.fullmatch(entry)) if (jobs / job_archive.ARCHIVE).is_dir() else []
        for month in months:
            for seen in _listed(jobs / job_archive.ARCHIVE / month, month, checkpoints):
                found[seen.name] = seen
        for seen in _listed(jobs, "", checkpoints):  # One in both (moved back a moment ago, or a move cut short) is jobs/'s.
            found[seen.name] = seen
        return found

    def follow(self, state, stop=None) -> int | None:
        """The names to read again (``retry``) first, then those the journal noted since the cursor, each looked at again; None
        when the journal cannot say (``reconcile`` then). How many rows changed."""
        cursor = self.meta("cursor")
        tail = _tail(state, cursor) if isinstance(cursor, list) and len(cursor) == 3 else None
        if tail is None:
            return None
        noted, after = tail
        retry = self.retries()
        if not noted and not retry:
            if after != cursor:
                with self.conn:
                    self._set("cursor", after)
            return 0
        names = [*sorted(retry), *sorted(noted - set(retry))]
        known = self._known(names)
        seen, gone, unsure = [], set(), {}
        for name in names:
            if stop is not None and stop():
                raise Stopped()
            hint = known[name].place if name in known else retry.get(name, "")
            try:
                where = _locate(state, name, hint)
            except Unreadable:  # Not gone: its row stays, the name is looked at again.
                unsure[name] = hint
                continue
            if where is None:
                gone.add(name)
            else:
                seen.append(where)
        return self.apply(state, seen, gone, known, after, stop, retry, unsure)


def _open(path) -> tuple[Index | None, str]:
    """(the generation at ``path`` open for writing, ''), or (None, why it cannot be used: a file SQLite refuses or whose meta
    is not JSON too); one that cannot is closed now, whatever its check raised, so no handle of it is left open while the next
    build sweeps it away."""
    try:
        index = Index(path)
    except sqlite3.Error as exc:
        return None, f"unreadable: {exc}"
    why = "unreadable"
    try:
        why = index.valid()
    except (sqlite3.Error, ValueError) as exc:
        why = f"unreadable: {type(exc).__name__}: {exc}"
    finally:
        if why:
            index.close()
    return (None, why) if why else (index, "")


def _text(data) -> str:
    return "\n".join(fold(text) for _, text, _ in json.loads(zlib.decompress(data))["words"])


def _boot() -> str:
    try:
        return procfs.boot_id()
    except OSError:
        return ""


def build(state, target, stop=None) -> tuple[int, int]:
    """Fill the new generation ``target`` from the records (``reconcile`` from nothing) and mark it built. (rows, with words)."""
    target = Path(target)
    if target.exists():
        raise FileExistsError(str(target))
    index = Index(target)
    try:
        index.conn.executescript(DDL)
        index.conn.execute(f"PRAGMA user_version={SCHEMA}")
        index.reconcile(state, stop)
        with index.conn:
            index._set("boot", _boot())
            index._set("built", time.time())
        index.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return index.counts()
    finally:
        index.close()


def _pointer(folder) -> Path:
    return Path(folder) / f"current-v{SCHEMA}"


def current(folder) -> Path | None:
    """The generation the pointer names, None without one (or with one gone)."""
    try:
        name = json.loads(_pointer(folder).read_text(encoding="utf-8"))["file"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    path = Path(folder) / str(name)
    return path if GENERATION.fullmatch(path.name) and path.is_file() else None


def summary(folder) -> dict:
    """What the pointer in ``folder`` says (its generation, how many turns, when built) and the size of that generation with its
    WAL, for service/doctor.py; {} without one. Files only: the index is not opened."""
    path = current(folder)
    if path is None:
        return {}
    try:
        said = json.loads(_pointer(folder).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(said, dict):
        return {}
    size = sum(part.stat().st_size for part in (path, path.with_name(path.name + "-wal")) if part.exists())
    return {**said, "bytes": size}


def _point(folder, path, counts):
    pointer = _pointer(folder)
    temp = pointer.with_name(pointer.name + ".tmp")
    temp.write_text(json.dumps({"file": Path(path).name, "turns": counts[0], "indexed": counts[1], "built": time.time()}),
                    encoding="utf-8")
    os.replace(temp, pointer)


def _sweep(folder, keep, others=False):
    """Delete the files of this SCHEMA's generations but ``keep`` (None: all of them): what builds cut short left. ``others``:
    those of other schemas too, and their pointers (a release that rolls back builds its own again)."""
    mine = f"v{SCHEMA}-"
    for entry in os.listdir(folder):
        match = GENERATION.fullmatch(entry)
        if match is not None:
            stale = (others or entry.startswith(mine)) and not (keep is not None and entry.startswith(Path(keep).name))
        else:
            stale = others and entry.startswith("current-v") and entry != _pointer(folder).name
        if stale:
            Path(folder, entry).unlink(missing_ok=True)


def next_generation(folder) -> Path:
    """The name of a new generation in ``folder``: no file there has it, nor had it unless the clock went back (its number is
    the time in microseconds, past every one there). Taken before what a build cut short is deleted: a build child orphaned
    half way deletes its own -wal by name when it stops, which must never be a newer generation's."""
    taken = [int(match.group(2)) for entry in os.listdir(folder) if (match := GENERATION.fullmatch(entry))]
    return Path(folder) / f"v{SCHEMA}-g{max(time.time_ns() // 1000, max(taken, default=0) + 1)}.sqlite"


def older(state_dir, needles, chats, skip=frozenset(), max_rows=0, max_ms=0) -> Older:
    """The turns of ``chats`` the index has whose words may hold one of ``needles`` (as Clue.find looks for them: a superset,
    which the caller checks), but those whose record file name is in ``skip`` (the caller read them in jobs/). A needle shorter
    than a trigram is looked for in the kept words of every turn of ``chats`` instead. The kept words are read CHUNK rows at a
    time, and only of the turns not skipped. When ``max_rows`` or ``max_ms`` is positive, rows are checked newest first (``rid``
    descending) and scanning stops with ``truncated=True`` once the budget is reached."""
    folder, where = place(state_dir)
    if folder is None:
        return Older(missing=where)
    path = current(folder)
    if path is None:
        return Older(missing=status(state_dir) or "本机的老对话全文索引还没建好", waiting=str(Path(state_dir)) in _waiting)
    needles = sorted({fold(needle) for needle in needles if needle})
    long, short = [needle for needle in needles if len(needle) >= 3], tuple(needle for needle in needles if len(needle) < 3)
    turns = []
    truncated = False
    budgeted = max_rows > 0 or max_ms > 0
    deadline = (time.monotonic() + max_ms / 1000.0) if max_ms > 0 else 0.0
    checked = 0
    try:
        conn = sqlite3.connect(str(path), timeout=READ_SECONDS)
        try:
            conn.execute("PRAGMA query_only=ON")
            wanted = _wanted(conn, long, short, sorted(chats), skip)
            if budgeted:
                rids = [rid for rid, _ in sorted(wanted.items(), key=lambda kv: (kv[1][0], kv[0]), reverse=True)]
            else:
                rids = sorted(wanted)
            for start in range(0, len(rids), CHUNK):
                if (max_rows > 0 and checked >= max_rows) or (deadline and time.monotonic() >= deadline):
                    truncated = True
                    break
                part = rids[start:start + CHUNK]
                order = " ORDER BY job DESC, rid DESC" if budgeted else ""
                # Each statement read to its end: no read transaction is held while the words are unpacked.
                for rid, data in conn.execute(
                    f"SELECT rid, data FROM turns WHERE rid IN ({','.join('?' * len(part))}){order}",
                    part,
                ).fetchall():
                    checked += 1
                    kept = json.loads(zlib.decompress(data))
                    found = [tuple(item) for item in kept["words"]]
                    short_needles = wanted[rid][1]
                    if short_needles and not any(needle in fold(text) for needle in short_needles for _, text, _ in found):
                        pass
                    else:
                        turns.append((kept["record"], found))
                    if (max_rows > 0 and checked >= max_rows) or (deadline and time.monotonic() >= deadline):
                        if checked < len(rids):
                            truncated = True
                        break
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return Older(missing=f"本机的老对话全文索引这次没读成（{exc}）")
    except UnicodeEncodeError:  # A needle with a lone surrogate cannot go to SQLite; callers that check their words never send one.
        return Older(missing="要搜的词里有不完整的字，老对话全文索引这次没搜")
    return Older(tuple(turns), truncated=truncated)


def _wanted(conn, long, short, chats, skip) -> dict:
    """rid -> (job_number, short_needles) (() when its trigrams hold a long one, which the caller checks) of the
    turns of ``chats`` with words, but those whose file name is in ``skip``. Row ids, names and job numbers only: no words are
    read here; every turn of ``chats`` only when there is a short needle, else those the trigrams found."""
    marks = ",".join("?" * len(chats))
    hits = []
    if long:
        parts = []
        for needle in long:
            grams = sorted({needle[at:at + 3] for at in range(len(needle) - 2)})
            grams = grams[::len(grams) // GRAMS_MAX + 1]  # Fewer of them find a superset too.
            parts.append("(" + " AND ".join('"' + gram.replace('"', '""') + '"' for gram in grams) + ")")
        hits = [rid for (rid,) in conn.execute("SELECT rowid FROM words WHERE words MATCH ?", (" OR ".join(parts),))]
    if short:
        rows = conn.execute(f"SELECT rid, name, job FROM turns WHERE digest IS NOT NULL AND chat IN ({marks})", chats).fetchall()
    else:
        rows = []
        for start in range(0, len(hits), CHUNK):
            part = hits[start:start + CHUNK]
            rows += conn.execute(f"SELECT rid, name, job FROM turns WHERE rid IN ({','.join('?' * len(part))}) AND chat IN ({marks}) "
                                 "AND digest IS NOT NULL", [*part, *chats]).fetchall()
    hits = set(hits)
    return {rid: (job or 0, () if rid in hits else short) for rid, name, job in rows if name not in skip}


def status(state_dir) -> str:
    """Why the index of ``state_dir`` cannot answer now, as its Keeper last said; '' when it can or no Keeper said."""
    return _status.get(str(Path(state_dir)), "")


class Keeper:
    """The Bridge's thread over the index of ``state_dir``: builds a generation when there is none (a child process), then
    reads the journal every FOLLOW_SECONDS and reconciles when it must. ``log``: a line for the Bridge's log."""

    def __init__(self, state_dir, log):
        self.state = Path(state_dir)
        self.log = log

    def say(self, words, waiting=False):
        """Why the index cannot answer now ('' once it can); ``waiting`` when it will once built (``Older.waiting``)."""
        _status[str(self.state)] = words
        if waiting:
            _waiting.add(str(self.state))
        else:
            _waiting.discard(str(self.state))

    def run(self, shutdown):
        """Until ``shutdown``: one Bridge (``LOCK``) keeps the index; any other waits, as does one without a place for it."""
        folder, where = place(self.state)
        why = missing_fts() if folder is not None else where
        if why:
            self.say(why)
            self.log(f"turn index none: {why}")
            shutdown.wait()
            return
        try:
            self._make(folder, where)
            fd = file_lock.open_lock(folder / LOCK)
        except (OSError, ValueError) as exc:
            self.say(f"本机的老对话全文索引的目录用不了（{exc}）")
            self.log(cut(f"turn index none: {type(exc).__name__}: {exc}", LOG_CHARS))
            shutdown.wait()
            return
        try:
            while not shutdown.is_set():
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    self.say("本机的老对话全文索引正由另一个 Bridge 进程维护", waiting=True)
                    if shutdown.wait(RETRY_SECONDS):
                        return
            self.keep(folder, shutdown, where=where)
        finally:
            os.close(fd)

    @staticmethod
    def _make(folder, where):
        if where == LOCAL_CACHE:
            from covey.core import local_paths
            local_paths.prepare_local_dir(folder, probe_write=False)
            return
        if where != LOCK_ROOT:
            from covey.core.state import ensure_private_dir
            ensure_private_dir(Path(folder))
            return
        root = file_lock.open_root()  # Checked as every lock file in it is (owner-private, no writable ancestor).
        try:
            os.mkdir(folder.name, 0o700, dir_fd=root)
        except FileExistsError:
            pass
        finally:
            os.close(root)

    def keep(self, folder, shutdown, where=LOCAL):
        started = time.monotonic()
        stop = shutdown.is_set
        while not shutdown.is_set():
            if not Path(folder).is_dir():
                try:
                    self._make(folder, where)
                except (OSError, ValueError) as exc:
                    self.log(cut(f"turn index recreate failed: {type(exc).__name__}: {exc}", LOG_CHARS))
                    if shutdown.wait(RETRY_SECONDS):
                        return
                    continue
            path = current(folder)
            index, why = _open(path) if path is not None else (None, "none")
            if why:
                if path is not None:
                    self.log(f"turn index {path.name} not used: {why}")
                    _pointer(folder).unlink(missing_ok=True)
                self.say("本机的老对话全文索引还在建，建好前只搜近期的轮次", waiting=True)
                if shutdown.wait(max(0.0, BUILD_DELAY - (time.monotonic() - started))):
                    return
                if self.build(folder, shutdown, where=where) is None and shutdown.wait(RETRY_SECONDS):
                    return
                continue
            self.say("")
            try:
                # Under LOCK with a generation that is good: what a build cut short or an older release left goes, in case
                # the sweep after the build that made this one did not get to it (it failed, or the Bridge stopped).
                _sweep(folder, path, others=True)
            except OSError as exc:
                self.log(cut(f"turn index sweep failed: {type(exc).__name__}: {exc}", LOG_CHARS))
            try:
                self.follow(index, path, folder, shutdown, stop)
            except Stopped:
                return
            except sqlite3.Error as exc:
                self.log(cut(f"turn index {path.name} failed: {type(exc).__name__}: {exc}; built again", LOG_CHARS))
                _pointer(folder).unlink(missing_ok=True)
            finally:
                index.close()

    def follow(self, index, path, folder, shutdown, stop):
        """Read the journal every FOLLOW_SECONDS, reconcile when it cannot say or once due, while the pointer names ``path``. A
        line for each round that changed rows, reconciled, or left another number of names to read again."""
        said = 0
        while current(folder) == path:
            started = time.monotonic()
            due = time.time() - float(index.meta("reconciled_at", 0)) > RECONCILE_SECONDS
            try:
                changed = None if due else index.follow(self.state, stop)
                kind = "follow"
                if changed is None:
                    kind, changed = "reconcile", index.reconcile(self.state, stop)
            except (OSError, state_client.Refused) as exc:  # The disk, or the 状态服务: the next round tries again.
                self.log(cut(f"turn index read failed: {type(exc).__name__}: {exc}", LOG_CHARS))
                kind, changed = "failed", 0
            retry = len(index.retries())
            if changed or kind == "reconcile" or retry != said:
                rows, indexed = index.counts()
                self.log(f"turn index {kind} changed={changed} rows={rows} indexed={indexed} retry={retry} "
                         f"ms={int((time.monotonic() - started) * 1000)}")
            said = retry
            if shutdown.wait(FOLLOW_SECONDS):
                raise Stopped()

    def build(self, folder, shutdown, where=LOCAL) -> Path | None:
        """A new generation, written by a child process at low priority and then named by the pointer; None when it failed."""
        started = time.monotonic()
        if not Path(folder).is_dir():
            try:
                self._make(folder, where)
            except (OSError, ValueError) as exc:
                self.log(cut(f"turn index folder rebuild failed: {type(exc).__name__}: {exc}", LOG_CHARS))
                return None
        target = next_generation(folder)
        _sweep(folder, current(folder))
        env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(ROOT), *[item for item in os.environ.get("PYTHONPATH", "")
                                                                            .split(os.pathsep) if item]])}
        with open(folder / BUILD_LOG, "wb") as out:
            child = subprocess.Popen([sys.executable, "-B", "-m", "covey.core.turn_index", "build", str(self.state),
                                      str(target), str(os.getpid())], stdin=subprocess.DEVNULL, stdout=out,
                                     stderr=subprocess.STDOUT, cwd=str(folder), env=env)
        self.log(f"turn index build {target.name} pid={child.pid}")
        while child.poll() is None:
            if shutdown.wait(1.0):
                child.terminate()
                try:
                    child.wait(5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
                return None
        if child.returncode != 0:
            self.log(cut(f"turn index build {target.name} failed: exit {child.returncode}: {_last_line(folder / BUILD_LOG)}",
                         LOG_CHARS))
            return None
        index, why = _open(target)
        if index is not None:
            counts = index.counts()
            index.close()
        if why:
            self.log(f"turn index build {target.name} not used: {why}")
            return None
        _point(folder, target, counts)
        _sweep(folder, target, others=True)
        self.log(f"turn index built {target.name} rows={counts[0]} indexed={counts[1]} "
                 f"ms={int((time.monotonic() - started) * 1000)}")
        return target


def _last_line(path) -> str:
    try:
        lines = Path(path).read_text(encoding="utf-8", errors="replace").strip().splitlines()
    except OSError:
        return ""
    return lines[-1] if lines else ""


def main(argv=None) -> int:
    """``build <state> <target> <parent pid>``: the build child (Keeper.build). It stops once its Bridge is gone."""
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 4 or args[0] != "build" or not args[3].isdigit():
        print("usage: python3 -B -m covey.core.turn_index build <state> <target> <parent pid>", file=sys.stderr)
        return 2
    _, state, target, parent = args
    try:
        os.nice(NICE)
    except OSError:
        pass  # Already as low, or not allowed: the build goes on as it is.
    started = time.monotonic()
    try:
        rows, indexed = build(state, target, stop=lambda: os.getppid() != int(parent))
    except Stopped:
        print("stopped: the Bridge that started this build is gone", file=sys.stderr)
        return 3
    print(f"built {Path(target).name} rows={rows} indexed={indexed} seconds={time.monotonic() - started:.1f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
