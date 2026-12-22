"""Whitelisted short-transaction CRUD and atomic batch RPCs across all 24 state tables.

Every table name, column name, filter operator and sort key is validated against static metadata derived from
``covey.state.schema`` so callers never supply raw SQL. Standard library and ``covey.state`` only; reads no environment.
"""
from __future__ import annotations

import contextlib
from dataclasses import dataclass
import json
import math
import sqlite3
import time

from covey.state import db, schema, wire

SYSTEM_META_KEYS = frozenset({"schema_version", "epoch", "generation", "min_changes_seq", "last_delta_seq"})
# Counters that hand out numbers: a crash may leave a gap, never a repeat, so they only move forward (``meta.next_seq``
# hands one out, ``meta.raise_seq`` lifts the floor); a plain write could set one back.
SEQ_META_KEYS = frozenset({"next_topic_number", "next_job_id", "next_page_op"})
# client_ops holds idempotency claims (claim, then finish) and the web inbox ledger: written only by the client_op.* ops,
# which keep a claim's request hash and lifecycle, never by a generic row write.
LEDGER_SCOPES = frozenset({"web_op"})
# A transaction's answer goes back in one frame: one that would not fit is rolled back before it commits, so a caller
# never sees too_large for a write that happened.
RESULT_BUDGET = wire.MAX_FRAME - 64 * 1024
# SQLite keeps signed 64-bit integers: a larger one fails while binding, as an internal error instead of a bad request.
INT64 = 2**63
# The counters stay where a JSON reader keeps them exact (the web page's numbers are doubles). A row's revision and a
# card's sequence start under it too: each later write adds one, and one that started near INT64 would run past it, so
# that every write of that row failed from then on.
SEQ_LIMIT = 2**53
# Values one statement binds. SQLite takes 32766 as it comes and some builds more: under both, a list too long is refused
# alike on every host.
PARAMS_MAX = 32_000


class OpError(Exception):
    """Typed domain/protocol error surfaced to ``server.RpcError``."""

    def __init__(self, code: str, message: str, detail: dict | None = None):
        super().__init__(message)
        self.code, self.message, self.detail = code, message, detail


@dataclass(frozen=True)
class TableSpec:
    """Static whitelist metadata for one SQLite table in ``covey.state.schema``."""

    name: str
    pk: tuple[str, ...]
    columns: tuple[str, ...]
    has_revision: bool = True
    has_updated_at: bool = True
    append_changes: bool = True
    default_order: tuple[str, ...] = ()

    @property
    def column_set(self) -> frozenset[str]:
        return frozenset(self.columns)


TABLE_SPECS: dict[str, TableSpec] = {
    "meta": TableSpec(
        "meta", ("k",), ("k", "v"), has_revision=False, has_updated_at=False, append_changes=False, default_order=("k",)
    ),
    "changes": TableSpec(
        "changes",
        ("seq",),
        ("seq", "entity_type", "entity_id", "op", "revision", "quiet", "payload_json", "ts"),
        has_revision=False,
        has_updated_at=False,
        append_changes=False,
        default_order=("seq",),
    ),
    "client_ops": TableSpec(
        "client_ops",
        ("scope", "op_id"),
        (
            "scope", "op_id", "req_hash", "status", "holder_pid", "holder_start", "holder_boot",
            "fate", "result_rev", "result_seq", "result_json", "created_at", "expires_at", "attempt",
        ),
        has_revision=False,
        has_updated_at=False,
        append_changes=False,
        default_order=("scope", "op_id"),
    ),
    "kv_settings": TableSpec(
        "kv_settings",
        ("namespace", "key"),
        ("namespace", "key", "value_json", "schema_version", "revision", "updated_at"),
        default_order=("namespace", "key"),
    ),
    "topics": TableSpec(
        "topics",
        ("topic_id",),
        (
            "topic_id", "topic_number", "workspace_id", "legacy_chat_id", "title", "slug", "gist_json",
            "harness_id", "binding_revision", "workdir", "home_start", "project_id", "project_role",
            "delivery_mode", "branch_json", "retired", "answer_only", "extra_json", "revision",
            "started_at", "updated_at",
        ),
        default_order=("topic_id",),
    ),
    "topic_desk": TableSpec(
        "topic_desk",
        ("topic_id",),
        (
            "topic_id", "desk_state", "closed_at", "reopened_at", "unseen_mark_at", "unseen_mark_job_id",
            "unseen_cleared_at", "custody", "custody_by", "custody_at", "seen_at", "revision", "updated_at",
        ),
        default_order=("topic_id",),
    ),
    "topic_pins": TableSpec(
        "topic_pins",
        ("chat_id", "topic_id"),
        ("chat_id", "topic_id", "pinned_at", "revision"),
        has_updated_at=False,
        default_order=("chat_id", "pinned_at", "topic_id"),
    ),
    "turns": TableSpec(
        "turns",
        ("job_key",),
        (
            "job_key", "job_id", "topic_id", "legacy_chat_id", "request_id", "status", "execution_status",
            "backend", "model", "effort", "session_id", "retry_of", "merged_into_job_id", "track",
            "track_seq", "parallel_with_json", "live_state_json", "trace_summary_json", "trace_path",
            "tool_step_count", "outbox_state", "outbox_attempts", "outbox_next_at", "delivery_ok",
            "question_delivery_ok", "paused_question_raw_json", "final_text", "policy_guard_finalized",
            "timings_json", "payload_json", "archived_month", "revision", "created_at", "updated_at",
        ),
        default_order=("job_key",),
    ),
    "turn_steps": TableSpec(
        "turn_steps",
        ("job_key", "step_seq"),
        ("job_key", "step_seq", "kind", "status", "stopped", "payload_json", "ts"),
        has_revision=False,
        has_updated_at=False,
        default_order=("job_key", "step_seq"),
    ),
    "verified_results": TableSpec(
        "verified_results",
        ("record_kind", "lookup_key"),
        ("record_kind", "lookup_key", "job_key", "run_id", "generation", "state", "raw_json", "updated_at"),
        has_revision=False,
        default_order=("record_kind", "lookup_key"),
    ),
    "checkpoints": TableSpec(
        "checkpoints",
        ("job_key",),
        ("job_key", "topic_id", "phase", "next_step", "requires_user", "payload_json", "revision", "updated_at"),
        default_order=("job_key",),
    ),
    "questions": TableSpec(
        "questions",
        ("token",),
        (
            "token", "topic_id", "legacy_chat_id", "job_id", "job_key", "request_id", "request_id_json",
            "status", "kind", "blocking", "origin", "delivery_state", "continuation_job_id",
            "live_question_proof_raw_json", "questions_json", "answers_json", "triage_json",
            "auto_advance_json", "payload_json", "revision", "created_at", "updated_at",
        ),
        default_order=("token",),
    ),
    "interactions": TableSpec(
        "interactions",
        ("kind", "token"),
        ("kind", "token", "topic_id", "job_key", "status", "payload_json", "revision", "created_at", "updated_at"),
        default_order=("kind", "token"),
    ),
    "projects": TableSpec(
        "projects",
        ("project_id",),
        (
            "project_id", "name", "mode", "state", "state_reason", "legacy_chat_id", "lead_topic_id",
            "threads_json", "joined_json", "config_json", "revision", "created_at", "updated_at",
        ),
        default_order=("project_id",),
    ),
    "project_items": TableSpec(
        "project_items",
        ("project_id", "kind", "item_id"),
        ("project_id", "kind", "item_id", "status", "payload_json", "revision", "created_at", "updated_at"),
        default_order=("project_id", "kind", "item_id"),
    ),
    "memories": TableSpec(
        "memories",
        ("entry_id",),
        (
            "entry_id", "short_code", "scope", "scope_id", "kind", "status", "by_who", "title", "body",
            "repos_json", "usage_count", "last_used_at", "meta_json", "revision", "created_at", "updated_at",
        ),
        default_order=("entry_id",),
    ),
    "memory_codes": TableSpec(
        "memory_codes",
        ("short_code",),
        ("short_code", "ref"),
        has_revision=False,
        has_updated_at=False,
        default_order=("short_code",),
    ),
    "memory_aliases": TableSpec(
        "memory_aliases",
        ("old_ref",),
        ("old_ref", "ref"),
        has_revision=False,
        has_updated_at=False,
        default_order=("old_ref",),
    ),
    "timers": TableSpec(
        "timers",
        ("kind", "timer_key"),
        ("kind", "timer_key", "topic_id", "state", "next_due_at", "payload_json", "revision", "updated_at"),
        default_order=("kind", "timer_key"),
    ),
    "workflows": TableSpec(
        "workflows",
        ("kind", "wf_id"),
        ("kind", "wf_id", "topic_id", "job_key", "state", "payload_json", "revision", "created_at", "updated_at"),
        default_order=("kind", "wf_id"),
    ),
    "accounts_runtime": TableSpec(
        "accounts_runtime",
        ("kind", "item_key"),
        ("kind", "item_key", "payload_json", "revision", "updated_at"),
        default_order=("kind", "item_key"),
    ),
    "channel_bindings": TableSpec(
        "channel_bindings",
        ("id",),
        (
            "id", "channel_id", "binding_kind", "entity_type", "entity_id", "chat_id", "thread_id",
            "root_message_id", "message_id", "card_id", "applink", "state", "extra_json", "created_at",
            "updated_at",
        ),
        has_revision=False,
        default_order=("id",),
    ),
    "card_sequences": TableSpec(
        "card_sequences",
        ("channel_id", "card_id"),
        ("channel_id", "card_id", "seq", "config_seq", "updated_at"),
        has_revision=False,
        append_changes=False,
        default_order=("channel_id", "card_id"),
    ),
    "topic_aliases": TableSpec(
        "topic_aliases",
        ("alias_hash",),
        ("alias_hash", "channel_id", "chat_id", "identifier", "topic_id", "routes_to", "updated_at"),
        has_revision=False,
        default_order=("alias_hash",),
    ),
}

