"""Local Markdown note storage for topics and projects (zero network calls).

Notes live alongside their owner records:
- Topic note: ``<state>/topics/<topic_id>/note.md``
- Project note: ``<state>/projects/<project_id>/note.md``

Each file stores a small YAML frontmatter header (scope, key, timestamps, counters, and optional
Feishu doc binding) followed by standard Markdown body. Writes are serialized per file via
``resource_lock`` and persisted atomically with ``core/state.py:atomic_write_bytes`` for NFS safety.
``note_meta`` uses ``file_cache.stamp`` with a bounded in-memory cache so snapshot collection never
re-reads unchanged or absent note files.
"""
from __future__ import annotations

import collections
import dataclasses
import hashlib
import json
import re
import threading
import time
from pathlib import Path
from typing import Any

from covey.core import file_cache, projects
from covey.core.locks import resource_lock
from covey.core.state import atomic_write_bytes, ensure_private_dir

MAX_BYTES = 200_000
TITLE_MAX_CHARS = 100
BACKUP_KEEP = 10
META_CACHE_MAX = 4096

SCOPES = ("topic", "project")
ACTIONS = ("fetch", "save", "doc_create", "doc_bind", "doc_sync")
DOC_ACTIONS = ("doc_create", "doc_bind", "doc_sync")
SYNC_MODES = ("append", "overwrite_check", "overwrite_force")
CONFLICT_KINDS = ("local_rev_mismatch", "feishu_rev_changed", "feishu_has_comments_or_rich")
DOC_TYPES = ("docx", "wiki")

TOPIC_KEY_RE = re.compile(r"^[0-9a-f]{16,128}$")
_FENCE_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
_ANCHOR_RE = re.compile(r"<!--\s*anchor\b(.*?)-->", re.DOTALL)
_ARCHIVE_COMMENT_RE = re.compile(r"^\s*<!--\s*(?:archive|sent)\b.*?-->\s*$")
_ARCHIVE_RULE_RE = re.compile(r"^\s*(?:[-*_]{3,}|---\s*上次汇总已发给.*)\s*$")
_ARCHIVE_LINE_RE = re.compile(r"上次汇总已发给")
_LIST_ITEM_RE = re.compile(r"^(?:[-*+]|\d+[.)])\s+\S")
_YAML_KEY_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*):(.*)$")
_TAG_RE = re.compile(r"(?<!\\)<(/?[A-Za-z][A-Za-z0-9_.:-]*(?:\s+[^<>\n]*)?/?)>")
_AUTOLINK_RE = re.compile(r"^(?:https?://|mailto:)", re.IGNORECASE)

_META_LOCK = threading.Lock()
_META_CACHE: collections.OrderedDict[str, tuple[Any, dict[str, Any] | None]] = collections.OrderedDict()


@dataclasses.dataclass(frozen=True)
class NoteFeishuMeta:
    """Feishu cloud document link and sync cursor persisted in note frontmatter."""

    doc_token: str
    doc_url: str
    doc_type: str = "docx"
    doc_title: str = ""
    last_revision_id: int | None = None
    synced_at: int | None = None
    synced_cursor_line: int = 0
    last_local_sha256: str = ""
    pending_append: int | None = None

    def to_wire(self, pending_append: int | None = None) -> dict[str, Any]:
        """Wire-format NoteFeishuMeta carried inside topic/project ``note_meta``."""
        out: dict[str, Any] = {
            "doc_token": self.doc_token,
            "doc_url": self.doc_url,
            "doc_type": self.doc_type if self.doc_type in DOC_TYPES else "docx",
        }
        if self.doc_title:
            out["doc_title"] = self.doc_title
        if self.last_revision_id is not None:
            out["last_revision_id"] = self.last_revision_id
        if self.synced_at is not None:
            out["synced_at"] = self.synced_at
        pending = self.pending_append if pending_append is None else pending_append
        if pending is not None and pending > 0:
            out["pending_append"] = pending
        return out


