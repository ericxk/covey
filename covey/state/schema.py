"""SQLite schema DDL (23 domain tables plus meta) and summary projection helpers for the state service."""
from __future__ import annotations

import contextlib
import functools
import json
import sqlite3

SCHEMA_V1_DDL: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS meta (
        k TEXT PRIMARY KEY,
        v TEXT NOT NULL
    )
    """,
)

_SCHEMA_V2_PART1: tuple[str, ...] = (
    # 1. Global monotonic change log (excludes client_ops and card_sequences; bounded by retention rules updating meta.min_changes_seq).
    """
    CREATE TABLE IF NOT EXISTS changes (
        seq          INTEGER PRIMARY KEY AUTOINCREMENT,
        entity_type  TEXT    NOT NULL,
        entity_id    TEXT    NOT NULL,
        op           TEXT    NOT NULL,
        revision     INTEGER NOT NULL DEFAULT 0,
        quiet        INTEGER NOT NULL DEFAULT 0,
        payload_json TEXT    NOT NULL DEFAULT '{}',
        ts           REAL    NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_changes_entity ON changes(entity_type, entity_id, seq)",
    "CREATE INDEX IF NOT EXISTS idx_changes_ts     ON changes(ts)",
    # 2. Idempotent command log and delivery receipts (never appended to changes).
    """
    CREATE TABLE IF NOT EXISTS client_ops (
        scope        TEXT    NOT NULL,
        op_id        TEXT    NOT NULL,
        req_hash     TEXT    NOT NULL DEFAULT '',
        status       TEXT    NOT NULL,
        holder_pid   INTEGER NOT NULL DEFAULT 0,
        holder_start INTEGER NOT NULL DEFAULT 0,
        holder_boot  TEXT    NOT NULL DEFAULT '',
        fate         TEXT    NOT NULL DEFAULT '',
        result_rev   INTEGER NOT NULL DEFAULT 0,
        result_seq   INTEGER NOT NULL DEFAULT 0,
        result_json  TEXT    NOT NULL DEFAULT '{}',
        created_at   REAL    NOT NULL,
        expires_at   REAL    NOT NULL DEFAULT 0,
        PRIMARY KEY (scope, op_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_client_ops_expires ON client_ops(scope, expires_at) WHERE expires_at > 0",
    # 3. Global configuration, spaces, groups and singleton ledgers.
    """
    CREATE TABLE IF NOT EXISTS kv_settings (
        namespace      TEXT    NOT NULL,
        key            TEXT    NOT NULL,
        value_json     TEXT    NOT NULL,
        schema_version INTEGER NOT NULL DEFAULT 1,
        revision       INTEGER NOT NULL DEFAULT 1,
        updated_at     REAL    NOT NULL,
        PRIMARY KEY (namespace, key)
    )
    """,
    # 4. Unified topics table (channel-agnostic, preserving branch_json and delivery_mode).
    """
    CREATE TABLE IF NOT EXISTS topics (
        topic_id           TEXT    PRIMARY KEY,
        topic_number       INTEGER NOT NULL DEFAULT 0,
        workspace_id       TEXT    NOT NULL DEFAULT 'default',
        legacy_chat_id     TEXT    NOT NULL DEFAULT '',
        title              TEXT    NOT NULL DEFAULT '',
        slug               TEXT    NOT NULL DEFAULT '',
        gist_json          TEXT    NOT NULL DEFAULT '{}',
        harness_id         TEXT    NOT NULL DEFAULT '',
        binding_revision   INTEGER NOT NULL DEFAULT 0,
        workdir            TEXT    NOT NULL DEFAULT '',
        home_start         INTEGER NOT NULL DEFAULT 0,
        project_id         TEXT    NOT NULL DEFAULT '',
        project_role       TEXT    NOT NULL DEFAULT '',
        delivery_mode      TEXT    NOT NULL DEFAULT '',
        branch_json        TEXT    NOT NULL DEFAULT '{}',
        retired            TEXT    NOT NULL DEFAULT '',
        answer_only        INTEGER NOT NULL DEFAULT 0,
        extra_json         TEXT    NOT NULL DEFAULT '{}',
        revision           INTEGER NOT NULL DEFAULT 1,
        started_at         REAL    NOT NULL DEFAULT 0,
        updated_at         REAL    NOT NULL DEFAULT 0
    )
    """,
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_topics_number ON topics(topic_number) WHERE topic_number > 0",
    "CREATE INDEX IF NOT EXISTS idx_topics_project       ON topics(project_id, updated_at) WHERE project_id <> ''",
    "CREATE INDEX IF NOT EXISTS idx_topics_chat_updated  ON topics(legacy_chat_id, updated_at)",
    # 5. Active desk working set, read markers and custody state.
    """
    CREATE TABLE IF NOT EXISTS topic_desk (
        topic_id           TEXT    PRIMARY KEY,
        desk_state         TEXT    NOT NULL DEFAULT 'open',
        closed_at          REAL,
        reopened_at        REAL    NOT NULL DEFAULT 0.0,
        unseen_mark_at     REAL,
        unseen_mark_job_id INTEGER,
        unseen_cleared_at  REAL    NOT NULL DEFAULT 0.0,
        custody            TEXT    NOT NULL DEFAULT '',
        custody_by         TEXT    NOT NULL DEFAULT '',
        custody_at         REAL    NOT NULL DEFAULT 0.0,
        seen_at            REAL    NOT NULL DEFAULT 0.0,
        revision           INTEGER NOT NULL DEFAULT 1,
        updated_at         REAL    NOT NULL DEFAULT 0.0
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_desk_state   ON topic_desk(desk_state, updated_at)",
    "CREATE INDEX IF NOT EXISTS idx_desk_custody ON topic_desk(custody) WHERE custody <> ''",
    "CREATE INDEX IF NOT EXISTS idx_desk_unseen  ON topic_desk(unseen_mark_at) WHERE unseen_mark_at IS NOT NULL",
    # 6. Multi-chat pinned topics table.
    """
    CREATE TABLE IF NOT EXISTS topic_pins (
        chat_id    TEXT    NOT NULL,
        topic_id   TEXT    NOT NULL,
        pinned_at  REAL    NOT NULL,
        revision   INTEGER NOT NULL DEFAULT 1,
        PRIMARY KEY (chat_id, topic_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_topic_pins_order ON topic_pins(chat_id, pinned_at, topic_id)",
    "CREATE INDEX IF NOT EXISTS idx_topic_pins_topic ON topic_pins(topic_id)",
    # 7. Core turns table.
    """
    CREATE TABLE IF NOT EXISTS turns (
        job_key                   TEXT    PRIMARY KEY,
        job_id                    INTEGER NOT NULL DEFAULT 0,
        topic_id                  TEXT    NOT NULL,
        legacy_chat_id            TEXT    NOT NULL DEFAULT '',
        request_id                TEXT    NOT NULL DEFAULT '',
        status                    TEXT    NOT NULL,
        execution_status          TEXT    NOT NULL DEFAULT '',
        backend                   TEXT    NOT NULL DEFAULT '',
        model                     TEXT    NOT NULL DEFAULT '',
        effort                    TEXT    NOT NULL DEFAULT '',
        session_id                TEXT    NOT NULL DEFAULT '',
        retry_of                  INTEGER NOT NULL DEFAULT 0,
        merged_into_job_id        INTEGER NOT NULL DEFAULT 0,
        track                     INTEGER NOT NULL DEFAULT 0,
        track_seq                 INTEGER NOT NULL DEFAULT 0,
        parallel_with_json        TEXT    NOT NULL DEFAULT '[]',
        live_state_json           TEXT    NOT NULL DEFAULT '{}',
        trace_summary_json        TEXT    NOT NULL DEFAULT '{}',
        trace_path                TEXT    NOT NULL DEFAULT '',
        tool_step_count           INTEGER NOT NULL DEFAULT 0,
        outbox_state              TEXT    NOT NULL DEFAULT '',
        outbox_attempts           INTEGER NOT NULL DEFAULT 0,
        outbox_next_at            REAL    NOT NULL DEFAULT 0,
        delivery_ok               INTEGER NOT NULL DEFAULT 0,
        question_delivery_ok      INTEGER NOT NULL DEFAULT 0,
        paused_question_raw_json  TEXT,
        final_text                TEXT    NOT NULL DEFAULT '',
        policy_guard_finalized    INTEGER NOT NULL DEFAULT 0,
        timings_json              TEXT    NOT NULL DEFAULT '{}',
        payload_json              TEXT    NOT NULL DEFAULT '{}',
        archived_month            TEXT    NOT NULL DEFAULT '',
        revision                  INTEGER NOT NULL DEFAULT 1,
        created_at                REAL    NOT NULL DEFAULT 0,
        updated_at                REAL    NOT NULL DEFAULT 0
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_turns_topic_id ON turns(topic_id, job_id)",
    "CREATE INDEX IF NOT EXISTS idx_turns_job_id   ON turns(job_id)",
    "CREATE INDEX IF NOT EXISTS idx_turns_active   ON turns(status, updated_at) "
    "WHERE status IN ('queued','running','submitting','waiting_user','uncertain')",
    "CREATE INDEX IF NOT EXISTS idx_turns_request  ON turns(request_id) WHERE request_id <> ''",
    "CREATE INDEX IF NOT EXISTS idx_turns_outbox   ON turns(outbox_state, outbox_next_at) WHERE outbox_state <> ''",
    # 8. Recent hot turn steps (trimmed by retention rules).
    """
    CREATE TABLE IF NOT EXISTS turn_steps (
        job_key      TEXT    NOT NULL,
        step_seq     INTEGER NOT NULL,
        kind         TEXT    NOT NULL,
        status       TEXT    NOT NULL DEFAULT 'running',
        stopped      INTEGER NOT NULL DEFAULT 0,
        payload_json TEXT    NOT NULL,
        ts           REAL    NOT NULL,
        PRIMARY KEY (job_key, step_seq)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_turn_steps_ts ON turn_steps(ts)",
    # 9. Verified results and job-key deduplication index (keeps scope.workdir verbatim for signature checks).
    """
    CREATE TABLE IF NOT EXISTS verified_results (
        record_kind  TEXT    NOT NULL,
        lookup_key   TEXT    NOT NULL,
        job_key      TEXT    NOT NULL DEFAULT '',
        run_id       TEXT    NOT NULL DEFAULT '',
        generation   INTEGER NOT NULL DEFAULT 1,
        state        TEXT    NOT NULL DEFAULT '',
        raw_json     TEXT    NOT NULL,
        updated_at   REAL    NOT NULL DEFAULT 0,
        PRIMARY KEY (record_kind, lookup_key)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_vr_job_key ON verified_results(job_key, record_kind)",
    # 10. Checkpoints table.
    """
    CREATE TABLE IF NOT EXISTS checkpoints (
        job_key          TEXT    PRIMARY KEY,
        topic_id         TEXT    NOT NULL DEFAULT '',
        phase            TEXT    NOT NULL DEFAULT '',
        next_step        TEXT    NOT NULL DEFAULT '',
        requires_user    INTEGER NOT NULL DEFAULT 0,
        payload_json     TEXT    NOT NULL,
        revision         INTEGER NOT NULL DEFAULT 1,
        updated_at       REAL    NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_checkpoints_topic ON checkpoints(topic_id, updated_at)",
    # 11. Questions and gate proofs (request_id_json preserves int/str Python type for signature checks).
    """
    CREATE TABLE IF NOT EXISTS questions (
        token                        TEXT    PRIMARY KEY,
        topic_id                     TEXT    NOT NULL,
        legacy_chat_id               TEXT    NOT NULL DEFAULT '',
        job_id                       INTEGER NOT NULL DEFAULT 0,
        job_key                      TEXT    NOT NULL DEFAULT '',
        request_id                   TEXT    NOT NULL DEFAULT '',
        request_id_json              TEXT,
        status                       TEXT    NOT NULL,
        kind                         TEXT    NOT NULL DEFAULT 'decision',
        blocking                     INTEGER NOT NULL DEFAULT 1,
        origin                       TEXT    NOT NULL DEFAULT '',
        delivery_state               TEXT    NOT NULL DEFAULT '',
        continuation_job_id          INTEGER NOT NULL DEFAULT 0,
        live_question_proof_raw_json TEXT,
        questions_json               TEXT    NOT NULL DEFAULT '[]',
        answers_json                 TEXT    NOT NULL DEFAULT '{}',
        triage_json                  TEXT    NOT NULL DEFAULT '{}',
        auto_advance_json            TEXT    NOT NULL DEFAULT '{}',
        payload_json                 TEXT    NOT NULL DEFAULT '{}',
        revision                     INTEGER NOT NULL DEFAULT 1,
        created_at                   REAL    NOT NULL DEFAULT 0,
        updated_at                   REAL    NOT NULL DEFAULT 0
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_questions_topic_status ON questions(topic_id, status)",
    "CREATE INDEX IF NOT EXISTS idx_questions_pending      ON questions(status, updated_at) "
    "WHERE status IN ('pending','submitting','uncertain')",
    "CREATE INDEX IF NOT EXISTS idx_questions_job          ON questions(job_id)",
    "CREATE INDEX IF NOT EXISTS idx_questions_request      ON questions(request_id) WHERE request_id <> ''",
)

_SCHEMA_V2_PART2: tuple[str, ...] = (
    # 12. Held notes and supplemental interaction deliveries.
    """
    CREATE TABLE IF NOT EXISTS interactions (
        kind         TEXT    NOT NULL,
        token        TEXT    NOT NULL,
        topic_id     TEXT    NOT NULL DEFAULT '',
        job_key      TEXT    NOT NULL DEFAULT '',
        status       TEXT    NOT NULL,
        payload_json TEXT    NOT NULL,
        revision     INTEGER NOT NULL DEFAULT 1,
        created_at   REAL    NOT NULL DEFAULT 0,
        updated_at   REAL    NOT NULL DEFAULT 0,
        PRIMARY KEY (kind, token)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_interactions_topic ON interactions(kind, topic_id, status)",
    # 13. Projects and groups (config_json["style_rows"] preserves kind='style' project memory rows).
    """
    CREATE TABLE IF NOT EXISTS projects (
        project_id      TEXT    PRIMARY KEY,
        name            TEXT    NOT NULL,
        mode            TEXT    NOT NULL DEFAULT 'project',
        state           TEXT    NOT NULL DEFAULT 'active',
        state_reason    TEXT    NOT NULL DEFAULT '',
        legacy_chat_id  TEXT    NOT NULL DEFAULT '',
        lead_topic_id   TEXT    NOT NULL DEFAULT '',
        threads_json    TEXT    NOT NULL DEFAULT '[]',
        joined_json     TEXT    NOT NULL DEFAULT '{}',
        config_json     TEXT    NOT NULL DEFAULT '{}',
        revision        INTEGER NOT NULL DEFAULT 1,
        created_at      REAL    NOT NULL DEFAULT 0,
        updated_at      REAL    NOT NULL DEFAULT 0
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_projects_state ON projects(state, updated_at)",
    "CREATE INDEX IF NOT EXISTS idx_projects_lead  ON projects(lead_topic_id) WHERE lead_topic_id <> ''",
    # 14. High-frequency project sub-items.
    """
    CREATE TABLE IF NOT EXISTS project_items (
        project_id   TEXT    NOT NULL,
        kind         TEXT    NOT NULL,
        item_id      TEXT    NOT NULL,
        status       TEXT    NOT NULL DEFAULT '',
        payload_json TEXT    NOT NULL,
        revision     INTEGER NOT NULL DEFAULT 1,
        created_at   REAL    NOT NULL DEFAULT 0,
        updated_at   REAL    NOT NULL DEFAULT 0,
        PRIMARY KEY (project_id, kind, item_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_project_items_status ON project_items(project_id, kind, status)",
    # 15. Three-scope memory entries (5 lifecycle states and 5-7 char short codes).
    """
    CREATE TABLE IF NOT EXISTS memories (
        entry_id     TEXT    PRIMARY KEY,
        short_code   TEXT,
        scope        TEXT    NOT NULL,
        scope_id     TEXT    NOT NULL DEFAULT '',
        kind         TEXT    NOT NULL,
        status       TEXT    NOT NULL DEFAULT 'active',
        by_who       TEXT    NOT NULL DEFAULT '',
        title        TEXT    NOT NULL DEFAULT '',
        body         TEXT    NOT NULL DEFAULT '',
        repos_json   TEXT    NOT NULL DEFAULT '[]',
        usage_count  INTEGER NOT NULL DEFAULT 0,
        last_used_at REAL    NOT NULL DEFAULT 0,
        meta_json    TEXT    NOT NULL DEFAULT '{}',
        revision     INTEGER NOT NULL DEFAULT 1,
        created_at   REAL    NOT NULL DEFAULT 0,
        updated_at   REAL    NOT NULL DEFAULT 0
    )
    """,
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_memories_short_code ON memories(short_code) "
    "WHERE short_code IS NOT NULL AND short_code <> ''",
    "CREATE INDEX IF NOT EXISTS idx_memories_scope ON memories(scope, scope_id, status)",
    # 16. Permanent historical memory short-code registry (ref='' marks a retired tombstone).
    """
    CREATE TABLE IF NOT EXISTS memory_codes (
        short_code TEXT PRIMARY KEY,
        ref        TEXT NOT NULL DEFAULT ''
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_memory_codes_ref ON memory_codes(ref) WHERE ref <> ''",
    # 17. Legacy memory reference alias mapping.
    """
    CREATE TABLE IF NOT EXISTS memory_aliases (
        old_ref TEXT PRIMARY KEY,
        ref     TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_memory_aliases_ref ON memory_aliases(ref)",
    # 18. Revisits, recurring schedules and background commands.
    """
    CREATE TABLE IF NOT EXISTS timers (
        kind         TEXT    NOT NULL,
        timer_key    TEXT    NOT NULL,
        topic_id     TEXT    NOT NULL DEFAULT '',
        state        TEXT    NOT NULL DEFAULT '',
        next_due_at  REAL    NOT NULL DEFAULT 0,
        payload_json TEXT    NOT NULL,
        revision     INTEGER NOT NULL DEFAULT 1,
        updated_at   REAL    NOT NULL DEFAULT 0,
        PRIMARY KEY (kind, timer_key)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_timers_topic_state ON timers(kind, topic_id, state)",
    "CREATE INDEX IF NOT EXISTS idx_timers_due         ON timers(kind, next_due_at) WHERE next_due_at > 0",
    # 19. Orchestration, audit logs and workflow tickets.
    """
    CREATE TABLE IF NOT EXISTS workflows (
        kind         TEXT    NOT NULL,
        wf_id        TEXT    NOT NULL,
        topic_id     TEXT    NOT NULL DEFAULT '',
        job_key      TEXT    NOT NULL DEFAULT '',
        state        TEXT    NOT NULL DEFAULT '',
        payload_json TEXT    NOT NULL,
        revision     INTEGER NOT NULL DEFAULT 1,
        created_at   REAL    NOT NULL DEFAULT 0,
        updated_at   REAL    NOT NULL DEFAULT 0,
        PRIMARY KEY (kind, wf_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_workflows_topic ON workflows(kind, topic_id)",
    "CREATE INDEX IF NOT EXISTS idx_workflows_state ON workflows(kind, state)",
    # 20. Account runtime state, quotas, session guards and non-credential device/node state.
    """
    CREATE TABLE IF NOT EXISTS accounts_runtime (
        kind         TEXT    NOT NULL,
        item_key     TEXT    NOT NULL,
        payload_json TEXT    NOT NULL,
        revision     INTEGER NOT NULL DEFAULT 1,
        updated_at   REAL    NOT NULL DEFAULT 0,
        PRIMARY KEY (kind, item_key)
    )
    """,
    # 21. External channel bindings (partial unique index avoids empty message_id collisions on pre-send browse cards).
    """
    CREATE TABLE IF NOT EXISTS channel_bindings (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        channel_id      TEXT    NOT NULL,
        binding_kind    TEXT    NOT NULL,
        entity_type     TEXT    NOT NULL,
        entity_id       TEXT    NOT NULL,
        chat_id         TEXT    NOT NULL DEFAULT '',
        thread_id       TEXT    NOT NULL DEFAULT '',
        root_message_id TEXT    NOT NULL DEFAULT '',
        message_id      TEXT    NOT NULL DEFAULT '',
        card_id         TEXT    NOT NULL DEFAULT '',
        applink         TEXT    NOT NULL DEFAULT '',
        state           TEXT    NOT NULL DEFAULT '',
        extra_json      TEXT    NOT NULL DEFAULT '{}',
        created_at      REAL    NOT NULL DEFAULT 0,
        updated_at      REAL    NOT NULL DEFAULT 0
    )
    """,
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_cb_entity_msg "
    "ON channel_bindings(channel_id, binding_kind, entity_type, entity_id, message_id) WHERE message_id <> ''",
    "CREATE INDEX IF NOT EXISTS idx_cb_msg "
    "ON channel_bindings(channel_id, chat_id, message_id, binding_kind) WHERE message_id <> ''",
    "CREATE INDEX IF NOT EXISTS idx_cb_card_id ON channel_bindings(channel_id, card_id) WHERE card_id <> ''",
    "CREATE INDEX IF NOT EXISTS idx_cb_entity  ON channel_bindings(entity_type, entity_id, binding_kind)",
    "CREATE INDEX IF NOT EXISTS idx_cb_chat_thread ON channel_bindings(channel_id, chat_id, thread_id)",
    # 22. Monotonic CardKit sequence counter per card (never appended to changes).
    """
    CREATE TABLE IF NOT EXISTS card_sequences (
        channel_id  TEXT    NOT NULL,
        card_id     TEXT    NOT NULL,
        seq         INTEGER NOT NULL DEFAULT 0,
        config_seq  INTEGER NOT NULL DEFAULT 0,
        updated_at  REAL    NOT NULL DEFAULT 0,
        PRIMARY KEY (channel_id, card_id)
    )
    """,
    # 23. One-way hashed message aliases pointing to topics.
    """
    CREATE TABLE IF NOT EXISTS topic_aliases (
        alias_hash  TEXT    PRIMARY KEY,
        channel_id  TEXT    NOT NULL DEFAULT 'feishu',
        chat_id     TEXT    NOT NULL DEFAULT '',
        identifier  TEXT    NOT NULL DEFAULT '',
        topic_id    TEXT    NOT NULL,
        routes_to   TEXT    NOT NULL DEFAULT '',
        updated_at  REAL    NOT NULL DEFAULT 0
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_topic_aliases_topic ON topic_aliases(topic_id)",
)

SCHEMA_V2_DDL: tuple[str, ...] = _SCHEMA_V2_PART1 + _SCHEMA_V2_PART2

# Version 3: a claim keeps the call that made it (``attempt``). A resend of that call gets the claim back; another call
# of the same process does not (ops.py client_op.claim).
SCHEMA_V3_DDL: tuple[str, ...] = (
    "ALTER TABLE client_ops ADD COLUMN attempt TEXT NOT NULL DEFAULT ''",
)

# Every version's statements, in order: the one list both a service's start (db.py migrate) and a staging database the
# file import builds (service/state_import.py) make their tables from. Its last number is version.SCHEMA_VERSION.
MIGRATIONS: tuple[tuple[int, tuple[str, ...]], ...] = (
    (1, SCHEMA_V1_DDL),
    (2, SCHEMA_V2_DDL),
    (3, SCHEMA_V3_DDL),
)

# Additive indexes applied idempotently on every open/migrate without bumping SCHEMA_VERSION so an older v3 core can
# always reopen the same database file on rollback.
ENSURE_INDEXES: tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS idx_turns_updated          ON turns(updated_at)",
    "CREATE INDEX IF NOT EXISTS idx_changes_entity_seq     ON changes(entity_type, seq)",
    "CREATE INDEX IF NOT EXISTS idx_questions_updated      ON questions(updated_at)",
    "CREATE INDEX IF NOT EXISTS idx_workflows_kind_updated ON workflows(kind, updated_at)",
)


def create_tables(conn: sqlite3.Connection) -> None:
    """Every table and additive index on an empty database (``conn``): what ``migrate`` leaves a new one."""
    for _number, statements in MIGRATIONS:
        for statement in statements:
            conn.execute(statement)
    for statement in ENSURE_INDEXES:
        conn.execute(statement)


@functools.cache
def table_columns() -> dict[str, frozenset[str]]:
    """Each table's columns as MIGRATIONS leave them, read once from a database made in memory."""
    with contextlib.closing(sqlite3.connect(":memory:")) as conn:
        create_tables(conn)
        names = [row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        return {name: frozenset(row[1] for row in conn.execute(f"PRAGMA table_info({name})")) for name in names}


def missing_columns(conn: sqlite3.Connection) -> list[str]:
    """``table.column`` of each column MIGRATIONS make that the tables of ``conn`` lack (a table missing: all its)."""
    missing = []
    for name, columns in sorted(table_columns().items()):
        found = {row[1] for row in conn.execute(f"PRAGMA table_info({name})")}
        missing.extend(f"{name}.{column}" for column in sorted(columns - found))
    return missing

DOMAIN_TABLES: tuple[str, ...] = (
    "changes",
    "client_ops",
    "kv_settings",
    "topics",
    "topic_desk",
    "topic_pins",
    "turns",
    "turn_steps",
    "verified_results",
    "checkpoints",
    "questions",
    "interactions",
    "projects",
    "project_items",
    "memories",
    "memory_codes",
    "memory_aliases",
    "timers",
    "workflows",
    "accounts_runtime",
    "channel_bindings",
    "card_sequences",
    "topic_aliases",
)

TABLES: tuple[str, ...] = ("meta",) + DOMAIN_TABLES

# Lightweight column projections for list RPCs when callers request columns="summary".
SUMMARY_COLUMNS: dict[str, tuple[str, ...]] = {
    "topics": (
        "topic_id", "topic_number", "workspace_id", "legacy_chat_id", "title", "slug",
        "harness_id", "project_id", "project_role", "delivery_mode", "retired",
        "answer_only", "revision", "started_at", "updated_at",
    ),
    "turns": (
        "job_key", "job_id", "topic_id", "legacy_chat_id", "request_id", "status",
        "execution_status", "backend", "model", "effort", "tool_step_count",
        "outbox_state", "delivery_ok", "question_delivery_ok", "archived_month",
        "revision", "created_at", "updated_at",
    ),
    "checkpoints": (
        "job_key", "topic_id", "phase", "next_step", "requires_user",
        "payload_json", "revision", "updated_at",
    ),
    "questions": (
        "token", "topic_id", "legacy_chat_id", "job_id", "job_key", "request_id",
        "status", "kind", "blocking", "origin", "delivery_state",
        "continuation_job_id", "payload_json", "revision", "created_at", "updated_at",
    ),
    "projects": (
        "project_id", "name", "mode", "state", "state_reason", "legacy_chat_id",
        "lead_topic_id", "revision", "created_at", "updated_at",
    ),
    "memories": (
        "entry_id", "short_code", "scope", "scope_id", "kind", "status",
        "by_who", "title", "usage_count", "last_used_at", "revision", "updated_at",
    ),
}

# Provenance top-level keys retained inside payload_json even under columns="summary".
SUMMARY_PAYLOAD_KEYS: dict[str, tuple[str, ...]] = {
    "questions": ("summary", "source_topics", "auto_linked"),
    "checkpoints": ("summary", "source_topics", "source_topics_auto"),
}


def project_row(table: str, row: dict, columns: str = "summary") -> dict:
    """Project ``row`` according to ``columns`` (``"summary"`` or ``"full"``), preserving provenance payload keys."""
    if columns == "full" or table not in SUMMARY_COLUMNS:
        return dict(row)
    allowed = SUMMARY_COLUMNS[table]
    projected = {col: row[col] for col in allowed if col in row}
    keep_keys = SUMMARY_PAYLOAD_KEYS.get(table)
    if keep_keys and "payload_json" in projected:
        raw_payload = projected["payload_json"]
        if isinstance(raw_payload, str):
            try:
                parsed = json.loads(raw_payload)
            except ValueError:
                parsed = None
            if isinstance(parsed, dict):
                trimmed = {key: parsed[key] for key in keep_keys if key in parsed}
                projected["payload_json"] = json.dumps(trimmed, ensure_ascii=False, separators=(",", ":"))
    return projected
