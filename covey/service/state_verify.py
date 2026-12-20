"""Four-layer offline verification and CLI entrypoint for file-mode to SQLite v2 state migration."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
import urllib.parse

from covey.core import desk_state, memstore, owner_ledger, saved_results, topic_pins, topic_seen
from covey.core.result import ExecutionOutcome, VerifiedRootReply, is_identifier
from covey.core.roster import HARNESSES, LIVE_QUESTIONS, PAUSED_QUESTIONS
from covey.service import state_import
from covey.state import schema, version

ACTIVE_TURN_STATUSES: frozenset[str] = frozenset({"queued", "running", "submitting", "waiting_user", "uncertain"})
OPEN_QUESTION_STATUSES: frozenset[str] = frozenset({"pending", "submitting", "uncertain"})
LIVE_PROOF_KEYS: frozenset[str] = frozenset({
    "version",
    "backend",
    "run_id",
    "generation",
    "session_id",
    "request_id",
    "request_session_id",
    "message_id",
    "call_id",
    "questions_sha256",
})
PAUSED_PROOF_KEYS: frozenset[str] = frozenset({
    "version",
    "backend",
    "run_id",
    "generation",
    "session_id",
    "turn_id",
    "request_ids",
    "terminal_status",
    "pause_confirmed",
    "input_closed",
    "cleanup_confirmed",
})
TOPIC_NUM_RE = re.compile(r"^T(\d+)$", re.IGNORECASE)
NINETY_DAYS = 90 * 86400
FOURTEEN_DAYS = 14 * 86400
EMPTY_OPS_HASH = hashlib.sha256(b"").hexdigest()


@dataclass(frozen=True)
class VerifyReport:
    """Structured result of four-layer verification across file mode and staged SQLite."""

    ok: bool
    state_dir: str
    staging_db: str
    layer1_ok: bool
    layer2_ok: bool
    layer3_ok: bool
    layer4_ok: bool
    table_counts: tuple[tuple[str, int], ...]
    hashed_units: int
    cold_reused_units: int
    signatures_checked: int
    signatures_failed: int
    integrity_ok: bool
    domain_checks: tuple[tuple[str, bool], ...]
    errors: tuple[str, ...]
    duration_seconds: float


def report_dict(report: VerifyReport) -> dict[str, object]:
    """Serialize ``VerifyReport`` into a plain JSON-safe dictionary."""
    return {
        "ok": report.ok,
        "state_dir": report.state_dir,
        "staging_db": report.staging_db,
        "layers": {
            "layer1_row_counts": report.layer1_ok,
            "layer2_field_hashes": report.layer2_ok,
            "layer3_signatures": report.layer3_ok,
            "layer4_integrity_and_domain": report.layer4_ok,
        },
        "table_counts": dict(report.table_counts),
        "hashed_units": report.hashed_units,
        "cold_reused_units": report.cold_reused_units,
        "signatures_checked": report.signatures_checked,
        "signatures_failed": report.signatures_failed,
        "integrity_ok": report.integrity_ok,
        "domain_checks": dict(report.domain_checks),
        "errors": list(report.errors),
        "duration_seconds": round(report.duration_seconds, 4),
    }


def _open_readonly(staging_db: Path) -> sqlite3.Connection:
    resolved = Path(staging_db).resolve()
    has_wal = Path(f"{resolved}-wal").exists()
    encoded = urllib.parse.quote(os.fspath(resolved), safe="/")
    uri = f"file:{encoded}?mode=ro" if has_wal else f"file:{encoded}?mode=ro&immutable=1"
    conn = sqlite3.connect(uri, uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def _compact(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _fetch_db_row_map(conn: sqlite3.Connection, table: str, where_sql: str = "", params: tuple = ()) -> dict[tuple, dict]:
    pk_cols = state_import.TABLE_PK_COLS[table]
    sql = f"SELECT * FROM {table}"
    if where_sql:
        sql += f" WHERE {where_sql}"
    out: dict[tuple, dict] = {}
    for row in conn.execute(sql, params).fetchall():
        row_dict = dict(row)
        pk = tuple(row_dict[col] for col in pk_cols)
        out[pk] = row_dict
    return out


def _normalize_row_for_hash(table: str, row: dict[str, object]) -> dict[str, object]:
    normalized: dict[str, object] = {}
    for col, val in row.items():
        if col == "id" and table == "channel_bindings":
            continue
        if isinstance(val, float):
            normalized[col] = round(val, 6)
        elif col.endswith("_json") and isinstance(val, str):
            try:
                normalized[col] = _compact(json.loads(val))
            except ValueError:
                normalized[col] = val
        else:
            normalized[col] = val
    return normalized


def _row_hash(table: str, row: dict[str, object]) -> str:
    norm = _normalize_row_for_hash(table, row)
    return hashlib.sha256(_compact(norm).encode("utf-8")).hexdigest()


def _load_import_sidecar(
    staging_db: Path,
) -> tuple[dict[str, str], set[str], dict[str, str], dict[str, set[str]]]:
    mpath = state_import.import_meta_path(staging_db)
    unit_hashes: dict[str, str] = {}
    round2_units: set[str] = set()
    warnings_by_rel: dict[str, str] = {}
    warning_reasons_by_unit: dict[str, set[str]] = {}
    if mpath.is_file():
        try:
            doc = json.loads(mpath.read_text(encoding="utf-8"))
            if isinstance(doc, dict):
                raw_hashes = doc.get("unit_hashes")
                if isinstance(raw_hashes, dict):
                    unit_hashes = {str(k): str(v) for k, v in raw_hashes.items()}
                raw_r2 = doc.get("round2_units")
                if isinstance(raw_r2, list):
                    round2_units = {str(item) for item in raw_r2}
                raw_warn = doc.get("warnings_by_rel")
                if isinstance(raw_warn, dict):
                    warnings_by_rel = {str(k): str(v) for k, v in raw_warn.items()}
        except (OSError, ValueError):
            pass
    wpath = state_import.warnings_path(staging_db)
    if wpath.is_file():
        try:
            for line in wpath.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                row = json.loads(line)
                if isinstance(row, dict):
                    uk = str(row.get("unit_key") or "")
                    reason = str(row.get("reason") or "")
                    if uk and reason:
                        warning_reasons_by_unit.setdefault(uk, set()).add(reason)
        except (OSError, ValueError):
            pass
    return unit_hashes, round2_units, warnings_by_rel, warning_reasons_by_unit


def _safe_read_utf8(root: Path, rel_path: str) -> tuple[str | None, str | None]:
    raw, err = state_import.safe_read_bytes(root, rel_path)
    if err is not None or raw is None:
        return None, err
    try:
        return raw.decode("utf-8"), None
    except UnicodeDecodeError as exc:
        return None, f"invalid_utf8:{exc}"


def _is_safe_stem(value: str) -> bool:
    return bool(value) and "/" not in value and "\\" not in value and ".." not in value and "\0" not in value


def _valid_request_id(value: object) -> bool:
    if type(value) is bool:
        return False
    if type(value) is int:
        return 0 <= value < 2**63
    return is_identifier(value)


def _verify_layer1_and_layer2(
    root: Path,
    conn: sqlite3.Connection,
    stamps: dict[str, state_import.FileStamp],
    workers: int,
    unit_hashes: dict[str, str],
    round2_units: set[str],
    warnings_by_rel: dict[str, str],
    warning_reasons_by_unit: dict[str, set[str]],
    now: float,
) -> tuple[bool, bool, tuple[tuple[str, int], ...], int, int, list[str]]:
    errors: list[str] = []
    units: dict[str, list[state_import.FileStamp]] = {}
    for st in stamps.values():
        units.setdefault(st.unit_key, []).append(st)

    actual_counts: dict[str, int] = {}
    for table in schema.TABLES:
        row = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
        actual_counts[table] = int(row[0]) if row else 0

    # Active or recent (<90d) turns derived from BOTH source disk mtime and DB so updated_at=0 cannot evade L2.
    cutoff_90d = now - NINETY_DAYS
    hot_turn_keys: set[str] = {
        st.unit_key
        for st in stamps.values()
        if st.unit_key.startswith("turn:") and not st.is_symlink and (st.mtime_ns / 1e9) >= cutoff_90d
    }
    for row in conn.execute(
        "SELECT job_key FROM turns WHERE updated_at >= ? "
        "OR status IN ('queued','running','submitting','waiting_user','uncertain')",
        (cutoff_90d,),
    ).fetchall():
        hot_turn_keys.add(f"turn:{row[0]}")

    always_live_prefixes = (
        "topic:",
        "project:",
        "question:",
        "memory_",
        "project_proposal:",
        "project_tidy_proposal:",
        "project_tidy_topic:",
        "channel_binding:",
        "pinned_topics:",
    )
    always_live_exact = {"desk", "topic_pins", "web_inbox"}

    live_units: list[str] = []
    cold_units: list[str] = []
    for uk, unit_stamps in sorted(units.items()):
        must_live = (
            uk in always_live_exact
            or uk.startswith(always_live_prefixes)
            or uk in hot_turn_keys
            or uk in round2_units
            or uk not in unit_hashes
            or unit_hashes.get(uk) == EMPTY_OPS_HASH
            or any(st.rel_path in warnings_by_rel for st in unit_stamps)
        )
        if must_live:
            live_units.append(uk)
        else:
            cold_units.append(uk)

    code_by_ref, usage_by_ref, registered_codes = state_import._load_memory_aux_maps(root)
    parsed_live: dict[str, state_import.UnitResult] = {}
    pool_workers = max(1, min(workers, 16))
    with ThreadPoolExecutor(max_workers=pool_workers) as pool:
        for res in pool.map(
            lambda uk: state_import.parse_unit(root, uk, units[uk], code_by_ref, usage_by_ref, registered_codes),
            live_units,
        ):
            parsed_live[res.unit_key] = res

    # Layer 1: exact PK-deduplicated row-count reconciliation across ALL domain tables.
    expected_pks: dict[str, set[tuple]] = {table: set() for table in schema.DOMAIN_TABLES}
    expected_vr_pks: dict[str, set[str]] = {"index": set(), "result": set()}
    expected_card_seqs: dict[tuple[str, str], tuple[int, int]] = {}
    live_rows: dict[str, dict[tuple, dict[str, object]]] = {}
    cb_rows_count = 0

    for res in parsed_live.values():
        for op in res.ops:
            if op.table == "meta":
                continue
            row_dict = dict(zip(op.cols, op.values))
            if op.table == "channel_bindings":
                msg_id = str(row_dict.get("message_id") or "")
                if msg_id:
                    logical_pk = (
                        "msg",
                        row_dict.get("channel_id"),
                        row_dict.get("binding_kind"),
                        row_dict.get("entity_type"),
                        row_dict.get("entity_id"),
                        msg_id,
                    )
                    expected_pks["channel_bindings"].add(logical_pk)
                else:
                    cb_rows_count += 1
                    expected_pks["channel_bindings"].add(("auto", cb_rows_count))
            elif op.table == "card_sequences":
                ck = (str(row_dict["channel_id"]), str(row_dict["card_id"]))
                expected_pks["card_sequences"].add(ck)
                prev_seq, prev_cfg = expected_card_seqs.get(ck, (0, 0))
                expected_card_seqs[ck] = (max(prev_seq, int(row_dict["seq"])), max(prev_cfg, int(row_dict["config_seq"])))
            else:
                expected_pks[op.table].add(op.pk)
                if op.table in (
                    "topics",
                    "topic_desk",
                    "topic_pins",
                    "projects",
                    "project_items",
                    "questions",
                    "memories",
                    "memory_codes",
                    "memory_aliases",
                    "turns",
                ):
                    live_rows.setdefault(op.table, {})[op.pk] = row_dict
            if op.table == "verified_results":
                rkind = str(row_dict.get("record_kind", ""))
                if rkind in expected_vr_pks:
                    expected_vr_pks[rkind].add(str(row_dict.get("lookup_key", "")))

    cold_reused = 0
    has_cold_card_sources = False
    for uk in cold_units:
        cold_reused += 1
        if uk.startswith("topic_alias:"):
            expected_pks["topic_aliases"].add((uk.split(":", 1)[1],))
        elif uk.startswith("turn:"):
            expected_pks["turns"].add((uk.split(":", 1)[1],))
            has_cold_card_sources = True
        elif uk.startswith("vr:index:"):
            lk = uk.split(":", 2)[2]
            expected_pks["verified_results"].add(("index", lk))
            expected_vr_pks["index"].add(lk)
        elif uk.startswith("vr:result:"):
            lk = uk.split(":", 2)[2]
            expected_pks["verified_results"].add(("result", lk))
            expected_vr_pks["result"].add(lk)
        elif uk.startswith("checkpoint:"):
            expected_pks["checkpoints"].add((uk.split(":", 1)[1],))
        elif uk.startswith("interaction:"):
            _, kind, tok = uk.split(":", 2)
            expected_pks["interactions"].add((kind, tok))
        elif uk.startswith("client_op:"):
            _, scope, op_id = uk.split(":", 2)
            expected_pks["client_ops"].add((scope, op_id))
        elif uk.startswith("timer:"):
            _, kind, tkey = uk.split(":", 2)
            expected_pks["timers"].add((kind, tkey))
        elif uk.startswith("workflow:"):
            _, kind, wf_id = uk.split(":", 2)
            expected_pks["workflows"].add((kind, wf_id))
            has_cold_card_sources = True
        elif uk.startswith("accounts_runtime:"):
            _, kind, item_key = uk.split(":", 2)
            expected_pks["accounts_runtime"].add((kind, item_key))
        elif uk.startswith("kv:"):
            _, ns, key = uk.split(":", 2)
            expected_pks["kv_settings"].add((ns, key))

    layer1_errors: list[str] = []
    strict_count_tables = (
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
        "topic_aliases",
        "kv_settings",
        "client_ops",
    )
    for table in strict_count_tables:
        exp = len(expected_pks[table])
        act = actual_counts[table]
        if exp != act:
            layer1_errors.append(f"layer1 row count mismatch on {table}: expected={exp} actual={act}")

    # Verify card_sequences count (exact when no cold turns/workflows exist; >= live count + row check always).
    exp_cs = len(expected_card_seqs)
    act_cs = actual_counts["card_sequences"]
    if (not has_cold_card_sources and act_cs != exp_cs) or act_cs < exp_cs:
        layer1_errors.append(f"layer1 row count mismatch on card_sequences: expected>={exp_cs} actual={act_cs}")

    for rkind in ("index", "result"):
        act_kind = int(
            conn.execute("SELECT COUNT(*) FROM verified_results WHERE record_kind = ?", (rkind,)).fetchone()[0]
        )
        exp_kind = len(expected_vr_pks[rkind])
        if act_kind != exp_kind:
            layer1_errors.append(
                f"layer1 verified_results({rkind}) count mismatch: expected={exp_kind} actual={act_kind}"
            )

    # Layer 2: normalized field-hash verification on core tables, card_sequences, hot/90d turns, and ALL Round 2 units.
    layer2_errors: list[str] = []
    full_hash_tables = (
        "topics",
        "topic_desk",
        "topic_pins",
        "projects",
        "project_items",
        "questions",
        "memories",
        "memory_codes",
        "memory_aliases",
    )
    for table in full_hash_tables:
        src_map = live_rows.get(table, {})
        db_map = _fetch_db_row_map(conn, table)
        if set(src_map) != set(db_map):
            missing_in_db = len(set(src_map) - set(db_map))
            extra_in_db = len(set(db_map) - set(src_map))
            layer2_errors.append(
                f"layer2 key set mismatch on {table}: missing_in_db={missing_in_db} extra_in_db={extra_in_db}"
            )
            continue
        for pk, src_row in src_map.items():
            db_row = db_map[pk]
            cmp_src = src_row
            if table == "topics" and src_row.get("topic_number") != db_row.get("topic_number"):
                unit_warns = warning_reasons_by_unit.get(f"topic:{pk[0]}", set())
                db_extra = json.loads(str(db_row.get("extra_json") or "{}"))
                if (
                    db_row.get("topic_number") == 0
                    and db_extra.get("duplicate_topic_number") == src_row.get("topic_number")
                    and "duplicate_topic_number" in unit_warns
                ):
                    src_extra = json.loads(str(src_row.get("extra_json") or "{}"))
                    src_extra["duplicate_topic_number"] = src_row.get("topic_number")
                    cmp_src = {**src_row, "topic_number": 0, "extra_json": _compact(src_extra)}
            elif table == "memories" and src_row.get("short_code") != db_row.get("short_code"):
                scope_val = str(src_row.get("scope") or "")
                scope_id_val = str(src_row.get("scope_id") or "")
                mem_unit = "memory_global" if scope_val == "global" else f"{scope_val}:{scope_id_val}"
                if db_row.get("short_code") is None and "duplicate_short_code" in warning_reasons_by_unit.get(mem_unit, set()):
                    cmp_src = {**src_row, "short_code": None}
            if _row_hash(table, cmp_src) != _row_hash(table, db_row):
                layer2_errors.append(f"layer2 field hash mismatch on {table} pk={pk}")
                if len(layer2_errors) >= 50:
                    break

    # Verify card_sequences monotonic high-water marks directly against SQLite.
    if expected_card_seqs:
        db_cs = {
            (str(r["channel_id"]), str(r["card_id"])): (int(r["seq"]), int(r["config_seq"]))
            for r in conn.execute("SELECT channel_id, card_id, seq, config_seq FROM card_sequences").fetchall()
        }
        for ck, (exp_seq, exp_cfg) in expected_card_seqs.items():
            got_cs = db_cs.get(ck)
            if got_cs is None or got_cs[0] < exp_seq or got_cs[1] < exp_cfg:
                layer2_errors.append(f"layer2 card_sequences mismatch for {ck}: expected>={(exp_seq, exp_cfg)} got={got_cs}")
                if len(layer2_errors) >= 50:
                    break

    # Verify turns (all active + recent 90d on disk or DB + Round 2 touched turns).
    src_turns = live_rows.get("turns", {})
    for pk, src_row in src_turns.items():
        job_key_val = pk[0]
        db_row_obj = conn.execute("SELECT * FROM turns WHERE job_key = ?", (job_key_val,)).fetchone()
        if db_row_obj is None:
            layer2_errors.append(f"layer2 missing turn in db: {job_key_val}")
            continue
        if _row_hash("turns", src_row) != _row_hash("turns", dict(db_row_obj)):
            layer2_errors.append(f"layer2 field hash mismatch on turns job_key={job_key_val}")
            if len(layer2_errors) >= 50:
                break

    # Verify ALL Round 2 touched units directly against SQLite across EVERY table they emitted.
    for uk in sorted(round2_units):
        res = parsed_live.get(uk)
        if res is None:
            continue
        if uk in unit_hashes and res.unit_hash != unit_hashes[uk]:
            layer2_errors.append(f"layer2 round2 unit hash drift for {uk}")
        for op in res.ops:
            if op.table == "meta":
                continue
            src_row = dict(zip(op.cols, op.values))
            if op.table == "channel_bindings":
                msg_id = str(src_row.get("message_id") or "")
                if msg_id:
                    db_obj = conn.execute(
                        "SELECT * FROM channel_bindings WHERE channel_id = ? AND binding_kind = ? "
                        "AND entity_type = ? AND entity_id = ? AND message_id = ?",
                        (src_row["channel_id"], src_row["binding_kind"], src_row["entity_type"], src_row["entity_id"], msg_id),
                    ).fetchone()
                else:
                    db_obj = conn.execute(
                        "SELECT * FROM channel_bindings WHERE channel_id = ? AND binding_kind = ? "
                        "AND entity_type = ? AND entity_id = ? AND message_id = ''",
                        (src_row["channel_id"], src_row["binding_kind"], src_row["entity_type"], src_row["entity_id"]),
                    ).fetchone()
                if db_obj is None or _row_hash("channel_bindings", src_row) != _row_hash("channel_bindings", dict(db_obj)):
                    layer2_errors.append(f"layer2 round2 db mismatch on channel_bindings for {uk}")
                continue
            pk_cols = state_import.TABLE_PK_COLS[op.table]
            where = " AND ".join(f"{col} = ?" for col in pk_cols)
            db_obj = conn.execute(f"SELECT * FROM {op.table} WHERE {where}", op.pk).fetchone()
            if db_obj is None:
                layer2_errors.append(f"layer2 round2 missing db row on {op.table} pk={op.pk}")
                continue
            if op.table == "card_sequences":
                if int(db_obj["seq"]) < int(src_row["seq"]) or int(db_obj["config_seq"]) < int(src_row["config_seq"]):
                    layer2_errors.append(f"layer2 round2 card_sequences regression on pk={op.pk}")
                continue
            if _row_hash(op.table, src_row) != _row_hash(op.table, dict(db_obj)):
                layer2_errors.append(f"layer2 round2 db row hash mismatch on {op.table} pk={op.pk}")

    errors.extend(layer1_errors)
    errors.extend(layer2_errors)
    table_counts_tuple = tuple((table, actual_counts[table]) for table in schema.TABLES)
    return (
        len(layer1_errors) == 0,
        len(layer2_errors) == 0,
        table_counts_tuple,
        len(parsed_live),
        cold_reused,
        errors,
    )


def _verify_authorized_result_row(
    root: Path,
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    errors: list[str],
    skip_disk_compare: bool = False,
) -> tuple[bool, bool]:
    """Verify one ``verified_results(record_kind='result')`` row; returns ``(checked, ok)``."""
    lookup_key = str(row["lookup_key"])
    if not state_import.HEX64_RE.match(lookup_key):
        errors.append(f"layer3 verified_results({lookup_key}) invalid lookup_key format")
        return True, False
    raw_json = str(row["raw_json"])
    try:
        saved = json.loads(raw_json)
    except ValueError as exc:
        errors.append(f"layer3 verified_results({lookup_key}) invalid JSON: {exc}")
        return True, False
    if not isinstance(saved, dict):
        errors.append(f"layer3 verified_results({lookup_key}) is not a JSON object")
        return True, False

    if not skip_disk_compare:
        rel_path = f"verified-results/{lookup_key}.json"
        if (root / rel_path).exists() or (root / rel_path).is_symlink():
            src_raw, err_src = _safe_read_utf8(root, rel_path)
            if err_src is not None:
                errors.append(f"layer3 verified_results({lookup_key}) source read error: {err_src}")
                return True, False
            if src_raw != raw_json:
                errors.append(f"layer3 verified_results({lookup_key}) raw_json bytes differ from source")
                return True, False

    scope = saved.get("scope")
    if isinstance(scope, dict) and isinstance(scope.get("workdir"), str) and scope["workdir"]:
        if not os.path.isabs(scope["workdir"]):
            errors.append(f"layer3 verified_results({lookup_key}) scope.workdir rewritten to relative path")
            return True, False

    if saved.get("state") != "authorized":
        return True, True

    try:
        if type(saved.get("version")) is not int or saved["version"] != 1:
            raise ValueError("invalid saved reply version")
        if not isinstance(scope, dict) or type(scope.get("job_id")) is not int or scope["job_id"] < 1:
            raise ValueError("invalid saved reply scope")
        if type(saved.get("generation")) is not int or saved["generation"] < 1:
            raise ValueError("invalid saved reply generation")
        expected_key = hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()
        if expected_key != lookup_key:
            raise ValueError("result_key sha256(scope) mismatch")
        reply_dict = saved.get("reply")
        if not isinstance(reply_dict, dict):
            raise ValueError("invalid saved reply record")
        if reply_dict.get("backend") != scope.get("backend"):
            raise ValueError("reply.backend != scope.backend")
        if reply_dict.get("run_id") != scope.get("run_id"):
            raise ValueError("reply.run_id != scope.run_id")
        if type(reply_dict.get("generation")) is not int or reply_dict["generation"] != saved["generation"]:
            raise ValueError("reply.generation != saved.generation")
        outcome = ExecutionOutcome(**saved["outcome"])
        if reply_dict.get("backend") in HARNESSES:
            reply = VerifiedRootReply.from_dict(reply_dict)
            reply_fp = reply.fingerprint
            expected_kind = saved_results.saved_delivery_kind(reply, outcome)
        else:
            # Optional extension or retired historical backend: verify exact 7-key schema and full SHA-256 fingerprint.
            reply_keys = {"backend", "run_id", "session_id", "boundary", "message_ids", "text", "generation"}
            if set(reply_dict) != reply_keys or not is_identifier(reply_dict.get("backend")):
                raise ValueError("invalid historical/extension verified reply record")
            reply_fp = hashlib.sha256(
                json.dumps(reply_dict, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).hexdigest()
            expected_kind = saved.get("delivery_kind")
            if expected_kind not in ("message", "file"):
                raise ValueError("invalid historical/extension delivery_kind")
        if not outcome.delivery_authorized or outcome.reply_fingerprint != reply_fp:
            raise ValueError("outcome delivery_authorized or fingerprint mismatch")
        if reply_fp != saved.get("fingerprint"):
            raise ValueError("reply fingerprint mismatch")
        if saved_results._authorization(saved) != saved.get("authorization"):
            raise ValueError("authorization sha256 mismatch")
        if saved.get("delivery_kind") != expected_kind:
            raise ValueError("delivery_kind mismatch")
        job_key_val = str(scope.get("job_key") or "")
        if job_key_val:
            idx_key = hashlib.sha256(job_key_val.encode()).hexdigest()
            idx_row = conn.execute(
                "SELECT raw_json, run_id, generation FROM verified_results "
                "WHERE record_kind = 'index' AND lookup_key = ?",
                (idx_key,),
            ).fetchone()
            if idx_row is None:
                raise ValueError("missing verified_results index row for authorized reply")
            idx_doc = json.loads(str(idx_row["raw_json"]))
            if not isinstance(idx_doc, dict):
                raise ValueError("index raw_json is not a JSON object")
            idx_gen = idx_doc.get("generation")
            if type(idx_gen) is not int or idx_gen < 1:
                raise ValueError("invalid index generation")
            if idx_doc.get("run_id") == scope.get("run_id"):
                if idx_doc.get("result_key") != lookup_key:
                    raise ValueError("index result_key mismatch")
                if idx_gen != saved["generation"]:
                    raise ValueError("index generation mismatch")
    except (KeyError, TypeError, ValueError) as exc:
        errors.append(f"layer3 verified_results({lookup_key}) signature check failed: {exc}")
        return True, False
    return True, True


def _verify_index_result_row(
    row: sqlite3.Row,
    src_raw: str | None,
    src_err: str | None,
    errors: list[str],
) -> tuple[bool, bool]:
    """Verify one ``verified_results(record_kind='index')`` row byte-for-byte and structurally."""
    lookup_key = str(row["lookup_key"])
    if not state_import.HEX64_RE.match(lookup_key):
        errors.append(f"layer3 verified_results(index:{lookup_key}) invalid lookup_key format")
        return True, False
    if src_err is not None:
        errors.append(f"layer3 verified_results(index:{lookup_key}) source read error: {src_err}")
        return True, False
    raw_json = str(row["raw_json"])
    if src_raw is not None and src_raw != raw_json:
        errors.append(f"layer3 verified_results(index:{lookup_key}) raw_json bytes differ from source")
        return True, False
    try:
        doc = json.loads(raw_json)
        if not isinstance(doc, dict):
            raise ValueError("index raw_json is not a JSON object")
        rkey = doc.get("result_key")
        if not isinstance(rkey, str) or not state_import.HEX64_RE.match(rkey):
            raise ValueError("invalid index result_key")
        gen = doc.get("generation")
        if type(gen) is not int or gen < 1 or gen != int(row["generation"]):
            raise ValueError("invalid or mismatched index generation")
        run_id = doc.get("run_id")
        if not isinstance(run_id, str) or not run_id or run_id != str(row["run_id"]):
            raise ValueError("invalid or mismatched index run_id")
    except (KeyError, TypeError, ValueError) as exc:
        errors.append(f"layer3 verified_results(index:{lookup_key}) check failed: {exc}")
        return True, False
    return True, True


def _verify_paused_question_row(
    root: Path,
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    errors: list[str],
) -> tuple[bool, bool]:
    """Verify one ``turns`` row carrying ``paused_question_raw_json`` against proof rules, disk and ``questions`` types."""
    job_key_val = str(row["job_key"])
    raw_proof = str(row["paused_question_raw_json"])
    try:
        proof = json.loads(raw_proof)
        if not isinstance(proof, dict) or set(proof) != PAUSED_PROOF_KEYS:
            raise ValueError("paused_question_delivery proof keys mismatch")
        if type(proof["version"]) is not int or proof["version"] != 1:
            raise ValueError("paused_question_delivery version != 1")
        if proof["backend"] not in PAUSED_QUESTIONS or proof["backend"] != str(row["backend"]):
            raise ValueError(f"paused backend mismatch: {proof['backend']!r} vs {row['backend']!r}")
        if type(proof["generation"]) is not int or proof["generation"] < 1:
            raise ValueError("paused generation invalid")
        if not is_identifier(proof["session_id"]) or proof["session_id"] != str(row["session_id"]):
            raise ValueError("paused session_id mismatch")
        if not is_identifier(proof["turn_id"]):
            raise ValueError("paused turn_id invalid")
        if proof["terminal_status"] != "interrupted":
            raise ValueError("paused terminal_status != interrupted")
        for flag in ("pause_confirmed", "input_closed", "cleanup_confirmed"):
            if proof[flag] is not True:
                raise ValueError(f"paused flag {flag} is not True")
        ids = proof["request_ids"]
        if not isinstance(ids, list) or not 0 < len(ids) <= 128:
            raise ValueError("paused request_ids empty or non-list")
        if any(not _valid_request_id(v) for v in ids):
            raise ValueError("paused request_ids contain invalid or bool id")
        if len({(type(v), v) for v in ids}) != len(ids):
            raise ValueError("paused request_ids contain duplicate (type, value)")

        payload = json.loads(str(row["payload_json"]))
        if not is_identifier(proof["run_id"]) or proof["run_id"] != payload.get("result_run_id"):
            raise ValueError("paused run_id mismatch with turn result_run_id")

        text_sha = payload.get("paused_question_text_sha256")
        final_text = str(row["final_text"] or "")
        if isinstance(text_sha, str) and text_sha:
            if not final_text.strip():
                raise ValueError("paused_question final_text is empty while text_sha256 is present")
            actual_sha = hashlib.sha256(final_text.encode("utf-8")).hexdigest()
            if actual_sha != text_sha:
                raise ValueError("paused_question_text_sha256 mismatch")

        # Cross-check against source job file when present on disk.
        if _is_safe_stem(job_key_val):
            arch_month = str(row["archived_month"] or "")
            src_rel = f"jobs/archive/{arch_month}/{job_key_val}.json" if arch_month else f"jobs/{job_key_val}.json"
            if (root / src_rel).exists() and not state_import.has_symlink_component(root, src_rel):
                src_doc, _, src_err = state_import._read_json_file(root, src_rel)
                if src_err is None and isinstance(src_doc, dict):
                    if src_doc.get("paused_question_delivery") != proof:
                        raise ValueError("paused_question_delivery differs from source job file")

        # Verify request_id Python types & metadata in questions table match proof strictly (never pass on empty).
        q_rows = conn.execute(
            "SELECT request_id_json, payload_json FROM questions WHERE job_id = ? AND topic_id = ? AND legacy_chat_id = ?",
            (int(row["job_id"]), str(row["topic_id"]), str(row["legacy_chat_id"])),
        ).fetchall()
        matched_ids: list[object] = []
        for qrow in q_rows:
            qpayload = json.loads(str(qrow["payload_json"]))
            if qpayload.get("native_paused_question") is not True:
                continue
            if (
                qpayload.get("result_run_id") != proof["run_id"]
                or type(qpayload.get("result_generation")) is not int
                or qpayload["result_generation"] != proof["generation"]
                or qpayload.get("backend_session_id") != proof["session_id"]
                or qpayload.get("backend_turn_id") != proof["turn_id"]
            ):
                raise ValueError("native_paused_question metadata differs from pause proof")
            req_json = qrow["request_id_json"]
            if req_json is None:
                raise ValueError("native_paused_question missing request_id_json")
            req_val = json.loads(str(req_json))
            if not _valid_request_id(req_val):
                raise ValueError("native_paused_question has invalid or bool request_id")
            matched_ids.append(req_val)
        if not matched_ids:
            raise ValueError("no matching native_paused_question rows found in questions")
        got_sig = sorted((type(v).__name__, str(v)) for v in matched_ids)
        want_sig = sorted((type(v).__name__, str(v)) for v in ids)
        if got_sig != want_sig:
            raise ValueError(f"paused request_id set mismatch: {got_sig} != {want_sig}")
    except (KeyError, TypeError, ValueError) as exc:
        errors.append(f"layer3 turns({job_key_val}) paused_question check failed: {exc}")
        return True, False
    return True, True


def _verify_live_question_row(root: Path, row: sqlite3.Row, errors: list[str]) -> tuple[bool, bool]:
    """Verify one ``questions`` row carrying ``live_question_proof_raw_json``, ``request_id_json`` and ``questions_json``."""
    token = str(row["token"])
    try:
        proof = json.loads(str(row["live_question_proof_raw_json"]))
        if not isinstance(proof, dict) or set(proof) != LIVE_PROOF_KEYS:
            raise ValueError("live_question_proof keys mismatch")
        if type(proof["version"]) is not int or proof["version"] != 1:
            raise ValueError("live_question_proof version != 1")
        if proof["backend"] not in LIVE_QUESTIONS:
            raise ValueError(f"unsupported live backend: {proof['backend']}")
        if type(proof["generation"]) is not int or proof["generation"] < 1:
            raise ValueError("live_question_proof generation invalid")
        for id_field in ("run_id", "session_id", "request_session_id", "message_id", "call_id"):
            if not is_identifier(proof.get(id_field)):
                raise ValueError(f"live_question_proof invalid {id_field}")
        qpayload = json.loads(str(row["payload_json"]))
        if qpayload.get("backend_session_id") and proof["session_id"] != qpayload.get("backend_session_id"):
            raise ValueError("live_question_proof session_id mismatch")
        if qpayload.get("result_run_id") and proof["run_id"] != qpayload.get("result_run_id"):
            raise ValueError("live_question_proof run_id mismatch")
        if row["request_id_json"] is None:
            raise ValueError("live question missing request_id_json")
        req_id = json.loads(str(row["request_id_json"]))
        if not _valid_request_id(req_id) or not _valid_request_id(proof["request_id"]):
            raise ValueError("live question has invalid or bool request_id")
        if type(proof["request_id"]) is not type(req_id) or proof["request_id"] != req_id:
            raise ValueError(f"live request_id type/value mismatch: {proof['request_id']!r} != {req_id!r}")
        qs = json.loads(str(row["questions_json"]))
        # Must use default JSON separators (', ', ': ') matching native_questions.live_control.
        q_sha = hashlib.sha256(json.dumps(qs, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        if q_sha != proof["questions_sha256"]:
            raise ValueError("questions_sha256 mismatch")
        # Cross-check against source questions/<token>.json on disk.
        if _is_safe_stem(token):
            src_rel = f"questions/{token}.json"
            if (root / src_rel).exists() and not state_import.has_symlink_component(root, src_rel):
                src_doc, _, src_err = state_import._read_json_file(root, src_rel)
                if src_err is None and isinstance(src_doc, dict):
                    if src_doc.get("live_question_proof") != proof:
                        raise ValueError("live_question_proof differs from source question file")
    except (KeyError, TypeError, ValueError) as exc:
        errors.append(f"layer3 questions({token}) live_question_proof check failed: {exc}")
        return True, False
    return True, True


def _verify_layer3_signatures(
    root: Path,
    conn: sqlite3.Connection,
    stamps: dict[str, state_import.FileStamp],
    now: float,
    workers: int = state_import.DEFAULT_WORKERS,
) -> tuple[bool, int, int, list[str]]:
    errors: list[str] = []
    checked = 0
    failed = 0
    cutoff_14d = now - FOURTEEN_DAYS

    # Derive recent 14-day sets from SOURCE DISK file mtime so tampering DB updated_at=0 cannot evade Layer 3.
    disk_recent_vr_results = {
        st.unit_key.split(":", 2)[2]
        for st in stamps.values()
        if st.unit_key.startswith("vr:result:") and not st.is_symlink and (st.mtime_ns / 1e9) >= cutoff_14d
    }
    disk_recent_vr_indices = {
        st.unit_key.split(":", 2)[2]
        for st in stamps.values()
        if st.unit_key.startswith("vr:index:") and not st.is_symlink and (st.mtime_ns / 1e9) >= cutoff_14d
    }
    disk_recent_turns = {
        st.unit_key.split(":", 1)[1]
        for st in stamps.values()
        if st.unit_key.startswith("turn:") and not st.is_symlink and (st.mtime_ns / 1e9) >= cutoff_14d
    }
    disk_recent_questions = {
        st.unit_key.split(":", 1)[1]
        for st in stamps.values()
        if st.unit_key.startswith("question:") and not st.is_symlink and (st.mtime_ns / 1e9) >= cutoff_14d
    }

    active_job_keys = {
        str(r[0])
        for r in conn.execute(
            "SELECT job_key FROM turns WHERE status IN ('queued','running','submitting','waiting_user','uncertain') "
            "OR outbox_state <> ''"
        ).fetchall()
    }

    # 1a. verified_results(record_kind='result'): disk recent 14d UNION DB recent 14d UNION active turns.
    vr_by_key: dict[str, sqlite3.Row] = {}
    for row in conn.execute(
        "SELECT record_kind, lookup_key, job_key, raw_json, updated_at FROM verified_results "
        "WHERE record_kind = 'result' AND updated_at >= ?",
        (cutoff_14d,),
    ).fetchall():
        vr_by_key[str(row["lookup_key"])] = row
    if active_job_keys:
        for row in conn.execute(
            "SELECT record_kind, lookup_key, job_key, raw_json, updated_at FROM verified_results "
            "WHERE record_kind = 'result' AND job_key <> ''"
        ).fetchall():
            if str(row["job_key"]) in active_job_keys:
                vr_by_key[str(row["lookup_key"])] = row
    missing_res_keys = sorted(lk for lk in disk_recent_vr_results if lk not in vr_by_key)
    for lk in missing_res_keys:
        row = conn.execute(
            "SELECT record_kind, lookup_key, job_key, raw_json, updated_at FROM verified_results "
            "WHERE record_kind = 'result' AND lookup_key = ?",
            (lk,),
        ).fetchone()
        if row is not None:
            vr_by_key[lk] = row
        elif state_import.HEX64_RE.match(lk):
            errors.append(f"layer3 missing recent verified_results(result:{lk}) in db")
            checked += 1
            failed += 1
    vr_rows = list(vr_by_key.values())

    # 1b. verified_results(record_kind='index'): disk recent 14d UNION DB recent 14d.
    idx_by_key: dict[str, sqlite3.Row] = {}
    for row in conn.execute(
        "SELECT record_kind, lookup_key, job_key, run_id, generation, raw_json, updated_at FROM verified_results "
        "WHERE record_kind = 'index' AND updated_at >= ?",
        (cutoff_14d,),
    ).fetchall():
        idx_by_key[str(row["lookup_key"])] = row
    for lk in sorted(lk for lk in disk_recent_vr_indices if lk not in idx_by_key):
        row = conn.execute(
            "SELECT record_kind, lookup_key, job_key, run_id, generation, raw_json, updated_at FROM verified_results "
            "WHERE record_kind = 'index' AND lookup_key = ?",
            (lk,),
        ).fetchone()
        if row is not None:
            idx_by_key[lk] = row
        elif state_import.HEX64_RE.match(lk):
            errors.append(f"layer3 missing recent verified_results(index:{lk}) in db")
            checked += 1
            failed += 1
    idx_rows = list(idx_by_key.values())

    # Pre-read matching source files concurrently via symlink-safe O_NOFOLLOW reader.
    def read_vr_src(item: tuple[str, str]) -> tuple[str, str, str | None, str | None]:
        kind, lk = item
        if not state_import.HEX64_RE.match(lk):
            return kind, lk, None, "invalid_lookup_key"
        rel = f"verified-results/index-{lk}.json" if kind == "index" else f"verified-results/{lk}.json"
        if not (root / rel).exists() and not (root / rel).is_symlink():
            return kind, lk, None, None
        raw_text, err_text = _safe_read_utf8(root, rel)
        return kind, lk, raw_text, err_text

    read_items = [("result", str(r["lookup_key"])) for r in vr_rows] + [("index", str(r["lookup_key"])) for r in idx_rows]
    src_bytes_map: dict[tuple[str, str], tuple[str | None, str | None]] = {}
    pool_workers = max(1, min(workers, 16))
    with ThreadPoolExecutor(max_workers=pool_workers) as pool:
        for kind, lk, raw_src, err_src in pool.map(read_vr_src, read_items):
            src_bytes_map[(kind, lk)] = (raw_src, err_src)

    for row in vr_rows:
        lk = str(row["lookup_key"])
        raw_src, err_src = src_bytes_map.get(("result", lk), (None, None))
        if err_src is not None:
            errors.append(f"layer3 verified_results({lk}) source read error: {err_src}")
            checked += 1
            failed += 1
            continue
        if raw_src is not None and raw_src != str(row["raw_json"]):
            errors.append(f"layer3 verified_results({lk}) raw_json bytes differ from source")
            checked += 1
            failed += 1
            continue
        was_checked, ok = _verify_authorized_result_row(root, conn, row, errors, skip_disk_compare=True)
        if was_checked:
            checked += 1
            if not ok:
                failed += 1

    for row in idx_rows:
        lk = str(row["lookup_key"])
        raw_src, err_src = src_bytes_map.get(("index", lk), (None, None))
        was_checked, ok = _verify_index_result_row(row, raw_src, err_src, errors)
        if was_checked:
            checked += 1
            if not ok:
                failed += 1

    # 2. turns.paused_question_raw_json (all active + recent 14d on disk or DB).
    for row in conn.execute(
        "SELECT job_key, job_id, topic_id, legacy_chat_id, backend, session_id, archived_month, "
        "final_text, paused_question_raw_json, payload_json, status, outbox_state, updated_at "
        "FROM turns WHERE paused_question_raw_json IS NOT NULL"
    ).fetchall():
        jk = str(row["job_key"])
        in_window = (
            jk in disk_recent_turns
            or float(row["updated_at"]) >= cutoff_14d
            or str(row["status"]) in ACTIVE_TURN_STATUSES
            or bool(str(row["outbox_state"]))
        )
        if not in_window:
            continue
        was_checked, ok = _verify_paused_question_row(root, conn, row, errors)
        if was_checked:
            checked += 1
            if not ok:
                failed += 1

    # 3. questions.live_question_proof_raw_json (all open + recent 14d on disk or DB).
    for row in conn.execute(
        "SELECT token, request_id_json, live_question_proof_raw_json, questions_json, payload_json, status, updated_at "
        "FROM questions WHERE live_question_proof_raw_json IS NOT NULL"
    ).fetchall():
        tok = str(row["token"])
        in_window = (
            tok in disk_recent_questions
            or float(row["updated_at"]) >= cutoff_14d
            or str(row["status"]) in OPEN_QUESTION_STATUSES
        )
        if not in_window:
            continue
        was_checked, ok = _verify_live_question_row(root, row, errors)
        if was_checked:
            checked += 1
            if not ok:
                failed += 1

    return failed == 0, checked, failed, errors


def _verify_domain_desk(root: Path, conn: sqlite3.Connection, now: float, errors: list[str]) -> bool:
    file_entries = desk_state.read_all(root)
    file_seen = topic_seen.read_seen(root)
    db_rows = {
        str(row["topic_id"]): dict(row)
        for row in conn.execute("SELECT * FROM topic_desk").fetchall()
    }
    file_tids = set(file_entries) | set(file_seen)
    if file_tids != set(db_rows):
        errors.append(
            f"layer4 topic_desk key mismatch: file={len(file_tids)} db={len(db_rows)}"
        )
        return False

    # Check effective_desk across idle and all 7 auto-settle exemption signals to confirm DeskView equivalence.
    idle_ts = now - 5 * 86400
    probe_signals = (
        desk_state.DeskSignals(last_ended_at=idle_ts, topic_created_at=idle_ts),
        desk_state.DeskSignals(last_ended_at=idle_ts, pinned=True),
        desk_state.DeskSignals(last_ended_at=idle_ts, unseen=True),
        desk_state.DeskSignals(last_ended_at=idle_ts, running=True),
        desk_state.DeskSignals(last_ended_at=idle_ts, waiting_non_idle=True),
        desk_state.DeskSignals(last_ended_at=idle_ts, stopped_unignored=True),
        desk_state.DeskSignals(last_ended_at=idle_ts, has_revisit=True),
        desk_state.DeskSignals(last_ended_at=idle_ts, has_bg=True),
    )
    for tid in sorted(file_tids):
        f_entry = file_entries.get(tid)
        f_seen = float(file_seen.get(tid, 0.0))
        drow = db_rows[tid]
        if abs(float(drow["seen_at"]) - f_seen) > 1e-3:
            errors.append(f"layer4 topic_desk seen_at mismatch for {tid}")
            return False
        unseen_mark = (
            desk_state.UnseenMark(
                at=float(drow["unseen_mark_at"]),
                job_id=int(drow["unseen_mark_job_id"]) if drow["unseen_mark_job_id"] is not None else 0,
            )
            if drow["unseen_mark_at"] is not None
            else None
        )
        d_entry = desk_state.DeskEntry(
            desk_state=str(drow["desk_state"]),
            closed_at=float(drow["closed_at"]) if drow["closed_at"] is not None else None,
            reopened_at=float(drow["reopened_at"]),
            unseen_mark=unseen_mark,
            unseen_cleared_at=float(drow["unseen_cleared_at"]),
            custody=str(drow["custody"]),
            custody_by=str(drow["custody_by"]),
            custody_at=float(drow["custody_at"]),
            updated_at=float(drow["updated_at"]),
        )
        for sig in probe_signals:
            sig_with_seen = desk_state.DeskSignals(
                last_ended_at=sig.last_ended_at,
                topic_created_at=sig.topic_created_at,
                seen_at=f_seen,
                pinned=sig.pinned,
                unseen=sig.unseen,
                running=sig.running,
                waiting_non_idle=sig.waiting_non_idle,
                stopped_unignored=sig.stopped_unignored,
                has_revisit=sig.has_revisit,
                has_bg=sig.has_bg,
            )
            f_view = desk_state.effective_desk(f_entry, sig_with_seen, now)
            d_view = desk_state.effective_desk(d_entry, sig_with_seen, now)
            if f_view != d_view:
                errors.append(f"layer4 DeskView mismatch for {tid}: file={f_view} db={d_view}")
                return False
    return True


def _verify_domain_pins(root: Path, conn: sqlite3.Connection, errors: list[str]) -> bool:
    file_pins = topic_pins.by_chat(root)
    db_pins: dict[str, dict[str, float]] = {}
    for row in conn.execute("SELECT chat_id, topic_id, pinned_at FROM topic_pins").fetchall():
        db_pins.setdefault(str(row["chat_id"]), {})[str(row["topic_id"])] = float(row["pinned_at"])
    # Normalize float precision to 1e-6 when comparing.
    norm_file = {c: {t: round(float(v), 6) for t, v in ts.items()} for c, ts in file_pins.items() if ts}
    norm_db = {c: {t: round(float(v), 6) for t, v in ts.items()} for c, ts in db_pins.items() if ts}
    if norm_file != norm_db:
        errors.append(f"layer4 topic_pins mismatch: file_chats={len(norm_file)} db_chats={len(norm_db)}")
        return False
    return True


def _verify_domain_owner_ledger_and_active(root: Path, conn: sqlite3.Connection, errors: list[str]) -> bool:
    # 1. owner-ledger.json full equivalence (both summary() and complete normalized JSON).
    file_rec = owner_ledger.read(root)
    db_kv = conn.execute(
        "SELECT value_json FROM kv_settings WHERE namespace = 'owner_ledger' AND key = 'ledger'"
    ).fetchone()
    db_rec = json.loads(str(db_kv["value_json"])) if db_kv is not None else {}
    if owner_ledger.summary(file_rec) != owner_ledger.summary(db_rec):
        errors.append("layer4 owner_ledger summary mismatch between file and db")
        return False
    if _compact(file_rec) != _compact(db_rec):
        errors.append("layer4 owner_ledger full payload mismatch between file and db")
        return False

    # 2. Active turns equivalence (queued/running/submitting/waiting_user/uncertain) using symlink-safe concurrent reads.
    file_active: set[tuple[str, int, str, str]] = set()
    turn_candidates: list[tuple[str, str, str]] = []
    for rel_dir in ("jobs", "queued"):
        if state_import.has_symlink_component(root, rel_dir):
            continue
        folder = root / rel_dir
        if not folder.is_dir():
            continue
        for entry in os.scandir(folder):
            if not entry.name.endswith(".json") or state_import._is_temp_name(entry.name) or entry.is_symlink():
                continue
            turn_candidates.append((rel_dir, f"{rel_dir}/{entry.name}", entry.name))

    def read_active_turn(item: tuple[str, str, str]) -> tuple[str, int, str, str] | None:
        rel_dir, rel_path, fname = item
        parsed, _, err = state_import._read_json_file(root, rel_path)
        if err is not None or not isinstance(parsed, dict):
            return None
        if rel_dir == "queued" and isinstance(parsed.get("job"), dict):
            fields = parsed["job"].get("fields")
            doc = dict(fields) if isinstance(fields, dict) else {}
            doc.setdefault("status", "queued")
            doc.setdefault("key", state_import._strip_json_stem(fname))
        else:
            doc = parsed
        st_val = state_import._as_str(doc.get("status"), "")
        if st_val in ACTIVE_TURN_STATUSES:
            jkey = state_import._as_str(doc.get("key"), state_import._strip_json_stem(fname))
            return (jkey, state_import._as_int(doc.get("job_id"), 0), state_import._as_str(doc.get("topic_id"), ""), st_val)
        return None

    with ThreadPoolExecutor(max_workers=16) as pool:
        for found in pool.map(read_active_turn, turn_candidates):
            if found is not None:
                file_active.add(found)
    # Remove any queued entry shadowed by a hot jobs/<key>.json whose status is no longer active.
    if not state_import.has_symlink_component(root, "jobs") and (root / "jobs").is_dir():
        shadowed: set[tuple[str, int, str, str]] = set()
        for item in file_active:
            if not _is_safe_stem(item[0]):
                continue
            hot_rel = f"jobs/{item[0]}.json"
            if (root / hot_rel).exists() and not state_import.has_symlink_component(root, hot_rel):
                parsed, _, err = state_import._read_json_file(root, hot_rel)
                if err is None and isinstance(parsed, dict):
                    st_val = state_import._as_str(parsed.get("status"), "")
                    if st_val != item[3]:
                        shadowed.add(item)
        file_active -= shadowed

    db_active = {
        (str(r["job_key"]), int(r["job_id"]), str(r["topic_id"]), str(r["status"]))
        for r in conn.execute(
            "SELECT job_key, job_id, topic_id, status FROM turns "
            "WHERE status IN ('queued','running','submitting','waiting_user','uncertain')"
        ).fetchall()
    }
    if file_active != db_active:
        errors.append(f"layer4 active turns mismatch: file={len(file_active)} db={len(db_active)}")
        return False

    # 3. Pending questions equivalence (including request_id type and provenance source_topics resolution).
    file_pending: dict[str, tuple] = {}
    referenced_tnums: set[int] = set()
    if not state_import.has_symlink_component(root, "questions") and (root / "questions").is_dir():
        for entry in os.scandir(root / "questions"):
            if not entry.name.endswith(".json") or state_import._is_temp_name(entry.name) or entry.is_symlink():
                continue
            parsed, _, err = state_import._read_json_file(root, f"questions/{entry.name}")
            if err is not None or not isinstance(parsed, dict):
                continue
            st_val = state_import._as_str(parsed.get("status"), "")
            if st_val in OPEN_QUESTION_STATUSES:
                tok = state_import._as_str(parsed.get("token"), state_import._strip_json_stem(entry.name))
                req_val = parsed.get("request_id")
                src_topics = tuple(parsed.get("source_topics") or ())
                for ref in src_topics:
                    match = TOPIC_NUM_RE.match(str(ref).strip())
                    if match:
                        referenced_tnums.add(int(match.group(1)))
                file_pending[tok] = (
                    state_import._as_str(parsed.get("topic_id"), ""),
                    st_val,
                    type(req_val).__name__ if req_val is not None else None,
                    req_val,
                    parsed.get("summary"),
                    src_topics,
                    bool(parsed.get("auto_linked")),
                )

    db_pending: dict[str, tuple] = {}
    topic_by_num = {
        int(r["topic_number"]): str(r["topic_id"])
        for r in conn.execute("SELECT topic_number, topic_id FROM topics WHERE topic_number > 0").fetchall()
    }
    for row in conn.execute(
        "SELECT token, topic_id, status, request_id_json, payload_json FROM questions "
        "WHERE status IN ('pending','submitting','uncertain')"
    ).fetchall():
        tok = str(row["token"])
        req_val = json.loads(str(row["request_id_json"])) if row["request_id_json"] is not None else None
        payload = json.loads(str(row["payload_json"]))
        src_topics = tuple(payload.get("source_topics") or ())
        db_pending[tok] = (
            str(row["topic_id"]),
            str(row["status"]),
            type(req_val).__name__ if req_val is not None else None,
            req_val,
            payload.get("summary"),
            src_topics,
            bool(payload.get("auto_linked")),
        )
        for ref in src_topics:
            match = TOPIC_NUM_RE.match(str(ref).strip())
            if match:
                referenced_tnums.add(int(match.group(1)))

    if file_pending != db_pending:
        errors.append(f"layer4 pending questions mismatch: file={len(file_pending)} db={len(db_pending)}")
        return False

    # Verify every T<num> referenced by pending questions resolves identically between disk topics and DB topics.
    if referenced_tnums and not state_import.has_symlink_component(root, "topics") and (root / "topics").is_dir():
        disk_topic_by_num: dict[int, set[str]] = {}
        for entry in os.scandir(root / "topics"):
            tid = entry.name
            if tid in ("aliases", "counter.json") or state_import._is_temp_name(tid) or entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                continue
            parsed, _, err = state_import._read_json_file(root, f"topics/{tid}/topic.json")
            if err is None and isinstance(parsed, dict):
                tnum = state_import._as_int(parsed.get("topic_number"), 0)
                if tnum in referenced_tnums:
                    real_tid = state_import._as_str(parsed.get("topic_id"), tid) or tid
                    disk_topic_by_num.setdefault(tnum, set()).add(real_tid)
        for tnum in sorted(referenced_tnums):
            disk_tids = disk_topic_by_num.get(tnum)
            if disk_tids:
                db_tid = topic_by_num.get(tnum)
                if not db_tid or db_tid not in disk_tids:
                    errors.append(f"layer4 provenance T{tnum} mismatch: disk={sorted(disk_tids)} db={db_tid!r}")
                    return False
    return True


def _check_memory_entry_fields(
    label: str,
    expected: memstore.Entry,
    db_memories: dict[str, dict[str, object]],
    errors: list[str],
) -> bool:
    if expected.ref not in db_memories:
        errors.append(f"layer4 {label} -> {expected.ref} missing from db memories")
        return False
    drow = db_memories[expected.ref]
    for col, want in (
        ("kind", expected.kind),
        ("status", expected.status),
        ("title", expected.title),
        ("scope", expected.scope),
        ("body", expected.text),
    ):
        if str(drow[col]) != str(want):
            errors.append(
                f"layer4 {label} ({expected.ref}) {col} mismatch: expected={want!r} actual={drow[col]!r}"
            )
            return False
    return True


def _verify_domain_memstore(root: Path, conn: sqlite3.Connection, errors: list[str]) -> bool:
    from covey.core import project_memory

    code_doc = memstore.codes(root)
    file_codes: dict[str, str] = code_doc.get("codes", {}) if isinstance(code_doc, dict) else {}
    file_aliases: dict[str, str] = code_doc.get("aliases", {}) if isinstance(code_doc, dict) else {}

    db_codes = {
        str(r["short_code"]): str(r["ref"])
        for r in conn.execute("SELECT short_code, ref FROM memory_codes").fetchall()
    }
    db_aliases = {
        str(r["old_ref"]): str(r["ref"])
        for r in conn.execute("SELECT old_ref, ref FROM memory_aliases").fetchall()
    }
    if file_codes != db_codes:
        errors.append(f"layer4 memory_codes mismatch: file={len(file_codes)} db={len(db_codes)}")
        return False
    if file_aliases != db_aliases:
        errors.append(f"layer4 memory_aliases mismatch: file={len(file_aliases)} db={len(db_aliases)}")
        return False

    db_memories = {
        str(r["entry_id"]): dict(r)
        for r in conn.execute("SELECT entry_id, short_code, scope, kind, status, title, body FROM memories").fetchall()
    }

    # 1. Build pure read-only expected memstore.Entry map (never calling memstore.assign()) across all 3 scopes.
    expected_by_ref: dict[str, memstore.Entry] = {}
    if not state_import.has_symlink_component(root, "memory"):
        for entry in memstore._global(root):
            expected_by_ref[entry.ref] = entry
            if not _check_memory_entry_fields("global memory", entry, db_memories, errors):
                return False

    if not state_import.has_symlink_component(root, "projects") and (root / "projects").is_dir():
        proj_ids = {str(r[0]) for r in conn.execute("SELECT project_id FROM projects").fetchall()}
        for p_entry in os.scandir(root / "projects"):
            if p_entry.name not in ("tidy", "proposals") and not p_entry.is_symlink() and p_entry.is_dir(follow_symlinks=False):
                proj_ids.add(p_entry.name)
        for pid in sorted(proj_ids):
            if not _is_safe_stem(pid) or state_import.has_symlink_component(root, f"projects/{pid}"):
                continue
            extra = memstore.sidecar(root, "project", pid)
            decisions = memstore._decision_events(root, "project", pid)
            seen_refs: set[str] = set()
            for key, drow in decisions.items():
                entry = memstore._decision_entry({**drow, "id": key}, "project", pid)
                seen_refs.add(entry.ref)
                expected_by_ref[entry.ref] = entry
                if not _check_memory_entry_fields(f"project decision {pid}", entry, db_memories, errors):
                    return False
            for row, gone in memstore._project_rows(root, pid):
                side = extra.get(row["id"], {})
                if side.get("mirror_of") or row.get("kind") == "style":
                    continue
                kind, said, status = memstore.kind3_of(
                    row,
                    {"carried": bool((side.get("guard") or {}).get("kept"))},
                    source=memstore.PROJECT,
                )
                if gone and status == "active":
                    status = "done" if kind == "decision" else "archived"
                scope_ref = "decision" if kind == "decision" and row.get("source") in project_memory.ANSWERS else "project"
                ref = f"{scope_ref}:{pid}:{row['id']}"
                if ref in seen_refs:
                    continue
                seen_refs.add(ref)
                by = "owner" if said == "owner" and row.get("source") != "lead" else "lead"
                entry = memstore._make(ref, kind, "project", pid, row["text"], status, said, by, row=row, extra=side, code="", at=0.0)
                expected_by_ref[entry.ref] = entry
                if not _check_memory_entry_fields(f"project memory {pid}", entry, db_memories, errors):
                    return False

    if not state_import.has_symlink_component(root, "topics") and (root / "topics").is_dir():
        topic_ids = {str(r[0]) for r in conn.execute("SELECT topic_id FROM topics").fetchall()}
        for tid in sorted(topic_ids):
            if not _is_safe_stem(tid) or state_import.has_symlink_component(root, f"topics/{tid}"):
                continue
            tmem_path = memstore.topic_memory_path(root, tid)
            tdec_path = memstore.decisions_path(root, "topic", tid)
            if not tmem_path.is_file() and not tdec_path.is_file():
                continue
            extra = memstore.sidecar(root, "topic", tid)
            if tmem_path.is_file() and not tmem_path.is_symlink():
                for row in project_memory.rows_at(tmem_path):
                    kind, said, status = memstore.kind3_of(row, None, source=memstore.TOPIC)
                    ref = f"topic:{tid}:{row['id']}"
                    entry = memstore._make(
                        ref,
                        kind,
                        "topic",
                        tid,
                        row["text"],
                        status,
                        said,
                        "owner" if said == "owner" else "bridge",
                        row=row,
                        extra=extra.get(row["id"], {}),
                        code="",
                        at=0.0,
                    )
                    expected_by_ref[entry.ref] = entry
                    if not _check_memory_entry_fields(f"topic memory {tid}", entry, db_memories, errors):
                        return False
            if tdec_path.is_file() and not tdec_path.is_symlink():
                for key, drow in memstore._decision_events(root, "topic", tid).items():
                    entry = memstore._decision_entry({**drow, "id": key}, "topic", tid)
                    expected_by_ref[entry.ref] = entry
                    if not _check_memory_entry_fields(f"topic decision {tid}", entry, db_memories, errors):
                        return False

    # 2. Verify short-code and legacy alias lookup equivalence read-only (matching memstore.find() resolution order).
    for code, ref in sorted(file_codes.items()):
        if not ref:
            continue
        found = expected_by_ref.get(ref)
        if found is None and ref in file_aliases:
            found = expected_by_ref.get(file_aliases[ref])
        if found is None:
            continue
        if not _check_memory_entry_fields(f"memory code {code}", found, db_memories, errors):
            return False

    for old_ref, target_ref in sorted(file_aliases.items()):
        if db_aliases.get(old_ref) != target_ref:
            errors.append(f"layer4 memory alias {old_ref} mismatch")
            return False
        found = expected_by_ref.get(old_ref)
        if found is None:
            found = expected_by_ref.get(target_ref)
        if found is not None:
            if not _check_memory_entry_fields(f"memory alias {old_ref}", found, db_memories, errors):
                return False
    return True


def _verify_layer4_integrity_and_domain(
    root: Path,
    staging_db: Path,
    conn: sqlite3.Connection,
    now: float,
) -> tuple[bool, bool, tuple[tuple[str, bool], ...], list[str]]:
    errors: list[str] = []
    integrity_rows = conn.execute("PRAGMA integrity_check").fetchall()
    integrity_ok = len(integrity_rows) == 1 and str(integrity_rows[0][0]) == "ok"
    if not integrity_ok:
        errors.append(f"layer4 PRAGMA integrity_check failed: {integrity_rows}")

    meta = {str(r[0]): str(r[1]) for r in conn.execute("SELECT k, v FROM meta").fetchall()}
    meta_ok = True
    if meta.get("schema_version") != str(version.SCHEMA_VERSION):
        errors.append(f"layer4 schema_version mismatch: {meta.get('schema_version')!r}")
        meta_ok = False
    if meta.get("min_changes_seq") != "1":
        errors.append(f"layer4 min_changes_seq != '1': {meta.get('min_changes_seq')!r}")
        meta_ok = False
    changes_cnt = int(conn.execute("SELECT COUNT(*) FROM changes").fetchone()[0])
    if changes_cnt != 0:
        errors.append(f"layer4 changes table must be empty after import, got {changes_cnt}")
        meta_ok = False

    # Verify finalized DB has NO leftover import_* tracking tables and NO -wal/-shm sidecars.
    leftover_tables = [
        str(r[0])
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name LIKE 'import_%'").fetchall()
    ]
    if leftover_tables:
        errors.append(f"layer4 leftover tracking tables present: {leftover_tables}")
        meta_ok = False
    leftover_sidecars = [sfx for sfx in ("-wal", "-shm") if Path(f"{staging_db}{sfx}").exists()]
    if leftover_sidecars:
        errors.append(f"layer4 leftover SQLite sidecars present: {leftover_sidecars}")
        meta_ok = False

    max_tnum = int(conn.execute("SELECT COALESCE(MAX(topic_number), 0) FROM topics").fetchone()[0])
    max_jid = int(conn.execute("SELECT COALESCE(MAX(job_id), 0) FROM turns").fetchone()[0])
    next_tnum = state_import._as_int(meta.get("next_topic_number"), 0)
    next_jid = state_import._as_int(meta.get("next_job_id"), 0)
    if next_tnum <= max_tnum:
        errors.append(f"layer4 next_topic_number ({next_tnum}) <= max topic_number ({max_tnum})")
        meta_ok = False
    parsed_counter, _, err_counter = state_import._read_json_file(root, "topics/counter.json")
    if err_counter is None and isinstance(parsed_counter, dict):
        counter_min = state_import._as_int(parsed_counter.get("next"), 1)
        if next_tnum < counter_min:
            errors.append(f"layer4 next_topic_number ({next_tnum}) < topics/counter.json next ({counter_min})")
            meta_ok = False
    if next_jid <= max_jid:
        errors.append(f"layer4 next_job_id ({next_jid}) <= max job_id ({max_jid})")
        meta_ok = False

    desk_ok = _verify_domain_desk(root, conn, now, errors)
    pins_ok = _verify_domain_pins(root, conn, errors)
    ledger_ok = _verify_domain_owner_ledger_and_active(root, conn, errors)
    mem_ok = _verify_domain_memstore(root, conn, errors)

    checks = (
        ("pragma_integrity_check", integrity_ok),
        ("meta_and_counters", meta_ok),
        ("desk_view_7_exemptions", desk_ok),
        ("topic_pins", pins_ok),
        ("owner_ledger_active_and_questions", ledger_ok),
        ("memstore_codes_and_aliases", mem_ok),
    )
    layer4_ok = all(passed for _, passed in checks)
    return layer4_ok, integrity_ok, checks, errors


def verify_all(
    state_dir: Path,
    staging_db: Path,
    workers: int = state_import.DEFAULT_WORKERS,
) -> VerifyReport:
    """Run all four verification layers against ``state_dir`` and ``staging_db``; any failure rejects cutover."""
    started = time.monotonic()
    root = Path(state_dir)
    db_path = Path(staging_db)
    now = time.time()
    unit_hashes, round2_units, warnings_by_rel, warning_reasons_by_unit = _load_import_sidecar(db_path)
    stamps = state_import.scan_state_files(root, workers=workers)

    conn = _open_readonly(db_path)
    try:
        l1_ok, l2_ok, table_counts, hashed_units, cold_reused, errs12 = _verify_layer1_and_layer2(
            root, conn, stamps, workers, unit_hashes, round2_units, warnings_by_rel, warning_reasons_by_unit, now
        )
        l3_ok, sig_checked, sig_failed, errs3 = _verify_layer3_signatures(root, conn, stamps, now, workers=workers)
        l4_ok, integrity_ok, domain_checks, errs4 = _verify_layer4_integrity_and_domain(root, db_path, conn, now)
    finally:
        conn.close()

    all_errors = tuple(errs12 + errs3 + errs4)
    duration = time.monotonic() - started
    return VerifyReport(
        ok=(l1_ok and l2_ok and l3_ok and l4_ok),
        state_dir=str(root),
        staging_db=str(db_path),
        layer1_ok=l1_ok,
        layer2_ok=l2_ok,
        layer3_ok=l3_ok,
        layer4_ok=l4_ok,
        table_counts=table_counts,
        hashed_units=hashed_units,
        cold_reused_units=cold_reused,
        signatures_checked=sig_checked,
        signatures_failed=sig_failed,
        integrity_ok=integrity_ok,
        domain_checks=domain_checks,
        errors=all_errors,
        duration_seconds=duration,
    )


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for ``bin/covey_state_migrate.py`` (``import`` and ``verify`` subcommands)."""
    parser = argparse.ArgumentParser(
        prog="covey_state_migrate.py",
        description="离线两轮并发预导入与四层全量对拍工具（不修改运行中的状态服务）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    imp = sub.add_parser("import", help="把文件模式状态目录预导入至临时 staging SQLite 库")
    imp.add_argument("state_dir", help="源状态目录路径")
    imp.add_argument("staging_db", help="目标 staging SQLite 路径")
    imp.add_argument("phase", nargs="?", choices=("round1", "round2", "both"), default="both", help="导入轮次")
    imp.add_argument("-w", dest="workers", type=int, default=state_import.DEFAULT_WORKERS, help="并发扫描与解析线程数")
    imp.add_argument(
        "-m",
        dest="run_migrate",
        action="store_true",
        help="警告：导入前原地执行 core/migrate.py（会改写源目录文件，仅限只读副本使用，严禁对线上状态目录启用）",
    )
    imp.add_argument("-k", dest="keep_tracking", action="store_true", help="Round 2 后保留临时追踪表不收尾")
    imp.add_argument("-j", dest="as_json", action="store_true", help="JSON 输出")

    ver = sub.add_parser("verify", help="对源状态目录与 staging SQLite 执行四层全量对拍")
    ver.add_argument("state_dir", help="源状态目录路径")
    ver.add_argument("staging_db", help="目标 staging SQLite 路径")
    ver.add_argument("-w", dest="workers", type=int, default=state_import.DEFAULT_WORKERS, help="并发扫描线程数")
    ver.add_argument("-j", dest="as_json", action="store_true", help="JSON 输出")

    args = parser.parse_args(argv)
    if args.command == "import":
        reports: list[dict[str, object]] = []
        if args.phase in ("round1", "both"):
            r1 = state_import.run_round1(
                Path(args.state_dir),
                Path(args.staging_db),
                workers=args.workers,
                run_migrate=args.run_migrate,
            )
            reports.append(state_import.report_dict(r1))
        if args.phase in ("round2", "both"):
            r2 = state_import.run_round2(
                Path(args.state_dir),
                Path(args.staging_db),
                workers=args.workers,
                finalize=not args.keep_tracking,
                run_migrate=args.run_migrate and args.phase == "round2",
            )
            reports.append(state_import.report_dict(r2))
        if args.as_json:
            print(json.dumps(reports if len(reports) > 1 else reports[0], ensure_ascii=False))
        else:
            for item in reports:
                print(
                    f"[{item['round']}] files={item['scanned_files']} units={item['processed_units']} "
                    f"deleted={item['deleted_units']} warnings={item['warnings_count']} "
                    f"elapsed={item['duration_seconds']}s finalized={item['finalized']}"
                )
        return 0

    result = verify_all(Path(args.state_dir), Path(args.staging_db), workers=args.workers)
    if args.as_json:
        print(json.dumps(report_dict(result), ensure_ascii=False))
    else:
        status_word = "OK" if result.ok else "FAILED"
        print(
            f"[verify:{status_word}] layer1={result.layer1_ok} layer2={result.layer2_ok} "
            f"layer3={result.layer3_ok} layer4={result.layer4_ok} "
            f"signatures_checked={result.signatures_checked} errors={len(result.errors)} "
            f"elapsed={result.duration_seconds:.2f}s"
        )
        preview_limit = 20
        for idx, err in enumerate(result.errors):
            if idx >= preview_limit:
                print(f"  ... ({len(result.errors) - preview_limit} more errors omitted)")
                break
            print(f"  - {err}")
    return 0 if result.ok else 1


if __name__ == "__main__":
    sys.exit(main())
