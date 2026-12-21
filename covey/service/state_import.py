"""Two-round concurrent offline pre-importer for migrating file-mode state directories into SQLite v2."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import contextlib
from dataclasses import dataclass
import datetime
import gzip
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import stat
import time
import uuid
import zlib

from covey.core import memstore, migrate as core_migrate, project_memory
from covey.state import schema, version

DEFAULT_WORKERS = 16
STAT_CHUNK_SIZE = 2000
MAX_RAW_FILE_BYTES = 64 * 1024 * 1024
MAX_DECOMPRESSED_BYTES = 128 * 1024 * 1024
ATOMIC_SKIP_MIN_AGE_NS = 2_000_000_000
RECEIPT_TTL_SECONDS = 60 * 86400
SHORT_OP_TTL_SECONDS = 7 * 86400
GZIP_MAGIC = b"\x1f\x8b"
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
CORRUPT_BRANCH_RE = re.compile(r"^pending-branch-context\.corrupt\..+\.json$")
MONTH_DIR_RE = re.compile(r"^\d{4}-\d{2}$")

IMPORT_TRACKING_TABLES_DDL: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS import_watermarks (
        rel_path    TEXT PRIMARY KEY,
        unit_key    TEXT NOT NULL,
        ino         INTEGER NOT NULL,
        mtime_ns    INTEGER NOT NULL,
        size        INTEGER NOT NULL,
        sha256_norm TEXT NOT NULL DEFAULT '',
        is_symlink  INTEGER NOT NULL DEFAULT 0
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS import_unit_rows (
        unit_key   TEXT NOT NULL,
        table_name TEXT NOT NULL,
        pk_json    TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS import_dir_watermarks (
        rel_dir         TEXT PRIMARY KEY,
        mtime_ns        INTEGER NOT NULL,
        ctime_ns        INTEGER NOT NULL,
        scan_started_ns INTEGER NOT NULL DEFAULT 0
    )
    """,
)

IMPORT_TRACKING_INDEXES_DDL: tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS idx_iw_unit ON import_watermarks(unit_key)",
    "CREATE INDEX IF NOT EXISTS idx_iur_unit ON import_unit_rows(unit_key)",
)

IMPORT_TRACKING_DDL: tuple[str, ...] = IMPORT_TRACKING_TABLES_DDL + IMPORT_TRACKING_INDEXES_DDL

# Directories written strictly via atomic create/replace/unlink where unchanged directory (mtime_ns, ctime_ns)
# aged past ATOMIC_SKIP_MIN_AGE_NS safely skips per-file stat during Round 2 incremental sync.
# Hot or potentially in-place modified directories (including checkpoints, jobs, questions, topics) are always rescanned.
ATOMIC_SKIP_DIRS: frozenset[str] = frozenset({
    "topics/aliases",
    "verified-results",
    "delivery-receipts",
    "inbound-messages",
    "stranger-replies",
    "browse-cards",
    "answer-cards",
    "fold-cards",
    "launch-forms",
    "switch-forms",
    "rewind-forms",
    "status-cards",
    "weekly-usage-cards",
    "digest-boards",
    "workspace-managers",
    "settings-cards",
    "group-managers",
    "main-thread-panels",
    "dashboard-links",
})

# Primary-key columns for each domain table so Round 2 deletes obsolete rows precisely by unit_key.
TABLE_PK_COLS: dict[str, tuple[str, ...]] = {
    "meta": ("k",),
    "client_ops": ("scope", "op_id"),
    "kv_settings": ("namespace", "key"),
    "topics": ("topic_id",),
    "topic_desk": ("topic_id",),
    "topic_pins": ("chat_id", "topic_id"),
    "turns": ("job_key",),
    "turn_steps": ("job_key", "step_seq"),
    "verified_results": ("record_kind", "lookup_key"),
    "checkpoints": ("job_key",),
    "questions": ("token",),
    "interactions": ("kind", "token"),
    "projects": ("project_id",),
    "project_items": ("project_id", "kind", "item_id"),
    "memories": ("entry_id",),
    "memory_codes": ("short_code",),
    "memory_aliases": ("old_ref",),
    "timers": ("kind", "timer_key"),
    "workflows": ("kind", "wf_id"),
    "accounts_runtime": ("kind", "item_key"),
    "channel_bindings": ("id",),
    "card_sequences": ("channel_id", "card_id"),
    "topic_aliases": ("alias_hash",),
}

# Strict allowlist of top-level singleton JSON files imported into kv_settings.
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

# Strict allowlist of directories imported directly into workflows(kind, wf_id).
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

# Strict allowlist of proxy/ subdirectories (settings/contacts/setup/send_login/reply-checks/web/send-as-user/shots stay on disk).
PROXY_ALLOWED_DIRS: dict[str, str] = {
    "batches": "proxy_batch",
    "resend": "proxy_resend",
    "panels": "proxy_panel",
}

# Strict allowlist of main-thread/ subdirectories (requests/ and compacting/ remain file IPC).
MAIN_THREAD_ALLOWED_DIRS: dict[str, str] = {
    "opened": "butler_opened",
    "opened-calls": "butler_opened_call",
    "relays": "butler_relay",
    "dispatch": "dispatch_card",
    "tracks": "butler_track",
    "desk": "butler_desk",
}

# Strict allowlist of channel binding directories.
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

# Strict allowlist of agy-accounts/ files (never scan directory, never touch credentials or accounts.log).
AGY_ALLOWED_FILES: tuple[tuple[str, str], ...] = (
    ("state.json", "account_status"),
    ("sessions.json", "account_session"),
    ("turns.jsonl", "account_turns"),
)

# Strict allowlist of per-device non-credential JSON files (never touch hub-id, terminal.jsonl, standin/, tasks/, codex-home/).
DEVICE_ALLOWED_FILES: tuple[tuple[str, str], ...] = (
    ("hello.json", "device_hello"),
    ("profile.json", "device_profile"),
    ("health.json", "device_health"),
    ("pending-reap.json", "device_pending_reap"),
)

# Strict allowlist of <state>/web/ JSON files (never touch <data_home>/web/ keys/TLS/PGlite).
WEB_KV_FILES: tuple[str, ...] = (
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
)

MEMORY_KV_FILES: tuple[str, ...] = (
    "dedup.json",
    "synonyms.json",
    "heard.json",
    "weekly.json",
    "imports.json",
)

TOPIC_AUX_FILES: tuple[str, ...] = (
    "topic.json",
    "gist.json",
    "group-context.json",
    "rules-sent.json",
    "track-held.json",
    "compacted.json",
    "idle-compacted.json",
    "main-snapshot.json",
    "pending-branch-context.json",
    "memory.json",
    "memory-v2.json",
    "decisions.jsonl",
)

PROJECT_AUX_FILES: tuple[str, ...] = (
    "memory.json",
    "memory-v2.json",
    "memory-meta.json",
    "memory-archive.json",
    "library.json",
    "decisions.jsonl",
    "rework.jsonl",
    "checklist-archive.jsonl",
)

PROJECT_SUBDIRS: tuple[str, ...] = ("inbox", "inbox-archive", "answers")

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


@dataclass(frozen=True)
class FileStamp:
    """Scanned file metadata used for Round 1 / Round 2 change detection."""

    rel_path: str
    unit_key: str
    ino: int
    mtime_ns: int
    size: int
    is_symlink: bool = False


@dataclass(frozen=True)
class ImportWarning:
    """Explicitly recorded warning for a skipped, corrupt or quarantined source file."""

    rel_path: str
    unit_key: str
    reason: str
    detail: str = ""


@dataclass(frozen=True)
class ImportReport:
    """Summary returned by ``run_round1`` and ``run_round2``."""

    round_name: str
    state_dir: str
    staging_db: str
    scanned_files: int
    processed_units: int
    deleted_units: int
    table_counts: tuple[tuple[str, int], ...]
    warnings_count: int
    duration_seconds: float
    finalized: bool


def _is_temp_name(name: str) -> bool:
    return (
        name.endswith(".tmp")
        or name.endswith(".lock")
        or name.startswith(".tmp")
        or name in (".locks", ".index", ".journal", ".rev", "FORMAT", ".manifest.jsonl")
        or (name.startswith(".") and name.endswith(".tmp"))
    )


def _compact_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _parse_ts(value: object, fallback: float = 0.0) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        fval = float(value)
        return fval if math.isfinite(fval) else fallback
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return fallback
        try:
            fval = float(text)
            return fval if math.isfinite(fval) else fallback
        except ValueError:
            pass
        try:
            normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
            return datetime.datetime.fromisoformat(normalized).timestamp()
        except ValueError:
            return fallback
    return fallback


def _as_int(value: object, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if math.isfinite(value) else default
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return default
    return default


def _as_str(value: object, default: str = "") -> str:
    if value is None:
        return default
    if isinstance(value, str):
        return value
    return str(value)


def _split_safe_rel(rel_path: str) -> tuple[str, ...] | None:
    """Split a relative POSIX path and reject absolute paths, ``..``, ``.``, backslashes or NUL bytes."""
    if not isinstance(rel_path, str) or not rel_path or "\0" in rel_path or "\\" in rel_path or rel_path.startswith("/"):
        return None
    parts = tuple(rel_path.split("/"))
    if any(part in ("", ".", "..") for part in parts):
        return None
    return parts


def has_symlink_parent(root: Path, rel_path: str) -> bool:
    """Return True if ``root`` or any parent directory component of ``rel_path`` is a symlink or path is unsafe."""
    parts = _split_safe_rel(rel_path)
    if parts is None:
        return True
    try:
        if root.is_symlink():
            return True
        cur = root
        for part in parts[:-1]:
            cur = cur / part
            if cur.is_symlink():
                return True
    except OSError:
        return True
    return False


def has_symlink_component(root: Path, rel_path: str) -> bool:
    """Return True if ``root`` or ANY component of ``rel_path`` (including the leaf) is a symlink or path is unsafe."""
    parts = _split_safe_rel(rel_path)
    if parts is None:
        return True
    try:
        if root.is_symlink():
            return True
        cur = root
        for part in parts:
            cur = cur / part
            if cur.is_symlink():
                return True
    except OSError:
        return True
    return False


def safe_read_bytes(
    root: Path,
    rel_path: str,
    max_bytes: int = MAX_RAW_FILE_BYTES,
) -> tuple[bytes | None, str | None]:
    """Read raw file bytes enforcing component-wise symlink checks, ``O_NOFOLLOW``, regular-file check and size cap."""
    if has_symlink_component(root, rel_path):
        return None, "symlink_skipped"
    full = root / rel_path
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(os.fspath(full), flags)
    except OSError as exc:
        if exc.errno == getattr(os, "ELOOP", 40):
            return None, "symlink_skipped"
        return None, f"read_error:{exc}"
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None, "not_regular_file"
        if st.st_size > max_bytes:
            return None, f"file_too_large:{st.st_size}"
        with os.fdopen(fd, "rb") as stream:
            fd = -1
            data = stream.read(max_bytes + 1)
    except OSError as exc:
        return None, f"read_error:{exc}"
    finally:
        if fd >= 0:
            with contextlib.suppress(OSError):
                os.close(fd)
    if len(data) > max_bytes:
        return None, f"file_too_large:{len(data)}"
    return data, None


def _read_text_or_gz(root: Path, rel_path: str) -> tuple[str | None, str | None]:
    """Read UTF-8 text (safely decompressing gzip with size cap & no-symlink check); returns ``(text, error_reason)``."""
    raw, err = safe_read_bytes(root, rel_path, max_bytes=MAX_RAW_FILE_BYTES)
    if err is not None or raw is None:
        return None, err
    if not raw:
        return None, "empty_file"
    if raw[:2] == GZIP_MAGIC:
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(raw)) as gz_stream:
                raw = gz_stream.read(MAX_DECOMPRESSED_BYTES + 1)
        except (OSError, EOFError, ValueError, zlib.error) as exc:
            return None, f"corrupt_gzip:{exc}"
        if len(raw) > MAX_DECOMPRESSED_BYTES:
            return None, f"gzip_too_large:{len(raw)}"
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        return None, f"invalid_utf8:{exc}"
    if not text.strip():
        return None, "empty_file"
    return text, None


def _read_json_file(root: Path, rel_path: str) -> tuple[object | None, str | None, str | None]:
    """Read and parse a JSON or ``.json.gz`` file under ``root``; returns ``(parsed, raw_text, error_reason)``."""
    text, err = _read_text_or_gz(root, rel_path)
    if err is not None or text is None:
        return None, None, err
    try:
        parsed = json.loads(text)
    except ValueError as exc:
        return None, text, f"corrupt_json:{exc}"
    return parsed, text, None


def _stat_file(base: Path, rel_path: str, unit_key: str) -> FileStamp | None:
    if has_symlink_parent(base, rel_path):
        return None
    full = base / rel_path
    try:
        st = os.lstat(full)
    except OSError:
        return None
    is_link = stat.S_ISLNK(st.st_mode)
    if not is_link and not stat.S_ISREG(st.st_mode):
        return None
    return FileStamp(
        rel_path=rel_path,
        unit_key=unit_key,
        ino=st.st_ino,
        mtime_ns=st.st_mtime_ns,
        size=st.st_size,
        is_symlink=is_link,
    )


def _stat_dir_entries(
    entries: list[os.DirEntry],
    rel_dir: str,
    unit_fn,
    suffixes: tuple[str, ...],
) -> list[FileStamp]:
    out: list[FileStamp] = []
    for entry in entries:
        name = entry.name
        if _is_temp_name(name) or not any(name.endswith(sfx) for sfx in suffixes):
            continue
        try:
            is_link = entry.is_symlink()
            if not is_link and not entry.is_file(follow_symlinks=False):
                continue
            st = entry.stat(follow_symlinks=False)
        except OSError:
            continue
        out.append(FileStamp(f"{rel_dir}/{name}", unit_fn(name), st.st_ino, st.st_mtime_ns, st.st_size, is_link))
    return out


def _scan_flat_json_dir(
    root: Path,
    rel_dir: str,
    unit_fn,
    suffixes: tuple[str, ...] = (".json",),
    pool: ThreadPoolExecutor | None = None,
) -> list[FileStamp]:
    if has_symlink_component(root, rel_dir):
        return []
    folder = root / rel_dir
    if not folder.is_dir():
        return []
    try:
        entries = list(os.scandir(folder))
    except OSError:
        return []
    if pool is None or len(entries) <= STAT_CHUNK_SIZE:
        return _stat_dir_entries(entries, rel_dir, unit_fn, suffixes)
    chunks = [entries[i : i + STAT_CHUNK_SIZE] for i in range(0, len(entries), STAT_CHUNK_SIZE)]
    out: list[FileStamp] = []
    for batch in pool.map(lambda ch: _stat_dir_entries(ch, rel_dir, unit_fn, suffixes), chunks):
        out.extend(batch)
    return out


def _dir_mtime_ctime(root: Path, rel_dir: str) -> tuple[int, int] | None:
    if has_symlink_component(root, rel_dir):
        return None
    folder = root / rel_dir
    try:
        if not folder.is_dir():
            return None
        st = os.lstat(folder)
        return st.st_mtime_ns, st.st_ctime_ns
    except OSError:
        return None


def _is_atomic_skip_dir(rel_dir: str) -> bool:
    if rel_dir in ATOMIC_SKIP_DIRS:
        return True
    if rel_dir.startswith("jobs/archive/"):
        parts = rel_dir.split("/")
        return len(parts) == 3 and bool(MONTH_DIR_RE.match(parts[2]))
    return False


def _scan_topic_subdirs_chunk(root: Path, entries: list[os.DirEntry]) -> list[FileStamp]:
    stamps: list[FileStamp] = []
    for entry in entries:
        tid = entry.name
        if tid in ("aliases", "counter.json") or _is_temp_name(tid):
            continue
        try:
            if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                continue
            sub_entries = list(os.scandir(entry.path))
        except OSError:
            continue
        unit_key = f"topic:{tid}"
        for sub in sub_entries:
            sname = sub.name
            if _is_temp_name(sname):
                continue
            if sname in TOPIC_AUX_FILES or CORRUPT_BRANCH_RE.match(sname):
                try:
                    is_link = sub.is_symlink()
                    if not is_link and not sub.is_file(follow_symlinks=False):
                        continue
                    st = sub.stat(follow_symlinks=False)
                except OSError:
                    continue
                stamps.append(FileStamp(f"topics/{tid}/{sname}", unit_key, st.st_ino, st.st_mtime_ns, st.st_size, is_link))
    return stamps


def _strip_json_stem(name: str) -> str:
    if name.endswith(".json.gz"):
        return name[:-8]
    if name.endswith(".jsonl"):
        return name[:-6]
    if name.endswith(".json"):
        return name[:-5]
    return name


