"""Single-source file/db storage adapter routing all 24 Bridge state tables through ``covey-state``.

Default storage mode is strictly ``mode="file"`` (controlled solely by ``<state_dir>/state/mode.json`` with no
feature-switch environment variables). In ``mode="file"`` every call is a fast no-op so file-mode behavior stays
unchanged. In ``mode="db"`` all allowlisted reads and writes go through short transactions on ``covey-state``,
while files reserved for disk (logs, history, library attachments, credentials, IPC, and ``proxy/`` config/contacts)
remain untouched on disk. Only the three identity singletons (``bot-identity``, ``owner-identity``, ``owner-chat``)
maintain a low-frequency atomic read-only disk mirror for offline ``down_notice.py`` fallback.
"""
from __future__ import annotations

import contextlib
import errno
import functools
import json
import logging
import os
from pathlib import Path
import stat
import threading
import time
import uuid

from covey.core import file_lock, procfs
from covey.core import state_codecs as codecs
from covey.state import client, place, wire

_LOG = logging.getLogger(__name__)
CALL_WAIT = 2.0
# The 状态服务 did not answer this time: unreachable, an answer lost (Unreachable, an OSError) or an error it answered with
# (Refused: busy, switching mode, a damaged database). A reader takes it for "not read now", logged, never for "not there".
UNAVAILABLE = (client.Unreachable, client.Refused)
MODE_BYTES = 64 * 1024
_MODE_LOCK = threading.Lock()
_MODE_CACHE: dict[str, tuple[tuple[int, int, int, int, int] | None, str]] = {}
MODE_KEPT = 1.0  # Seconds a mode just read stands for the reads of recent_mode_of.
_MODE_READ: dict[str, tuple[float, str]] = {}  # {state directory: (time.monotonic() as mode_of began, the mode it read)}
# ``on``: whether this thread's reads may come from the process's copies; core/file_cache.py ``reading`` and ``bypass`` set it.
READ_SCOPE = threading.local()
_CLIENTS_LOCK = threading.Lock()
_CLIENTS: dict[tuple[str, str], client.Client] = {}


def mode_of(state_dir: Path | str) -> str:
    """``"db"`` when ``<state_dir>/state/mode.json`` says ``db``; ``"file"`` when it says ``file`` or is not there. One
    that is there but cannot be read or understood (written half, a link to nothing, not a file, a mode unknown) is
    never taken for ``file``: records would go to the disk while the database keeps the rest. client.Unreachable (an
    OSError: what a caller does when the service does not answer) then, even when this process read a mode of it
    before: a mode switch half seen must not leave one process on the disk. Only a disk that does not answer now (EIO
    or ESTALE on a network disk) keeps the mode read before (logged)."""
    began = time.monotonic()
    root = Path(state_dir)
    mode_file = root / place.FOLDER / place.MODE
    cache_key = os.fspath(root)
    try:
        st = os.lstat(mode_file)  # Not os.stat: a link to nothing would read as no mode.json, so as "file".
        if stat.S_ISLNK(st.st_mode):
            st = os.stat(mode_file)
    except (FileNotFoundError, NotADirectoryError) as exc:
        if os.path.lexists(mode_file):
            return _mode_unknown(cache_key, mode_file, exc)
        sig = None
    except OSError as exc:
        return _mode_unknown(cache_key, mode_file, exc)
    else:
        sig = (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size, st.st_mode)
    with _MODE_LOCK:
        cached = _MODE_CACHE.get(cache_key)
        if cached is not None and cached[0] == sig:
            _MODE_READ[cache_key] = (began, cached[1])
            return cached[1]
    mode = "file"
    if sig is not None:
        try:
            if not stat.S_ISREG(sig[4]) or sig[3] > MODE_BYTES:  # A FIFO would block the open.
                raise ValueError(f"not a regular file within {MODE_BYTES} bytes")
            doc = place.load(mode_file)
            mode = "file" if doc is None else doc.get("mode")  # None: removed since the stat.
            if mode not in ("file", "db"):
                raise ValueError(f"no known mode in it: {mode!r}")
        except (OSError, ValueError) as exc:
            return _mode_unknown(cache_key, mode_file, exc)
    with _MODE_LOCK:
        _MODE_CACHE[cache_key] = (sig, mode)
        _MODE_READ[cache_key] = (began, mode)
    return mode


def recent_mode_of(state_dir: Path | str) -> str:
    """``mode_of`` for a read: inside core/file_cache.py ``reading()``, where what is read may be the process's copy anyway,
    the mode read less than MODE_KEPT seconds ago, without looking at the disk. The pages stamp thousands of kept files
    a pass; a look at mode.json for each let the interpreter lock go each time, some 20 ms to get back in a busy
    Bridge. Anywhere else, and for a write or the read a write is based on (``bypass``), the disk is asked: a record is
    never written by a mode that was. A mode switch therefore reaches these reads MODE_KEPT seconds late."""
    if getattr(READ_SCOPE, "on", None):
        seen = _MODE_READ.get(os.fspath(state_dir))
        if seen is not None and time.monotonic() - seen[0] < MODE_KEPT:
            return seen[1]
    return mode_of(state_dir)


_DISK_NOT_ANSWERING = frozenset({errno.EIO, errno.ESTALE, errno.EINTR, errno.EAGAIN, errno.ETIMEDOUT})


def _mode_unknown(cache_key: str, mode_file: Path, exc: Exception) -> str:
    """``mode_of`` of a mode.json that is there and not read: the mode read of it before while the disk does not answer
    now, else client.Unreachable."""
    with _MODE_LOCK:
        cached = _MODE_CACHE.get(cache_key)
        _MODE_READ.pop(cache_key, None)  # recent_mode_of asks again too, and is told the same.
    if cached is not None and isinstance(exc, OSError) and exc.errno in _DISK_NOT_ANSWERING:
        _LOG.warning("state mode.json unreadable at %s (%s): keeping mode %s read before", mode_file, exc, cached[1])
        return cached[1]
    raise client.Unreachable(f"state mode unknown: {mode_file} cannot be read ({type(exc).__name__}: {exc})") from exc


