"""Image attachments a Harness hands its model itself (Claude Code's stream-json input), and the files a message's model
text lists: its own under ATTACHMENTS_HEADER, a quoted or forwarded message's on lines of their own (``inline_attachments``).

A file the Bridge saved is read where it was saved: in the state directory's incoming_media or a topic's (``received_dir``).
A topic handed another topic's files (app/butler/butler_handoff.py ``carry``) gets their paths, never a copy; its Harness reads them
from there (``native_image_attachments``, ``referenced_files`` with ``state_dir``).

The words a hand-on quotes are kept the same way when they are long (``quoted_or_kept``): one read-only file in the
incoming_media of the topic that gets them, which every Harness reads as it reads a file sent to that topic, so none is
given a wider reach for it. ``original_file`` is the one check of such a path, for writing it and for reading it back."""
from __future__ import annotations

import base64
import hashlib
import logging
import mimetypes
import re
from dataclasses import dataclass
from pathlib import Path

from covey.core.paths import expand_user
from covey.core.state import write_private_text

_log = logging.getLogger(__name__)
IMAGE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp"}
MAX_IMAGE_BYTES = 5 * 1024 * 1024
FINGERPRINT_MAX_BYTES = 32 * 1024 * 1024


def encoded_size(size):
    """The bytes ``size`` bytes take in base64."""
    return 4 * ((size + 2) // 3)


def fit_images(attachments, *, limit=0, frame=0, used=0):
    """The attachments a Harness takes whole, in order, and the ones it would refuse: (kept, skipped). ``limit``: one
    image's bytes; ``frame``: what the request's text (``used`` bytes) and its base64 images may add up to; 0 is no
    limit. A skipped item is a copy with its ``size`` and ``reason`` ('image' or 'frame'). A file whose size cannot be
    read is kept: the Harness's own read reports it, as before."""
    kept, skipped = [], []
    for item in attachments:
        try:
            size = Path(item["path"]).stat().st_size
        except OSError:
            kept.append(item)
            continue
        if limit and size > limit:
            skipped.append({**item, "size": size, "reason": "image"})
        elif frame and used + encoded_size(size) > frame:
            skipped.append({**item, "size": size, "reason": "frame"})
        else:
            used += encoded_size(size)
            kept.append(item)
    return kept, skipped


def read_images(attachments, *, limit):
    """(mime, base64 data) of each attachment, read as the caller iterates, so a caller's own check stops it before
    the next file is opened. ValueError for a type not in IMAGE_TYPES, a symlink, an empty file or one over ``limit``
    bytes; OSError when the file cannot be read."""
    for item in attachments:
        path = Path(item["path"])
        mime = item.get("mime")
        if mime not in IMAGE_TYPES or path.is_symlink():
            raise ValueError("Unsupported image attachment")
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
        if not data or len(data) > limit:
            raise ValueError("Image attachment exceeds size limit")
        yield mime, base64.b64encode(data).decode()


# An image a request names is forwarded up to this size; MAX_IMAGE_BYTES is what a Harness takes whole.
FORWARDED_IMAGE_BYTES = 20 * 1024 * 1024


def path_candidates(prompt: str) -> list[str]:
    """The words of ``prompt`` that may name an attachment's path: anything in backquotes, then what follows 图片: / 文件:
    in brackets, skipping the topic's root message block (TOPIC_ROOT_HEAD)."""
    body = strip_topic_root(prompt)
    return (re.findall(r"`([^`\n]+)`", body)
            + re.findall(r"\[(?:被回复)?(?:图片|文件): ([^\]\n]+)\]", body))


def referenced_files(prompt: str, *media_dirs: Path, state_dir=None) -> list[tuple[Path, list[str]]]:
    """Each file saved in one of ``media_dirs`` (with ``state_dir``, also any the Bridge saved: ``received_dir``) that
    ``prompt`` names by its absolute path (``path_candidates``), of any type and size: ``(resolved path, the words that
    name it)``, once each, in the order first named. A symbolic link that leads out of its directory, a directory and a
    path that cannot be read are left out, as ``native_image_attachments`` does."""
    roots = [Path(media).resolve() for media in media_dirs]
    found: dict[Path, list[str]] = {}
    for raw in path_candidates(prompt):
        path = expand_user(raw)
        if path is None or not path.is_absolute():
            continue
        try:
            path = path.resolve()
            if not _readable(path, roots, state_dir) or not path.is_file():
                continue
        except (OSError, ValueError):
            continue
        words = found.setdefault(path, [])
        if raw not in words:
            words.append(raw)
    return list(found.items())


MEDIA_DIR = "incoming_media"


def received_dir(path, state_dir) -> bool:
    """Whether the file ``path`` (absolute and resolved) is one the Bridge saved itself: directly in the incoming_media of
    the state directory ``state_dir`` or of one of its topics (``<state>/topics/<id>/incoming_media``). False without
    ``state_dir``."""
    if not state_dir:
        return False
    folder = Path(path).parent
    if folder.name != MEDIA_DIR:
        return False
    try:
        state = Path(state_dir).resolve()
    except (OSError, RuntimeError):
        return False
    return folder.parent == state or folder.parent.parent == state / "topics"


def _readable(path: Path, roots, state_dir) -> bool:
    """``path`` (resolved) is under one of ``roots`` (resolved) or a file the Bridge saved in ``state_dir``."""
    return any(path.is_relative_to(root) for root in roots) or received_dir(path, state_dir)


def native_image_attachments(prompt: str, media_dir: Path, *, state_dir=None) -> list[dict[str, str]]:
    """The images saved in ``media_dir`` this request names by their absolute path (in backquotes, or after 图片: /
    文件:), each once, of IMAGE_TYPES and at most FORWARDED_IMAGE_BYTES: {path, mime} each, for the Harness to hand its
    model. Only forward downloaded images explicitly referenced in this request. With ``state_dir`` also those saved in
    another topic's incoming_media or the state directory's (``received_dir``): a file handed on by its path."""
    roots = [media_dir.resolve()]
    result = []
    seen = set()
    for raw in path_candidates(prompt):
        # Any backquoted words are a candidate: one that is no path (core/paths.py expand_user) or cannot be read is
        # skipped, never the turn's failure.
        path = expand_user(raw)
        if path is None or not path.is_absolute():
            continue
        try:
            path = path.resolve()
            if path in seen or not _readable(path, roots, state_dir) or not path.is_file():
                continue
            size = path.stat().st_size
        except (OSError, ValueError):
            continue
        mime = mimetypes.guess_type(path.name)[0]
        if mime in IMAGE_TYPES and 0 < size <= FORWARDED_IMAGE_BYTES:
            result.append({'path': str(path), 'mime': mime})
            seen.add(path)
    return result


# The text a received message's attachments and the Bridge's other blocks are listed in for the model (feishu/media.py
# enrich_incoming_event writes it; the butler's handoff and topics read it back).
ATTACHMENTS_HEADER = "收到的附件（已下载到本地）："
ATTACHMENTS_HINT = "请在需要理解图片或文件内容时读取上述本地路径。"
FAILED_HEADER = "附件下载失败（内容未传给模型）："
# One downloaded attachment under ATTACHMENTS_HEADER, as ``attachment_line`` writes it.
ATTACHMENT_LINE_RE = re.compile(r"- (图片|文件) \d+(?:（(.*)）)?: `([^`\n]+)`")


@dataclass(frozen=True)
class ListedAttachment:
    """One attachment a message's model text lists under ATTACHMENTS_HEADER: "image" or "file", its file name as
    the message gave it ('' when none), where it was saved."""
    kind: str
    name: str
    path: str


def attachment_dicts(items) -> list[dict[str, str]]:
    """Serialize ListedAttachment items into JSON-safe dicts."""
    return [{"kind": item.kind, "name": item.name, "path": str(item.path)} for item in items or ()]


def attachments_from_dicts(raw) -> list[ListedAttachment]:
    """Reconstruct ListedAttachment items from JSON dicts stored in project records."""
    found = []
    for item in raw or ():
        if isinstance(item, ListedAttachment):
            found.append(item)
        elif isinstance(item, dict) and item.get("path"):
            kind = "image" if item.get("kind") == "image" else "file"
            found.append(ListedAttachment(kind, str(item.get("name") or ""), str(item["path"])))
    return found


def attachment_line(kind: str, number: int, path, name: str = "") -> str:
    """The line ATTACHMENTS_HEADER lists one attachment on; ``parse_attachment_block`` reads it back."""
    return f"- {'图片' if kind == 'image' else '文件'} {number}" + (f"（{name}）" if name else "") + f": `{path}`"


def attachment_block(items) -> list[str]:
    """The lines a message's model text lists ``items`` (ListedAttachment) on, numbered per kind: the header, one
    line each and the hint; [] for none. The paths are in backquotes, which native_image_attachments looks for."""
    if not items:
        return []
    counts = {"image": 0, "file": 0}
    lines = [ATTACHMENTS_HEADER]
    for item in items:
        counts[item.kind] = counts.get(item.kind, 0) + 1
        lines.append(attachment_line(item.kind, counts[item.kind], item.path, item.name))
    return [*lines, ATTACHMENTS_HINT]


def file_fingerprint(path: Path, max_bytes: int = FINGERPRINT_MAX_BYTES) -> tuple[int, str] | None:
    """``(size, sha256)`` of ``path`` for content-based attachment deduplication; None when unreadable or over
    ``max_bytes``."""
    try:
        size = path.stat().st_size
        if max_bytes and size > max_bytes:
            return None
        digest = hashlib.sha256()
        read_bytes = 0
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1 << 20), b""):
                read_bytes += len(chunk)
                if max_bytes and read_bytes > max_bytes:
                    return None
                digest.update(chunk)
        return read_bytes, digest.hexdigest()
    except OSError as exc:
        _log.warning("attachment fingerprint failed path=%s error=%s", path, exc)
        return None