@dataclasses.dataclass(frozen=True)
class NoteDocument:
    """Parsed local note file (frontmatter metadata + Markdown body)."""

    scope: str
    key: str
    markdown: str
    rev: str
    updated_at: int
    exists: bool = True
    last_sent_at: int | None = None
    item_count: int = 0
    unsent_count: int = 0
    feishu: NoteFeishuMeta | None = None
    extra_frontmatter: tuple[tuple[str, str], ...] = ()

    def has_content(self) -> bool:
        return bool(self.markdown.strip()) or self.feishu is not None

    def to_meta(self) -> dict[str, Any] | None:
        """Compact NoteMeta for snapshot payloads; None when body is empty and no Feishu doc is linked."""
        if not self.has_content():
            return None
        out: dict[str, Any] = {
            "rev": self.rev,
            "updated_at": self.updated_at,
            "item_count": self.item_count,
            "unsent_count": self.unsent_count,
        }
        if self.feishu is not None:
            delta, _ = extract_unsent_delta(self.markdown, self.feishu.synced_cursor_line)
            pending = count_items(delta) if delta else 0
            out["feishu"] = self.feishu.to_wire(pending_append=pending)
        return out


class NoteConflict(ValueError):
    """Optimistic-lock failure when saving ``note.md`` with a stale ``base_rev``."""

    def __init__(self, message: str, current: NoteDocument) -> None:
        super().__init__(message)
        self.current = current


def content_rev(markdown: str) -> str:
    """Short SHA-256 hex digest (16 chars) of note body bytes."""
    return hashlib.sha256(markdown.encode("utf-8")).hexdigest()[:16]


def validate_scope_key(scope: str, key: str) -> tuple[str, str]:
    """Validate and normalize ``(scope, key)``, raising ValueError on malformed inputs."""
    clean_scope = str(scope or "").strip()
    clean_key = str(key or "").strip()
    if clean_scope not in SCOPES:
        raise ValueError("笔记归属范围只能是 topic 或 project")
    if clean_scope == "topic":
        if not TOPIC_KEY_RE.fullmatch(clean_key):
            raise ValueError("话题编号格式不对")
    elif not projects.valid_id(clean_key):
        raise ValueError("专项编号格式不对")
    return clean_scope, clean_key


def note_path(state_dir: Path | str, scope: str, key: str) -> Path:
    """Absolute path of a topic or project ``note.md`` under ``state_dir``."""
    clean_scope, clean_key = validate_scope_key(scope, key)
    base = Path(state_dir)
    folder = "topics" if clean_scope == "topic" else "projects"
    return base / folder / clean_key / "note.md"


def _parse_yaml_scalar(raw: str) -> Any:
    text = raw.strip()
    if not text or text in ("null", "~"):
        return None
    if text == "true":
        return True
    if text == "false":
        return False
    if text.startswith('"') and text.endswith('"') and len(text) >= 2:
        try:
            return json.loads(text)
        except ValueError:
            return text[1:-1]
    if text.startswith("'") and text.endswith("'") and len(text) >= 2:
        return text[1:-1].replace("''", "'")
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    return text


def _format_yaml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    return json.dumps(str(value), ensure_ascii=False)


def _as_nonneg_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int) and value >= 0:
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return default


def _as_opt_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int) and value >= 0:
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def split_frontmatter(raw: str) -> tuple[dict[str, Any], tuple[tuple[str, str], ...], str]:
    """Losslessly split YAML frontmatter from Markdown body.

    Returns ``(parsed_fields, extra_scalar_lines, markdown_body)``. If ``raw`` does not begin with a
    valid frontmatter fence, returns ``({}, (), raw)`` untouched.
    """
    if not raw.startswith("---\n") and not raw.startswith("---\r\n"):
        return {}, (), raw
    lines = raw.splitlines(keepends=True)
    end_idx = -1
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx < 0:
        return {}, (), raw

    known_top = {"scope", "topic_key", "project_key", "updated_at", "last_sent_at", "unsent_count", "feishu"}
    header_lines = [line.rstrip("\r\n") for line in lines[1:end_idx]]
    fields: dict[str, Any] = {}
    feishu_map: dict[str, Any] = {}
    extra: list[tuple[str, str]] = []
    in_feishu = False

    for line in header_lines:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if in_feishu and (line.startswith("  ") or line.startswith("\t")):
            matched = _YAML_KEY_RE.match(line.strip())
            if not matched:
                return {}, (), raw
            feishu_map[matched.group(1)] = _parse_yaml_scalar(matched.group(2))
            continue
        in_feishu = False
        matched = _YAML_KEY_RE.match(line)
        if not matched:
            return {}, (), raw
        key_name, raw_val = matched.group(1), matched.group(2)
        if key_name == "feishu" and not raw_val.strip():
            in_feishu = True
            continue
        if key_name in known_top:
            fields[key_name] = _parse_yaml_scalar(raw_val)
        else:
            extra.append((key_name, raw_val.strip()))

    if feishu_map:
        fields["feishu"] = feishu_map
    body = "".join(lines[end_idx + 1:])
    return fields, tuple(extra), body


