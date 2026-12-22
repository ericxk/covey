"""Path-level and directory-level transparent routing into ``covey.core.state_adapter`` under ``mode="db"``.

In ``mode="file"`` (the default), every entry point returns immediately without performing any RPC so file-mode
behavior stays unchanged. In ``mode="db"``, only paths explicitly allowlisted by ``state_codecs`` are routed to the
24 SQLite tables; logs, history, library attachments, credentials, IPC, and ``proxy/`` config/contacts stay on disk.
"""
from __future__ import annotations

import functools
import itertools
import json
import os
from pathlib import Path
import time

from covey.core import state_adapter as adapter
from covey.core import state_codecs as codecs
from covey.core.state_codecs import DirRoute, RouteTarget
from covey.state import client


@functools.lru_cache(maxsize=16384)
def _state_levels(path: str) -> tuple[tuple[Path, str], ...]:
    """The folders up to 4 levels above ``path`` from which it is one of the allowlisted state files or folders
    (state_codecs), nearest first, each with ``path`` relative to it. The path's text alone decides, so it is kept: the
    pages ask of the same few thousand paths on every pass."""
    levels: list[tuple[Path, str]] = []
    parts: list[str] = []
    cursor = Path(path)
    for _ in range(4):
        parent = cursor.parent
        if parent == cursor:
            break
        parts.append(cursor.name)
        rel = "/".join(reversed(parts))
        if codecs.classify_state_relpath(rel) is not None or codecs.classify_state_dir(rel) is not None:
            levels.append((parent, rel))
        cursor = parent
    return tuple(levels)


def find_db_state_root(path: Path | str, read: bool = False) -> tuple[Path, str] | None:
    """Locate the enclosing ``state_dir`` running in ``mode="db"`` above ``path``: only a level from which ``path`` is one
    of the allowlisted state files or folders can be one (``_state_levels``), so no other level's ``state/mode.json`` is
    looked at. ``read``: only to read ``path``, so by state_adapter.recent_mode_of."""
    for state_dir, rel in _state_levels(os.fspath(path)):
        if adapter.recent_mode_of(state_dir) == "db" if read else adapter.is_db_mode(state_dir):
            return state_dir, rel
    return None


def route_path(path: Path | str, read: bool = False) -> tuple[Path, RouteTarget] | None:
    """Return ``(state_dir, RouteTarget)`` when ``path`` is an allowlisted DB-mode state file, else ``None``; ``read`` as
    ``find_db_state_root``."""
    found = find_db_state_root(path, read)
    if found is None:
        return None
    state_dir, rel_posix = found
    target = codecs.classify_state_relpath(rel_posix)
    return (state_dir, target) if target is not None else None


def route_directory(directory: Path | str, read: bool = False) -> tuple[Path, DirRoute] | None:
    """Return ``(state_dir, DirRoute)`` when ``directory`` is an allowlisted DB-mode state folder, else ``None``; ``read``
    as ``find_db_state_root``."""
    found = find_db_state_root(directory, read)
    if found is None:
        return None
    state_dir, rel_posix = found
    route = codecs.classify_state_dir(rel_posix)
    return (state_dir, route) if route is not None else None


def _find_record_binding_row(state_dir: Path, target: RouteTarget) -> dict | None:
    suffix = target.key
    stem = target.extra or suffix
    for candidate_eid in (stem, suffix):
        rows = adapter.query_channel_bindings(
            state_dir,
            {"binding_kind": target.sub_kind, "entity_type": "record", "entity_id": candidate_eid},
        )
        for row in rows:
            extra = json.loads(row.get("extra_json") or "{}")
            if isinstance(extra, dict) and extra.get("_binding_suffix") in (None, suffix):
                return row
    all_rows = adapter.query_channel_bindings(state_dir, {"binding_kind": target.sub_kind, "entity_type": "record"})
    for row in all_rows:
        extra = json.loads(row.get("extra_json") or "{}")
        if isinstance(extra, dict) and extra.get("_binding_suffix") == suffix:
            return row
    return None


def _read_pinned_topics(state_dir: Path, chat_suffix: str) -> dict | None:
    meta = adapter.kv_get(state_dir, "core", f"pinned-topics-meta:{chat_suffix}")
    chat_id = str(meta.get("chat_id") or chat_suffix) if isinstance(meta, dict) else chat_suffix
    rows = adapter.query_channel_bindings(state_dir, {"binding_kind": "pinned_topic", "chat_id": chat_id})
    if meta is None and not rows:
        return None
    doc = dict(meta) if isinstance(meta, dict) else {}
    pins = []
    for row in rows:
        extra = json.loads(row.get("extra_json") or "{}")
        if isinstance(extra, dict):
            pins.append(extra)
    doc["pins"] = pins
    return doc


def _write_pinned_topics(state_dir: Path, chat_suffix: str, doc: dict) -> None:
    chat_id = codecs.as_str(doc.get("chat_id"), chat_suffix) or chat_suffix
    meta = {k: v for k, v in doc.items() if k != "pins"}
    now = time.time()
    ops: list[dict] = [
        {
            "op": "upsert",
            "args": {
                "table": "kv_settings",
                "row": {
                    "namespace": "core",
                    "key": f"pinned-topics-meta:{chat_suffix}",
                    "value_json": codecs.compact_json(meta, sort_keys=True),
                    "schema_version": 1,
                    "revision": 1,
                    "updated_at": now,
                },
            },
        },
        {
            "op": "delete",
            "args": {
                "table": "channel_bindings",
                "where": {"binding_kind": "pinned_topic", "chat_id": chat_id},
                "quiet": True,
            },
        },
    ]
    pins = doc.get("pins") if isinstance(doc.get("pins"), list) else []
    for idx, pin in enumerate(pins):
        if not isinstance(pin, dict):
            continue
        ts = codecs.as_float(pin.get("at"), now)
        ops.append({
            "op": "channel_upsert",
            "args": {
                "row": {
                    "channel_id": "feishu",
                    "binding_kind": "pinned_topic",
                    "entity_type": "topic",
                    "entity_id": codecs.as_str(pin.get("topic_id"), f"pin-{idx}") or f"pin-{idx}",
                    "chat_id": chat_id,
                    "message_id": codecs.as_str(pin.get("message_id"), ""),
                    "state": codecs.as_str(pin.get("group"), ""),
                    "extra_json": codecs.compact_json(pin, sort_keys=True),
                    "created_at": ts,
                    "updated_at": ts,
                },
                "match_empty_msg": False,
                "replace_placeholder": False,
            },
        })
    for start in range(0, len(ops), 200):
        adapter.tx_batch(state_dir, ops[start : start + 200])


def _read_topic_links(state_dir: Path) -> dict | None:
    rows = adapter.query_channel_bindings(state_dir, {"binding_kind": "topic_link"})
    if not rows:
        return None
    out: dict = {}
    for row in rows:
        tid = str(row["entity_id"])
        extra = json.loads(row.get("extra_json") or "{}")
        if not isinstance(extra, dict):
            continue
        mid = str(row.get("message_id") or "")
        if "messages" in extra or not mid:
            out[tid] = extra
        else:
            entry = out.setdefault(tid, {"messages": {}})
            if not isinstance(entry.get("messages"), dict):
                entry["messages"] = {}
            entry["messages"][mid] = extra
    return out


def _write_topic_links(state_dir: Path, doc: dict) -> None:
    now = time.time()
    ops: list[dict] = [
        {"op": "delete", "args": {"table": "channel_bindings", "where": {"binding_kind": "topic_link"}, "quiet": True}}
    ]
    for tid, entry in doc.items():
        if not isinstance(tid, str) or not isinstance(entry, dict):
            continue
        messages = entry.get("messages")
        if isinstance(messages, dict) and messages:
            for mid, mrow in messages.items():
                if not isinstance(mrow, dict):
                    continue
                ts = codecs.as_float(mrow.get("at"), now)
                ops.append({
                    "op": "channel_upsert",
                    "args": {
                        "row": {
                            "channel_id": "feishu",
                            "binding_kind": "topic_link",
                            "entity_type": "topic",
                            "entity_id": tid,
                            "chat_id": "",
                            "thread_id": codecs.as_str(mrow.get("thread_id"), ""),
                            "message_id": str(mid),
                            "extra_json": codecs.compact_json(mrow, sort_keys=True),
                            "created_at": ts,
                            "updated_at": ts,
                        },
                        "match_empty_msg": False,
                        "replace_placeholder": False,
                    },
                })
        else:
            ops.append({
                "op": "channel_upsert",
                "args": {
                    "row": {
                        "channel_id": "feishu",
                        "binding_kind": "topic_link",
                        "entity_type": "topic",
                        "entity_id": tid,
                        "chat_id": "",
                        "thread_id": codecs.as_str(entry.get("thread_id"), ""),
                        "message_id": codecs.as_str(entry.get("message_id"), ""),
                        "extra_json": codecs.compact_json(entry, sort_keys=True),
                        "created_at": now,
                        "updated_at": now,
                    },
                    "match_empty_msg": False,
                    "replace_placeholder": False,
                },
            })
    for start in range(0, len(ops), 200):
        adapter.tx_batch(state_dir, ops[start : start + 200])


def _read_desk_state_doc(state_dir: Path) -> dict | None:
    rows = adapter.read_desk_all(state_dir)
    if not rows:
        return None
    return {"schema_version": 1, "topics": {str(r["topic_id"]): codecs.decode_desk_entry(r) for r in rows}}