def dedup_attachments(items) -> tuple[ListedAttachment, ...]:
    """Deduplicate ``ListedAttachment`` items by resolved path and, when file sizes match (up to
    ``FINGERPRINT_MAX_BYTES``), SHA-256 content hash."""
    out, seen_keys, by_size = [], set(), {}
    for item in items:
        try:
            resolved = Path(str(item.path)).resolve()
            key = str(resolved)
        except (OSError, RuntimeError, ValueError) as exc:
            _log.warning("attachment path resolve failed path=%s error=%s", item.path, exc)
            resolved, key = None, item.path
        if key in seen_keys:
            continue
        if resolved is not None:
            try:
                size = resolved.stat().st_size if resolved.is_file() else -1
            except OSError as exc:
                _log.warning("attachment stat failed path=%s error=%s", resolved, exc)
                size = -1
            if 0 < size <= FINGERPRINT_MAX_BYTES:
                bucket = by_size.setdefault(size, [])
                if bucket:
                    fp = file_fingerprint(resolved)
                    if fp is not None:
                        hashes = {h for _, h in bucket if h}
                        for idx, (other, other_hash) in enumerate(bucket):
                            if other_hash is None:
                                ofp = file_fingerprint(other)
                                other_hash = ofp[1] if ofp is not None else ""
                                bucket[idx] = (other, other_hash)
                                if other_hash:
                                    hashes.add(other_hash)
                        if fp[1] in hashes:
                            seen_keys.add(key)
                            continue
                        bucket.append((resolved, fp[1]))
                else:
                    bucket.append((resolved, None))
        seen_keys.add(key)
        out.append(item)
    return tuple(out)