def _feishu_from_dict(raw: Any) -> NoteFeishuMeta | None:
    if not isinstance(raw, dict):
        return None
    token = str(raw.get("doc_token") or "").strip()
    url = str(raw.get("doc_url") or "").strip()
    if not token or not url:
        return None
    raw_type = str(raw.get("doc_type") or "docx").strip()
    doc_type = raw_type if raw_type in DOC_TYPES else "docx"
    return NoteFeishuMeta(
        doc_token=token,
        doc_url=url,
        doc_type=doc_type,
        doc_title=str(raw.get("doc_title") or "").strip(),
        last_revision_id=_as_opt_int(raw.get("last_revision_id")),
        synced_at=_as_opt_int(raw.get("synced_at")),
        synced_cursor_line=_as_nonneg_int(raw.get("synced_cursor_line"), 0),
        last_local_sha256=str(raw.get("last_local_sha256") or "").strip(),
        pending_append=_as_opt_int(raw.get("pending_append")),
    )


def _scan_note_blocks(markdown: str) -> tuple[int, int]:
    """Count total note items and unsent items after the last archive divider."""
    if not markdown or not markdown.strip():
        return 0, 0

    fence_char = ""
    fence_len = 0
    total_items = 0
    unsent_items = 0
    in_block = False
    pending_anchor_sent: bool | None = None

    def finish_block() -> None:
        nonlocal total_items, unsent_items, in_block, pending_anchor_sent
        if not in_block:
            return
        total_items += 1
        if pending_anchor_sent is not True:
            unsent_items += 1
        in_block = False
        pending_anchor_sent = None

    for line in markdown.splitlines():
        stripped = line.strip()
        if fence_char:
            if stripped.startswith(fence_char * fence_len) and stripped.strip(fence_char) == "":
                fence_char = ""
                fence_len = 0
            continue

        fence_match = _FENCE_RE.match(line)
        if fence_match:
            token = fence_match.group(1)
            fence_char, fence_len = token[0], len(token)
            if not in_block:
                in_block = True
            continue

        if _ARCHIVE_COMMENT_RE.match(line) or _ARCHIVE_RULE_RE.match(line) or _ARCHIVE_LINE_RE.search(line):
            finish_block()
            unsent_items = 0
            continue

        anchor_match = _ANCHOR_RE.search(line)
        if anchor_match and stripped.startswith("<!--") and stripped.endswith("-->"):
            finish_block()
            attrs = anchor_match.group(1)
            if "sent=true" in attrs:
                pending_anchor_sent = True
            elif "sent=false" in attrs:
                pending_anchor_sent = False
            else:
                pending_anchor_sent = None
            in_block = True
            continue

        if not stripped:
            finish_block()
            continue

        if stripped.startswith("<!--") and stripped.endswith("-->"):
            continue

        if _LIST_ITEM_RE.match(line):
            if in_block and pending_anchor_sent is None:
                finish_block()
            in_block = True
            continue

        if not in_block:
            in_block = True

    finish_block()
    return total_items, unsent_items


def count_items(markdown: str) -> int:
    """Count visible note entries (anchors, list items, or paragraphs) in ``markdown``."""
    return _scan_note_blocks(markdown)[0]


def count_unsent(markdown: str) -> int:
    """Count unsent note entries after the last archive divider in ``markdown``."""
    return _scan_note_blocks(markdown)[1]


def extract_unsent_delta(markdown: str, synced_cursor: int = 0) -> tuple[str, int]:
    """Return ``(delta_markdown, next_cursor_line)`` appended after ``synced_cursor``."""
    lines = markdown.splitlines()
    total = len(lines)
    cursor = max(0, int(synced_cursor))
    if cursor == 0:
        return markdown.strip(), total
    if cursor >= total:
        return "", total
    return "\n".join(lines[cursor:]).strip(), total


