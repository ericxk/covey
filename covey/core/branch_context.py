"""Pending co-creation branch merge/discard notes attached to an origin topic's next turn, plus branch state helpers.

Stored per origin topic under ``<state>/topics/<origin_topic_id>/pending-branch-context.json`` and injected into the
next turn via ``Runs._turn_tail()`` (preserving prompt cache across Claude, Codex, and Antigravity). Consumed only
after a turn completes with ``done`` or ``waiting_user`` so failed or cancelled runs never drop the user's edited draft.
"""
from __future__ import annotations

import time
import uuid
from collections.abc import Sequence
from pathlib import Path

from covey.core.locks import LOCK, resource_lock
from covey.core.state import read_for_write, read_object, update_json, write_json
from covey.core.text import cut
from covey.core.topics import topic_file

PENDING_FILE = "pending-branch-context.json"
BRANCH_STATES = frozenset({"exploring", "merged", "discarded"})
MERGE_MODES = frozenset({"next_turn", "immediate"})
PENDING_KINDS = frozenset({"merge", "discard_reason"})
MAX_PENDING_ITEMS = 5
MAX_PENDING_CHARS = 4000
MERGE_TEXT_MAX = 4000
DISCARD_REASON_MAX = 300
PREVIEW_CHARS = 200
TITLE_CHARS = 120


def pending_path(state_dir: Path, topic_id: str) -> Path:
    """``<state>/topics/<topic_id>/pending-branch-context.json``."""
    return Path(state_dir) / "topics" / str(topic_id) / PENDING_FILE


def _clean_item(raw: object) -> dict | None:
    if not isinstance(raw, dict):
        return None
    item_id = str(raw.get("id") or "").strip()
    kind = str(raw.get("kind") or "").strip()
    source_key = str(raw.get("source_key") or "").strip()
    text = str(raw.get("text") or "").strip()
    if not item_id or kind not in PENDING_KINDS or not source_key or not text:
        return None
    raw_num = raw.get("source_number")
    source_number = raw_num if type(raw_num) is int and raw_num > 0 else None
    source_title = cut(str(raw.get("source_title") or "").strip(), TITLE_CHARS)
    raw_at = raw.get("at")
    at = float(raw_at) if isinstance(raw_at, (int, float)) and not isinstance(raw_at, bool) else 0.0
    return {
        "id": item_id,
        "kind": kind,
        "source_key": source_key,
        "source_number": source_number,
        "source_title": source_title,
        "text": text,
        "at": at,
    }


def list_pending(state_dir: Path, topic_id: str) -> list[dict]:
    """Read pending branch notes for ``topic_id`` (read-only, never raises on missing file)."""
    if not state_dir or not topic_id or "/" in str(topic_id):
        return []
    raw = read_object(pending_path(Path(state_dir), str(topic_id)))
    items = raw.get("items")
    if not isinstance(items, list):
        return []
    out: list[dict] = []
    for entry in items:
        cleaned = _clean_item(entry)
        if cleaned is not None:
            out.append(cleaned)
    return out


def _cap_items(items: list[dict]) -> list[dict]:
    kept = list(items[-MAX_PENDING_ITEMS:])
    while len(kept) > 1 and sum(len(it["text"]) for it in kept) > MAX_PENDING_CHARS:
        kept.pop(0)
    if kept and len(kept[0]["text"]) > MAX_PENDING_CHARS:
        kept[0] = {**kept[0], "text": cut(kept[0]["text"], MAX_PENDING_CHARS)}
    return kept


def add_pending(
    state_dir: Path,
    origin_topic_id: str,
    *,
    kind: str,
    source_key: str,
    source_number: int | None,
    source_title: str,
    text: str,
    at: float | None = None,
) -> dict:
    """Append (or replace same-source/kind) a pending branch note for ``origin_topic_id``."""
    if kind not in PENDING_KINDS:
        raise ValueError("不支持的支线附入类型")
    limit = DISCARD_REASON_MAX if kind == "discard_reason" else MERGE_TEXT_MAX
    clean_text = str(text or "").strip()
    if not clean_text or "\x00" in clean_text:
        raise ValueError("附入内容不能为空")
    if len(clean_text) > limit:
        raise ValueError(f"附入内容太长（最多 {limit} 字）")
    path = pending_path(Path(state_dir), str(origin_topic_id))
    now = float(time.time() if at is None else at)
    entry = {
        "id": uuid.uuid4().hex[:12],
        "kind": kind,
        "source_key": str(source_key).strip(),
        "source_number": source_number if type(source_number) is int and source_number > 0 else None,
        "source_title": cut(str(source_title or "").strip(), TITLE_CHARS),
        "text": clean_text,
        "at": now,
    }
    with resource_lock("branch-context", str(path)):
        existing_raw = read_for_write(path).get("items")
        existing = [c for c in (_clean_item(it) for it in (existing_raw if isinstance(existing_raw, list) else [])) if c]
        filtered = [it for it in existing if not (it["source_key"] == entry["source_key"] and it["kind"] == kind)]
        filtered.append(entry)
        capped = _cap_items(filtered)
        write_json(path, {"schema_version": 1, "items": capped}, ensure_ascii=False, indent=2)
    return entry