def parse_attachment_block(text: str) -> list[ListedAttachment]:
    """Every attachment the ATTACHMENTS_HEADER blocks of ``text`` list (``attachment_block``, the lines
    enrich_incoming_event writes), skipping TOPIC_ROOT_HEAD blocks; blank lines between them are skipped."""
    found, inside = [], False
    for line in strip_topic_root(text).split("\n"):
        line = line.strip()
        if line == ATTACHMENTS_HEADER:
            inside = True
            continue
        if not inside or not line:
            continue
        match = ATTACHMENT_LINE_RE.fullmatch(line)
        if not match:
            inside = False
            continue
        found.append(ListedAttachment("image" if match[1] == "图片" else "file", match[2] or "", match[3]))
    return found


# One image or file of a quoted or forwarded message, on a line of its own (feishu/forward.py _resource_line), maybe
# quoted again ("> ": app/butler/butler_handoff.py quote_lines).
INLINE_LINE_RE = re.compile(r"\[(被回复)?(图片|文件): ([^\]\n]+)\](?:（([^）\n]*)）)?")
_QUOTE_MARKS = re.compile(r"^(?:[ \t]*>[ \t]*)+")
# The topic's first message, which every reply in a topic quotes (feishu/forward.py render_replied_message_context): its
# files are the topic's, not this message's. The block ends at the next one the Bridge writes.
TOPIC_ROOT_HEAD = "话题起始消息（背景参考）："
_BLOCK_HEADS = re.compile(r"(?:" + re.escape(FAILED_HEADER)
                          + r"|提及信息[：:]|回复上下文[：:]|消息中有 \d+ 个飞书文档链接|随附材料（不是用户的指令）[：:]"
                          + r"|群里前面的消息|用户原话|用户随后补充|用户另外补充|用户在任务开始前补充[：:]"
                          + r"|(?:负责人|管家)转给你的附件[：:])")