def is_db_mode(state_dir: Path | str) -> bool:
    """Whether ``state_dir`` currently operates in SQLite state-service mode (``mode == "db"``)."""
    return mode_of(state_dir) == "db"


def reset_mode_cache() -> None:
    """Clear cached ``mode.json`` lookups (for tests switching modes or reusing directories)."""
    with _MODE_LOCK:
        _MODE_CACHE.clear()
        _MODE_READ.clear()


def close_clients() -> None:
    """Close cached thread-local socket connections across all state directories."""
    with _CLIENTS_LOCK:
        clients = list(_CLIENTS.values())
        _CLIENTS.clear()
    for talker in clients:
        with contextlib.suppress(OSError):
            talker.close()


@functools.lru_cache(maxsize=64)
def _service_key(root: str) -> str:
    return place.service_key(root)  # Reads the mount table: once per state directory, not once per request.


def host_lock_dir(state_dir: Path | str) -> Path:
    """The host-local folder, beside the state service's socket, for the cross-process locks of the records a DB-mode
    ``state_dir`` keeps in its database (core/locks.py ``database_record_lock``)."""
    return place.lock_dir(file_lock.lock_root()) / f"state-{_service_key(os.fspath(Path(state_dir)))}.locks"


BACKUP_SECONDS = 300.0  # backup.create copies, checks and hashes the whole database: a big one takes a while.


def backup_database(state_dir: Path | str, dest: Path) -> dict:
    """A copy of the state database as of one instant, written to ``dest`` by the service (sqlite3 backup, then
    integrity_check): {path, sha256, bytes, epoch, generation}. Not replay-safe: a request whose answer was lost is not
    sent again (client.Uncertain)."""
    return client_for(state_dir).call("backup.create", {"dest": os.fspath(dest)}, timeout=BACKUP_SECONDS, wait=CALL_WAIT)


def client_for(state_dir: Path | str, role: str = "bridge") -> client.Client:
    """Return a cached thread-safe ``covey.state.client.Client`` for ``state_dir``."""
    root = Path(state_dir)
    sock = place.socket_path(file_lock.lock_root(), _service_key(os.fspath(root)))
    key = (os.fspath(root), os.fspath(sock))
    with _CLIENTS_LOCK:
        talker = _CLIENTS.get(key)
        if talker is None:
            talker = client.Client(sock, role)
            _CLIENTS[key] = talker
        return talker


def call(state_dir: Path | str, op: str, args: dict | None = None, wait: float = CALL_WAIT) -> dict:
    """Invoke one RPC on ``state_dir``'s running ``covey-state`` service."""
    return client_for(state_dir).call(op, args or {}, wait=wait)


def list_all(
    state_dir: Path | str,
    table: str,
    where: dict | None = None,
    order_by=None,
    columns: str = "full",
) -> list[dict]:
    """Read all rows matching ``where`` from ``table``, transparently following ``wire.page`` pagination."""
    rows: list[dict] = []
    offset = 0
    while True:
        payload: dict = {"table": table, "limit": wire.PAGE_ROWS, "offset": offset, "columns": columns}
        if where:
            payload["where"] = where
        if order_by:
            payload["order_by"] = order_by
        res = call(state_dir, "table.list", payload)
        batch = res.get("rows") or []
        rows.extend(batch)
        if not res.get("more") or not batch:
            break
        offset = int(res.get("next_offset", offset + len(batch)))
    return rows



def list_by_key(state_dir: Path | str, table: str, key_col: str, where: dict | None = None,
                columns: str = "full") -> list[dict]:
    """``list_all`` of a table keyed by the one column ``key_col``, paged by that key (``key_col > the last one``) rather
    than by offset: a row deleted between two pages moves no later row out of them. For a reader that takes a row
    missing from the listing for one gone (core/turn_index.py)."""
    rows: list[dict] = []
    last = None
    while True:
        page_where = dict(where or {})
        if last is not None:
            page_where[key_col] = {"gt": last}
        payload: dict = {"table": table, "limit": wire.PAGE_ROWS, "columns": columns, "order_by": [f"{key_col} ASC"]}
        if page_where:
            payload["where"] = page_where
        res = call(state_dir, "table.list", payload)
        batch = res.get("rows") or []
        rows.extend(batch)
        if not res.get("more") or not batch:
            return rows
        last = batch[-1][key_col]

def _sync_identity_mirror(state_dir: Path, key: str, value) -> None:
    """Maintain low-frequency read-only disk mirrors solely for the three identity singletons."""
    filename = codecs.IDENTITY_MIRROR_FILES.get(key)
    if filename is None or not isinstance(value, dict):
        return
    target = Path(state_dir) / filename
    try:
        current = place.load(target)
    except (OSError, ValueError):
        current = None
    if current == value:
        return
    try:
        place.save(target, value)
    except OSError as exc:
        _LOG.warning("identity mirror write skipped path=%s error=%s", target, exc)


# -- meta & monotonic counters --
def meta_get(state_dir: Path | str, keys: list[str] | None = None) -> dict[str, str]:
    payload = {"keys": keys} if keys is not None else {}
    return dict(call(state_dir, "meta.get", payload).get("entries") or {})


def meta_put(state_dir: Path | str, entries: dict[str, str]) -> dict:
    return call(state_dir, "meta.put", {"entries": entries})


def next_topic_number(state_dir: Path | str, min_next: int = 1) -> int:
    res = call(state_dir, "meta.next_seq", {"key": "next_topic_number", "min_next": max(1, int(min_next))})
    return int(res["value"])


def next_job_id(state_dir: Path | str, min_next: int = 1) -> int:
    res = call(state_dir, "meta.next_seq", {"key": "next_job_id", "min_next": max(1, int(min_next))})
    return int(res["value"])