def consume_pending(state_dir: Path, topic_id: str, item_ids: Sequence[str]) -> int:
    """Remove only the consumed ``item_ids`` after a turn finishes cleanly; returns removed count."""
    wanted = {str(x).strip() for x in item_ids if str(x).strip()}
    if not wanted or not state_dir or not topic_id:
        return 0
    path = pending_path(Path(state_dir), str(topic_id))
    if not path.exists():
        return 0
    with resource_lock("branch-context", str(path)):
        existing_raw = read_for_write(path).get("items")
        existing = [c for c in (_clean_item(it) for it in (existing_raw if isinstance(existing_raw, list) else [])) if c]
        kept = [it for it in existing if it["id"] not in wanted]
        removed = len(existing) - len(kept)
        if removed <= 0:
            return 0
        if kept:
            write_json(path, {"schema_version": 1, "items": kept}, ensure_ascii=False, indent=2)
        else:
            try:
                path.unlink()
            except FileNotFoundError:
                pass
    return removed


def _source_label(item: dict) -> str:
    num = item.get("source_number")
    title = str(item.get("source_title") or "").strip()
    head = f"T{num}" if type(num) is int and num > 0 else str(item.get("source_key") or "")[:12]
    return f"{head}「{title}」" if title else head


def prompt_block(state_dir: Path, topic_id: str) -> tuple[str, list[str]]:
    """Build the turn-tail prompt block for pending branch notes and return ``(block, ids)``."""
    items = list_pending(Path(state_dir), str(topic_id))
    if not items:
        return "", []
    merges = [it for it in items if it["kind"] == "merge"]
    discards = [it for it in items if it["kind"] == "discard_reason"]
    parts: list[str] = []
    if merges:
        lines = ["[支线并回背景（仅本轮附入）]", "以下是你在支线话题探索后整理并附入本话题的背景结论，供本轮回答参考："]
        for it in merges:
            lines.append(f"- 来自支线 {_source_label(it)}：\n{it['text']}")
        parts.append("\n".join(lines))
    if discards:
        lines = ["[已舍弃支线参考（仅本轮附入）]", "以下支线已被用户舍弃，记录原因避免在主线重复踩坑："]
        for it in discards:
            lines.append(f"- 支线 {_source_label(it)} 不采纳原因：{it['text']}")
        parts.append("\n".join(lines))
    return "\n\n".join(parts), [it["id"] for it in items]


def snapshot_pending(state_dir: Path, topic_id: str) -> list[dict]:
    """Project pending branch notes for ``SnapshotTopic.pending_branch_notes``."""
    items = list_pending(Path(state_dir), str(topic_id))
    return [
        {
            "id": it["id"],
            "kind": it["kind"],
            "source_key": it["source_key"],
            "source_number": it["source_number"],
            "source_title": it["source_title"],
            "preview": cut(" ".join(it["text"].split()), PREVIEW_CHARS),
            "text": it["text"],
            "at": it["at"],
        }
        for it in items
    ]


def branch_meta_view(raw: object) -> dict | None:
    """Validate and project topic.json ``branch`` dict for web snapshots."""
    if not isinstance(raw, dict):
        return None
    state = str(raw.get("state") or "").strip()
    if state not in BRANCH_STATES:
        return None
    out: dict = {"state": state}
    raw_at = raw.get("updated_at")
    if isinstance(raw_at, (int, float)) and not isinstance(raw_at, bool):
        out["updated_at"] = float(raw_at)
    mode = str(raw.get("mode") or "").strip()
    if mode in MERGE_MODES:
        out["mode"] = mode
    reason = str(raw.get("discard_reason") or "").strip()
    if reason:
        out["discard_reason"] = cut(reason, DISCARD_REASON_MAX)
    return out


def update_branch_state(
    state_dir: Path,
    topic_id: str,
    *,
    state: str,
    now: float,
    mode: str = "",
    discard_reason: str = "",
    origin_key: str = "",
) -> dict:
    """Atomically update ``topic.json['branch']`` under the topic's lock."""
    if state not in BRANCH_STATES:
        raise ValueError("不支持的支线状态")
    path = topic_file(Path(state_dir), str(topic_id))
    meta: dict = {"state": state, "updated_at": float(now)}
    if mode in MERGE_MODES:
        meta["mode"] = mode
    if discard_reason:
        meta["discard_reason"] = cut(str(discard_reason).strip(), DISCARD_REASON_MAX)
    if origin_key:
        meta["origin_key"] = str(origin_key).strip()
    with resource_lock("topic-file", str(path)), LOCK:
        update_json(path, lambda cur: {**cur, "branch": meta}, ensure_ascii=False, indent=2)
    return meta