def render_note(doc: NoteDocument) -> str:
    """Serialize ``doc`` into YAML frontmatter + lossless Markdown body."""
    lines = ["---", f"scope: {doc.scope}"]
    key_field = "topic_key" if doc.scope == "topic" else "project_key"
    lines.append(f"{key_field}: {_format_yaml_value(doc.key)}")
    lines.append(f"updated_at: {int(doc.updated_at)}")
    if doc.last_sent_at is not None:
        lines.append(f"last_sent_at: {int(doc.last_sent_at)}")
    lines.append(f"unsent_count: {max(0, int(doc.unsent_count))}")
    if doc.feishu is not None:
        lines.append("feishu:")
        lines.append(f"  doc_token: {_format_yaml_value(doc.feishu.doc_token)}")
        lines.append(f"  doc_url: {_format_yaml_value(doc.feishu.doc_url)}")
        lines.append(f"  doc_type: {_format_yaml_value(doc.feishu.doc_type)}")
        if doc.feishu.doc_title:
            lines.append(f"  doc_title: {_format_yaml_value(doc.feishu.doc_title)}")
        if doc.feishu.last_revision_id is not None:
            lines.append(f"  last_revision_id: {int(doc.feishu.last_revision_id)}")
        if doc.feishu.synced_at is not None:
            lines.append(f"  synced_at: {int(doc.feishu.synced_at)}")
        if doc.feishu.synced_cursor_line > 0:
            lines.append(f"  synced_cursor_line: {int(doc.feishu.synced_cursor_line)}")
        if doc.feishu.last_local_sha256:
            lines.append(f"  last_local_sha256: {_format_yaml_value(doc.feishu.last_local_sha256)}")
    for extra_key, extra_raw in doc.extra_frontmatter:
        lines.append(f"{extra_key}: {extra_raw}" if extra_raw else f"{extra_key}:")
    lines.append("---")
    return "\n".join(lines) + "\n" + doc.markdown


def _doc_from_text(scope: str, key: str, raw: str, fallback_mtime: int) -> NoteDocument:
    fields, extra, body = split_frontmatter(raw)
    items, computed_unsent = _scan_note_blocks(body)
    stored_unsent = _as_opt_int(fields.get("unsent_count"))
    if not body.strip():
        unsent = 0
    elif stored_unsent is not None:
        unsent = stored_unsent
    else:
        unsent = computed_unsent
    updated_at = _as_nonneg_int(fields.get("updated_at"), fallback_mtime)
    last_sent_at = _as_opt_int(fields.get("last_sent_at"))
    feishu = _feishu_from_dict(fields.get("feishu"))
    return NoteDocument(
        scope=scope,
        key=key,
        markdown=body,
        rev=content_rev(body),
        updated_at=updated_at,
        exists=True,
        last_sent_at=last_sent_at,
        item_count=items,
        unsent_count=unsent,
        feishu=feishu,
        extra_frontmatter=extra,
    )


def read_note(state_dir: Path | str, scope: str, key: str) -> NoteDocument:
    """Read a topic or project note from disk; returns an empty ``NoteDocument(exists=False)`` if absent."""
    clean_scope, clean_key = validate_scope_key(scope, key)
    path = note_path(state_dir, clean_scope, clean_key)
    try:
        raw = path.read_text(encoding="utf-8")
        mtime = int(path.stat().st_mtime)
    except FileNotFoundError:
        return NoteDocument(
            scope=clean_scope,
            key=clean_key,
            markdown="",
            rev="",
            updated_at=0,
            exists=False,
        )
    return _doc_from_text(clean_scope, clean_key, raw, mtime)