# -- kv_settings --
def kv_get(state_dir: Path | str, namespace: str, key: str):
    try:
        return call(state_dir, "kv.get", {"namespace": namespace, "key": key})["value"]
    except client.Refused as exc:
        if exc.code == "not_found":
            return None
        raise


def kv_put(state_dir: Path | str, namespace: str, key: str, value, quiet: bool = False) -> dict:
    res = call(state_dir, "kv.put", {"namespace": namespace, "key": key, "value": value, "quiet": bool(quiet)})
    if namespace == "identity":
        _sync_identity_mirror(Path(state_dir), key, value)
    return res


def kv_delete(state_dir: Path | str, namespace: str, key: str, quiet: bool = False) -> int:
    filename = codecs.IDENTITY_MIRROR_FILES.get(key) if namespace == "identity" else None
    if filename is not None:  # The mirror first: one left would tell a reader while the service is away of an owner gone.
        (Path(state_dir) / filename).unlink(missing_ok=True)
    res = call(state_dir, "kv.delete", {"namespace": namespace, "key": key, "quiet": bool(quiet)})
    return int(res.get("deleted", 0))


def identity_mirror(state_dir: Path | str, filename: str) -> dict | None:
    """The disk copy ``_sync_identity_mirror`` keeps of an identity file, for a reader while the service does not answer
    (service/down_notice.py); None when there is none. ValueError when it is not a JSON object."""
    return place.load(Path(state_dir) / filename)


def refresh_identity_mirrors(state_dir: Path | str) -> None:
    """Each identity mirror made again from the database, one the database does not have removed: a Bridge of a DB-mode
    state directory runs it as it starts, since kv_put writes a mirror only when the value changes and a restored or
    imported database starts with none."""
    for key, filename in codecs.IDENTITY_MIRROR_FILES.items():
        value = kv_get(state_dir, "identity", key)
        if isinstance(value, dict):
            _sync_identity_mirror(Path(state_dir), key, value)
        else:
            (Path(state_dir) / filename).unlink(missing_ok=True)


def kv_list(state_dir: Path | str, namespace: str, prefix: str = "") -> list[dict]:
    items: list[dict] = []
    offset = 0
    while True:
        res = call(
            state_dir,
            "kv.list",
            {"namespace": namespace, "prefix": prefix, "limit": wire.PAGE_ROWS, "offset": offset},
        )
        batch = res.get("items") or []
        items.extend(batch)
        if not res.get("more") or not batch:
            break
        offset = int(res.get("next_offset", offset + len(batch)))
    return items


def newest_change(state_dir: Path | str, tables) -> tuple[int, float]:
    """(seq, time) of the newest change row of ``tables``: every upsert and delete of them appends one, quiet ones too,
    so it moves with any write of them whatever time the writer put in the row (a row's ``updated_at`` can stand still
    in the same second, go back with the clock, or be kept as it was); the time with it, since a database restored from
    a backup counts its seq again. (0, 0.0) before any. For a cache of what the tables say."""
    rows = call(state_dir, "table.list", {"table": "changes", "where": {"entity_type": {"in": list(tables)}},
                                         "order_by": ["seq DESC"], "limit": 1}).get("rows") or []
    return (int(rows[0]["seq"]), float(rows[0]["ts"])) if rows else (0, 0.0)


# -- topics, gist, group_context & aliases --
def _topic_raw_row(state_dir: Path | str, topic_id: str) -> dict | None:
    res = call(state_dir, "table.get", {"table": "topics", "key": {"topic_id": topic_id}, "columns": "full"})
    return res["row"] if res.get("found") else None


def read_topic(state_dir: Path | str, topic_id: str) -> dict | None:
    row = _topic_raw_row(state_dir, topic_id)
    return codecs.decode_topic_row(row) if row is not None else None


def topic_exists(state_dir: Path | str, topic_id: str) -> bool:
    res = call(state_dir, "table.get", {"table": "topics", "key": {"topic_id": topic_id}, "columns": "summary"})
    return bool(res.get("found"))


TOPIC_TRIES = 5  # Reads of a topics row another writer changed meanwhile, before a write of it gives up.


def _rewrite_topic(state_dir: Path | str, topic_id: str, make_row, **upsert) -> dict:
    """Write ``make_row(the topics row now, or None)`` over the row it read, only if no one wrote it meanwhile: a
    topic's doc, its gist and its group context are one row, each written whole by its own writer in its own process,
    so a title set while a gist is written would otherwise come back as it was. Done again on what is there when the
    row changed; BlockingIOError (an OSError, as a file that could not be written) when it keeps changing."""
    for _ in range(TOPIC_TRIES):
        existing = _topic_raw_row(state_dir, topic_id)
        args = {"table": "topics", "row": make_row(existing), **upsert,
                "expect_rev": int(existing["revision"]) if existing is not None else 0}
        try:
            return call(state_dir, "table.upsert", args)
        except client.Refused as exc:
            if exc.code != "conflict" or "expected" not in (exc.detail or {}):
                raise
    raise BlockingIOError(f"topic {topic_id}: its row kept changing while it was written")


def write_topic(state_dir: Path | str, topic_id: str, doc: dict, quiet: bool = False) -> dict:
    def make_row(existing):
        existing_gc = None
        if existing is not None:
            old_extra = json.loads(existing.get("extra_json") or "{}")
            if isinstance(old_extra, dict) and "group_context" in old_extra:
                existing_gc = old_extra["group_context"]
        row = codecs.encode_topic_row(
            topic_id,
            doc,
            existing_gist_json=existing["gist_json"] if existing is not None else "{}",
            existing_group_context=existing_gc,
        )
        # A topic.json's time is when it was last written (a file's mtime): the service stamps it as it commits. The
        # time decode_topic_row put in the doc would come back with every read-change-write and hold the row at its
        # first write, so the T-number index (keyed by the newest row) and state_router.mtime would never see an older
        # topic change.
        del row["updated_at"]
        return row

    return _rewrite_topic(state_dir, topic_id, make_row, quiet=bool(quiet))