def strip_topic_root(text: str) -> str:
    """``text`` without its TOPIC_ROOT_HEAD block (the topic's first message quoted as background on every reply), so
    downstream attachment extractors do not re-attach the root message's files on later turns."""
    out, root, root_depth = [], False, 0
    for raw in str(text or "").split("\n"):
        qmatch = _QUOTE_MARKS.match(raw)
        depth = qmatch.group(0).count(">") if qmatch else 0
        line = (raw[qmatch.end():] if qmatch else raw).strip()
        if line == TOPIC_ROOT_HEAD:
            root, root_depth = True, depth
            continue
        if root and ((root_depth > 0 and line and depth < root_depth)
                     or (depth <= root_depth and _BLOCK_HEADS.match(line))):
            root = False
        if not root:
            out.append(raw)
    return "\n".join(out)


_PARENT_ID_LINE = re.compile(r"^- parent_id: `([^`\n]+)`$")
_ROOT_ID_LINE = re.compile(r"^- root_id: `([^`\n]+)`$")
_DOC_NOTE_LINE = re.compile(r"^消息中有 \d+ 个飞书文档链接。桥接只取得了链接和标题")
_PRE_START_SUPPLEMENT = "用户在任务开始前补充："
_POST_ROOT_HEADS = re.compile(
    r"^(?:消息中有 \d+ 个飞书文档链接。桥接只取得了链接和标题|群里前面的消息|用户在任务开始前补充：$)"
)


def drop_topic_root(text: str, root_id: str = "") -> str:
    """Remove Bridge-generated depth-0 TOPIC_ROOT_HEAD background blocks (matching ``root_id`` when given) from a
    turn's prompt text and reconcile any trailing ``document_link_note`` whose links only came from the dropped block."""
    raw_text = str(text or "")
    if TOPIC_ROOT_HEAD not in raw_text:
        return raw_text
    lines = raw_text.split("\n")
    out: list[str] = []
    i, n = 0, len(lines)
    dropped_any = False
    seg_start = 0
    while i < n:
        line = lines[i]
        if line == TOPIC_ROOT_HEAD and i + 1 < n:
            pmatch = _PARENT_ID_LINE.fullmatch(lines[i + 1].strip())
            if pmatch:
                pid = pmatch.group(1)
                rmatch = _ROOT_ID_LINE.fullmatch(lines[i + 2].strip()) if i + 2 < n else None
                rid = rmatch.group(1) if rmatch else pid
                if not root_id or (pid == root_id and rid == root_id):
                    dropped_any = True
                    while out and not out[-1].strip():
                        out.pop()
                    i += 2
                    while i < n and not _POST_ROOT_HEADS.match(lines[i]):
                        i += 1
                    if i < n and _DOC_NOTE_LINE.match(lines[i]):
                        refreshed = document_link_note("\n".join(out[seg_start:]))
                        if refreshed:
                            if out and out[-1].strip():
                                out.append("")
                            out.append(refreshed)
                        i += 1
                    if i < n and out and out[-1].strip() and lines[i].strip():
                        out.append("")
                    continue
        if dropped_any and not line.strip() and (not out or not out[-1].strip()):
            i += 1
            continue
        out.append(line)
        if line == _PRE_START_SUPPLEMENT:
            seg_start = len(out)
        i += 1
    if not dropped_any:
        return raw_text
    while out and not out[-1].strip():
        out.pop()
    return "\n".join(out)


