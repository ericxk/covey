"""The state service's database (docs/state-service.md): ``<state>/state/covey.sqlite`` on the state directory's disk,
opened by the service's one process alone and used by its one database thread.

``open_database`` sets, in this order: ``locking_mode=EXCLUSIVE`` (before anything reads, so that the WAL's index stays
in this process's memory and no ``-shm`` file is made on the network disk), ``journal_mode=WAL``, ``synchronous=FULL``
(a commit that was answered survives the machine losing power) and ``wal_autocheckpoint=0``: the service checkpoints in
small steps itself (``Database.checkpoint``), never a large one on the thread that answers. Its first write takes the
exclusive lock, which the NFS server keeps: a second process, here or on another machine, and a second connection of the
same process, get "database is locked". Transactions are ``BEGIN IMMEDIATE`` with ``isolation_level=None``: what every
Python from 3.10 has.

The tables come from MIGRATIONS, up to version.SCHEMA_VERSION and never down. Only ``meta`` so far: the tables' version,
the ``generation`` (new when a database is made) and the ``epoch`` (one more at each start). The records' mode is not
here: ``state/mode.json`` is its one source (place.py).

An error that says the file is no longer to be trusted ends the service with an exit code its launcher acts on
(``fatal``): the lock or the disk lost (EIO, a lease the NFS server took back: 75), the file damaged (76), tables newer
than this code (77), the disk full (73). It is never retried on the same connection, whose cache may be stale.
``immutable=1`` is no way to read a live database: it skips the WAL, where everything since the last checkpoint is."""
from __future__ import annotations

import contextlib
import errno
import os
from pathlib import Path
import sqlite3
import time
import uuid

from covey.state import place, version

LOST, CORRUPT, NEWER, FULL = 75, 76, 77, 73
EXIT_CODES = {"lost": LOST, "corrupt": CORRUPT, "newer": NEWER, "full": FULL}
LOCK_WAIT = 10.0  # Seconds to wait for a process that just went (a kill, a handover) to let the lock go.
CACHE_KIB = (8 * 1024, 512 * 1024)  # The page cache: twice the database, within these bounds.
CHECKPOINT_BYTES = 4 * 1024 * 1024
CHECKPOINT_SECONDS = 30.0
TRUNCATE_IDLE = 60.0
TRUNCATE_BYTES = 16 * 1024 * 1024
MIGRATIONS = (
    (1, ("CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT NOT NULL)",)),
)
# SQLite's primary result codes (sqlite3.h) and, for a Python before 3.11 (no sqlite_errorcode), their messages' words.
CODE_KINDS = {10: "lost", 14: "lost", 11: "corrupt", 26: "corrupt", 13: "full", 5: "locked", 6: "locked"}
MESSAGE_KINDS = (("disk I/O error", "lost"), ("unable to open database file", "lost"), ("malformed", "corrupt"),
                 ("file is not a database", "corrupt"), ("database or disk is full", "full"),
                 ("database is locked", "locked"))
ERRNO_KINDS = {errno.EIO: "lost", errno.ESTALE: "lost", errno.ENOSPC: "full", errno.EDQUOT: "full"}


class Fatal(Exception):
    """What the service does not go on after: ``kind`` (lost, corrupt, newer, full) and the exit ``code`` it means."""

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


class Database:
    """The open database and its checkpointing; the database thread's alone."""

    def __init__(self, conn: sqlite3.Connection, path: Path, meta: dict[str, str]):
        self.conn, self.path, self.meta = conn, path, meta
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

    def sizes(self) -> dict:
        found = {}
        for name, path in (("db_bytes", self.path), ("wal_bytes", Path(f"{self.path}-wal"))):
            try:
                found[name] = path.stat().st_size
            except FileNotFoundError:
                found[name] = 0
        return found

    def checkpoint(self, idle: float) -> str | None:
        """A step of checkpointing when one is due, and which: ``passive`` once the WAL holds CHECKPOINT_BYTES or
        CHECKPOINT_SECONDS passed since the last one with writes waiting (no reader to wait for: it copies them all, and
        the next write starts the WAL over), ``truncate`` after TRUNCATE_IDLE seconds without a request when the WAL
        file grew past TRUNCATE_BYTES (to give the disk back); None when none is."""
        if not self.dirty and self.wal_seen < TRUNCATE_BYTES:
            return None
        self.wal_seen = self.sizes()["wal_bytes"]
        if idle >= TRUNCATE_IDLE and self.wal_seen >= TRUNCATE_BYTES:
            mode = "TRUNCATE"
        elif self.dirty and (self.wal_seen >= CHECKPOINT_BYTES
                             or time.monotonic() - self.checkpointed_at >= CHECKPOINT_SECONDS):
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

    def close(self) -> None:
        """Checkpoint what is left and close; the lock goes with the connection."""
        with contextlib.suppress(sqlite3.Error):
            self.conn.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
        self.conn.close()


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
        for number, statements in MIGRATIONS:
            if number > current:
                for statement in statements:
                    conn.execute(statement)
        meta["schema_version"] = str(version.SCHEMA_VERSION)
        meta["epoch"] = str(int(meta.get("epoch", "0")) + 1)
        meta.setdefault("generation", uuid.uuid4().hex)
        conn.executemany("INSERT OR REPLACE INTO meta(k, v) VALUES (?, ?)", sorted(meta.items()))
        conn.execute("COMMIT")
    except BaseException:
        with contextlib.suppress(sqlite3.Error):
            conn.execute("ROLLBACK")
        raise
    return meta


def open_database(state_folder: Path, wait: float = LOCK_WAIT) -> Database:
    """The database of ``state_folder``, made when missing, opened as the module says and migrated. Waits up to ``wait``
    seconds while another process keeps it, then Locked; Fatal for a lost lock, a damaged file, newer tables or a full
    disk."""
    path = state_folder / place.DATABASE
    deadline = time.monotonic() + wait
    while True:
        conn = None
        try:
            conn = sqlite3.connect(str(path), timeout=0, isolation_level=None, check_same_thread=False)
            conn.execute("PRAGMA locking_mode=EXCLUSIVE")
            mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
            if str(mode).lower() != "wal":
                raise RuntimeError(f"journal_mode stayed {mode}")
            conn.execute("PRAGMA synchronous=FULL")
            conn.execute("PRAGMA wal_autocheckpoint=0")
            low, high = CACHE_KIB
            conn.execute(f"PRAGMA cache_size=-{max(low, min(high, 2 * os.stat(path).st_size // 1024))}")
            return Database(conn, path, migrate(conn))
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