def list_topics(state_dir: Path | str, where: dict | None = None, columns: str = "full") -> list[dict]:
    rows = list_all(state_dir, "topics", where=where, columns=columns)
    return [codecs.decode_topic_row(row) if columns == "full" else row for row in rows]


def find_topic_by_number(state_dir: Path | str, number: int) -> dict | None:
    if not isinstance(number, int) or isinstance(number, bool) or number <= 0:
        return None
    rows = list_all(state_dir, "topics", where={"topic_number": number}, columns="full")
    return codecs.decode_topic_row(rows[0]) if rows else None


def topic_number_map(state_dir: Path | str) -> dict[int, str]:
    rows = list_all(state_dir, "topics", where={"topic_number": {"gt": 0}}, columns="summary")
    return {int(row["topic_number"]): str(row["topic_id"]) for row in rows if int(row.get("topic_number") or 0) > 0}


def read_topic_gist(state_dir: Path | str, topic_id: str) -> dict | None:
    row = _topic_raw_row(state_dir, topic_id)
    if row is None:
        return None
    parsed = json.loads(row.get("gist_json") or "{}")
    return parsed if isinstance(parsed, dict) and parsed else None


def write_topic_gist(state_dir: Path | str, topic_id: str, gist: dict) -> dict:
    gist_json = codecs.compact_json(gist, sort_keys=True)

    def make_row(existing):
        if existing is None:
            return codecs.encode_topic_row(topic_id, {"topic_id": topic_id}, existing_gist_json=gist_json)
        return {**existing, "gist_json": gist_json}

    return _rewrite_topic(state_dir, topic_id, make_row, preserve_updated_at=True)


def read_topic_group_context(state_dir: Path | str, topic_id: str) -> dict | None:
    row = _topic_raw_row(state_dir, topic_id)
    if row is None:
        return None
    extra = json.loads(row.get("extra_json") or "{}")
    gc = extra.get("group_context") if isinstance(extra, dict) else None
    return gc if isinstance(gc, dict) else None


def write_topic_group_context(state_dir: Path | str, topic_id: str, group_ctx: dict) -> dict:
    def make_row(existing):
        if existing is None:
            return codecs.encode_topic_row(topic_id, {"topic_id": topic_id}, existing_group_context=group_ctx)
        extra = json.loads(existing.get("extra_json") or "{}")
        if not isinstance(extra, dict):
            extra = {}
        extra["group_context"] = group_ctx
        return {**existing, "extra_json": codecs.compact_json(extra, sort_keys=True)}

    return _rewrite_topic(state_dir, topic_id, make_row, preserve_updated_at=True)


def read_topic_alias(state_dir: Path | str, alias_hash: str) -> dict | None:
    res = call(state_dir, "table.get", {"table": "topic_aliases", "key": {"alias_hash": alias_hash}})
    return res["row"] if res.get("found") else None


def upsert_topic_alias(
    state_dir: Path | str,
    alias_hash: str,
    topic_id: str,
    chat_id: str = "",
    identifier: str = "",
    routes_to: str = "",
    channel_id: str = "feishu",
) -> dict:
    row = {
        "alias_hash": alias_hash,
        "channel_id": channel_id or "feishu",
        "chat_id": chat_id,
        "identifier": identifier,
        "topic_id": topic_id,
        "routes_to": routes_to,
        "updated_at": time.time(),
    }
    return call(state_dir, "table.upsert", {"table": "topic_aliases", "row": row})


def delete_topic_alias(state_dir: Path | str, alias_hash: str) -> int:
    return int(call(state_dir, "table.delete", {"table": "topic_aliases", "key": {"alias_hash": alias_hash}}).get("deleted", 0))


# -- topic_desk & topic_pins --
def read_desk_all(state_dir: Path | str) -> list[dict]:
    return list_all(state_dir, "topic_desk", columns="full")


def read_desk_entry(state_dir: Path | str, topic_id: str) -> dict | None:
    res = call(state_dir, "table.get", {"table": "topic_desk", "key": {"topic_id": topic_id}})
    return res["row"] if res.get("found") else None


def upsert_desk_entry(state_dir: Path | str, topic_id: str, entry: dict, seen_at: float | None = None) -> dict:
    if seen_at is None:
        existing = read_desk_entry(state_dir, topic_id)
        seen_at = float(existing["seen_at"]) if existing is not None else 0.0
    row = codecs.encode_desk_row(topic_id, entry, seen_at=seen_at)
    return call(state_dir, "table.upsert", {"table": "topic_desk", "row": row})


def delete_desk_entries(state_dir: Path | str, topic_ids: list[str]) -> int:
    if not topic_ids:
        return 0
    return int(call(state_dir, "table.delete", {"table": "topic_desk", "where": {"topic_id": {"in": topic_ids}}}).get("deleted", 0))


def mark_topic_seen(state_dir: Path | str, topic_id: str, seen_at: float, now: float | None = None) -> dict:
    payload: dict = {"topic_id": topic_id, "seen_at": float(seen_at)}
    if now is not None:
        payload["now"] = float(now)
    return call(state_dir, "topic.mark_seen", payload)


def read_topic_pins(state_dir: Path | str, chat_id: str | None = None) -> list[dict]:
    where = {"chat_id": chat_id} if chat_id is not None else None
    return list_all(state_dir, "topic_pins", where=where, order_by=["chat_id ASC", "pinned_at ASC", "topic_id ASC"])


def upsert_topic_pin(state_dir: Path | str, chat_id: str, topic_id: str, pinned_at: float) -> dict:
    row = {"chat_id": chat_id, "topic_id": topic_id, "pinned_at": float(pinned_at), "revision": 1}
    return call(state_dir, "table.upsert", {"table": "topic_pins", "row": row})