def _write_desk_state_doc(state_dir: Path, doc: dict) -> None:
    topics = doc.get("topics") if isinstance(doc.get("topics"), dict) else {}
    existing = {str(r["topic_id"]): r for r in adapter.read_desk_all(state_dir)}
    now = time.time()
    ops: list[dict] = []
    for tid, entry in topics.items():
        if not isinstance(tid, str) or not isinstance(entry, dict):
            continue
        old = existing.get(tid)
        seen_at = float(old["seen_at"]) if old is not None else 0.0
        ops.append({"op": "upsert", "args": {"table": "topic_desk", "row": codecs.encode_desk_row(tid, entry, seen_at=seen_at, now=now)}})
    gone = [tid for tid, old in existing.items() if tid not in topics and not float(old.get("seen_at") or 0.0)]
    if gone:
        ops.append({"op": "delete", "args": {"table": "topic_desk", "where": {"topic_id": {"in": gone}}}})
    for start in range(0, len(ops), 200):
        adapter.tx_batch(state_dir, ops[start : start + 200])


def _write_topic_seen_doc(state_dir: Path, doc: dict) -> None:
    now = time.time()
    ops = [
        {"op": "topic_mark_seen", "args": {"topic_id": str(tid), "seen_at": float(ts), "now": now}}
        for tid, ts in doc.items()
        if isinstance(tid, str) and isinstance(ts, (int, float)) and not isinstance(ts, bool) and ts > 0
    ]
    for start in range(0, len(ops), 200):
        adapter.tx_batch(state_dir, ops[start : start + 200])


def _read_topic_pins_doc(state_dir: Path) -> dict | None:
    rows = adapter.read_topic_pins(state_dir)
    if not rows:
        return None
    chats: dict[str, dict[str, float]] = {}
    for row in rows:
        chats.setdefault(str(row["chat_id"]), {})[str(row["topic_id"])] = float(row["pinned_at"])
    return {"version": 1, "chats": chats}


def _write_topic_pins_doc(state_dir: Path, doc: dict) -> None:
    chats = doc.get("chats") if isinstance(doc.get("chats"), dict) else {}
    ops: list[dict] = [{"op": "delete", "args": {"table": "topic_pins", "where": {"chat_id": {"ne": ""}}, "quiet": True}}]
    for cid, topics in chats.items():
        if not isinstance(cid, str) or not isinstance(topics, dict):
            continue
        for tid, ts in topics.items():
            if isinstance(tid, str) and tid and isinstance(ts, (int, float)) and not isinstance(ts, bool) and ts > 0:
                ops.append({
                    "op": "upsert",
                    "args": {"table": "topic_pins", "row": {"chat_id": cid, "topic_id": tid, "pinned_at": float(ts), "revision": 1}},
                })
    for start in range(0, len(ops), 200):
        adapter.tx_batch(state_dir, ops[start : start + 200])


def _read_memory_review_doc(state_dir: Path) -> dict | None:
    rows = adapter.list_workflows(state_dir, "memory_review")
    if not rows:
        return None
    return {"version": 1, "items": [doc for _wf_id, doc in rows if isinstance(doc, dict)]}


def _write_memory_review_doc(state_dir: Path, doc: dict) -> None:
    items = doc.get("items") if isinstance(doc.get("items"), list) else []
    now = time.time()
    ops: list[dict] = [
        {"op": "delete", "args": {"table": "workflows", "where": {"kind": "memory_review"}, "quiet": True}}
    ]
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        wf_id = codecs.as_str(item.get("key"), f"review:{idx}") or f"review:{idx}"
        created = codecs.as_float(item.get("created_at"), now)
        updated = codecs.as_float(item.get("decided_at"), created)
        ops.append({
            "op": "upsert",
            "args": {
                "table": "workflows",
                "row": {
                    "kind": "memory_review",
                    "wf_id": wf_id,
                    "topic_id": "",
                    "job_key": "",
                    "state": codecs.as_str(item.get("state"), "open") or "open",
                    "payload_json": codecs.compact_json(item, sort_keys=True),
                    "revision": 1,
                    "created_at": created,
                    "updated_at": updated,
                },
            },
        })
    for start in range(0, len(ops), 200):
        adapter.tx_batch(state_dir, ops[start : start + 200])


def _read_project_library_doc(state_dir: Path, project_id: str) -> dict | None:
    rows = adapter.list_project_items(state_dir, project_id, "library")
    if not rows:
        return None
    return {"version": 1, "entries": [doc for _item_id, doc in rows]}


def _write_project_library_doc(state_dir: Path, project_id: str, doc: dict) -> None:
    entries = doc.get("entries") if isinstance(doc.get("entries"), list) else []
    now = time.time()
    ops: list[dict] = [
        {
            "op": "delete",
            "args": {"table": "project_items", "where": {"project_id": project_id, "kind": "library"}, "quiet": True},
        }
    ]
    for idx, entry in enumerate(entries):
        if not isinstance(entry, dict):
            continue
        item_id = codecs.as_str(entry.get("id"), f"lib{idx}") or f"lib{idx}"
        purged = codecs.as_float(entry.get("purged"), 0.0)
        ts = codecs.as_float(entry.get("at"), now)
        ops.append({
            "op": "upsert",
            "args": {
                "table": "project_items",
                "row": {
                    "project_id": project_id,
                    "kind": "library",
                    "item_id": item_id,
                    "status": "purged" if purged > 0 else "active",
                    "payload_json": codecs.compact_json(entry, sort_keys=True),
                    "revision": 1,
                    "created_at": ts,
                    "updated_at": ts,
                },
            },
        })
    for start in range(0, len(ops), 200):
        adapter.tx_batch(state_dir, ops[start : start + 200])


def _memory_entry_kind3(entry: dict, meta: dict, side: dict, source: str) -> tuple[str, str, str]:
    origin = str(entry.get("source") or "")
    owner = origin in ("owner", "owner_answer", "owner_fix") or meta.get("asserted_by") == "owner"
    if source == "topic":
        kind = "rule"
        said = "owner" if origin in ("", "owner") or owner else "summary"
    elif origin in ("owner_answer", "owner_fix"):
        kind, said = "decision", "owner"
    elif owner:
        kind = "decision" if meta.get("layer") == "decision" else "rule"
        said = "owner"
    elif entry.get("kind") in ("constraint", "decision") and (side.get("guard") or {}).get("kept"):
        kind, said = "rule", "summary"
    else:
        kind, said = "note", "summary"
    if entry.get("deleted"):
        status = "void"
    elif meta.get("valid") in ("done", "superseded"):
        status = "done" if kind == "decision" else "archived"
    else:
        status = "active"
    if side.get("kind") in ("rule", "decision", "note"):
        kind = str(side["kind"])
    if side.get("status") == "pending" and status == "active":
        status = "pending"
    elif side.get("status") in ("archived", "done") and status == "active":
        status = str(side["status"])
    return kind, said, status


def _read_memory_global_doc(state_dir: Path) -> dict | None:
    meta = adapter.kv_get(state_dir, "memory", "global_meta")
    rows = adapter.list_all(
        state_dir,
        "memories",
        where={"scope": "global"},
        order_by=["created_at ASC", "entry_id ASC"],
        columns="full",
    )
    if meta is None and not rows:
        return None
    entries: list[dict] = []
    for row in rows:
        parsed = json.loads(row.get("meta_json") or "{}")
        if not isinstance(parsed, dict):
            continue
        item = dict(parsed)
        if not item.get("id"):
            item["id"] = str(row["entry_id"]).removeprefix("global:")
        if row.get("short_code") and not item.get("code"):
            item["code"] = str(row["short_code"])
        entries.append(item)
    out = dict(meta) if isinstance(meta, dict) else {}
    out.setdefault("version", 1)
    out["entries"] = entries
    return out


def _write_memory_global_doc(state_dir: Path, doc: dict) -> None:
    entries = doc.get("entries") if isinstance(doc.get("entries"), list) else []
    meta_top = {k: v for k, v in doc.items() if k != "entries"}
    existing = {
        str(r["entry_id"]): r
        for r in adapter.list_memories(state_dir, where={"scope": "global"}, columns="full")
    }
    now = time.time()
    ops: list[dict] = [{
        "op": "upsert",
        "args": {
            "table": "kv_settings",
            "row": {
                "namespace": "memory",
                "key": "global_meta",
                "value_json": codecs.compact_json(meta_top, sort_keys=True),
                "schema_version": 1,
                "revision": 1,
                "updated_at": now,
            },
        },
    }]
    kept_ids: set[str] = set()
    for idx, entry in enumerate(entries):
        if not isinstance(entry, dict):
            continue
        gid = codecs.as_str(entry.get("id"), f"g{idx}")
        ref = gid if gid.startswith("global:") else f"global:{gid}"
        kept_ids.add(ref)
        old = existing.get(ref) or {}
        # A row there keeps its code: codes move between rows only through state_adapter.sync_memory_short_codes (one
        # unique index over them), and the doc still names the code of an entry moved away, which another row holds now.
        code = old.get("short_code") if old else (codecs.as_str(entry.get("code"), "") or None)
        kind_val = entry.get("kind") if entry.get("kind") in ("rule", "decision", "note") else "rule"
        status_val = entry.get("status") if entry.get("status") in ("active", "pending", "done", "archived", "void") else "active"
        by_val = entry.get("by") if entry.get("by") in ("owner", "lead", "butler", "learn", "import", "bridge", "web") else "owner"
        body_text = codecs.as_str(entry.get("text"), "")
        short_body = body_text if len(body_text) <= 40 else body_text[:39] + "…"
        title_text = codecs.as_str(entry.get("title"), "") or short_body
        created = codecs.as_float(entry.get("at"), now)
        updated = codecs.as_float(entry.get("edited_at"), codecs.as_float(entry.get("status_at"), created))
        ops.append({
            "op": "upsert",
            "args": {
                "table": "memories",
                "row": {
                    "entry_id": ref,
                    "short_code": code,
                    "scope": "global",
                    "scope_id": "",
                    "kind": kind_val,
                    "status": status_val,
                    "by_who": by_val,
                    "title": title_text,
                    "body": body_text,
                    "repos_json": codecs.compact_json(entry.get("repos") if isinstance(entry.get("repos"), list) else []),
                    "usage_count": codecs.as_int(old.get("usage_count"), 0),
                    "last_used_at": codecs.as_float(old.get("last_used_at"), 0.0),
                    "meta_json": codecs.compact_json(entry),
                    "revision": 1,
                    "created_at": created,
                    "updated_at": updated,
                },
            },
        })
    gone = [eid for eid in existing if eid not in kept_ids]
    if gone:
        ops.append({"op": "delete", "args": {"table": "memories", "where": {"entry_id": {"in": gone}}}})
    for start in range(0, len(ops), 200):
        adapter.tx_batch(state_dir, ops[start : start + 200])


