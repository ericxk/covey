"""Async replica writer from authoritative file records into the host-local page database.

Every table keeps a single write domain (``turns``, ``checkpoints``, ``turn_steps``, ``questions``, ``topics``, and
``kv_settings(page.bridge)``). Write-thread hooks perform zero disk I/O and zero JSON decoding: they only check folder
names and cached ``owner_chat`` in memory, coalesce updates per key into bounded dicts, and wake one background worker
thread. Group-chat records never enter the page database. The Bridge role maintains a 10-second ``page.bridge`` health
heartbeat, 10-minute bidirectional incremental reconciliation (with reverse active-row checks and exponential backoff
capped at 30 minutes), and low-speed chunked full reconciliation on startup ``warm_records`` completion or runtime DB
``generation`` changes. Task runners run in lightweight ``runner`` mode and flush terminal writes for at most 1 second
before exiting.
"""
from __future__ import annotations

from collections.abc import Mapping
import copy
import datetime as dt
import functools
import json
import logging
import os
from pathlib import Path
import re
import threading
import time
from urllib.parse import quote

from covey.core import (
    ask_kinds,
    board_read,
    butler,
    checkpoint as checkpoint_mod,
    decision_pack,
    desk_state,
    file_lock,
    jobs,
    look,
    memory_words,
    night_auto_advance,
    paths,
    state as core_state,
    state_router,
    store as core_store,
    text as core_text,
    topics as core_topics,
    trace_store,
    triage,
    versions,
    web_sync as core_web_sync,
)
from covey.core.attachments import (
    ATTACHMENT_LINE_RE,
    ATTACHMENTS_HEADER,
    ATTACHMENTS_HINT,
    FAILED_HEADER,
    attachment_summary,
    without_original,
)
from covey.core.statuses import ENDED, NOT_ENDED, OPEN_QUESTIONS
from covey.state import client, place, wire

_LOG = logging.getLogger(__name__)

HEARTBEAT_SECONDS = 10.0
RECONCILE_SECONDS = 600.0
RECONCILE_WINDOW_MIN = 900.0
RECONCILE_WINDOW_SLACK = 60.0
RECONCILE_SLOW_SECONDS = 0.5
RECONCILE_BACKOFF_MAX = 1800.0
FULL_CHUNK_SIZE = 200
TOPIC_CHUNK_SIZE = 20
TOPIC_CHUNK_SECONDS = 0.15
FULL_CHUNK_PAUSE = 0.2
STEP_MIN_INTERVAL = 1.0
RUNNER_FLUSH_SECONDS = 1.0
PENDING_MAX = 4096
CAS_MAX_RETRIES = 5
RPC_TIMEOUT = 5.0
RECONCILE_RPC_TIMEOUT = 15.0
LOG_COOLDOWN_SECONDS = 60.0
WEB_CONTEXT_CHARS = 2000
MAX_SOURCE_TOPICS = 6

# Non-terminal statuses queried during reverse reconciliation (covers all NOT_ENDED and OPEN_QUESTIONS states).
_DB_ACTIVE_TURN_STATUSES = [
    "queued", "running", "submitting", "waiting_user", "uncertain", "cancel_requested", "waiting_workspace",
]
_DB_PENDING_QUESTION_STATUSES = ["pending", "submitting", "uncertain"]
_CANCEL_REASONS = frozenset({
    "stale", "switched", "rewound", "lead_stop", "web_stop", "butler_stop",
    "project_done", "project_cancelled", "project_merged", "lead_closed",
    "task_ended", "branch_discarded", "interrupted", "runner_start_failed",
})
_DELEGATE_OPTION_WORDS = frozenset({"交给你定", "你看着办", "由你决定", "由你来定", "your call"})
_SKIPPED_TEXT = "不回答此题"
_RAW_TOPIC_NUM_RE = re.compile(r"^[Tt](\d{1,6})$")
_MEDIA_PATH_RE = re.compile(
    r"`(/[^`\n]*/incoming_media/[^`\n]+)`"
    r"|(/[^\s`'\"<>()（）\[\]]*/incoming_media/(?:[^\s`'\"<>()（）\[\]，。；]|\([^\s`'\"<>()（）\[\]，。；]+\)|（[^\s`'\"<>()（）\[\]，。；]+）)+)"
)
_IMAGE_WORD = "（图片）"
_THREAD_LINK = "https://applink.feishu.cn/client/thread/open?open_chat_id={chat}&open_thread_id={thread}"
_MESSAGE_LINK = "https://applink.feishu.cn/client/chat/open?openChatId={chat}&position={position}"
_EXEC_START_STAGES = ("backend_started", "backend_requested", "dispatched", "started")
_EXEC_END_STAGES = ("execution_finished", "finished", "completed")

_ACTIVE_LOCK = threading.Lock()
_ACTIVE: PageCopier | None = None