def delete_topic_pin(state_dir: Path | str, chat_id: str, topic_id: str) -> int:
    return int(call(state_dir, "table.delete", {"table": "topic_pins", "key": {"chat_id": chat_id, "topic_id": topic_id}}).get("deleted", 0))


# -- turns, turn_steps, verified_results, checkpoints, questions, interactions --
def read_turn_row(state_dir: Path | str, job_key: str) -> dict | None:
    """The ``turns`` row of ``job_key`` as the table keeps it (its ``archived_month``, which the record does not carry,
    with it); None when there is none."""
    res = call(state_dir, "table.get", {"table": "turns", "key": {"job_key": job_key}, "columns": "full"})
    return res["row"] if res.get("found") else None


def read_turn(state_dir: Path | str, job_key: str, archived_month: str | None = None) -> dict | None:
    row = read_turn_row(state_dir, job_key)
    if row is None or (archived_month is not None and str(row.get("archived_month") or "") != archived_month):
        return None
    return codecs.decode_turn_row(Path(state_dir), row)


def upsert_turn(
    state_dir: Path | str,
    job_key: str,
    doc: dict,
    archived_month: str = "",
    preserve_updated_at: bool = False,
    quiet: bool = False,
    expect_rev: int | None = None,
    preserve_queued_envelope: bool = True,
) -> dict:
    if preserve_queued_envelope and doc.get("status") == "queued" and "_queued_envelope" not in doc:
        existing = read_turn(state_dir, job_key)
        if existing is not None and "_queued_envelope" in existing:
            doc = {**doc, "_queued_envelope": existing["_queued_envelope"]}
    row = codecs.encode_turn_row(Path(state_dir), job_key, doc, archived_month=archived_month)
    payload: dict = {
        "table": "turns",
        "row": row,
        "preserve_updated_at": bool(preserve_updated_at),
        "quiet": bool(quiet),
    }
    if expect_rev is not None:
        payload["expect_rev"] = expect_rev
    card_seq = codecs.extract_card_seq(doc)
    if card_seq is not None:
        payload["card_seq"] = card_seq
    return call(state_dir, "table.upsert", payload)


def delete_turn(state_dir: Path | str, job_key: str) -> int:
    return int(call(state_dir, "table.delete", {"table": "turns", "key": {"job_key": job_key}}).get("deleted", 0))


def query_turns(state_dir: Path | str, where: dict | None = None, columns: str = "full") -> list[dict]:
    rows = list_all(state_dir, "turns", where=where, columns=columns)
    root = Path(state_dir)
    return [codecs.decode_turn_row(root, row) if columns == "full" else row for row in rows]


def max_turn_job_id(state_dir: Path | str) -> int:
    res = call(
        state_dir,
        "table.list",
        {"table": "turns", "order_by": ["job_id DESC"], "limit": 1, "offset": 0, "columns": "summary"},
    )
    rows = res.get("rows") or []
    return int(rows[0]["job_id"]) if rows else 0


def append_turn_step(state_dir: Path | str, job_key: str, step_seq: int, kind: str, payload: dict, status: str = "", stopped: bool = False) -> dict:
    row = {
        "job_key": job_key,
        "step_seq": int(step_seq),
        "kind": kind,
        "status": status,
        "stopped": 1 if stopped else 0,
        "payload_json": codecs.compact_json(payload),
        "ts": time.time(),
    }
    return call(state_dir, "table.upsert", {"table": "turn_steps", "row": row, "quiet": True})


def list_turn_steps(state_dir: Path | str, job_key: str) -> list[dict]:
    return list_all(state_dir, "turn_steps", where={"job_key": job_key}, order_by=["step_seq ASC"])


def read_verified_result(state_dir: Path | str, record_kind: str, lookup_key: str) -> str | None:
    """Return verbatim ``raw_json`` string (never rewriting ``scope.workdir``)."""
    res = call(
        state_dir,
        "table.get",
        {"table": "verified_results", "key": {"record_kind": record_kind, "lookup_key": lookup_key}},
    )
    return str(res["row"]["raw_json"]) if res.get("found") else None


def write_verified_result(
    state_dir: Path | str,
    record_kind: str,
    lookup_key: str,
    raw_json: str,
    job_key: str = "",
    run_id: str = "",
    generation: int = 1,
    state: str = "",
) -> dict:
    """Store verbatim ``raw_json`` into ``verified_results`` without altering ``scope.workdir``."""
    row = {
        "record_kind": record_kind,
        "lookup_key": lookup_key,
        "job_key": job_key,
        "run_id": run_id,
        "generation": max(1, int(generation)),
        "state": state,
        "raw_json": raw_json,
        "updated_at": time.time(),
    }
    return call(state_dir, "table.upsert", {"table": "verified_results", "row": row})


def read_checkpoint(state_dir: Path | str, job_key: str) -> dict | None:
    res = call(state_dir, "table.get", {"table": "checkpoints", "key": {"job_key": job_key}, "columns": "full"})
    return codecs.decode_checkpoint_row(res["row"]) if res.get("found") else None


def write_checkpoint(state_dir: Path | str, job_key: str, doc: dict) -> dict:
    row = codecs.encode_checkpoint_row(job_key, doc)
    return call(state_dir, "table.upsert", {"table": "checkpoints", "row": row})


def delete_checkpoint(state_dir: Path | str, job_key: str) -> int:
    return int(call(state_dir, "table.delete", {"table": "checkpoints", "key": {"job_key": job_key}}).get("deleted", 0))


def list_checkpoints(state_dir: Path | str, where: dict | None = None, columns: str = "full") -> list[dict]:
    rows = list_all(state_dir, "checkpoints", where=where, columns=columns)
    return [codecs.decode_checkpoint_row(row) if columns == "full" else row for row in rows]