def _read_scoped_memory_rows(state_dir: Path, scope: str, scope_id: str) -> list[tuple[dict, dict]]:
    rows = adapter.list_all(
        state_dir,
        "memories",
        where={"scope": scope, "scope_id": scope_id},
        order_by=["created_at ASC", "entry_id ASC"],
        columns="full",
    )
    out: list[tuple[dict, dict]] = []
    for row in rows:
        meta_obj = json.loads(row.get("meta_json") or "{}")
        if isinstance(meta_obj, dict) and isinstance(meta_obj.get("entry"), dict):
            out.append((row, meta_obj))
    return out


def _encode_scoped_memory_row(
    scope: str,
    scope_id: str,
    entry: dict,
    meta: dict,
    side: dict,
    old_row: dict | None = None,
    archived: bool = False,
) -> dict:
    raw_id = codecs.as_str(entry.get("id"), "")
    kind, said, status = _memory_entry_kind3(entry, meta, side, scope)
    if archived and status == "active":
        status = "done" if kind == "decision" else "archived"
    if scope == "project":
        prefix = "decision" if kind == "decision" and entry.get("source") in ("owner_answer", "owner_fix") else "project"
        default_by = "owner" if said == "owner" and entry.get("source") != "lead" else "lead"
        meta_obj = {"entry": entry, "sidecar": side, "meta": meta, "archived": archived}
    else:
        prefix = "topic"
        default_by = "owner" if said == "owner" else "bridge"
        meta_obj = {"entry": entry, "sidecar": side}
    ref = f"{prefix}:{scope_id}:{raw_id}"
    by_val = side.get("by") if side.get("by") in ("owner", "lead", "butler", "learn", "import", "bridge", "web") else default_by
    body_text = codecs.as_str(entry.get("text"), "")
    short_body = body_text if len(body_text) <= 40 else body_text[:39] + "…"
    title_text = codecs.as_str(side.get("title"), "") or short_body
    now = time.time()
    created = codecs.as_float(entry.get("at"), now)
    deleted = codecs.as_float(entry.get("deleted"), 0.0)
    archived_at = codecs.as_float(entry.get("archived"), 0.0)
    fallback_upd = deleted if deleted > 0 else (archived_at if archived_at > 0 else created)
    updated = codecs.as_float(side.get("edited_at"), fallback_upd)
    prev = old_row or {}
    return {
        "entry_id": ref,
        "short_code": prev.get("short_code"),
        "scope": scope,
        "scope_id": scope_id,
        "kind": kind,
        "status": status,
        "by_who": by_val,
        "title": title_text,
        "body": body_text,
        "repos_json": codecs.compact_json(side.get("repos") if isinstance(side.get("repos"), list) else []),
        "usage_count": codecs.as_int(prev.get("usage_count"), 0),
        "last_used_at": codecs.as_float(prev.get("last_used_at"), 0.0),
        "meta_json": codecs.compact_json(meta_obj),
        "revision": 1,
        "created_at": created,
        "updated_at": updated,
    }


def _read_project_memory_doc(state_dir: Path, project_id: str) -> dict | None:
    styles = adapter.read_project_style_rows(state_dir, project_id)
    pairs = _read_scoped_memory_rows(state_dir, "project", project_id)
    live_entries = [meta_obj["entry"] for _row, meta_obj in pairs if not meta_obj.get("archived")]
    merged = [*live_entries, *styles]
    if not merged:
        return None
    merged.sort(key=lambda item: codecs.as_float(item.get("at"), 0.0))
    return {"schema_version": 1, "entries": merged}


def _read_project_memory_meta_doc(state_dir: Path, project_id: str) -> dict | None:
    pairs = _read_scoped_memory_rows(state_dir, "project", project_id)
    out: dict[str, dict] = {}
    for _row, meta_obj in pairs:
        if meta_obj.get("archived"):
            continue
        raw_id = codecs.as_str(meta_obj["entry"].get("id"), "")
        meta = meta_obj.get("meta")
        if raw_id and isinstance(meta, dict) and meta:
            out[raw_id] = meta
    pending = adapter.kv_get(state_dir, "memory", f"project-meta-pending:{project_id}")
    if isinstance(pending, dict):
        for k, v in pending.items():
            if isinstance(k, str) and isinstance(v, dict) and v and k not in out:
                out[k] = v
    return {"schema_version": 1, "entries": out} if out else None


def _write_project_memory_meta_doc(state_dir: Path, project_id: str, doc: dict) -> None:
    wanted = doc.get("entries") if isinstance(doc.get("entries"), dict) else {}
    pairs = _read_scoped_memory_rows(state_dir, "project", project_id)
    existing_ids: set[str] = set()
    ops: list[dict] = []
    for row, meta_obj in pairs:
        if meta_obj.get("archived"):
            continue
        raw_id = codecs.as_str(meta_obj["entry"].get("id"), "")
        existing_ids.add(raw_id)
        new_meta = wanted.get(raw_id) if isinstance(wanted.get(raw_id), dict) else {}
        if new_meta == (meta_obj.get("meta") or {}):
            continue
        side = meta_obj.get("sidecar") if isinstance(meta_obj.get("sidecar"), dict) else {}
        encoded = _encode_scoped_memory_row("project", project_id, meta_obj["entry"], new_meta, side, old_row=row)
        ops.append({"op": "upsert", "args": {"table": "memories", "row": encoded}})
    pending = {k: v for k, v in wanted.items() if isinstance(k, str) and isinstance(v, dict) and v and k not in existing_ids}
    if pending:
        adapter.kv_put(state_dir, "memory", f"project-meta-pending:{project_id}", pending, quiet=True)
    else:
        adapter.kv_delete(state_dir, "memory", f"project-meta-pending:{project_id}", quiet=True)
    for start in range(0, len(ops), 200):
        adapter.tx_batch(state_dir, ops[start : start + 200])


def _write_project_memory_doc(state_dir: Path, project_id: str, doc: dict) -> None:
    entries = doc.get("entries") if isinstance(doc.get("entries"), list) else []
    styles = [dict(e) for e in entries if isinstance(e, dict) and e.get("kind") == "style"]
    non_styles = [dict(e) for e in entries if isinstance(e, dict) and e.get("kind") != "style"]
    if styles != adapter.read_project_style_rows(state_dir, project_id):
        adapter.write_project_style_rows(state_dir, project_id, styles)
    pairs = _read_scoped_memory_rows(state_dir, "project", project_id)
    by_raw: dict[str, tuple[dict, dict]] = {}
    for row, meta_obj in pairs:
        if not meta_obj.get("archived"):
            by_raw[codecs.as_str(meta_obj["entry"].get("id"), "")] = (row, meta_obj)
    pending = adapter.kv_get(state_dir, "memory", f"project-meta-pending:{project_id}")
    pending_map = pending if isinstance(pending, dict) else {}
    ops: list[dict] = []
    kept_entry_ids: set[str] = set()
    for entry in non_styles:
        raw_id = codecs.as_str(entry.get("id"), "")
        if not raw_id:
            continue
        old_pair = by_raw.get(raw_id)
        old_row = old_pair[0] if old_pair else None
        old_obj = old_pair[1] if old_pair else {}
        meta = pending_map.get(raw_id) if isinstance(pending_map.get(raw_id), dict) else (
            old_obj.get("meta") if isinstance(old_obj.get("meta"), dict) else {}
        )
        side = old_obj.get("sidecar") if isinstance(old_obj.get("sidecar"), dict) else {}
        if side.get("mirror_of"):
            continue
        encoded = _encode_scoped_memory_row("project", project_id, entry, meta, side, old_row=old_row)
        kept_entry_ids.add(encoded["entry_id"])
        ops.append({"op": "upsert", "args": {"table": "memories", "row": encoded}})
    gone = [row["entry_id"] for row, meta_obj in pairs if not meta_obj.get("archived") and row["entry_id"] not in kept_entry_ids]
    if gone:
        ops.append({"op": "delete", "args": {"table": "memories", "where": {"entry_id": {"in": gone}}}})
    for start in range(0, len(ops), 200):
        adapter.tx_batch(state_dir, ops[start : start + 200])
    if pending_map:
        adapter.kv_delete(state_dir, "memory", f"project-meta-pending:{project_id}", quiet=True)


def _read_project_memory_archive_doc(state_dir: Path, project_id: str) -> dict | None:
    rows = adapter.list_project_items(state_dir, project_id, "memory_archive")
    if not rows:
        return None
    return {"schema_version": 1, "entries": [doc for _item_id, doc in rows]}