def _compact_json(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _as_int(value, default: int = 0) -> int:
    if isinstance(value, bool) or value is None:
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        raw = value.strip()
        if raw.lstrip("-").isdigit():
            return int(raw)
    return default


def _to_epoch(value) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        val = float(value)
        return val if val > 0 else None
    if isinstance(value, str) and value.strip():
        return core_state.epoch_seconds(value.strip())
    return None


def _record_file_ok(name: str) -> bool:
    return name.endswith(".json") and not name.startswith(".") and "/" not in name


def _is_transient_rpc_error(exc: BaseException) -> bool:
    """Only unreachable service or SQLite busy errors merit retry; malformed/oversized/rejected items are dropped."""
    return isinstance(exc, client.Unreachable) or (isinstance(exc, client.Refused) and exc.code == "busy")


def _record_revision(record) -> int | None:
    if isinstance(record, dict) and "revision" in record:
        return _as_int(record.get("revision"))
    return None


def _watch_folder_set(state_dir: Path) -> frozenset[str]:
    roots = {os.path.abspath(os.fspath(state_dir)), os.fspath(state_dir.expanduser().resolve())}
    folders: set[str] = set()
    for root in roots:
        folders.add(os.path.join(root, "jobs"))
        folders.add(os.path.join(root, "questions"))
    return frozenset(folders)





@functools.lru_cache(maxsize=4096)
def _scrub_text(raw: str) -> str:
    """Remove local attachment paths and machine paths while keeping attachment summaries intact."""
    if not raw:
        return ""
    lines = without_original(raw.replace("\r\n", "\n").replace("\r", "\n")).split("\n")
    out: list[str] = []
    idx = 0
    while idx < len(lines):
        line = lines[idx]
        head = line.strip()
        if head in (ATTACHMENTS_HEADER, FAILED_HEADER):
            images = files = failed = 0
            gap = False
            idx += 1
            while idx < len(lines):
                item = lines[idx].strip()
                if not item:
                    gap, idx = True, idx + 1
                    continue
                if head == ATTACHMENTS_HEADER and (match := ATTACHMENT_LINE_RE.fullmatch(item)):
                    if match[1] == "图片":
                        images += 1
                    else:
                        files += 1
                elif head == ATTACHMENTS_HEADER and item == ATTACHMENTS_HINT:
                    pass
                elif head == FAILED_HEADER and item.startswith("- "):
                    failed += 1
                else:
                    break
                gap, idx = False, idx + 1
            summary = attachment_summary(images, files, failed)
            before = next((each for each in reversed(out) if each.strip()), "")
            if summary and not (head == ATTACHMENTS_HEADER and before.startswith("附件：")):
                out.append(f"附件：{summary}")
            if gap and idx < len(lines):
                out.append("")
            continue
        out.append(_MEDIA_PATH_RE.sub(_IMAGE_WORD, line))
        idx += 1
    cleaned = "\n".join(out).rstrip()
    cleaned = core_text.local_links(cleaned)
    return core_text.no_paths(cleaned)


def _detect_bridge_version() -> str:
    """Short core commit SHA for ``page.bridge.version`` (zero subprocesses, read once at startup)."""
    root = paths.tool_root()
    try:
        manifest = versions.read_manifest(root)
        core_sha = str(manifest.get("core") or "").strip()
        if core_sha:
            return core_sha[:8]
    except Exception as exc:  # noqa: BLE001 - fall back to local git metadata
        _LOG.debug("page_copy version manifest fallback: %s", type(exc).__name__)
    dot_git = root / ".git"
    try:
        if dot_git.is_file():
            raw = dot_git.read_text(encoding="utf-8").strip()
            git_dir = Path(raw.split(":", 1)[1].strip()) if raw.startswith("gitdir:") else None
            if git_dir is not None and not git_dir.is_absolute():
                git_dir = (root / git_dir).resolve()
        elif dot_git.is_dir():
            git_dir = dot_git
        else:
            git_dir = None
        if git_dir is None:
            return ""
        head = (git_dir / "HEAD").read_text(encoding="utf-8").strip()
        if not head.startswith("ref:"):
            return head[:8]
        ref = head.split(":", 1)[1].strip()
        commondir = git_dir
        common_file = git_dir / "commondir"
        if common_file.is_file():
            commondir = (git_dir / common_file.read_text(encoding="utf-8").strip()).resolve()
        for base in (git_dir, commondir):
            ref_file = base / ref
            if ref_file.is_file():
                return ref_file.read_text(encoding="utf-8").strip()[:8]
        packed = commondir / "packed-refs"
        if packed.is_file():
            for line in packed.read_text(encoding="utf-8").splitlines():
                if line and not line.startswith(("#", "^")):
                    parts = line.split()
                    if len(parts) >= 2 and parts[1] == ref:
                        return parts[0][:8]
    except OSError as exc:
        _LOG.debug("page_copy version git fallback failed: %s", type(exc).__name__)
    return ""


def _question_must_owner(question: Mapping) -> bool:
    if not isinstance(question, Mapping):
        return True
    if question.get("isSecret"):
        return True
    if ask_kinds.is_high_risk(question) or ask_kinds.question_kind(question) in ask_kinds.MUST_OWNER:
        return True
    options = question.get("options")
    return isinstance(options, (list, tuple)) and any(
        isinstance(opt, Mapping) and "grants_approval" in opt for opt in options
    )


def _aside_offered(record: dict) -> bool:
    return (
        bool(record.get("topic_id"))
        and not record.get("native_live_question")
        and not record.get("native_paused_question")
        and butler.traits(record.get("topic_id"), record.get("chat_id")).card_target
    )


def _delegate_offered(record: dict) -> bool:
    if triage.held(record):
        return False
    questions = record.get("questions") or ()
    if not ask_kinds.delegatable(questions, record.get("extra_questions")):
        return False
    first = questions[0] if isinstance(questions[0], dict) else {}
    for option in first.get("options") or ():
        raw = option.get("label") if isinstance(option, dict) else option
        cleaned = look.strip_recommended(" ".join(str(raw or "").split())).strip("「」『』\"'()（）[]【】.。!！?？:：;； ")
        if cleaned.lower() in _DELEGATE_OPTION_WORDS:
            return False
    return True


def _question_id(each: dict) -> str:
    """Resolve question id by ``id`` -> ``question`` -> ``header`` (never numeric index)."""
    for field in ("id", "question", "header"):
        val = each.get(field)
        if isinstance(val, str) and val.strip():
            return val.strip()
        if isinstance(val, int) and not isinstance(val, bool):
            return str(val)
    return ""


def _question_context(each: dict) -> str:
    raw = each.get("context")
    if not isinstance(raw, str) or not raw.strip():
        return ""
    lines = [line.rstrip() for line in raw.replace("\r\n", "\n").replace("\r", "\n").strip().split("\n")]
    cleaned = _scrub_text(re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip())
    if len(cleaned) <= WEB_CONTEXT_CHARS:
        return cleaned
    return cleaned[: WEB_CONTEXT_CHARS - 1].rstrip() + "…"


def _extract_failure_reason(shown: dict) -> str | None:
    for key in ("failure_reason", "failure_said", "failure_detail"):
        val = shown.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _extract_started_at(shown: dict, fallback: float) -> float:
    direct = _to_epoch(shown.get("started_at"))
    if direct is not None:
        return direct
    timings = shown.get("timings")
    if isinstance(timings, dict):
        for stage in _EXEC_START_STAGES:
            stamp = _to_epoch(timings.get(stage))
            if stamp is not None:
                return stamp
    return fallback


def _extract_finished_at(shown: dict, status: str, updated_at: float) -> float | None:
    direct = _to_epoch(shown.get("finished_at"))
    if direct is not None:
        return direct
    timings = shown.get("timings")
    if isinstance(timings, dict):
        for stage in _EXEC_END_STAGES:
            stamp = _to_epoch(timings.get(stage))
            if stamp is not None:
                return stamp
    if status in ENDED:
        return updated_at if updated_at > 0 else None
    return None


def encode_turn_row(job_key: str, record: dict) -> tuple[dict, int]:
    """Build a single-write-domain ``turns`` row and its source ``revision``."""
    shown = jobs.as_shown(record)
    src = _as_int(record.get("revision"))
    status = str(shown.get("status") or "done")
    execution_status = str(shown.get("execution_status") or "")
    created_at = _to_epoch(shown.get("created_at")) or 0.0
    updated_at = _to_epoch(shown.get("updated_at"))
    if updated_at is None:
        updated_at = created_at
    started_at = _extract_started_at(shown, created_at)
    finished_at = _extract_finished_at(shown, status, updated_at)
    final_text = ""
    if status in ENDED or status == "waiting_user":
        raw_final = shown.get("final_text")
        if isinstance(raw_final, str):
            final_text = raw_final
    raw_msg = shown.get("status_message")
    status_message = str(raw_msg) if isinstance(raw_msg, str) and raw_msg else None
    payload = {
        "src": src,
        "user_text": str(shown.get("user_text") or ""),
        "status_message": status_message,
        "failure_reason": _extract_failure_reason(shown),
        "never_started": bool(shown.get("never_started")),
        "started_at": started_at,
        "finished_at": finished_at,
    }
    row = {
        "job_key": job_key,
        "job_id": _as_int(shown.get("job_id")),
        "topic_id": str(shown.get("topic_id") or ""),
        "legacy_chat_id": str(shown.get("chat_id") or ""),
        "status": status,
        "execution_status": execution_status,
        "model": str(shown.get("model") or ""),
        "retry_of": _as_int(shown.get("retry_of")),
        "merged_into_job_id": _as_int(shown.get("merged_into_job_id")),
        "track": _as_int(shown.get("track")),
        "tool_step_count": _as_int(shown.get("tool_step_count")),
        "final_text": final_text,
        "payload_json": _compact_json(payload),
        "created_at": created_at,
        "updated_at": updated_at,
    }
    return row, src


def encode_checkpoint_row(job_key: str, topic_id: str, cp: dict, now: float | None = None) -> tuple[dict, tuple]:
    """Build a ``checkpoints`` row (``phase``, ``next_step``, ``plan`` only) and its dedup signature."""
    ts_now = time.time() if now is None else now
    phase = " ".join(str(cp.get("phase") or "").split())
    next_step = " ".join(str(cp.get("next_step") or "").split())
    requires_user = 1 if cp.get("requires_user") is True else 0
    plan = [{"title": step["title"], "status": step["state"]} for step in checkpoint_mod.checkpoint_steps(cp)]
    payload_json = _compact_json({"plan": plan})
    updated_at = _to_epoch(cp.get("updated_at"))
    if updated_at is None:
        updated_at = ts_now
    row = {
        "job_key": job_key,
        "topic_id": topic_id,
        "phase": phase,
        "next_step": next_step,
        "requires_user": requires_user,
        "payload_json": payload_json,
        "updated_at": updated_at,
    }
    sig = (topic_id, phase, next_step, requires_user, payload_json)
    return row, sig


def _resolve_source_topic_numbers(state_dir: Path, record: dict) -> list[int]:
    numbers: list[int] = []
    seen: set[int] = set()
    raw_items = record.get("source_topics")
    if not isinstance(raw_items, list):
        return numbers
    for raw in raw_items:
        num = 0
        if isinstance(raw, int) and not isinstance(raw, bool):
            num = raw
        elif isinstance(raw, dict):
            num = _as_int(raw.get("number"))
            if num <= 0 and isinstance(raw.get("topic_key"), str) and raw["topic_key"]:
                num = core_topics.topic_number(state_dir, raw["topic_key"])
        elif isinstance(raw, str):
            text = raw.strip()
            matched = _RAW_TOPIC_NUM_RE.fullmatch(text)
            if matched:
                num = int(matched.group(1))
            elif text.isdigit():
                num = int(text)
            elif text and "/" not in text and "\\" not in text and not text.startswith("."):
                num = core_topics.topic_number(state_dir, text)
        if num > 0 and num not in seen:
            seen.add(num)
            numbers.append(num)
            if len(numbers) >= MAX_SOURCE_TOPICS:
                break
    return numbers


def _extract_answer_text(record: dict) -> tuple[str | None, bool]:
    """Return ``(scrubbed_answer_text_or_None, all_skipped)`` from ``record['answers']``."""
    answers = record.get("answers")
    if not isinstance(answers, dict) or not answers:
        return None, True
    groups: list[str] = []
    has_non_skip = False
    for value in answers.values():
        items = value.get("answers") if isinstance(value, dict) else [value]
        if not isinstance(items, list):
            items = [items] if items is not None else []
        parts = [str(item).strip() for item in items if str(item or "").strip()]
        if parts:
            groups.append("、".join(parts))
            if any(part != _SKIPPED_TEXT for part in parts):
                has_non_skip = True
    joined = _scrub_text("；".join(groups)).strip() if groups else ""
    return (joined or None), (not has_non_skip)


def _extract_closed_info(record: dict, page_status: str, all_skipped: bool) -> tuple[float | None, str | None]:
    if page_status not in ("answered", "cancelled"):
        return None, None
    raw_status = str(record.get("status") or "pending")
    if raw_status == "set_aside":
        return None, "set_aside"
    if page_status == "answered":
        t_info = triage.of(record)
        if t_info.get("state") == triage.ANSWERED:
            how = "lead"
        elif night_auto_advance.auto_answered(record):
            how = "night_auto"
        elif record.get("response_kind") == "feedback":
            how = "feedback"
        elif all_skipped:
            how = "skipped"
        else:
            how = "owner"
        at = _to_epoch(record.get("answered_at"))
        if at is None and how == "lead":
            at = _to_epoch(t_info.get("at"))
        return at, how
    if raw_status == "superseded":
        return None, "superseded"
    raw_reason = ""
    if isinstance(record.get("cancel_reason"), str) and record["cancel_reason"]:
        raw_reason = record["cancel_reason"]
    elif isinstance(record.get("cancelled_reason"), str) and record["cancelled_reason"]:
        raw_reason = record["cancelled_reason"]
    if raw_reason == "web_stop_group":
        raw_reason = "web_stop"
    return None, (raw_reason if raw_reason in _CANCEL_REASONS else "cancelled")


def _extract_project_id(record: dict) -> str | None:
    for key in ("project_id", "project_key"):
        val = record.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    t_proj = triage.of(record).get("project")
    if isinstance(t_proj, str) and t_proj.strip():
        return t_proj.strip()
    return None


def _encode_question_items(record: dict) -> list[dict]:
    shown: list[dict] = []
    for each in record.get("questions") or ():
        if not isinstance(each, dict):
            continue
        options: list[dict] = []
        for opt in each.get("options") or ():
            if not isinstance(opt, dict):
                continue
            item = {
                "label": str(opt.get("label") or ""),
                "description": _scrub_text(str(opt.get("description") or "")),
                "recommended": bool(look.is_recommended(opt)),
            }
            if isinstance(opt.get("cost_if_not"), str) and opt["cost_if_not"].strip():
                item["cost_if_not"] = _scrub_text(opt["cost_if_not"].strip())
            options.append(item)
        q_item: dict = {
            "id": _question_id(each),
            "header": str(each.get("header") or ""),
            "question": _scrub_text(str(each.get("question") or "")),
            "context": _question_context(each),
            "multiple": bool(each.get("multiple")),
            "must_owner": _question_must_owner(each),
            "kind": ask_kinds.question_kind(each),
            "options": options,
        }
        pack = decision_pack.extract(each, scrub=_scrub_text)
        if pack:
            q_item["decision_pack"] = pack
        shown.append(q_item)
    return shown


def _question_title(shown_questions: list[dict], summary: str) -> str:
    if shown_questions:
        first = shown_questions[0]
        for key in ("question", "header"):
            val = str(first.get(key) or "").strip()
            if val:
                return val
    if summary:
        return summary
    return "问题卡"


def encode_question_row(
    state_dir: Path,
    token: str,
    record: dict,
    *,
    exists_in_db: bool,
    continuation_status: str = "",
    now: float | None = None,
) -> tuple[dict | None, int]:
    """Build a stripped, scrubbed ``questions`` row and its source ``revision``, or ``(None, 0)`` if skipped.

    Precedence: check ``triage.held`` BEFORE ``display_pending`` so a card pulled back by ``custody._rehold``
    (which sets both ``display_pending=True`` and ``triage.state='held'``) updates in place to ``page_status='held'``
    when already present in the page DB (never deleting rows), while unseen held or unshown pending cards stay out.
    """
    raw_status = str(record.get("status") or "pending")
    if raw_status == "pending" and triage.held(record):
        if not exists_in_db:
            return None, 0
        page_status = "held"
    elif raw_status == "pending":
        if record.get("display_pending") or not board_read.asks(record):
            return None, 0
        page_status = "open"
    elif raw_status in ("submitting", "uncertain", "answered"):
        page_status = raw_status
    elif raw_status in ("cancelled", "superseded", "set_aside"):
        page_status = "cancelled"
    else:
        page_status = raw_status

    ts_now = time.time() if now is None else now
    src = _as_int(record.get("revision"))
    shown_questions = _encode_question_items(record)
    raw_summary = record.get("summary")
    summary = _scrub_text(raw_summary.strip()) if isinstance(raw_summary, str) and raw_summary.strip() else ""
    answer_text, all_skipped = _extract_answer_text(record)
    answered_at, closed_by = _extract_closed_info(record, page_status, all_skipped)

    plan = night_auto_advance.plan(record)
    auto_advance_at = plan["at"] if (page_status == "open" and plan is not None) else None
    auto_advance_mode = None
    auto_advance_level = None
    auto_advance_label = None
    if closed_by == "night_auto" or (page_status == "open" and plan is not None):
        auto_advance_mode = night_auto_advance.stamped_mode(plan)
        auto_advance_level = night_auto_advance.level_of(plan)
        auto_advance_label = night_auto_advance.label_of(plan)
    auto_advance_hint = None
    if page_status == "open":
        raw_hint = night_auto_advance.hint(record)
        if raw_hint:
            auto_advance_hint = raw_hint
    auto_advance_holdable = bool(page_status == "open" and plan is not None)

    auto_control = None
    if raw_status == "answered" and night_auto_advance.auto_answered(record):
        auto_control = night_auto_advance.controls(record, continuation_status)

    cont_id = _as_int(record.get("continuation_job_id"))
    payload = {
        "src": src,
        "page_status": page_status,
        "title": _question_title(shown_questions, summary),
        "summary": summary,
        "project_id": _extract_project_id(record),
        "origin": str(record.get("origin") or ""),
        "triage_state": triage.state(record),
        "source_topics": _resolve_source_topic_numbers(state_dir, record),
        "questions": shown_questions,
        "answer_text": answer_text,
        "answered_at": answered_at,
        "closed_by": closed_by,
        "continuation_job_id": cont_id if cont_id > 0 else None,
        "delegatable": bool(page_status == "open" and _delegate_offered(record)),
        "aside_offered": bool(page_status == "open" and _aside_offered(record)),
        "restorable": closed_by == "set_aside",
        "auto_advance_at": auto_advance_at,
        "auto_advance_mode": auto_advance_mode,
        "auto_advance_level": auto_advance_level,
        "auto_advance_label": auto_advance_label,
        "auto_advance_hint": auto_advance_hint,
        "auto_advance_holdable": auto_advance_holdable,
        "auto_control": auto_control,
    }
    created_at = _to_epoch(record.get("created_at"))
    if created_at is None:
        created_at = ts_now
    row = {
        "token": token,
        "topic_id": str(record.get("topic_id") or ""),
        "legacy_chat_id": str(record.get("chat_id") or ""),
        "job_id": _as_int(record.get("job_id")),
        "job_key": str(record.get("job_key") or ""),
        "status": raw_status,
        "kind": str(record.get("kind") or "decision"),
        "blocking": 0 if record.get("blocking") is False else 1,
        "origin": str(record.get("origin") or ""),
        "delivery_state": str(record.get("delivery_state") or ""),
        "continuation_job_id": cont_id,
        "live_question_proof_raw_json": None,
        "questions_json": "[]",
        "answers_json": "{}",
        "triage_json": "{}",
        "auto_advance_json": "{}",
        "payload_json": _compact_json(payload),
        "created_at": created_at,
        "updated_at": ts_now,
    }
    return row, src


def _row_src(row: dict) -> int:
    raw = row.get("payload_json")
    if not isinstance(raw, str) or not raw:
        return 0
    if raw.startswith('{"src":'):
        end = raw.find(",", 7)
        if end < 0:
            end = raw.find("}", 7)
        if end > 7:
            token = raw[7:end]
            if token.isdigit():
                return int(token)
    try:
        parsed = json.loads(raw)
    except ValueError:
        return 0
    return _as_int(parsed.get("src")) if isinstance(parsed, dict) else 0


def _step_kind_and_status(step: dict, trace_stopped: bool) -> tuple[str, str, bool]:
    raw_status = str(step.get("status") or "running")
    if raw_status == "note":
        return "note", "done", False
    if raw_status == "running":
        return "tool", "running", trace_stopped
    if raw_status == "failed":
        return "tool", "failed", False
    if raw_status == "unconfirmed":
        return "tool", ("failed" if trace_stopped else "done"), trace_stopped
    return "tool", "done", False


def _ordered_step_keys(node: dict) -> list[str]:
    steps = node.get("steps")
    if not isinstance(steps, dict):
        return []
    order = node.get("step_order")
    keys: list[str] = []
    seen: set[str] = set()
    if isinstance(order, list):
        for sid in order:
            if isinstance(sid, str) and sid in steps and sid not in seen:
                seen.add(sid)
                keys.append(sid)
    for sid in steps:
        if isinstance(sid, str) and sid not in seen:
            seen.add(sid)
            keys.append(sid)
    return keys


class _FullReconcileState:
    """Cooperative chunk state machine so low-speed full reconcile never starves real-time pushes or heartbeats."""

    def __init__(
        self,
        turns_items: list[tuple[str, dict | None]],
        questions_items: list[tuple[str, dict | None]],
        topics_items: list[str],
        done_event: threading.Event | None = None,
    ):
        self.turns_items = turns_items
        self.questions_items = questions_items
        self.topics_items = topics_items
        self.phase = "turns_push"
        self.index = 0
        self.db_cursor = ""
        self.done_event = done_event
        self.stats: dict[str, int | float] = {
            "turns_checked": 0,
            "turns_pushed": 0,
            "questions_checked": 0,
            "questions_pushed": 0,
            "topics_checked": 0,
            "topics_pushed": 0,
            "chunks": 0,
            "max_chunk_ms": 0.0,
        }


class PageCopier:
    """Background worker maintaining the host-local page DB replica for one state directory."""

    def __init__(
        self,
        state_dir: Path | str,
        *,
        role: str = "bridge",
        log=None,
        version: str | None = None,
        lock_root: str | None = None,
    ):
        self.state_dir = Path(state_dir)
        self.role = role
        self._log = log
        if version is not None:
            self._version = str(version)
        elif role == "bridge":
            self._version = _detect_bridge_version()
        else:
            self._version = ""
        self._lock_root = file_lock.lock_root() if lock_root is None else lock_root
        self.socket_path = place.page_socket_path(self.state_dir, self._lock_root)
        self._watch_folders = _watch_folder_set(self.state_dir)
        self._state_roots = frozenset({
            os.path.abspath(os.fspath(self.state_dir)),
            os.fspath(self.state_dir.expanduser().resolve()),
        })

        self._client = client.Client(self.socket_path, f"page-copy-{role}")
        self._owner_chat: str = ""
        self._refresh_owner_chat()

        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._drained = threading.Condition(self._lock)

        self._pending_turns: dict[str, tuple[dict | None, bytes | None]] = {}
        self._pending_questions: dict[str, tuple[dict | None, bytes | None]] = {}
        self._pending_checkpoints: dict[str, tuple[str, str, dict]] = {}
        self._pending_traces: dict[str, tuple[dict, bool]] = {}
        self._pending_topics: dict[str, dict] = {}
        self._pending_tails: dict[str, dict | None] = {}
        self._dropped = 0
        self._enqueue_seq = 0
        self._done_seq = 0
        self._flush_requested = False

        # Background-thread-only caches (never touched by writer threads).
        self._job_chats: dict[str, str] = {}
        self._cp_seen: dict[str, tuple] = {}
        self._step_seq_map: dict[str, dict[tuple[str, str], int]] = {}
        self._step_sent: dict[str, dict[int, tuple[str, str, int, str]]] = {}
        self._step_last_push: dict[str, float] = {}
        self._topic_seen: dict[str, tuple] = {}
        self._known_topics: dict[str, dict] = {}
        self._links_cache_stamp: tuple[int, int, int] | None = None
        self._links_cache_data: dict = {}
        self._page_url_cache: str = ""
        self._page_url_checked_at: float = 0.0
        self._missing_disk: set[tuple[str, str]] = set()

        # Health, heartbeat & reconcile state.
        self._seen_generation: str | None = None
        self._full_completed_gen: str | None = None
        self._copy_ok_at: float | None = None
        self._reconcile_ok_at: float | None = None
        self._reconcile_ms: float | None = None
        self._reconcile_degraded = False
        self._reconcile_slow_streak = 0
        self._reconcile_backoff_level = 0
        self._last_q_touch_seq = 0
        self._next_heartbeat_at = 0.0
        self._next_reconcile_at = time.monotonic() + RECONCILE_SECONDS
        self._full_state: _FullReconcileState | None = None
        self._full_state_waiters: list[threading.Event] = []
        self._full_retry_level = 0
        self._full_next_at = 0.0
        self._full_requested = False
        self._full_rerun_requested = False
        self._full_done_events: list[threading.Event] = []
        self._last_full_stats: dict[str, int | float] = {}
        self._last_log_at: dict[str, float] = {}

        # Configurable timings (tests may adjust attributes directly without adding __init__ hooks).
        self.heartbeat_interval = HEARTBEAT_SECONDS
        self.reconcile_interval = RECONCILE_SECONDS
        self.full_chunk_size = FULL_CHUNK_SIZE
        self.full_chunk_pause = FULL_CHUNK_PAUSE
        self.step_min_interval = STEP_MIN_INTERVAL

        self._thread: threading.Thread | None = None

    def _emit_log(self, tag: str, message: str) -> None:
        now = time.monotonic()
        if now - self._last_log_at.get(tag, 0.0) < LOG_COOLDOWN_SECONDS:
            return
        self._last_log_at[tag] = now
        if self._log is not None:
            try:
                self._log(message)
            except Exception:  # noqa: BLE001 - logging never breaks the copier
                pass
        else:
            _LOG.warning("%s", message)

    def _refresh_owner_chat(self) -> str:
        try:
            chat = memory_words.owner_chat(self.state_dir)
        except Exception:  # noqa: BLE001 - unreadable identity file leaves owner unknown
            chat = ""
        if chat:
            self._owner_chat = chat
        return self._owner_chat

    def remember_job_chat(self, job_key: str, chat_id: str) -> None:
        """Seed in-memory ``job_key -> chat_id`` mapping (used by task runner startup)."""
        if job_key and chat_id:
            with self._lock:
                self._job_chats[job_key] = chat_id

    def start(self) -> PageCopier:
        core_state.add_write_hook(self.on_state_write)
        trace_store.add_save_hook(self.on_trace_save)
        if self.role == "bridge":
            core_store.listen(self.on_store_listen)
        self._thread = threading.Thread(target=self._run, name="page-copy", daemon=True)
        self._thread.start()
        return self

    def stop(self, timeout: float = RUNNER_FLUSH_SECONDS) -> None:
        deadline = time.monotonic() + max(0.0, timeout)
        core_state.remove_write_hook(self.on_state_write)
        trace_store.remove_save_hook(self.on_trace_save)
        if self.role == "bridge":
            core_store.unlisten(self.on_store_listen)
        if timeout > 0:
            self.flush(max(0.0, deadline - time.monotonic()))
        self._stop.set()
        self._wake.set()
        with self._lock:
            waiters = list(self._full_done_events) + list(self._full_state_waiters)
            self._full_done_events.clear()
            self._full_state_waiters.clear()
            self._drained.notify_all()
        for ev in waiters:
            ev.set()
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            join_wait = max(0.05, min(0.25, deadline - time.monotonic()))
            thread.join(timeout=join_wait)
        self._client.close()

    def flush(self, timeout: float = RUNNER_FLUSH_SECONDS) -> bool:
        """Wait at most ``timeout`` seconds for currently queued items to be pushed to the page DB."""
        deadline = time.monotonic() + max(0.0, timeout)
        with self._lock:
            target = self._enqueue_seq
            if self._done_seq >= target and not self._has_pending_locked():
                return True
            self._flush_requested = True
            self._wake.set()
            while self._done_seq < target or self._has_pending_locked():
                remaining = deadline - time.monotonic()
                if remaining <= 0 or self._stop.is_set():
                    self._flush_requested = False
                    return False
                self._drained.wait(timeout=remaining)
            self._flush_requested = False
            return True

    def trigger_full_reconcile(self) -> None:
        """Schedule one low-speed chunked full reconcile pass on the background worker."""
        if self.role != "bridge":
            return
        with self._lock:
            self._full_requested = True
            if self._full_state is not None:
                self._full_rerun_requested = True
        self._wake.set()

    def run_full_reconcile_blocking(self, timeout: float = 300.0) -> dict[str, int | float]:
        """Trigger a full chunked reconcile pass and wait for completion (primarily for tests & benchmarks)."""
        done = threading.Event()
        with self._lock:
            self._full_requested = True
            if self._full_state is not None:
                self._full_rerun_requested = True
            self._full_done_events.append(done)
        self._wake.set()
        done.wait(timeout=timeout)
        return dict(self._last_full_stats)

    def _has_pending_locked(self) -> bool:
        return bool(
            self._pending_turns
            or self._pending_questions
            or self._pending_checkpoints
            or self._pending_traces
            or self._pending_topics
            or self._pending_tails
        )

    def _put_bounded_locked(self, bucket: dict, key: str, value) -> None:
        dropped_total = 0
        if key not in bucket and len(bucket) >= PENDING_MAX:
            bucket.pop(next(iter(bucket)))
            self._dropped += 1
            dropped_total = self._dropped
        bucket[key] = value
        self._enqueue_seq += 1
        if dropped_total:
            self._emit_log("queue-drop", f"page_copy pending queue full ({PENDING_MAX}), dropped oldest (total={dropped_total})")

    def _merge_record_locked(
        self,
        bucket: dict,
        name: str,
        record,
        data: bytes | None,
        *,
        retry: bool = False,
    ) -> None:
        """Coalesce queued turn/question records without letting stale revisions or empty fallbacks overwrite newer payloads."""
        existing = bucket.get(name)
        if existing is not None:
            prev_rec, prev_data = existing
            has_prev = prev_rec is not None or prev_data is not None
            has_new = record is not None or data is not None
            if not has_new and has_prev:
                return
            if has_prev and has_new:
                prev_rev = _record_revision(prev_rec)
                new_rev = _record_revision(record)
                known = prev_rev is not None and new_rev is not None
                if (known and new_rev < prev_rev) or (retry and not known):
                    return
        self._put_bounded_locked(bucket, name, (record, data))

    # -- Writer-thread hooks (strictly 0 disk I/O, 0 JSON decode, 0 heavy locks) --

    def on_state_write(self, folder: Path, name: str, data: bytes, record) -> None:
        """Post-write hook for ``core/state.py``: pure in-memory check and coalesced enqueue."""
        folder_name = folder.name
        if folder_name not in ("jobs", "questions"):
            return
        if not _record_file_ok(name):
            return
        folder_str = os.fspath(folder)
        if folder_str not in self._watch_folders:
            if os.path.normpath(folder_str) not in self._watch_folders:
                return
        owner = self._owner_chat
        if owner and isinstance(record, dict) and "chat_id" in record and record["chat_id"] != owner:
            return
        with self._lock:
            target = self._pending_turns if folder_name == "jobs" else self._pending_questions
            self._merge_record_locked(target, name, record, data)
        if not self._wake.is_set():
            self._wake.set()

    def on_store_listen(self, folder_name: str, name: str) -> None:
        """Fallback hook for ``core/store.py listen``: catches live-channel question updates without question-card lock."""
        if folder_name != "questions" or not _record_file_ok(name):
            return
        with self._lock:
            self._merge_record_locked(self._pending_questions, name, None, None)
        if not self._wake.is_set():
            self._wake.set()

    def on_trace_save(self, state_dir: Path, job_key: str, snapshot: dict) -> None:
        """Post-save hook for ``core/trace_store.py``: enqueue trace step snapshot for 1 Hz throttled push."""
        if not job_key or not isinstance(snapshot, dict):
            return
        root_str = os.fspath(state_dir)
        if root_str not in self._state_roots:
            if os.path.normpath(root_str) not in self._state_roots:
                return
        urgent = snapshot.get("ended_at") is not None or bool(snapshot.get("stopped"))
        with self._lock:
            prev = self._pending_traces.get(job_key)
            self._put_bounded_locked(self._pending_traces, job_key, (snapshot, urgent or bool(prev and prev[1])))
        if not self._wake.is_set():
            self._wake.set()

    def note_record(self, folder_name: str, name: str, *, record=None, data: bytes | None = None) -> None:
        """Explicitly enqueue a job or question record (used by ``finish_detached`` and live-channel terminal hooks)."""
        if folder_name not in ("jobs", "questions") or not _record_file_ok(name):
            return
        owner = self._owner_chat
        if owner and isinstance(record, dict) and "chat_id" in record and record["chat_id"] != owner:
            return
        with self._lock:
            target = self._pending_turns if folder_name == "jobs" else self._pending_questions
            self._merge_record_locked(target, name, record, data)
        if not self._wake.is_set():
            self._wake.set()

    def note_turn_tail(self, job_key: str, record=None) -> None:
        """Enqueue background catch-up of a finished turn's trace steps and checkpoint (0 disk I/O on caller thread)."""
        if not job_key:
            return
        owner = self._owner_chat
        if owner and isinstance(record, dict) and "chat_id" in record and record["chat_id"] != owner:
            return
        with self._lock:
            existing = self._pending_tails.get(job_key)
            if existing is not None and record is None:
                return
            self._put_bounded_locked(self._pending_tails, job_key, record)
        if not self._wake.is_set():
            self._wake.set()

    def note_checkpoint(self, job_key: str, *, topic_id: str = "", chat_id: str = "", checkpoint: dict) -> None:
        """Enqueue checkpoint summary (``phase``, ``next_step``, ``plan``) after verifying ``chat_id == owner_chat``."""
        if not job_key or not isinstance(checkpoint, dict):
            return
        owner = self._owner_chat
        if owner and chat_id and chat_id != owner:
            return
        with self._lock:
            self._put_bounded_locked(self._pending_checkpoints, job_key, (topic_id, chat_id, copy.deepcopy(checkpoint)))
        if not self._wake.is_set():
            self._wake.set()

    def note_topic(
        self,
        topic_id: str,
        *,
        topic_number: int = 0,
        title: str = "",
        retired: str = "",
        project_id: str = "",
        kind: str = "topic",
        custody: str = "",
        updated_at=None,
    ) -> None:
        """Async enqueue of topic metadata changes from ``web_sync.py`` (0 disk I/O, 0 sync UDS)."""
        if not topic_id:
            return
        meta = {
            "topic_number": _as_int(topic_number),
            "title": str(title or ""),
            "retired": str(retired or ""),
            "project_id": str(project_id or ""),
            "kind": str(kind or "topic"),
            "custody": str(custody or ""),
            "updated_at": updated_at,
        }
        with self._lock:
            self._put_bounded_locked(self._pending_topics, topic_id, meta)
        if not self._wake.is_set():
            self._wake.set()

    # -- Background worker loop --

    def _run(self) -> None:
        try:
            while not self._stop.is_set():
                try:
                    self._wake.clear()
                    now_mono = time.monotonic()
                    next_wake = now_mono + self.heartbeat_interval

                    had_work = False
                    work_failed = False

                    # 1. Drain real-time queues first so live updates never wait behind reconcile chunks.
                    drained, failed, trace_next = self._drain_pending(now_mono)
                    if drained:
                        had_work = True
                    if failed:
                        work_failed = True
                        retry_pause = 0.12 if self.role == "runner" else 0.5
                        retry_at = time.monotonic() + retry_pause
                        if retry_at < next_wake:
                            next_wake = retry_at
                    if trace_next is not None and trace_next < next_wake:
                        next_wake = trace_next

                    # 2. Bridge heartbeat (every 10s) and generation-change detection.
                    if self.role == "bridge" and not self._stop.is_set():
                        if now_mono >= self._next_heartbeat_at:
                            if not self._write_heartbeat(had_failure=work_failed):
                                work_failed = True
                            self._next_heartbeat_at = time.monotonic() + self.heartbeat_interval
                        if self._next_heartbeat_at < next_wake:
                            next_wake = self._next_heartbeat_at

                        # 3. Start requested full reconcile pass if none is active (keep _full_requested until pass succeeds).
                        start_full = False
                        done_events: list[threading.Event] = []
                        with self._lock:
                            if self._full_requested and self._full_state is None:
                                start_full = True
                                done_events = list(self._full_done_events)
                                self._full_done_events.clear()
                        if start_full:
                            self._begin_full_reconcile(done_events)

                        # 4. Advance ONE chunk of full reconcile OR run periodic incremental reconcile.
                        now_mono = time.monotonic()
                        if self._full_state is not None:
                            if now_mono >= self._full_next_at:
                                self._step_full_reconcile()
                            if self._full_state is not None and self._full_next_at < next_wake:
                                next_wake = self._full_next_at
                        elif now_mono >= self._next_reconcile_at:
                            self.run_incremental_reconcile_once()
                            if self._next_reconcile_at < next_wake:
                                next_wake = self._next_reconcile_at
                        elif self._next_reconcile_at < next_wake:
                            next_wake = self._next_reconcile_at

                    if had_work and not work_failed:
                        self._copy_ok_at = time.time()

                    with self._lock:
                        if not self._has_pending_locked():
                            self._drained.notify_all()
                        elif not work_failed and (
                            self._flush_requested
                            or self._pending_turns
                            or self._pending_questions
                            or self._pending_checkpoints
                            or self._pending_topics
                            or self._pending_tails
                        ):
                            continue

                    wait_s = max(0.0, next_wake - time.monotonic())
                    if wait_s > 0:
                        self._wake.wait(timeout=wait_s)
                except Exception as exc:  # noqa: BLE001 - worker thread must never die on an unexpected record or fault
                    self._emit_log("loop-err", f"page_copy worker loop recovered from {type(exc).__name__}: {exc}")
                    self._wake.wait(timeout=0.5)
        finally:
            self._client.close()

    def _call(self, op: str, args: dict, timeout: float | None = None) -> dict:
        if timeout is None:
            timeout = 0.8 if self.role == "runner" else RPC_TIMEOUT
        result = self._client.call(op, args, timeout=timeout)
        self._check_generation()
        if self._full_state is not None and self._full_retry_level > 0:
            self._full_retry_level = 0
            self._full_next_at = 0.0
        return result

    def _check_generation(self) -> None:
        gen = self._client.generation
        if not gen:
            return
        if self._seen_generation is None:
            self._seen_generation = gen
            return
        if gen != self._seen_generation:
            prev = self._seen_generation
            self._seen_generation = gen
            self._full_completed_gen = None
            self._cp_seen.clear()
            self._step_seq_map.clear()
            self._step_sent.clear()
            self._topic_seen.clear()
            self._missing_disk.clear()
            self._last_q_touch_seq = 0
            if self.role == "bridge":
                self._emit_log("gen", f"page_copy detected page DB rebuild ({prev[:8]} -> {gen[:8]}): scheduling full reconcile")
                with self._lock:
                    if self._full_state is not None:
                        self._full_done_events.extend(self._full_state_waiters)
                        self._full_state_waiters.clear()
                        self._full_state = None
                    self._full_retry_level = 0
                    self._full_requested = True

    def _drain_pending(self, now_mono: float) -> tuple[bool, bool, float | None]:
        with self._lock:
            turns = dict(self._pending_turns)
            self._pending_turns.clear()
            questions = dict(self._pending_questions)
            self._pending_questions.clear()
            checkpoints = dict(self._pending_checkpoints)
            self._pending_checkpoints.clear()
            topics = dict(self._pending_topics)
            self._pending_topics.clear()
            tails = dict(self._pending_tails)
            self._pending_tails.clear()
            flushing = self._flush_requested
            ready_traces: dict[str, dict] = {}
            trace_next: float | None = None
            for key, (snap, urgent) in list(self._pending_traces.items()):
                last = self._step_last_push.get(key, 0.0)
                due = last + self.step_min_interval
                if flushing or urgent or now_mono >= due:
                    ready_traces[key] = snap
                    del self._pending_traces[key]
                else:
                    if trace_next is None or due < trace_next:
                        trace_next = due
            batch_seq = self._enqueue_seq

        if not (turns or questions or checkpoints or topics or ready_traces or tails):
            with self._lock:
                if batch_seq > self._done_seq and not self._has_pending_locked():
                    self._done_seq = batch_seq
            return False, False, trace_next

        owner = self._owner_chat or self._refresh_owner_chat()
        failed = False
        retry_turns: dict[str, tuple[dict | None, bytes | None]] = {}
        retry_questions: dict[str, tuple[dict | None, bytes | None]] = {}
        retry_checkpoints: dict[str, tuple[str, str, dict]] = {}
        retry_traces: dict[str, tuple[dict, bool]] = {}
        retry_topics: dict[str, dict] = {}
        retry_tails: dict[str, dict | None] = {}

        def _try_push(tag: str, item_id: str, fn) -> bool:
            try:
                return bool(fn())
            except Exception as exc:  # noqa: BLE001 - isolate bad/oversized/unencodable item from healthy items
                if _is_transient_rpc_error(exc):
                    self._emit_log(f"{tag}-tmp", f"page_copy {tag} transient failure ({item_id[:16]}): {type(exc).__name__}")
                    return False
                self._emit_log(f"{tag}-drop", f"page_copy dropped bad {tag} item ({item_id[:16]}): {type(exc).__name__}: {exc}")
                return True

        if owner:
            for name, (rec, raw) in turns.items():
                if not _try_push("turn", name, lambda n=name, r=rec, b=raw: self._push_turn_item(n, r, b, owner)):
                    failed = True
                    retry_turns[name] = (rec, raw)
            for name, (rec, raw) in questions.items():
                if not _try_push("question", name, lambda n=name, r=rec, b=raw: self._push_question_item(n, r, b, owner)):
                    failed = True
                    retry_questions[name] = (rec, raw)
            for job_key, (topic_id, chat_id, cp) in checkpoints.items():
                if not _try_push("checkpoint", job_key,
                                 lambda k=job_key, t=topic_id, ch=chat_id, c=cp: self._push_checkpoint_item(k, t, ch, c, owner)):
                    failed = True
                    retry_checkpoints[job_key] = (topic_id, chat_id, cp)
            for job_key, snap in ready_traces.items():
                if not _try_push("trace", job_key, lambda k=job_key, s=snap: self._push_trace_item(k, s, owner)):
                    failed = True
                    retry_traces[job_key] = (snap, True)
            for topic_id, meta in topics.items():
                if not _try_push("topic", topic_id, lambda t=topic_id, m=meta: self._push_topic_item(t, m, owner)):
                    failed = True
                    retry_topics[topic_id] = meta
            for job_key, rec in tails.items():
                if not _try_push("tail", job_key, lambda k=job_key, r=rec: self._push_tail_item(k, r, owner)):
                    failed = True
                    retry_tails[job_key] = rec

        with self._lock:
            for k, (rec, raw) in retry_turns.items():
                self._merge_record_locked(self._pending_turns, k, rec, raw, retry=True)
            for k, (rec, raw) in retry_questions.items():
                self._merge_record_locked(self._pending_questions, k, rec, raw, retry=True)
            for k, v in retry_checkpoints.items():
                if k not in self._pending_checkpoints:
                    self._put_bounded_locked(self._pending_checkpoints, k, v)
            for k, v in retry_traces.items():
                if k not in self._pending_traces:
                    self._put_bounded_locked(self._pending_traces, k, v)
            for k, v in retry_topics.items():
                if k not in self._pending_topics:
                    self._put_bounded_locked(self._pending_topics, k, v)
            for k, v in retry_tails.items():
                if k not in self._pending_tails:
                    self._put_bounded_locked(self._pending_tails, k, v)
            if not failed and batch_seq > self._done_seq:
                self._done_seq = batch_seq
            self._drained.notify_all()
        return True, failed, trace_next

    def _decode_record(self, folder_name: str, name: str, record, raw: bytes | None) -> dict | None:
        if isinstance(record, dict) and "chat_id" in record:
            return record
        if raw:
            try:
                parsed = json.loads(raw)
            except (UnicodeDecodeError, ValueError):
                parsed = None
            if isinstance(parsed, dict):
                return parsed
        store = core_store.directory_store(self.state_dir / folder_name)
        cached = store.cached_record(name)
        if isinstance(cached, dict):
            return cached
        parsed = core_state.read_object(self.state_dir / folder_name / name)
        return parsed if parsed else None

    def _push_turn_item(self, name: str, record, raw: bytes | None, owner: str, *, force_reset: bool = False) -> bool:
        self._missing_disk.discard(("jobs", name))
        doc = self._decode_record("jobs", name, record, raw)
        if not isinstance(doc, dict):
            return True
        chat_id = str(doc.get("chat_id") or "")
        job_key = name[:-5]
        if chat_id:
            self._job_chats[job_key] = chat_id
        if chat_id != owner:
            return True
        row, src = encode_turn_row(job_key, doc)
        return self._upsert_monotonic("turns", {"job_key": job_key}, row, src, force_reset=force_reset)

    def _continuation_status(self, record: dict) -> str:
        cont_id = _as_int(record.get("continuation_job_id"))
        if cont_id <= 0:
            return ""
        j_store = core_store.directory_store(self.state_dir / "jobs")
        with j_store.lock:
            names = j_store.index.get(("job_id", cont_id), ())
            for nm in names:
                fields = j_store.fields.get(nm)
                if fields and isinstance(fields.get("status"), str):
                    return fields["status"]
        return ""

    def _push_question_item(self, name: str, record, raw: bytes | None, owner: str, *, force_reset: bool = False) -> bool:
        self._missing_disk.discard(("questions", name))
        doc = self._decode_record("questions", name, record, raw)
        if not isinstance(doc, dict):
            return True
        if str(doc.get("chat_id") or "") != owner:
            return True
        token = str(doc.get("token") or name[:-5])
        cont_status = self._continuation_status(doc)
        for _ in range(CAS_MAX_RETRIES):
            try:
                got = self._call("table.get", {"table": "questions", "key": {"token": token}})
            except (client.Unreachable, client.Refused) as exc:
                self._emit_log("q-get", f"page_copy question get failed token={token[:12]}: {type(exc).__name__}")
                return not _is_transient_rpc_error(exc)
            existing = got.get("row") if got.get("found") else None
            row, src = encode_question_row(
                self.state_dir,
                token,
                doc,
                exists_in_db=existing is not None,
                continuation_status=cont_status,
            )
            if row is None:
                return True
            if existing is not None:
                existing_src = _row_src(existing)
                if existing_src >= src and not force_reset:
                    return True
                expect_rev = _as_int(existing.get("revision"))
            else:
                expect_rev = 0
            try:
                self._call("table.upsert", {"table": "questions", "row": row, "expect_rev": expect_rev})
                return True
            except client.Refused as exc:
                if exc.code == "conflict":
                    continue
                self._emit_log("q-put", f"page_copy question upsert refused token={token[:12]}: {exc.code}")
                return not _is_transient_rpc_error(exc)
            except client.Unreachable as exc:
                self._emit_log("q-put", f"page_copy question upsert unreachable token={token[:12]}: {type(exc).__name__}")
                return False
        return False

    def _upsert_monotonic(
        self,
        table: str,
        key: dict,
        row: dict,
        src: int,
        *,
        force_reset: bool = False,
        append_change: bool = True,
    ) -> bool:
        for _ in range(CAS_MAX_RETRIES):
            try:
                got = self._call("table.get", {"table": table, "key": key})
            except (client.Unreachable, client.Refused) as exc:
                self._emit_log(f"{table}-get", f"page_copy {table} get failed: {type(exc).__name__}")
                return not _is_transient_rpc_error(exc)
            if got.get("found") and isinstance(got.get("row"), dict):
                existing = got["row"]
                existing_src = _row_src(existing)
                if existing_src >= src and not force_reset:
                    return True
                expect_rev = _as_int(existing.get("revision"))
            else:
                expect_rev = 0
            try:
                self._call(
                    "table.upsert",
                    {"table": table, "row": row, "expect_rev": expect_rev, "append_change": append_change},
                )
                return True
            except client.Refused as exc:
                if exc.code == "conflict":
                    continue
                self._emit_log(f"{table}-put", f"page_copy {table} upsert refused: {exc.code}")
                return not _is_transient_rpc_error(exc)
            except client.Unreachable as exc:
                self._emit_log(f"{table}-put", f"page_copy {table} upsert unreachable: {type(exc).__name__}")
                return False
        return False

    def _is_owner_job(self, job_key: str, owner: str) -> bool:
        cached = self._job_chats.get(job_key)
        if cached:
            return cached == owner
        j_store = core_store.directory_store(self.state_dir / "jobs")
        rec = j_store.cached_record(f"{job_key}.json")
        if isinstance(rec, dict) and rec.get("chat_id"):
            chat_id = str(rec["chat_id"])
            self._job_chats[job_key] = chat_id
            return chat_id == owner
        parsed = core_state.read_object(self.state_dir / "jobs" / f"{job_key}.json")
        if parsed and parsed.get("chat_id"):
            chat_id = str(parsed["chat_id"])
            self._job_chats[job_key] = chat_id
            return chat_id == owner
        return False

    def _push_checkpoint_item(self, job_key: str, topic_id: str, chat_id: str, cp: dict, owner: str) -> bool:
        if chat_id:
            if chat_id != owner:
                return True
        elif not self._is_owner_job(job_key, owner):
            return True
        row, sig = encode_checkpoint_row(job_key, topic_id, cp)
        if self._cp_seen.get(job_key) == sig:
            return True
        try:
            self._call("table.upsert", {"table": "checkpoints", "row": row})
        except (client.Unreachable, client.Refused) as exc:
            self._emit_log("cp-put", f"page_copy checkpoint upsert failed key={job_key[:16]}: {type(exc).__name__}")
            return not _is_transient_rpc_error(exc)
        self._cp_seen[job_key] = sig
        return True

    def _seed_steps(self, job_key: str) -> None:
        """Load existing ``step_seq`` assignments for ``job_key`` from page DB so runner and Bridge share one numbering."""
        seq_map: dict[tuple[str, str], int] = {}
        sent: dict[int, tuple[str, str, int, str]] = {}
        after = 0
        while True:
            got = self._call(
                "table.list",
                {
                    "table": "turn_steps",
                    "where": {"job_key": job_key, "step_seq": {"gt": after}},
                    "columns": "full",
                    "order_by": ["step_seq"],
                },
            )
            rows = got.get("rows") or ()
            for row in rows:
                try:
                    slot = json.loads(row["payload_json"]).get("slot")
                except (ValueError, TypeError, KeyError):
                    slot = None
                if isinstance(slot, list) and len(slot) == 2 and all(isinstance(part, str) for part in slot):
                    seq = _as_int(row.get("step_seq"))
                    seq_map[(slot[0], slot[1])] = seq
                    sent[seq] = (str(row["kind"]), str(row["status"]), _as_int(row.get("stopped")), str(row["payload_json"]))
            if not rows or not got.get("more"):
                break
            after = _as_int(rows[-1].get("step_seq"))
        self._step_seq_map[job_key] = seq_map
        self._step_sent[job_key] = sent

    def _collect_trace_step_rows(self, job_key: str, snapshot: dict, now: float) -> list[dict]:
        if job_key not in self._step_seq_map:
            self._seed_steps(job_key)
        seq_map = self._step_seq_map.setdefault(job_key, {})
        sent_map = self._step_sent.setdefault(job_key, {})
        trace_stopped = bool(snapshot.get("stopped"))
        ops: list[dict] = []

        def _append_node(node: dict, prefix: str, parent_seq: int | None) -> None:
            steps = node.get("steps")
            if not isinstance(steps, dict):
                return
            for sid in _ordered_step_keys(node):
                step = steps.get(sid)
                if not isinstance(step, dict):
                    continue
                slot = (prefix, sid)
                seq = seq_map.get(slot)
                if seq is None:
                    seq = max(seq_map.values(), default=0) + 1
                    seq_map[slot] = seq
                kind, status, stopped = _step_kind_and_status(step, trace_stopped)
                started_at = _to_epoch(step.get("started"))
                ended_at = _to_epoch(step.get("ended"))
                payload_json = _compact_json({
                    "title": str(step.get("title") or ""),
                    "detail": str(step.get("detail") or ""),
                    "started_at": started_at,
                    "ended_at": ended_at,
                    "stopped": stopped,
                    "parent_step_seq": parent_seq,
                    "slot": [prefix, sid],
                })
                stopped_int = 1 if stopped else 0
                sig = (kind, status, stopped_int, payload_json)
                if sent_map.get(seq) == sig:
                    continue
                ts = ended_at if ended_at is not None else (started_at if started_at is not None else now)
                ops.append({
                    "op": "upsert",
                    "args": {
                        "table": "turn_steps",
                        "row": {
                            "job_key": job_key,
                            "step_seq": seq,
                            "kind": kind,
                            "status": status,
                            "stopped": stopped_int,
                            "payload_json": payload_json,
                            "ts": ts,
                        },
                    },
                })
                sent_map[seq] = sig

        _append_node(snapshot, "", None)
        children = snapshot.get("children")
        if isinstance(children, dict):
            for cid, child in children.items():
                if isinstance(cid, str) and isinstance(child, dict):
                    parent_seq = seq_map.get(("", "agent-" + cid))
                    _append_node(child, cid, parent_seq)
        return ops

    def _push_trace_item(self, job_key: str, snapshot: dict, owner: str) -> bool:
        if not self._is_owner_job(job_key, owner):
            return True
        now = time.time()
        prev_sent = dict(self._step_sent.get(job_key, {}))
        ops = self._collect_trace_step_rows(job_key, snapshot, now)
        if not ops:
            self._step_last_push[job_key] = time.monotonic()
            return True
        try:
            for idx in range(0, len(ops), 100):
                self._call("tx.batch", {"ops": ops[idx : idx + 100]})
        except (client.Unreachable, client.Refused) as exc:
            self._step_sent[job_key] = prev_sent
            self._emit_log("step-put", f"page_copy turn_steps upsert failed key={job_key[:16]}: {type(exc).__name__}")
            return not _is_transient_rpc_error(exc)
        self._step_last_push[job_key] = time.monotonic()
        return True

    def _push_tail_item(self, job_key: str, record, owner: str) -> bool:
        """Background catch-up of a finished turn's trace steps and checkpoint file."""
        doc = self._decode_record("jobs", f"{job_key}.json", record, None)
        if not isinstance(doc, dict) or str(doc.get("chat_id") or "") != owner:
            return True
        self._job_chats[job_key] = owner
        ok = True
        snap = trace_store.load_trace(self.state_dir, {"key": job_key})
        if isinstance(snap, dict):
            if not self._push_trace_item(job_key, snap, owner):
                ok = False
        cp_candidates: list[Path] = []
        raw_cp = str(doc.get("checkpoint_path") or "").strip()
        if raw_cp:
            cp_candidates.append(Path(raw_cp))
        cp_candidates.append(jobs.checkpoint_file(self.state_dir, job_key))
        cp_candidates.append(self.state_dir / "runs" / job_key / "checkpoint.json")
        cp_doc: dict = {}
        seen_cp: set[str] = set()
        for candidate in cp_candidates:
            key_str = os.fspath(candidate)
            if key_str in seen_cp:
                continue
            seen_cp.add(key_str)
            loaded = checkpoint_mod.read_checkpoint(candidate)
            if isinstance(loaded, dict) and loaded:
                cp_doc = loaded
                break
        if cp_doc:
            topic_id = str(doc.get("topic_id") or "")
            if not self._push_checkpoint_item(job_key, topic_id, owner, cp_doc, owner):
                ok = False
        if ok:
            # Finished turn no longer needs per-job step/checkpoint dedup caches in Bridge memory;
            # any later catch-up re-seeds numbering directly from page DB.
            for cache in (self._step_seq_map, self._step_sent, self._step_last_push, self._cp_seen):
                cache.pop(job_key, None)
        return ok

    def _resolve_old_page_link(self, topic_id: str, project_id: str, kind: str) -> str:
        now = time.monotonic()
        if now - self._page_url_checked_at >= 30.0:
            self._page_url_cache = core_web_sync.page_url()
            self._page_url_checked_at = now
        base = self._page_url_cache
        if not base or not topic_id or "?" in base or "#" in base:
            return ""
        if kind == "lead" and project_id:
            return base.rstrip("/") + f"/projects/{quote(project_id, safe='')}"
        return base.rstrip("/") + f"/topics/{quote(topic_id, safe='')}"

    def _resolve_feishu_link(self, topic_id: str, owner: str, topic_doc: dict | None = None) -> tuple[bool, str]:
        """Return ``(is_owner_private, feishu_applink)`` from cached ``topic-links.json`` and ``topic.json``."""
        t_doc = topic_doc if isinstance(topic_doc, dict) else core_state.read_object(core_topics.topic_file(self.state_dir, topic_id))
        chat = str(t_doc.get("chat_id") or "").strip()
        if chat != owner:
            return False, ""
        links_path = self.state_dir / "topic-links.json"
        stamp = state_router.mtime(links_path)
        if stamp is None:
            self._links_cache_data = {}
            self._links_cache_stamp = None
        elif stamp != self._links_cache_stamp:
            self._links_cache_data = core_state.read_object(links_path)
            self._links_cache_stamp = stamp
        entry = self._links_cache_data.get(topic_id)
        messages = entry.get("messages") if isinstance(entry, dict) else None
        if isinstance(messages, dict) and messages:
            root_id = str(t_doc.get("root_id") or "")
            candidates = list(reversed(list(messages.values())))
            if root_id and isinstance(messages.get(root_id), dict):
                candidates.append(messages[root_id])
            for where in candidates:
                if not isinstance(where, dict):
                    continue
                tid = str(where.get("thread_id") or "").strip()
                tpos = str(where.get("thread_position") or "").strip()
                pos = str(where.get("position") or "").strip()
                if tid:
                    base = _THREAD_LINK.format(chat=quote(chat, safe=""), thread=quote(tid, safe=""))
                    return True, (f"{base}&thread_position={quote(tpos, safe='')}" if tpos else base)
                if pos:
                    return True, _MESSAGE_LINK.format(chat=quote(chat, safe=""), position=quote(pos, safe=""))
        saved_thread = str(t_doc.get("thread_id") or "").strip()
        if saved_thread:
            return True, _THREAD_LINK.format(chat=quote(chat, safe=""), thread=quote(saved_thread, safe=""))
        return True, ""

    def _prepare_topic_row(
        self,
        topic_id: str,
        meta: dict,
        owner: str,
        *,
        remember: bool = True,
        topic_doc: dict | None = None,
    ) -> tuple[dict, tuple] | None:
        """Build ``(row, dedup_sig)`` for one owner-private topic, or None when group/unreadable/unchanged."""
        allowed, resolved_feishu = self._resolve_feishu_link(topic_id, owner, topic_doc=topic_doc)
        if not allowed:
            return None
        if remember:
            self._known_topics[topic_id] = dict(meta)
        feishu = resolved_feishu
        old_page = self._resolve_old_page_link(topic_id, meta["project_id"], meta.get("kind", "topic"))
        custody = str(meta.get("custody") or "")
        sig = (meta["topic_number"], meta["title"], meta["retired"], meta["project_id"], custody, feishu, old_page)
        if self._topic_seen.get(topic_id) == sig:
            return None
        updated_at = _to_epoch(meta.get("updated_at"))
        if updated_at is None:
            updated_at = time.time()
        extra = {"feishu": feishu, "old_page": old_page}
        if custody:
            extra["custody"] = custody
        row = {
            "topic_id": topic_id,
            "topic_number": meta["topic_number"],
            "title": meta["title"],
            "retired": meta["retired"],
            "project_id": meta["project_id"],
            "extra_json": _compact_json(extra),
            "updated_at": updated_at,
        }
        return row, sig

    def _push_topic_item(
        self,
        topic_id: str,
        meta: dict,
        owner: str,
        *,
        remember: bool = True,
        topic_doc: dict | None = None,
    ) -> bool:
        prepared = self._prepare_topic_row(topic_id, meta, owner, remember=remember, topic_doc=topic_doc)
        if prepared is None:
            return True
        row, sig = prepared
        try:
            self._call("table.upsert", {"table": "topics", "row": row})
        except client.Refused as exc:
            if exc.code == "conflict" and row["topic_number"] > 0:
                row["topic_number"] = 0
                try:
                    self._call("table.upsert", {"table": "topics", "row": row})
                except (client.Unreachable, client.Refused) as retry_exc:
                    return not _is_transient_rpc_error(retry_exc)
            else:
                self._emit_log("topic-put", f"page_copy topic upsert refused topic={topic_id[:12]}: {exc.code}")
                return not _is_transient_rpc_error(exc)
        except client.Unreachable as exc:
            self._emit_log("topic-put", f"page_copy topic upsert unreachable topic={topic_id[:12]}: {type(exc).__name__}")
            return False
        self._topic_seen[topic_id] = sig
        return True

    def _write_heartbeat(self, had_failure: bool) -> bool:
        now = time.time()
        if not had_failure:
            self._copy_ok_at = now
        payload = {
            "ts": round(now, 3),
            "version": self._version,
            "copy_ok_at": round(self._copy_ok_at, 3) if self._copy_ok_at is not None else None,
            "reconcile_ok_at": round(self._reconcile_ok_at, 3) if self._reconcile_ok_at is not None else None,
            "reconcile_ms": self._reconcile_ms,
            "reconcile_degraded": bool(self._reconcile_degraded),
        }
        try:
            self._call("kv.put", {"namespace": "page", "key": "bridge", "value": payload})
            return True
        except (client.Unreachable, client.Refused) as exc:
            self._emit_log("hb", f"page_copy heartbeat failed: {type(exc).__name__}")
            return False

    # -- Incremental & low-speed chunked full reconciliation --

    def _reread_disk_record(self, folder_name: str, name: str) -> dict | None:
        slot = (folder_name, name)
        if slot in self._missing_disk:
            return None
        parsed = core_state.read_object(self.state_dir / folder_name / name)
        if parsed:
            return parsed
        self._missing_disk.add(slot)
        if len(self._missing_disk) > PENDING_MAX:
            self._missing_disk.clear()
        return None

    def _list_by_keys(self, table: str, key_col: str, keys: list[str]) -> dict[str, dict]:
        """Fetch all rows matching ``key_col IN keys``, following ``wire.page`` continuations if needed."""
        found: dict[str, dict] = {}
        offset = 0
        while True:
            got = self._call(
                "table.list",
                {
                    "table": table,
                    "where": {key_col: {"in": keys}},
                    "columns": "full",
                    "limit": len(keys),
                    "offset": offset,
                },
                timeout=RECONCILE_RPC_TIMEOUT,
            )
            rows = got.get("rows") or ()
            for row in rows:
                found[str(row[key_col])] = row
            if not got.get("more") or not rows:
                break
            offset = _as_int(got.get("next_offset"), offset + len(rows))
        return found

    def _tx_batch_chunked(self, ops: list[dict], byte_limit: int = 2 * 1024 * 1024) -> None:
        """Send ``tx.batch`` in size-bounded chunks so large turn payloads never exceed ``wire.MAX_FRAME``."""
        chunk: list[dict] = []
        chunk_bytes = 0
        for op in ops:
            size = len(_compact_json(op).encode("utf-8"))
            if chunk and (len(chunk) >= 200 or chunk_bytes + size > byte_limit):
                self._call("tx.batch", {"ops": chunk}, timeout=RECONCILE_RPC_TIMEOUT)
                chunk = []
                chunk_bytes = 0
            chunk.append(op)
            chunk_bytes += size
        if chunk:
            self._call("tx.batch", {"ops": chunk}, timeout=RECONCILE_RPC_TIMEOUT)

    def _reconcile_turns_batch(
        self,
        items: list[tuple[str, dict | None]],
        owner: str,
        always_change: bool,
    ) -> int:
        if not items:
            return 0
        key_to_doc: dict[str, dict] = {}
        for name, cached in items:
            if not _record_file_ok(name):
                continue
            doc = cached if isinstance(cached, dict) else self._reread_disk_record("jobs", name)
            if not isinstance(doc, dict) or str(doc.get("chat_id") or "") != owner:
                continue
            key_to_doc[name[:-5]] = doc
        if not key_to_doc:
            return 0
        keys = list(key_to_doc)
        existing_map = self._list_by_keys("turns", "job_key", keys)
        batch_ops: list[dict] = []
        reset_keys: list[tuple[str, dict]] = []
        for job_key, doc in key_to_doc.items():
            src = _as_int(doc.get("revision"))
            existing = existing_map.get(job_key)
            if existing is None:
                try:
                    row, _ = encode_turn_row(job_key, doc)
                except Exception as exc:  # noqa: BLE001 - isolate one corrupt turn from the remaining 199 in its chunk
                    self._emit_log("reconcile-turn-enc", f"page_copy skipped unencodable turn {job_key[:16]}: {type(exc).__name__}")
                    continue
                append = True if always_change else (row["status"] in NOT_ENDED)
                batch_ops.append({
                    "op": "upsert",
                    "args": {"table": "turns", "row": row, "expect_rev": 0, "append_change": append},
                })
                continue
            db_src = _row_src(existing)
            if db_src == src:
                continue
            if db_src < src:
                try:
                    row, _ = encode_turn_row(job_key, doc)
                except Exception as exc:  # noqa: BLE001 - isolate one corrupt turn from the remaining 199 in its chunk
                    self._emit_log("reconcile-turn-enc", f"page_copy skipped unencodable turn {job_key[:16]}: {type(exc).__name__}")
                    continue
                batch_ops.append({
                    "op": "upsert",
                    "args": {
                        "table": "turns",
                        "row": row,
                        "expect_rev": _as_int(existing.get("revision")),
                        "append_change": True,
                    },
                })
            else:
                fresh = self._reread_disk_record("jobs", f"{job_key}.json")
                if isinstance(fresh, dict) and str(fresh.get("chat_id") or "") == owner:
                    if _as_int(fresh.get("revision")) < db_src:
                        reset_keys.append((job_key, fresh))
        pushed = 0
        if batch_ops:
            try:
                self._tx_batch_chunked(batch_ops)
                pushed += len(batch_ops)
            except Exception as exc:  # noqa: BLE001 - fall back to per-item upsert so one bad/conflicting row does not drop the chunk
                if _is_transient_rpc_error(exc):
                    raise
                for op in batch_ops:
                    r = op["args"]["row"]
                    try:
                        if self._upsert_monotonic("turns", {"job_key": r["job_key"]}, r, _row_src(r),
                                                  append_change=op["args"]["append_change"]):
                            pushed += 1
                    except Exception as item_exc:  # noqa: BLE001 - drop single unencodable/oversized turn
                        if _is_transient_rpc_error(item_exc):
                            raise
                        self._emit_log("reconcile-turn-drop", f"page_copy dropped bad turn in reconcile: {type(item_exc).__name__}")
        for job_key, fresh in reset_keys:
            row, src = encode_turn_row(job_key, fresh)
            if self._upsert_monotonic("turns", {"job_key": job_key}, row, src, force_reset=True, append_change=True):
                pushed += 1
        return pushed

    def _reconcile_questions_batch(
        self,
        items: list[tuple[str, dict | None]],
        owner: str,
        always_change: bool,
    ) -> int:
        if not items:
            return 0
        tok_to_doc: dict[str, dict] = {}
        for name, cached in items:
            if not _record_file_ok(name):
                continue
            doc = cached if isinstance(cached, dict) else self._reread_disk_record("questions", name)
            if not isinstance(doc, dict) or str(doc.get("chat_id") or "") != owner:
                continue
            tok = str(doc.get("token") or name[:-5])
            tok_to_doc[tok] = doc
        if not tok_to_doc:
            return 0
        tokens = list(tok_to_doc)
        existing_map = self._list_by_keys("questions", "token", tokens)
        batch_ops: list[dict] = []
        reset_tokens: list[tuple[str, dict]] = []
        now = time.time()
        for tok, doc in tok_to_doc.items():
            src = _as_int(doc.get("revision"))
            existing = existing_map.get(tok)
            if existing is not None:
                db_src = _row_src(existing)
                if db_src == src:
                    continue
                if db_src > src:
                    fresh = self._reread_disk_record("questions", f"{tok}.json")
                    if isinstance(fresh, dict) and str(fresh.get("chat_id") or "") == owner:
                        if _as_int(fresh.get("revision")) < db_src:
                            reset_tokens.append((tok, fresh))
                    continue
                try:
                    row, _ = encode_question_row(
                        self.state_dir,
                        tok,
                        doc,
                        exists_in_db=True,
                        continuation_status=self._continuation_status(doc),
                        now=now,
                    )
                except Exception as exc:  # noqa: BLE001 - isolate one corrupt question from the rest of its chunk
                    self._emit_log("reconcile-q-enc", f"page_copy skipped unencodable question {tok[:16]}: {type(exc).__name__}")
                    continue
                if row is None:
                    continue
                batch_ops.append({
                    "op": "upsert",
                    "args": {
                        "table": "questions",
                        "row": row,
                        "expect_rev": _as_int(existing.get("revision")),
                        "append_change": True,
                    },
                })
                continue
            try:
                row, _ = encode_question_row(
                    self.state_dir,
                    tok,
                    doc,
                    exists_in_db=False,
                    continuation_status=self._continuation_status(doc),
                    now=now,
                )
            except Exception as exc:  # noqa: BLE001 - isolate one corrupt question from the rest of its chunk
                self._emit_log("reconcile-q-enc", f"page_copy skipped unencodable question {tok[:16]}: {type(exc).__name__}")
                continue
            if row is None:
                continue
            append = True if always_change else (row["status"] in OPEN_QUESTIONS)
            batch_ops.append({
                "op": "upsert",
                "args": {"table": "questions", "row": row, "expect_rev": 0, "append_change": append},
            })
        pushed = 0
        if batch_ops:
            try:
                self._tx_batch_chunked(batch_ops)
                pushed += len(batch_ops)
            except Exception as exc:  # noqa: BLE001 - fall back to per-item upsert so one bad/conflicting row does not drop the chunk
                if _is_transient_rpc_error(exc):
                    raise
                for op in batch_ops:
                    r = op["args"]["row"]
                    try:
                        if self._upsert_monotonic("questions", {"token": r["token"]}, r, _row_src(r),
                                                  append_change=op["args"]["append_change"]):
                            pushed += 1
                    except Exception as item_exc:  # noqa: BLE001 - drop single unencodable/oversized question
                        if _is_transient_rpc_error(item_exc):
                            raise
                        self._emit_log("reconcile-q-drop", f"page_copy dropped bad question in reconcile: {type(item_exc).__name__}")
        for tok, fresh in reset_tokens:
            if self._push_question_item(f"{tok}.json", fresh, None, owner, force_reset=True):
                pushed += 1
        return pushed

    def run_incremental_reconcile_once(self) -> dict[str, int | float | bool]:
        """Run one bidirectional incremental reconciliation pass (active + dynamic lookback + DB reverse check)."""
        started = time.monotonic()
        now = time.time()
        owner = self._owner_chat or self._refresh_owner_chat()
        if not owner:
            self._next_reconcile_at = time.monotonic() + self.reconcile_interval
            return {"skipped": True}
        window = RECONCILE_WINDOW_MIN
        if self._reconcile_ok_at is not None:
            window = max(RECONCILE_WINDOW_MIN, now - self._reconcile_ok_at + RECONCILE_WINDOW_SLACK)
        edge_iso = (
            dt.datetime.fromtimestamp(now - window, dt.timezone.utc)
            .replace(microsecond=0)
            .isoformat()
            .replace("+00:00", "Z")
        )

        try:
            jobs_store = core_store.directory_store(self.state_dir / "jobs")
            q_store = core_store.directory_store(self.state_dir / "questions")

            turn_candidates, _ = jobs_store.incremental_candidates(
                active_statuses=NOT_ENDED,
                updated_since=edge_iso,
                chat_id=owner,
            )
            turn_map = {name: rec for name, rec in turn_candidates}
            db_active_turns = self._call(
                "table.list",
                {
                    "table": "turns",
                    "where": {"status": {"in": _DB_ACTIVE_TURN_STATUSES}},
                    "columns": "summary",
                    "limit": 500,
                },
                timeout=RECONCILE_RPC_TIMEOUT,
            ).get("rows") or ()
            for row in db_active_turns:
                nm = f"{row['job_key']}.json"
                if nm not in turn_map:
                    turn_map[nm] = jobs_store.cached_record(nm)

            q_candidates, q_seq = q_store.incremental_candidates(
                active_statuses=OPEN_QUESTIONS,
                touched_after=self._last_q_touch_seq,
                chat_id=owner,
            )
            q_map = {name: rec for name, rec in q_candidates}
            db_pending_q = self._call(
                "table.list",
                {
                    "table": "questions",
                    "where": {"status": {"in": _DB_PENDING_QUESTION_STATUSES}},
                    "columns": "summary",
                    "limit": 500,
                },
                timeout=RECONCILE_RPC_TIMEOUT,
            ).get("rows") or ()
            for row in db_pending_q:
                nm = f"{row['token']}.json"
                if nm not in q_map:
                    q_map[nm] = q_store.cached_record(nm)

            turns_list = list(turn_map.items())
            turns_pushed = 0
            for idx in range(0, len(turns_list), self.full_chunk_size):
                turns_pushed += self._reconcile_turns_batch(
                    turns_list[idx : idx + self.full_chunk_size], owner, True,
                )
            q_list = list(q_map.items())
            q_pushed = 0
            for idx in range(0, len(q_list), self.full_chunk_size):
                q_pushed += self._reconcile_questions_batch(
                    q_list[idx : idx + self.full_chunk_size], owner, True,
                )

            elapsed = time.monotonic() - started
            self._last_q_touch_seq = q_seq
            self._reconcile_ok_at = time.time()
            self._reconcile_ms = round(elapsed * 1000.0, 1)
            if elapsed > RECONCILE_SLOW_SECONDS:
                self._reconcile_slow_streak += 1
                if self._reconcile_slow_streak >= 2:
                    self._reconcile_degraded = True
                    self._reconcile_backoff_level += 1
                    delay = min(RECONCILE_BACKOFF_MAX, self.reconcile_interval * (2 ** self._reconcile_backoff_level))
                    self._emit_log(
                        "inc-slow",
                        f"page_copy incremental reconcile slow {self._reconcile_slow_streak}x ({self._reconcile_ms} ms > 500 ms), backing off {round(delay)} s",
                    )
                else:
                    delay = self.reconcile_interval
            else:
                self._reconcile_slow_streak = 0
                self._reconcile_degraded = False
                self._reconcile_backoff_level = 0
                delay = self.reconcile_interval
            self._next_reconcile_at = time.monotonic() + delay
            self._next_heartbeat_at = 0.0
            return {
                "ok": True,
                "elapsed_ms": self._reconcile_ms,
                "turns_checked": len(turns_list),
                "turns_pushed": turns_pushed,
                "questions_checked": len(q_list),
                "questions_pushed": q_pushed,
                "degraded": self._reconcile_degraded,
            }
        except (client.Unreachable, client.Refused, wire.TooLarge, OSError) as exc:
            elapsed = time.monotonic() - started
            self._reconcile_ms = round(elapsed * 1000.0, 1)
            self._reconcile_degraded = True
            self._reconcile_backoff_level += 1
            delay = min(RECONCILE_BACKOFF_MAX, self.reconcile_interval * (2 ** self._reconcile_backoff_level))
            self._next_reconcile_at = time.monotonic() + delay
            self._next_heartbeat_at = 0.0
            self._emit_log("inc-err", f"page_copy incremental reconcile failed ({type(exc).__name__}), retry in {round(delay)} s")
            return {"ok": False, "elapsed_ms": self._reconcile_ms, "degraded": True}

    def _disk_topic_meta(self, tid: str, owner: str, desk_entries) -> tuple[dict, dict] | None:
        """Read one owner-private topic missing from page DB; returns ``(meta, topic_doc)`` or None for group/unreadable."""
        path = core_topics.topic_file(self.state_dir, tid)
        t_doc = core_state.read_object(path)
        if str(t_doc.get("chat_id") or "").strip() != owner:
            return None
        jobs_store = core_store.directory_store(self.state_dir / "jobs")
        with jobs_store.lock:
            raw_stamps = [jobs_store.fields.get(n, {}).get("updated_at") for n in jobs_store.index.get(("topic_id", tid), ())]
        epochs = [ts for ts in (_to_epoch(raw) for raw in raw_stamps) if ts is not None]
        if epochs:
            updated_at: float | None = max(epochs)
        else:
            file_mtime = state_router.mtime(path)
            updated_at = file_mtime if file_mtime > 0 else None
        raw_proj = t_doc.get("project")
        project_id = str(raw_proj.get("id") or "") if isinstance(raw_proj, dict) else ""
        raw_num = t_doc.get("topic_number")
        num = raw_num if type(raw_num) is int and raw_num > 0 else 0
        meta = {
            "topic_number": num,
            "title": board_read.topic_label(self.state_dir, tid)[1],
            "retired": str(t_doc.get("retired") or ""),
            "project_id": project_id,
            "kind": "butler" if butler.is_butler_root_or_track(tid, owner) else "topic",
            "custody": desk_state.effective_custody(self.state_dir, tid, entries=desk_entries, topic_data=t_doc),
            "updated_at": updated_at,
        }
        return meta, t_doc

    def _fill_topics(self, tids: list[str], owner: str) -> tuple[int, int]:
        """Backfill missing private topics and re-push live ``web_sync`` topics in one batch without overwriting existing rows from disk."""
        have = self._list_by_keys("topics", "topic_id", tids)
        desk_entries = None
        batch_ops: list[dict] = []
        prepared_entries: list[tuple[str, dict, bool, dict | None, tuple]] = []
        looked = 0
        until = time.monotonic() + TOPIC_CHUNK_SECONDS
        for tid in tids:
            if looked and time.monotonic() >= until:
                break  # The rest wait for the next chunk: live pushes and the heartbeat go first.
            looked += 1
            meta = self._known_topics.get(tid)
            if meta is None and tid in have:
                continue
            with self._lock:
                if tid in self._pending_topics:
                    continue
            try:
                if meta is None:
                    if desk_entries is None:
                        desk_entries = desk_state.read_all(self.state_dir)
                    loaded = self._disk_topic_meta(tid, owner, desk_entries)
                    if loaded is None:
                        continue
                    disk_meta, t_doc = loaded
                    prepared = self._prepare_topic_row(tid, disk_meta, owner, remember=False, topic_doc=t_doc)
                    if prepared is None:
                        continue
                    row, sig = prepared
                    prepared_entries.append((tid, disk_meta, False, t_doc, sig))
                else:
                    prepared = self._prepare_topic_row(tid, meta, owner, remember=True)
                    if prepared is None:
                        continue
                    row, sig = prepared
                    prepared_entries.append((tid, meta, True, None, sig))
                batch_ops.append({"op": "upsert", "args": {"table": "topics", "row": row}})
            except Exception as exc:  # noqa: BLE001 - isolate one bad topic from the rest of its chunk
                if _is_transient_rpc_error(exc) or isinstance(exc, OSError):
                    raise
                self._emit_log("topic-drop", f"page_copy dropped bad topic in reconcile ({tid[:16]}): {type(exc).__name__}")
        if not batch_ops:
            return looked, 0
        try:
            self._tx_batch_chunked(batch_ops)
            for tid, _meta, _rem, _tdoc, sig in prepared_entries:
                self._topic_seen[tid] = sig
            return looked, len(prepared_entries)
        except Exception as exc:  # noqa: BLE001 - fall back to per-item push on conflict/surrogate/oversize
            if _is_transient_rpc_error(exc) or isinstance(exc, OSError):
                raise
        pushed = 0
        for tid, meta, rem, t_doc, _sig in prepared_entries:
            try:
                ok = self._push_topic_item(tid, meta, owner, remember=rem, topic_doc=t_doc)
            except Exception as item_exc:  # noqa: BLE001 - drop single bad topic without losing remaining topics in chunk
                if _is_transient_rpc_error(item_exc) or isinstance(item_exc, OSError):
                    raise
                self._emit_log("topic-drop", f"page_copy dropped bad topic in reconcile ({tid[:16]}): {type(item_exc).__name__}")
                continue
            if not ok:
                raise client.Unreachable("topic reconcile push deferred")
            pushed += 1
        return looked, pushed

    def _begin_full_reconcile(self, done_events: list[threading.Event]) -> None:
        owner = self._owner_chat or self._refresh_owner_chat()
        if not owner:
            for ev in done_events:
                ev.set()
            return
        jobs_store = core_store.directory_store(self.state_dir / "jobs")
        q_store = core_store.directory_store(self.state_dir / "questions")
        turns_items = jobs_store.snapshot_for_chat(owner)
        questions_items = q_store.snapshot_for_chat(owner)
        topics_items = sorted(set(self._known_topics) | {p.parent.name for p in core_topics.topic_files(self.state_dir) if p.parent.name})
        with q_store.lock:
            self._last_q_touch_seq = q_store.changes
        merged_done = threading.Event() if done_events else None
        self._full_state = _FullReconcileState(turns_items, questions_items, topics_items, merged_done)
        self._full_state_waiters = done_events
        self._full_retry_level = 0
        self._full_next_at = time.monotonic()

    def _finish_full_reconcile(self, ok: bool) -> None:
        state = self._full_state
        with self._lock:
            waiters = list(self._full_state_waiters)
            self._full_state = None
            self._full_state_waiters = []
            if ok:
                self._full_completed_gen = self._seen_generation
                if self._full_rerun_requested:
                    self._full_rerun_requested = False
                    self._full_requested = True
                else:
                    self._full_requested = False
        if state is not None:
            self._last_full_stats = dict(state.stats)
            if ok:
                self._full_retry_level = 0
                self._reconcile_ok_at = time.time()
                self._reconcile_degraded = False
                self._reconcile_slow_streak = 0
                self._reconcile_backoff_level = 0
                self._next_heartbeat_at = 0.0
        for ev in waiters:
            ev.set()

    def _step_full_reconcile(self) -> None:
        state = self._full_state
        if state is None:
            return
        owner = self._owner_chat or self._refresh_owner_chat()
        if not owner:
            self._finish_full_reconcile(False)
            return
        started = time.monotonic()
        chunk_size = self.full_chunk_size
        try:
            if state.phase == "turns_push":
                chunk = state.turns_items[state.index : state.index + chunk_size]
                if not chunk:
                    state.phase = "turns_db_scan"
                    state.db_cursor = ""
                else:
                    pushed = self._reconcile_turns_batch(chunk, owner, False)
                    state.index += len(chunk)
                    state.stats["turns_checked"] += len(chunk)
                    state.stats["turns_pushed"] += pushed
            elif state.phase == "turns_db_scan":
                got = self._call(
                    "table.list",
                    {
                        "table": "turns",
                        "where": {"job_key": {"gt": state.db_cursor}},
                        "order_by": "job_key ASC",
                        "columns": "full",
                        "limit": chunk_size,
                    },
                    timeout=RECONCILE_RPC_TIMEOUT,
                )
                rows = got.get("rows") or ()
                if not rows:
                    state.phase = "questions_push"
                    state.index = 0
                else:
                    jobs_store = core_store.directory_store(self.state_dir / "jobs")
                    drift: list[tuple[str, dict | None]] = []
                    for row in rows:
                        nm = f"{row['job_key']}.json"
                        rec = jobs_store.cached_record(nm)
                        if isinstance(rec, dict) and _as_int(rec.get("revision")) != _row_src(row):
                            drift.append((nm, rec))
                    if drift:
                        state.stats["turns_pushed"] += self._reconcile_turns_batch(drift, owner, False)
                    state.db_cursor = str(rows[-1]["job_key"])
            elif state.phase == "questions_push":
                chunk = state.questions_items[state.index : state.index + chunk_size]
                if not chunk:
                    state.phase = "questions_db_scan"
                    state.db_cursor = ""
                else:
                    pushed = self._reconcile_questions_batch(chunk, owner, False)
                    state.index += len(chunk)
                    state.stats["questions_checked"] += len(chunk)
                    state.stats["questions_pushed"] += pushed
            elif state.phase == "questions_db_scan":
                got = self._call(
                    "table.list",
                    {
                        "table": "questions",
                        "where": {"token": {"gt": state.db_cursor}},
                        "order_by": "token ASC",
                        "columns": "full",
                        "limit": chunk_size,
                    },
                    timeout=RECONCILE_RPC_TIMEOUT,
                )
                rows = got.get("rows") or ()
                if not rows:
                    state.phase = "topics_push"
                    state.index = 0
                else:
                    q_store = core_store.directory_store(self.state_dir / "questions")
                    drift = []
                    for row in rows:
                        nm = f"{row['token']}.json"
                        rec = q_store.cached_record(nm)
                        if isinstance(rec, dict) and _as_int(rec.get("revision")) != _row_src(row):
                            drift.append((nm, rec))
                    if drift:
                        state.stats["questions_pushed"] += self._reconcile_questions_batch(drift, owner, False)
                    state.db_cursor = str(rows[-1]["token"])
            elif state.phase == "topics_push":
                chunk = state.topics_items[state.index : state.index + TOPIC_CHUNK_SIZE]
                if not chunk:
                    self._finish_full_reconcile(True)
                    return
                looked, pushed = self._fill_topics(chunk, owner)
                state.index += looked
                state.stats["topics_checked"] += looked
                state.stats["topics_pushed"] += pushed

            self._full_retry_level = 0
            elapsed = time.monotonic() - started
            elapsed_ms = round(elapsed * 1000.0, 2)
            state.stats["chunks"] += 1
            if elapsed_ms > state.stats["max_chunk_ms"]:
                state.stats["max_chunk_ms"] = elapsed_ms
            pause = self.full_chunk_pause
            if elapsed > RECONCILE_SLOW_SECONDS:
                self._emit_log("full-slow", f"page_copy full reconcile chunk slow ({elapsed_ms} ms), slowing pace")
                pause = min(2.0, pause * 2.0)
            self._full_next_at = time.monotonic() + pause
        except Exception as exc:  # noqa: BLE001 - resume from saved cursor on transient failure, never drop full pass
            if _is_transient_rpc_error(exc) or isinstance(exc, OSError):
                self._full_retry_level += 1
                pause = min(30.0, 0.5 * (2 ** (self._full_retry_level - 1)))
                self._reconcile_degraded = True
                self._full_next_at = time.monotonic() + pause
                self._emit_log(
                    "full-err",
                    f"page_copy full reconcile paused at {state.phase}[{state.index}] ({type(exc).__name__}), retry in {pause:.1f}s",
                )
            else:
                self._emit_log(
                    "full-skip",
                    f"page_copy full reconcile skipped bad chunk at {state.phase}[{state.index}]: {type(exc).__name__}",
                )
                if state.phase in ("turns_push", "questions_push", "topics_push"):
                    state.index += chunk_size
                self._full_next_at = time.monotonic() + self.full_chunk_pause


# -- Module-level process singleton facade --

def start(
    state_dir: Path | str,
    *,
    role: str = "bridge",
    log=None,
    version: str | None = None,
    lock_root: str | None = None,
) -> PageCopier | None:
    """Start (or replace) this process's ``PageCopier`` for ``state_dir``; logs and returns None on setup error."""
    global _ACTIVE
    previous: PageCopier | None = None
    with _ACTIVE_LOCK:
        previous = _ACTIVE
        _ACTIVE = None
    if previous is not None:
        previous.stop(timeout=0.2)
    try:
        copier = PageCopier(state_dir, role=role, log=log, version=version, lock_root=lock_root).start()
    except Exception as exc:  # noqa: BLE001 - replica startup failure must never block Bridge or task runner
        msg = f"page_copy start failed (role={role}): {type(exc).__name__}: {exc}"
        if log is not None:
            try:
                log(msg)
            except Exception:  # noqa: BLE001 - logging never fails startup fallback
                pass
        else:
            _LOG.warning("%s", msg)
        return None
    with _ACTIVE_LOCK:
        _ACTIVE = copier
    return copier


def stop(timeout: float = RUNNER_FLUSH_SECONDS) -> None:
    """Flush and stop this process's active ``PageCopier``, if any."""
    global _ACTIVE
    with _ACTIVE_LOCK:
        copier, _ACTIVE = _ACTIVE, None
    if copier is not None:
        copier.stop(timeout=timeout)


def is_active(state_dir: Path | str | None = None) -> bool:
    """Whether a ``PageCopier`` is active (optionally matching ``state_dir``)."""
    copier = _ACTIVE
    if copier is None:
        return False
    if state_dir is None:
        return True
    root_str = os.fspath(Path(state_dir))
    return root_str in copier._state_roots or os.path.normpath(root_str) in copier._state_roots


def trigger_full_reconcile() -> None:
    """Ask the active Bridge ``PageCopier`` to start its low-speed chunked full reconcile."""
    copier = _ACTIVE
    if copier is not None:
        copier.trigger_full_reconcile()


def note(state_dir: Path | str, folder_name: str, name: str, *, record=None, data: bytes | None = None) -> None:
    """Enqueue an explicit job/question push for ``state_dir`` (no-op if no matching copier is active)."""
    copier = _ACTIVE
    if copier is None or not is_active(state_dir):
        return
    copier.note_record(folder_name, name, record=record, data=data)


def note_turn_tail(state_dir: Path | str, job_key: str, record=None) -> None:
    """Enqueue background catch-up of a finished turn's trace steps and checkpoint (0 disk I/O on caller thread)."""
    copier = _ACTIVE
    if copier is None or not is_active(state_dir):
        return
    copier.note_turn_tail(job_key, record)


def note_checkpoint(
    job_key: str,
    *,
    topic_id: str = "",
    chat_id: str = "",
    checkpoint: dict,
    state_dir: Path | str | None = None,
) -> None:
    """Enqueue a checkpoint summary push if a matching copier is active."""
    copier = _ACTIVE
    if copier is None or (state_dir is not None and not is_active(state_dir)):
        return
    copier.note_checkpoint(job_key, topic_id=topic_id, chat_id=chat_id, checkpoint=checkpoint)


def note_topic(
    state_dir: Path | str,
    topic_id: str,
    *,
    topic_number: int = 0,
    title: str = "",
    retired: str = "",
    project_id: str = "",
    kind: str = "topic",
    custody: str = "",
    updated_at=None,
) -> None:
    """Enqueue a topic metadata push from ``web_sync.py`` (0 disk I/O, 0 sync UDS)."""
    copier = _ACTIVE
    if copier is None or not is_active(state_dir):
        return
    copier.note_topic(
        topic_id,
        topic_number=topic_number,
        title=title,
        retired=retired,
        project_id=project_id,
        kind=kind,
        custody=custody,
        updated_at=updated_at,
    )


def remember_job_chat(job_key: str, chat_id: str) -> None:
    """Record ``job_key -> chat_id`` on the active copier (used by task runners before traces run)."""
    copier = _ACTIVE
    if copier is not None:
        copier.remember_job_chat(job_key, chat_id)