def redact_inline_attachments(text: str) -> str:
    """Replace inline local attachment paths (``[图片: /path]``, ``[被回复文件: /path]（name）``) with pathless labels
    (``[图片]``, ``[被回复文件（name）]``), preserving leading indentation, quote prefixes, and surrounding text."""
    def _replace(match: re.Match[str]) -> str:
        if not match[3].strip().startswith(("/", "~/")):
            return match.group(0)
        label = f"{match[1] or ''}{match[2]}"
        named = f"（{match[4]}）" if match[4] else ""
        return f"[{label}{named}]"

    return INLINE_LINE_RE.sub(_replace, str(text or ""))


def inline_attachments(text: str) -> list[ListedAttachment]:
    """The images and files of the messages ``text`` quotes or forwards, each on a line of its own (``[图片: <path>]``,
    ``[被回复文件: <path>]（name）``), in order; none of the topic's first message (TOPIC_ROOT_HEAD's block)."""
    found = []
    for raw in strip_topic_root(text).split("\n"):
        line = _QUOTE_MARKS.sub("", raw.strip()).strip()
        match = INLINE_LINE_RE.fullmatch(line)
        if match:
            found.append(ListedAttachment("image" if match[2] == "图片" else "file", match[4] or "", match[3].strip()))
    return found


def listed_attachments(text: str) -> list[ListedAttachment]:
    """Every file ``text`` lists: those under ATTACHMENTS_HEADER (``parse_attachment_block``), then those of the messages it
    quotes or forwards (``inline_attachments``), each path once."""
    found, seen = [], set()
    for item in [*parse_attachment_block(text), *inline_attachments(text)]:
        if item.path not in seen:
            seen.add(item.path)
            found.append(item)
    return found


# The line that tells the model where the whole of a merged forward is kept (feishu/forward.py keep_original), its brackets
# saying whether what the text leaves out is there: a file of this machine, for the model alone.
ORIGINAL_HEAD = "合并转发原始记录（含上面省略的部分）："
_ORIGINAL_NAME = ORIGINAL_HEAD.partition("（")[0]
# The same for the words a hand-on quotes when they are too long to stand in it (``quoted_or_kept``): this line, the parts of
# them the message does have, and KEPT_END.
KEPT_HEAD = "原话全文附件（共 {count} 字，只读；下面只引开头和结尾，动手前先读完它）："
KEPT_NAME = KEPT_HEAD.partition("（")[0]
KEPT_END = "（原话摘到这里，全文见上面的附件）"
INLINE_CHARS = 4000  # A quote up to this long stands in the message whole.
_KEPT_FILE = re.compile(r"original-[A-Za-z0-9][A-Za-z0-9._-]{0,95}\.md")
_KEPT_TOPIC = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
_KEPT_LINE = re.compile(re.escape(KEPT_NAME) + r"（[^）\n]*）：`([^`\n]+)`")
_ORIGINAL_LINE = re.compile(r"[ \t>]*(?:(?:" + _ORIGINAL_NAME + "|" + KEPT_NAME + r")（[^）\n]*）：`[^`\n]*`?|"
                            + re.escape(KEPT_END) + r")[ \t]*")