def _write_project_memory_archive_doc(state_dir: Path, project_id: str, doc: dict) -> None:
    entries = doc.get("entries") if isinstance(doc.get("entries"), list) else []
    now = time.time()
    existing_mem = {
        str(r["entry_id"]): r
        for r in adapter.list_memories(state_dir, where={"scope": "project", "scope_id": project_id}, columns="full")
    }
    ops: list[dict] = [{
        "op": "delete",
        "args": {"table": "project_items", "where": {"project_id": project_id, "kind": "memory_archive"}, "quiet": True},
    }]
    for idx, entry in enumerate(entries):
        if not isinstance(entry, dict):
            continue
        raw_id = codecs.as_str(entry.get("id"), str(idx))
        aid = f"{idx:06d}:{raw_id}"
        aat = codecs.as_float(entry.get("archived"), now)
        ops.append({
            "op": "upsert",
            "args": {
                "table": "project_items",
                "row": {
                    "project_id": project_id,
                    "kind": "memory_archive",
                    "item_id": aid,
                    "status": "archived",
                    "payload_json": codecs.compact_json(entry, sort_keys=True),
                    "revision": 1,
                    "created_at": aat,
                    "updated_at": aat,
                },
            },
        })
        if entry.get("kind") != "style":
            meta_inner = entry.get("meta") if isinstance(entry.get("meta"), dict) else {}
            ref_prefix = ("decision" if entry.get("kind") == "decision"
                          and entry.get("source") in ("owner_answer", "owner_fix") else "project")
            old_row = existing_mem.get(f"{ref_prefix}:{project_id}:{raw_id}")
            encoded = _encode_scoped_memory_row("project", project_id, entry, meta_inner, {}, old_row=old_row, archived=True)
            ops.append({"op": "upsert", "args": {"table": "memories", "row": encoded}})
    for start in range(0, len(ops), 200):
        adapter.tx_batch(state_dir, ops[start : start + 200])


def _read_topic_memory_doc(state_dir: Path, topic_id: str) -> dict | None:
    pairs = _read_scoped_memory_rows(state_dir, "topic", topic_id)
    if not pairs:
        return None
    entries = [meta_obj["entry"] for _row, meta_obj in pairs]
    entries.sort(key=lambda item: codecs.as_float(item.get("at"), 0.0))
    return {"schema_version": 1, "entries": entries}


def _write_topic_memory_doc(state_dir: Path, topic_id: str, doc: dict) -> None:
    entries = doc.get("entries") if isinstance(doc.get("entries"), list) else []
    pairs = _read_scoped_memory_rows(state_dir, "topic", topic_id)
    by_raw = {codecs.as_str(meta_obj["entry"].get("id"), ""): (row, meta_obj) for row, meta_obj in pairs}
    ops: list[dict] = []
    kept_entry_ids: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        raw_id = codecs.as_str(entry.get("id"), "")
        if not raw_id:
            continue
        old_pair = by_raw.get(raw_id)
        old_row = old_pair[0] if old_pair else None
        side = (old_pair[1].get("sidecar") if old_pair and isinstance(old_pair[1].get("sidecar"), dict) else {})
        encoded = _encode_scoped_memory_row("topic", topic_id, entry, {}, side, old_row=old_row)
        kept_entry_ids.add(encoded["entry_id"])
        ops.append({"op": "upsert", "args": {"table": "memories", "row": encoded}})
    gone = [row["entry_id"] for row, _meta in pairs if row["entry_id"] not in kept_entry_ids]
    if gone:
        ops.append({"op": "delete", "args": {"table": "memories", "where": {"entry_id": {"in": gone}}}})
    for start in range(0, len(ops), 200):
        adapter.tx_batch(state_dir, ops[start : start + 200])


def _read_memory_sidecar_doc(state_dir: Path, scope: str, scope_id: str) -> dict | None:
    pairs = _read_scoped_memory_rows(state_dir, scope, scope_id)
    out: dict[str, dict] = {}
    for _row, meta_obj in pairs:
        raw_id = codecs.as_str(meta_obj["entry"].get("id"), "")
        side = meta_obj.get("sidecar")
        if raw_id and isinstance(side, dict) and side:
            out[raw_id] = side
    return {"version": 1, "entries": out} if out else None


def _write_memory_sidecar_doc(state_dir: Path, scope: str, scope_id: str, doc: dict) -> None:
    wanted = doc.get("entries") if isinstance(doc.get("entries"), dict) else {}
    pairs = _read_scoped_memory_rows(state_dir, scope, scope_id)
    ops: list[dict] = []
    for row, meta_obj in pairs:
        raw_id = codecs.as_str(meta_obj["entry"].get("id"), "")
        new_side = wanted.get(raw_id) if isinstance(wanted.get(raw_id), dict) else {}
        if new_side == (meta_obj.get("sidecar") or {}):
            continue
        meta = meta_obj.get("meta") if isinstance(meta_obj.get("meta"), dict) else {}
        encoded = _encode_scoped_memory_row(
            scope,
            scope_id,
            meta_obj["entry"],
            meta,
            new_side,
            old_row=row,
            archived=bool(meta_obj.get("archived")),
        )
        ops.append({"op": "upsert", "args": {"table": "memories", "row": encoded}})
    for start in range(0, len(ops), 200):
        adapter.tx_batch(state_dir, ops[start : start + 200])


def _read_target(state_dir: Path, target: codecs.RouteTarget):
    rk = target.route_kind
    if rk == "kv":
        return adapter.kv_get(state_dir, target.sub_kind, target.key)
    if rk == "topic":
        return adapter.read_topic(state_dir, target.key)
    if rk == "topic_gist":
        return adapter.read_topic_gist(state_dir, target.key)
    if rk == "topic_group_context":
        return adapter.read_topic_group_context(state_dir, target.key)
    if rk == "topic_counter":
        entries = adapter.meta_get(state_dir, ["next_topic_number"])
        raw = entries.get("next_topic_number")
        return {"next": int(raw)} if raw and raw.isdigit() else None
    if rk == "topic_alias":
        row = adapter.read_topic_alias(state_dir, target.key)
        if row is None:
            return None
        out = {"topic_id": row["topic_id"]}
        if row.get("chat_id"):
            out["chat_id"] = row["chat_id"]
        if row.get("identifier"):
            out["identifier"] = row["identifier"]
        if row.get("routes_to"):
            out["routes_to"] = row["routes_to"]
        return out
    if rk == "turn":
        return adapter.read_turn(state_dir, target.key, archived_month=target.extra)
    if rk == "queued_turn":
        doc = adapter.read_turn(state_dir, target.key)
        if doc is None:
            return None
        env = doc.get("_queued_envelope")
        return env if isinstance(env, dict) else None
    if rk == "question":
        return adapter.read_question(state_dir, target.key)
    if rk == "checkpoint":
        return adapter.read_checkpoint(state_dir, target.key)
    if rk == "verified_result":
        raw = adapter.read_verified_result(state_dir, target.sub_kind, target.key)
        return json.loads(raw) if raw is not None else None
    if rk == "interaction":
        return adapter.read_interaction(state_dir, target.sub_kind, target.key)
    if rk == "timer":
        return adapter.read_timer(state_dir, target.sub_kind, target.key)
    if rk == "workflow":
        return adapter.read_workflow(state_dir, target.sub_kind, target.key)
    if rk == "runtime":
        return adapter.read_runtime(state_dir, target.sub_kind, target.key)
    if rk == "runtime_jsonl":
        return _read_jsonl_rows(state_dir, target)
    if rk == "record_binding":
        row = _find_record_binding_row(state_dir, target)
        return codecs.decode_record_binding_row(row) if row is not None else None
    if rk == "project":
        return adapter.read_project(state_dir, target.key)
    if rk == "project_item":
        return adapter.read_project_item(state_dir, target.extra, target.sub_kind, target.key)
    if rk == "project_library":
        return _read_project_library_doc(state_dir, target.key)
    if rk == "client_op":
        row = adapter.read_client_op(state_dir, target.sub_kind, target.key)
        return json.loads(row["result_json"] or "{}") if row is not None else None
    if rk == "desk_state":
        return _read_desk_state_doc(state_dir)
    if rk == "topic_seen":
        rows = adapter.read_desk_all(state_dir)
        seen = {str(r["topic_id"]): float(r["seen_at"]) for r in rows if float(r.get("seen_at") or 0.0) > 0}
        return seen if seen else None
    if rk == "topic_pins":
        return _read_topic_pins_doc(state_dir)
    if rk == "pinned_topics":
        return _read_pinned_topics(state_dir, target.key)
    if rk == "topic_links":
        return _read_topic_links(state_dir)
    if rk == "memory_codes":
        doc = adapter.read_memory_codes_doc(state_dir)
        return doc if (doc["codes"] or doc["aliases"]) else None
    if rk == "memory_review":
        return _read_memory_review_doc(state_dir)
    if rk == "memory_global":
        return _read_memory_global_doc(state_dir)
    if rk == "project_memory":
        return _read_project_memory_doc(state_dir, target.key)
    if rk == "project_memory_meta":
        return _read_project_memory_meta_doc(state_dir, target.key)
    if rk == "project_memory_archive":
        return _read_project_memory_archive_doc(state_dir, target.key)
    if rk == "topic_memory":
        return _read_topic_memory_doc(state_dir, target.key)
    if rk == "memory_sidecar":
        return _read_memory_sidecar_doc(state_dir, target.sub_kind, target.key)
    if rk == "meta_raw":
        raw = adapter.meta_get(state_dir, [target.key]).get(target.key)
        return json.loads(raw) if raw else None
    return None