_COMPARE_OPS = {"eq": "=", "ne": "<>", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}


def spec_for(table) -> TableSpec:
    """Resolve ``table`` against ``TABLE_SPECS`` or raise ``OpError('bad_request', ...)``."""
    if not isinstance(table, str) or table not in TABLE_SPECS:
        raise OpError("bad_request", f"unknown state table: {table!r}")
    return TABLE_SPECS[table]


def _storable(value) -> bool:
    """A value SQLite binds as the database keeps it: text, a bool, a 64-bit integer, a finite float or NULL. Anything
    else (an object, a list, an integer past 64 bits) would fail at the bind as an internal error, not a bad request."""
    return (value is None or isinstance(value, (str, bool)) or (isinstance(value, int) and -INT64 <= value < INT64)
            or (isinstance(value, float) and math.isfinite(value)))


def _check_param_count(params: list, what: str) -> None:
    if len(params) > PARAMS_MAX:
        raise OpError("bad_request", f"{what} takes at most {PARAMS_MAX} values at once (got {len(params)})")


def _build_where(spec: TableSpec, where: dict | None) -> tuple[str, list]:
    if not where:
        return "", []
    if not isinstance(where, dict):
        raise OpError("bad_request", "where must be an object")
    allowed = spec.column_set
    clauses: list[str] = []
    params: list = []
    for col, cond in where.items():
        if col not in allowed:
            raise OpError("bad_request", f"unknown column {col!r} on table {spec.name}")
        if cond is None:
            clauses.append(f"{col} IS NULL")
            continue
        if isinstance(cond, dict):
            if not cond:
                raise OpError("bad_request", f"empty operator dict for {spec.name}.{col}")
            for op_name, val in cond.items():
                if op_name in _COMPARE_OPS:
                    clauses.append(f"{col} {_COMPARE_OPS[op_name]} ?")
                    params.append(val)
                elif op_name == "in":
                    if not isinstance(val, list):
                        raise OpError("bad_request", f"'in' filter on {spec.name}.{col} must be a list")
                    if not val:
                        clauses.append("1 = 0")
                    else:
                        placeholders = ",".join("?" for _ in val)
                        clauses.append(f"{col} IN ({placeholders})")
                        params.extend(val)
                elif op_name == "prefix":
                    if not isinstance(val, str):
                        raise OpError("bad_request", f"'prefix' filter on {spec.name}.{col} must be a string")
                    clauses.append(f"{col} LIKE ? ESCAPE '\\'")
                    params.append(val.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
                elif op_name == "is_null":
                    clauses.append(f"{col} IS NULL" if val else f"{col} IS NOT NULL")
                else:
                    raise OpError("bad_request", f"unsupported filter operator {op_name!r} on {spec.name}.{col}")
            continue
        clauses.append(f"{col} = ?")
        params.append(cond)
    if not all(_storable(value) for value in params):
        raise OpError("bad_request", f"filter values on {spec.name} take text or a number the database keeps")
    _check_param_count(params, f"a filter on {spec.name}")
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", params


def _build_order(spec: TableSpec, order_by) -> str:
    if not order_by:
        cols = spec.default_order or spec.pk
        return " ORDER BY " + ", ".join(f"{col} ASC" for col in cols)
    items = [order_by] if isinstance(order_by, str) else order_by
    if not isinstance(items, list):
        raise OpError("bad_request", "order_by must be a string or list of strings")
    allowed = spec.column_set
    parts: list[str] = []
    for item in items:
        if not isinstance(item, str) or not item.strip():
            raise OpError("bad_request", f"invalid order_by entry: {item!r}")
        tokens = item.strip().split()
        col = tokens[0]
        direction = tokens[1].upper() if len(tokens) == 2 else "ASC"
        if len(tokens) > 2 or col not in allowed or direction not in ("ASC", "DESC"):
            raise OpError("bad_request", f"invalid order_by clause {item!r} for table {spec.name}")
        parts.append(f"{col} {direction}")
    return " ORDER BY " + ", ".join(parts) if parts else ""


def _row_dict(columns: tuple[str, ...], raw: tuple) -> dict:
    return dict(zip(columns, raw))


def table_get(database: db.Database, args: dict) -> dict:
    """Fetch a single row by primary key from any whitelisted table."""
    spec = spec_for(args.get("table"))
    key = args.get("key")
    columns_mode = args.get("columns", "full")
    if columns_mode not in ("full", "summary"):
        raise OpError("bad_request", f"invalid columns mode: {columns_mode!r}")
    if not isinstance(key, dict):
        raise OpError("bad_request", f"table.get on {spec.name} requires key dict")
    missing = [col for col in spec.pk if col not in key]
    if missing:
        raise OpError("bad_request", f"table.get on {spec.name} missing pk columns: {missing}")
    where_sql = " AND ".join(f"{col} = ?" for col in spec.pk)
    params = [key[col] for col in spec.pk]
    if not all(_storable(value) for value in params):
        raise OpError("bad_request", f"table.get on {spec.name} key takes text or a number the database keeps")
    cols_sql = ", ".join(spec.columns)
    raw = database.conn.execute(f"SELECT {cols_sql} FROM {spec.name} WHERE {where_sql}", params).fetchone()
    if raw is None:
        return {"found": False, "row": None}
    row = schema.project_row(spec.name, _row_dict(spec.columns, raw), columns_mode)
    return {"found": True, "row": row}


def table_list(database: db.Database, args: dict) -> dict:
    """Paginated filtered query across any whitelisted table respecting ``wire.page`` frame limits."""
    spec = spec_for(args.get("table"))
    columns_mode = args.get("columns", "full")
    if columns_mode not in ("full", "summary"):
        raise OpError("bad_request", f"invalid columns mode: {columns_mode!r}")
    raw_limit = args.get("limit", wire.PAGE_ROWS)
    raw_offset = args.get("offset", 0)
    if not isinstance(raw_limit, int) or isinstance(raw_limit, bool) or raw_limit <= 0:
        raise OpError("bad_request", "limit must be a positive integer")
    if not isinstance(raw_offset, int) or isinstance(raw_offset, bool) or not 0 <= raw_offset < INT64:
        raise OpError("bad_request", "offset must be a non-negative 64-bit integer")
    limit = min(raw_limit, wire.PAGE_ROWS)
    where_sql, params = _build_where(spec, args.get("where"))
    order_sql = _build_order(spec, args.get("order_by"))
    cols_sql = ", ".join(spec.columns)
    raw_rows = database.conn.execute(
        f"SELECT {cols_sql} FROM {spec.name}{where_sql}{order_sql} LIMIT ? OFFSET ?",
        [*params, limit + 1, raw_offset],
    ).fetchall()
    projected = [schema.project_row(spec.name, _row_dict(spec.columns, row), columns_mode) for row in raw_rows]
    taken, more = wire.page(projected, limit)
    return {"rows": taken, "more": more, "next_offset": raw_offset + len(taken)}


def table_count(database: db.Database, args: dict) -> dict:
    """Count rows matching ``where`` in any whitelisted table."""
    spec = spec_for(args.get("table"))
    where_sql, params = _build_where(spec, args.get("where"))
    row = database.conn.execute(f"SELECT COUNT(*) FROM {spec.name}{where_sql}", params).fetchone()
    return {"count": int(row[0]) if row else 0}


def _run_in_tx(database: db.Database, work):
    """Run ``work()`` inside a single ``BEGIN IMMEDIATE ... COMMIT`` transaction and return its output.

    The in-memory ``meta`` mirror (what ``status`` reports) is put back as it was when the transaction rolls back, and
    an answer that would not fit in one frame rolls the transaction back (``too_large``) rather than commit a write
    whose caller only ever hears of a failure."""
    conn = database.conn
    meta_before = dict(database.meta)
    conn.execute("BEGIN IMMEDIATE")
    try:
        out = work()
        size = len(json.dumps(out[0], ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        if size > RESULT_BUDGET:
            raise OpError("too_large", f"the answer would be {size} bytes, over {RESULT_BUDGET}: nothing was written")
        conn.execute("COMMIT")
        return out
    except BaseException:
        with contextlib.suppress(sqlite3.Error):
            conn.execute("ROLLBACK")
        database.meta.clear()
        database.meta.update(meta_before)
        raise


def _raise_card_seq_in_tx(conn: sqlite3.Connection, card_seq: dict, now: float) -> None:
    channel_id = str(card_seq.get("channel_id") or "feishu")
    card_id = str(card_seq.get("card_id") or "")
    if not card_id:
        return
    seq = _int_arg(card_seq, "seq")
    cfg = _int_arg(card_seq, "config_seq")
    if max(seq, cfg) >= SEQ_LIMIT:
        raise OpError("bad_request", f"a card's seq and config_seq must be under {SEQ_LIMIT}")
    if seq <= 0 and cfg <= 0:
        return
    conn.execute(
        "INSERT INTO card_sequences(channel_id, card_id, seq, config_seq, updated_at) "
        "VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT(channel_id, card_id) DO UPDATE SET "
        "seq = MAX(card_sequences.seq, excluded.seq), "
        "config_seq = MAX(card_sequences.config_seq, excluded.config_seq), "
        "updated_at = MAX(card_sequences.updated_at, excluded.updated_at)",
        (channel_id, card_id, max(0, seq), max(0, cfg), now),
    )


def _upsert_row_in_tx(database: db.Database, args: dict) -> tuple[dict, int]:
    spec = spec_for(args.get("table"))
    if spec.name == "changes":
        raise OpError("bad_request", "changes table is append-only via domain writes")
    if spec.name == "client_ops":
        raise OpError("bad_request", "client_ops is written only through client_op.claim/finish/put")
    if spec.name == "channel_bindings":
        return _channel_upsert_in_tx(database, args)
    raw_row = args.get("row")
    if not isinstance(raw_row, dict):
        raise OpError("bad_request", f"table.upsert on {spec.name} requires row object")
    row = dict(raw_row)
    allowed = spec.column_set
    unknown = [col for col in row if col not in allowed]
    if unknown:
        raise OpError("bad_request", f"unknown columns on {spec.name}: {unknown}")
    # NULL is no key: SQLite takes it in a TEXT PRIMARY KEY, any number of times, and no key finds those rows again.
    missing_pk = [col for col in spec.pk if row.get(col) is None]
    if missing_pk:
        raise OpError("bad_request", f"table.upsert on {spec.name} missing pk columns: {missing_pk}")
    if spec.name == "meta" and str(row["k"]) in SYSTEM_META_KEYS | SEQ_META_KEYS:
        raise OpError("bad_request", f"meta key {row['k']!r} cannot be overwritten via table.upsert")
    unstorable = [col for col, value in row.items() if not _storable(value)]
    unstorable += [col for col in ("revision", "updated_at") if isinstance(row.get(col), str)]
    if isinstance(row.get("revision"), float) and not -INT64 <= row["revision"] < INT64:  # Kept as int(revision).
        unstorable.append("revision")
    if unstorable:
        raise OpError("bad_request", f"{spec.name} columns {unstorable} take text or a number the database keeps")

    expect_rev = args.get("expect_rev")
    if expect_rev is not None and (not isinstance(expect_rev, int) or isinstance(expect_rev, bool) or expect_rev < 0):
        raise OpError("bad_request", "expect_rev must be a non-negative integer")
    preserve_updated_at = bool(args.get("preserve_updated_at", False))
    preserve_revision = bool(args.get("preserve_revision", False))
    quiet = 1 if args.get("quiet") else 0
    want_change = spec.append_changes if args.get("append_change") is None else bool(args.get("append_change")) and spec.append_changes

    conn = database.conn
    pk_where = " AND ".join(f"{col} = ?" for col in spec.pk)
    pk_params = [row[col] for col in spec.pk]
    # A row naming only its key columns says nothing to change: it is insert-if-absent, and when the row is already
    # there nothing happens (no revision, no change), rather than a revision that the row never gets.
    key_only = not any(col not in spec.pk and col not in ("revision", "updated_at") for col in row)
    if key_only and conn.execute(f"SELECT 1 FROM {spec.name} WHERE {pk_where}", pk_params).fetchone() is not None:
        if expect_rev is not None:
            raise OpError("bad_request", f"expect_rev needs columns to write on {spec.name}")
        rev_row = conn.execute(f"SELECT revision FROM {spec.name} WHERE {pk_where}", pk_params).fetchone() if spec.has_revision else None
        return {"table": spec.name, "revision": int(rev_row[0]) if rev_row else 0, "seq": 0, "inserted": False}, 0
    existing_rev: int | None = None
    existing_updated_at: float | None = None
    if spec.has_revision or (preserve_updated_at and spec.has_updated_at):
        probe_cols = []
        if spec.has_revision:
            probe_cols.append("revision")
        if spec.has_updated_at:
            probe_cols.append("updated_at")
        found = conn.execute(f"SELECT {', '.join(probe_cols)} FROM {spec.name} WHERE {pk_where}", pk_params).fetchone()
        if found is not None:
            idx = 0
            if spec.has_revision:
                existing_rev = int(found[idx])
                idx += 1
            if spec.has_updated_at:
                existing_updated_at = float(found[idx])

    if expect_rev is not None:
        if not spec.has_revision:
            raise OpError("bad_request", f"table {spec.name} does not track revision")
        actual_rev = existing_rev or 0
        if actual_rev != expect_rev:
            raise OpError(
                "conflict",
                f"revision mismatch on {spec.name}: expected {expect_rev}, got {actual_rev}",
                detail={"table": spec.name, "expected": expect_rev, "actual": actual_rev},
            )

    now = time.time()
    next_rev = 0
    if spec.has_revision:
        if existing_rev is None:
            next_rev = max(1, int(row.get("revision") or 1))
            if next_rev >= SEQ_LIMIT:
                raise OpError("bad_request", f"a new row's revision on {spec.name} must be under {SEQ_LIMIT}")
        elif preserve_revision:
            next_rev = existing_rev
        else:
            next_rev = existing_rev + 1
        row["revision"] = next_rev
    if spec.has_updated_at:
        if preserve_updated_at and existing_updated_at is not None:
            row["updated_at"] = existing_updated_at
        elif "updated_at" not in row or row["updated_at"] is None:
            row["updated_at"] = now

    if spec.name == "card_sequences":
        _raise_card_seq_in_tx(conn, row, now)
        return {"table": spec.name, "revision": 0, "seq": 0}, 0

    cols = list(row.keys())
    placeholders = ", ".join("?" for _ in cols)
    non_pk = [col for col in cols if col not in spec.pk]
    if non_pk:
        update_sql = ", ".join(f"{col} = excluded.{col}" for col in non_pk)
        sql = (
            f"INSERT INTO {spec.name}({', '.join(cols)}) VALUES ({placeholders}) "
            f"ON CONFLICT({', '.join(spec.pk)}) DO UPDATE SET {update_sql}"
        )
    else:
        # Only the key, and the row is not there (key_only above): a plain insert, so a table whose other columns may
        # not be empty refuses it instead of an OR IGNORE that skips the row and still logs a change.
        sql = f"INSERT INTO {spec.name}({', '.join(cols)}) VALUES ({placeholders})"

    try:
        conn.execute(sql, [row[col] for col in cols])
    except sqlite3.IntegrityError as exc:
        code = "bad_request" if "NOT NULL" in str(exc) else "conflict"
        raise OpError(code, f"constraint failed on {spec.name}: {exc}") from None

    card_seq = args.get("card_seq")
    if isinstance(card_seq, dict):
        _raise_card_seq_in_tx(conn, card_seq, now)

    seq = 0
    if want_change:
        entity_id = ":".join(str(row[col]) for col in spec.pk)
        seq = database.append_change(spec.name, entity_id, "upsert", next_rev, quiet)
    if spec.name == "meta":
        database.meta[str(row["k"])] = str(row["v"])
    return {"table": spec.name, "revision": next_rev, "seq": seq, **({"inserted": True} if key_only else {})}, seq


def _non_empty_filter(value, what: str, spec: TableSpec) -> dict:
    if not isinstance(value, dict):
        raise OpError("bad_request", f"table.delete {what} on {spec.name} must be an object")
    if not value:
        raise OpError("bad_request", f"table.delete {what} on {spec.name} must name at least one column")
    return dict(value)


def _delete_rows_in_tx(database: db.Database, args: dict) -> tuple[dict, int]:
    spec = spec_for(args.get("table"))
    if spec.name in ("changes", "meta", "card_sequences", "client_ops"):
        # card_sequences only rise (a deleted row would hand out its numbers again); client_ops go through
        # client_op.delete, which keeps a live claim from being dropped by a broad filter.
        raise OpError("bad_request", f"table.delete is not allowed on {spec.name}")
    key = args.get("key")
    where = args.get("where")
    if (key is None) == (where is None):
        raise OpError("bad_request", f"table.delete on {spec.name} requires exactly one of key or where")
    filter_map = _non_empty_filter(key, "key", spec) if key is not None else _non_empty_filter(where, "where", spec)
    if key is not None:
        # A key names one row: its key columns, each an exact value (an operator such as is_null would be a filter
        # that can match the whole table, and expect_rev checks only the first row found).
        if set(filter_map) != set(spec.pk):
            raise OpError("bad_request", f"table.delete key on {spec.name} takes exactly its key columns {list(spec.pk)}")
        if not all(isinstance(value, (str, int, float)) for value in filter_map.values()):
            raise OpError("bad_request", f"table.delete key on {spec.name} takes exact values, not operators")

    expect_rev = args.get("expect_rev")
    if expect_rev is not None:
        if not spec.has_revision or key is None:
            raise OpError("bad_request", "expect_rev on delete requires key and a revisioned table")
        if not isinstance(expect_rev, int) or isinstance(expect_rev, bool) or expect_rev < 0:
            raise OpError("bad_request", "expect_rev must be a non-negative integer")

    where_sql, params = _build_where(spec, filter_map)
    conn = database.conn
    pk_cols_sql = ", ".join(spec.pk)
    select_cols = f"{pk_cols_sql}, revision" if spec.has_revision else pk_cols_sql
    rows = conn.execute(f"SELECT {select_cols} FROM {spec.name}{where_sql}", params).fetchall()
    if expect_rev is not None:
        actual = int(rows[0][-1]) if rows else 0
        if actual != expect_rev:
            raise OpError(
                "conflict",
                f"revision mismatch on delete {spec.name}: expected {expect_rev}, got {actual}",
                detail={"table": spec.name, "expected": expect_rev, "actual": actual},
            )
    if not rows:
        return {"table": spec.name, "deleted": 0, "seq": 0}, 0
    conn.execute(f"DELETE FROM {spec.name}{where_sql}", params)
    quiet = 1 if args.get("quiet") else 0
    max_seq = 0
    if spec.append_changes:
        pk_count = len(spec.pk)
        for item in rows:
            entity_id = ":".join(str(item[i]) for i in range(pk_count))
            rev = int(item[-1]) if spec.has_revision else 0
            seq = database.append_change(spec.name, entity_id, "delete", rev, quiet)
            if seq > max_seq:
                max_seq = seq
    return {"table": spec.name, "deleted": len(rows), "seq": max_seq}, max_seq


def _channel_upsert_in_tx(database: db.Database, args: dict) -> tuple[dict, int]:
    raw_row = args.get("row")
    if not isinstance(raw_row, dict):
        raise OpError("bad_request", "channel.upsert requires row object")
    spec = TABLE_SPECS["channel_bindings"]
    row = dict(raw_row)
    unknown = [col for col in row if col not in spec.column_set]
    if unknown:
        raise OpError("bad_request", f"unknown columns on channel_bindings: {unknown}")
    unstorable = [col for col, value in row.items() if not _storable(value)]
    if unstorable:
        raise OpError("bad_request", f"channel_bindings columns {unstorable} take text or a number the database keeps")

    now = time.time()
    channel_id = str(row.setdefault("channel_id", "feishu"))
    binding_kind = str(row.get("binding_kind") or "")
    entity_type = str(row.get("entity_type") or "record")
    entity_id = str(row.get("entity_id") or "")
    message_id = str(row.get("message_id") or "")
    if not binding_kind or not entity_id:
        raise OpError("bad_request", "channel.upsert requires binding_kind and entity_id")
    row["channel_id"] = channel_id
    row["binding_kind"] = binding_kind
    row["entity_type"] = entity_type
    row["entity_id"] = entity_id
    row["message_id"] = message_id
    row.setdefault("created_at", now)
    row["updated_at"] = row.get("updated_at") if row.get("updated_at") is not None else now

    conn = database.conn
    existing_id: int | None = None
    if isinstance(row.get("id"), int) and not isinstance(row["id"], bool) and row["id"] > 0:
        found = conn.execute("SELECT id FROM channel_bindings WHERE id = ?", (row["id"],)).fetchone()
        if found is not None:
            existing_id = int(found[0])
    if existing_id is None and message_id:
        found = conn.execute(
            "SELECT id FROM channel_bindings WHERE channel_id = ? AND binding_kind = ? "
            "AND entity_type = ? AND entity_id = ? AND message_id = ?",
            (channel_id, binding_kind, entity_type, entity_id, message_id),
        ).fetchone()
        if found is not None:
            existing_id = int(found[0])
    elif existing_id is None and args.get("match_empty_msg", True):
        found = conn.execute(
            "SELECT id FROM channel_bindings WHERE channel_id = ? AND binding_kind = ? "
            "AND entity_type = ? AND entity_id = ? AND message_id = '' ORDER BY id DESC LIMIT 1",
            (channel_id, binding_kind, entity_type, entity_id),
        ).fetchone()
        if found is not None:
            existing_id = int(found[0])

    # When replacing a pre-send placeholder (empty message_id) with a sent binding carrying message_id,
    # optionally upgrade the placeholder in place so no orphaned empty-message row remains.
    if existing_id is None and message_id and args.get("replace_placeholder", True):
        found = conn.execute(
            "SELECT id FROM channel_bindings WHERE channel_id = ? AND binding_kind = ? "
            "AND entity_type = ? AND entity_id = ? AND message_id = '' ORDER BY id DESC LIMIT 1",
            (channel_id, binding_kind, entity_type, entity_id),
        ).fetchone()
        if found is not None:
            existing_id = int(found[0])

    write_cols = [col for col in row if col != "id"]
    try:
        if existing_id is not None:
            assigns = ", ".join(f"{col} = ?" for col in write_cols)
            conn.execute(
                f"UPDATE channel_bindings SET {assigns} WHERE id = ?",
                [row[col] for col in write_cols] + [existing_id],
            )
            row_id = existing_id
        else:
            placeholders = ", ".join("?" for _ in write_cols)
            cur = conn.execute(
                f"INSERT INTO channel_bindings({', '.join(write_cols)}) VALUES ({placeholders})",
                [row[col] for col in write_cols],
            )
            row_id = int(cur.lastrowid)
    except sqlite3.IntegrityError as exc:
        raise OpError("conflict", f"channel_bindings conflict: {exc}") from None

    card_seq = args.get("card_seq")
    if isinstance(card_seq, dict):
        _raise_card_seq_in_tx(conn, card_seq, now)

    quiet = 1 if args.get("quiet") else 0
    seq = database.append_change("channel_bindings", f"{binding_kind}:{entity_id}", "upsert", 0, quiet)
    return {"id": row_id, "seq": seq}, seq


def _meta_next_seq_in_tx(database: db.Database, args: dict) -> tuple[dict, int]:
    key = args.get("key")
    if not isinstance(key, str) or key not in SEQ_META_KEYS:
        raise OpError("bad_request", f"meta.next_seq only supports {sorted(SEQ_META_KEYS)}, got {key!r}")
    raw_min = args.get("min_next", 1)
    if not isinstance(raw_min, int) or isinstance(raw_min, bool) or not 1 <= raw_min < SEQ_LIMIT:
        raise OpError("bad_request", f"min_next must be a positive integer under {SEQ_LIMIT}")
    conn = database.conn
    found = conn.execute("SELECT v FROM meta WHERE k = ?", (key,)).fetchone()
    current = int(found[0]) if found and str(found[0]).isdigit() else 1
    allocated = max(current, raw_min)
    if allocated >= SEQ_LIMIT:
        raise OpError("conflict", f"counter {key} has used up its numbers (next would be {allocated})")
    nxt = allocated + 1
    conn.execute("INSERT OR REPLACE INTO meta(k, v) VALUES (?, ?)", (key, str(nxt)))
    database.meta[key] = str(nxt)
    return {"key": key, "value": allocated, "next": nxt}, 0


def _meta_raise_seq_in_tx(database: db.Database, args: dict) -> tuple[dict, int]:
    """Lift a counter's next value to at least ``at_least``; never lowers it (a restored or imported counter file)."""
    key = args.get("key")
    if not isinstance(key, str) or key not in SEQ_META_KEYS:
        raise OpError("bad_request", f"meta.raise_seq only supports {sorted(SEQ_META_KEYS)}, got {key!r}")
    at_least = args.get("at_least")
    if not isinstance(at_least, int) or isinstance(at_least, bool) or not 1 <= at_least < SEQ_LIMIT:
        raise OpError("bad_request", f"at_least must be a positive integer under {SEQ_LIMIT}")
    conn = database.conn
    found = conn.execute("SELECT v FROM meta WHERE k = ?", (key,)).fetchone()
    current = int(found[0]) if found and str(found[0]).isdigit() else 1
    nxt = max(current, at_least)
    if nxt != current or found is None:
        conn.execute("INSERT OR REPLACE INTO meta(k, v) VALUES (?, ?)", (key, str(nxt)))
        database.meta[key] = str(nxt)
    return {"key": key, "next": nxt}, 0


def _meta_put_in_tx(database: db.Database, args: dict) -> tuple[dict, int]:
    entries = args.get("entries")
    if not isinstance(entries, dict) or not entries:
        raise OpError("bad_request", "meta.put requires non-empty entries object")
    items: list[tuple[str, str]] = []
    for k, v in entries.items():
        if not isinstance(k, str) or not k or k in SYSTEM_META_KEYS or k in SEQ_META_KEYS:
            raise OpError("bad_request", f"meta key {k!r} cannot be modified")
        items.append((k, str(v)))
    database.conn.executemany("INSERT OR REPLACE INTO meta(k, v) VALUES (?, ?)", items)
    for k, v in items:
        database.meta[k] = v
    return {"updated": len(items)}, 0


def _int_arg(args: dict, name: str) -> int:
    value = args.get(name, 0)
    if value is None:
        return 0
    if not isinstance(value, int) or isinstance(value, bool) or not -INT64 <= value < INT64:
        raise OpError("bad_request", f"{name} must be a 64-bit integer")
    return value


def _time_arg(args: dict, name: str, default: float) -> float:
    value = args.get(name)
    if value is None:
        return default
    # _storable, not math.isfinite alone: isfinite(10**400) raises OverflowError.
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not _storable(value):
        raise OpError("bad_request", f"{name} must be a finite number")
    return float(value)


def _claim_view(row: dict) -> dict:
    """A client_ops row as a claim answers it: without ``result_json``, which may be megabytes and is read separately."""
    return {k: v for k, v in row.items() if k != "result_json"}


def _client_op_claim_in_tx(database: db.Database, args: dict) -> tuple[dict, int]:
    scope = args.get("scope")
    op_id = args.get("op_id")
    if not isinstance(scope, str) or not scope or not isinstance(op_id, str) or not op_id:
        raise OpError("bad_request", "client_op.claim requires non-empty scope and op_id")
    req_hash = str(args.get("req_hash") or "")
    attempt = args.get("attempt", "")
    if not isinstance(attempt, str):
        raise OpError("bad_request", "client_op.claim attempt must be text")
    holder_pid = _int_arg(args, "holder_pid")
    holder_start = _int_arg(args, "holder_start")
    holder_boot = str(args.get("holder_boot") or "")
    result_json = str(args.get("result_json") or "{}")
    status_val = str(args.get("status") or "claimed")
    now = time.time()
    created_at = _time_arg(args, "created_at", now)
    expires_at = _time_arg(args, "expires_at", 0.0)
    reclaim = args.get("reclaim", False) is True

    conn = database.conn
    spec = TABLE_SPECS["client_ops"]
    cols_sql = ", ".join(spec.columns)
    existing_raw = conn.execute(
        f"SELECT {cols_sql} FROM client_ops WHERE scope = ? AND op_id = ?",
        (scope, op_id),
    ).fetchone()
    if existing_raw is not None:
        existing = _row_dict(spec.columns, existing_raw)
        # The call that made this claim, sent again after an answer it never read (the claim committed, the
        # connection dropped), gets its claim back. Every call names itself (``attempt``): another call, the same
        # process's next one included (one event delivered twice), finds the claim taken.
        if attempt and existing["attempt"] == attempt:
            return {"claimed": True, "replayed": True, "row": _claim_view(existing)}, 0
        expired = existing["expires_at"] > 0 and now >= existing["expires_at"]
        if not expired:
            if req_hash and existing["req_hash"] and existing["req_hash"] != req_hash:
                raise OpError(
                    "conflict",
                    f"client_op {scope}:{op_id} req_hash mismatch",
                    detail={"scope": scope, "op_id": op_id, "req_hash": existing["req_hash"]},
                )
            # A reclaim takes over an abandoned claim, never a finished one.
            if not reclaim or existing["status"] == "done":
                return {"claimed": False, "replayed": False, "row": _claim_view(existing)}, 0
    conn.execute(
        "INSERT OR REPLACE INTO client_ops("
        "scope, op_id, req_hash, status, holder_pid, holder_start, holder_boot, "
        "fate, result_rev, result_seq, result_json, created_at, expires_at, attempt"
        ") VALUES (?, ?, ?, ?, ?, ?, ?, '', 0, 0, ?, ?, ?, ?)",
        (scope, op_id, req_hash, status_val, holder_pid, holder_start, holder_boot, result_json, created_at, expires_at,
         attempt),
    )
    row = {
        "scope": scope,
        "op_id": op_id,
        "req_hash": req_hash,
        "status": status_val,
        "holder_pid": holder_pid,
        "holder_start": holder_start,
        "holder_boot": holder_boot,
        "fate": "",
        "result_rev": 0,
        "result_seq": 0,
        "result_json": result_json,
        "created_at": created_at,
        "expires_at": expires_at,
        "attempt": attempt,
    }
    return {"claimed": True, "replayed": False, "row": _claim_view(row)}, 0


def _client_op_finish_in_tx(database: db.Database, args: dict) -> tuple[dict, int]:
    scope = args.get("scope")
    op_id = args.get("op_id")
    if not isinstance(scope, str) or not scope or not isinstance(op_id, str) or not op_id:
        raise OpError("bad_request", "client_op.finish requires non-empty scope and op_id")
    status_val = str(args.get("status") or "done")
    fate = str(args.get("fate") or "")
    result_rev = _int_arg(args, "result_rev")
    result_seq = _int_arg(args, "result_seq")
    result_json = str(args.get("result_json") or "{}")
    req_hash = str(args.get("req_hash") or "")
    now = time.time()
    expires_at = None if args.get("expires_at") is None else _time_arg(args, "expires_at", 0.0)
    conn = database.conn
    existing = conn.execute(
        "SELECT req_hash, holder_pid, holder_start, holder_boot, created_at, expires_at "
        "FROM client_ops WHERE scope = ? AND op_id = ?",
        (scope, op_id),
    ).fetchone()
    if existing is None:
        exp = expires_at or 0.0
        conn.execute(
            "INSERT INTO client_ops("
            "scope, op_id, req_hash, status, holder_pid, holder_start, holder_boot, "
            "fate, result_rev, result_seq, result_json, created_at, expires_at"
            ") VALUES (?, ?, ?, ?, 0, 0, '', ?, ?, ?, ?, ?, ?)",
            (scope, op_id, req_hash, status_val, fate, result_rev, result_seq, result_json, now, exp),
        )
    else:
        # A claim made for one request is finished only by a call naming that request: leaving the hash out would let
        # any write turn a finished claim back.
        if existing[0] and req_hash != existing[0]:
            raise OpError("conflict", f"client_op {scope}:{op_id} req_hash mismatch", detail={"scope": scope, "op_id": op_id})
        exp = float(existing[5]) if expires_at is None else expires_at
        use_hash = req_hash or str(existing[0])
        conn.execute(
            "UPDATE client_ops SET req_hash = ?, status = ?, fate = ?, result_rev = ?, "
            "result_seq = ?, result_json = ?, expires_at = ? WHERE scope = ? AND op_id = ?",
            (use_hash, status_val, fate, result_rev, result_seq, result_json, exp, scope, op_id),
        )
    return {"scope": scope, "op_id": op_id, "status": status_val}, 0


def _client_op_put_in_tx(database: db.Database, args: dict) -> tuple[dict, int]:
    """Write one ledger row (``LEDGER_SCOPES``: the web inbox), which has no claim lifecycle to keep."""
    scope = args.get("scope")
    op_id = args.get("op_id")
    if not isinstance(scope, str) or scope not in LEDGER_SCOPES:
        raise OpError("bad_request", f"client_op.put only writes ledger scopes {sorted(LEDGER_SCOPES)}, got {scope!r}")
    if not isinstance(op_id, str) or not op_id:
        raise OpError("bad_request", "client_op.put requires non-empty op_id")
    result_json = args.get("result_json")
    if not isinstance(result_json, str):
        raise OpError("bad_request", "client_op.put requires result_json text")
    result_seq = _int_arg(args, "result_seq")
    now = time.time()
    database.conn.execute(
        "INSERT INTO client_ops(scope, op_id, req_hash, status, holder_pid, holder_start, holder_boot, fate, result_rev, "
        "result_seq, result_json, created_at, expires_at) VALUES (?, ?, '', ?, 0, 0, '', ?, 0, ?, ?, ?, 0.0) "
        "ON CONFLICT(scope, op_id) DO UPDATE SET status = excluded.status, fate = excluded.fate, "
        "result_seq = excluded.result_seq, result_json = excluded.result_json",
        (scope, op_id, str(args.get("status") or "done"), str(args.get("fate") or ""), result_seq, result_json, now),
    )
    return {"scope": scope, "op_id": op_id}, 0


def _client_op_delete_in_tx(database: db.Database, args: dict) -> tuple[dict, int]:
    """Drop named rows of one scope (``op_ids``), the rows that expired before ``expired_before``, or a whole ledger
    scope (``all``); never an unnamed live claim."""
    scope = args.get("scope")
    if not isinstance(scope, str) or not scope:
        raise OpError("bad_request", "client_op.delete requires non-empty scope")
    op_ids, expired_before, whole = args.get("op_ids"), args.get("expired_before"), args.get("all") is True
    if sum((op_ids is not None, expired_before is not None, whole)) != 1:
        raise OpError("bad_request", "client_op.delete takes exactly one of op_ids, expired_before or all")
    conn = database.conn
    if op_ids is not None:
        if not isinstance(op_ids, list) or not op_ids or not all(isinstance(each, str) and each for each in op_ids):
            raise OpError("bad_request", "client_op.delete op_ids must be a non-empty list of names")
        _check_param_count(op_ids, "client_op.delete op_ids")
        cur = conn.execute(
            f"DELETE FROM client_ops WHERE scope = ? AND op_id IN ({','.join('?' for _ in op_ids)})", [scope, *op_ids]
        )
    elif whole:
        if scope not in LEDGER_SCOPES:
            raise OpError("bad_request", f"client_op.delete all only clears ledger scopes {sorted(LEDGER_SCOPES)}")
        cur = conn.execute("DELETE FROM client_ops WHERE scope = ?", (scope,))
    else:
        # Only rows that have expired by now: a cutoff in the future would drop live claims.
        cutoff = min(_time_arg(args, "expired_before", 0.0), time.time())
        cur = conn.execute("DELETE FROM client_ops WHERE scope = ? AND expires_at > 0 AND expires_at < ?", (scope, cutoff))
    return {"scope": scope, "deleted": int(cur.rowcount)}, 0


def _topic_mark_seen_in_tx(database: db.Database, args: dict) -> tuple[dict, int]:
    """Atomically advance ``seen_at`` (monotonic max) and clear any ``unseen_mark_at <= seen_at`` in ``topic_desk``."""
    topic_id = args.get("topic_id")
    raw_seen = args.get("seen_at")
    if not isinstance(topic_id, str) or not topic_id:
        raise OpError("bad_request", "topic.mark_seen requires non-empty topic_id")
    if raw_seen is None:
        raise OpError("bad_request", "topic.mark_seen requires numeric seen_at")
    seen_at = max(0.0, _time_arg(args, "seen_at", 0.0))  # NaN would pass max() as 0.0, inf be kept: both refused.
    now = _time_arg(args, "now", time.time())
    conn = database.conn
    found = conn.execute(
        "SELECT desk_state, closed_at, reopened_at, unseen_mark_at, unseen_mark_job_id, "
        "unseen_cleared_at, custody, custody_by, custody_at, seen_at, revision "
        "FROM topic_desk WHERE topic_id = ?",
        (topic_id,),
    ).fetchone()
    if found is None:
        cleared = max(seen_at, now)
        conn.execute(
            "INSERT INTO topic_desk("
            "topic_id, desk_state, closed_at, reopened_at, unseen_mark_at, unseen_mark_job_id, "
            "unseen_cleared_at, custody, custody_by, custody_at, seen_at, revision, updated_at"
            ") VALUES (?, 'open', NULL, 0.0, NULL, NULL, ?, '', '', 0.0, ?, 1, ?)",
            (topic_id, cleared, seen_at, now),
        )
        seq = database.append_change("topic_desk", topic_id, "upsert", 1, 0)
        return {"topic_id": topic_id, "seen_at": seen_at, "cleared_unseen": False, "revision": 1, "seq": seq}, seq

    (
        _desk_state, _closed_at, _reopened_at, unseen_at, unseen_job_id,
        unseen_cleared_at, _custody, _custody_by, _custody_at, old_seen, old_rev,
    ) = found
    next_seen = max(float(old_seen), seen_at)
    cleared_unseen = False
    next_unseen_at = unseen_at
    next_unseen_job = unseen_job_id
    next_cleared = float(unseen_cleared_at)
    if unseen_at is not None and float(unseen_at) <= next_seen:
        next_unseen_at = None
        next_unseen_job = None
        next_cleared = max(next_cleared, next_seen, now)
        cleared_unseen = True
    if next_seen == float(old_seen) and not cleared_unseen:
        return {"topic_id": topic_id, "seen_at": next_seen, "cleared_unseen": False, "revision": int(old_rev), "seq": 0}, 0
    next_rev = int(old_rev) + 1
    conn.execute(
        "UPDATE topic_desk SET seen_at = ?, unseen_mark_at = ?, unseen_mark_job_id = ?, "
        "unseen_cleared_at = ?, revision = ?, updated_at = ? WHERE topic_id = ?",
        (next_seen, next_unseen_at, next_unseen_job, next_cleared, next_rev, now, topic_id),
    )
    seq = database.append_change("topic_desk", topic_id, "upsert", next_rev, 0)
    return {
        "topic_id": topic_id,
        "seen_at": next_seen,
        "cleared_unseen": cleared_unseen,
        "revision": next_rev,
        "seq": seq,
    }, seq


def _page_op_put_in_tx(database: db.Database, args: dict) -> tuple[dict, int]:
    """Atomically deduplicate by ``op_id`` / ``req_hash`` and enqueue one ``workflows(kind='page_op')`` row with a
    persistent monotonic ``n`` from ``meta.next_page_op``."""
    op_id = args.get("op_id")
    topic_id = args.get("topic_id")
    kind = args.get("kind")
    req_hash = args.get("req_hash")
    payload = args.get("payload")
    job_key = args.get("job_key", "")
    if not isinstance(op_id, str) or not op_id.strip() or len(op_id) > 256 or "\0" in op_id:
        raise OpError("bad_request", "page_op.put requires non-empty op_id (at most 256 chars)")
    if not isinstance(topic_id, str) or not topic_id or len(topic_id) > 256 or "\0" in topic_id:
        raise OpError("bad_request", "page_op.put requires non-empty topic_id (at most 256 chars)")
    if not isinstance(kind, str) or not kind or len(kind) > 64 or "\0" in kind:
        raise OpError("bad_request", "page_op.put requires non-empty kind (at most 64 chars)")
    if not isinstance(req_hash, str) or not req_hash or len(req_hash) > 256 or "\0" in req_hash:
        raise OpError("bad_request", "page_op.put requires non-empty req_hash (at most 256 chars)")
    if not isinstance(payload, dict):
        raise OpError("bad_request", "page_op.put payload must be an object")
    if not isinstance(job_key, str) or len(job_key) > 256 or "\0" in job_key:
        raise OpError("bad_request", "page_op.put job_key must be a string (at most 256 chars)")
    created_at = _time_arg(args, "created_at", time.time())
    try:
        json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise OpError("bad_request", f"page_op.put payload is not valid JSON: {exc}") from None

    conn = database.conn
    spec = TABLE_SPECS["workflows"]
    cols_sql = ", ".join(spec.columns)
    existing_raw = conn.execute(
        f"SELECT {cols_sql} FROM workflows WHERE kind = 'page_op' AND wf_id = ?",
        (op_id,),
    ).fetchone()
    if existing_raw is not None:
        existing = _row_dict(spec.columns, existing_raw)
        try:
            stored_doc = json.loads(existing["payload_json"])
        except (TypeError, ValueError):
            stored_doc = None
        stored_hash = stored_doc.get("req_hash") if isinstance(stored_doc, dict) else None
        if stored_hash == req_hash:
            return {"duplicate": True, "row": existing, "seq": 0}, 0
        raise OpError("conflict", "op_id already used with different payload", detail={"op_id": op_id})

    allocated, _ = _meta_next_seq_in_tx(database, {"key": "next_page_op"})
    n = allocated["value"]
    payload_json = json.dumps(
        {"n": n, "kind": kind, "req_hash": req_hash, "payload": payload, "message": None},
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )
    conn.execute(
        "INSERT INTO workflows(kind, wf_id, topic_id, job_key, state, payload_json, revision, created_at, updated_at) "
        "VALUES ('page_op', ?, ?, ?, 'accepted', ?, 1, ?, ?)",
        (op_id, topic_id, job_key, payload_json, created_at, created_at),
    )
    seq = database.append_change("workflows", f"page_op:{op_id}", "upsert", 1, 0)
    row = {
        "kind": "page_op",
        "wf_id": op_id,
        "topic_id": topic_id,
        "job_key": job_key,
        "state": "accepted",
        "payload_json": payload_json,
        "revision": 1,
        "created_at": created_at,
        "updated_at": created_at,
    }
    return {"duplicate": False, "row": row, "seq": seq}, seq


_TX_HANDLERS = {
    "upsert": _upsert_row_in_tx,
    "delete": _delete_rows_in_tx,
    "channel_upsert": _channel_upsert_in_tx,
    "meta_next_seq": _meta_next_seq_in_tx,
    "meta_raise_seq": _meta_raise_seq_in_tx,
    "meta_put": _meta_put_in_tx,
    "client_op_claim": _client_op_claim_in_tx,
    "client_op_finish": _client_op_finish_in_tx,
    "client_op_put": _client_op_put_in_tx,
    "client_op_delete": _client_op_delete_in_tx,
    "topic_mark_seen": _topic_mark_seen_in_tx,
    "page_op_put": _page_op_put_in_tx,
}


def table_upsert(database: db.Database, args: dict) -> tuple[dict, int]:
    """Single-row transactional upsert returning ``(result, max_change_seq)``."""
    return _run_in_tx(database, lambda: _upsert_row_in_tx(database, args))


def table_delete(database: db.Database, args: dict) -> tuple[dict, int]:
    """Transactional row deletion returning ``(result, max_change_seq)``."""
    return _run_in_tx(database, lambda: _delete_rows_in_tx(database, args))


def channel_upsert(database: db.Database, args: dict) -> tuple[dict, int]:
    """Transactional channel binding upsert returning ``(result, max_change_seq)``."""
    return _run_in_tx(database, lambda: _channel_upsert_in_tx(database, args))


def channel_delete(database: db.Database, args: dict) -> tuple[dict, int]:
    """Transactional channel binding deletion returning ``(result, max_change_seq)``."""
    return _run_in_tx(database, lambda: _delete_rows_in_tx(database, {**args, "table": "channel_bindings"}))


def meta_get(database: db.Database, args: dict) -> dict:
    """Read requested keys (or all meta keys when omitted) from ``meta``."""
    keys = args.get("keys")
    if keys is None:
        rows = database.conn.execute("SELECT k, v FROM meta ORDER BY k ASC").fetchall()
        return {"entries": {str(k): str(v) for k, v in rows}}
    if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
        raise OpError("bad_request", "meta.get keys must be a list of strings")
    if not keys:
        return {"entries": {}}
    _check_param_count(keys, "meta.get keys")
    placeholders = ",".join("?" for _ in keys)
    rows = database.conn.execute(f"SELECT k, v FROM meta WHERE k IN ({placeholders})", keys).fetchall()
    return {"entries": {str(k): str(v) for k, v in rows}}


def meta_put(database: db.Database, args: dict) -> tuple[dict, int]:
    """Write non-system meta entries atomically."""
    return _run_in_tx(database, lambda: _meta_put_in_tx(database, args))


def meta_next_seq(database: db.Database, args: dict) -> tuple[dict, int]:
    """Atomically allocate and increment a monotonic counter key in ``meta``."""
    return _run_in_tx(database, lambda: _meta_next_seq_in_tx(database, args))


def meta_raise_seq(database: db.Database, args: dict) -> tuple[dict, int]:
    """Lift a counter's next value to at least ``at_least`` (never lowers it)."""
    return _run_in_tx(database, lambda: _meta_raise_seq_in_tx(database, args))


def client_op_put(database: db.Database, args: dict) -> tuple[dict, int]:
    """Write one web inbox ledger row (never a claim scope)."""
    return _run_in_tx(database, lambda: _client_op_put_in_tx(database, args))


def client_op_delete(database: db.Database, args: dict) -> tuple[dict, int]:
    """Drop named, expired, or (ledger scopes only) all rows of one client_ops scope."""
    return _run_in_tx(database, lambda: _client_op_delete_in_tx(database, args))


def client_op_claim(database: db.Database, args: dict) -> tuple[dict, int]:
    """Atomically claim a ``client_ops`` idempotency slot (never writes to ``changes``)."""
    return _run_in_tx(database, lambda: _client_op_claim_in_tx(database, args))


def client_op_finish(database: db.Database, args: dict) -> tuple[dict, int]:
    """Atomically record terminal outcome for a ``client_ops`` slot (never writes to ``changes``)."""
    return _run_in_tx(database, lambda: _client_op_finish_in_tx(database, args))


def topic_mark_seen(database: db.Database, args: dict) -> tuple[dict, int]:
    """Atomically advance ``seen_at`` and clear ``unseen_mark`` in ``topic_desk``."""
    return _run_in_tx(database, lambda: _topic_mark_seen_in_tx(database, args))


def page_op_put(database: db.Database, args: dict) -> tuple[dict, int]:
    """Atomically deduplicate and enqueue one ``page_op`` row in ``workflows`` with a monotonic ``n``."""
    return _run_in_tx(database, lambda: _page_op_put_in_tx(database, args))


def kv_list(database: db.Database, args: dict) -> dict:
    """List ``kv_settings`` entries within a ``namespace`` (optional key ``prefix``)."""
    namespace = args.get("namespace")
    prefix = args.get("prefix", "")
    if not isinstance(namespace, str) or not namespace:
        raise OpError("bad_request", "kv.list requires non-empty namespace")
    if not isinstance(prefix, str):
        raise OpError("bad_request", "kv.list prefix must be a string")
    where: dict = {"namespace": namespace}
    if prefix:
        where["key"] = {"prefix": prefix}
    res = table_list(
        database,
        {
            "table": "kv_settings",
            "where": where,
            "limit": args.get("limit", wire.PAGE_ROWS),
            "offset": args.get("offset", 0),
            "columns": "full",
        },
    )
    items = []
    for row in res["rows"]:
        items.append({
            "namespace": row["namespace"],
            "key": row["key"],
            "value": json.loads(row["value_json"]),
            "schema_version": int(row["schema_version"]),
            "revision": int(row["revision"]),
            "updated_at": float(row["updated_at"]),
        })
    return {"items": items, "more": res["more"], "next_offset": res["next_offset"]}


def kv_delete(database: db.Database, args: dict) -> tuple[dict, int]:
    """Delete one ``kv_settings`` row and append a ``changes`` delete entry."""
    namespace = args.get("namespace")
    key = args.get("key")
    if not isinstance(namespace, str) or not namespace or not isinstance(key, str) or not key:
        raise OpError("bad_request", "kv.delete requires non-empty namespace and key")
    return table_delete(
        database,
        {"table": "kv_settings", "key": {"namespace": namespace, "key": key}, "quiet": bool(args.get("quiet"))},
    )


def tx_batch(database: db.Database, args: dict) -> tuple[dict, int]:
    """Execute a sequence of write primitives atomically inside one ``BEGIN IMMEDIATE`` transaction."""
    operations = args.get("ops")
    if not isinstance(operations, list) or not operations:
        raise OpError("bad_request", "tx.batch requires a non-empty ops list")
    if len(operations) > 256:
        raise OpError("bad_request", f"tx.batch exceeds max 256 ops (got {len(operations)})")

    def execute_all() -> tuple[dict, int]:
        results: list[dict] = []
        max_seq = 0
        for idx, item in enumerate(operations):
            if not isinstance(item, dict):
                raise OpError("bad_request", f"tx.batch op[{idx}] must be an object")
            kind = item.get("op")
            handler = _TX_HANDLERS.get(kind) if isinstance(kind, str) else None
            if handler is None:
                raise OpError("bad_request", f"unsupported tx.batch op[{idx}]: {kind!r}")
            step_args = item.get("args")
            if not isinstance(step_args, dict):
                raise OpError("bad_request", f"tx.batch op[{idx}] args must be an object")
            res, seq = handler(database, step_args)
            results.append(res)
            if seq > max_seq:
                max_seq = seq
        return {"results": results, "seq": max_seq}, max_seq

    return _run_in_tx(database, execute_all)
