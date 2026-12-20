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


def _load_import_sidecar(staging_db: Path) -> tuple[dict[str, str], set[str], dict[str, str]]:
    mpath = state_import.import_meta_path(staging_db)
    unit_hashes: dict[str, str] = {}
    round2_units: set[str] = set()
    warnings_by_rel: dict[str, str] = {}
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
    return unit_hashes, round2_units, warnings_by_rel


def _verify_layer1_and_layer2(
    root: Path,
    conn: sqlite3.Connection,
    workers: int,
    unit_hashes: dict[str, str],
    round2_units: set[str],
    warnings_by_rel: dict[str, str],
    now: float,
) -> tuple[bool, bool, tuple[tuple[str, int], ...], int, int, list[str]]:
    errors: list[str] = []
    stamps = state_import.scan_state_files(root, workers=workers)
    units: dict[str, list[state_import.FileStamp]] = {}
    for st in stamps.values():
        units.setdefault(st.unit_key, []).append(st)

    actual_counts: dict[str, int] = {}
    for table in schema.TABLES:
        row = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
        actual_counts[table] = int(row[0]) if row else 0

    # Active or recent (<90d) turns that MUST undergo live Layer 2 field-hash verification.
    cutoff_90d = now - NINETY_DAYS
    hot_turn_keys: set[str] = set()
    for row in conn.execute(
        "SELECT job_key FROM turns WHERE updated_at >= ? "
        "OR status IN ('queued','running','submitting','waiting_user','uncertain')",
        (cutoff_90d,),
    ).fetchall():
        hot_turn_keys.add(f"turn:{row[0]}")

    # Decide which units must be parsed from source for Layer 1 exact counts + Layer 2 field hashing vs cold reuse.
    always_live_prefixes = ("topic:", "project:", "question:", "memory_", "project_proposal:", "project_tidy_topic:")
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

    code_by_ref, usage_by_ref = state_import._load_memory_aux_maps(root)
    parsed_live: dict[str, state_import.UnitResult] = {}
    pool_workers = max(1, min(workers, 16))
    with ThreadPoolExecutor(max_workers=pool_workers) as pool:
        for res in pool.map(
            lambda uk: state_import.parse_unit(root, uk, units[uk], code_by_ref, usage_by_ref),
            live_units,
        ):
            parsed_live[res.unit_key] = res

    # Layer 1: exact row-count reconciliation per table (combining live parsed units + cold 1:1 units).
    expected_counts: dict[str, int] = {table: 0 for table in schema.DOMAIN_TABLES}
    expected_vr_by_kind = {"index": 0, "result": 0}

    # Count rows emitted by live parsed units (deduplicated by table + primary key).
    live_pks: dict[str, set[tuple]] = {table: set() for table in schema.DOMAIN_TABLES}
    live_rows: dict[str, dict[tuple, dict[str, object]]] = {}
    for res in parsed_live.values():
        for op in res.ops:
            if op.table == "meta":
                continue
            row_dict = dict(zip(op.cols, op.values))
            if op.table == "channel_bindings":
                # channel_bindings uses autoincrement id; track by logical key tuple.
                logical_pk = (
                    row_dict.get("channel_id"),
                    row_dict.get("binding_kind"),
                    row_dict.get("entity_type"),
                    row_dict.get("entity_id"),
                    row_dict.get("message_id"),
                )
                live_pks[op.table].add(logical_pk)
            else:
                live_pks[op.table].add(op.pk)
                if op.table in ("topics", "topic_desk", "topic_pins", "projects", "questions", "memories",
                                "memory_codes", "memory_aliases", "turns"):
                    live_rows.setdefault(op.table, {})[op.pk] = row_dict
            if op.table == "verified_results":
                rkind = str(row_dict.get("record_kind", ""))
                if rkind in expected_vr_by_kind:
                    expected_vr_by_kind[rkind] += 1

    for table, pks in live_pks.items():
        expected_counts[table] += len(pks)

    # Cold units are strictly 1:1 file-to-row entities whose Round 1 digest is already tracked.
    cold_reused = 0
    for uk in cold_units:
        cold_reused += 1
        if uk.startswith("topic_alias:"):
            expected_counts["topic_aliases"] += 1
        elif uk.startswith("turn:"):
            expected_counts["turns"] += 1
        elif uk.startswith("vr:index:"):
            expected_counts["verified_results"] += 1
            expected_vr_by_kind["index"] += 1
        elif uk.startswith("vr:result:"):
            expected_counts["verified_results"] += 1
            expected_vr_by_kind["result"] += 1
        elif uk.startswith("checkpoint:"):
            expected_counts["checkpoints"] += 1
        elif uk.startswith("interaction:"):
            expected_counts["interactions"] += 1
        elif uk.startswith("client_op:"):
            expected_counts["client_ops"] += 1
        elif uk.startswith("timer:"):
            expected_counts["timers"] += 1
        elif uk.startswith("workflow:"):
            expected_counts["workflows"] += 1
        elif uk.startswith("accounts_runtime:"):
            expected_counts["accounts_runtime"] += 1
        elif uk.startswith("kv:"):
            expected_counts["kv_settings"] += 1
        elif uk.startswith("channel_binding:"):
            # Re-parse channel_binding and pinned_topics units if any fell into cold (multi-row possible).
            res = state_import.parse_unit(root, uk, units[uk], code_by_ref, usage_by_ref)
            parsed_live[uk] = res
            cold_reused -= 1
            for op in res.ops:
                if op.table != "meta":
                    expected_counts[op.table] += 1
        elif uk.startswith("pinned_topics:"):
            res = state_import.parse_unit(root, uk, units[uk], code_by_ref, usage_by_ref)
            parsed_live[uk] = res
            cold_reused -= 1
            for op in res.ops:
                if op.table != "meta":
                    expected_counts[op.table] += 1

    # Compare Layer 1 counts (card_sequences can receive rows from multiple tables so compare >= 0 cleanly).
    layer1_errors: list[str] = []
    strict_count_tables = (
        "topics",
        "topic_desk",
        "topic_pins",
        "turns",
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
        "topic_aliases",
        "kv_settings",
        "client_ops",
    )
    for table in strict_count_tables:
        exp = expected_counts[table]
        act = actual_counts[table]
        if exp != act:
            layer1_errors.append(f"layer1 row count mismatch on {table}: expected={exp} actual={act}")

    # Verify verified_results split between index and result rows.
    for rkind in ("index", "result"):
        act_kind = int(
            conn.execute("SELECT COUNT(*) FROM verified_results WHERE record_kind = ?", (rkind,)).fetchone()[0]
        )
        if act_kind != expected_vr_by_kind[rkind]:
            layer1_errors.append(
                f"layer1 verified_results({rkind}) count mismatch: expected={expected_vr_by_kind[rkind]} actual={act_kind}"
            )

    # Layer 2: normalized field-hash verification on core tables + hot/90d turns + Round 2 units.
    layer2_errors: list[str] = []
    full_hash_tables = (
        "topics",
        "topic_desk",
        "topic_pins",
        "projects",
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
            # Tolerate duplicate topic_number / duplicate short_code warnings explicitly recorded during import.
            if table == "topics" and src_row.get("topic_number") != db_row.get("topic_number"):
                db_extra = json.loads(str(db_row.get("extra_json") or "{}"))
                if db_extra.get("duplicate_topic_number") == src_row.get("topic_number"):
                    continue
            if table == "memories" and src_row.get("short_code") != db_row.get("short_code") and db_row.get("short_code") is None:
                continue
            if _row_hash(table, src_row) != _row_hash(table, db_row):
                layer2_errors.append(f"layer2 field hash mismatch on {table} pk={pk}")
                if len(layer2_errors) >= 50:
                    break

    # Verify turns (all active + recent 90d + Round 2 touched turns).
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

    # Verify all Round 2 touched units match their persisted unit_hash.
    for uk in sorted(round2_units):
        if uk in parsed_live and uk in unit_hashes:
            if parsed_live[uk].unit_hash != unit_hashes[uk]:
                layer2_errors.append(f"layer2 round2 unit hash drift for {uk}")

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
        src_file = root / "verified-results" / f"{lookup_key}.json"
        if src_file.is_file() and not src_file.is_symlink():
            try:
                src_raw = src_file.read_text(encoding="utf-8")
                if src_raw != raw_json:
                    errors.append(f"layer3 verified_results({lookup_key}) raw_json bytes differ from source")
                    return True, False
            except OSError as exc:
                errors.append(f"layer3 verified_results({lookup_key}) source read error: {exc}")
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
        if not isinstance(scope, dict) or type(scope.get("job_id")) is not int:
            raise ValueError("invalid saved reply scope")
        expected_key = hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()
        if expected_key != lookup_key:
            raise ValueError("result_key sha256(scope) mismatch")
        reply_dict = saved.get("reply")
        if not isinstance(reply_dict, dict):
            raise ValueError("invalid saved reply record")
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
            if type(reply_dict.get("generation")) is not int or reply_dict["generation"] < 1:
                raise ValueError("invalid historical/extension verified reply generation")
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
            if idx_row is not None:
                idx_doc = json.loads(str(idx_row["raw_json"]))
                if idx_doc.get("run_id") != scope.get("run_id"):
                    raise ValueError("index run_id mismatch")
    except (KeyError, TypeError, ValueError) as exc:
        errors.append(f"layer3 verified_results({lookup_key}) signature check failed: {exc}")
        return True, False
    return True, True


def _verify_paused_question_row(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    errors: list[str],
) -> tuple[bool, bool]:
    """Verify one ``turns`` row carrying ``paused_question_raw_json`` against proof rules and ``questions`` types."""
    job_key_val = str(row["job_key"])
    raw_proof = str(row["paused_question_raw_json"])
    try:
        proof = json.loads(raw_proof)
        if not isinstance(proof, dict) or set(proof) != PAUSED_PROOF_KEYS:
            raise ValueError("paused_question_delivery proof keys mismatch")
        if type(proof["version"]) is not int or proof["version"] != 1:
            raise ValueError("paused_question_delivery version != 1")
        if proof["backend"] not in PAUSED_QUESTIONS:
            raise ValueError(f"unsupported paused backend: {proof['backend']}")
        if proof["terminal_status"] != "interrupted":
            raise ValueError("paused terminal_status != interrupted")
        for flag in ("pause_confirmed", "input_closed", "cleanup_confirmed"):
            if proof[flag] is not True:
                raise ValueError(f"paused flag {flag} is not True")
        ids = proof["request_ids"]
        if not isinstance(ids, list) or not ids:
            raise ValueError("paused request_ids empty or non-list")
        if len({(type(v), v) for v in ids}) != len(ids):
            raise ValueError("paused request_ids contain duplicate (type, value)")

        payload = json.loads(str(row["payload_json"]))
        text_sha = payload.get("paused_question_text_sha256")
        final_text = str(row["final_text"] or "")
        if isinstance(text_sha, str) and text_sha and final_text:
            actual_sha = hashlib.sha256(final_text.encode("utf-8")).hexdigest()
            if actual_sha != text_sha:
                raise ValueError("paused_question_text_sha256 mismatch")

        # Verify request_id Python types (int vs str) in questions table match proof["request_ids"] exactly.
        q_rows = conn.execute(
            "SELECT request_id_json, payload_json FROM questions WHERE job_id = ? AND topic_id = ? AND legacy_chat_id = ?",
            (int(row["job_id"]), str(row["topic_id"]), str(row["legacy_chat_id"])),
        ).fetchall()
        matched_ids: list[object] = []
        for qrow in q_rows:
            qpayload = json.loads(str(qrow["payload_json"]))
            if qpayload.get("native_paused_question") is not True:
                continue
            req_json = qrow["request_id_json"]
            if req_json is None:
                raise ValueError("native_paused_question missing request_id_json")
            matched_ids.append(json.loads(str(req_json)))
        if matched_ids:
            got_sig = sorted((type(v).__name__, str(v)) for v in matched_ids)
            want_sig = sorted((type(v).__name__, str(v)) for v in ids)
            if got_sig != want_sig:
                raise ValueError(f"paused request_id set mismatch: {got_sig} != {want_sig}")
    except (KeyError, TypeError, ValueError) as exc:
        errors.append(f"layer3 turns({job_key_val}) paused_question check failed: {exc}")
        return True, False
    return True, True


def _verify_live_question_row(row: sqlite3.Row, errors: list[str]) -> tuple[bool, bool]:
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
        if type(proof["generation"]) is not int:
            raise ValueError("live_question_proof generation is not int")
        if row["request_id_json"] is None:
            raise ValueError("live question missing request_id_json")
        req_id = json.loads(str(row["request_id_json"]))
        if type(proof["request_id"]) is not type(req_id) or proof["request_id"] != req_id:
            raise ValueError(f"live request_id type/value mismatch: {proof['request_id']!r} != {req_id!r}")
        qs = json.loads(str(row["questions_json"]))
        # Must use default JSON separators (', ', ': ') matching native_questions.live_control.
        q_sha = hashlib.sha256(json.dumps(qs, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        if q_sha != proof["questions_sha256"]:
            raise ValueError("questions_sha256 mismatch")
    except (KeyError, TypeError, ValueError) as exc:
        errors.append(f"layer3 questions({token}) live_question_proof check failed: {exc}")
        return True, False
    return True, True


def _verify_layer3_signatures(
    root: Path,
    conn: sqlite3.Connection,
    now: float,
    workers: int = state_import.DEFAULT_WORKERS,
) -> tuple[bool, int, int, list[str]]:
    errors: list[str] = []
    checked = 0
    failed = 0
    cutoff_14d = now - FOURTEEN_DAYS

    # Active turn keys for prioritizing live verification even if updated_at > 14 days ago.
    active_job_keys = {
        str(r[0])
        for r in conn.execute(
            "SELECT job_key FROM turns WHERE status IN ('queued','running','submitting','waiting_user','uncertain') "
            "OR outbox_state <> ''"
        ).fetchall()
    }

    # 1. verified_results (recent 14d + any belonging to active turns).
    vr_rows = list(conn.execute(
        "SELECT record_kind, lookup_key, job_key, raw_json, updated_at FROM verified_results "
        "WHERE record_kind = 'result' AND updated_at >= ?",
        (cutoff_14d,),
    ).fetchall())
    seen_vr = {str(r["lookup_key"]) for r in vr_rows}
    if active_job_keys:
        for row in conn.execute(
            "SELECT record_kind, lookup_key, job_key, raw_json, updated_at FROM verified_results "
            "WHERE record_kind = 'result' AND job_key <> ''"
        ).fetchall():
            if str(row["job_key"]) in active_job_keys and str(row["lookup_key"]) not in seen_vr:
                seen_vr.add(str(row["lookup_key"]))
                vr_rows.append(row)

    # Pre-read matching source files concurrently so byte-for-byte comparison does not serialize NFS reads.
    def read_vr_src(lookup_key: str) -> tuple[str, str | None, str | None]:
        src_file = root / "verified-results" / f"{lookup_key}.json"
        if not src_file.is_file() or src_file.is_symlink():
            return lookup_key, None, None
        try:
            return lookup_key, src_file.read_text(encoding="utf-8"), None
        except OSError as exc:
            return lookup_key, None, str(exc)

    src_bytes_map: dict[str, tuple[str | None, str | None]] = {}
    pool_workers = max(1, min(workers, 16))
    with ThreadPoolExecutor(max_workers=pool_workers) as pool:
        for lk, raw_src, err_src in pool.map(read_vr_src, [str(r["lookup_key"]) for r in vr_rows]):
            src_bytes_map[lk] = (raw_src, err_src)

    for row in vr_rows:
        lk = str(row["lookup_key"])
        raw_src, err_src = src_bytes_map.get(lk, (None, None))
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

    # 2. turns.paused_question_raw_json (all active + recent 14d).
    for row in conn.execute(
        "SELECT job_key, job_id, topic_id, legacy_chat_id, final_text, paused_question_raw_json, payload_json "
        "FROM turns WHERE paused_question_raw_json IS NOT NULL "
        "AND (updated_at >= ? OR status IN ('queued','running','submitting','waiting_user','uncertain') OR outbox_state <> '')",
        (cutoff_14d,),
    ).fetchall():
        was_checked, ok = _verify_paused_question_row(conn, row, errors)
        if was_checked:
            checked += 1
            if not ok:
                failed += 1

    # 3. questions.live_question_proof_raw_json (all open + recent 14d).
    for row in conn.execute(
        "SELECT token, request_id_json, live_question_proof_raw_json, questions_json "
        "FROM questions WHERE live_question_proof_raw_json IS NOT NULL "
        "AND (updated_at >= ? OR status IN ('pending','submitting','uncertain'))",
        (cutoff_14d,),
    ).fetchall():
        was_checked, ok = _verify_live_question_row(row, errors)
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
    # 1. owner-ledger.json singleton equivalence via core.owner_ledger.summary.
    file_rec = owner_ledger.read(root)
    db_kv = conn.execute(
        "SELECT value_json FROM kv_settings WHERE namespace = 'owner_ledger' AND key = 'ledger'"
    ).fetchone()
    db_rec = json.loads(str(db_kv["value_json"])) if db_kv is not None else {}
    if owner_ledger.summary(file_rec) != owner_ledger.summary(db_rec):
        errors.append("layer4 owner_ledger summary mismatch between file and db")
        return False

    # 2. Active turns equivalence (queued/running/submitting/waiting_user/uncertain) using concurrent file reads.
    file_active: set[tuple[str, int, str, str]] = set()
    turn_candidates: list[tuple[str, Path, str]] = []
    for rel_dir in ("jobs", "queued"):
        folder = root / rel_dir
        if folder.is_symlink() or not folder.is_dir():
            continue
        for entry in os.scandir(folder):
            if not entry.name.endswith(".json") or state_import._is_temp_name(entry.name) or entry.is_symlink():
                continue
            turn_candidates.append((rel_dir, Path(entry.path), entry.name))

    def read_active_turn(item: tuple[str, Path, str]) -> tuple[str, int, str, str] | None:
        rel_dir, path, fname = item
        parsed, _, err = state_import._read_json_file(path)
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
    hot_jobs_dir = root / "jobs"
    if hot_jobs_dir.is_dir() and not hot_jobs_dir.is_symlink():
        shadowed: set[tuple[str, int, str, str]] = set()
        for item in file_active:
            hot_path = hot_jobs_dir / f"{item[0]}.json"
            if hot_path.is_file() and not hot_path.is_symlink():
                parsed, _, err = state_import._read_json_file(hot_path)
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
    q_dir = root / "questions"
    if q_dir.is_dir() and not q_dir.is_symlink():
        for entry in os.scandir(q_dir):
            if not entry.name.endswith(".json") or state_import._is_temp_name(entry.name) or entry.is_symlink():
                continue
            parsed, _, err = state_import._read_json_file(Path(entry.path))
            if err is not None or not isinstance(parsed, dict):
                continue
            st_val = state_import._as_str(parsed.get("status"), "")
            if st_val in OPEN_QUESTION_STATUSES:
                tok = state_import._as_str(parsed.get("token"), state_import._strip_json_stem(entry.name))
                req_val = parsed.get("request_id")
                file_pending[tok] = (
                    state_import._as_str(parsed.get("topic_id"), ""),
                    st_val,
                    type(req_val).__name__ if req_val is not None else None,
                    req_val,
                    parsed.get("summary"),
                    tuple(parsed.get("source_topics") or ()),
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
        # Verify provenance T<num> references resolve cleanly in topics(topic_number).
        for ref in src_topics:
            match = TOPIC_NUM_RE.match(str(ref).strip())
            if match:
                tnum = int(match.group(1))
                if tnum in topic_by_num and not topic_by_num[tnum]:
                    errors.append(f"layer4 broken topic_number resolution for {ref}")
                    return False

    if file_pending != db_pending:
        errors.append(f"layer4 pending questions mismatch: file={len(file_pending)} db={len(db_pending)}")
        return False
    return True


def _verify_domain_memstore(root: Path, conn: sqlite3.Connection, errors: list[str]) -> bool:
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
    # Verify code and alias resolution equivalence against memstore.find for active entries.
    for code, ref in sorted(file_codes.items()):
        if not ref:
            continue
        found = memstore.find(root, code)
        if found is None:
            continue
        if ref not in db_memories:
            errors.append(f"layer4 memory code {code} -> {ref} missing from db memories")
            return False
        drow = db_memories[ref]
        if str(drow["body"]) != str(found.text):
            errors.append(f"layer4 memory code {code} body mismatch")
            return False

    for old_ref, target_ref in sorted(file_aliases.items()):
        if db_aliases.get(old_ref) != target_ref:
            errors.append(f"layer4 memory alias {old_ref} mismatch")
            return False
    return True


def _verify_layer4_integrity_and_domain(
    root: Path,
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
    max_tnum = int(conn.execute("SELECT COALESCE(MAX(topic_number), 0) FROM topics").fetchone()[0])
    max_jid = int(conn.execute("SELECT COALESCE(MAX(job_id), 0) FROM turns").fetchone()[0])
    if int(meta.get("next_topic_number", "0")) <= max_tnum:
        errors.append(f"layer4 next_topic_number ({meta.get('next_topic_number')}) <= max topic_number ({max_tnum})")
        meta_ok = False
    if int(meta.get("next_job_id", "0")) <= max_jid:
        errors.append(f"layer4 next_job_id ({meta.get('next_job_id')}) <= max job_id ({max_jid})")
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
    unit_hashes, round2_units, warnings_by_rel = _load_import_sidecar(db_path)

    conn = _open_readonly(db_path)
    try:
        l1_ok, l2_ok, table_counts, hashed_units, cold_reused, errs12 = _verify_layer1_and_layer2(
            root, conn, workers, unit_hashes, round2_units, warnings_by_rel, now
        )
        l3_ok, sig_checked, sig_failed, errs3 = _verify_layer3_signatures(root, conn, now, workers=workers)
        l4_ok, integrity_ok, domain_checks, errs4 = _verify_layer4_integrity_and_domain(root, conn, now)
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
    imp.add_argument("-m", dest="run_migrate", action="store_true", help="导入前先对副本执行 core/migrate.py")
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
        for err in result.errors[:20]:
            print(f"  - {err}")
        if len(result.errors) > 20:
            print(f"  ... ({len(result.errors) - 20} more errors omitted)")
    return 0 if result.ok else 1


if __name__ == "__main__":
    sys.exit(main())