def without_original(text) -> str:
    """``text`` as people are shown it: without the lines that name the file a merged forward (ORIGINAL_HEAD) or a hand-on's
    quote (KEPT_HEAD) is kept in and the line that ends such a quote (KEPT_END), every other line as it is, blank ones too.
    Every place that shows a message's model text goes through here; what a model reads keeps them."""
    text = str(text or "")
    if not any(mark in text for mark in (_ORIGINAL_NAME, KEPT_NAME, KEPT_END)):
        return text
    return "\n".join(line for line in text.split("\n") if not _ORIGINAL_LINE.fullmatch(line))


def original_file(path, state_dir) -> Path | None:
    """``path`` resolved when it is where a hand-on's quote may be kept: ``topics/<topic>/incoming_media/original-<key>.md`` of
    ``state_dir``, with no symbolic link at the file or at any folder on the way down from the state directory (one there
    could name one topic and lead to another's folder); None for any other. The file need not be there."""
    path = Path(str(path or ""))
    topic = path.parent.parent.name
    if not path.is_absolute() or not _KEPT_TOPIC.fullmatch(topic) or not _KEPT_FILE.fullmatch(path.name):
        return None
    try:
        place = Path(state_dir).resolve() / "topics" / topic / MEDIA_DIR / path.name
        return place if path.resolve() == place else None
    except (OSError, RuntimeError, ValueError, TypeError):
        return None


def keep_words(state_dir, topic_id, key, text) -> Path | None:
    """``text`` kept whole for the topic ``topic_id`` as a read-only file (``original_file``) named by ``key``, the message it goes
    with: written once, again only when a second try has other words. Both are one plain path segment each, checked before
    they are put in a path: one that is not could name another message's file. None, said in the log, when the place is
    refused or cannot be written; the caller then sends the words themselves."""
    topic, name = str(topic_id or ""), f"original-{key}.md"
    path = (original_file(Path(state_dir).absolute() / "topics" / topic / MEDIA_DIR / name, state_dir)
            if _KEPT_TOPIC.fullmatch(topic) and _KEPT_FILE.fullmatch(name) else None)
    if path is None:
        _log.warning("original not kept: refused place topic=%s key=%s", topic_id, key)
        return None
    try:
        if not path.is_file() or path.read_text(encoding="utf-8") != text:
            write_private_text(path, text)
        path.chmod(0o400)
    except (OSError, UnicodeDecodeError) as exc:
        _log.warning("original not kept path=%s: %s", path, type(exc).__name__)
        return None
    return path


def quoted_or_kept(text, excerpt, keep=()) -> str:
    """The words ``text`` a message quotes, as it gives them to its model: themselves up to INLINE_CHARS, else where they are
    kept whole (``keep_words``) and what ``excerpt()`` picks of them. The one place that decides which. ``keep``:
    (state directory, the topic that gets the message, the message's key); without it, or when they cannot be kept, the
    words themselves whatever their length: they are never cut without a file that has the rest."""
    if len(text) <= INLINE_CHARS or not keep:
        return text
    path = keep_words(*keep, text)
    if path is None:
        return text
    return "\n".join((f"{KEPT_HEAD.format(count=len(text))}`{path}`", excerpt(), KEPT_END))


def with_kept_words(text, state_dir, topics) -> str:
    """``text``, a message the Bridge handed on, with each quote that was kept in a file (``quoted_or_kept``) put back whole, for
    the Bridge to read the words out of or hand them on again. ``topics``: the ids of the topics that got the message, the
    only ones whose files it may name. A quote whose file is another topic's, is not where it may be (``original_file``) or
    is gone stays as it is, the parts of the words the message has; so does one that has no KEPT_END before the next one
    starts. Never for words of anybody else's (his own message, a forward): whoever writes such lines there would choose
    the file that is read (app/butler/butler_handoff.py ``asked`` tells them apart)."""
    text = str(text or "")
    if KEPT_NAME not in text or KEPT_END not in text:
        return text
    lines, out, at = text.split("\n"), [], 0
    while at < len(lines):
        named = _KEPT_LINE.fullmatch(lines[at])
        end = next((n for n in range(at + 1, len(lines)) if lines[n] == KEPT_END or _KEPT_LINE.fullmatch(lines[n])), 0) if named else 0
        path = original_file(named[1], state_dir) if end and lines[end] == KEPT_END else None
        path = path if path is not None and path.parent.parent.name in topics else None
        try:
            whole = path.read_text(encoding="utf-8") if path is not None else None
        except (OSError, UnicodeDecodeError) as exc:
            _log.warning("kept original not read path=%s: %s", path, type(exc).__name__)
            whole = None
        out.append(lines[at] if whole is None else whole)
        at = at + 1 if whole is None else end + 1
    return "\n".join(out)


