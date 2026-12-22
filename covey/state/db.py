"""The state service's database (docs/state-service.md): SQLite WAL engine, schema migrations and cursor checks.

On a local disk, opens ``<state>/state/covey.sqlite`` in place with ``locking_mode=EXCLUSIVE``, ``journal_mode=WAL``,
``synchronous=FULL``, ``wal_autocheckpoint=0`` and ``mmap_size=0``. On a network disk, opens the host-local SQLite copy
with ``synchronous=NORMAL``, ``cache_size <= 128 MiB``, ``mmap_size=0`` and (Python 3.12+)
``SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE`` so closing never implicitly checkpoints unshipped WAL frames. Standard library and
covey/state only.
"""
from __future__ import annotations

import contextlib
import errno
import hashlib
import os
from pathlib import Path
import sqlite3
import time
import uuid

from covey.state import place, schema, version, wire

FULL, LOST, CORRUPT, NEWER, FENCED = 73, 75, 76, 77, 78
EXIT_CODES = {"lost": LOST, "corrupt": CORRUPT, "newer": NEWER, "full": FULL, "fenced": FENCED}
LOCK_WAIT = 10.0  # Seconds to wait for a process that just went (a kill, a handover) to let the lock go.
CACHE_KIB = (8 * 1024, 512 * 1024)  # Local-disk page cache bounds (KiB).
TIERED_CACHE_KIB = (8 * 1024, 128 * 1024)  # Network-backed local page cache bounds (<= 128 MiB).
CHECKPOINT_BYTES = 4 * 1024 * 1024
CHECKPOINT_SECONDS = 30.0
TRUNCATE_IDLE = 60.0
TRUNCATE_BYTES = 16 * 1024 * 1024
# Non-quiet writes to these tables (plus workflows rows whose entity_id starts with "page_op:") advance meta.last_delta_seq.
DELTA_TABLES = frozenset({"turns", "checkpoints", "topics", "questions"})
PAGE_OP_TERMINAL_STATES = ("done", "failed", "expired", "uncertain")
CLEANUP_BATCH = 5000
CLEANUP_MAX_BATCHES = 20
# SQLite's primary result codes (sqlite3.h) and, for a Python before 3.11 (no sqlite_errorcode), their messages' words.
CODE_KINDS = {10: "lost", 14: "lost", 11: "corrupt", 26: "corrupt", 13: "full", 5: "locked", 6: "locked"}
MESSAGE_KINDS = (
    ("disk I/O error", "lost"),
    ("unable to open database file", "lost"),
    ("malformed", "corrupt"),
    ("file is not a database", "corrupt"),
    ("database or disk is full", "full"),
    ("database is locked", "locked"),
)
ERRNO_KINDS = {errno.EIO: "lost", errno.ESTALE: "lost", errno.ENOSPC: "full", errno.EDQUOT: "full"}