def read_question(state_dir: Path | str, token: str) -> dict | None:
    res = call(state_dir, "table.get", {"table": "questions", "key": {"token": token}, "columns": "full"})
    return codecs.decode_question_row(res["row"]) if res.get("found") else None


def upsert_question(state_dir: Path | str, token: str, doc: dict, expect_rev: int | None = None) -> dict:
    row = codecs.encode_question_row(token, doc)
    payload: dict = {"table": "questions", "row": row}
    if expect_rev is not None:
        payload["expect_rev"] = expect_rev
    return call(state_dir, "table.upsert", payload)


def delete_question(state_dir: Path | str, token: str) -> int:
    return int(call(state_dir, "table.delete", {"table": "questions", "key": {"token": token}}).get("deleted", 0))


def query_questions(state_dir: Path | str, where: dict | None = None, columns: str = "full") -> list[dict]:
    rows = list_all(state_dir, "questions", where=where, columns=columns)
    return [codecs.decode_question_row(row) if columns == "full" else row for row in rows]


def read_interaction(state_dir: Path | str, kind: str, token: str) -> dict | None:
    res = call(state_dir, "table.get", {"table": "interactions", "key": {"kind": kind, "token": token}})
    return codecs.decode_interaction_row(res["row"]) if res.get("found") else None


def upsert_interaction(state_dir: Path | str, kind: str, token: str, doc: dict) -> dict:
    row = codecs.encode_interaction_row(kind, token, doc)
    return call(state_dir, "table.upsert", {"table": "interactions", "row": row})


def delete_interaction(state_dir: Path | str, kind: str, token: str) -> int:
    return int(call(state_dir, "table.delete", {"table": "interactions", "key": {"kind": kind, "token": token}}).get("deleted", 0))


def list_interactions(state_dir: Path | str, kind: str, where: dict | None = None) -> list[dict]:
    filt = {"kind": kind, **(where or {})}
    return [codecs.decode_interaction_row(row) for row in list_all(state_dir, "interactions", where=filt)]


# -- projects & project_items --
def _project_raw_row(state_dir: Path | str, project_id: str) -> dict | None:
    res = call(state_dir, "table.get", {"table": "projects", "key": {"project_id": project_id}, "columns": "full"})
    return res["row"] if res.get("found") else None


def read_project(state_dir: Path | str, project_id: str) -> dict | None:
    row = _project_raw_row(state_dir, project_id)
    return codecs.decode_project_row(row) if row is not None else None


def read_project_style_rows(state_dir: Path | str, project_id: str) -> list[dict]:
    row = _project_raw_row(state_dir, project_id)
    if row is None:
        return []
    config = json.loads(row.get("config_json") or "{}")
    rows = config.get("style_rows") if isinstance(config, dict) else None
    return [dict(item) for item in rows if isinstance(item, dict)] if isinstance(rows, list) else []


def upsert_project(
    state_dir: Path | str,
    project_id: str,
    doc: dict,
    stamp: bool = True,
    style_rows: list[dict] | None = None,
) -> dict:
    if style_rows is None:
        existing_styles = read_project_style_rows(state_dir, project_id)
        style_rows = existing_styles if existing_styles else None
    row = codecs.encode_project_row(project_id, doc, style_rows=style_rows)
    payload: dict = {
        "table": "projects",
        "row": row,
        "preserve_updated_at": not stamp,
        "preserve_revision": not stamp,
        "quiet": not stamp,
    }
    card_seq = codecs.extract_card_seq(doc)
    if card_seq is not None:
        payload["card_seq"] = card_seq
    return call(state_dir, "table.upsert", payload)


def write_project_style_rows(state_dir: Path | str, project_id: str, style_rows: list[dict]) -> dict:
    doc = read_project(state_dir, project_id) or {"id": project_id, "name": project_id}
    return upsert_project(state_dir, project_id, doc, stamp=False, style_rows=style_rows)


def list_projects(state_dir: Path | str, where: dict | None = None, columns: str = "full") -> list[dict]:
    rows = list_all(state_dir, "projects", where=where, columns=columns)
    return [codecs.decode_project_row(row) if columns == "full" else row for row in rows]


def read_project_item(state_dir: Path | str, project_id: str, kind: str, item_id: str) -> dict | None:
    res = call(
        state_dir,
        "table.get",
        {"table": "project_items", "key": {"project_id": project_id, "kind": kind, "item_id": item_id}},
    )
    if not res.get("found"):
        return None
    parsed = json.loads(res["row"]["payload_json"] or "{}")
    return parsed if isinstance(parsed, dict) else {}


def upsert_project_item(
    state_dir: Path | str,
    project_id: str,
    kind: str,
    item_id: str,
    doc: dict,
    status: str = "",
) -> dict:
    now = time.time()
    row = {
        "project_id": project_id,
        "kind": kind,
        "item_id": item_id,
        "status": status or codecs.as_str(doc.get("state"), "") or codecs.as_str(doc.get("status"), ""),
        "payload_json": codecs.compact_json(doc, sort_keys=True),
        "revision": 1,
        "created_at": codecs.as_float(doc.get("created_at"), codecs.as_float(doc.get("at"), now)),
        "updated_at": codecs.as_float(doc.get("updated_at"), codecs.as_float(doc.get("at"), now)),
    }
    return call(state_dir, "table.upsert", {"table": "project_items", "row": row})


def delete_project_item(state_dir: Path | str, project_id: str, kind: str, item_id: str) -> int:
    return int(
        call(
            state_dir,
            "table.delete",
            {"table": "project_items", "key": {"project_id": project_id, "kind": kind, "item_id": item_id}},
        ).get("deleted", 0)
    )


def list_project_items(
    state_dir: Path | str,
    project_id: str,
    kind: str,
    prefix: str = "",
) -> list[tuple[str, dict]]:
    where: dict = {"project_id": project_id, "kind": kind}
    if prefix:
        where["item_id"] = {"prefix": prefix}
    rows = list_all(state_dir, "project_items", where=where, order_by=["item_id ASC"])
    out: list[tuple[str, dict]] = []
    for row in rows:
        parsed = json.loads(row.get("payload_json") or "{}")
        if isinstance(parsed, dict):
            out.append((str(row["item_id"]), parsed))
    return out