def _appended_rows(target: RouteTarget) -> dict:
    """The rows ``append_jsonl`` wrote for a DB-kept ``*.jsonl``: item_key ``<key>#<item>``."""
    return {"kind": target.sub_kind, "item_key": {"prefix": f"{target.key}#"}}


JSONL_READ_TRIES = 5  # Reads of a DB-kept *.jsonl a whole-file write went through, before the read gives up.


def _read_jsonl_rows(state_dir: Path, target: RouteTarget) -> list | None:
    """The lines of a DB-kept ``*.jsonl``: the array stored whole under its key (the import, a whole-file write), then the
    rows ``append_jsonl`` wrote one each, in item order. None when there are neither. Two reads, so the whole row's
    revision is read again after the appended rows: a whole-file write between them (it drops the appended rows and bumps
    that revision) would leave the old array without the rows it took in, and both are read again then. BlockingIOError
    (an OSError, as a file that would not read) when writes keep coming."""
    key = {"table": "accounts_runtime", "key": {"kind": target.sub_kind, "item_key": target.key}}

    def stamp(res):
        return res["row"]["revision"] if res.get("found") else None
    for _ in range(JSONL_READ_TRIES):
        whole = adapter.call(state_dir, "table.get", key)
        appended = adapter.list_runtime(state_dir, target.sub_kind, prefix=f"{target.key}#")
        if stamp(adapter.call(state_dir, "table.get", key)) == stamp(whole):
            break
    else:
        raise BlockingIOError(f"{target.key}: rewritten whole while it was read")
    value = codecs.decode_runtime_row(whole["row"]) if whole.get("found") else None
    if value is None and not appended:
        return None
    rows = [] if value is None else value if isinstance(value, list) else [value]
    return rows + [item for _item_key, item in sorted(appended, key=lambda pair: pair[0])]


def _replace_jsonl_rows(state_dir: Path, target: RouteTarget, rows) -> None:
    """A whole-file write of a DB-kept ``*.jsonl``: its appended rows dropped and the array stored, in one transaction."""
    adapter.tx_batch(state_dir, [
        {"op": "delete", "args": {"table": "accounts_runtime", "where": _appended_rows(target)}},
        {"op": "upsert", "args": {"table": "accounts_runtime",
                                  "row": codecs.encode_runtime_row(target.sub_kind, target.key, rows)}},
    ])


def _write_verified_result_raw(state_dir: Path, target: RouteTarget, raw_text: str) -> None:
    parsed = json.loads(raw_text)
    if not isinstance(parsed, dict):
        parsed = {}
    scope = parsed.get("scope") if isinstance(parsed.get("scope"), dict) else {}
    job_key = codecs.as_str(scope.get("job_key"), "")
    run_id = codecs.as_str(parsed.get("run_id"), "") or codecs.as_str(scope.get("run_id"), "")
    gen = max(1, codecs.as_int(parsed.get("generation"), 1))
    state_val = codecs.as_str(parsed.get("state"), "index" if target.sub_kind == "index" else "")
    adapter.write_verified_result(
        state_dir,
        target.sub_kind,
        target.key,
        raw_text,
        job_key=job_key,
        run_id=run_id,
        generation=gen,
        state=state_val,
    )


TURN_TRIES = 5  # Reads of a turns row its job record's writer changed meanwhile, before a queued copy's write gives up.


def _rewrite_turn(state_dir: Path, key: str, change) -> None:
    """Write ``change(the turns row of key as a record, or None)`` (None: write nothing) back over the row it read, only
    if no one wrote it meanwhile. In DB mode queued/<key>.json and jobs/<key>.json are that one row, and the record's
    writers (core/jobs.py upsert_job_record, under the record lock this module cannot take: core/locks.py imports it)
    may change it between this read and write; a runner's "running" must not go back to "queued". So the write names
    the revision it read, and is done again on what is there when that changed. BlockingIOError (an OSError: a queued
    file that could not be written) when the row keeps changing."""
    for _ in range(TURN_TRIES):
        row = adapter.read_turn_row(state_dir, key)
        existing = None if row is None else codecs.decode_turn_row(state_dir, row)
        doc = change(existing)
        if doc is None:
            return
        try:  # An archived turn stays archived: its month is the row's, not the record's.
            adapter.upsert_turn(state_dir, key, doc, archived_month=str(row.get("archived_month") or "") if row else "",
                                preserve_updated_at=existing is not None, quiet=existing is not None,
                                preserve_queued_envelope=False,
                                expect_rev=int(existing["revision"]) if existing is not None else 0)
            return
        except client.Refused as exc:
            if exc.code != "conflict" or "expected" not in (exc.detail or {}):
                raise
    raise BlockingIOError(f"turn {key}: its record kept changing while its queued copy was written")


def _write_target(state_dir: Path, target: RouteTarget, value) -> None:
    rk = target.route_kind
    if rk == "kv":
        adapter.kv_put(state_dir, target.sub_kind, target.key, value)
        return
    if rk == "topic":
        adapter.write_topic(state_dir, target.key, value if isinstance(value, dict) else {})
        return
    if rk == "topic_gist":
        adapter.write_topic_gist(state_dir, target.key, value if isinstance(value, dict) else {})
        return
    if rk == "topic_group_context":
        adapter.write_topic_group_context(state_dir, target.key, value if isinstance(value, dict) else {})
        return
    if rk == "topic_counter":
        # A number once given is never given again: a counter file written back only lifts the floor.
        nxt = max(1, codecs.as_int(value.get("next") if isinstance(value, dict) else value, 1))
        adapter.call(state_dir, "meta.raise_seq", {"key": "next_topic_number", "at_least": nxt})
        return
    if rk == "topic_alias":
        doc = value if isinstance(value, dict) else {}
        adapter.upsert_topic_alias(
            state_dir,
            target.key,
            codecs.as_str(doc.get("topic_id"), ""),
            chat_id=codecs.as_str(doc.get("chat_id"), ""),
            identifier=codecs.as_str(doc.get("identifier"), ""),
            routes_to=codecs.as_str(doc.get("routes_to"), ""),
        )
        return
    if rk == "turn":
        adapter.upsert_turn(state_dir, target.key, value if isinstance(value, dict) else {}, archived_month=target.extra)
        return
    if rk == "queued_turn":
        def queued(existing):
            if existing is not None:
                return {**existing, "_queued_envelope": value}
            if isinstance(value, dict) and isinstance(value.get("job"), dict):
                fields = dict(value["job"].get("fields") or {})
                fields.setdefault("key", target.key)
            else:
                fields = dict(value) if isinstance(value, dict) else {}
            fields.setdefault("status", "queued")
            return {**fields, "_queued_envelope": value if isinstance(value, dict) else {}}
        _rewrite_turn(state_dir, target.key, queued)
        return
    if rk == "question":
        adapter.upsert_question(state_dir, target.key, value if isinstance(value, dict) else {})
        return
    if rk == "checkpoint":
        adapter.write_checkpoint(state_dir, target.key, value if isinstance(value, dict) else {})
        return
    if rk == "verified_result":
        raw_text = json.dumps(value, ensure_ascii=False, indent=2)
        _write_verified_result_raw(state_dir, target, raw_text)
        return
    if rk == "interaction":
        adapter.upsert_interaction(state_dir, target.sub_kind, target.key, value if isinstance(value, dict) else {})
        return
    if rk == "timer":
        adapter.upsert_timer(state_dir, target.sub_kind, target.key, value if isinstance(value, dict) else {})
        return
    if rk == "workflow":
        adapter.upsert_workflow(state_dir, target.sub_kind, target.key, value, topic_id=target.extra)
        return
    if rk == "runtime":
        adapter.upsert_runtime(state_dir, target.sub_kind, target.key, value)
        return
    if rk == "runtime_jsonl":
        _replace_jsonl_rows(state_dir, target, value)
        return
    if rk == "record_binding":
        doc = value if isinstance(value, dict) else {}
        row = codecs.encode_record_binding_row(target.sub_kind, target.key, doc)
        existing = _find_record_binding_row(state_dir, target)
        if existing is not None:
            row["id"] = int(existing["id"])
        adapter.upsert_channel_binding(state_dir, row, card_seq=codecs.extract_card_seq(doc))
        return
    if rk == "project":
        adapter.upsert_project(state_dir, target.key, value if isinstance(value, dict) else {})
        return
    if rk == "project_item":
        adapter.upsert_project_item(state_dir, target.extra, target.sub_kind, target.key, value if isinstance(value, dict) else {})
        return
    if rk == "project_library":
        _write_project_library_doc(state_dir, target.key, value if isinstance(value, dict) else {})
        return
    if rk == "client_op":
        doc = value if isinstance(value, dict) else {}
        ttl = 0.0
        for _folder, (scope, default_ttl) in codecs.CLIENT_OP_DIRS.items():
            if scope == target.sub_kind:
                ttl = default_ttl
                break
        now = time.time()
        exp = (now + ttl) if ttl > 0 else 0.0
        adapter.finish_client_op(
            state_dir,
            target.sub_kind,
            target.key,
            status=codecs.client_op_status(doc),
            fate=codecs.as_str(doc.get("fate"), ""),
            result_rev=codecs.as_int(doc.get("result_rev"), 0),
            result_seq=codecs.as_int(doc.get("result_seq"), 0),
            result_json=codecs.compact_json(doc, sort_keys=True),
            expires_at=exp,
        )
        return
    if rk == "desk_state":
        _write_desk_state_doc(state_dir, value if isinstance(value, dict) else {})
        return
    if rk == "topic_seen":
        _write_topic_seen_doc(state_dir, value if isinstance(value, dict) else {})
        return
    if rk == "topic_pins":
        _write_topic_pins_doc(state_dir, value if isinstance(value, dict) else {})
        return
    if rk == "pinned_topics":
        _write_pinned_topics(state_dir, target.key, value if isinstance(value, dict) else {})
        return
    if rk == "topic_links":
        _write_topic_links(state_dir, value if isinstance(value, dict) else {})
        return
    if rk == "memory_codes":
        adapter.write_memory_codes_doc(state_dir, value if isinstance(value, dict) else {})
        return
    if rk == "memory_review":
        _write_memory_review_doc(state_dir, value if isinstance(value, dict) else {})
        return
    if rk == "memory_global":
        _write_memory_global_doc(state_dir, value if isinstance(value, dict) else {})
        return
    if rk == "project_memory":
        _write_project_memory_doc(state_dir, target.key, value if isinstance(value, dict) else {})
        return
    if rk == "project_memory_meta":
        _write_project_memory_meta_doc(state_dir, target.key, value if isinstance(value, dict) else {})
        return
    if rk == "project_memory_archive":
        _write_project_memory_archive_doc(state_dir, target.key, value if isinstance(value, dict) else {})
        return
    if rk == "topic_memory":
        _write_topic_memory_doc(state_dir, target.key, value if isinstance(value, dict) else {})
        return
    if rk == "memory_sidecar":
        _write_memory_sidecar_doc(state_dir, target.sub_kind, target.key, value if isinstance(value, dict) else {})
        return
    if rk == "meta_raw":
        adapter.meta_put(state_dir, {target.key: json.dumps(value, ensure_ascii=False, indent=2)})