def _scan_projects_tree(root: Path) -> list[FileStamp]:
    if has_symlink_component(root, "projects"):
        return []
    folder = root / "projects"
    if not folder.is_dir():
        return []
    stamps: list[FileStamp] = []
    try:
        entries = list(os.scandir(folder))
    except OSError:
        return []
    for entry in entries:
        name = entry.name
        if _is_temp_name(name):
            continue
        try:
            is_link = entry.is_symlink()
            if name == "bound.json":
                st = entry.stat(follow_symlinks=False)
                stamps.append(FileStamp("projects/bound.json", "kv:core:projects-bound", st.st_ino, st.st_mtime_ns, st.st_size, is_link))
                continue
            if name.endswith(".json"):
                if not is_link and not entry.is_file(follow_symlinks=False):
                    continue
                st = entry.stat(follow_symlinks=False)
                pid = _strip_json_stem(name)
                stamps.append(FileStamp(f"projects/{name}", f"project:{pid}", st.st_ino, st.st_mtime_ns, st.st_size, is_link))
                continue
            if is_link or not entry.is_dir(follow_symlinks=False):
                continue
        except OSError:
            continue

        if name == "tidy":
            state_stamp = _stat_file(root, "projects/tidy/state.json", "kv:project_tidy:state")
            if state_stamp is not None:
                stamps.append(state_stamp)
            stamps.extend(_scan_flat_json_dir(root, "projects/tidy/proposals", lambda n: f"project_tidy_proposal:{_strip_json_stem(n)}"))
            stamps.extend(_scan_flat_json_dir(root, "projects/tidy/topics", lambda n: f"project_tidy_topic:{_strip_json_stem(n)}"))
            continue
        if name == "proposals":
            stamps.extend(_scan_flat_json_dir(root, "projects/proposals", lambda n: f"project_proposal:{_strip_json_stem(n)}"))
            continue

        pid = name
        unit_key = f"project:{pid}"
        for fname in PROJECT_AUX_FILES:
            stamp = _stat_file(root, f"projects/{pid}/{fname}", unit_key)
            if stamp is not None:
                stamps.append(stamp)
        # Never touch projects/<pid>/library/ (binary reference attachments remain on disk).
        for sub_name in PROJECT_SUBDIRS:
            sub_rel = f"projects/{pid}/{sub_name}"
            sfx = (".jsonl",) if sub_name == "inbox-archive" else (".json",)
            stamps.extend(_scan_flat_json_dir(root, sub_rel, lambda _n, uk=unit_key: uk, suffixes=sfx))
    return stamps


def _scan_memory_tree_singletons(root: Path) -> list[FileStamp]:
    stamps: list[FileStamp] = []
    for rel, unit_key in (
        ("memory/global.json", "memory_global"),
        ("memory/usage.json", "memory_usage"),
        ("memory-usage.json", "memory_usage"),
        ("memory/codes.json", "memory_codes"),
        ("memory/review.json", "memory_review"),
        ("memory/log.jsonl", "memory_log"),
    ):
        stamp = _stat_file(root, rel, unit_key)
        if stamp is not None:
            stamps.append(stamp)
    for fname in MEMORY_KV_FILES:
        stamp = _stat_file(root, f"memory/{fname}", f"kv:memory:{_strip_json_stem(fname)}")
        if stamp is not None:
            stamps.append(stamp)
    return stamps


def _scan_root_and_allowlisted_singletons(root: Path) -> list[FileStamp]:
    stamps: list[FileStamp] = []
    for fname, (ns, key) in TOP_KV_FILES.items():
        stamp = _stat_file(root, fname, f"kv:{ns}:{key}")
        if stamp is not None:
            stamps.append(stamp)
    for rel, uk in (
        ("migrations.json", "meta:migrations"),
        ("desk-state.json", "desk"),
        ("topic-seen.json", "desk"),
        ("topic-pins.json", "topic_pins"),
        ("group-gate-state.json", "client_op:group_gate:state"),
        ("topic-links.json", "channel_binding:topic_link:default"),
        ("menu-panels.json", "channel_binding:panel_card:menu-panels"),
        ("group-menu.json", "channel_binding:panel_card:group-menu"),
        ("scheduler-failover.json", "accounts_runtime:failover:scheduler"),
        ("worker-failover.json", "accounts_runtime:failover:worker"),
        ("agy-tools-left-out.json", "accounts_runtime:agy_tools_alert:default"),
        ("session_index.jsonl", "accounts_runtime:session_index:default"),
    ):
        stamp = _stat_file(root, rel, uk)
        if stamp is not None:
            stamps.append(stamp)

    # Multi-chat root files: digest[.<chat>].json, pinned-overview[.<chat>].json, pinned-topics[.<chat>].json, top-notices[.<chat>].json, policy-source*.json.
    try:
        top_entries = list(os.scandir(root))
    except OSError:
        top_entries = []
    for entry in top_entries:
        name = entry.name
        if _is_temp_name(name) or not name.endswith(".json"):
            continue
        try:
            is_link = entry.is_symlink()
            if not is_link and not entry.is_file(follow_symlinks=False):
                continue
            st = entry.stat(follow_symlinks=False)
        except OSError:
            continue
        stem = _strip_json_stem(name)
        if name == "digest.json" or name.startswith("digest."):
            chat_suffix = stem[7:] if stem.startswith("digest.") else "default"
            stamps.append(FileStamp(name, f"kv:digest:{chat_suffix}", st.st_ino, st.st_mtime_ns, st.st_size, is_link))
        elif name == "pinned-overview.json" or name.startswith("pinned-overview."):
            chat_suffix = stem[16:] if stem.startswith("pinned-overview.") else "default"
            stamps.append(FileStamp(name, f"channel_binding:pinned_overview:{chat_suffix}", st.st_ino, st.st_mtime_ns, st.st_size, is_link))
        elif name == "pinned-topics.json" or name.startswith("pinned-topics."):
            chat_suffix = stem[14:] if stem.startswith("pinned-topics.") else "default"
            stamps.append(FileStamp(name, f"pinned_topics:{chat_suffix}", st.st_ino, st.st_mtime_ns, st.st_size, is_link))
        elif name == "top-notices.json" or name.startswith("top-notices."):
            chat_suffix = stem[12:] if stem.startswith("top-notices.") else "default"
            stamps.append(FileStamp(name, f"channel_binding:top_notice:{chat_suffix}", st.st_ino, st.st_mtime_ns, st.st_size, is_link))
        elif name.startswith("policy-source"):
            stamps.append(FileStamp(name, f"accounts_runtime:policy_source:{stem}", st.st_ino, st.st_mtime_ns, st.st_size, is_link))

    # <state>/web/: strict file allowlist only.
    for rel in ("web/inbox.json", "web/inbox.jsonl"):
        stamp = _stat_file(root, rel, "web_inbox")
        if stamp is not None:
            stamps.append(stamp)
    for fname in WEB_KV_FILES:
        stamp = _stat_file(root, f"web/{fname}", f"kv:web:{_strip_json_stem(fname)}")
        if stamp is not None:
            stamps.append(stamp)
    login_stamp = _stat_file(root, "web/logins.json", "workflow:web_login:logins")
    if login_stamp is not None:
        stamps.append(login_stamp)

    # agy-accounts/: strict allowlist ONLY (never scan directory, never touch credentials or accounts.log).
    for fname, kind in AGY_ALLOWED_FILES:
        stamp = _stat_file(root, f"agy-accounts/{fname}", f"accounts_runtime:{kind}:{fname}")
        if stamp is not None:
            stamps.append(stamp)

    # devices/: strictly <alias>/{hello,profile,health,pending-reap}.json ONLY.
    dev_root = root / "devices"
    if not has_symlink_component(root, "devices") and dev_root.is_dir():
        try:
            for entry in os.scandir(dev_root):
                alias = entry.name
                if alias in ("hub-id", "terminal.jsonl", "standin") or _is_temp_name(alias):
                    continue
                if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                    continue
                for fname, kind in DEVICE_ALLOWED_FILES:
                    stamp = _stat_file(root, f"devices/{alias}/{fname}", f"accounts_runtime:{kind}:{alias}")
                    if stamp is not None:
                        stamps.append(stamp)
        except OSError:
            pass

    # nodes/: strictly registry.json, joins.json, <alias>/{latest,link,alerts}.json & alerts.jsonl (never tls/, raw/, minutes/).
    nodes_root = root / "nodes"
    if not has_symlink_component(root, "nodes") and nodes_root.is_dir():
        for fname, kind in (("registry.json", "node_registry"), ("joins.json", "node_joins")):
            stamp = _stat_file(root, f"nodes/{fname}", f"accounts_runtime:{kind}:default")
            if stamp is not None:
                stamps.append(stamp)
        try:
            for entry in os.scandir(nodes_root):
                alias = entry.name
                if alias in ("tls", "events", "registry.json", "joins.json") or _is_temp_name(alias):
                    continue
                if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                    continue
                for fname, kind in (
                    ("latest.json", "node_latest"),
                    ("link.json", "node_link"),
                    ("alerts.json", "node_alerts"),
                    ("alerts.jsonl", "node_alerts"),
                ):
                    stamp = _stat_file(root, f"nodes/{alias}/{fname}", f"accounts_runtime:{kind}:{alias}:{fname}")
                    if stamp is not None:
                        stamps.append(stamp)
        except OSError:
            pass

    return stamps


def scan_state_files_with_dirs(
    state_dir: Path,
    workers: int = DEFAULT_WORKERS,
    skip_dirs: frozenset[str] = frozenset(),
) -> tuple[dict[str, FileStamp], dict[str, tuple[int, int]]]:
    """Fine-grained concurrent scan of all allowlisted files, recording atomic directory stamps for fast Round 2."""
    root = Path(state_dir)
    if root.is_symlink():
        return {}, {}
    pool_workers = max(1, min(workers, 24))
    dir_stamps: dict[str, tuple[int, int]] = {}

    def record_dir(rel_dir: str) -> bool:
        """Record dir stamp and return True when the directory should be skipped via ``skip_dirs``."""
        stamp = _dir_mtime_ctime(root, rel_dir)
        if stamp is not None:
            dir_stamps[rel_dir] = stamp
        return rel_dir in skip_dirs

    flat_specs: list[tuple[str, object, tuple[str, ...]]] = [
        ("topics/aliases", lambda n: f"topic_alias:{_strip_json_stem(n)}", (".json",)),
        ("jobs", lambda n: f"turn:{_strip_json_stem(n)}", (".json",)),
        ("queued", lambda n: f"turn:{_strip_json_stem(n)}", (".json",)),
        ("verified-results", lambda n: (
            f"vr:index:{_strip_json_stem(n)[6:]}" if _strip_json_stem(n).startswith("index-")
            else f"vr:result:{_strip_json_stem(n)}"
        ), (".json",)),
        ("checkpoints", lambda n: f"checkpoint:{_strip_json_stem(n)}", (".json", ".json.gz")),
        ("questions", lambda n: f"question:{_strip_json_stem(n)}", (".json",)),
        ("held-notes", lambda n: f"interaction:held_note:{_strip_json_stem(n)}", (".json",)),
        ("interaction-deliveries", lambda n: f"interaction:delivery:{_strip_json_stem(n)}", (".json",)),
        ("delivery-receipts", lambda n: f"client_op:delivery_receipt:{_strip_json_stem(n)}", (".json",)),
        ("inbound-messages", lambda n: f"client_op:inbound:{_strip_json_stem(n)}", (".json",)),
        ("stranger-replies", lambda n: f"client_op:stranger:{_strip_json_stem(n)}", (".json",)),
        ("revisits", lambda n: f"timer:revisit:{_strip_json_stem(n)}", (".json",)),
        ("bg", lambda n: f"timer:bg:{_strip_json_stem(n)}", (".json",)),
        ("schedules", lambda n: f"timer:schedule:{_strip_json_stem(n)}", (".json",)),
        ("artifact-drive", lambda n: (
            "kv:core:artifact-drive-root" if n == "root-folder.json"
            else f"workflow:artifact_drive:{_strip_json_stem(n)}"
        ), (".json",)),
        ("import", lambda n: f"workflow:first_import:{_strip_json_stem(n)}", (".json",)),
        ("daily-briefings", lambda n: f"workflow:daily_briefing:{_strip_json_stem(n)}", (".json",)),
        ("usage-report", lambda n: f"workflow:usage_report:{_strip_json_stem(n)}", (".json",)),
        ("usage-report/outgoing", lambda n: f"workflow:usage_report:outgoing:{_strip_json_stem(n)}", (".json",)),
        ("web/launches", lambda n: f"workflow:web_launch:{_strip_json_stem(n)}", (".json",)),
        ("nodes/events", lambda n: f"accounts_runtime:node_event:{_strip_json_stem(n)}", (".json",)),
        ("knowledge", lambda n: f"kv:legacy_memory:knowledge:{_strip_json_stem(n)}", (".json",)),
    ]
    for rel_dir, kind in WORKFLOW_DIRS.items():
        flat_specs.append((rel_dir, lambda n, k=kind: f"workflow:{k}:{_strip_json_stem(n)}", (".json",)))
    for sub, kind in PROXY_ALLOWED_DIRS.items():
        flat_specs.append((f"proxy/{sub}", lambda n, k=kind: f"workflow:{k}:{_strip_json_stem(n)}", (".json",)))
    for sub, kind in MAIN_THREAD_ALLOWED_DIRS.items():
        flat_specs.append((f"main-thread/{sub}", lambda n, k=kind: f"workflow:{k}:{_strip_json_stem(n)}", (".json",)))
    for rel_dir, bkind in BINDING_DIRS.items():
        flat_specs.append((rel_dir, lambda n, k=bkind, d=rel_dir: f"channel_binding:{k}:{d}:{_strip_json_stem(n)}", (".json",)))
    for rel_dir, ns in (("groups", "group"), ("spaces", "space"), ("launch-defaults", "launch_defaults"), ("model-settings", "model_settings")):
        flat_specs.append((rel_dir, lambda n, nspace=ns: f"kv:{nspace}:{_strip_json_stem(n)}", (".json",)))
    for rel_dir, kind in (
        ("quota", "quota"),
        ("native-session-guards", "session_guard"),
        ("system-rules-sessions", "system_rules_session"),
        ("policy-stops", "policy_stop"),
        ("policy-inbox", "policy_inbox"),
        ("backend-health", "backend_health"),
        ("acp-offers", "acp_offer"),
    ):
        flat_specs.append((rel_dir, lambda n, k=kind: f"accounts_runtime:{k}:{_strip_json_stem(n)}", (".json",)))

    # Discover jobs/archive/<YYYY-MM> subdirectories.
    archive_root = root / "jobs" / "archive"
    if not has_symlink_component(root, "jobs/archive") and archive_root.is_dir():
        try:
            for month_entry in os.scandir(archive_root):
                mname = month_entry.name
                if MONTH_DIR_RE.match(mname) and not month_entry.is_symlink() and month_entry.is_dir(follow_symlinks=False):
                    flat_specs.append((f"jobs/archive/{mname}", lambda n: f"turn:{_strip_json_stem(n)}", (".json",)))
        except OSError:
            pass

    all_stamps: dict[str, FileStamp] = {}
    active_flat: list[tuple[str, object, tuple[str, ...]]] = []
    for rel_dir, unit_fn, suffixes in flat_specs:
        if has_symlink_component(root, rel_dir):
            continue
        if _is_atomic_skip_dir(rel_dir) and record_dir(rel_dir):
            continue
        active_flat.append((rel_dir, unit_fn, suffixes))

    with ThreadPoolExecutor(max_workers=pool_workers) as pool:
        # Submit fine-grained tasks: flat directories (with chunked stat), topic subdir chunks, projects, memory, singletons.
        futures = []
        for rel_dir, unit_fn, suffixes in active_flat:
            if has_symlink_component(root, rel_dir):
                continue
            folder = root / rel_dir
            if not folder.is_dir():
                continue
            try:
                entries = list(os.scandir(folder))
            except OSError:
                continue
            if not entries:
                continue
            if len(entries) <= STAT_CHUNK_SIZE:
                futures.append(pool.submit(_stat_dir_entries, entries, rel_dir, unit_fn, suffixes))
            else:
                for start in range(0, len(entries), STAT_CHUNK_SIZE):
                    chunk = entries[start : start + STAT_CHUNK_SIZE]
                    futures.append(pool.submit(_stat_dir_entries, chunk, rel_dir, unit_fn, suffixes))

        topics_folder = root / "topics"
        if not has_symlink_component(root, "topics") and topics_folder.is_dir():
            counter = _stat_file(root, "topics/counter.json", "meta:topic_counter")
            if counter is not None:
                all_stamps[counter.rel_path] = counter
            try:
                t_entries = list(os.scandir(topics_folder))
            except OSError:
                t_entries = []
            for start in range(0, len(t_entries), 128):
                futures.append(pool.submit(_scan_topic_subdirs_chunk, root, t_entries[start : start + 128]))

        futures.append(pool.submit(_scan_projects_tree, root))
        futures.append(pool.submit(_scan_memory_tree_singletons, root))
        futures.append(pool.submit(_scan_root_and_allowlisted_singletons, root))

        for fut in futures:
            for stamp in fut.result():
                all_stamps[stamp.rel_path] = stamp

    return all_stamps, dir_stamps


def scan_state_files(state_dir: Path, workers: int = DEFAULT_WORKERS) -> dict[str, FileStamp]:
    """Concurrently scan all allowlisted importable files under ``state_dir`` without touching excluded/secret subtrees."""
    stamps, _ = scan_state_files_with_dirs(state_dir, workers=workers)
    return stamps


@dataclass(frozen=True)
class RowOp:
    """One deterministic table row emitted by an import unit."""

    table: str
    cols: tuple[str, ...]
    values: tuple[object, ...]
    pk: tuple[object, ...]


@dataclass(frozen=True)
class UnitResult:
    """All table operations, watermarks and warnings produced for one logical ``unit_key``."""

    unit_key: str
    watermarks: tuple[tuple[str, int, int, int, str, int], ...]
    ops: tuple[RowOp, ...]
    warnings: tuple[ImportWarning, ...]
    max_topic_number: int = 0
    max_job_id: int = 0
    counter_next: int = 0
    unit_hash: str = ""