# -- memories, memory_codes & memory_aliases --
def read_memory(state_dir: Path | str, entry_id: str) -> dict | None:
    res = call(state_dir, "table.get", {"table": "memories", "key": {"entry_id": entry_id}, "columns": "full"})
    return res["row"] if res.get("found") else None


def upsert_memory(state_dir: Path | str, row: dict) -> dict:
    return call(state_dir, "table.upsert", {"table": "memories", "row": row})


def delete_memory(state_dir: Path | str, entry_id: str) -> int:
    return int(call(state_dir, "table.delete", {"table": "memories", "key": {"entry_id": entry_id}}).get("deleted", 0))


def list_memories(state_dir: Path | str, where: dict | None = None, columns: str = "full") -> list[dict]:
    return list_all(state_dir, "memories", where=where, columns=columns)


SHORT_CODE_TRIES = 5  # Reads of the rows whose codes are set again, while other writers keep changing them.


def sync_memory_short_codes(state_dir: Path | str, ref_to_code: dict[str, str | None]) -> None:
    """Set ``memories.short_code`` of each memory row named in ``ref_to_code`` that is there, each row written back only
    over the revision read: the row's other writers hold other locks (a decision's, memory.json's), and what they changed
    meanwhile stays, a row they deleted is not made again. A conflict reads them again; BlockingIOError (an OSError, as a
    codes file that could not be written) when they keep changing."""
    def write(row, code, rev):
        return {"op": "upsert", "args": {"table": "memories", "row": {**row, "short_code": code}, "expect_rev": rev,
                                         "preserve_updated_at": True, "quiet": True}}
    for _ in range(SHORT_CODE_TRIES):
        rows = {entry_id: read_memory(state_dir, entry_id) for entry_id in ref_to_code}
        changed = {entry_id: row for entry_id, row in rows.items()
                   if row is not None and (row.get("short_code") or None) != (ref_to_code[entry_id] or None)}
        # Two steps in one transaction: every code that moves is let go first, then each is given. A code given back
        # (undo of a move) is still on the row it leaves until then, and the unique index refuses two rows one code.
        cleared = [entry_id for entry_id, row in changed.items() if row.get("short_code")]
        ops = [write(changed[entry_id], None, int(changed[entry_id]["revision"])) for entry_id in cleared]
        ops += [write(row, ref_to_code[entry_id], int(row["revision"]) + (entry_id in cleared))
                for entry_id, row in changed.items() if ref_to_code[entry_id]]
        try:
            for start in range(0, len(ops), 200):
                tx_batch(state_dir, ops[start : start + 200])
            return
        except client.Refused as exc:
            if exc.code != "conflict" or "expected" not in (exc.detail or {}):
                raise
    raise BlockingIOError("memory short codes: their rows kept changing")


def read_memory_codes_doc(state_dir: Path | str) -> dict:
    code_rows = list_all(state_dir, "memory_codes")
    alias_rows = list_all(state_dir, "memory_aliases")
    return {
        "version": 1,
        "codes": {str(r["short_code"]): str(r["ref"]) for r in code_rows},
        "aliases": {str(r["old_ref"]): str(r["ref"]) for r in alias_rows},
    }


def write_memory_codes_doc(state_dir: Path | str, doc: dict) -> dict:
    codes = doc.get("codes") if isinstance(doc.get("codes"), dict) else {}
    aliases = doc.get("aliases") if isinstance(doc.get("aliases"), dict) else {}
    ops: list[dict] = [
        {"op": "delete", "args": {"table": "memory_codes", "where": {"short_code": {"ne": ""}}, "quiet": True}},
        {"op": "delete", "args": {"table": "memory_aliases", "where": {"old_ref": {"ne": ""}}, "quiet": True}},
    ]
    for code, ref in codes.items():
        if isinstance(code, str) and code:
            ops.append({"op": "upsert", "args": {"table": "memory_codes", "row": {"short_code": code, "ref": str(ref or "")}, "quiet": True}})
    for old_ref, ref in aliases.items():
        if isinstance(old_ref, str) and old_ref and isinstance(ref, str):
            ops.append({"op": "upsert", "args": {"table": "memory_aliases", "row": {"old_ref": old_ref, "ref": ref}, "quiet": True}})
    for start in range(0, len(ops), 200):
        call(state_dir, "tx.batch", {"ops": ops[start : start + 200]})
    return {"codes": len(codes), "aliases": len(aliases)}


# -- timers --
def read_timer(state_dir: Path | str, kind: str, timer_key: str) -> dict | None:
    res = call(state_dir, "table.get", {"table": "timers", "key": {"kind": kind, "timer_key": timer_key}})
    return codecs.decode_timer_row(res["row"]) if res.get("found") else None


def upsert_timer(state_dir: Path | str, kind: str, timer_key: str, doc: dict) -> dict:
    row = codecs.encode_timer_row(kind, timer_key, doc)
    return call(state_dir, "table.upsert", {"table": "timers", "row": row})


def delete_timer(state_dir: Path | str, kind: str, timer_key: str) -> int:
    return int(call(state_dir, "table.delete", {"table": "timers", "key": {"kind": kind, "timer_key": timer_key}}).get("deleted", 0))


def list_timers(state_dir: Path | str, kind: str, where: dict | None = None) -> list[tuple[str, dict]]:
    filt = {"kind": kind, **(where or {})}
    return [(str(row["timer_key"]), codecs.decode_timer_row(row)) for row in list_all(state_dir, "timers", where=filt)]


# -- workflows --
def read_workflow(state_dir: Path | str, kind: str, wf_id: str):
    res = call(state_dir, "table.get", {"table": "workflows", "key": {"kind": kind, "wf_id": wf_id}})
    return codecs.decode_workflow_row(res["row"]) if res.get("found") else None