def read_routed_json(path: Path | str) -> tuple[bool, object]:
    """Read an allowlisted DB-mode state file as decoded JSON. Raises ``FileNotFoundError`` when absent."""
    routed = route_path(path, read=True)
    if routed is None:
        return False, None
    state_dir, target = routed
    value = _read_target(state_dir, target)
    if value is None:
        raise FileNotFoundError(str(path))
    return True, value


def write_routed_json(path: Path | str, value) -> bool:
    """Write ``value`` into SQLite when ``path`` is an allowlisted DB-mode state file."""
    routed = route_path(path)
    if routed is None:
        return False
    state_dir, target = routed
    _write_target(state_dir, target, value)
    return True


def read_routed_text(path: Path | str) -> tuple[bool, str]:
    """Read raw text for allowlisted DB-mode state files (verbatim for ``verified_results``)."""
    routed = route_path(path, read=True)
    if routed is None:
        return False, ""
    state_dir, target = routed
    if target.route_kind == "verified_result":
        raw = adapter.read_verified_result(state_dir, target.sub_kind, target.key)
        if raw is None:
            raise FileNotFoundError(str(path))
        return True, raw
    if target.route_kind == "runtime_jsonl":
        rows = _read_jsonl_rows(state_dir, target)
        if rows is None:
            raise FileNotFoundError(str(path))
        return True, "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in rows)
    value = _read_target(state_dir, target)
    if value is None:
        raise FileNotFoundError(str(path))
    return True, json.dumps(value, ensure_ascii=False)


def write_routed_text(path: Path | str, text: str) -> bool:
    """Write raw text into SQLite for allowlisted DB-mode state files (verbatim for ``verified_results``)."""
    routed = route_path(path)
    if routed is None:
        return False
    state_dir, target = routed
    if target.route_kind == "verified_result":
        _write_verified_result_raw(state_dir, target, text)
        return True
    if target.route_kind == "runtime_jsonl":
        _replace_jsonl_rows(state_dir, target, [json.loads(line) for line in text.splitlines() if line.strip()])
        return True
    _write_target(state_dir, target, json.loads(text))
    return True


def delete_routed_path(path: Path | str) -> bool:
    """Delete an allowlisted DB-mode state record; returns True when routed to DB."""
    routed = route_path(path)
    if routed is None:
        return False
    state_dir, target = routed
    rk = target.route_kind
    if rk == "kv":
        adapter.kv_delete(state_dir, target.sub_kind, target.key)
    elif rk == "topic_alias":
        adapter.delete_topic_alias(state_dir, target.key)
    elif rk == "turn":
        adapter.delete_turn(state_dir, target.key)
    elif rk == "queued_turn":
        _rewrite_turn(state_dir, target.key, lambda existing: (
            {k: v for k, v in existing.items() if k != "_queued_envelope"}
            if existing is not None and "_queued_envelope" in existing else None))
    elif rk == "question":
        adapter.delete_question(state_dir, target.key)
    elif rk == "checkpoint":
        adapter.delete_checkpoint(state_dir, target.key)
    elif rk == "interaction":
        adapter.delete_interaction(state_dir, target.sub_kind, target.key)
    elif rk == "timer":
        adapter.delete_timer(state_dir, target.sub_kind, target.key)
    elif rk == "workflow":
        adapter.delete_workflow(state_dir, target.sub_kind, target.key)
    elif rk == "runtime":
        adapter.delete_runtime(state_dir, target.sub_kind, target.key)
    elif rk == "runtime_jsonl":
        adapter.tx_batch(state_dir, [
            {"op": "delete", "args": {"table": "accounts_runtime", "key": {"kind": target.sub_kind, "item_key": target.key}}},
            {"op": "delete", "args": {"table": "accounts_runtime", "where": _appended_rows(target)}},
        ])
    elif rk == "record_binding":
        existing = _find_record_binding_row(state_dir, target)
        if existing is not None:
            adapter.delete_channel_bindings(state_dir, {"id": int(existing["id"])})
    elif rk == "project_item":
        adapter.delete_project_item(state_dir, target.extra, target.sub_kind, target.key)
    elif rk == "client_op":
        adapter.delete_client_op(state_dir, target.sub_kind, target.key)
    elif rk == "topic":
        adapter.call(state_dir, "table.delete", {"table": "topics", "key": {"topic_id": target.key}})
    elif rk == "project":
        adapter.call(state_dir, "table.delete", {"table": "projects", "key": {"project_id": target.key}})
    elif rk == "verified_result":
        adapter.call(state_dir, "table.delete", {"table": "verified_results",
                                                 "key": {"record_kind": target.sub_kind, "lookup_key": target.key}})
    else:
        # The rest are a part of a shared row or document (a topic's gist, the desk, the memory files, a counter): there is
        # no row of their own to drop, and answering as if there were would leave what the caller believes gone.
        raise ValueError(f"{path}: DB mode keeps this {rk} inside a shared record; it cannot be deleted as a file")
    return True


def routed_path_exists(path: Path | str, read: bool = False) -> bool | None:
    """Return ``True``/``False`` when ``path`` is an allowlisted DB-mode file, else ``None``.

    ``read``: this is a read on a hot path inside ``file_cache.reading()``, so the storage mode may be taken from the
    short-lived read cache instead of statting ``mode.json`` every call. A write or a write based on a read passes
    ``read=False`` (or runs under ``file_cache.bypass()``), which always asks the disk."""
    routed = route_path(path, read=read)
    if routed is None:
        return None
    state_dir, target = routed
    if target.route_kind == "topic":
        return adapter.topic_exists(state_dir, target.key)
    return _read_target(state_dir, target) is not None


def claim_routed_once(folder: Path | str, name: str, content: bytes | str | None = None) -> tuple[bool, bool]:
    """Route ``claim_once`` for ``inbound-messages`` / ``stranger-replies`` / ``delivery-receipts`` into ``client_ops``."""
    routed = route_directory(folder)
    if routed is None:
        return False, False
    state_dir, route = routed
    if route.route_kind != "client_ops":
        return False, False
    stem = name[:-5] if name.endswith(".json") else name
    ttl = 0.0
    for _dir, (scope, default_ttl) in codecs.CLIENT_OP_DIRS.items():
        if scope == route.sub_kind:
            ttl = default_ttl
            break
    result_json = "{}"
    if content is not None:
        raw = content.decode("utf-8", errors="replace") if isinstance(content, (bytes, bytearray)) else str(content)
        try:
            parsed = json.loads(raw)
            result_json = codecs.compact_json(parsed, sort_keys=True)
        except ValueError:
            result_json = codecs.compact_json({"raw": raw})
    now = time.time()
    holder_pid, holder_start, holder_boot = adapter.holder_identity()
    res = adapter.claim_client_op(
        state_dir,
        route.sub_kind,
        stem,
        holder_pid=holder_pid,
        holder_start=holder_start,
        holder_boot=holder_boot,
        result_json=result_json,
        expires_at=(now + ttl) if ttl > 0 else 0.0,
    )
    return True, bool(res.get("claimed"))


# Columns kept as text whose records hold a typed JSON value: 1042 and "1042" are two request ids. The text column
# narrows the query; the decoded record is then compared with its type (_matches_post).
_TYPED_TEXT_FILTERS = frozenset({"request_id"})


def _sql_filters(col_map: dict[str, str], filters: dict | None) -> tuple[dict, dict]:
    sql_where: dict = {}
    post_filters: dict = {}
    if not filters:
        return sql_where, post_filters
    for key, val in filters.items():
        col = col_map.get(key)
        if col is None:
            post_filters[key] = val
            continue
        if key in _TYPED_TEXT_FILTERS:
            post_filters[key] = val
            val = {str(each) for each in val} if isinstance(val, (set, frozenset)) else str(val)
        if isinstance(val, (set, frozenset)):
            sql_where[col] = {"in": sorted(val, key=str)}
        else:
            sql_where[col] = val
    return sql_where, post_filters


