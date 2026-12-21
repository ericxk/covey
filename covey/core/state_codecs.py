"""Pure 24-table row codecs and strict allowlist path routing for the state adapter.

Keeps all column mappings, JSON preservation rules (signed ``request_id_json``, ``paused_question_raw_json``
NULL vs ``{}``, verbatim ``verified_results.raw_json``, provenance keys and ``branch_json`` 7-key layout),
and file-vs-DB path allowlists in one pure module with zero I/O and zero upward imports.
"""
from __future__ import annotations

from dataclasses import dataclass
import datetime as _dt
import json
from pathlib import Path
import re
import time

# Top-level singleton JSON files stored in kv_settings(namespace, key).
TOP_KV_FILES: dict[str, tuple[str, str]] = {
    "bot-identity.json": ("identity", "bot-identity"),
    "owner-identity.json": ("identity", "owner-identity"),
    "owner-chat.json": ("identity", "owner-chat"),
    "owner-chats.json": ("identity", "owner-chats"),
    "owner-pairing.json": ("pairing", "owner-pairing"),
    "pair-login.json": ("pairing", "pair-login"),
    "sidebar-prefs.json": ("sidebar", "prefs"),
    "owner-ledger.json": ("owner_ledger", "ledger"),
    "main-thread.json": ("core", "main-thread"),
    "board-priority.json": ("core", "board-priority"),
    "wait-remind.json": ("core", "wait-remind"),
    "project-style.json": ("core", "project-style"),
    "project-slash.json": ("core", "project-slash"),
    "skill-scope-bound.json": ("core", "skill-scope-bound"),
    "avatars.json": ("core", "avatars"),
    "repos.json": ("core", "repos"),
    "home.json": ("core", "home"),
    "path-observations.json": ("core", "path-observations"),
    "workspace-config.json": ("core", "workspace-config"),
    "launch-defaults.json": ("launch_defaults", "default"),
    "model-settings.json": ("model_settings", "legacy-default"),
    "model-usage.json": ("core", "model-usage"),
    "welcome.json": ("core", "welcome"),
    "assist-state.json": ("core", "assist-state"),
    "autonomy-recap.json": ("core", "autonomy-recap"),
    "autonomy-scope.json": ("core", "autonomy-scope"),
    "source-book.json": ("core", "source-book"),
    "source-notes.json": ("core", "source-notes"),
    "maintenance-status.json": ("core", "maintenance-status"),
    "memory-tidy.json": ("memory", "tidy"),
    "memory-candidates.json": ("legacy_memory", "candidates"),
    "memory-harvest.json": ("legacy_memory", "harvest"),
    "principles.json": ("legacy_memory", "principles"),
}

# Only these three identity singletons maintain an offline read-only mirror on disk for down_notice.py.
IDENTITY_MIRROR_FILES: dict[str, str] = {
    "bot-identity": "bot-identity.json",
    "owner-identity": "owner-identity.json",
    "owner-chat": "owner-chat.json",
}

KV_DIRS: dict[str, str] = {
    "groups": "group",
    "spaces": "space",
    "launch-defaults": "launch_defaults",
    "model-settings": "model_settings",
}

WEB_KV_FILES: frozenset[str] = frozenset({
    "fetched.json",
    "peer.json",
    "sent.json",
    "pair-login.json",
    "node-joins.json",
    "device-checks.json",
    "joins.json",
    "checks.json",
    "note-overwrite-tokens.json",
    "images.json",
})

MEMORY_KV_FILES: frozenset[str] = frozenset({
    "dedup.json",
    "synonyms.json",
    "heard.json",
    "weekly.json",
    "imports.json",
})

WORKFLOW_DIRS: dict[str, str] = {
    "butler-asks": "butler_ask",
    "collab": "collab",
    "batch-switch": "batch_switch",
    "owner-send": "owner_send",
    "limit-notices": "limit_notice",
    "artifact-deliveries": "artifact_delivery",
    "turn-ends": "turn_end",
    "quick-asks": "quick_ask",
    "reply-docs": "reply_doc",
}

# Strict allowlist for proxy/ subdirectories: settings, contacts, setup-*, send_login, reply-checks, web,
# send-as-user and shots stay strictly on the file layer.
PROXY_ALLOWED_DIRS: dict[str, str] = {
    "batches": "proxy_batch",
    "resend": "proxy_resend",
    "panels": "proxy_panel",
}

# Strict allowlist for main-thread/ subdirectories: requests/ and compacting/ remain file IPC.
MAIN_THREAD_ALLOWED_DIRS: dict[str, str] = {
    "opened": "butler_opened",
    "opened-calls": "butler_opened_call",
    "relays": "butler_relay",
    "dispatch": "dispatch_card",
    "tracks": "butler_track",
    "desk": "butler_desk",
}

BINDING_DIRS: dict[str, str] = {
    "browse-cards": "browse_card",
    "answer-cards": "answer_card",
    "fold-cards": "fold_card",
    "launch-forms": "launch_form",
    "switch-forms": "switch_form",
    "rewind-forms": "rewind_form",
    "status-cards": "status_card",
    "weekly-usage-cards": "weekly_usage_card",
    "digest-boards": "digest_board",
    "workspace-managers": "legacy_panel",
    "settings-cards": "legacy_panel",
    "group-managers": "legacy_panel",
    "main-thread-panels": "legacy_panel",
    "dashboard-links": "legacy_panel",
}

RUNTIME_DIRS: dict[str, str] = {
    "quota": "quota",
    "native-session-guards": "session_guard",
    "system-rules-sessions": "system_rules_session",
    "policy-stops": "policy_stop",
    "policy-inbox": "policy_inbox",
    "backend-health": "backend_health",
    "acp-offers": "acp_offer",
}

AGY_ALLOWED_FILES: dict[str, str] = {
    "state.json": "account_status",
    "sessions.json": "account_session",
    "turns.jsonl": "account_turns",
}

DEVICE_ALLOWED_FILES: dict[str, str] = {
    "hello.json": "device_hello",
    "profile.json": "device_profile",
    "health.json": "device_health",
    "pending-reap.json": "device_pending_reap",
}

TIMER_DIRS: dict[str, str] = {
    "revisits": "revisit",
    "bg": "bg",
    "schedules": "schedule",
}

INTERACTION_DIRS: dict[str, str] = {
    "held-notes": "held_note",
    "interaction-deliveries": "delivery",
}

CLIENT_OP_DIRS: dict[str, tuple[str, float]] = {
    "delivery-receipts": ("delivery_receipt", 60.0 * 86400.0),
    "inbound-messages": ("inbound", 7.0 * 86400.0),
    "stranger-replies": ("stranger", 7.0 * 86400.0),
}

BRANCH_KEYS: tuple[str, ...] = (
    "state",
    "updated_at",
    "mode",
    "discard_reason",
    "origin_key",
    "last_merge_hash",
    "last_merge_at",
)

TOPIC_STANDARD_KEYS: frozenset[str] = frozenset({
    "topic_id",
    "topic_number",
    "workspace_name",
    "chat_id",
    "title",
    "custom_title",
    "slug",
    "harness_id",
    "binding_revision",
    "workdir",
    "home_start",
    "project",
    "delivery_mode",
    "branch",
    "retired",
    "answer_only",
    "revision",
    "started_at",
    "updated_at",
})