class Fatal(Exception):
    """What the service does not go on after: ``kind`` (lost, corrupt, newer, full, fenced) and its exit ``code``."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind, self.code = kind, EXIT_CODES[kind]


class Locked(Exception):
    """Another process (on this machine or another) keeps the database."""


def kind_of(exc: BaseException) -> str | None:
    """What ``exc`` says of the database: lost, corrupt, full, locked, or None for an error of the request alone."""
    if isinstance(exc, sqlite3.Error):
        code = getattr(exc, "sqlite_errorcode", None)  # Python 3.11 and later.
        if code is not None:
            return CODE_KINDS.get(code & 0xFF)
        return next((kind for words, kind in MESSAGE_KINDS if words in str(exc)), None)
    if isinstance(exc, OSError):
        return ERRNO_KINDS.get(exc.errno)
    return None


def fatal(exc: BaseException) -> Fatal | None:
    kind = kind_of(exc)
    return Fatal(kind, f"{type(exc).__name__}: {exc}") if kind in EXIT_CODES else None


def check_cursor(req_gen: str, cur_gen: str, after_seq: int, min_seq: int) -> str:
    """Pure cursor validation for change-stream consumers (shared with formal verification).

    Returns ``"generation_changed"`` when ``req_gen != cur_gen``, ``"cursor_expired"`` when
    ``after_seq < min_seq - 1``, and ``"ok"`` otherwise.
    """
    if req_gen != cur_gen:
        return "generation_changed"
    if after_seq < min_seq - 1:
        return "cursor_expired"
    return "ok"


class Database:
    """The open database and its checkpointing; the database thread's alone."""

    def __init__(self, conn: sqlite3.Connection, path: Path, meta: dict[str, str], tiered: bool = False):
        self.conn, self.path, self.meta, self.tiered = conn, path, meta, tiered
        self.dirty = True  # Written since the last checkpoint: the migration's transaction, at first.
        self.wal_seen = 0  # The WAL's size at the last look.
        self.checkpointed_at = time.monotonic()
        self.checkpoint_seconds = None  # How long the last checkpoint took.

    @property
    def epoch(self) -> int:
        return int(self.meta["epoch"])

    @property
    def generation(self) -> str:
        return self.meta["generation"]

    @property
    def min_changes_seq(self) -> int:
        return int(self.meta.get("min_changes_seq", "1"))

    @property
    def last_delta_seq(self) -> int:
        return int(self.meta.get("last_delta_seq", "0"))

    def sizes(self) -> dict:
        found = {}
        for name, path in (("db_bytes", self.path), ("wal_bytes", Path(f"{self.path}-wal"))):
            try:
                found[name] = path.stat().st_size
            except FileNotFoundError:
                found[name] = 0
        return found

    def checkpoint(self, idle: float) -> str | None:
        """Local-disk checkpoint step (passive or truncate when idle); network-tiered databases checkpoint via wal_ship."""
        if self.tiered:
            return None
        if not self.dirty and self.wal_seen < TRUNCATE_BYTES:
            return None
        self.wal_seen = self.sizes()["wal_bytes"]
        if idle >= TRUNCATE_IDLE and self.wal_seen >= TRUNCATE_BYTES:
            mode = "TRUNCATE"
        elif self.dirty and (
            self.wal_seen >= CHECKPOINT_BYTES or time.monotonic() - self.checkpointed_at >= CHECKPOINT_SECONDS
        ):
            mode = "PASSIVE"
        else:
            return None
        started = time.monotonic()
        row = self.conn.execute(f"PRAGMA wal_checkpoint({mode})").fetchone()
        self.checkpointed_at = time.monotonic()
        self.checkpoint_seconds = self.checkpointed_at - started
        busy = row[0] if row else 1
        if busy == 0:
            self.dirty = False
            if mode == "TRUNCATE":
                self.wal_seen = 0
        return mode.lower()

    def latest_change_seq(self) -> int:
        row = self.conn.execute("SELECT COALESCE(MAX(seq), 0) FROM changes").fetchone()
        return int(row[0]) if row and row[0] is not None else 0

    def append_change(
        self,
        entity_type: str,
        entity_id: str,
        op: str,
        revision: int = 0,
        quiet: int = 0,
        payload_json: str = "{}",
    ) -> int:
        """Append one row into ``changes`` within the caller's active transaction and return its ``seq``.

        Non-quiet changes to pushable page-delta entities atomically advance ``meta.last_delta_seq`` in the same
        transaction so change-stream consumers can skip heartbeats and step frames without false cursor expiry.
        """
        cur = self.conn.execute(
            "INSERT INTO changes(entity_type, entity_id, op, revision, quiet, payload_json, ts) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (entity_type, entity_id, op, revision, quiet, payload_json, time.time()),
        )
        seq = int(cur.lastrowid)
        if not quiet and (
            entity_type in DELTA_TABLES
            or (entity_type == "workflows" and entity_id.startswith("page_op:"))
        ):
            val = str(seq)
            self.conn.execute("INSERT OR REPLACE INTO meta(k, v) VALUES ('last_delta_seq', ?)", (val,))
            self.meta["last_delta_seq"] = val
        return seq

    def reserve_card_seq(self, channel_id: str, card_id: str, field: str = "seq") -> dict:
        """Atomically increment ``seq`` or ``config_seq`` in ``card_sequences`` inside a short ``BEGIN IMMEDIATE`` (does not append to ``changes``)."""
        if field not in ("seq", "config_seq"):
            raise ValueError(f"unsupported sequence field: {field}")
        now = time.time()
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            row = self.conn.execute(
                "SELECT seq, config_seq FROM card_sequences WHERE channel_id = ? AND card_id = ?",
                (channel_id, card_id),
            ).fetchone()
            seq, config_seq = (int(row[0]), int(row[1])) if row else (0, 0)
            if field == "seq":
                seq += 1
            else:
                config_seq += 1
            self.conn.execute(
                "INSERT INTO card_sequences(channel_id, card_id, seq, config_seq, updated_at) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(channel_id, card_id) DO UPDATE SET seq = excluded.seq, "
                "config_seq = excluded.config_seq, updated_at = excluded.updated_at",
                (channel_id, card_id, seq, config_seq, now),
            )
            self.conn.execute("COMMIT")
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                self.conn.execute("ROLLBACK")
            raise
        self.dirty = True
        return {"channel_id": channel_id, "card_id": card_id, "seq": seq, "config_seq": config_seq}

    def read_changes_since(self, req_gen: str, after_seq: int, limit: int = wire.PAGE_ROWS) -> tuple[str, dict]:
        """Validate ``(req_gen, after_seq)`` with ``check_cursor`` and return paginated rows from ``changes``."""
        min_seq = self.min_changes_seq
        verdict = check_cursor(req_gen, self.generation, after_seq, min_seq)
        if verdict != "ok":
            return verdict, {"generation": self.generation, "min_changes_seq": min_seq}
        cap = max(1, min(int(limit), wire.PAGE_ROWS))
        raw_rows = self.conn.execute(
            "SELECT seq, entity_type, entity_id, op, revision, quiet, payload_json, ts "
            "FROM changes WHERE seq > ? ORDER BY seq ASC LIMIT ?",
            (after_seq, cap + 1),
        ).fetchall()
        items = [
            {
                "seq": int(r[0]),
                "entity_type": r[1],
                "entity_id": r[2],
                "op": r[3],
                "revision": int(r[4]),
                "quiet": int(r[5]),
                "payload_json": r[6],
                "ts": float(r[7]),
            }
            for r in raw_rows
        ]
        taken, more = wire.page(items, cap)
        return "ok", {
            "rows": taken,
            "more": more,
            "generation": self.generation,
            "min_changes_seq": min_seq,
            "latest_seq": self.latest_change_seq(),
            "last_delta_seq": self.last_delta_seq,
        }

    def cleanup_expired(
        self,
        cutoff: float,
        batch_size: int = CLEANUP_BATCH,
        max_batches: int = CLEANUP_MAX_BATCHES,
    ) -> dict[str, int]:
        """Delete rows older than ``cutoff`` from ``changes``, ``turn_steps`` and terminal ``page_op`` workflows.

        Expired ``turn_steps`` and terminal ``page_op`` rows are deleted directly by SQL without writing ``changes``
        rows (never deleting ``accepted`` or ``running`` ops). Trimming ``changes`` advances ``meta.min_changes_seq``
        monotonically inside the same transaction.
        """
        counts = {"changes": 0, "turn_steps": 0, "page_ops": 0}
        has_work = (
            self.conn.execute("SELECT 1 FROM changes WHERE ts < ? LIMIT 1", (cutoff,)).fetchone() is not None
            or self.conn.execute("SELECT 1 FROM turn_steps WHERE ts < ? LIMIT 1", (cutoff,)).fetchone() is not None
            or self.conn.execute(
                "SELECT 1 FROM workflows WHERE kind = 'page_op' "
                "AND state IN ('done', 'failed', 'expired', 'uncertain') AND updated_at < ? LIMIT 1",
                (cutoff,),
            ).fetchone() is not None
        )
        if not has_work:
            return counts
        for _ in range(max_batches):
            meta_before = dict(self.meta)
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                old_changes = self.conn.execute(
                    "SELECT seq FROM changes WHERE ts < ? ORDER BY ts ASC, seq ASC LIMIT ?",
                    (cutoff, batch_size),
                ).fetchall()
                c_del = 0
                if old_changes:
                    seqs = [int(r[0]) for r in old_changes]
                    placeholders = ",".join("?" for _ in seqs)
                    cur = self.conn.execute(f"DELETE FROM changes WHERE seq IN ({placeholders})", seqs)
                    c_del = max(0, int(cur.rowcount))
                    # Advance the watermark to the smallest seq still present, not to the deleted ceiling: rows are
                    # selected by ``ts`` while cursors are ordered by ``seq``, and a ts/seq inversion (clock step or
                    # imported history) can leave a small-seq live row above a deleted large-seq one.
                    remaining_min = self.conn.execute("SELECT MIN(seq) FROM changes").fetchone()[0]
                    if remaining_min is not None:
                        new_min = max(self.min_changes_seq, int(remaining_min))
                    else:
                        new_min = max(self.min_changes_seq, max(seqs) + 1)
                    if new_min != self.min_changes_seq:
                        val = str(new_min)
                        self.conn.execute(
                            "INSERT OR REPLACE INTO meta(k, v) VALUES ('min_changes_seq', ?)",
                            (val,),
                        )
                        self.meta["min_changes_seq"] = val

                s_cur = self.conn.execute(
                    "DELETE FROM turn_steps WHERE rowid IN ("
                    "SELECT rowid FROM turn_steps WHERE ts < ? ORDER BY ts ASC LIMIT ?)",
                    (cutoff, batch_size),
                )
                s_del = max(0, int(s_cur.rowcount))

                p_cur = self.conn.execute(
                    "DELETE FROM workflows WHERE rowid IN ("
                    "SELECT rowid FROM workflows WHERE kind = 'page_op' "
                    "AND state IN ('done', 'failed', 'expired', 'uncertain') "
                    "AND updated_at < ? ORDER BY updated_at ASC LIMIT ?)",
                    (cutoff, batch_size),
                )
                p_del = max(0, int(p_cur.rowcount))

                if c_del or s_del or p_del:
                    self.conn.execute("COMMIT")
                    self.dirty = True
                else:
                    self.conn.execute("ROLLBACK")
            except BaseException:
                with contextlib.suppress(sqlite3.Error):
                    self.conn.execute("ROLLBACK")
                self.meta.clear()
                self.meta.update(meta_before)
                raise
            counts["changes"] += c_del
            counts["turn_steps"] += s_del
            counts["page_ops"] += p_del
            if c_del < batch_size and s_del < batch_size and p_del < batch_size:
                break
        return counts

    def copy_to(self, tmp: Path) -> dict:
        """Copy the database as of now into ``tmp`` (``sqlite3.backup()``): the part of a backup that needs the open
        connection, so the database thread's; ``seal_backup`` checks, hashes and moves the copy into place elsewhere."""
        tmp.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with contextlib.suppress(FileNotFoundError):
            tmp.unlink()
        dst = sqlite3.connect(str(tmp), timeout=0)
        try:
            self.conn.backup(dst)
            dst.commit()
        except BaseException:
            dst.close()
            with contextlib.suppress(OSError):
                tmp.unlink()
            raise
        dst.close()
        return {"epoch": self.epoch, "generation": self.generation}

    def close(self) -> None:
        """Close the connection without an unconditional PASSIVE checkpoint so unshipped WAL frames stay intact."""
        self.conn.close()