def _matches_post(record: dict, post_filters: dict) -> bool:
    """As the file-mode store's field buckets compare: by Python value, so an int never matches its digits as text."""
    for key, val in post_filters.items():
        actual = record.get(key)
        if isinstance(val, (set, frozenset)):
            if actual not in val:
                return False
        elif actual != val:
            return False
    return True


_TURN_FILTER_COLS = {"topic_id": "topic_id", "chat_id": "legacy_chat_id", "job_id": "job_id", "status": "status", "request_id": "request_id"}
_QUESTION_FILTER_COLS = {"topic_id": "topic_id", "chat_id": "legacy_chat_id", "job_id": "job_id", "status": "status", "request_id": "request_id"}


def topic_turn_rows(state_dir: Path | str, topic_id: str, filters: dict | None = None) -> list[tuple[str, dict]]:
    """A topic's job records in a DB-mode state directory, those of jobs/ and of every archive month alike: (its archive
    month, '' for jobs/; the record). A job is one row of the turns table wherever it lies, so none comes twice."""
    where, post = _sql_filters(_TURN_FILTER_COLS, filters)
    where["topic_id"] = topic_id
    root = Path(state_dir)
    found = []
    for row in adapter.list_all(state_dir, "turns", where=where, columns="full"):
        doc = codecs.decode_turn_row(root, row)
        if _matches_post(doc, post):
            found.append((str(row.get("archived_month") or ""), doc))
    return found


def fields_of_routed_directory(
    directory: Path | str,
    names: frozenset[str] | set[str],
) -> list[tuple[str, dict]] | None:
    """Point-lookup ``(filename, record_dict)`` for ``names`` in a DB-mode folder, or ``None`` if not DB-routed."""
    routed = route_directory(directory)
    if routed is None:
        return None
    if not names:
        return []
    state_dir, route = routed
    keys = sorted(name[:-5] for name in names if name.endswith(".json"))
    if not keys:
        return []
    if route.route_kind == "turns":
        out: list[tuple[str, dict]] = []
        for start in range(0, len(keys), 200):
            rows = adapter.list_all(
                state_dir, "turns",
                where={"job_key": {"in": keys[start : start + 200]}, "archived_month": route.prefix},
                columns="full",
            )
            for row in rows:
                out.append((f"{row['job_key']}.json", codecs.decode_turn_row(state_dir, row)))
        return out
    if route.route_kind == "questions":
        out = []
        for start in range(0, len(keys), 200):
            rows = adapter.list_all(state_dir, "questions", where={"token": {"in": keys[start : start + 200]}}, columns="full")
            for row in rows:
                out.append((f"{row['token']}.json", codecs.decode_question_row(row)))
        return out
    items = list_routed_directory(directory, columns="full")
    return [(path.name, doc) for path, doc in (items or ()) if path.name in names]


def list_routed_directory(
    directory: Path | str,
    filters: dict | None = None,
    columns: str = "full",
    read: bool = False,
) -> list[tuple[Path, dict]] | None:
    """List ``(virtual_path, record_dict)`` for an allowlisted DB-mode folder, or ``None`` if not DB-routed.

    ``read=True`` is only for a verified read-only hot path inside ``file_cache.reading()``: the storage mode may come
    from the short-lived read cache. Default ``False`` asks the disk, so write guards and write-driven listings never
    act on a mode up to a second stale after a switch."""
    routed = route_directory(directory, read=read)
    if routed is None:
        return None
    state_dir, route = routed
    folder = Path(directory)
    rk = route.route_kind
    items: list[tuple[Path, dict]] = []
    post: dict = dict(filters or {})

    if rk == "turns":
        where, post = _sql_filters(_TURN_FILTER_COLS, filters)
        where["archived_month"] = route.prefix
        rows = adapter.list_all(state_dir, "turns", where=where, columns=columns)
        for row in rows:
            doc = codecs.decode_turn_row(state_dir, row) if columns == "full" else row
            items.append((folder / f"{row['job_key']}.json", doc))
    elif rk == "queued_turns":
        where, post = _sql_filters(_TURN_FILTER_COLS, filters)
        rows = adapter.list_all(state_dir, "turns", where=where or None, columns="full")
        for row in rows:
            doc = codecs.decode_turn_row(state_dir, row)
            env = doc.get("_queued_envelope")
            if isinstance(env, dict):
                items.append((folder / f"{row['job_key']}.json", env))
    elif rk == "questions":
        where, post = _sql_filters(_QUESTION_FILTER_COLS, filters)
        rows = adapter.list_all(state_dir, "questions", where=where or None, columns=columns)
        for row in rows:
            doc = codecs.decode_question_row(row) if columns == "full" else row
            items.append((folder / f"{row['token']}.json", doc))
    elif rk == "checkpoints":
        rows = adapter.list_all(state_dir, "checkpoints", columns=columns)
        for row in rows:
            doc = codecs.decode_checkpoint_row(row) if columns == "full" else row
            items.append((folder / f"{row['job_key']}.json", doc))
    elif rk == "interactions":
        rows = adapter.list_all(state_dir, "interactions", where={"kind": route.sub_kind}, columns=columns)
        for row in rows:
            doc = codecs.decode_interaction_row(row) if columns == "full" else row
            items.append((folder / f"{row['token']}.json", doc))
    elif rk == "timers":
        for key, doc in adapter.list_timers(state_dir, route.sub_kind):
            items.append((folder / f"{key}.json", doc))
    elif rk == "workflows":
        where = {"kind": route.sub_kind}
        if route.prefix:
            where["wf_id"] = {"prefix": route.prefix}
        for row in adapter.list_all(state_dir, "workflows", where=where):
            wf_id = str(row["wf_id"])
            if not route.prefix and ":" in wf_id and route.sub_kind in ("daily_briefing", "usage_report"):
                continue
            stem = wf_id[len(route.prefix) :] if route.prefix else wf_id
            doc = codecs.decode_workflow_row(row)
            if isinstance(doc, dict):
                items.append((folder / f"{stem}.json", doc))
    elif rk == "record_bindings":
        rows = adapter.query_channel_bindings(state_dir, {"binding_kind": route.sub_kind, "entity_type": "record"})
        for row in rows:
            extra = json.loads(row.get("extra_json") or "{}")
            if not isinstance(extra, dict):
                continue
            suffix = extra.get("_binding_suffix")
            if isinstance(suffix, str) and route.prefix:
                if not suffix.startswith(route.prefix):
                    continue
                stem = suffix[len(route.prefix) :]
            else:
                stem = str(row["entity_id"])
            items.append((folder / f"{stem}.json", {k: v for k, v in extra.items() if k != "_binding_suffix"}))
    elif rk == "kv":
        for entry in adapter.kv_list(state_dir, route.sub_kind):
            if isinstance(entry["value"], dict):
                items.append((folder / f"{entry['key']}.json", entry["value"]))
    elif rk == "runtime":
        for key, val in adapter.list_runtime(state_dir, route.sub_kind, prefix=route.prefix):
            stem = key[len(route.prefix) :] if route.prefix else key
            if isinstance(val, dict):
                items.append((folder / f"{stem}.json", val))
    elif rk == "projects":
        for doc in adapter.list_projects(state_dir, columns="full"):
            pid = str(doc.get("id") or "")
            if pid:
                items.append((folder / f"{pid}.json", doc))
    elif rk == "project_items":
        for item_id, doc in adapter.list_project_items(state_dir, route.extra, route.sub_kind, prefix=route.prefix):
            stem = item_id[len(route.prefix) :] if route.prefix else item_id
            items.append((folder / f"{stem}.json", doc))
    elif rk == "client_ops":
        for row in adapter.list_client_ops(state_dir, route.sub_kind):
            doc = json.loads(row.get("result_json") or "{}")
            if isinstance(doc, dict):
                items.append((folder / f"{row['op_id']}.json", doc))
    elif rk == "topic_aliases":
        for row in adapter.list_all(state_dir, "topic_aliases"):
            items.append((folder / f"{row['alias_hash']}.json", row))
    else:
        return None

    if post:
        items = [(p, doc) for p, doc in items if _matches_post(doc, post)]
    items.sort(key=lambda pair: pair[0].name)
    return items


# The path-level entry for state files. Business code asks these (and core/state.py read_json/write_json) rather than
# Path.exists/is_file/unlink/glob/read_text or os.chmod on a state path: in mode="file" each is the plain filesystem
# call, in mode="db" an allowlisted path is a database row with no file behind it. tests/test_structure.py keeps the
# bare calls on allowlisted state paths out of the business modules.


def is_routed(path: Path | str, read: bool = False) -> bool:
    """Whether ``path`` is a database row of a DB-mode state directory (no file on disk stands for it).

    Defaults to asking the disk, so write guards stay correct across a mode switch. A verified read-only hot path inside
    ``file_cache.reading()`` passes ``read=True`` to reuse the mode read a moment ago."""
    return route_path(path, read=read) is not None


def exists(path: Path | str, read: bool = False) -> bool:
    """Path existence check transparently routed to SQLite for allowlisted DB-mode files."""
    target = Path(path)
    routed = routed_path_exists(target, read=read)
    return target.exists() if routed is None else routed


def is_file(path: Path | str, read: bool = False) -> bool:
    """``Path.is_file``, a database row of a DB-mode state directory counting as a file."""
    target = Path(path)
    routed = routed_path_exists(target, read=read)
    return target.is_file() if routed is None else routed


def is_dir(path: Path | str, read: bool = False) -> bool:
    """``Path.is_dir``, an allowlisted folder of a DB-mode state directory counting as one (its rows are its files)."""
    target = Path(path)
    return route_directory(target, read=read) is not None or target.is_dir()