TURN_REL_PATH_KEYS: tuple[str, ...] = (
    "trace_path",
    "result_file_path",
    "diff_artifact_path",
    "raw_reply_artifact_path",
)

AUTO_ADVANCE_KEYS: tuple[str, ...] = (
    "night_auto",
    "night_auto_held",
    "night_auto_control",
    "night_auto_override_of",
)

_MONTH_RE = re.compile(r"^\d{4}-\d{2}$")
_POLICY_SOURCE_RE = re.compile(r"^policy-source.*\.json$")
_MULTI_CHAT_FILES: tuple[tuple[str, str], ...] = (
    ("digest", "digest"),
    ("pinned-overview", "pinned_overview"),
    ("pinned-topics", "pinned_topics"),
    ("top-notices", "top_notice"),
)


@dataclass(frozen=True)
class RouteTarget:
    """Normalized routing descriptor mapping one state-relative file path to a 24-table target."""

    route_kind: str
    table: str
    key: str = ""
    sub_kind: str = ""
    extra: str = ""


@dataclass(frozen=True)
class DirRoute:
    """Normalized routing descriptor mapping one state-relative folder to a 24-table slice."""

    route_kind: str
    table: str
    sub_kind: str = ""
    prefix: str = ""
    extra: str = ""


def compact_json(value, sort_keys: bool = False) -> str:
    """Compact UTF-8 JSON serializer matching the state importer's canonical format."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=sort_keys)


def as_int(value, default: int = 0) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        stripped = value.strip()
        if stripped and (stripped.isdigit() or (stripped[0] in "+-" and stripped[1:].isdigit())):
            return int(stripped)
    return default


def as_float(value, default: float = 0.0) -> float:
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return default
        try:
            return float(text)
        except ValueError:
            pass
        try:
            when = _dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
            return when.timestamp()
        except ValueError:
            return default
    return default


def as_str(value, default: str = "") -> str:
    return value if isinstance(value, str) else (default if value is None else str(value))


def client_op_status(doc: dict) -> str:
    """The ``client_ops`` status of a marker's record: done once it completed or noted a fate (what the inbound ledger
    reads as handled), claimed while a holder has it in flight, else what the record says (done when it says nothing).
    """
    if any(doc.get(field) for field in ("completed", "fate")):  # Two marks of a handled event, not one field's aliases.
        return "done"
    if doc.get("in_flight") is True:
        return "claimed"
    status = doc.get("status")
    return status if isinstance(status, str) and status else "done"


def relativize_path(state_dir: Path, raw: str) -> str:
    """Store state-internal artifact paths relative to ``state_dir`` while keeping external paths verbatim."""
    if not raw or not isinstance(raw, str):
        return ""
    candidate = Path(raw)
    if not candidate.is_absolute():
        return raw
    base = Path(state_dir)
    for root in (base, base.resolve()):
        try:
            return candidate.relative_to(root).as_posix()
        except ValueError:
            continue
    return raw


def absolutize_path(state_dir: Path, raw: str) -> str:
    """Restore a state-relative artifact path stored in SQLite back to an absolute path under ``state_dir``."""
    if not raw or not isinstance(raw, str):
        return ""
    candidate = Path(raw)
    if candidate.is_absolute():
        return raw
    return str(Path(state_dir) / candidate)


def extract_card_seq(doc: dict | None) -> dict | None:
    """Extract monotonic ``card_sequences`` payload from a record dict when present."""
    if not isinstance(doc, dict):
        return None
    card_id = doc.get("card_id")
    seq = as_int(doc.get("sequence", doc.get("card_sequence")), 0)
    cfg = as_int(doc.get("config_sequence"), 0)
    if not (isinstance(card_id, str) and card_id):
        nested = doc.get("card")
        if isinstance(nested, dict):
            card_id = nested.get("card_id")
            seq = as_int(nested.get("sequence", nested.get("card_sequence")), 0)
            cfg = as_int(nested.get("config_sequence"), 0)
    if not (isinstance(card_id, str) and card_id) or (seq <= 0 and cfg <= 0):
        return None
    return {
        "channel_id": as_str(doc.get("channel_id"), "feishu") or "feishu",
        "card_id": card_id,
        "seq": max(0, seq),
        "config_seq": max(0, cfg),
    }


def _strip_stem(name: str) -> str:
    if name.endswith(".json.gz"):
        return name[:-8]
    if name.endswith(".json"):
        return name[:-5]
    return name


def _is_temp_name(name: str) -> bool:
    return (
        not name
        or name.startswith(".")
        or name.endswith(".tmp")
        or name.endswith(".lock")
        or name in ("FORMAT",)
    )


def encode_topic_row(
    topic_id: str,
    doc: dict,
    *,
    existing_gist_json: str = "{}",
    existing_group_context=None,
    now: float | None = None,
) -> dict:
    """Encode a ``topics/<id>/topic.json`` document into a ``topics`` table row preserving all keys."""
    ts_now = time.time() if now is None else now
    tid = as_str(doc.get("topic_id"), topic_id) or topic_id
    project = doc.get("project") if isinstance(doc.get("project"), dict) else {}
    branch = doc.get("branch") if isinstance(doc.get("branch"), dict) else None
    branch_kept: dict = {}
    if branch is not None:
        for bkey in BRANCH_KEYS:
            if bkey in branch:
                branch_kept[bkey] = branch[bkey]
        for bkey, bval in branch.items():
            if bkey not in branch_kept:
                branch_kept[bkey] = bval
    extra = {k: v for k, v in doc.items() if k not in TOPIC_STANDARD_KEYS}
    if "custom_title" in doc:
        extra["custom_title"] = doc["custom_title"]
        if "title" in doc and doc.get("title") != doc.get("custom_title"):
            extra["_raw_title"] = doc["title"]
    if project and any(k not in ("id", "role") for k in project):
        extra["_project_extra"] = {k: v for k, v in project.items() if k not in ("id", "role")}
    if existing_group_context is not None and "group_context" not in extra:
        extra["group_context"] = existing_group_context
    custom_title = as_str(doc.get("custom_title"), "")
    title = custom_title or as_str(doc.get("title"), "")
    return {
        "topic_id": tid,
        "topic_number": as_int(doc.get("topic_number"), 0),
        "workspace_id": as_str(doc.get("workspace_name"), "default") or "default",
        "legacy_chat_id": as_str(doc.get("chat_id"), ""),
        "title": title,
        "slug": as_str(doc.get("slug"), ""),
        "gist_json": existing_gist_json or "{}",
        "harness_id": as_str(doc.get("harness_id"), ""),
        "binding_revision": as_int(doc.get("binding_revision"), 0),
        "workdir": as_str(doc.get("workdir"), ""),
        "home_start": 1 if doc.get("home_start") else 0,
        "project_id": as_str(project.get("id"), ""),
        "project_role": as_str(project.get("role"), ""),
        "delivery_mode": as_str(doc.get("delivery_mode"), ""),
        "branch_json": compact_json(branch_kept, sort_keys=True) if branch_kept else "{}",
        "retired": as_str(doc.get("retired"), ""),
        "answer_only": 1 if doc.get("answer_only") else 0,
        "extra_json": compact_json(extra, sort_keys=True),
        "revision": max(1, as_int(doc.get("revision"), 1)),
        "started_at": as_float(doc.get("started_at"), 0.0),
        "updated_at": as_float(doc.get("updated_at"), ts_now),
    }


def decode_topic_row(row: dict) -> dict:
    """Reconstruct the ``topic.json`` dict from a ``topics`` table row."""
    extra = json.loads(row.get("extra_json") or "{}")
    if not isinstance(extra, dict):
        extra = {}
    doc = {k: v for k, v in extra.items() if k not in ("group_context", "_raw_title", "_project_extra")}
    doc["topic_id"] = row["topic_id"]
    if row.get("topic_number"):
        doc["topic_number"] = int(row["topic_number"])
    if row.get("workspace_id"):
        doc["workspace_name"] = row["workspace_id"]
    if row.get("legacy_chat_id"):
        doc["chat_id"] = row["legacy_chat_id"]
    if "_raw_title" in extra:
        doc["title"] = extra["_raw_title"]
    elif row.get("title") and "custom_title" not in doc:
        doc["title"] = row["title"]
    if row.get("slug"):
        doc["slug"] = row["slug"]
    if row.get("harness_id"):
        doc["harness_id"] = row["harness_id"]
    if row.get("binding_revision"):
        doc["binding_revision"] = int(row["binding_revision"])
    if row.get("workdir"):
        doc["workdir"] = row["workdir"]
    if row.get("home_start"):
        doc["home_start"] = True
    if any(row.get(k) for k in ("project_id", "project_role")) or "_project_extra" in extra:
        proj = dict(extra.get("_project_extra") or {})
        if row.get("project_id"):
            proj["id"] = row["project_id"]
        if row.get("project_role"):
            proj["role"] = row["project_role"]
        doc["project"] = proj
    if row.get("delivery_mode"):
        doc["delivery_mode"] = row["delivery_mode"]
    branch = json.loads(row.get("branch_json") or "{}")
    if isinstance(branch, dict) and branch:
        doc["branch"] = branch
    if row.get("retired"):
        doc["retired"] = row["retired"]
    if row.get("answer_only"):
        doc["answer_only"] = True
    if row.get("started_at") and "started_at" not in doc:
        doc["started_at"] = row["started_at"]
    if row.get("updated_at") and "updated_at" not in doc:
        doc["updated_at"] = row["updated_at"]
    return doc


def encode_turn_row(
    state_dir: Path,
    job_key: str,
    doc: dict,
    *,
    archived_month: str = "",
    now: float | None = None,
) -> dict:
    """Encode a job/queued record dict into a ``turns`` row preserving ``paused_question_raw_json`` NULL vs ``{}``."""
    ts_now = time.time() if now is None else now
    key = as_str(doc.get("key"), job_key) or job_key
    has_paused = "paused_question_delivery" in doc and doc["paused_question_delivery"] is not None
    paused_raw = compact_json(doc["paused_question_delivery"]) if has_paused else None
    timings = doc.get("timings") if isinstance(doc.get("timings"), dict) else {}
    parallel = doc.get("parallel_with") if isinstance(doc.get("parallel_with"), list) else []
    live_state = doc.get("live_state") if isinstance(doc.get("live_state"), dict) else {}
    trace_summary = doc.get("trace_summary") if isinstance(doc.get("trace_summary"), dict) else {}
    payload = {}
    for k, v in doc.items():
        if k in ("final_text", "timings", "paused_question_delivery"):
            continue
        if k in TURN_REL_PATH_KEYS and isinstance(v, str):
            payload[k] = relativize_path(state_dir, v)
        else:
            payload[k] = v
    trace_path = relativize_path(state_dir, as_str(doc.get("trace_path"), ""))
    created_at = as_float(doc.get("created_at"), ts_now)
    updated_at = as_float(doc.get("updated_at"), created_at)
    return {
        "job_key": key,
        "job_id": as_int(doc.get("job_id"), 0),
        "topic_id": as_str(doc.get("topic_id"), ""),
        "legacy_chat_id": as_str(doc.get("chat_id"), ""),
        "request_id": as_str(doc.get("request_id"), ""),
        "status": as_str(doc.get("status"), "done") or "done",
        "execution_status": as_str(doc.get("execution_status"), ""),
        "backend": as_str(doc.get("backend"), ""),
        "model": as_str(doc.get("model"), ""),
        "effort": as_str(doc.get("effort"), ""),
        "session_id": as_str(doc.get("session_id"), ""),
        "retry_of": as_int(doc.get("retry_of"), 0),
        "merged_into_job_id": as_int(doc.get("merged_into_job_id"), 0),
        "track": as_int(doc.get("track"), 0),
        "track_seq": as_int(doc.get("track_seq"), 0),
        "parallel_with_json": compact_json(parallel, sort_keys=True),
        "live_state_json": compact_json(live_state, sort_keys=True),
        "trace_summary_json": compact_json(trace_summary, sort_keys=True),
        "trace_path": trace_path,
        "tool_step_count": as_int(doc.get("tool_step_count"), 0),
        "outbox_state": as_str(doc.get("outbox_state"), ""),
        "outbox_attempts": as_int(doc.get("outbox_attempts"), 0),
        "outbox_next_at": as_float(doc.get("outbox_next_at"), 0.0),
        "delivery_ok": 1 if doc.get("delivery_ok") else 0,
        "question_delivery_ok": 1 if doc.get("question_delivery_ok") else 0,
        "paused_question_raw_json": paused_raw,
        "final_text": as_str(doc.get("final_text"), ""),
        "policy_guard_finalized": 1 if doc.get("policy_guard_finalized") else 0,
        "timings_json": compact_json(timings, sort_keys=True),
        "payload_json": compact_json(payload),
        "archived_month": archived_month or as_str(doc.get("archived_month"), ""),
        "revision": max(1, as_int(doc.get("revision"), 1)),
        "created_at": created_at,
        "updated_at": updated_at,
    }


def decode_turn_row(state_dir: Path, row: dict) -> dict:
    """Reconstruct a job record dict from a ``turns`` row with absolute artifact paths restored."""
    payload = json.loads(row.get("payload_json") or "{}")
    doc = dict(payload) if isinstance(payload, dict) else {}
    doc.setdefault("key", row["job_key"])
    if row.get("job_id") and "job_id" not in doc:
        doc["job_id"] = int(row["job_id"])
    if row.get("topic_id") and "topic_id" not in doc:
        doc["topic_id"] = row["topic_id"]
    if row.get("legacy_chat_id") and "chat_id" not in doc:
        doc["chat_id"] = row["legacy_chat_id"]
    if row.get("status"):
        doc["status"] = row["status"]
    if row.get("final_text") or "final_text" in row:
        if row.get("final_text"):
            doc["final_text"] = row["final_text"]
    timings = json.loads(row.get("timings_json") or "{}")
    if isinstance(timings, dict) and timings:
        doc["timings"] = timings
    if row.get("paused_question_raw_json") is not None:
        doc["paused_question_delivery"] = json.loads(row["paused_question_raw_json"])
    if row.get("trace_path"):
        doc["trace_path"] = absolutize_path(state_dir, row["trace_path"])
    for path_key in TURN_REL_PATH_KEYS:
        val = doc.get(path_key)
        if isinstance(val, str) and val:
            doc[path_key] = absolutize_path(state_dir, val)
    if row.get("revision"):
        doc["revision"] = int(row["revision"])
    return doc


def encode_question_row(token: str, doc: dict, now: float | None = None) -> dict:
    """Encode a ``questions/<token>.json`` document into a ``questions`` row preserving proof & type fidelity."""
    ts_now = time.time() if now is None else now
    tok = as_str(doc.get("token"), token) or token
    has_req = "request_id" in doc and doc["request_id"] is not None
    req_text = as_str(doc["request_id"], "") if has_req else ""
    req_json = json.dumps(doc["request_id"], ensure_ascii=False) if has_req else None
    has_proof = "live_question_proof" in doc and doc["live_question_proof"] is not None
    proof_raw = compact_json(doc["live_question_proof"]) if has_proof else None
    q_list = doc.get("questions") if isinstance(doc.get("questions"), list) else []
    answers = doc.get("answers") if isinstance(doc.get("answers"), dict) else {}
    triage = doc.get("triage") if isinstance(doc.get("triage"), dict) else {}
    auto_adv = {k: doc[k] for k in AUTO_ADVANCE_KEYS if k in doc}
    payload = {
        k: v for k, v in doc.items()
        if k not in ("questions", "answers", "triage", "live_question_proof")
    }
    created_at = as_float(doc.get("created_at"), ts_now)
    updated_at = as_float(doc.get("updated_at"), created_at)
    return {
        "token": tok,
        "topic_id": as_str(doc.get("topic_id"), ""),
        "legacy_chat_id": as_str(doc.get("chat_id"), ""),
        "job_id": as_int(doc.get("job_id"), 0),
        "job_key": as_str(doc.get("job_key"), ""),
        "request_id": req_text,
        "request_id_json": req_json,
        "status": as_str(doc.get("status"), "pending") or "pending",
        "kind": as_str(doc.get("kind"), "decision") or "decision",
        "blocking": 0 if doc.get("blocking") is False else 1,
        "origin": as_str(doc.get("origin"), ""),
        "delivery_state": as_str(doc.get("delivery_state"), ""),
        "continuation_job_id": as_int(doc.get("continuation_job_id"), 0),
        "live_question_proof_raw_json": proof_raw,
        "questions_json": json.dumps(q_list, ensure_ascii=False),
        "answers_json": compact_json(answers, sort_keys=True),
        "triage_json": compact_json(triage, sort_keys=True),
        "auto_advance_json": compact_json(auto_adv, sort_keys=True),
        "payload_json": compact_json(payload),
        "revision": max(1, as_int(doc.get("revision"), 1)),
        "created_at": created_at,
        "updated_at": updated_at,
    }


def decode_question_row(row: dict) -> dict:
    """Reconstruct a question record dict from a ``questions`` row preserving ``int``/``str`` ``request_id``."""
    payload = json.loads(row.get("payload_json") or "{}")
    doc = dict(payload) if isinstance(payload, dict) else {}
    doc.setdefault("token", row["token"])
    if row.get("topic_id") and "topic_id" not in doc:
        doc["topic_id"] = row["topic_id"]
    if row.get("legacy_chat_id") and "chat_id" not in doc:
        doc["chat_id"] = row["legacy_chat_id"]
    if row.get("status"):
        doc["status"] = row["status"]
    if row.get("request_id_json") is not None:
        doc["request_id"] = json.loads(row["request_id_json"])
    if "questions_json" in row and row["questions_json"] is not None:
        doc["questions"] = json.loads(row["questions_json"])
    if "answers_json" in row and row["answers_json"] is not None:
        answers = json.loads(row["answers_json"])
        if answers or "answers" in doc:
            doc["answers"] = answers
    if "triage_json" in row and row["triage_json"] is not None:
        triage = json.loads(row["triage_json"])
        if triage:
            doc["triage"] = triage
    if row.get("live_question_proof_raw_json") is not None:
        doc["live_question_proof"] = json.loads(row["live_question_proof_raw_json"])
    if row.get("revision"):
        doc["revision"] = int(row["revision"])
    return doc


def encode_checkpoint_row(job_key: str, doc: dict, now: float | None = None) -> dict:
    ts_now = time.time() if now is None else now
    return {
        "job_key": job_key,
        "topic_id": as_str(doc.get("topic_id"), ""),
        "phase": as_str(doc.get("phase"), ""),
        "next_step": as_str(doc.get("next_step"), ""),
        "requires_user": 1 if doc.get("requires_user") is True else 0,
        "payload_json": compact_json(doc),
        "revision": max(1, as_int(doc.get("revision"), 1)),
        "updated_at": as_float(doc.get("updated_at"), ts_now),
    }


def decode_checkpoint_row(row: dict) -> dict:
    payload = json.loads(row.get("payload_json") or "{}")
    return dict(payload) if isinstance(payload, dict) else {}


def encode_project_row(
    project_id: str,
    doc: dict,
    style_rows: list[dict] | None = None,
    now: float | None = None,
) -> dict:
    """Encode ``projects/<id>.json`` into a ``projects`` row, preserving ``style_rows`` in ``config_json``."""
    ts_now = time.time() if now is None else now
    pid = as_str(doc.get("id"), project_id) or project_id
    threads = doc.get("threads") if isinstance(doc.get("threads"), list) else []
    joined = doc.get("joined") if isinstance(doc.get("joined"), dict) else {}
    config = dict(doc)
    if style_rows is not None:
        if style_rows:
            config["style_rows"] = style_rows
        else:
            config.pop("style_rows", None)
    created_at = as_float(doc.get("created_at"), ts_now)
    updated_at = as_float(doc.get("updated_at"), created_at)
    return {
        "project_id": pid,
        "name": as_str(doc.get("name"), pid) or pid,
        "mode": as_str(doc.get("mode"), "project") or "project",
        "state": as_str(doc.get("state"), "active") or "active",
        "state_reason": as_str(doc.get("state_reason"), ""),
        "legacy_chat_id": as_str(doc.get("chat_id"), ""),
        "lead_topic_id": as_str(doc.get("lead_topic_id"), ""),
        "threads_json": compact_json(threads, sort_keys=True),
        "joined_json": compact_json(joined, sort_keys=True),
        "config_json": compact_json(config, sort_keys=True),
        "revision": max(1, as_int(doc.get("revision"), 1)),
        "created_at": created_at,
        "updated_at": updated_at,
    }


def decode_project_row(row: dict) -> dict:
    """Reconstruct ``projects/<id>.json`` dict (excluding the internal ``style_rows`` carrier)."""
    config = json.loads(row.get("config_json") or "{}")
    doc = {k: v for k, v in config.items() if k != "style_rows"} if isinstance(config, dict) else {}
    doc.setdefault("id", row["project_id"])
    doc.setdefault("name", row["name"])
    doc.setdefault("mode", row["mode"])
    doc.setdefault("state", row["state"])
    if row.get("state_reason") and "state_reason" not in doc:
        doc["state_reason"] = row["state_reason"]
    if row.get("legacy_chat_id") and "chat_id" not in doc:
        doc["chat_id"] = row["legacy_chat_id"]
    if row.get("lead_topic_id") and "lead_topic_id" not in doc:
        doc["lead_topic_id"] = row["lead_topic_id"]
    if "threads" not in doc:
        doc["threads"] = json.loads(row.get("threads_json") or "[]")
    if "joined" not in doc:
        doc["joined"] = json.loads(row.get("joined_json") or "{}")
    return doc


def encode_interaction_row(kind: str, token: str, doc: dict, now: float | None = None) -> dict:
    ts_now = time.time() if now is None else now
    created_at = as_float(doc.get("created_at"), ts_now)
    updated_at = as_float(doc.get("updated_at"), created_at)
    return {
        "kind": kind,
        "token": token,
        "topic_id": as_str(doc.get("topic_id"), ""),
        "job_key": as_str(doc.get("job_key"), ""),
        "status": as_str(doc.get("status"), "pending") or "pending",
        "payload_json": compact_json(doc, sort_keys=True),
        "revision": max(1, as_int(doc.get("revision"), 1)),
        "created_at": created_at,
        "updated_at": updated_at,
    }


def decode_interaction_row(row: dict) -> dict:
    payload = json.loads(row.get("payload_json") or "{}")
    return dict(payload) if isinstance(payload, dict) else {}


def encode_timer_row(kind: str, timer_key: str, doc: dict, now: float | None = None) -> dict:
    ts_now = time.time() if now is None else now
    state_val = as_str(doc.get("state"), "")
    if not state_val and doc.get("enabled"):
        state_val = "enabled"
    due = as_float(doc.get("due_at"), as_float(doc.get("next_at"), 0.0))
    return {
        "kind": kind,
        "timer_key": timer_key,
        "topic_id": as_str(doc.get("topic_id"), ""),
        "state": state_val,
        "next_due_at": due,
        "payload_json": compact_json(doc, sort_keys=True),
        "revision": max(1, as_int(doc.get("revision"), 1)),
        "updated_at": as_float(doc.get("updated_at"), ts_now),
    }


def decode_timer_row(row: dict) -> dict:
    payload = json.loads(row.get("payload_json") or "{}")
    return dict(payload) if isinstance(payload, dict) else {}


def encode_workflow_row(
    kind: str,
    wf_id: str,
    doc,
    topic_id: str = "",
    now: float | None = None,
) -> dict:
    ts_now = time.time() if now is None else now
    is_dict = isinstance(doc, dict)
    tid = topic_id or (as_str(doc.get("topic_id"), "") if is_dict else "")
    jkey = as_str(doc.get("job_key"), "") if is_dict else ""
    if kind == "turn_end" and not jkey:
        jkey = wf_id
    state_val = ""
    if is_dict:
        state_val = as_str(doc.get("state"), "") or as_str(doc.get("status"), "")
    created_at = as_float(doc.get("created_at"), as_float(doc.get("started_at"), ts_now)) if is_dict else ts_now
    updated_at = as_float(doc.get("updated_at"), created_at) if is_dict else created_at
    return {
        "kind": kind,
        "wf_id": wf_id,
        "topic_id": tid,
        "job_key": jkey,
        "state": state_val,
        "payload_json": compact_json(doc),
        "revision": max(1, as_int(doc.get("revision"), 1)) if is_dict else 1,
        "created_at": created_at,
        "updated_at": updated_at,
    }


def decode_workflow_row(row: dict):
    return json.loads(row.get("payload_json") or "{}")


def encode_runtime_row(kind: str, item_key: str, value, now: float | None = None) -> dict:
    ts_now = time.time() if now is None else now
    return {
        "kind": kind,
        "item_key": item_key,
        "payload_json": compact_json(value, sort_keys=True),
        "revision": 1,
        "updated_at": ts_now,
    }


def decode_runtime_row(row: dict):
    return json.loads(row.get("payload_json") or "{}")


def encode_record_binding_row(binding_kind: str, suffix: str, doc: dict, now: float | None = None) -> dict:
    """Encode a record-style binding JSON file into a ``channel_bindings`` row matching the state importer."""
    ts_now = time.time() if now is None else now
    entity_id = as_str(doc.get("token"), "") or as_str(doc.get("topic_id"), "") or suffix
    message_id = as_str(doc.get("message_id"), "") or as_str(doc.get("card_message_id"), "")
    created_at = as_float(doc.get("created_at"), as_float(doc.get("sent_at"), ts_now))
    updated_at = as_float(doc.get("updated_at"), created_at)
    extra = dict(doc)
    extra["_binding_suffix"] = suffix
    return {
        "channel_id": as_str(doc.get("channel_id"), "feishu") or "feishu",
        "binding_kind": binding_kind,
        "entity_type": "record",
        "entity_id": entity_id,
        "chat_id": as_str(doc.get("chat_id"), ""),
        "thread_id": as_str(doc.get("thread_id"), ""),
        "root_message_id": as_str(doc.get("root_message_id"), ""),
        "message_id": message_id,
        "card_id": as_str(doc.get("card_id"), ""),
        "applink": as_str(doc.get("applink"), ""),
        "state": as_str(doc.get("state"), "") or as_str(doc.get("status"), ""),
        "extra_json": compact_json(extra, sort_keys=True),
        "created_at": created_at,
        "updated_at": updated_at,
    }


def decode_record_binding_row(row: dict) -> dict:
    extra = json.loads(row.get("extra_json") or "{}")
    if not isinstance(extra, dict):
        return {}
    return {k: v for k, v in extra.items() if k != "_binding_suffix"}


def encode_desk_row(topic_id: str, entry: dict, seen_at: float = 0.0, now: float | None = None) -> dict:
    """Encode one ``desk-state.json`` topic entry plus monotonic ``seen_at`` into a ``topic_desk`` row."""
    ts_now = time.time() if now is None else now
    desk_state = entry.get("desk_state")
    if desk_state not in ("open", "closed", "ephemeral"):
        desk_state = "open"
    raw_closed = entry.get("closed_at")
    closed_at = float(raw_closed) if (desk_state == "closed" and isinstance(raw_closed, (int, float)) and not isinstance(raw_closed, bool) and raw_closed > 0) else None
    unseen = entry.get("unseen_mark") if isinstance(entry.get("unseen_mark"), dict) else None
    unseen_at = None
    unseen_job = None
    if unseen is not None:
        raw_at = unseen.get("at")
        if isinstance(raw_at, (int, float)) and not isinstance(raw_at, bool) and raw_at > 0:
            unseen_at = float(raw_at)
            raw_job = unseen.get("job_id")
            unseen_job = int(raw_job) if isinstance(raw_job, int) and not isinstance(raw_job, bool) and raw_job > 0 else 0
    custody = entry.get("custody") if entry.get("custody") in ("delegated", "owner_driven") else ""
    return {
        "topic_id": topic_id,
        "desk_state": desk_state,
        "closed_at": closed_at,
        "reopened_at": max(0.0, as_float(entry.get("reopened_at"), 0.0)),
        "unseen_mark_at": unseen_at,
        "unseen_mark_job_id": unseen_job,
        "unseen_cleared_at": max(0.0, as_float(entry.get("unseen_cleared_at"), 0.0)),
        "custody": custody,
        "custody_by": as_str(entry.get("custody_by"), ""),
        "custody_at": max(0.0, as_float(entry.get("custody_at"), 0.0)),
        "seen_at": max(0.0, float(seen_at)),
        "revision": 1,
        "updated_at": as_float(entry.get("updated_at"), ts_now),
    }


def decode_desk_entry(row: dict) -> dict:
    """Reconstruct one ``desk-state.json['topics'][tid]`` dict from a ``topic_desk`` row."""
    out: dict = {"desk_state": row.get("desk_state") or "open"}
    if row.get("closed_at") is not None and out["desk_state"] == "closed":
        out["closed_at"] = float(row["closed_at"])
    if row.get("reopened_at"):
        out["reopened_at"] = float(row["reopened_at"])
    if row.get("unseen_mark_at") is not None:
        mark: dict = {"at": float(row["unseen_mark_at"])}
        if row.get("unseen_mark_job_id"):
            mark["job_id"] = int(row["unseen_mark_job_id"])
        out["unseen_mark"] = mark
    if row.get("unseen_cleared_at"):
        out["unseen_cleared_at"] = float(row["unseen_cleared_at"])
    if row.get("custody"):
        out["custody"] = row["custody"]
        if row.get("custody_by"):
            out["custody_by"] = row["custody_by"]
    if row.get("custody_at"):
        out["custody_at"] = float(row["custody_at"])
    if row.get("updated_at"):
        out["updated_at"] = float(row["updated_at"])
    return out


def _classify_root_file(name: str) -> RouteTarget | None:
    if name in TOP_KV_FILES:
        ns, key = TOP_KV_FILES[name]
        return RouteTarget("kv", "kv_settings", key=key, sub_kind=ns)
    if name == "desk-state.json":
        return RouteTarget("desk_state", "topic_desk")
    if name == "topic-seen.json":
        return RouteTarget("topic_seen", "topic_desk")
    if name == "topic-pins.json":
        return RouteTarget("topic_pins", "topic_pins")
    if name == "topic-links.json":
        return RouteTarget("topic_links", "channel_bindings", sub_kind="topic_link")
    if name == "menu-panels.json":
        return RouteTarget("record_binding", "channel_bindings", key="menu-panels", sub_kind="panel_card")
    if name == "group-menu.json":
        return RouteTarget("record_binding", "channel_bindings", key="group-menu", sub_kind="panel_card")
    if name == "group-gate-state.json":
        return RouteTarget("client_op", "client_ops", key="state", sub_kind="group_gate")
    if name == "scheduler-failover.json":
        return RouteTarget("runtime", "accounts_runtime", key="scheduler", sub_kind="failover")
    if name == "worker-failover.json":
        return RouteTarget("runtime", "accounts_runtime", key="worker", sub_kind="failover")
    if name == "agy-tools-left-out.json":
        return RouteTarget("runtime", "accounts_runtime", key="default", sub_kind="agy_tools_alert")
    if name == "session_index.jsonl":
        return RouteTarget("runtime_jsonl", "accounts_runtime", key="default", sub_kind="session_index")
    if name == "migrations.json":
        return RouteTarget("meta_raw", "meta", key="migrations_json")
    if _POLICY_SOURCE_RE.match(name):
        return RouteTarget("runtime", "accounts_runtime", key=_strip_stem(name), sub_kind="policy_source")
    for prefix, rkind in _MULTI_CHAT_FILES:
        if name == f"{prefix}.json":
            suffix = "default"
        elif name.startswith(f"{prefix}.") and name.endswith(".json"):
            suffix = name[len(prefix) + 1 : -5]
        else:
            continue
        if not suffix:
            return None
        if rkind == "digest":
            return RouteTarget("kv", "kv_settings", key=suffix, sub_kind="digest")
        if rkind == "pinned_topics":
            return RouteTarget("pinned_topics", "channel_bindings", key=suffix, sub_kind="pinned_topic")
        return RouteTarget("record_binding", "channel_bindings", key=suffix, sub_kind=rkind)
    return None


def _classify_two_part(folder: str, name: str) -> RouteTarget | None:
    if folder == "topics":
        if name == "counter.json":
            return RouteTarget("topic_counter", "meta", key="next_topic_number")
        return None
    if folder == "jobs" and name.endswith(".json"):
        return RouteTarget("turn", "turns", key=_strip_stem(name))
    if folder == "queued" and name.endswith(".json"):
        return RouteTarget("queued_turn", "turns", key=_strip_stem(name))
    if folder == "questions" and name.endswith(".json"):
        return RouteTarget("question", "questions", key=_strip_stem(name))
    if folder == "checkpoints" and (name.endswith(".json") or name.endswith(".json.gz")):
        return RouteTarget("checkpoint", "checkpoints", key=_strip_stem(name))
    if folder == "verified-results" and name.endswith(".json"):
        stem = _strip_stem(name)
        if stem.startswith("index-"):
            return RouteTarget("verified_result", "verified_results", key=stem[6:], sub_kind="index")
        return RouteTarget("verified_result", "verified_results", key=stem, sub_kind="result")
    if folder in INTERACTION_DIRS and name.endswith(".json"):
        return RouteTarget("interaction", "interactions", key=_strip_stem(name), sub_kind=INTERACTION_DIRS[folder])
    if folder in CLIENT_OP_DIRS and not name.startswith("."):
        scope, _ttl = CLIENT_OP_DIRS[folder]
        return RouteTarget("client_op", "client_ops", key=_strip_stem(name), sub_kind=scope)
    if folder in TIMER_DIRS and name.endswith(".json"):
        return RouteTarget("timer", "timers", key=_strip_stem(name), sub_kind=TIMER_DIRS[folder])
    if folder in WORKFLOW_DIRS and name.endswith(".json"):
        return RouteTarget("workflow", "workflows", key=_strip_stem(name), sub_kind=WORKFLOW_DIRS[folder])
    if folder in BINDING_DIRS and name.endswith(".json"):
        stem = _strip_stem(name)
        return RouteTarget("record_binding", "channel_bindings", key=f"{folder}:{stem}", sub_kind=BINDING_DIRS[folder], extra=stem)
    if folder in KV_DIRS and name.endswith(".json"):
        return RouteTarget("kv", "kv_settings", key=_strip_stem(name), sub_kind=KV_DIRS[folder])
    if folder in RUNTIME_DIRS and name.endswith(".json"):
        return RouteTarget("runtime", "accounts_runtime", key=_strip_stem(name), sub_kind=RUNTIME_DIRS[folder])
    if folder == "artifact-drive" and name.endswith(".json"):
        if name == "root-folder.json":
            return RouteTarget("kv", "kv_settings", key="artifact-drive-root", sub_kind="core")
        return RouteTarget("workflow", "workflows", key=_strip_stem(name), sub_kind="artifact_drive")
    if folder == "import" and name.endswith(".json"):
        return RouteTarget("workflow", "workflows", key=_strip_stem(name), sub_kind="first_import")
    if folder == "daily-briefings" and name.endswith(".json"):
        return RouteTarget("workflow", "workflows", key=_strip_stem(name), sub_kind="daily_briefing")
    if folder == "usage-report" and name.endswith(".json"):
        return RouteTarget("workflow", "workflows", key=_strip_stem(name), sub_kind="usage_report")
    if folder == "projects" and name.endswith(".json"):
        if name == "bound.json":
            return RouteTarget("kv", "kv_settings", key="projects-bound", sub_kind="core")
        return RouteTarget("project", "projects", key=_strip_stem(name))
    if folder == "web" and name.endswith(".json"):
        if name in WEB_KV_FILES:
            return RouteTarget("kv", "kv_settings", key=_strip_stem(name), sub_kind="web")
        if name == "logins.json":
            return RouteTarget("workflow", "workflows", key="logins", sub_kind="web_login")
        return None
    if folder == "memory" and name.endswith(".json"):
        if name in MEMORY_KV_FILES:
            return RouteTarget("kv", "kv_settings", key=_strip_stem(name), sub_kind="memory")
        if name == "global.json":
            return RouteTarget("memory_global", "memories")
        if name == "codes.json":
            return RouteTarget("memory_codes", "memory_codes")
        if name == "review.json":
            return RouteTarget("memory_review", "workflows", sub_kind="memory_review")
        return None
    if folder == "knowledge" and name.endswith(".json"):
        return RouteTarget("kv", "kv_settings", key=f"knowledge:{_strip_stem(name)}", sub_kind="legacy_memory")
    if folder == "agy-accounts" and name in AGY_ALLOWED_FILES:
        rkind = "runtime_jsonl" if name.endswith(".jsonl") else "runtime"
        return RouteTarget(rkind, "accounts_runtime", key=name, sub_kind=AGY_ALLOWED_FILES[name])
    if folder == "nodes":
        if name == "registry.json":
            return RouteTarget("runtime", "accounts_runtime", key="default", sub_kind="node_registry")
        if name == "joins.json":
            return RouteTarget("runtime", "accounts_runtime", key="default", sub_kind="node_joins")
        return None
    if name == "quota-hold.json" and folder not in ("proxy", "plugins", "state", "runs", "nodes", "devices"):
        return RouteTarget("runtime", "accounts_runtime", key=folder, sub_kind="quota_hold")
    return None


def _classify_three_part(p0: str, p1: str, p2: str) -> RouteTarget | None:
    if p0 == "topics":
        if p1 == "aliases" and p2.endswith(".json"):
            return RouteTarget("topic_alias", "topic_aliases", key=_strip_stem(p2))
        if p1 in ("aliases",):
            return None
        if p2 == "topic.json":
            return RouteTarget("topic", "topics", key=p1)
        if p2 == "gist.json":
            return RouteTarget("topic_gist", "topics", key=p1)
        if p2 == "group-context.json":
            return RouteTarget("topic_group_context", "topics", key=p1)
        if p2 == "rules-sent.json":
            return RouteTarget("runtime", "accounts_runtime", key=p1, sub_kind="rules_sent")
        if p2 == "track-held.json":
            return RouteTarget("workflow", "workflows", key=p1, sub_kind="track_held", extra=p1)
        if p2 == "compacted.json":
            return RouteTarget("workflow", "workflows", key=p1, sub_kind="compacted", extra=p1)
        if p2 == "idle-compacted.json":
            return RouteTarget("workflow", "workflows", key=f"idle:{p1}", sub_kind="compacted", extra=p1)
        if p2 == "compact-next.json":
            return RouteTarget("workflow", "workflows", key=f"next:{p1}", sub_kind="compacted", extra=p1)
        if p2 == "compact-fails.json":
            return RouteTarget("workflow", "workflows", key=f"fails:{p1}", sub_kind="compacted", extra=p1)
        if p2 == "rewind-next.json":
            return RouteTarget("workflow", "workflows", key=f"rewind:{p1}", sub_kind="compacted", extra=p1)
        if p2 == "main-snapshot.json":
            return RouteTarget("workflow", "workflows", key=p1, sub_kind="main_snapshot", extra=p1)
        if p2 == "pending-branch-context.json":
            return RouteTarget("workflow", "workflows", key=p1, sub_kind="pending_branch_context", extra=p1)
        if p2 == "memory.json":
            return RouteTarget("topic_memory", "memories", key=p1)
        if p2 == "memory-v2.json":
            return RouteTarget("memory_sidecar", "memories", key=p1, sub_kind="topic")
        return None
    if p0 == "projects":
        if p1 == "tidy" and p2 == "state.json":
            return RouteTarget("kv", "kv_settings", key="state", sub_kind="project_tidy")
        if p1 == "proposals" and p2.endswith(".json"):
            return RouteTarget("project_item", "project_items", key=_strip_stem(p2), sub_kind="proposal", extra="_tidy")
        if p1 in ("tidy", "proposals"):
            return None
        if p2 == "library.json":
            return RouteTarget("project_library", "project_items", key=p1, sub_kind="library")
        if p2 == "pack-sent.json":
            return RouteTarget("project_item", "project_items", key="pack-sent", sub_kind="answer", extra=p1)
        if p2 == "memory.json":
            return RouteTarget("project_memory", "memories", key=p1)
        if p2 == "memory-meta.json":
            return RouteTarget("project_memory_meta", "memories", key=p1)
        if p2 == "memory-archive.json":
            return RouteTarget("project_memory_archive", "project_items", key=p1, sub_kind="memory_archive")
        if p2 == "memory-v2.json":
            return RouteTarget("memory_sidecar", "memories", key=p1, sub_kind="project")
        return None
    if p0 == "proxy" and p1 in PROXY_ALLOWED_DIRS and p2.endswith(".json"):
        return RouteTarget("workflow", "workflows", key=_strip_stem(p2), sub_kind=PROXY_ALLOWED_DIRS[p1])
    if p0 == "main-thread" and p1 in MAIN_THREAD_ALLOWED_DIRS and p2.endswith(".json"):
        return RouteTarget("workflow", "workflows", key=_strip_stem(p2), sub_kind=MAIN_THREAD_ALLOWED_DIRS[p1])
    if p0 == "usage-report" and p1 == "outgoing" and p2.endswith(".json"):
        return RouteTarget("workflow", "workflows", key=f"outgoing:{_strip_stem(p2)}", sub_kind="usage_report")
    if p0 == "daily-briefings" and p1 == "cards" and p2.endswith(".json"):
        return RouteTarget("workflow", "workflows", key=f"card:{_strip_stem(p2)}", sub_kind="daily_briefing")
    if p0 == "web" and p1 == "launches" and p2.endswith(".json"):
        return RouteTarget("workflow", "workflows", key=_strip_stem(p2), sub_kind="web_launch")
    if p0 == "devices" and p1 not in ("standin",) and p2 in DEVICE_ALLOWED_FILES:
        return RouteTarget("runtime", "accounts_runtime", key=p1, sub_kind=DEVICE_ALLOWED_FILES[p2])
    if p0 == "nodes":
        if p1 == "events" and p2.endswith(".json"):
            return RouteTarget("runtime", "accounts_runtime", key=_strip_stem(p2), sub_kind="node_event")
        if p1 == "alerts" and p2.endswith(".json"):
            return RouteTarget("runtime", "accounts_runtime", key=f"alert:{_strip_stem(p2)}", sub_kind="node_alerts")
        if p1 not in ("tls", "events", "alerts"):
            if p2 == "latest.json":
                return RouteTarget("runtime", "accounts_runtime", key=f"{p1}:latest.json", sub_kind="node_latest")
            if p2 == "link.json":
                return RouteTarget("runtime", "accounts_runtime", key=f"{p1}:link.json", sub_kind="node_link")
            if p2 == "alerts.json":
                return RouteTarget("runtime", "accounts_runtime", key=f"{p1}:alerts.json", sub_kind="node_alerts")
            if p2 == "alerts.jsonl":
                return RouteTarget("runtime_jsonl", "accounts_runtime", key=f"{p1}:alerts.jsonl", sub_kind="node_alerts")
        return None
    return None


def _classify_four_part(p0: str, p1: str, p2: str, p3: str) -> RouteTarget | None:
    if p0 == "jobs" and p1 == "archive" and _MONTH_RE.match(p2) and p3.endswith(".json"):
        return RouteTarget("turn", "turns", key=_strip_stem(p3), extra=p2)
    if p0 == "projects" and p3.endswith(".json"):
        if p1 == "tidy" and p2 == "proposals":
            return RouteTarget("project_item", "project_items", key=f"tidy:{_strip_stem(p3)}", sub_kind="proposal", extra="_tidy")
        if p1 == "tidy" and p2 == "runs":
            return RouteTarget("project_item", "project_items", key=f"run:{_strip_stem(p3)}", sub_kind="proposal", extra="_tidy")
        if p1 == "tidy" and p2 == "topics":
            return RouteTarget("project_item", "project_items", key=_strip_stem(p3), sub_kind="tidy_topic", extra="_tidy")
        if p1 == "proposals" and p2 == "runs":
            return RouteTarget("project_item", "project_items", key=f"run:{_strip_stem(p3)}", sub_kind="proposal", extra="_tidy")
        if p1 not in ("tidy", "proposals"):
            if p2 == "inbox":
                return RouteTarget("project_item", "project_items", key=_strip_stem(p3), sub_kind="inbox", extra=p1)
            if p2 == "answers":
                return RouteTarget("project_item", "project_items", key=_strip_stem(p3), sub_kind="answer", extra=p1)
        return None
    if p0 == "main-thread" and p1 == "relays" and p2 == "questions" and p3.endswith(".json"):
        return RouteTarget("workflow", "workflows", key=_strip_stem(p3), sub_kind="butler_relay_question")
    return None


def classify_state_relpath(rel_posix: str) -> RouteTarget | None:
    """Map a normalized state-relative POSIX path to its 24-table target, or ``None`` if it stays on disk."""
    parts = [part for part in rel_posix.split("/") if part and part != "."]
    if not parts or any(part == ".." for part in parts):
        return None
    if _is_temp_name(parts[-1]) or any(part == ".locks" for part in parts):
        return None
    depth = len(parts)
    if depth == 1:
        return _classify_root_file(parts[0])
    if depth == 2:
        return _classify_two_part(parts[0], parts[1])
    if depth == 3:
        return _classify_three_part(parts[0], parts[1], parts[2])
    if depth == 4:
        return _classify_four_part(parts[0], parts[1], parts[2], parts[3])
    return None


def classify_state_dir(rel_posix: str) -> DirRoute | None:
    """Map a normalized state-relative directory path to a 24-table slice for ``JsonDirectoryStore`` and scans."""
    parts = [part for part in rel_posix.split("/") if part and part != "."]
    if not parts or any(part == ".." for part in parts):
        return None
    if len(parts) == 1:
        name = parts[0]
        if name == "jobs":
            return DirRoute("turns", "turns")
        if name == "queued":
            return DirRoute("queued_turns", "turns")
        if name == "questions":
            return DirRoute("questions", "questions")
        if name == "checkpoints":
            return DirRoute("checkpoints", "checkpoints")
        if name in INTERACTION_DIRS:
            return DirRoute("interactions", "interactions", sub_kind=INTERACTION_DIRS[name])
        if name in TIMER_DIRS:
            return DirRoute("timers", "timers", sub_kind=TIMER_DIRS[name])
        if name in WORKFLOW_DIRS:
            return DirRoute("workflows", "workflows", sub_kind=WORKFLOW_DIRS[name])
        if name in BINDING_DIRS:
            return DirRoute("record_bindings", "channel_bindings", sub_kind=BINDING_DIRS[name], prefix=f"{name}:")
        if name in KV_DIRS:
            return DirRoute("kv", "kv_settings", sub_kind=KV_DIRS[name])
        if name in RUNTIME_DIRS:
            return DirRoute("runtime", "accounts_runtime", sub_kind=RUNTIME_DIRS[name])
        if name in CLIENT_OP_DIRS:
            return DirRoute("client_ops", "client_ops", sub_kind=CLIENT_OP_DIRS[name][0])
        if name == "projects":
            return DirRoute("projects", "projects")
        if name == "import":
            return DirRoute("workflows", "workflows", sub_kind="first_import")
        if name == "daily-briefings":
            return DirRoute("workflows", "workflows", sub_kind="daily_briefing")
        if name == "usage-report":
            return DirRoute("workflows", "workflows", sub_kind="usage_report")
        if name == "artifact-drive":
            return DirRoute("workflows", "workflows", sub_kind="artifact_drive")
        return None
    if len(parts) == 2:
        p0, p1 = parts
        if p0 == "proxy" and p1 in PROXY_ALLOWED_DIRS:
            return DirRoute("workflows", "workflows", sub_kind=PROXY_ALLOWED_DIRS[p1])
        if p0 == "main-thread" and p1 in MAIN_THREAD_ALLOWED_DIRS:
            return DirRoute("workflows", "workflows", sub_kind=MAIN_THREAD_ALLOWED_DIRS[p1])
        if p0 == "topics" and p1 == "aliases":
            return DirRoute("topic_aliases", "topic_aliases")
        if p0 == "usage-report" and p1 == "outgoing":
            return DirRoute("workflows", "workflows", sub_kind="usage_report", prefix="outgoing:")
        if p0 == "daily-briefings" and p1 == "cards":
            return DirRoute("workflows", "workflows", sub_kind="daily_briefing", prefix="card:")
        if p0 == "web" and p1 == "launches":
            return DirRoute("workflows", "workflows", sub_kind="web_launch")
        if p0 == "nodes" and p1 == "events":
            return DirRoute("runtime", "accounts_runtime", sub_kind="node_event")
        if p0 == "nodes" and p1 == "alerts":
            return DirRoute("runtime", "accounts_runtime", sub_kind="node_alerts", prefix="alert:")
        if p0 == "projects" and p1 == "proposals":
            return DirRoute("project_items", "project_items", sub_kind="proposal", extra="_tidy")
        return None
    if len(parts) == 3:
        p0, p1, p2 = parts
        if p0 == "jobs" and p1 == "archive" and _MONTH_RE.match(p2):
            return DirRoute("turns", "turns", prefix=p2)
        if p0 == "projects":
            if p1 == "tidy" and p2 == "proposals":
                return DirRoute("project_items", "project_items", sub_kind="proposal", prefix="tidy:", extra="_tidy")
            if p1 == "tidy" and p2 == "runs":
                return DirRoute("project_items", "project_items", sub_kind="proposal", prefix="run:", extra="_tidy")
            if p1 == "tidy" and p2 == "topics":
                return DirRoute("project_items", "project_items", sub_kind="tidy_topic", extra="_tidy")
            if p1 == "proposals" and p2 == "runs":
                return DirRoute("project_items", "project_items", sub_kind="proposal", prefix="run:", extra="_tidy")
            if p1 not in ("tidy", "proposals") and p2 in ("inbox", "answers"):
                return DirRoute("project_items", "project_items", sub_kind="inbox" if p2 == "inbox" else "answer", extra=p1)
        if p0 == "main-thread" and p1 == "relays" and p2 == "questions":
            return DirRoute("workflows", "workflows", sub_kind="butler_relay_question")
    return None