def _write_backup_unlocked(path: Path, now: int | None = None) -> Path | None:
    """Copy existing ``note.md`` to ``note.bak.<ts>.md`` and prune older snapshots beyond ``BACKUP_KEEP``."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None
    ts = int(time.time() if now is None else now)
    target = path.parent / f"note.bak.{ts}.md"
    suffix = 1
    while target.exists():
        target = path.parent / f"note.bak.{ts}-{suffix}.md"
        suffix += 1
    atomic_write_bytes(target, raw, notify=False, remake=lambda: ensure_private_dir(path.parent))
    backups = sorted(path.parent.glob("note.bak.*.md"), key=lambda p: p.name)
    if len(backups) > BACKUP_KEEP:
        for stale in backups[:-BACKUP_KEEP]:
            stale.unlink(missing_ok=True)
    return target


def backup_note(state_dir: Path | str, scope: str, key: str, now: int | None = None) -> Path | None:
    """Create a local snapshot ``note.bak.<ts>.md`` before destructive overwrite operations."""
    clean_scope, clean_key = validate_scope_key(scope, key)
    path = note_path(state_dir, clean_scope, clean_key)
    with resource_lock("note", str(path)):
        return _write_backup_unlocked(path, now=now)


def _evict_meta_cache(path: Path) -> None:
    with _META_LOCK:
        _META_CACHE.pop(str(path), None)


def clear_meta_cache() -> None:
    """Clear the in-memory ``note_meta`` cache (mainly for unit tests)."""
    with _META_LOCK:
        _META_CACHE.clear()


def write_note(
    state_dir: Path | str,
    scope: str,
    key: str,
    markdown: str,
    *,
    base_rev: str | None = None,
    force: bool = False,
    unsent_count: int | None = None,
    last_sent_at: int | None = None,
    now: int | None = None,
) -> tuple[NoteDocument, Path | None]:
    """Persist ``markdown`` to ``note.md`` with optimistic locking and atomic NFS-safe write.

    Returns ``(updated_document, backup_path_or_none)``. Raises ``NoteConflict`` when ``base_rev``
    is provided, differs from the current file revision, and ``force`` is False.
    """
    clean_scope, clean_key = validate_scope_key(scope, key)
    if not isinstance(markdown, str):
        raise ValueError("笔记内容必须是文本")
    if len(markdown.encode("utf-8")) > MAX_BYTES:
        raise ValueError("笔记内容太长（最多 200 KB）")

    path = note_path(state_dir, clean_scope, clean_key)
    ts = int(time.time() if now is None else now)

    with resource_lock("note", str(path)):
        current = read_note(state_dir, clean_scope, clean_key)
        expected_rev = current.rev if current.exists else ""
        mismatch = base_rev is not None and base_rev != expected_rev
        if mismatch and not force:
            raise NoteConflict("这份笔记在别处已更新，请先确认保留哪一版或合并后再保存", current)

        backup_path: Path | None = None
        if force and current.exists and mismatch:
            backup_path = _write_backup_unlocked(path, now=ts)

        items, computed_unsent = _scan_note_blocks(markdown)
        if not markdown.strip():
            next_unsent = 0
        elif isinstance(unsent_count, int) and not isinstance(unsent_count, bool) and unsent_count >= 0:
            next_unsent = unsent_count
        else:
            next_unsent = computed_unsent

        next_last_sent = last_sent_at if last_sent_at is not None else current.last_sent_at
        updated = NoteDocument(
            scope=clean_scope,
            key=clean_key,
            markdown=markdown,
            rev=content_rev(markdown),
            updated_at=ts,
            exists=True,
            last_sent_at=next_last_sent,
            item_count=items,
            unsent_count=next_unsent,
            feishu=current.feishu,
            extra_frontmatter=current.extra_frontmatter,
        )
        rendered = render_note(updated)
        atomic_write_bytes(path, rendered.encode("utf-8"), remake=lambda: ensure_private_dir(path.parent))
        _evict_meta_cache(path)
        return updated, backup_path


def update_feishu_meta(
    state_dir: Path | str,
    scope: str,
    key: str,
    feishu: NoteFeishuMeta,
    now: int | None = None,
) -> NoteDocument:
    """Update only the ``feishu`` binding metadata in frontmatter without overwriting body edits."""
    clean_scope, clean_key = validate_scope_key(scope, key)
    path = note_path(state_dir, clean_scope, clean_key)
    ts = int(time.time() if now is None else now)
    with resource_lock("note", str(path)):
        current = read_note(state_dir, clean_scope, clean_key)
        updated = NoteDocument(
            scope=clean_scope,
            key=clean_key,
            markdown=current.markdown,
            rev=content_rev(current.markdown),
            updated_at=ts,
            exists=True,
            last_sent_at=current.last_sent_at,
            item_count=current.item_count,
            unsent_count=current.unsent_count,
            feishu=feishu,
            extra_frontmatter=current.extra_frontmatter,
        )
        rendered = render_note(updated)
        atomic_write_bytes(path, rendered.encode("utf-8"), remake=lambda: ensure_private_dir(path.parent))
        _evict_meta_cache(path)
        return updated


def note_meta(state_dir: Path | str, scope: str, key: str) -> dict[str, Any] | None:
    """Return cached compact ``NoteMeta`` dict for snapshot builders, or None when absent/empty."""
    try:
        clean_scope, clean_key = validate_scope_key(scope, key)
    except ValueError:
        return None
    path = note_path(state_dir, clean_scope, clean_key)
    cache_key = str(path)
    stamp = file_cache.stamp(path)
    if stamp is None:
        with _META_LOCK:
            _META_CACHE.pop(cache_key, None)
        return None
    with _META_LOCK:
        cached = _META_CACHE.get(cache_key)
        if cached is not None and cached[0] == stamp:
            _META_CACHE.move_to_end(cache_key)
            return _copy_meta(cached[1])
    try:
        raw = file_cache.read_text(path)
    except OSError:
        return None
    fallback_mtime = int(stamp[1] // 1_000_000_000) if isinstance(stamp, tuple) and len(stamp) >= 2 else 0
    doc = _doc_from_text(clean_scope, clean_key, raw, fallback_mtime)
    meta = doc.to_meta()
    with _META_LOCK:
        _META_CACHE[cache_key] = (stamp, meta)
        _META_CACHE.move_to_end(cache_key)
        while len(_META_CACHE) > META_CACHE_MAX:
            _META_CACHE.popitem(last=False)
    return _copy_meta(meta)


def _copy_meta(meta: dict[str, Any] | None) -> dict[str, Any] | None:
    if meta is None:
        return None
    copied = dict(meta)
    feishu = copied.get("feishu")
    if isinstance(feishu, dict):
        copied["feishu"] = dict(feishu)
    return copied


def _escape_plain_segment(segment: str) -> str:
    def replace(match: re.Match[str]) -> str:
        inner = match.group(1)
        if _AUTOLINK_RE.match(inner):
            return match.group(0)
        return f"\\<{inner}>"

    return _TAG_RE.sub(replace, segment)


def _escape_line_outside_inline_code(line: str) -> str:
    out: list[str] = []
    pos = 0
    length = len(line)
    while pos < length:
        tick_start = line.find("`", pos)
        if tick_start < 0:
            out.append(_escape_plain_segment(line[pos:]))
            break
        tick_end = tick_start
        while tick_end < length and line[tick_end] == "`":
            tick_end += 1
        ticks = line[tick_start:tick_end]
        close = line.find(ticks, tick_end)
        if close < 0:
            out.append(_escape_plain_segment(line[pos:]))
            break
        if tick_start > pos:
            out.append(_escape_plain_segment(line[pos:tick_start]))
        span_end = close + len(ticks)
        out.append(line[tick_start:span_end])
        pos = span_end
    return "".join(out)


def escape_feishu_markdown(markdown: str) -> str:
    """Escape XML-like ``<tag>`` sequences to ``\\<tag>`` outside fenced code blocks and inline code.

    Preserves code fences (```` ``` ```` and ``~~~``), inline code spans, already-escaped ``\\<tag>``,
    HTML comments (``<!-- ... -->``), and standard URL/mailto autolinks.
    """
    if not markdown:
        return ""
    fence_char = ""
    fence_len = 0
    escaped_lines: list[str] = []

    for line in markdown.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        eol = line[len(body):]
        stripped = body.strip()
        if fence_char:
            escaped_lines.append(line)
            if stripped.startswith(fence_char * fence_len) and stripped.strip(fence_char) == "":
                fence_char = ""
                fence_len = 0
            continue
        fence_match = _FENCE_RE.match(body)
        if fence_match:
            token = fence_match.group(1)
            fence_char, fence_len = token[0], len(token)
            escaped_lines.append(line)
            continue
        escaped_lines.append(_escape_line_outside_inline_code(body) + eol)
    return "".join(escaped_lines)