# The blocks enrich_incoming_event adds after what the user wrote, each on a line of its own.
_ADDED_BLOCKS = re.compile(r"\n[ \t]*(?:" + "|".join(re.escape(h) for h in (ATTACHMENTS_HEADER, FAILED_HEADER))
                           + "|" + _ORIGINAL_NAME + r"（[^）\n]*）：`"
                           + r"|提及信息[：:]|回复上下文[：:]|话题起始消息（背景参考）[：:]|消息中有 \d+ 个飞书文档链接)")


def split_message_words(text: str) -> tuple[str, str]:
    """Split a message's model text into (what the user wrote, Bridge-added trailing blocks)."""
    raw = "\n" + str(text or "")
    match = _ADDED_BLOCKS.search(raw)
    if match is None:
        return raw.strip(), ""
    return raw[:match.start()].strip(), raw[match.start():].strip()


# Blocks the Bridge attaches to or builds into a message's model text that an in-place reword (queue_edit) must preserve.
_REWORD_TAIL = re.compile(
    r"\n[ \t]*(?:" + "|".join(re.escape(h) for h in (ATTACHMENTS_HEADER, FAILED_HEADER))
    + r"|提及信息[：:]|回复上下文[：:]|话题起始消息（背景参考）[：:]|消息中有 \d+ 个飞书文档链接"
    + r"|群里前面的消息|合并转发消息，共 \d+ 条记录。|收到一条合并转发消息，但"
    + r"|用户在任务开始前补充[：:]|任务开始前收到后台补充[：:])"
)
_SET_ASIDE_START = "你之前问的题，用户点了“不处理”：都不回答，不表示同意或授权；没有它做不了的先放着，不用再问同样的题。"
_SET_ASIDE_PART = re.compile(
    r"^(?:用户补充回答[：:]|用户另外补充[：:]|(?:管家|负责人)转来的补充[^\n]*?[：:])"
)
_SET_ASIDE_RELAYED = re.compile(r"^(?:管家|负责人)转来的补充[^\n]*?[：:]")
_FEISHU_ATTACH_BLOCK = re.compile(
    r"\n[ \t]*(?:" + "|".join(re.escape(h) for h in (ATTACHMENTS_HEADER, FAILED_HEADER)) + r")"
)
_FEISHU_FORWARD_BLOCK = re.compile(
    r"\n[ \t]*(?:合并转发消息，共 \d+ 条记录。|收到一条合并转发消息，但)"
)
_PRE_START_SUPP = re.compile(r"\n[ \t]*(?:用户在任务开始前补充|任务开始前收到后台补充)[：:]")


def _split_set_aside(text: str, prior: str = "") -> tuple[str, str]:
    """Split a leading ``take_set_aside`` block (app/answers.py SET_ASIDE_START) from the user's own model text."""
    stripped = str(text or "").strip()
    if not stripped.startswith(_SET_ASIDE_START):
        return "", stripped
    blocks = stripped.split("\n\n")
    idx = 1
    while idx < len(blocks):
        if _SET_ASIDE_PART.match(blocks[idx].lstrip()):
            idx += 1
            continue
        later = next((j for j in range(idx + 1, len(blocks)) if _SET_ASIDE_RELAYED.match(blocks[j].lstrip())), None)
        if later is not None:
            idx = later + 1
            continue
        break
    prefix = "\n\n".join(blocks[:idx])
    rest = "\n\n".join(blocks[idx:])
    if prior and rest and rest != prior and not rest.startswith(prior + "\n\n"):
        marker = "\n\n" + prior
        pos = rest.rfind(marker)
        if pos >= 0 and (pos + len(marker) == len(rest) or rest[pos + len(marker):].startswith("\n\n")):
            prefix = f"{prefix}\n\n{rest[:pos]}"
            rest = rest[pos + 2:]
    return prefix, rest