def _row_op(table: str, data: dict[str, object]) -> RowOp:
    pk_cols = TABLE_PK_COLS[table]
    cols = tuple(data.keys())
    values = tuple(data[col] for col in cols)
    pk = tuple(data.get(col) for col in pk_cols)
    return RowOp(table=table, cols=cols, values=values, pk=pk)


def _hash_ops(ops: list[RowOp]) -> str:
    digest = hashlib.sha256()
    ordered = sorted(ops, key=lambda op: (op.table, _compact_json(op.pk), op.cols))
    for op in ordered:
        payload = {col: val for col, val in zip(op.cols, op.values) if col != "id"}
        digest.update(op.table.encode("utf-8"))
        digest.update(b"\0")
        digest.update(_compact_json(payload).encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()


def _parse_jsonl_records(root: Path, rel_path: str, unit_key: str) -> tuple[list[tuple[int, dict]], list[ImportWarning]]:
    text, err = _read_text_or_gz(root, rel_path)
    if err is not None or text is None:
        if err == "empty_file":
            return [], []
        return [], [ImportWarning(rel_path, unit_key, err or "read_error")]
    rows: list[tuple[int, dict]] = []
    warnings: list[ImportWarning] = []
    for line_no, raw_line in enumerate(text.splitlines(), 1):
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except ValueError as exc:
            warnings.append(ImportWarning(rel_path, unit_key, "corrupt_jsonl_line", f"line {line_no}: {exc}"))
            continue
        if not isinstance(obj, dict):
            warnings.append(ImportWarning(rel_path, unit_key, "non_object_jsonl_line", f"line {line_no}"))
            continue
        rows.append((line_no, obj))
    return rows, warnings


def _load_stamp_json(
    root: Path,
    stamp: FileStamp,
    warnings: list[ImportWarning],
) -> tuple[dict | list | None, str | None]:
    if stamp.is_symlink or has_symlink_component(root, stamp.rel_path):
        warnings.append(ImportWarning(stamp.rel_path, stamp.unit_key, "symlink_skipped"))
        return None, None
    parsed, raw_text, err = _read_json_file(root, stamp.rel_path)
    if err is not None or parsed is None:
        warnings.append(ImportWarning(stamp.rel_path, stamp.unit_key, err or "parse_error"))
        return None, None
    return parsed, raw_text


def _extract_card_seq_ops(doc: dict, ops: list[RowOp], updated_at: float) -> None:
    card_id = _as_str(doc.get("card_id"))
    if not card_id:
        nested = doc.get("card")
        if isinstance(nested, dict):
            card_id = _as_str(nested.get("card_id"))
            seq = _as_int(nested.get("sequence"), 0)
            cfg_seq = _as_int(nested.get("config_sequence"), 0)
        else:
            return
    else:
        seq = _as_int(doc.get("sequence"), _as_int(doc.get("card_sequence"), 0))
        cfg_seq = _as_int(doc.get("config_sequence"), 0)
    if card_id and (seq > 0 or cfg_seq > 0):
        channel_id = _as_str(doc.get("channel_id"), "feishu") or "feishu"
        ops.append(_row_op("card_sequences", {
            "channel_id": channel_id,
            "card_id": card_id,
            "seq": seq,
            "config_seq": cfg_seq,
            "updated_at": updated_at,
        }))


def _build_turn_unit(root: Path, unit_key: str, stamps: list[FileStamp]) -> UnitResult:
    warnings: list[ImportWarning] = []
    # Precedence: hot jobs/ > queued/ > newest archived jobs/archive/YYYY-MM/.
    hot: list[FileStamp] = []
    queued: list[FileStamp] = []
    archived: list[tuple[str, FileStamp]] = []
    for st in stamps:
        if st.is_symlink:
            warnings.append(ImportWarning(st.rel_path, unit_key, "symlink_skipped"))
            continue
        if st.rel_path.startswith("jobs/archive/"):
            parts = st.rel_path.split("/")
            month = parts[2] if len(parts) >= 4 else ""
            archived.append((month, st))
        elif st.rel_path.startswith("jobs/"):
            hot.append(st)
        else:
            queued.append(st)

    max_job_id = 0
    chosen_doc: dict | None = None
    chosen_month = ""
    chosen_stamp: FileStamp | None = None
    archived.sort(key=lambda item: item[0], reverse=True)
    candidates: list[tuple[str, FileStamp]] = [("", st) for st in hot] + [("", st) for st in queued] + archived
    for month, st in candidates:
        parsed, _ = _load_stamp_json(root, st, warnings)
        if not isinstance(parsed, dict):
            if parsed is not None:
                warnings.append(ImportWarning(st.rel_path, unit_key, "non_object_json"))
            continue
        if st.rel_path.startswith("queued/") and isinstance(parsed.get("job"), dict):
            job_part = parsed["job"]
            fields = job_part.get("fields") if isinstance(job_part.get("fields"), dict) else {}
            doc = dict(fields)
            doc.setdefault("status", "queued")
            doc.setdefault("key", _strip_json_stem(Path(st.rel_path).name))
            doc["_queued_envelope"] = parsed
        else:
            doc = parsed
        jid = _as_int(doc.get("job_id"), 0)
        if jid > max_job_id:
            max_job_id = jid
        if chosen_doc is None:
            chosen_doc = doc
            chosen_month = month
            chosen_stamp = st

    ops: list[RowOp] = []
    if chosen_doc is not None and chosen_stamp is not None:
        stem = unit_key.split(":", 1)[1]
        jkey = _as_str(chosen_doc.get("key"), stem) or stem
        created_at = _parse_ts(chosen_doc.get("created_at"), chosen_stamp.mtime_ns / 1e9)
        updated_at = _parse_ts(chosen_doc.get("updated_at"), created_at)
        paused_raw = None
        if "paused_question_delivery" in chosen_doc and chosen_doc["paused_question_delivery"] is not None:
            paused_raw = json.dumps(chosen_doc["paused_question_delivery"], ensure_ascii=False, separators=(",", ":"))
        parallel_val = chosen_doc.get("parallel_with")
        live_val = chosen_doc.get("live_state")
        trace_sum = chosen_doc.get("trace_summary")
        timings_val = chosen_doc.get("timings")
        payload_doc = {
            k: v
            for k, v in chosen_doc.items()
            if k not in ("final_text", "timings", "paused_question_delivery")
        }
        ops.append(_row_op("turns", {
            "job_key": jkey,
            "job_id": _as_int(chosen_doc.get("job_id"), 0),
            "topic_id": _as_str(chosen_doc.get("topic_id"), ""),
            "legacy_chat_id": _as_str(chosen_doc.get("chat_id"), ""),
            "request_id": _as_str(chosen_doc.get("request_id"), ""),
            "status": _as_str(chosen_doc.get("status"), "done") or "done",
            "execution_status": _as_str(chosen_doc.get("execution_status"), ""),
            "backend": _as_str(chosen_doc.get("backend"), ""),
            "model": _as_str(chosen_doc.get("model"), ""),
            "effort": _as_str(chosen_doc.get("effort"), ""),
            "session_id": _as_str(chosen_doc.get("session_id"), ""),
            "retry_of": _as_int(chosen_doc.get("retry_of"), 0),
            "merged_into_job_id": _as_int(chosen_doc.get("merged_into_job_id"), 0),
            "track": _as_int(chosen_doc.get("track"), 0),
            "track_seq": _as_int(chosen_doc.get("track_seq"), 0),
            "parallel_with_json": _compact_json(parallel_val if isinstance(parallel_val, list) else []),
            "live_state_json": _compact_json(live_val if isinstance(live_val, dict) else {}),
            "trace_summary_json": _compact_json(trace_sum if isinstance(trace_sum, dict) else {}),
            "trace_path": _as_str(chosen_doc.get("trace_path"), ""),
            "tool_step_count": _as_int(chosen_doc.get("tool_step_count"), 0),
            "outbox_state": _as_str(chosen_doc.get("outbox_state"), ""),
            "outbox_attempts": _as_int(chosen_doc.get("outbox_attempts"), 0),
            "outbox_next_at": _parse_ts(chosen_doc.get("outbox_next_at"), 0.0),
            "delivery_ok": 1 if chosen_doc.get("delivery_ok") else 0,
            "question_delivery_ok": 1 if chosen_doc.get("question_delivery_ok") else 0,
            "paused_question_raw_json": paused_raw,
            "final_text": _as_str(chosen_doc.get("final_text"), ""),
            "policy_guard_finalized": 1 if chosen_doc.get("policy_guard_finalized") else 0,
            "timings_json": _compact_json(timings_val if isinstance(timings_val, dict) else {}),
            "payload_json": json.dumps(payload_doc, ensure_ascii=False, separators=(",", ":")),
            "archived_month": chosen_month,
            "revision": max(1, _as_int(chosen_doc.get("revision"), 1)),
            "created_at": created_at,
            "updated_at": updated_at,
        }))
        _extract_card_seq_ops(chosen_doc, ops, updated_at)

    uhash = _hash_ops(ops)
    watermarks = tuple((st.rel_path, st.ino, st.mtime_ns, st.size, uhash, 1 if st.is_symlink else 0) for st in stamps)
    return UnitResult(unit_key, watermarks, tuple(ops), tuple(warnings), max_job_id=max_job_id, unit_hash=uhash)


def _build_decision_memory_op(
    scope: str,
    owner_key: str,
    did: str,
    drow: dict,
    mtime_s: float,
    code_by_ref: dict[str, str],
    usage_by_ref: dict[str, tuple[int, float]],
) -> tuple[str, RowOp]:
    """Build one ``memories`` row from a merged ``decisions.jsonl`` event matching ``memstore._decision_entry``."""
    ref = f"decision:{owner_key}:{did}"
    ucount, ulast = usage_by_ref.get(ref, (0, 0.0))
    created_at = _parse_ts(drow.get("at"), mtime_s)
    updated_at = _parse_ts(drow.get("updated_at"), _parse_ts(drow.get("edited_at"), created_at))
    raw_text = drow.get("text")
    if not raw_text:
        q_part = drow.get("q")
        a_part = drow.get("a")
        raw_text = f"{memstore.clean(q_part)}→{memstore.clean(a_part)}" if q_part else a_part
    body_text = memstore.clean(raw_text, memstore.DECISION_CHARS)
    title_text = memstore.clean(drow.get("title"), memstore.TITLE_CHARS) or memstore.auto_title(drow.get("q") or body_text, "decision")
    status_val = drow.get("status") if drow.get("status") in memstore.STATUSES else "active"
    by_val = drow.get("by") if drow.get("by") in memstore.BY else "owner"
    short_code = code_by_ref.get(ref)
    if short_code is None and isinstance(drow.get("code"), str) and drow["code"]:
        short_code = drow["code"]
    op = _row_op("memories", {
        "entry_id": ref,
        "short_code": short_code,
        "scope": scope,
        "scope_id": owner_key,
        "kind": "decision",
        "status": status_val,
        "by_who": by_val,
        "title": title_text,
        "body": body_text,
        "repos_json": "[]",
        "usage_count": ucount,
        "last_used_at": ulast,
        "meta_json": _compact_json(drow),
        "revision": 1,
        "created_at": created_at,
        "updated_at": updated_at,
    })
    return ref, op


def _merge_decision_events(events: list[tuple[int, dict]]) -> dict[str, dict]:
    merged: dict[str, dict] = {}
    for _line_no, row in events:
        op = row.get("op")
        eid = _as_str(row.get("id"))
        if not eid:
            continue
        if op == "add":
            merged[eid] = dict(row)
        elif op == "set" and eid in merged:
            fields = row.get("fields")
            if isinstance(fields, dict):
                merged[eid].update(fields)
                if "at" in row:
                    merged[eid]["updated_at"] = row["at"]
    return merged


def _build_topic_unit(
    root: Path,
    unit_key: str,
    stamps: list[FileStamp],
    code_by_ref: dict[str, str],
    usage_by_ref: dict[str, tuple[int, float]],
) -> UnitResult:
    tid = unit_key.split(":", 1)[1]
    warnings: list[ImportWarning] = []
    ops: list[RowOp] = []
    by_name: dict[str, FileStamp] = {}
    for st in stamps:
        fname = Path(st.rel_path).name
        if CORRUPT_BRANCH_RE.match(fname):
            warnings.append(ImportWarning(st.rel_path, unit_key, "corrupt_branch_context_quarantined"))
            continue
        by_name[fname] = st

    topic_doc: dict | None = None
    topic_mtime = 0.0
    if "topic.json" in by_name:
        parsed, _ = _load_stamp_json(root, by_name["topic.json"], warnings)
        if isinstance(parsed, dict):
            topic_doc = parsed
            topic_mtime = by_name["topic.json"].mtime_ns / 1e9
        elif parsed is not None:
            warnings.append(ImportWarning(by_name["topic.json"].rel_path, unit_key, "non_object_json"))

    gist_doc: dict = {}
    if "gist.json" in by_name:
        parsed, _ = _load_stamp_json(root, by_name["gist.json"], warnings)
        if isinstance(parsed, dict):
            gist_doc = parsed
        elif parsed is not None:
            warnings.append(ImportWarning(by_name["gist.json"].rel_path, unit_key, "non_object_json"))

    group_ctx: dict | None = None
    if "group-context.json" in by_name:
        parsed, _ = _load_stamp_json(root, by_name["group-context.json"], warnings)
        if isinstance(parsed, dict):
            group_ctx = parsed
        elif parsed is not None:
            warnings.append(ImportWarning(by_name["group-context.json"].rel_path, unit_key, "non_object_json"))

    max_topic_num = 0
    if topic_doc is not None:
        tnum = _as_int(topic_doc.get("topic_number"), 0)
        max_topic_num = max(0, tnum)
        proj = topic_doc.get("project") if isinstance(topic_doc.get("project"), dict) else {}
        branch_raw = topic_doc.get("branch") if isinstance(topic_doc.get("branch"), dict) else {}
        branch_kept = {k: branch_raw[k] for k in BRANCH_KEYS if k in branch_raw}
        for k, v in branch_raw.items():
            if k not in branch_kept:
                branch_kept[k] = v
        extra = {k: v for k, v in topic_doc.items() if k not in TOPIC_STANDARD_KEYS}
        if group_ctx is not None:
            extra["group_context"] = group_ctx
        if "custom_title" in topic_doc:
            extra["custom_title"] = topic_doc["custom_title"]
        title_val = _as_str(topic_doc.get("custom_title"), "")
        if not title_val:
            title_val = _as_str(topic_doc.get("title"), "")
        started_at = _parse_ts(topic_doc.get("started_at"), 0.0)
        updated_at = _parse_ts(topic_doc.get("updated_at"), topic_mtime)
        ops.append(_row_op("topics", {
            "topic_id": _as_str(topic_doc.get("topic_id"), tid) or tid,
            "topic_number": tnum,
            "workspace_id": _as_str(topic_doc.get("workspace_name"), "default") or "default",
            "legacy_chat_id": _as_str(topic_doc.get("chat_id"), ""),
            "title": title_val,
            "slug": _as_str(topic_doc.get("slug"), ""),
            "gist_json": _compact_json(gist_doc),
            "harness_id": _as_str(topic_doc.get("harness_id"), ""),
            "binding_revision": _as_int(topic_doc.get("binding_revision"), 0),
            "workdir": _as_str(topic_doc.get("workdir"), ""),
            "home_start": 1 if topic_doc.get("home_start") else 0,
            "project_id": _as_str(proj.get("id"), ""),
            "project_role": _as_str(proj.get("role"), ""),
            "delivery_mode": _as_str(topic_doc.get("delivery_mode"), ""),
            "branch_json": _compact_json(branch_kept),
            "retired": _as_str(topic_doc.get("retired"), ""),
            "answer_only": 1 if topic_doc.get("answer_only") else 0,
            "extra_json": _compact_json(extra),
            "revision": max(1, _as_int(topic_doc.get("revision"), 1)),
            "started_at": started_at,
            "updated_at": updated_at,
        }))

    if "rules-sent.json" in by_name:
        parsed, _ = _load_stamp_json(root, by_name["rules-sent.json"], warnings)
        if parsed is not None:
            ops.append(_row_op("accounts_runtime", {
                "kind": "rules_sent",
                "item_key": tid,
                "payload_json": _compact_json(parsed),
                "revision": 1,
                "updated_at": by_name["rules-sent.json"].mtime_ns / 1e9,
            }))

    for fname, wf_kind, wf_id in (
        ("track-held.json", "track_held", tid),
        ("compacted.json", "compacted", tid),
        ("idle-compacted.json", "compacted", f"idle:{tid}"),
        ("main-snapshot.json", "main_snapshot", tid),
        ("pending-branch-context.json", "pending_branch_context", tid),
    ):
        if fname in by_name:
            st = by_name[fname]
            parsed, _ = _load_stamp_json(root, st, warnings)
            if parsed is not None:
                mtime = st.mtime_ns / 1e9
                ops.append(_row_op("workflows", {
                    "kind": wf_kind,
                    "wf_id": wf_id,
                    "topic_id": tid,
                    "job_key": "",
                    "state": _as_str(parsed.get("state"), "") if isinstance(parsed, dict) else "",
                    "payload_json": _compact_json(parsed),
                    "revision": 1,
                    "created_at": mtime,
                    "updated_at": mtime,
                }))

    # Topic memories: memory.json + memory-v2.json + decisions.jsonl.
    v2_entries: dict[str, dict] = {}
    if "memory-v2.json" in by_name:
        parsed, _ = _load_stamp_json(root, by_name["memory-v2.json"], warnings)
        if isinstance(parsed, dict) and isinstance(parsed.get("entries"), dict):
            v2_entries = {k: v for k, v in parsed["entries"].items() if isinstance(v, dict)}
    if "memory.json" in by_name:
        st = by_name["memory.json"]
        parsed, _ = _load_stamp_json(root, st, warnings)
        if isinstance(parsed, dict) and isinstance(parsed.get("entries"), list):
            for idx, entry in enumerate(parsed["entries"]):
                if not isinstance(entry, dict):
                    continue
                raw_id = _as_str(entry.get("id"), f"idx{idx}")
                ref = f"topic:{tid}:{raw_id}"
                side = v2_entries.get(raw_id, {})
                kind3, said, status3 = memstore.kind3_of(entry, None, source=memstore.TOPIC)
                final_kind = side.get("kind") if side.get("kind") in memstore.KINDS else kind3
                final_status = status3
                if side.get("status") == "pending" and final_status == "active":
                    final_status = "pending"
                elif side.get("status") in ("archived", "done") and final_status == "active":
                    final_status = str(side["status"])
                body_text = memstore.clean(_as_str(entry.get("text"), ""), memstore.limit_of(final_kind))
                title_text = memstore.clean(side.get("title"), memstore.TITLE_CHARS) or memstore.auto_title(body_text, final_kind)
                default_by = "owner" if said == "owner" else "bridge"
                by_val = side.get("by") if side.get("by") in memstore.BY else default_by
                deleted = _parse_ts(entry.get("deleted"), 0.0)
                created_at = _parse_ts(entry.get("at"), st.mtime_ns / 1e9)
                updated_at = _parse_ts(side.get("edited_at"), deleted if deleted > 0 else created_at)
                ucount, ulast = usage_by_ref.get(ref, (0, 0.0))
                meta_obj = {"entry": entry, "sidecar": side}
                ops.append(_row_op("memories", {
                    "entry_id": ref,
                    "short_code": code_by_ref.get(ref),
                    "scope": "topic",
                    "scope_id": tid,
                    "kind": final_kind,
                    "status": final_status,
                    "by_who": by_val,
                    "title": title_text,
                    "body": body_text,
                    "repos_json": _compact_json(side.get("repos") if isinstance(side.get("repos"), list) else []),
                    "usage_count": ucount,
                    "last_used_at": ulast,
                    "meta_json": _compact_json(meta_obj),
                    "revision": 1,
                    "created_at": created_at,
                    "updated_at": updated_at,
                }))
    if "decisions.jsonl" in by_name:
        st = by_name["decisions.jsonl"]
        if st.is_symlink or has_symlink_component(root, st.rel_path):
            warnings.append(ImportWarning(st.rel_path, unit_key, "symlink_skipped"))
        else:
            events, w = _parse_jsonl_records(root, st.rel_path, unit_key)
            warnings.extend(w)
            for did, drow in _merge_decision_events(events).items():
                _ref, op = _build_decision_memory_op("topic", tid, did, drow, st.mtime_ns / 1e9, code_by_ref, usage_by_ref)
                ops.append(op)

    uhash = _hash_ops(ops)
    watermarks = tuple((st.rel_path, st.ino, st.mtime_ns, st.size, uhash, 1 if st.is_symlink else 0) for st in stamps)
    return UnitResult(unit_key, watermarks, tuple(ops), tuple(warnings), max_topic_number=max_topic_num, unit_hash=uhash)


def _build_project_unit(
    root: Path,
    unit_key: str,
    stamps: list[FileStamp],
    code_by_ref: dict[str, str],
    usage_by_ref: dict[str, tuple[int, float]],
) -> UnitResult:
    pid = unit_key.split(":", 1)[1]
    warnings: list[ImportWarning] = []
    ops: list[RowOp] = []
    main_stamp: FileStamp | None = None
    aux_by_name: dict[str, FileStamp] = {}
    subdir_stamps: list[FileStamp] = []

    for st in stamps:
        rel = st.rel_path
        if rel == f"projects/{pid}.json":
            main_stamp = st
        elif rel.startswith(f"projects/{pid}/"):
            sub_rel = rel[len(f"projects/{pid}/"):]
            if "/" in sub_rel:
                subdir_stamps.append(st)
            else:
                aux_by_name[sub_rel] = st

    # Extract project memories first so kind=='style' rows are preserved in projects.config_json["style_rows"].
    style_rows: list[dict] = []
    v2_entries: dict[str, dict] = {}
    meta_entries: dict[str, dict] = {}
    if "memory-v2.json" in aux_by_name:
        parsed, _ = _load_stamp_json(root, aux_by_name["memory-v2.json"], warnings)
        if isinstance(parsed, dict) and isinstance(parsed.get("entries"), dict):
            v2_entries = {k: v for k, v in parsed["entries"].items() if isinstance(v, dict)}
    if "memory-meta.json" in aux_by_name:
        parsed, _ = _load_stamp_json(root, aux_by_name["memory-meta.json"], warnings)
        if isinstance(parsed, dict) and isinstance(parsed.get("entries"), dict):
            meta_entries = {k: v for k, v in parsed["entries"].items() if isinstance(v, dict)}

    seen_memory_refs: set[str] = set()

    def append_project_memory_row(
        entry: dict,
        idx: int,
        mtime_s: float,
        gone: bool,
    ) -> None:
        if entry.get("kind") == "style":
            if not gone:
                style_rows.append(dict(entry))
            return
        meta_inner = entry.get("meta") if isinstance(entry.get("meta"), dict) else {}
        merged_entry = {**entry, **meta_inner} if gone and meta_inner else entry
        raw_id = _as_str(merged_entry.get("id"), f"arch{idx}" if gone else f"idx{idx}")
        side = v2_entries.get(raw_id, {})
        if side.get("mirror_of"):
            return
        meta = meta_entries.get(raw_id, {})
        guard = side.get("guard") if isinstance(side.get("guard"), dict) else {}
        meta_for_kind = {**meta, "carried": bool(guard.get("kept"))}
        kind3, said, status3 = memstore.kind3_of(
            merged_entry,
            meta_for_kind,
            source=memstore.PROJECT,
        )
        if gone and status3 == "active":
            status3 = "done" if kind3 == "decision" else "archived"
        scope_ref = (
            "decision"
            if kind3 == "decision" and merged_entry.get("source") in project_memory.ANSWERS
            else "project"
        )
        ref = f"{scope_ref}:{pid}:{raw_id}"
        if ref in seen_memory_refs:
            return
        seen_memory_refs.add(ref)
        final_kind = side.get("kind") if side.get("kind") in memstore.KINDS else kind3
        final_status = status3
        if side.get("status") == "pending" and final_status == "active":
            final_status = "pending"
        elif side.get("status") in ("archived", "done") and final_status == "active":
            final_status = str(side["status"])
        body_text = memstore.clean(_as_str(merged_entry.get("text"), ""), memstore.limit_of(final_kind))
        title_text = memstore.clean(side.get("title"), memstore.TITLE_CHARS) or memstore.auto_title(body_text, final_kind)
        default_by = "owner" if said == "owner" and merged_entry.get("source") != "lead" else "lead"
        by_val = side.get("by") if side.get("by") in memstore.BY else default_by
        deleted = _parse_ts(merged_entry.get("deleted"), 0.0)
        created_at = _parse_ts(merged_entry.get("at"), mtime_s)
        archived_at = _parse_ts(merged_entry.get("archived"), 0.0)
        fallback_upd = deleted if deleted > 0 else (archived_at if archived_at > 0 else created_at)
        updated_at = _parse_ts(side.get("edited_at"), fallback_upd)
        ucount, ulast = usage_by_ref.get(ref, (0, 0.0))
        ops.append(_row_op("memories", {
            "entry_id": ref,
            "short_code": code_by_ref.get(ref),
            "scope": "project",
            "scope_id": pid,
            "kind": final_kind,
            "status": final_status,
            "by_who": by_val,
            "title": title_text,
            "body": body_text,
            "repos_json": _compact_json(side.get("repos") if isinstance(side.get("repos"), list) else []),
            "usage_count": ucount,
            "last_used_at": ulast,
            "meta_json": _compact_json({"entry": entry, "sidecar": side, "meta": meta, "archived": gone}),
            "revision": 1,
            "created_at": created_at,
            "updated_at": updated_at,
        }))

    if "memory.json" in aux_by_name:
        st = aux_by_name["memory.json"]
        parsed, _ = _load_stamp_json(root, st, warnings)
        if isinstance(parsed, dict) and isinstance(parsed.get("entries"), list):
            for idx, entry in enumerate(parsed["entries"]):
                if isinstance(entry, dict):
                    append_project_memory_row(entry, idx, st.mtime_ns / 1e9, gone=False)

    if "decisions.jsonl" in aux_by_name:
        st = aux_by_name["decisions.jsonl"]
        if st.is_symlink or has_symlink_component(root, st.rel_path):
            warnings.append(ImportWarning(st.rel_path, unit_key, "symlink_skipped"))
        else:
            events, w = _parse_jsonl_records(root, st.rel_path, unit_key)
            warnings.extend(w)
            for did, drow in _merge_decision_events(events).items():
                ref, op = _build_decision_memory_op("project", pid, did, drow, st.mtime_ns / 1e9, code_by_ref, usage_by_ref)
                seen_memory_refs.add(ref)
                ops.append(op)

    if main_stamp is not None:
        parsed, _ = _load_stamp_json(root, main_stamp, warnings)
        if isinstance(parsed, dict):
            mtime = main_stamp.mtime_ns / 1e9
            created_at = _parse_ts(parsed.get("created_at"), mtime)
            updated_at = _parse_ts(parsed.get("updated_at"), created_at)
            threads = parsed.get("threads") if isinstance(parsed.get("threads"), list) else []
            joined = parsed.get("joined") if isinstance(parsed.get("joined"), dict) else {}
            config = dict(parsed)
            if style_rows:
                config["style_rows"] = style_rows
            ops.append(_row_op("projects", {
                "project_id": _as_str(parsed.get("id"), pid) or pid,
                "name": _as_str(parsed.get("name"), pid),
                "mode": _as_str(parsed.get("mode"), "project") or "project",
                "state": _as_str(parsed.get("state"), "active") or "active",
                "state_reason": _as_str(parsed.get("state_reason"), ""),
                "legacy_chat_id": _as_str(parsed.get("chat_id"), ""),
                "lead_topic_id": _as_str(parsed.get("lead_topic_id"), ""),
                "threads_json": _compact_json(threads),
                "joined_json": _compact_json(joined),
                "config_json": _compact_json(config),
                "revision": max(1, _as_int(parsed.get("revision"), 1)),
                "created_at": created_at,
                "updated_at": updated_at,
            }))
            _extract_card_seq_ops(parsed, ops, updated_at)
            checklist = parsed.get("checklist")
            if isinstance(checklist, dict) and isinstance(checklist.get("items"), list):
                for idx, item in enumerate(checklist["items"]):
                    if not isinstance(item, dict):
                        continue
                    cid = _as_str(item.get("id"), f"c{idx}")
                    iat = _parse_ts(item.get("at"), updated_at)
                    ops.append(_row_op("project_items", {
                        "project_id": pid,
                        "kind": "checklist",
                        "item_id": cid,
                        "status": _as_str(item.get("state"), "open"),
                        "payload_json": _compact_json(item),
                        "revision": 1,
                        "created_at": iat,
                        "updated_at": iat,
                    }))
        elif parsed is not None:
            warnings.append(ImportWarning(main_stamp.rel_path, unit_key, "non_object_json"))

    if "library.json" in aux_by_name:
        st = aux_by_name["library.json"]
        parsed, _ = _load_stamp_json(root, st, warnings)
        if isinstance(parsed, dict) and isinstance(parsed.get("entries"), list):
            for idx, entry in enumerate(parsed["entries"]):
                if not isinstance(entry, dict):
                    continue
                lid = _as_str(entry.get("id"), f"lib{idx}")
                lat = _parse_ts(entry.get("at"), st.mtime_ns / 1e9)
                ops.append(_row_op("project_items", {
                    "project_id": pid,
                    "kind": "library",
                    "item_id": lid,
                    "status": "purged" if _parse_ts(entry.get("purged"), 0.0) > 0 else "active",
                    "payload_json": _compact_json(entry),
                    "revision": 1,
                    "created_at": lat,
                    "updated_at": lat,
                }))

    if "memory-archive.json" in aux_by_name:
        st = aux_by_name["memory-archive.json"]
        parsed, _ = _load_stamp_json(root, st, warnings)
        if isinstance(parsed, dict) and isinstance(parsed.get("entries"), list):
            for idx, entry in enumerate(parsed["entries"]):
                if not isinstance(entry, dict):
                    continue
                aid = f"{idx:06d}:{_as_str(entry.get('id'), str(idx))}"
                aat = _parse_ts(entry.get("archived"), st.mtime_ns / 1e9)
                ops.append(_row_op("project_items", {
                    "project_id": pid,
                    "kind": "memory_archive",
                    "item_id": aid,
                    "status": "archived",
                    "payload_json": _compact_json(entry),
                    "revision": 1,
                    "created_at": aat,
                    "updated_at": aat,
                }))
                append_project_memory_row(entry, idx, st.mtime_ns / 1e9, gone=True)

    if "rework.jsonl" in aux_by_name:
        st = aux_by_name["rework.jsonl"]
        if st.is_symlink:
            warnings.append(ImportWarning(st.rel_path, unit_key, "symlink_skipped"))
        else:
            events, w = _parse_jsonl_records(root, st.rel_path, unit_key)
            warnings.extend(w)
            for line_no, row in events:
                rat = _parse_ts(row.get("at"), st.mtime_ns / 1e9)
                ops.append(_row_op("project_items", {
                    "project_id": pid,
                    "kind": "rework",
                    "item_id": f"line-{line_no:09d}",
                    "status": _as_str(row.get("reuse"), ""),
                    "payload_json": _compact_json(row),
                    "revision": 1,
                    "created_at": rat,
                    "updated_at": rat,
                }))

    if "checklist-archive.jsonl" in aux_by_name:
        st = aux_by_name["checklist-archive.jsonl"]
        if st.is_symlink:
            warnings.append(ImportWarning(st.rel_path, unit_key, "symlink_skipped"))
        else:
            events, w = _parse_jsonl_records(root, st.rel_path, unit_key)
            warnings.extend(w)
            latest_arch: dict[str, dict] = {}
            for line_no, row in events:
                cid = _as_str(row.get("id"), f"arch-{line_no:09d}")
                latest_arch[cid] = row
            for cid, row in latest_arch.items():
                aat = _parse_ts(row.get("archived_at"), st.mtime_ns / 1e9)
                ops.append(_row_op("project_items", {
                    "project_id": pid,
                    "kind": "checklist_archive",
                    "item_id": cid,
                    "status": _as_str(row.get("state"), "done"),
                    "payload_json": _compact_json(row),
                    "revision": 1,
                    "created_at": aat,
                    "updated_at": aat,
                }))

    inbox_archived_by_id: dict[str, tuple[dict, float]] = {}
    for st in sorted(subdir_stamps, key=lambda item: item.rel_path):
        sub_rel = st.rel_path[len(f"projects/{pid}/"):]
        sub_dir, _, fname = sub_rel.partition("/")
        mtime = st.mtime_ns / 1e9
        if sub_dir == "inbox":
            parsed, _ = _load_stamp_json(root, st, warnings)
            if isinstance(parsed, dict):
                rid = _as_str(parsed.get("id"), _strip_json_stem(fname))
                iat = _parse_ts(parsed.get("at"), mtime)
                ops.append(_row_op("project_items", {
                    "project_id": pid,
                    "kind": "inbox",
                    "item_id": rid,
                    "status": "done" if isinstance(parsed.get("done"), dict) else "open",
                    "payload_json": _compact_json(parsed),
                    "revision": 1,
                    "created_at": iat,
                    "updated_at": iat,
                }))
        elif sub_dir == "inbox-archive":
            if st.is_symlink:
                warnings.append(ImportWarning(st.rel_path, unit_key, "symlink_skipped"))
            else:
                events, w = _parse_jsonl_records(root, st.rel_path, unit_key)
                warnings.extend(w)
                for line_no, row in events:
                    rid = _as_str(row.get("id"), f"{_strip_json_stem(fname)}:{line_no}")
                    inbox_archived_by_id[rid] = (row, _parse_ts(row.get("at"), mtime))
        elif sub_dir == "answers":
            parsed, _ = _load_stamp_json(root, st, warnings)
            if isinstance(parsed, dict):
                tok = _as_str(parsed.get("token"), _strip_json_stem(fname))
                aat = _parse_ts(parsed.get("noted_at"), _parse_ts(parsed.get("created_at"), mtime))
                ops.append(_row_op("project_items", {
                    "project_id": pid,
                    "kind": "answer",
                    "item_id": tok,
                    "status": "noted",
                    "payload_json": _compact_json(parsed),
                    "revision": 1,
                    "created_at": aat,
                    "updated_at": aat,
                }))

    for rid, (row, rat) in inbox_archived_by_id.items():
        ops.append(_row_op("project_items", {
            "project_id": pid,
            "kind": "inbox_archive",
            "item_id": rid,
            "status": "archived",
            "payload_json": _compact_json(row),
            "revision": 1,
            "created_at": rat,
            "updated_at": rat,
        }))

    uhash = _hash_ops(ops)
    watermarks = tuple((st.rel_path, st.ino, st.mtime_ns, st.size, uhash, 1 if st.is_symlink else 0) for st in stamps)
    return UnitResult(unit_key, watermarks, tuple(ops), tuple(warnings), unit_hash=uhash)


def _load_memory_aux_maps(root: Path) -> tuple[dict[str, str], dict[str, tuple[int, float]], frozenset[str]]:
    """Read ``memory/codes.json`` and merged usage files safely without traversing symlinks."""
    code_by_ref: dict[str, str] = {}
    registered_codes: set[str] = set()
    aliases: dict[str, str] = {}
    parsed_codes, _, err_codes = _read_json_file(root, "memory/codes.json")
    if err_codes is None and isinstance(parsed_codes, dict):
        raw_codes = parsed_codes.get("codes")
        if isinstance(raw_codes, dict):
            for code, ref in raw_codes.items():
                if isinstance(code, str) and code:
                    registered_codes.add(code)
                    if isinstance(ref, str) and ref:
                        code_by_ref.setdefault(ref, code)
        raw_aliases = parsed_codes.get("aliases")
        if isinstance(raw_aliases, dict):
            for old_ref, target in raw_aliases.items():
                if isinstance(old_ref, str) and isinstance(target, str) and target:
                    aliases[old_ref] = target

    usage_by_ref: dict[str, list[float]] = {}
    for rel, is_v2 in (("memory-usage.json", False), ("memory/usage.json", True)):
        parsed, _, err = _read_json_file(root, rel)
        if err is not None or not isinstance(parsed, dict):
            continue
        refs = parsed.get("refs")
        if not isinstance(refs, dict):
            continue
        for raw_ref, row in refs.items():
            if not isinstance(raw_ref, str) or not isinstance(row, dict):
                continue
            target = aliases.get(raw_ref, raw_ref)
            bucket = usage_by_ref.setdefault(target, [0.0, 0.0])
            if is_v2:
                score = _parse_ts(row.get("e"), 0.0) + _parse_ts(row.get("t"), 0.0) + _parse_ts(row.get("h"), 0.0)
                bucket[0] += score
            else:
                bucket[0] += float(_as_int(row.get("n"), 0))
            last_ts = _parse_ts(row.get("last"), 0.0)
            if last_ts > bucket[1]:
                bucket[1] = last_ts

    merged_usage = {ref: (int(round(vals[0])), vals[1]) for ref, vals in usage_by_ref.items()}
    return code_by_ref, merged_usage, frozenset(registered_codes)


def _build_desk_unit(root: Path, unit_key: str, stamps: list[FileStamp]) -> UnitResult:
    warnings: list[ImportWarning] = []
    ops: list[RowOp] = []
    desk_topics: dict[str, dict] = {}
    seen_map: dict[str, float] = {}
    latest_mtime = 0.0

    for st in stamps:
        mtime = st.mtime_ns / 1e9
        if mtime > latest_mtime:
            latest_mtime = mtime
        parsed, _ = _load_stamp_json(root, st, warnings)
        if not isinstance(parsed, dict):
            if parsed is not None:
                warnings.append(ImportWarning(st.rel_path, unit_key, "non_object_json"))
            continue
        if st.rel_path == "desk-state.json":
            topics_obj = parsed.get("topics")
            if isinstance(topics_obj, dict):
                for tid, entry in topics_obj.items():
                    if isinstance(tid, str) and isinstance(entry, dict):
                        desk_topics[tid] = entry
        elif st.rel_path == "topic-seen.json":
            for tid, ts_val in parsed.items():
                if isinstance(tid, str):
                    seen_map[tid] = _parse_ts(ts_val, 0.0)

    all_tids = sorted(set(desk_topics) | set(seen_map))
    for tid in all_tids:
        entry = desk_topics.get(tid, {})
        raw_state = entry.get("desk_state")
        desk_state_val = raw_state if raw_state in ("open", "closed", "ephemeral") else "open"
        closed_val = _parse_ts(entry.get("closed_at"), 0.0) if desk_state_val == "closed" else 0.0
        closed_at = closed_val if closed_val > 0 else None
        unseen_raw = entry.get("unseen_mark")
        unseen_at = None
        unseen_job_id = None
        if isinstance(unseen_raw, dict):
            cand_at = _parse_ts(unseen_raw.get("at"), 0.0)
            if cand_at > 0:
                unseen_at = cand_at
                raw_jid = unseen_raw.get("job_id")
                unseen_job_id = raw_jid if (isinstance(raw_jid, int) and not isinstance(raw_jid, bool) and raw_jid > 0) else 0
        seen_at = seen_map.get(tid, 0.0)
        if seen_at < 0:
            seen_at = 0.0
        updated_at = _parse_ts(entry.get("updated_at"), seen_at if seen_at > 0 else latest_mtime)
        custody_raw = entry.get("custody")
        custody_val = custody_raw if custody_raw in ("delegated", "owner_driven") else ""
        ops.append(_row_op("topic_desk", {
            "topic_id": tid,
            "desk_state": desk_state_val,
            "closed_at": closed_at,
            "reopened_at": max(0.0, _parse_ts(entry.get("reopened_at"), 0.0)),
            "unseen_mark_at": unseen_at,
            "unseen_mark_job_id": unseen_job_id,
            "unseen_cleared_at": max(0.0, _parse_ts(entry.get("unseen_cleared_at"), 0.0)),
            "custody": custody_val,
            "custody_by": _as_str(entry.get("custody_by"), ""),
            "custody_at": max(0.0, _parse_ts(entry.get("custody_at"), 0.0)),
            "seen_at": seen_at,
            "revision": 1,
            "updated_at": updated_at,
        }))

    uhash = _hash_ops(ops)
    watermarks = tuple((st.rel_path, st.ino, st.mtime_ns, st.size, uhash, 1 if st.is_symlink else 0) for st in stamps)
    return UnitResult(unit_key, watermarks, tuple(ops), tuple(warnings), unit_hash=uhash)


def _build_topic_pins_unit(root: Path, unit_key: str, stamps: list[FileStamp]) -> UnitResult:
    warnings: list[ImportWarning] = []
    ops: list[RowOp] = []
    for st in stamps:
        parsed, _ = _load_stamp_json(root, st, warnings)
        if not isinstance(parsed, dict):
            if parsed is not None:
                warnings.append(ImportWarning(st.rel_path, unit_key, "non_object_json"))
            continue
        chats = parsed.get("chats")
        if not isinstance(chats, dict):
            continue
        for chat_id, topics_obj in chats.items():
            if not isinstance(chat_id, str) or not isinstance(topics_obj, dict):
                continue
            for tid, pinned_at in topics_obj.items():
                if not isinstance(tid, str) or not tid:
                    continue
                if isinstance(pinned_at, bool) or not isinstance(pinned_at, (int, float)) or not math.isfinite(pinned_at) or pinned_at <= 0:
                    continue
                ops.append(_row_op("topic_pins", {
                    "chat_id": chat_id,
                    "topic_id": tid,
                    "pinned_at": float(pinned_at),
                    "revision": 1,
                }))
    uhash = _hash_ops(ops)
    watermarks = tuple((st.rel_path, st.ino, st.mtime_ns, st.size, uhash, 1 if st.is_symlink else 0) for st in stamps)
    return UnitResult(unit_key, watermarks, tuple(ops), tuple(warnings), unit_hash=uhash)


def _build_verified_result_unit(root: Path, unit_key: str, stamps: list[FileStamp]) -> UnitResult:
    warnings: list[ImportWarning] = []
    ops: list[RowOp] = []
    parts = unit_key.split(":", 2)
    record_kind = parts[1]
    lookup_key = parts[2]
    for st in stamps:
        parsed, raw_text = _load_stamp_json(root, st, warnings)
        if not isinstance(parsed, dict) or raw_text is None:
            if parsed is not None:
                warnings.append(ImportWarning(st.rel_path, unit_key, "non_object_json"))
            continue
        if record_kind == "result" and not HEX64_RE.match(lookup_key):
            warnings.append(ImportWarning(st.rel_path, unit_key, "invalid_result_key"))
            continue
        scope = parsed.get("scope") if isinstance(parsed.get("scope"), dict) else {}
        job_key_val = _as_str(scope.get("job_key"), "")
        run_id_val = _as_str(parsed.get("run_id"), "")
        if not run_id_val:
            run_id_val = _as_str(scope.get("run_id"), "")
        ops.append(_row_op("verified_results", {
            "record_kind": record_kind,
            "lookup_key": lookup_key,
            "job_key": job_key_val,
            "run_id": run_id_val,
            "generation": max(1, _as_int(parsed.get("generation"), 1)),
            "state": _as_str(parsed.get("state"), "index" if record_kind == "index" else ""),
            # Preserve exact UTF-8 JSON bytes so scope.workdir absolute path and signature hashes remain verbatim.
            "raw_json": raw_text,
            "updated_at": st.mtime_ns / 1e9,
        }))
    uhash = _hash_ops(ops)
    watermarks = tuple((st.rel_path, st.ino, st.mtime_ns, st.size, uhash, 1 if st.is_symlink else 0) for st in stamps)
    return UnitResult(unit_key, watermarks, tuple(ops), tuple(warnings), unit_hash=uhash)


def _build_checkpoint_unit(root: Path, unit_key: str, stamps: list[FileStamp]) -> UnitResult:
    warnings: list[ImportWarning] = []
    ops: list[RowOp] = []
    jkey = unit_key.split(":", 1)[1]
    # Prefer plain .json over .json.gz if both coexist for the same job_key.
    ordered = sorted(stamps, key=lambda st: 0 if st.rel_path.endswith(".json") else 1)
    chosen = False
    for st in ordered:
        parsed, _ = _load_stamp_json(root, st, warnings)
        if not isinstance(parsed, dict):
            if parsed is not None:
                warnings.append(ImportWarning(st.rel_path, unit_key, "non_object_json"))
            continue
        if chosen:
            continue
        chosen = True
        mtime = st.mtime_ns / 1e9
        ops.append(_row_op("checkpoints", {
            "job_key": jkey,
            "topic_id": _as_str(parsed.get("topic_id"), ""),
            "phase": _as_str(parsed.get("phase"), ""),
            "next_step": _as_str(parsed.get("next_step"), ""),
            "requires_user": 1 if parsed.get("requires_user") is True else 0,
            "payload_json": json.dumps(parsed, ensure_ascii=False, separators=(",", ":")),
            "revision": max(1, _as_int(parsed.get("revision"), 1)),
            "updated_at": _parse_ts(parsed.get("updated_at"), mtime),
        }))
    uhash = _hash_ops(ops)
    watermarks = tuple((st.rel_path, st.ino, st.mtime_ns, st.size, uhash, 1 if st.is_symlink else 0) for st in stamps)
    return UnitResult(unit_key, watermarks, tuple(ops), tuple(warnings), unit_hash=uhash)


def _build_question_unit(root: Path, unit_key: str, stamps: list[FileStamp]) -> UnitResult:
    warnings: list[ImportWarning] = []
    ops: list[RowOp] = []
    stem = unit_key.split(":", 1)[1]
    for st in stamps:
        parsed, _ = _load_stamp_json(root, st, warnings)
        if not isinstance(parsed, dict):
            if parsed is not None:
                warnings.append(ImportWarning(st.rel_path, unit_key, "non_object_json"))
            continue
        mtime = st.mtime_ns / 1e9
        req_id_present = "request_id" in parsed and parsed["request_id"] is not None
        req_id_val = parsed["request_id"] if req_id_present else None
        req_id_json = json.dumps(req_id_val, ensure_ascii=False) if req_id_present else None
        req_id_text = _as_str(req_id_val, "") if req_id_present else ""

        proof_raw = None
        if "live_question_proof" in parsed and parsed["live_question_proof"] is not None:
            proof_raw = json.dumps(parsed["live_question_proof"], ensure_ascii=False, separators=(",", ":"))

        q_list = parsed.get("questions") if isinstance(parsed.get("questions"), list) else []
        answers_obj = parsed.get("answers") if isinstance(parsed.get("answers"), dict) else {}
        triage_obj = parsed.get("triage") if isinstance(parsed.get("triage"), dict) else {}
        auto_adv = {}
        for key in ("night_auto", "night_auto_held", "night_auto_control", "night_auto_override_of"):
            if key in parsed:
                auto_adv[key] = parsed[key]

        created_at = _parse_ts(parsed.get("created_at"), mtime)
        updated_at = _parse_ts(parsed.get("updated_at"), created_at)
        q_payload_doc = {
            k: v
            for k, v in parsed.items()
            if k not in ("questions", "answers", "triage", "live_question_proof")
        }
        ops.append(_row_op("questions", {
            "token": _as_str(parsed.get("token"), stem) or stem,
            "topic_id": _as_str(parsed.get("topic_id"), ""),
            "legacy_chat_id": _as_str(parsed.get("chat_id"), ""),
            "job_id": _as_int(parsed.get("job_id"), 0),
            "job_key": _as_str(parsed.get("job_key"), ""),
            "request_id": req_id_text,
            "request_id_json": req_id_json,
            "status": _as_str(parsed.get("status"), "pending") or "pending",
            "kind": _as_str(parsed.get("kind"), "decision") or "decision",
            "blocking": 1 if parsed.get("blocking", True) is not False else 0,
            "origin": _as_str(parsed.get("origin"), ""),
            "delivery_state": _as_str(parsed.get("delivery_state"), ""),
            "continuation_job_id": _as_int(parsed.get("continuation_job_id"), 0),
            "live_question_proof_raw_json": proof_raw,
            "questions_json": json.dumps(q_list, ensure_ascii=False),
            "answers_json": _compact_json(answers_obj),
            "triage_json": _compact_json(triage_obj),
            "auto_advance_json": _compact_json(auto_adv),
            "payload_json": json.dumps(q_payload_doc, ensure_ascii=False, separators=(",", ":")),
            "revision": max(1, _as_int(parsed.get("revision"), 1)),
            "created_at": created_at,
            "updated_at": updated_at,
        }))
    uhash = _hash_ops(ops)
    watermarks = tuple((st.rel_path, st.ino, st.mtime_ns, st.size, uhash, 1 if st.is_symlink else 0) for st in stamps)
    return UnitResult(unit_key, watermarks, tuple(ops), tuple(warnings), unit_hash=uhash)


def _build_memory_special_unit(
    root: Path,
    unit_key: str,
    stamps: list[FileStamp],
    code_by_ref: dict[str, str],
    usage_by_ref: dict[str, tuple[int, float]],
    registered_codes: frozenset[str] = frozenset(),
) -> UnitResult:
    warnings: list[ImportWarning] = []
    ops: list[RowOp] = []

    if unit_key == "memory_global":
        for st in stamps:
            parsed, _ = _load_stamp_json(root, st, warnings)
            if not isinstance(parsed, dict):
                if parsed is not None:
                    warnings.append(ImportWarning(st.rel_path, unit_key, "non_object_json"))
                continue
            entries = parsed.get("entries")
            if isinstance(entries, list):
                for idx, entry in enumerate(entries):
                    if not isinstance(entry, dict):
                        continue
                    eid = _as_str(entry.get("id"), f"g{idx}")
                    ref = eid if eid.startswith("global:") else f"global:{eid}"
                    short_code = code_by_ref.get(ref)
                    if short_code is None:
                        cand = _as_str(entry.get("code"), "")
                        if cand and cand not in registered_codes and cand not in code_by_ref.values():
                            short_code = cand
                    kind_val = entry.get("kind") if entry.get("kind") in memstore.KINDS else "rule"
                    status_val = entry.get("status") if entry.get("status") in memstore.STATUSES else "active"
                    by_val = entry.get("by") if entry.get("by") in memstore.BY else "owner"
                    body_text = memstore.clean(_as_str(entry.get("text"), ""), memstore.limit_of(kind_val))
                    title_text = memstore.clean(entry.get("title"), memstore.TITLE_CHARS) or memstore.auto_title(body_text, kind_val)
                    ucount, ulast = usage_by_ref.get(ref, (0, 0.0))
                    created_at = _parse_ts(entry.get("at"), st.mtime_ns / 1e9)
                    updated_at = _parse_ts(entry.get("edited_at"), _parse_ts(entry.get("status_at"), created_at))
                    ops.append(_row_op("memories", {
                        "entry_id": ref,
                        "short_code": short_code,
                        "scope": "global",
                        "scope_id": "",
                        "kind": kind_val,
                        "status": status_val,
                        "by_who": by_val,
                        "title": title_text,
                        "body": body_text,
                        "repos_json": _compact_json(entry.get("repos") if isinstance(entry.get("repos"), list) else []),
                        "usage_count": ucount,
                        "last_used_at": ulast,
                        "meta_json": _compact_json(entry),
                        "revision": 1,
                        "created_at": created_at,
                        "updated_at": updated_at,
                    }))
            # Preserve top-level migration watermarks of global.json in kv_settings.
            meta_top = {k: v for k, v in parsed.items() if k != "entries"}
            ops.append(_row_op("kv_settings", {
                "namespace": "memory",
                "key": "global_meta",
                "value_json": _compact_json(meta_top),
                "schema_version": 1,
                "revision": 1,
                "updated_at": st.mtime_ns / 1e9,
            }))

    elif unit_key == "memory_codes":
        for st in stamps:
            parsed, _ = _load_stamp_json(root, st, warnings)
            if not isinstance(parsed, dict):
                if parsed is not None:
                    warnings.append(ImportWarning(st.rel_path, unit_key, "non_object_json"))
                continue
            codes_obj = parsed.get("codes")
            if isinstance(codes_obj, dict):
                for code, ref in codes_obj.items():
                    if isinstance(code, str) and code:
                        ops.append(_row_op("memory_codes", {
                            "short_code": code,
                            "ref": ref if isinstance(ref, str) else "",
                        }))
            aliases_obj = parsed.get("aliases")
            if isinstance(aliases_obj, dict):
                for old_ref, target in aliases_obj.items():
                    if isinstance(old_ref, str) and old_ref and isinstance(target, str):
                        ops.append(_row_op("memory_aliases", {
                            "old_ref": old_ref,
                            "ref": target,
                        }))

    elif unit_key == "memory_usage":
        merged_docs: dict[str, object] = {}
        latest = 0.0
        for st in stamps:
            mtime = st.mtime_ns / 1e9
            if mtime > latest:
                latest = mtime
            parsed, _ = _load_stamp_json(root, st, warnings)
            if parsed is not None:
                merged_docs[st.rel_path] = parsed
        if merged_docs:
            ops.append(_row_op("kv_settings", {
                "namespace": "memory",
                "key": "usage_sources",
                "value_json": _compact_json(merged_docs),
                "schema_version": 1,
                "revision": 1,
                "updated_at": latest,
            }))

    elif unit_key == "memory_review":
        for st in stamps:
            parsed, _ = _load_stamp_json(root, st, warnings)
            if not isinstance(parsed, dict):
                if parsed is not None:
                    warnings.append(ImportWarning(st.rel_path, unit_key, "non_object_json"))
                continue
            items = parsed.get("items")
            if isinstance(items, list):
                for idx, item in enumerate(items):
                    if not isinstance(item, dict):
                        continue
                    rkey = _as_str(item.get("key"), f"review:{idx}")
                    created_at = _parse_ts(item.get("created_at"), st.mtime_ns / 1e9)
                    updated_at = _parse_ts(item.get("decided_at"), created_at)
                    ops.append(_row_op("workflows", {
                        "kind": "memory_review",
                        "wf_id": rkey,
                        "topic_id": "",
                        "job_key": "",
                        "state": _as_str(item.get("state"), "open"),
                        "payload_json": _compact_json(item),
                        "revision": 1,
                        "created_at": created_at,
                        "updated_at": updated_at,
                    }))

    elif unit_key == "memory_log":
        for st in stamps:
            if st.is_symlink:
                warnings.append(ImportWarning(st.rel_path, unit_key, "symlink_skipped"))
                continue
            events, w = _parse_jsonl_records(root, st.rel_path, unit_key)
            warnings.extend(w)
            for line_no, row in events:
                at_ts = _parse_ts(row.get("at"), st.mtime_ns / 1e9)
                undo_tok = _as_str(row.get("undo_token"), "")
                undid_tok = _as_str(row.get("undid"), "")
                state_val = undo_tok if undo_tok else undid_tok
                ops.append(_row_op("workflows", {
                    "kind": "memory_log",
                    "wf_id": f"imp-{line_no:09d}",
                    "topic_id": "",
                    "job_key": "",
                    "state": state_val,
                    "payload_json": _compact_json(row),
                    "revision": 1,
                    "created_at": at_ts,
                    "updated_at": at_ts,
                }))

    uhash = _hash_ops(ops)
    watermarks = tuple((st.rel_path, st.ino, st.mtime_ns, st.size, uhash, 1 if st.is_symlink else 0) for st in stamps)
    return UnitResult(unit_key, watermarks, tuple(ops), tuple(warnings), unit_hash=uhash)


def _build_web_inbox_unit(root: Path, unit_key: str, stamps: list[FileStamp]) -> UnitResult:
    warnings: list[ImportWarning] = []
    ops: list[RowOp] = []
    base_url = ""
    wal_gen = 0
    merged_ops: dict[str, dict] = {}
    latest = 0.0

    ordered = sorted(stamps, key=lambda st: 0 if st.rel_path.endswith(".json") else 1)
    for st in ordered:
        mtime = st.mtime_ns / 1e9
        if mtime > latest:
            latest = mtime
        if st.rel_path.endswith(".json"):
            parsed, _ = _load_stamp_json(root, st, warnings)
            if isinstance(parsed, dict):
                base_url = _as_str(parsed.get("base_url"), "")
                wal_gen = _as_int(parsed.get("wal_gen"), 0)
                raw_ops = parsed.get("ops")
                if isinstance(raw_ops, dict):
                    for op_id, row in raw_ops.items():
                        if isinstance(op_id, str) and isinstance(row, dict):
                            merged_ops[op_id] = dict(row)
        else:
            if st.is_symlink or has_symlink_component(root, st.rel_path):
                warnings.append(ImportWarning(st.rel_path, unit_key, "symlink_skipped"))
                continue
            events, w = _parse_jsonl_records(root, st.rel_path, unit_key)
            warnings.extend(w)
            for _line_no, row in events:
                ev_gen = row.get("gen")
                if isinstance(ev_gen, bool) or ev_gen != wal_gen:
                    continue
                if base_url and row.get("base_url") not in (None, base_url):
                    continue
                ev_op = row.get("op")
                if ev_op == "set":
                    oid = _as_str(row.get("id"), "")
                    body = row.get("row")
                    if oid and isinstance(body, dict):
                        merged_ops[oid] = dict(body)
                elif ev_op == "ack":
                    ids = row.get("ids")
                    if isinstance(ids, list):
                        for oid in ids:
                            if isinstance(oid, str) and oid in merged_ops:
                                merged_ops[oid]["acked"] = True
                                merged_ops[oid].pop("data", None)

    ops.append(_row_op("kv_settings", {
        "namespace": "web",
        "key": "inbox_meta",
        "value_json": _compact_json({"base_url": base_url, "wal_gen": wal_gen}),
        "schema_version": 1,
        "revision": 1,
        "updated_at": latest,
    }))
    for op_id, row in merged_ops.items():
        status = "acked" if row.get("acked") else _as_str(row.get("state"), "done")
        ops.append(_row_op("client_ops", {
            "scope": "web_op",
            "op_id": op_id,
            "req_hash": "",
            "status": status,
            "holder_pid": 0,
            "holder_start": 0,
            "holder_boot": "",
            "fate": _as_str(row.get("message"), ""),
            "result_rev": 0,
            "result_seq": _as_int(row.get("seq"), 0),
            "result_json": _compact_json(row),
            "created_at": latest,
            "expires_at": 0.0,
        }))

    uhash = _hash_ops(ops)
    watermarks = tuple((st.rel_path, st.ino, st.mtime_ns, st.size, uhash, 1 if st.is_symlink else 0) for st in stamps)
    return UnitResult(unit_key, watermarks, tuple(ops), tuple(warnings), unit_hash=uhash)


def _build_pinned_topics_unit(root: Path, unit_key: str, stamps: list[FileStamp]) -> UnitResult:
    warnings: list[ImportWarning] = []
    ops: list[RowOp] = []
    chat_suffix = unit_key.split(":", 1)[1]
    for st in stamps:
        parsed, _ = _load_stamp_json(root, st, warnings)
        if not isinstance(parsed, dict):
            if parsed is not None:
                warnings.append(ImportWarning(st.rel_path, unit_key, "non_object_json"))
            continue
        mtime = st.mtime_ns / 1e9
        chat_id = _as_str(parsed.get("chat_id"), chat_suffix) or chat_suffix
        # Chat-level control plane (without message_id) goes to kv_settings('core', 'pinned-topics-meta:<chat>').
        meta_doc = {k: v for k, v in parsed.items() if k != "pins"}
        ops.append(_row_op("kv_settings", {
            "namespace": "core",
            "key": f"pinned-topics-meta:{chat_id}",
            "value_json": _compact_json(meta_doc),
            "schema_version": 1,
            "revision": 1,
            "updated_at": mtime,
        }))
        pins = parsed.get("pins")
        if isinstance(pins, list):
            for idx, pin in enumerate(pins):
                if not isinstance(pin, dict):
                    continue
                tid = _as_str(pin.get("topic_id"), f"pin-{idx}")
                mid = _as_str(pin.get("message_id"), "")
                pat = _parse_ts(pin.get("at"), mtime)
                ops.append(_row_op("channel_bindings", {
                    "channel_id": "feishu",
                    "binding_kind": "pinned_topic",
                    "entity_type": "topic",
                    "entity_id": tid,
                    "chat_id": chat_id,
                    "thread_id": "",
                    "root_message_id": "",
                    "message_id": mid,
                    "card_id": "",
                    "applink": "",
                    "state": _as_str(pin.get("group"), ""),
                    "extra_json": _compact_json(pin),
                    "created_at": pat,
                    "updated_at": pat,
                }))
    uhash = _hash_ops(ops)
    watermarks = tuple((st.rel_path, st.ino, st.mtime_ns, st.size, uhash, 1 if st.is_symlink else 0) for st in stamps)
    return UnitResult(unit_key, watermarks, tuple(ops), tuple(warnings), unit_hash=uhash)


def _build_channel_binding_unit(root: Path, unit_key: str, stamps: list[FileStamp]) -> UnitResult:
    warnings: list[ImportWarning] = []
    ops: list[RowOp] = []
    parts = unit_key.split(":", 2)
    bkind = parts[1]
    suffix = parts[2]
    for st in stamps:
        parsed, _ = _load_stamp_json(root, st, warnings)
        if not isinstance(parsed, dict):
            if parsed is not None:
                warnings.append(ImportWarning(st.rel_path, unit_key, "non_object_json"))
            continue
        mtime = st.mtime_ns / 1e9
        if bkind == "topic_link":
            for tid, entry in parsed.items():
                if not isinstance(tid, str) or not isinstance(entry, dict):
                    continue
                messages = entry.get("messages")
                if isinstance(messages, dict):
                    for mid, mrow in messages.items():
                        if not isinstance(mid, str) or not isinstance(mrow, dict):
                            continue
                        at_ts = _parse_ts(mrow.get("at"), mtime)
                        ops.append(_row_op("channel_bindings", {
                            "channel_id": "feishu",
                            "binding_kind": "topic_link",
                            "entity_type": "topic",
                            "entity_id": tid,
                            "chat_id": "",
                            "thread_id": _as_str(mrow.get("thread_id"), ""),
                            "root_message_id": "",
                            "message_id": mid,
                            "card_id": "",
                            "applink": "",
                            "state": "",
                            "extra_json": _compact_json(mrow),
                            "created_at": at_ts,
                            "updated_at": at_ts,
                        }))
                else:
                    mid = _as_str(entry.get("message_id"), "")
                    ops.append(_row_op("channel_bindings", {
                        "channel_id": "feishu",
                        "binding_kind": "topic_link",
                        "entity_type": "topic",
                        "entity_id": tid,
                        "chat_id": "",
                        "thread_id": _as_str(entry.get("thread_id"), ""),
                        "root_message_id": "",
                        "message_id": mid,
                        "card_id": "",
                        "applink": "",
                        "state": "",
                        "extra_json": _compact_json(entry),
                        "created_at": mtime,
                        "updated_at": mtime,
                    }))
            continue

        entity_id = _as_str(parsed.get("token"), "")
        if not entity_id:
            entity_id = _as_str(parsed.get("topic_id"), "")
        if not entity_id:
            entity_id = suffix
        msg_id = _as_str(parsed.get("message_id"), "")
        if not msg_id:
            msg_id = _as_str(parsed.get("card_message_id"), "")
        created_at = _parse_ts(parsed.get("created_at"), _parse_ts(parsed.get("sent_at"), mtime))
        updated_at = _parse_ts(parsed.get("updated_at"), created_at)
        ops.append(_row_op("channel_bindings", {
            "channel_id": _as_str(parsed.get("channel_id"), "feishu") or "feishu",
            "binding_kind": bkind,
            "entity_type": "record",
            "entity_id": entity_id,
            "chat_id": _as_str(parsed.get("chat_id"), ""),
            "thread_id": _as_str(parsed.get("thread_id"), ""),
            "root_message_id": _as_str(parsed.get("root_message_id"), ""),
            "message_id": msg_id,
            "card_id": _as_str(parsed.get("card_id"), ""),
            "applink": _as_str(parsed.get("applink"), ""),
            "state": _as_str(parsed.get("state"), _as_str(parsed.get("status"), "")),
            "extra_json": _compact_json(parsed),
            "created_at": created_at,
            "updated_at": updated_at,
        }))
        _extract_card_seq_ops(parsed, ops, updated_at)

    uhash = _hash_ops(ops)
    watermarks = tuple((st.rel_path, st.ino, st.mtime_ns, st.size, uhash, 1 if st.is_symlink else 0) for st in stamps)
    return UnitResult(unit_key, watermarks, tuple(ops), tuple(warnings), unit_hash=uhash)


def _build_generic_unit(root: Path, unit_key: str, stamps: list[FileStamp]) -> UnitResult:
    warnings: list[ImportWarning] = []
    ops: list[RowOp] = []
    counter_next = 0
    prefix, _, rest = unit_key.partition(":")

    for st in stamps:
        mtime = st.mtime_ns / 1e9
        if prefix == "meta":
            parsed, raw_text = _load_stamp_json(root, st, warnings)
            if rest == "topic_counter" and isinstance(parsed, dict):
                counter_next = _as_int(parsed.get("next"), 1)
            elif rest == "migrations" and raw_text is not None:
                ops.append(_row_op("meta", {"k": "migrations_json", "v": raw_text}))
            continue

        if prefix == "topic_alias":
            parsed, _ = _load_stamp_json(root, st, warnings)
            if isinstance(parsed, dict):
                tid = _as_str(parsed.get("topic_id"), "")
                if tid:
                    ops.append(_row_op("topic_aliases", {
                        "alias_hash": rest,
                        "channel_id": "feishu",
                        "chat_id": _as_str(parsed.get("chat_id"), ""),
                        "identifier": _as_str(parsed.get("identifier"), ""),
                        "topic_id": tid,
                        "routes_to": _as_str(parsed.get("routes_to"), ""),
                        "updated_at": mtime,
                    }))
            elif parsed is not None:
                warnings.append(ImportWarning(st.rel_path, unit_key, "non_object_json"))
            continue

        if prefix == "kv":
            ns, _, key = rest.partition(":")
            parsed, _ = _load_stamp_json(root, st, warnings)
            if parsed is not None:
                ops.append(_row_op("kv_settings", {
                    "namespace": ns,
                    "key": key,
                    "value_json": json.dumps(parsed, ensure_ascii=False, separators=(",", ":")),
                    "schema_version": _as_int(parsed.get("schema_version"), 1) if isinstance(parsed, dict) else 1,
                    "revision": max(1, _as_int(parsed.get("revision"), 1)) if isinstance(parsed, dict) else 1,
                    "updated_at": mtime,
                }))
            continue

        if prefix == "interaction":
            kind, _, tok = rest.partition(":")
            parsed, _ = _load_stamp_json(root, st, warnings)
            if isinstance(parsed, dict):
                created_at = _parse_ts(parsed.get("created_at"), mtime)
                updated_at = _parse_ts(parsed.get("updated_at"), created_at)
                ops.append(_row_op("interactions", {
                    "kind": kind,
                    "token": tok,
                    "topic_id": _as_str(parsed.get("topic_id"), ""),
                    "job_key": _as_str(parsed.get("job_key"), ""),
                    "status": _as_str(parsed.get("status"), "pending") or "pending",
                    "payload_json": _compact_json(parsed),
                    "revision": max(1, _as_int(parsed.get("revision"), 1)),
                    "created_at": created_at,
                    "updated_at": updated_at,
                }))
            elif parsed is not None:
                warnings.append(ImportWarning(st.rel_path, unit_key, "non_object_json"))
            continue

        if prefix == "client_op":
            scope, _, op_id = rest.partition(":")
            parsed, _ = _load_stamp_json(root, st, warnings)
            if isinstance(parsed, dict):
                created_at = _parse_ts(parsed.get("created_at"), _parse_ts(parsed.get("at"), mtime))
                ttl = RECEIPT_TTL_SECONDS if scope == "delivery_receipt" else (
                    SHORT_OP_TTL_SECONDS if scope in ("inbound", "stranger") else 0
                )
                expires_at = _parse_ts(parsed.get("expires_at"), (created_at + ttl) if ttl > 0 else 0.0)
                status = "done" if parsed.get("completed") else _as_str(parsed.get("status"), "done")
                ops.append(_row_op("client_ops", {
                    "scope": scope,
                    "op_id": op_id,
                    "req_hash": _as_str(parsed.get("req_hash"), ""),
                    "status": status,
                    "holder_pid": _as_int(parsed.get("pid"), 0),
                    "holder_start": _as_int(parsed.get("proc_start"), 0),
                    "holder_boot": _as_str(parsed.get("boot_id"), ""),
                    "fate": _as_str(parsed.get("fate"), ""),
                    "result_rev": _as_int(parsed.get("result_rev"), 0),
                    "result_seq": _as_int(parsed.get("result_seq"), 0),
                    "result_json": _compact_json(parsed),
                    "created_at": created_at,
                    "expires_at": expires_at,
                }))
            elif parsed is not None:
                warnings.append(ImportWarning(st.rel_path, unit_key, "non_object_json"))
            continue

        if prefix == "timer":
            kind, _, tkey = rest.partition(":")
            parsed, _ = _load_stamp_json(root, st, warnings)
            if isinstance(parsed, dict):
                due = _parse_ts(parsed.get("due_at"), _parse_ts(parsed.get("next_at"), 0.0))
                updated_at = _parse_ts(parsed.get("updated_at"), mtime)
                state_val = _as_str(parsed.get("state"), "enabled" if parsed.get("enabled") else "")
                ops.append(_row_op("timers", {
                    "kind": kind,
                    "timer_key": tkey,
                    "topic_id": _as_str(parsed.get("topic_id"), ""),
                    "state": state_val,
                    "next_due_at": due,
                    "payload_json": _compact_json(parsed),
                    "revision": max(1, _as_int(parsed.get("revision"), 1)),
                    "updated_at": updated_at,
                }))
            elif parsed is not None:
                warnings.append(ImportWarning(st.rel_path, unit_key, "non_object_json"))
            continue

        if prefix == "workflow":
            kind, _, wf_id = rest.partition(":")
            parsed, _ = _load_stamp_json(root, st, warnings)
            if isinstance(parsed, dict):
                created_at = _parse_ts(parsed.get("created_at"), _parse_ts(parsed.get("started_at"), mtime))
                updated_at = _parse_ts(parsed.get("updated_at"), created_at)
                state_val = _as_str(parsed.get("state"), "")
                if not state_val:
                    state_val = _as_str(parsed.get("status"), "")
                ops.append(_row_op("workflows", {
                    "kind": kind,
                    "wf_id": wf_id,
                    "topic_id": _as_str(parsed.get("topic_id"), ""),
                    "job_key": _as_str(parsed.get("job_key"), wf_id if kind == "turn_end" else ""),
                    "state": state_val,
                    "payload_json": json.dumps(parsed, ensure_ascii=False, separators=(",", ":")),
                    "revision": max(1, _as_int(parsed.get("revision"), 1)),
                    "created_at": created_at,
                    "updated_at": updated_at,
                }))
                _extract_card_seq_ops(parsed, ops, updated_at)
            elif parsed is not None:
                warnings.append(ImportWarning(st.rel_path, unit_key, "non_object_json"))
            continue

        if prefix in ("project_proposal", "project_tidy_proposal", "project_tidy_topic"):
            parsed, _ = _load_stamp_json(root, st, warnings)
            if isinstance(parsed, dict):
                item_kind = "tidy_topic" if prefix == "project_tidy_topic" else "proposal"
                item_id = f"tidy:{rest}" if prefix == "project_tidy_proposal" else rest
                created_at = _parse_ts(parsed.get("created_at"), mtime)
                updated_at = _parse_ts(parsed.get("decided_at"), created_at)
                ops.append(_row_op("project_items", {
                    "project_id": "_tidy",
                    "kind": item_kind,
                    "item_id": item_id,
                    "status": _as_str(parsed.get("state"), ""),
                    "payload_json": _compact_json(parsed),
                    "revision": 1,
                    "created_at": created_at,
                    "updated_at": updated_at,
                }))
            elif parsed is not None:
                warnings.append(ImportWarning(st.rel_path, unit_key, "non_object_json"))
            continue

        if prefix == "accounts_runtime":
            kind, _, item_key = rest.partition(":")
            if st.rel_path.endswith(".jsonl"):
                if st.is_symlink or has_symlink_component(root, st.rel_path):
                    warnings.append(ImportWarning(st.rel_path, unit_key, "symlink_skipped"))
                    continue
                events, w = _parse_jsonl_records(root, st.rel_path, unit_key)
                warnings.extend(w)
                ops.append(_row_op("accounts_runtime", {
                    "kind": kind,
                    "item_key": item_key,
                    "payload_json": _compact_json([row for _, row in events]),
                    "revision": 1,
                    "updated_at": mtime,
                }))
            else:
                parsed, _ = _load_stamp_json(root, st, warnings)
                if parsed is not None:
                    ops.append(_row_op("accounts_runtime", {
                        "kind": kind,
                        "item_key": item_key,
                        "payload_json": _compact_json(parsed),
                        "revision": 1,
                        "updated_at": mtime,
                    }))

    uhash = _hash_ops(ops)
    watermarks = tuple((st.rel_path, st.ino, st.mtime_ns, st.size, uhash, 1 if st.is_symlink else 0) for st in stamps)
    return UnitResult(unit_key, watermarks, tuple(ops), tuple(warnings), counter_next=counter_next, unit_hash=uhash)


def parse_unit(
    root: Path,
    unit_key: str,
    stamps: list[FileStamp],
    code_by_ref: dict[str, str],
    usage_by_ref: dict[str, tuple[int, float]],
    registered_codes: frozenset[str] = frozenset(),
) -> UnitResult:
    """Parse all files belonging to one logical ``unit_key`` into deterministic SQLite row ops."""
    if unit_key.startswith("turn:"):
        return _build_turn_unit(root, unit_key, stamps)
    if unit_key.startswith("topic:"):
        return _build_topic_unit(root, unit_key, stamps, code_by_ref, usage_by_ref)
    if unit_key.startswith("project:"):
        return _build_project_unit(root, unit_key, stamps, code_by_ref, usage_by_ref)
    if unit_key == "desk":
        return _build_desk_unit(root, unit_key, stamps)
    if unit_key == "topic_pins":
        return _build_topic_pins_unit(root, unit_key, stamps)
    if unit_key.startswith("vr:"):
        return _build_verified_result_unit(root, unit_key, stamps)
    if unit_key.startswith("checkpoint:"):
        return _build_checkpoint_unit(root, unit_key, stamps)
    if unit_key.startswith("question:"):
        return _build_question_unit(root, unit_key, stamps)
    if unit_key in ("memory_global", "memory_codes", "memory_usage", "memory_review", "memory_log"):
        return _build_memory_special_unit(root, unit_key, stamps, code_by_ref, usage_by_ref, registered_codes)
    if unit_key == "web_inbox":
        return _build_web_inbox_unit(root, unit_key, stamps)
    if unit_key.startswith("pinned_topics:"):
        return _build_pinned_topics_unit(root, unit_key, stamps)
    if unit_key.startswith("channel_binding:"):
        return _build_channel_binding_unit(root, unit_key, stamps)
    return _build_generic_unit(root, unit_key, stamps)


def warnings_path(staging_db: Path) -> Path:
    """Path of the sidecar JSONL recording explicitly skipped/corrupt source files."""
    path = Path(staging_db)
    return path.with_name(f"{path.name}.warnings.jsonl")


def import_meta_path(staging_db: Path) -> Path:
    """Path of the sidecar JSON carrying Round 1/2 unit hashes and scan metadata for ``state_verify``."""
    path = Path(staging_db)
    return path.with_name(f"{path.name}.import_meta.json")


def _open_staging(staging_db: Path, fresh: bool) -> sqlite3.Connection:
    db_path = Path(staging_db)
    db_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if fresh:
        for artifact in (db_path, Path(f"{db_path}-wal"), Path(f"{db_path}-shm")):
            with contextlib.suppress(FileNotFoundError):
                artifact.unlink()
    elif not db_path.is_file():
        raise RuntimeError(f"staging_db 不存在，请先执行 round1：{db_path}")
    conn = sqlite3.connect(str(db_path), timeout=30, isolation_level=None)
    if fresh:
        conn.execute("PRAGMA auto_vacuum=INCREMENTAL")
        conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA temp_store=MEMORY")
    conn.execute("PRAGMA mmap_size=0")
    conn.execute("PRAGMA wal_autocheckpoint=0")
    conn.execute("PRAGMA cache_size=-65536")
    if fresh:
        for stmt in schema.SCHEMA_V1_DDL + schema.SCHEMA_V2_DDL:
            conn.execute(stmt)
    return conn


def _delete_unit_rows(conn: sqlite3.Connection, unit_key: str) -> None:
    rows = conn.execute(
        "SELECT table_name, pk_json FROM import_unit_rows WHERE unit_key = ?",
        (unit_key,),
    ).fetchall()
    for table_name, pk_json in rows:
        pk_cols = TABLE_PK_COLS.get(table_name)
        if not pk_cols:
            continue
        if table_name in ("card_sequences", "channel_bindings"):
            still_shared = conn.execute(
                "SELECT 1 FROM import_unit_rows WHERE table_name = ? AND pk_json = ? AND unit_key <> ? LIMIT 1",
                (table_name, pk_json, unit_key),
            ).fetchone()
            if still_shared is not None:
                continue
        pk_vals = json.loads(pk_json)
        if not isinstance(pk_vals, list) or len(pk_vals) != len(pk_cols):
            continue
        where = " AND ".join(f"{col} = ?" for col in pk_cols)
        conn.execute(f"DELETE FROM {table_name} WHERE {where}", tuple(pk_vals))
    conn.execute("DELETE FROM import_unit_rows WHERE unit_key = ?", (unit_key,))
    conn.execute("DELETE FROM import_watermarks WHERE unit_key = ?", (unit_key,))


def _insert_row_op(
    conn: sqlite3.Connection,
    op: RowOp,
    unit_key: str,
    runtime_warnings: list[ImportWarning],
) -> tuple[object, ...] | None:
    cols_sql = ", ".join(op.cols)
    placeholders = ", ".join("?" for _ in op.cols)

    if op.table == "channel_bindings":
        col_map = dict(zip(op.cols, op.values))
        msg_id = _as_str(col_map.get("message_id"), "")
        if msg_id:
            existing = conn.execute(
                "SELECT id FROM channel_bindings WHERE channel_id = ? AND binding_kind = ? "
                "AND entity_type = ? AND entity_id = ? AND message_id = ?",
                (
                    col_map["channel_id"],
                    col_map["binding_kind"],
                    col_map["entity_type"],
                    col_map["entity_id"],
                    msg_id,
                ),
            ).fetchone()
            if existing is not None:
                row_id = int(existing[0])
                assigns = ", ".join(f"{col} = ?" for col in op.cols)
                conn.execute(f"UPDATE channel_bindings SET {assigns} WHERE id = ?", (*op.values, row_id))
                return (row_id,)
        cur = conn.execute(f"INSERT INTO channel_bindings({cols_sql}) VALUES ({placeholders})", op.values)
        return (int(cur.lastrowid),)

    if op.table == "card_sequences":
        conn.execute(
            "INSERT INTO card_sequences(channel_id, card_id, seq, config_seq, updated_at) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(channel_id, card_id) DO UPDATE SET "
            "seq = MAX(card_sequences.seq, excluded.seq), "
            "config_seq = MAX(card_sequences.config_seq, excluded.config_seq), "
            "updated_at = MAX(card_sequences.updated_at, excluded.updated_at)",
            op.values,
        )
        return op.pk

    # Explicit PK-only upsert (NEVER INSERT OR REPLACE) so secondary UNIQUE index collisions raise IntegrityError
    # instead of silently deleting existing valid rows.
    pk_cols = TABLE_PK_COLS[op.table]
    pk_sql = ", ".join(pk_cols)
    non_pk = [col for col in op.cols if col not in pk_cols]
    if non_pk:
        update_sql = ", ".join(f"{col} = excluded.{col}" for col in non_pk)
        upsert_sql = f"INSERT INTO {op.table}({cols_sql}) VALUES ({placeholders}) ON CONFLICT({pk_sql}) DO UPDATE SET {update_sql}"
    else:
        upsert_sql = f"INSERT INTO {op.table}({cols_sql}) VALUES ({placeholders}) ON CONFLICT({pk_sql}) DO NOTHING"

    try:
        conn.execute(upsert_sql, op.values)
        return op.pk
    except sqlite3.IntegrityError as exc:
        if op.table == "topics" and "topic_number" in op.cols:
            col_map = dict(zip(op.cols, op.values))
            extra = json.loads(_as_str(col_map.get("extra_json"), "{}"))
            extra["duplicate_topic_number"] = col_map["topic_number"]
            col_map["topic_number"] = 0
            col_map["extra_json"] = _compact_json(extra)
            vals = tuple(col_map[c] for c in op.cols)
            conn.execute(upsert_sql, vals)
            runtime_warnings.append(ImportWarning(unit_key, unit_key, "duplicate_topic_number", str(exc)))
            return op.pk
        if op.table == "memories" and "short_code" in op.cols:
            col_map = dict(zip(op.cols, op.values))
            col_map["short_code"] = None
            vals = tuple(col_map[c] for c in op.cols)
            conn.execute(upsert_sql, vals)
            runtime_warnings.append(ImportWarning(unit_key, unit_key, "duplicate_short_code", str(exc)))
            return op.pk
        raise


def _apply_unit_batch(
    conn: sqlite3.Connection,
    results: list[UnitResult],
    replace_existing: bool,
    runtime_warnings: list[ImportWarning],
    deferred_unit_rows: list[tuple[str, str, str]] | None = None,
    deferred_watermarks: list[tuple[str, str, int, int, int, str, int]] | None = None,
) -> None:
    if not results:
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        for res in results:
            if replace_existing:
                _delete_unit_rows(conn, res.unit_key)
            for op in res.ops:
                pk_val = _insert_row_op(conn, op, res.unit_key, runtime_warnings)
                if pk_val is not None:
                    row_entry = (res.unit_key, op.table, json.dumps(list(pk_val), ensure_ascii=False))
                    if deferred_unit_rows is not None:
                        deferred_unit_rows.append(row_entry)
                    else:
                        conn.execute(
                            "INSERT INTO import_unit_rows(unit_key, table_name, pk_json) VALUES (?, ?, ?)",
                            row_entry,
                        )
            if res.watermarks:
                wm_rows = [(rp, res.unit_key, ino, mns, sz, sha, is_sym) for rp, ino, mns, sz, sha, is_sym in res.watermarks]
                if deferred_watermarks is not None:
                    deferred_watermarks.extend(wm_rows)
                else:
                    conn.executemany(
                        "INSERT OR REPLACE INTO import_watermarks(rel_path, unit_key, ino, mtime_ns, size, sha256_norm, is_symlink) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)",
                        wm_rows,
                    )
        conn.execute("COMMIT")
    except BaseException:
        with contextlib.suppress(sqlite3.Error):
            conn.execute("ROLLBACK")
        raise


def _backfill_topic_aliases(conn: sqlite3.Connection) -> int:
    """Reverse-hash known ``(chat_id, identifier)`` pairs to populate plaintext columns on ``topic_aliases``."""
    missing = {
        row[0]
        for row in conn.execute(
            "SELECT alias_hash FROM topic_aliases WHERE chat_id = '' OR identifier = ''"
        ).fetchall()
    }
    if not missing:
        return 0
    updates: list[tuple[str, str, str]] = []

    def try_pair(chat_id: str, ident: str) -> None:
        if not chat_id or not ident:
            return
        digest = hashlib.sha256(f"{chat_id}\0{ident}".encode("utf-8")).hexdigest()
        if digest in missing:
            missing.remove(digest)
            updates.append((chat_id, ident, digest))

    for chat_id, extra_json in conn.execute("SELECT legacy_chat_id, extra_json FROM topics").fetchall():
        if not missing:
            break
        if not chat_id:
            continue
        try:
            extra = json.loads(extra_json)
        except ValueError:
            continue
        if isinstance(extra, dict):
            for key in ("root_id", "thread_id"):
                val = extra.get(key)
                if isinstance(val, str) and val:
                    try_pair(chat_id, val)

    if missing:
        for chat_id, job_key in conn.execute("SELECT legacy_chat_id, job_key FROM turns").fetchall():
            if not missing:
                break
            try_pair(chat_id, job_key)

    if missing:
        for chat_id, msg_id, root_id, thread_id in conn.execute(
            "SELECT chat_id, message_id, root_message_id, thread_id FROM channel_bindings"
        ).fetchall():
            if not missing:
                break
            for ident in (msg_id, root_id, thread_id):
                if ident:
                    try_pair(chat_id, ident)

    if updates:
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.executemany(
                "UPDATE topic_aliases SET chat_id = ?, identifier = ? WHERE alias_hash = ?",
                updates,
            )
            conn.execute("COMMIT")
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                conn.execute("ROLLBACK")
            raise
    return len(updates)


def _refresh_meta(conn: sqlite3.Connection, counter_next: int, import_state: str = "") -> None:
    row_topic = conn.execute("SELECT COALESCE(MAX(topic_number), 0) FROM topics").fetchone()
    row_job = conn.execute("SELECT COALESCE(MAX(job_id), 0) FROM turns").fetchone()
    max_topic = int(row_topic[0]) if row_topic and row_topic[0] is not None else 0
    max_job = int(row_job[0]) if row_job and row_job[0] is not None else 0

    existing = dict(conn.execute("SELECT k, v FROM meta").fetchall())
    prev_next_topic = _as_int(existing.get("next_topic_number"), 1)
    prev_next_job = _as_int(existing.get("next_job_id"), 1)
    existing["schema_version"] = str(version.SCHEMA_VERSION)
    existing.setdefault("epoch", "1")
    existing.setdefault("generation", uuid.uuid4().hex)
    existing["min_changes_seq"] = "1"
    existing["next_topic_number"] = str(max(1, prev_next_topic, counter_next, max_topic + 1))
    existing["next_job_id"] = str(max(1, prev_next_job, max_job + 1))
    existing["migrated_from_file_at"] = str(time.time())
    existing.setdefault("migrations_json", "{}")
    if import_state:
        existing["import_state"] = import_state

    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.executemany("INSERT OR REPLACE INTO meta(k, v) VALUES (?, ?)", sorted(existing.items()))
        conn.execute("COMMIT")
    except BaseException:
        with contextlib.suppress(sqlite3.Error):
            conn.execute("ROLLBACK")
        raise


def _collect_table_counts(conn: sqlite3.Connection) -> tuple[tuple[str, int], ...]:
    counts: list[tuple[str, int]] = []
    for table in schema.TABLES:
        row = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
        counts.append((table, int(row[0]) if row else 0))
    return tuple(counts)


def _write_sidecars(
    staging_db: Path,
    warnings: list[ImportWarning],
    unit_hashes: dict[str, str],
    meta_extra: dict[str, object],
) -> None:
    wpath = warnings_path(staging_db)
    lines = [
        json.dumps(
            {"rel_path": w.rel_path, "unit_key": w.unit_key, "reason": w.reason, "detail": w.detail},
            ensure_ascii=False,
            separators=(",", ":"),
        )
        for w in sorted(warnings, key=lambda item: (item.rel_path, item.reason))
    ]
    wpath.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    mpath = import_meta_path(staging_db)
    payload = {
        "schema_version": version.SCHEMA_VERSION,
        "warnings_count": len(warnings),
        "warnings_by_rel": {w.rel_path: w.reason for w in warnings},
        "unit_hashes": unit_hashes,
        **meta_extra,
    }
    mpath.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def _load_existing_meta(staging_db: Path) -> tuple[dict[str, str], dict[str, ImportWarning]]:
    mpath = import_meta_path(staging_db)
    unit_hashes: dict[str, str] = {}
    warnings_by_rel: dict[str, ImportWarning] = {}
    if mpath.is_file():
        try:
            doc = json.loads(mpath.read_text(encoding="utf-8"))
            if isinstance(doc, dict) and isinstance(doc.get("unit_hashes"), dict):
                unit_hashes = {str(k): str(v) for k, v in doc["unit_hashes"].items()}
        except (OSError, ValueError):
            unit_hashes = {}
    wpath = warnings_path(staging_db)
    if wpath.is_file():
        try:
            for line in wpath.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                row = json.loads(line)
                if isinstance(row, dict) and isinstance(row.get("rel_path"), str):
                    warnings_by_rel[row["rel_path"]] = ImportWarning(
                        rel_path=row["rel_path"],
                        unit_key=_as_str(row.get("unit_key"), ""),
                        reason=_as_str(row.get("reason"), ""),
                        detail=_as_str(row.get("detail"), ""),
                    )
        except (OSError, ValueError):
            warnings_by_rel = {}
    return unit_hashes, warnings_by_rel


def run_round1(
    state_dir: Path,
    staging_db: Path,
    workers: int = DEFAULT_WORKERS,
    run_migrate: bool = False,
) -> ImportReport:
    """Round 1 online concurrent pre-import of all allowlisted state files into ``staging_db``."""
    started = time.monotonic()
    root = Path(state_dir)
    if run_migrate:
        core_migrate.migrate(root)

    scan_started_ns = time.time_ns()
    stamps, dir_stamps = scan_state_files_with_dirs(root, workers=workers)
    units: dict[str, list[FileStamp]] = {}
    for stamp in stamps.values():
        units.setdefault(stamp.unit_key, []).append(stamp)

    code_by_ref, usage_by_ref, registered_codes = _load_memory_aux_maps(root)
    conn = _open_staging(staging_db, fresh=True)
    all_warnings: list[ImportWarning] = []
    unit_hashes: dict[str, str] = {}
    counter_next = 1
    try:
        ordered_items = sorted(units.items(), key=lambda item: item[0])
        batch: list[UnitResult] = []
        deferred_unit_rows: list[tuple[str, str, str]] = []
        deferred_watermarks: list[tuple[str, str, int, int, int, str, int]] = []
        pool_workers = max(1, min(workers, 16))
        with ThreadPoolExecutor(max_workers=pool_workers) as pool:
            for res in pool.map(
                lambda pair: parse_unit(root, pair[0], pair[1], code_by_ref, usage_by_ref, registered_codes),
                ordered_items,
            ):
                if res.counter_next > counter_next:
                    counter_next = res.counter_next
                all_warnings.extend(res.warnings)
                unit_hashes[res.unit_key] = res.unit_hash
                batch.append(res)
                if len(batch) >= 500:
                    _apply_unit_batch(
                        conn,
                        batch,
                        replace_existing=False,
                        runtime_warnings=all_warnings,
                        deferred_unit_rows=deferred_unit_rows,
                        deferred_watermarks=deferred_watermarks,
                    )
                    batch.clear()
        if batch:
            _apply_unit_batch(
                conn,
                batch,
                replace_existing=False,
                runtime_warnings=all_warnings,
                deferred_unit_rows=deferred_unit_rows,
                deferred_watermarks=deferred_watermarks,
            )
            batch.clear()

        _backfill_topic_aliases(conn)
        _refresh_meta(conn, counter_next=counter_next, import_state="round1")
        counts = _collect_table_counts(conn)

        # Append temporary tracking tables strictly at the tail of the DB file so Round 2 DROP + incremental_vacuum
        # truncates tail pages in O(1) without relocating domain B-tree pages.
        for stmt in IMPORT_TRACKING_TABLES_DDL:
            conn.execute(stmt)
        conn.execute("BEGIN IMMEDIATE")
        try:
            if deferred_watermarks:
                conn.executemany(
                    "INSERT OR REPLACE INTO import_watermarks(rel_path, unit_key, ino, mtime_ns, size, sha256_norm, is_symlink) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    deferred_watermarks,
                )
            if deferred_unit_rows:
                conn.executemany(
                    "INSERT INTO import_unit_rows(unit_key, table_name, pk_json) VALUES (?, ?, ?)",
                    deferred_unit_rows,
                )
            if dir_stamps:
                conn.executemany(
                    "INSERT OR REPLACE INTO import_dir_watermarks(rel_dir, mtime_ns, ctime_ns, scan_started_ns) VALUES (?, ?, ?, ?)",
                    [(rel_dir, mns, cns, scan_started_ns) for rel_dir, (mns, cns) in dir_stamps.items()],
                )
            conn.execute("COMMIT")
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                conn.execute("ROLLBACK")
            raise
        for stmt in IMPORT_TRACKING_INDEXES_DDL:
            conn.execute(stmt)
        conn.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
    finally:
        conn.close()

    duration = time.monotonic() - started
    _write_sidecars(
        Path(staging_db),
        all_warnings,
        unit_hashes,
        {
            "round": "round1",
            "scanned_files": len(stamps),
            "processed_units": len(units),
            "round1_units": sorted(units),
            "round2_units": [],
            "duration_seconds": duration,
        },
    )
    return ImportReport(
        round_name="round1",
        state_dir=str(root),
        staging_db=str(staging_db),
        scanned_files=len(stamps),
        processed_units=len(units),
        deleted_units=0,
        table_counts=counts,
        warnings_count=len(all_warnings),
        duration_seconds=duration,
        finalized=False,
    )


def run_round2(
    state_dir: Path,
    staging_db: Path,
    workers: int = DEFAULT_WORKERS,
    finalize: bool = True,
    run_migrate: bool = False,
) -> ImportReport:
    """Round 2 fast incremental sync using ``import_watermarks``, ``import_dir_watermarks`` and ``import_unit_rows``."""
    started = time.monotonic()
    root = Path(state_dir)
    if run_migrate:
        core_migrate.migrate(root)

    unit_hashes, prev_warnings = _load_existing_meta(Path(staging_db))
    conn = _open_staging(staging_db, fresh=False)
    runtime_warnings: list[ImportWarning] = []
    affected_units: set[str] = set()
    deleted_units: set[str] = set()
    counter_next = 1
    try:
        meta_state_row = conn.execute("SELECT v FROM meta WHERE k = 'import_state'").fetchone()
        if meta_state_row is not None and str(meta_state_row[0]) == "finalized":
            raise RuntimeError("staging_db 已做完 Round 2 收尾（finalized），禁止重复执行 round2，请从 round1 重新预导入")
        existing_tables = {
            str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        }
        if "import_watermarks" not in existing_tables or "import_unit_rows" not in existing_tables:
            raise RuntimeError("staging_db 缺少 Round 1 追踪表（import_watermarks / import_unit_rows），请先执行 round1")

        wm_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(import_watermarks)").fetchall()}
        old_marks: dict[str, tuple[str, int, int, int, bool]] = {}
        if "is_symlink" in wm_cols:
            wm_rows = conn.execute(
                "SELECT rel_path, unit_key, ino, mtime_ns, size, is_symlink FROM import_watermarks"
            ).fetchall()
            for rel_path, uk, ino, mns, sz, is_sym in wm_rows:
                old_marks[rel_path] = (uk, int(ino), int(mns), int(sz), bool(is_sym))
        else:
            wm_rows = conn.execute(
                "SELECT rel_path, unit_key, ino, mtime_ns, size FROM import_watermarks"
            ).fetchall()
            for rel_path, uk, ino, mns, sz in wm_rows:
                old_marks[rel_path] = (uk, int(ino), int(mns), int(sz), False)

        old_dirs: dict[str, tuple[int, int, int]] = {}
        if "import_dir_watermarks" in existing_tables:
            dir_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(import_dir_watermarks)").fetchall()}
            if "scan_started_ns" in dir_cols:
                for rel_dir, mns, cns, scan_ns in conn.execute(
                    "SELECT rel_dir, mtime_ns, ctime_ns, scan_started_ns FROM import_dir_watermarks"
                ).fetchall():
                    old_dirs[str(rel_dir)] = (int(mns), int(cns), int(scan_ns))
            else:
                for rel_dir, mns, cns in conn.execute(
                    "SELECT rel_dir, mtime_ns, ctime_ns FROM import_dir_watermarks"
                ).fetchall():
                    old_dirs[str(rel_dir)] = (int(mns), int(cns), 0)

        unchanged_dirs = frozenset(
            rel_dir
            for rel_dir, (prev_mns, prev_cns, prev_scan_ns) in old_dirs.items()
            if _is_atomic_skip_dir(rel_dir)
            and prev_scan_ns > 0
            and (prev_scan_ns - max(prev_mns, prev_cns)) >= ATOMIC_SKIP_MIN_AGE_NS
            and _dir_mtime_ctime(root, rel_dir) == (prev_mns, prev_cns)
        )

        scan_started_ns = time.time_ns()
        stamps, new_dir_stamps = scan_state_files_with_dirs(root, workers=workers, skip_dirs=unchanged_dirs)
        # Re-hydrate unchanged atomic directories from previous watermarks preserving exact is_symlink bit.
        if unchanged_dirs:
            prefixes = tuple(f"{d}/" for d in unchanged_dirs)
            for rel_path, (uk, ino, mns, sz, is_sym) in old_marks.items():
                if rel_path.startswith(prefixes) and rel_path not in stamps:
                    stamps[rel_path] = FileStamp(rel_path, uk, ino, mns, sz, is_sym)

        units_now: dict[str, list[FileStamp]] = {}
        for stamp in stamps.values():
            units_now.setdefault(stamp.unit_key, []).append(stamp)

        # Detect added, modified or deleted files and collect all impacted unit keys.
        for rel_path, stamp in stamps.items():
            prev = old_marks.get(rel_path)
            if prev is None or prev != (stamp.unit_key, stamp.ino, stamp.mtime_ns, stamp.size, stamp.is_symlink):
                affected_units.add(stamp.unit_key)
                if prev is not None and prev[0] != stamp.unit_key:
                    affected_units.add(prev[0])
        for rel_path, (old_uk, _, _, _, _) in old_marks.items():
            if rel_path not in stamps:
                affected_units.add(old_uk)
                prev_warnings.pop(rel_path, None)

        # If memory_codes or memory_usage changed, refresh dependent memory units as well.
        if "memory_codes" in affected_units or "memory_usage" in affected_units:
            for uk in units_now:
                if uk == "memory_global" or uk.startswith("topic:") or uk.startswith("project:"):
                    affected_units.add(uk)

        to_parse = sorted(uk for uk in affected_units if uk in units_now)
        deleted_units = {uk for uk in affected_units if uk not in units_now}

        # Clear warnings belonging to units being re-parsed or deleted.
        for rel_path in list(prev_warnings):
            if prev_warnings[rel_path].unit_key in affected_units:
                prev_warnings.pop(rel_path, None)

        if deleted_units:
            conn.execute("BEGIN IMMEDIATE")
            try:
                for uk in sorted(deleted_units):
                    _delete_unit_rows(conn, uk)
                    unit_hashes.pop(uk, None)
                conn.execute("COMMIT")
            except BaseException:
                with contextlib.suppress(sqlite3.Error):
                    conn.execute("ROLLBACK")
                raise

        if to_parse:
            code_by_ref, usage_by_ref, registered_codes = _load_memory_aux_maps(root)
            pool_workers = max(1, min(workers, 16))
            batch: list[UnitResult] = []
            with ThreadPoolExecutor(max_workers=pool_workers) as pool:
                for res in pool.map(
                    lambda uk: parse_unit(root, uk, units_now[uk], code_by_ref, usage_by_ref, registered_codes),
                    to_parse,
                ):
                    if res.counter_next > counter_next:
                        counter_next = res.counter_next
                    for w in res.warnings:
                        prev_warnings[w.rel_path] = w
                    unit_hashes[res.unit_key] = res.unit_hash
                    batch.append(res)
                    if len(batch) >= 200:
                        _apply_unit_batch(conn, batch, replace_existing=True, runtime_warnings=runtime_warnings)
                        batch.clear()
            if batch:
                _apply_unit_batch(conn, batch, replace_existing=True, runtime_warnings=runtime_warnings)
                batch.clear()

        for w in runtime_warnings:
            prev_warnings[w.rel_path] = w

        if new_dir_stamps and not finalize:
            conn.execute(IMPORT_TRACKING_TABLES_DDL[2])
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.executemany(
                    "INSERT OR REPLACE INTO import_dir_watermarks(rel_dir, mtime_ns, ctime_ns, scan_started_ns) VALUES (?, ?, ?, ?)",
                    [(rel_dir, mns, cns, scan_started_ns) for rel_dir, (mns, cns) in new_dir_stamps.items()],
                )
                conn.execute("COMMIT")
            except BaseException:
                with contextlib.suppress(sqlite3.Error):
                    conn.execute("ROLLBACK")
                raise

        if any(uk.startswith(("topic:", "topic_alias:", "turn:", "channel_binding:")) for uk in affected_units):
            _backfill_topic_aliases(conn)

        parsed_counter, _, err_counter = _read_json_file(root, "topics/counter.json")
        if err_counter is None and isinstance(parsed_counter, dict):
            counter_next = max(counter_next, _as_int(parsed_counter.get("next"), 1))
        _refresh_meta(conn, counter_next=counter_next, import_state="finalized" if finalize else "round2")
        counts = _collect_table_counts(conn)

        if finalize:
            conn.execute("DROP TABLE IF EXISTS import_watermarks")
            conn.execute("DROP TABLE IF EXISTS import_unit_rows")
            conn.execute("DROP TABLE IF EXISTS import_dir_watermarks")
            conn.execute("PRAGMA incremental_vacuum").fetchall()
            ckpt = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            if ckpt is None or tuple(ckpt) != (0, 0, 0):
                raise RuntimeError(f"Round 2 收尾 wal_checkpoint(TRUNCATE) 未清空 WAL：{ckpt}")
            jmode = conn.execute("PRAGMA journal_mode=DELETE").fetchone()
            if jmode is None or str(jmode[0]).lower() != "delete":
                raise RuntimeError(f"Round 2 收尾切换 journal_mode=DELETE 未切回：{jmode}")
    finally:
        conn.close()

    if finalize:
        leftover = [str(Path(f"{staging_db}{sfx}")) for sfx in ("-wal", "-shm") if Path(f"{staging_db}{sfx}").exists()]
        if leftover:
            raise RuntimeError(f"Round 2 收尾后仍残留 WAL/SHM 文件：{leftover}")

    duration = time.monotonic() - started
    final_warnings = list(prev_warnings.values())
    _write_sidecars(
        Path(staging_db),
        final_warnings,
        unit_hashes,
        {
            "round": "round2",
            "scanned_files": len(stamps),
            "processed_units": len(to_parse),
            "deleted_units": len(deleted_units),
            "round2_units": sorted(affected_units),
            "duration_seconds": duration,
            "finalized": finalize,
        },
    )
    return ImportReport(
        round_name="round2",
        state_dir=str(root),
        staging_db=str(staging_db),
        scanned_files=len(stamps),
        processed_units=len(to_parse),
        deleted_units=len(deleted_units),
        table_counts=counts,
        warnings_count=len(final_warnings),
        duration_seconds=duration,
        finalized=finalize,
    )


def report_dict(report: ImportReport) -> dict[str, object]:
    """Serialize ``ImportReport`` into a plain JSON-safe dictionary."""
    return {
        "round": report.round_name,
        "state_dir": report.state_dir,
        "staging_db": report.staging_db,
        "scanned_files": report.scanned_files,
        "processed_units": report.processed_units,
        "deleted_units": report.deleted_units,
        "table_counts": dict(report.table_counts),
        "warnings_count": report.warnings_count,
        "duration_seconds": round(report.duration_seconds, 4),
        "finalized": report.finalized,
    }