def upsert_workflow(state_dir: Path | str, kind: str, wf_id: str, doc, topic_id: str = "") -> dict:
    row = codecs.encode_workflow_row(kind, wf_id, doc, topic_id=topic_id)
    payload: dict = {"table": "workflows", "row": row}
    card_seq = codecs.extract_card_seq(doc) if isinstance(doc, dict) else None
    if card_seq is not None:
        payload["card_seq"] = card_seq
    return call(state_dir, "table.upsert", payload)


def delete_workflow(state_dir: Path | str, kind: str, wf_id: str) -> int:
    return int(call(state_dir, "table.delete", {"table": "workflows", "key": {"kind": kind, "wf_id": wf_id}}).get("deleted", 0))


def list_workflows(state_dir: Path | str, kind: str, where: dict | None = None) -> list[tuple[str, object]]:
    filt = {"kind": kind, **(where or {})}
    return [(str(row["wf_id"]), codecs.decode_workflow_row(row)) for row in list_all(state_dir, "workflows", where=filt)]


# -- accounts_runtime --
def read_runtime(state_dir: Path | str, kind: str, item_key: str):
    res = call(state_dir, "table.get", {"table": "accounts_runtime", "key": {"kind": kind, "item_key": item_key}})
    return codecs.decode_runtime_row(res["row"]) if res.get("found") else None


def upsert_runtime(state_dir: Path | str, kind: str, item_key: str, value) -> dict:
    row = codecs.encode_runtime_row(kind, item_key, value)
    return call(state_dir, "table.upsert", {"table": "accounts_runtime", "row": row})


def delete_runtime(state_dir: Path | str, kind: str, item_key: str) -> int:
    return int(call(state_dir, "table.delete", {"table": "accounts_runtime", "key": {"kind": kind, "item_key": item_key}}).get("deleted", 0))


def list_runtime(state_dir: Path | str, kind: str, prefix: str = "") -> list[tuple[str, object]]:
    where: dict = {"kind": kind}
    if prefix:
        where["item_key"] = {"prefix": prefix}
    return [(str(row["item_key"]), codecs.decode_runtime_row(row)) for row in list_all(state_dir, "accounts_runtime", where=where)]


# -- channel_bindings & card_sequences --
def upsert_channel_binding(state_dir: Path | str, row: dict, card_seq: dict | None = None) -> dict:
    payload: dict = {"row": row}
    if card_seq is not None:
        payload["card_seq"] = card_seq
    return call(state_dir, "channel.upsert", payload)


def query_channel_bindings(state_dir: Path | str, where: dict | None = None) -> list[dict]:
    return list_all(state_dir, "channel_bindings", where=where, order_by=["id ASC"])


def delete_channel_bindings(state_dir: Path | str, where: dict) -> int:
    return int(call(state_dir, "channel.delete", {"where": where}).get("deleted", 0))


def reserve_card_seq(state_dir: Path | str, channel_id: str, card_id: str, field: str = "seq") -> dict:
    return call(
        state_dir,
        "channel.reserve_card_seq",
        {"channel_id": channel_id or "feishu", "card_id": card_id, "field": field},
    )


# -- client_ops (never appended to changes) --
def holder_identity() -> tuple[int, int, str]:
    """This process as a claim's holder: (pid, start ticks, boot id); 0 and '' where the platform does not tell."""
    pid = os.getpid()
    info = procfs.stat(pid)
    try:
        boot = procfs.boot_id() or ""
    except OSError:
        boot = ""
    return pid, info.start_ticks if info is not None else 0, boot


def claim_client_op(
    state_dir: Path | str,
    scope: str,
    op_id: str,
    req_hash: str = "",
    holder_pid: int = 0,
    holder_start: int = 0,
    holder_boot: str = "",
    result_json: str = "{}",
    expires_at: float = 0.0,
    reclaim: bool = False,
) -> dict:
    # One attempt per call, made before the client's resends: a resend after a lost answer names it and gets this
    # call's claim back, while the next call (the same event delivered again) is a new attempt and finds it taken.
    return call(
        state_dir,
        "client_op.claim",
        {
            "scope": scope,
            "op_id": op_id,
            "req_hash": req_hash,
            "holder_pid": holder_pid,
            "holder_start": holder_start,
            "holder_boot": holder_boot,
            "result_json": result_json,
            "expires_at": expires_at,
            "reclaim": reclaim,
            "attempt": uuid.uuid4().hex,
        },
    )


def finish_client_op(
    state_dir: Path | str,
    scope: str,
    op_id: str,
    status: str = "done",
    fate: str = "",
    result_rev: int = 0,
    result_seq: int = 0,
    result_json: str = "{}",
    expires_at: float | None = None,
) -> dict:
    payload: dict = {
        "scope": scope,
        "op_id": op_id,
        "status": status,
        "fate": fate,
        "result_rev": result_rev,
        "result_seq": result_seq,
        "result_json": result_json,
    }
    if expires_at is not None:
        payload["expires_at"] = expires_at
    return call(state_dir, "client_op.finish", payload)


def read_client_op(state_dir: Path | str, scope: str, op_id: str) -> dict | None:
    res = call(state_dir, "table.get", {"table": "client_ops", "key": {"scope": scope, "op_id": op_id}})
    return res["row"] if res.get("found") else None


def delete_client_op(state_dir: Path | str, scope: str, op_id: str) -> int:
    return int(call(state_dir, "client_op.delete", {"scope": scope, "op_ids": [op_id]}).get("deleted", 0))


def list_client_ops(state_dir: Path | str, scope: str) -> list[dict]:
    return list_all(state_dir, "client_ops", where={"scope": scope})


def tx_batch(state_dir: Path | str, ops: list[dict]) -> dict:
    return call(state_dir, "tx.batch", {"ops": ops})