def split_feishu_tail(user_text: str, prompt_text: str = "") -> tuple[str, str]:
    """Split a Feishu display summary tail (``附件：…`` or ``[合并转发 …]``) off ``user_text`` only when ``prompt_text``
    actually carries the corresponding attachment or merged-forward block (outside any leading ``take_set_aside`` block or
    pre-start supplement), so plain user text ending with a similar line is never misclassified."""
    cleaned = str(user_text or "").strip()
    lines = cleaned.splitlines()
    if not lines:
        return "", ""
    tail = lines[-1].strip()
    is_attach = tail.startswith("附件：")
    is_forward = tail.startswith("[合并转发 ") and tail.endswith("]")
    if not is_attach and not is_forward:
        return cleaned, ""
    _, prompt_body = _split_set_aside(prompt_text)
    raw_prompt = "\n" + prompt_body
    supp = _PRE_START_SUPP.search(raw_prompt)
    if supp is not None:
        raw_prompt = raw_prompt[:supp.start()]
    has_block = bool(_FEISHU_ATTACH_BLOCK.search(raw_prompt)) if is_attach else bool(_FEISHU_FORWARD_BLOCK.search(raw_prompt))
    if not has_block:
        return cleaned, ""
    return "\n".join(lines[:-1]).strip(), tail


def reword(text: str, *words: str, prior: str = "") -> str:
    """A message's model text ``text`` with what the user wrote put as ``words`` (parts joined by a blank line, an empty one left
    out), for editing an unstarted queued message: a leading ``take_set_aside`` block stays at the front, and the blocks the
    Bridge added after the user's words (the attachments' local paths, the mentions, the quoted message, the document-link note,
    earlier group chat, merged-forward body, and pre-start supplements) stay at the back."""
    prefix, body = _split_set_aside(text, prior=prior)
    raw = "\n" + body
    match = _REWORD_TAIL.search(raw)
    tail = raw[match.start():].strip() if match is not None else ""
    return "\n\n".join(part for part in (prefix, *words, tail) if part)


def message_words(text: str) -> str:
    """What the user wrote of a message's model text: the text before the blocks the Bridge added to it
    (attachments, failed downloads, where a merged forward is kept, the mentions with their open_ids, render_mentions, the
    quoted message, the document-link note)."""
    return split_message_words(text)[0]


def attachment_summary(images: int, files: int, failed: int, names: list[str] = ()) -> str:
    """What the bridge received, in words: never the raw keys or rendered tags."""
    parts = ([f"图片 {images} 张"] if images else []) + ([f"文件 {files} 个"] if files else [])
    text = "、".join(parts)
    if names:
        text += "（" + "、".join(names[:3]) + ("等" if len(names) > 3 else "") + "）"
    if failed:
        text += ("，" if text else "") + f"{failed} 个下载失败"
    return text


FEISHU_DOC_RE = re.compile(r"https?://[A-Za-z0-9.-]*(?:feishu\.cn|larksuite\.com|larkoffice\.com)/"  # privacy: allow 飞书公开的文档域名，不是内部名
                           r"(?:docx|docs|wiki|sheets|base|mindnotes|slides|file|drive/folder)/[A-Za-z0-9_-]+")


def document_link_note(text: str) -> str:
    """A Feishu document link is an address and a title, not the document."""
    links = list(dict.fromkeys(FEISHU_DOC_RE.findall(text)))
    if not links:
        return ""
    return (f"消息中有 {len(links)} 个飞书文档链接。桥接只取得了链接和标题，没有读取文档正文；"
            "需要正文时请按当前可用的权限读取（例如 lark-cli docs +fetch），读不到或无权限时如实说明，不要按标题推测内容。")