def unlink(path: Path | str) -> None:
    """Delete a file or its allowlisted DB-mode record without raising when absent."""
    target = Path(path)
    if not delete_routed_path(target):
        target.unlink(missing_ok=True)


def read_text(path: Path | str) -> str:
    """``Path.read_text`` (UTF-8), a database row read as its file's text; FileNotFoundError when there is none."""
    target = Path(path)
    handled, text = read_routed_text(target)
    return text if handled else target.read_text(encoding="utf-8")


def secure_file(path: Path | str) -> None:
    """Make a state file owner-only (0600); a database row has no mode to set."""
    target = Path(path)
    if not is_routed(target, read=False):
        os.chmod(target, 0o600)


def cas_update_json(path: Path | str, change) -> object | None:
    """For a DB-mode state file kept as one settings row (``kv``): ``change(value)`` written back only while the row is
    still the revision it was read at, the service comparing (``expect_rev``). The value written, or None when the row is
    missing, ``change`` left it as it was, or another writer changed it first. ValueError for any other path."""
    routed = route_path(path)
    if routed is None or routed[1].route_kind != "kv":
        raise ValueError(f"not a settings row of a DB-mode state directory: {path}")
    state_dir, target = routed
    found = adapter.call(state_dir, "table.get", {"table": "kv_settings", "key": {"namespace": target.sub_kind, "key": target.key}})
    if not found.get("found"):
        return None
    row = found["row"]
    current = json.loads(row["value_json"])
    updated = change(json.loads(row["value_json"]))
    if updated == current:
        return None
    try:
        adapter.call(state_dir, "table.upsert", {
            "table": "kv_settings",
            "row": {**row, "value_json": codecs.compact_json(updated)},
            "expect_rev": int(row["revision"]),
        })
    except client.Refused as exc:
        if exc.code == "conflict":
            return None
        raise
    return updated


_LINE_NUMBERS = itertools.count()  # Two threads may append within one clock tick.


def append_routed_jsonl(path: Path | str, row: dict, item: str = "") -> bool:
    """Add one line to a DB-kept ``*.jsonl`` as a row of its own (item_key ``<key>#<item>``), so writers on several
    processes never read the file back to add to it and lose each other's lines; False when ``path`` is no DB row
    (logs.append_jsonl writes the file then). ``item`` names the line: writing the same one again replaces it; without
    one the line is named by the time it was written (nanoseconds, the process, a count), in the order they came."""
    routed = route_path(path)
    if routed is None:
        return False
    state_dir, target = routed
    if target.route_kind != "runtime_jsonl":
        raise ValueError(f"{path}: DB mode keeps this as a {target.route_kind} record, not as lines")
    name = item or f"{time.time_ns():020d}-{os.getpid()}-{next(_LINE_NUMBERS)}"
    adapter.upsert_runtime(state_dir, target.sub_kind, f"{target.key}#{name}", row)
    return True


def json_paths(folder: Path | str, prefix: str = "") -> list[Path]:
    """Sorted ``*.json`` paths in ``folder`` (optionally starting with ``prefix``), DB-routed when allowlisted."""
    target = Path(folder)
    routed = list_routed_directory(target)
    if routed is not None:
        return [item_path for item_path, _doc in routed if not prefix or item_path.name.startswith(prefix)]
    if not target.is_dir():
        return []
    return sorted(target.glob(f"{prefix}*.json"))


def has_json(folder: Path | str, read: bool = False) -> bool:
    """Whether ``folder`` holds any ``*.json`` (any row of its slice in DB mode; jobs/ counted by the service, no row
    sent)."""
    target = Path(folder)
    routed = route_directory(target, read=read)
    if routed is None:
        return target.is_dir() and any(target.glob("*.json"))
    state_dir, route = routed
    if route.route_kind == "turns":
        found = adapter.call(state_dir, "table.count", {"table": "turns", "where": {"archived_month": route.prefix}})
        return int(found.get("count", 0)) > 0
    return bool(list_routed_directory(target, read=read))


# Route kinds whose record is one row keyed by (kind column, key column) = (the target's sub_kind, its key).
_KIND_KEYED_ROWS = {
    "kv": ("kv_settings", "namespace", "key"),
    "runtime": ("accounts_runtime", "kind", "item_key"),
    "workflow": ("workflows", "kind", "wf_id"),
    "interaction": ("interactions", "kind", "token"),
    "timer": ("timers", "kind", "timer_key"),
}


# A record that is one row of its table, keyed by one column (and none other written with it: a topic's gist shares its
# row, so a topic.json is not here and goes by the time its row was written, ``write_topic``).
_ONE_KEY_ROWS = {"question": ("questions", "token"), "checkpoint": ("checkpoints", "job_key"),
                 "project": ("projects", "project_id"), "topic_alias": ("topic_aliases", "alias_hash")}


def _logged_at(state_dir: Path, table: str, entity_id: str) -> float | None:
    """The service's time of the newest write its change log keeps of a row (every upsert and delete logs one, whatever
    ``updated_at`` the writer put in the row); None when it keeps none (a row the import wrote)."""
    rows = adapter.call(state_dir, "table.list", {"table": "changes", "limit": 1, "order_by": ["seq DESC"],
                                                  "where": {"entity_type": table, "entity_id": entity_id}}).get("rows")
    return float(rows[0]["ts"]) if rows else None


def _row_key(target: RouteTarget) -> tuple[str, dict] | None:
    """(table, key in the table's key order) of the one row a file stands for alone; None for any other record."""
    rk = target.route_kind
    if rk in _KIND_KEYED_ROWS:
        table, kind_col, key_col = _KIND_KEYED_ROWS[rk]
        return table, {kind_col: target.sub_kind, key_col: target.key}
    if rk in _ONE_KEY_ROWS:
        table, column = _ONE_KEY_ROWS[rk]
        return table, {column: target.key}
    if rk == "project_item":
        return "project_items", {"project_id": target.extra, "kind": target.sub_kind, "item_id": target.key}
    return None


def written_since(directory: Path | str, since: float, read: bool = False) -> list[str] | None:
    """The names of an allowlisted DB-mode folder's records whose ``mtime`` is ``since`` or later; None when the folder
    is not DB-routed. One listing of the rows and one of the change log since ``since``, whatever their number
    (``mtime`` of each reads its row and its log): a row was written since when a write of it is logged since, or (a
    row the import wrote, with no log) its ``updated_at`` says so; a writer's ``updated_at`` is never later than the
    service logs it. A folder of records kept with others, whose own time fields say, is read one by one as ``mtime``
    does."""
    listed = list_routed_directory(directory, columns="summary", read=read)
    if listed is None:
        return None
    routed = [route_path(path, read=read) for path, _row in listed]
    keys = [_row_key(found[1]) if found is not None else None for found in routed]
    if None in keys:
        return [path.name for path, _row in listed if mtime(path, read=read) >= since]
    logged = {(change["entity_type"], change["entity_id"])
              for table in {table for table, _key in keys}
              for change in adapter.list_all(routed[0][0], "changes", columns="summary",
                                             where={"entity_type": table, "ts": {"gte": since}})}
    return [path.name for (path, row), (table, key) in zip(listed, keys)
            if (table, ":".join(str(value) for value in key.values())) in logged
            or codecs.as_float(row.get("updated_at"), 0.0) >= since]


def _row_written_at(state_dir: Path, target: RouteTarget) -> float | None:
    """When the row behind ``target`` was last written, as its file's mtime says (0.0: no such row); None for a record
    kept in a row or document with others (a memory file, a pin list, a turn), whose own time fields say."""
    rk = target.route_kind
    if rk == "record_binding":
        row = _find_record_binding_row(state_dir, target)
        if row is None:
            return 0.0
        logged = _logged_at(state_dir, "channel_bindings", f"{row['binding_kind']}:{row['entity_id']}")
        return logged if logged is not None else codecs.as_float(row.get("updated_at"), 0.0)
    if rk == "runtime_jsonl":  # Its rows are stamped with the time each was written (encode_runtime_row).
        appended = adapter.list_all(state_dir, "accounts_runtime", where=_appended_rows(target), columns="summary")
        whole = adapter.call(state_dir, "table.get", {"table": "accounts_runtime", "columns": "summary",
                                                      "key": {"kind": target.sub_kind, "item_key": target.key}}).get("row")
        stamps = [codecs.as_float(found.get("updated_at"), 0.0) for found in [*appended, whole] if found]
        return max(stamps, default=0.0)
    found = _row_key(target)
    if found is None:
        return None
    table, key = found
    logged = _logged_at(state_dir, table, ":".join(str(value) for value in key.values()))  # In the table's key order.
    if logged is not None:
        return logged
    row = adapter.call(state_dir, "table.get", {"table": table, "key": key, "columns": "summary"}).get("row")
    return codecs.as_float((row or {}).get("updated_at"), 0.0)


def mtime(path: Path | str, read: bool = False) -> float:
    """Modification epoch seconds of ``path``; for an allowlisted DB-mode file the time its row was last written
    (``_row_written_at``), and for a record sharing a row its own time field. 0.0 when it is not there."""
    target = Path(path)
    routed = route_path(target, read=read)
    if routed is not None:
        state_dir, desc = routed
        val = _read_target(state_dir, desc)
        if val is None:
            return 0.0
        written = _row_written_at(state_dir, desc)
        if written is not None:
            return written
        if isinstance(val, dict):
            for key in ("updated_at", "created_at", "at", "saved_at"):
                raw = val.get(key)
                ts = codecs.as_float(raw, 0.0)
                if ts > 0:
                    return ts
        return 0.0
    try:
        return target.stat().st_mtime
    except OSError:
        return 0.0