def backup_temp(dest: Path) -> Path:
    """Where a backup to ``dest`` is copied first: beside it, hidden, this one backup's. Not named by the process: two
    clients backing up to the same ``dest`` at once are served by the one service, and each would unlink the other's
    copy under it."""
    return dest.with_name(f".{dest.name}.{uuid.uuid4().hex[:12]}.tmp")


def seal_backup(tmp: Path, dest: Path) -> dict:
    """Check the copy at ``tmp`` (``PRAGMA integrity_check``), hash it and move it to ``dest``; a copy that fails is
    removed. Needs no database connection: the service runs it off its database thread."""
    try:
        with contextlib.closing(sqlite3.connect(str(tmp), timeout=0)) as check:
            if check.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise RuntimeError("backup integrity_check failed")
        os.chmod(tmp, 0o600)
        digest = hashlib.sha256()
        with open(tmp, "rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        size = tmp.stat().st_size
        os.replace(tmp, dest)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise
    place.fsync_dir(dest.parent)
    return {"path": str(dest), "sha256": digest.hexdigest(), "bytes": size}


def migrate(conn: sqlite3.Connection) -> dict[str, str]:
    """Bring the tables up to version.SCHEMA_VERSION, count this start in ``epoch`` and give a new database its
    ``generation``, in one transaction (its write takes the exclusive lock); the meta rows. Fatal ``newer`` when the
    tables are newer than this code: nothing is written."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        made = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'meta'").fetchone()
        meta = dict(conn.execute("SELECT k, v FROM meta").fetchall()) if made else {}
        current = int(meta.get("schema_version", "0"))
        if current > version.SCHEMA_VERSION:
            raise Fatal("newer", f"the tables are version {current}, this code knows up to {version.SCHEMA_VERSION}")
        for number, statements in schema.MIGRATIONS:
            if number > current:
                for statement in statements:
                    conn.execute(statement)
        for statement in schema.ENSURE_INDEXES:
            conn.execute(statement)
        meta["schema_version"] = str(version.SCHEMA_VERSION)
        meta["epoch"] = str(int(meta.get("epoch", "0")) + 1)
        meta.setdefault("generation", uuid.uuid4().hex)
        meta.setdefault("min_changes_seq", "1")
        if "last_delta_seq" not in meta:
            row = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) FROM changes WHERE quiet = 0 AND "
                "(entity_type IN ('turns', 'checkpoints', 'topics', 'questions') "
                "OR (entity_type = 'workflows' AND SUBSTR(entity_id, 1, 8) = 'page_op:'))"
            ).fetchone()
            meta["last_delta_seq"] = str(int(row[0]) if row and row[0] is not None else 0)
        meta.setdefault("next_topic_number", "1")
        meta.setdefault("next_job_id", "1")
        meta.setdefault("next_page_op", "1")
        conn.executemany("INSERT OR REPLACE INTO meta(k, v) VALUES (?, ?)", sorted(meta.items()))
        conn.execute("COMMIT")
    except BaseException:
        with contextlib.suppress(sqlite3.Error):
            conn.execute("ROLLBACK")
        raise
    return meta


def open_database(
    state_folder: Path,
    wait: float = LOCK_WAIT,
    *,
    tiered: bool = False,
    skip_migrate: bool = False,
) -> Database:
    """Open ``<state_folder>/covey.sqlite`` exclusively in WAL mode with ``mmap_size=0`` and ``NO_CKPT_ON_CLOSE``."""
    path = Path(state_folder) / place.DATABASE
    deadline = time.monotonic() + wait
    while True:
        conn = None
        try:
            conn = sqlite3.connect(str(path), timeout=0, isolation_level=None, check_same_thread=False)
            no_ckpt = getattr(sqlite3, "SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE", None)
            if no_ckpt is not None and hasattr(conn, "setconfig"):
                conn.setconfig(no_ckpt, True)
            conn.execute("PRAGMA locking_mode=EXCLUSIVE")
            mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
            if str(mode).lower() != "wal":
                raise RuntimeError(f"journal_mode stayed {mode}")
            conn.execute("PRAGMA synchronous=NORMAL" if tiered else "PRAGMA synchronous=FULL")
            conn.execute("PRAGMA wal_autocheckpoint=0")
            conn.execute("PRAGMA mmap_size=0")
            low, high = TIERED_CACHE_KIB if tiered else CACHE_KIB
            conn.execute(f"PRAGMA cache_size=-{max(low, min(high, 2 * os.stat(path).st_size // 1024))}")
            if skip_migrate:
                meta = dict(conn.execute("SELECT k, v FROM meta").fetchall())
                current = int(meta.get("schema_version", "0"))
                if current > version.SCHEMA_VERSION:
                    raise Fatal("newer", f"the tables are version {current}, this code knows up to {version.SCHEMA_VERSION}")
            else:
                meta = migrate(conn)
            return Database(conn, path, meta, tiered=tiered)
        except sqlite3.Error as exc:
            if conn is not None:
                conn.close()
            if kind_of(exc) == "locked":
                if time.monotonic() < deadline:
                    time.sleep(0.05)
                    continue
                raise Locked(f"another process keeps {path}") from exc
            found = fatal(exc)
            if found is None:
                raise
            raise found from exc
        except BaseException:
            if conn is not None:
                conn.close()
            raise
