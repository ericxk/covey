"""一键反馈的记录与状态 (docs/usage.md 一键反馈, app/turns/feedback.py): one record a report, <state>/feedback/F<n>.json, and the
folder <state>/feedback/F<n>/ beside it with its brief and the pictures the owner masked themselves.

- What a record keeps is what was collected when it came in (``Draft``): the category, the owner's words, the topic and the
  turn, the version, the Harness and model, the turn's diagnosis block (app/turns/diag_summary.py, secrets hidden) and its
  last steps. Words pass ``redact`` here once more, whoever collected them: a record never holds a token in the clear. No
  whole log is kept, and a picture is only one the owner sent through the page's annotator, never "masked" here.
- Its state moves forward along ``TRANSITIONS`` only (received → investigating → concluded → merged → released, or wontfix
  from any but the last two); a later state may be reached at once (a fix landed before anyone wrote a conclusion), an
  ended one (``ENDED``) never moves again, and every move is in ``history``.
- ``links`` are the topics that work on it: the ones the butler's turn opened or handed it to, and any that wrote
  ``feedback`` into its checkpoint (``wanted``); the merge and the release are read from their deliveries.
- ``notified`` is the states the reporter was told of: ``claim_notice`` writes one under the record's lock before the message
  goes (AGENTS.md rule 1), so a state is told once at most.

Only the Bridge writes these (its card clicks, slash command, web operations, the after-turn collect and the follow-up
thread); every write holds the record's shared lock (``resource_lock("record", path)``).
"""
from __future__ import annotations

import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from covey.core.locks import resource_lock
from covey.core.state import read_for_write, read_object, write_json
from covey.core.text import redact

FOLDER = "feedback"
ID = re.compile(r"F([1-9][0-9]{0,6})")
NEW_LOCK = "new"  # The lock that hands out numbers (``create``).

RECEIVED, INVESTIGATING, CONCLUDED, MERGED, RELEASED, WONTFIX = (
    "received", "investigating", "concluded", "merged", "released", "wontfix")
STATE_WORDS = {RECEIVED: "已收到", INVESTIGATING: "排查中", CONCLUDED: "有结论", MERGED: "修复已合入", RELEASED: "已上线",
               WONTFIX: "不修"}
STATES = tuple(STATE_WORDS)
ENDED = frozenset({RELEASED, WONTFIX})
TRANSITIONS = {
    RECEIVED: frozenset({INVESTIGATING, CONCLUDED, MERGED, RELEASED, WONTFIX}),
    INVESTIGATING: frozenset({CONCLUDED, MERGED, RELEASED, WONTFIX}),
    CONCLUDED: frozenset({MERGED, RELEASED, WONTFIX}),
    MERGED: frozenset({RELEASED}),
    RELEASED: frozenset(),
    WONTFIX: frozenset(),
}
# What a topic may write in its checkpoint's ``feedback`` (``wanted``): nothing (it works on it), or the end of a look.
TOPIC_STATES = (CONCLUDED, WONTFIX)

CATEGORY_WORDS = {"bug": "出错了", "stuck": "停住了", "slow": "太慢", "ux": "不好用", "idea": "建议", "other": "其他"}
CATEGORIES = tuple(CATEGORY_WORDS)
VIA_WORDS = {"card": "任务卡", "slash": "飞书 /反馈", "web": "网页"}
VIAS = tuple(VIA_WORDS)
LINK_ROLES = ("opened", "checkpoint")  # The butler's turn opened or fed it; it wrote ``feedback`` itself.

TEXT_CHARS = 2000  # The owner's words.
SUMMARY_CHARS = 800  # A conclusion or a reason not to fix.
NOTE_CHARS = 200  # A history line's note.
STEP_CHARS = 160
STEPS_KEPT = 8
DIAG_CHARS = 6000
IMAGES_MAX = 3
IMAGE_BYTES = 10 * 1024 * 1024
IMAGE_MIMES = ("image/png", "image/jpeg", "image/webp")
HISTORY_KEPT = 20
LIST_MAX = 50  # Records the web page lists, newest first.
BRIEF = "brief.md"


class Refused(ValueError):
    """A report that cannot be taken as it is: the words say why, for the owner."""


@dataclass(frozen=True)
class Draft:
    """What a report brings in (app/turns/feedback.py collects it): checked and cleaned by ``create``."""

    category: str
    text: str
    via: str
    reporter: str = ""  # The owner's open_id (only the owner reports: app/access.py is_owner).
    chat_id: str = ""  # Where the owner reported it, and where the butler's turn runs.
    topic_id: str = ""
    topic_label: str = ""
    job_id: int = 0
    job_key: str = ""
    harness: str = ""
    model: str = ""
    version: str = ""
    diag: str = ""  # app/turns/diag_summary.py summary: secrets hidden, each field cut short.
    steps: tuple = ()  # The turn's last steps, a line each.


@dataclass(frozen=True)
class Ask:
    """A topic's checkpoint ``feedback`` (``wanted``): the report it works on, and, at the end of its look, ``state`` (one of
    TOPIC_STATES) with ``summary``."""

    id: str
    state: str = ""
    summary: str = ""


@dataclass(frozen=True)
class WebAsk:
    """The page's ``feedback_submit`` payload checked (``request``): the pictures as the page listed them ({id, name, mime, size})."""

    category: str
    text: str
    job_id: int = 0
    files: tuple = ()


WEB_KEYS = frozenset({"category", "text", "job_id", "files", "masked"})


def request(payload) -> WebAsk:
    """The page's ``feedback_submit`` payload (data contract v107) checked once: ``category`` one of CATEGORIES, ``text`` at most
    TEXT_CHARS, ``job_id`` a turn's number, ``files`` at most IMAGES_MAX pictures of IMAGE_MIMES within IMAGE_BYTES each, and with
    any picture ``masked: true`` (the owner masked them in the page's annotator: nothing here masks a picture). Refused says what is
    wrong."""
    extra = sorted(set(payload) - WEB_KEYS)
    if extra:
        raise Refused(f"feedback_submit 不认识 {extra[0][:20]}")
    category, text = payload.get("category"), payload.get("text", "")
    if category not in CATEGORY_WORDS:
        raise Refused(f"分类只能是 {'、'.join(CATEGORIES)} 之一")
    if not isinstance(text, str) or len(text.strip()) > TEXT_CHARS:
        raise Refused(f"描述要是 {TEXT_CHARS} 字以内的文字")
    job_id = payload.get("job_id", 0)
    if isinstance(job_id, bool) or not isinstance(job_id, int) or job_id < 0:
        raise Refused("job_id 要是任务号")
    files = payload.get("files", [])
    if not isinstance(files, list) or len(files) > IMAGES_MAX:
        raise Refused(f"一次最多带 {IMAGES_MAX} 张截图")
    for each in files:
        size = each.get("size") if isinstance(each, dict) else None
        if not isinstance(each, dict) or each.get("mime") not in IMAGE_MIMES:
            raise Refused("截图只收 PNG、JPEG、WebP")
        if isinstance(size, bool) or not isinstance(size, int) or not 0 < size <= IMAGE_BYTES:
            raise Refused(f"每张截图不能超过 {IMAGE_BYTES // 1024 // 1024} MB")
    if files and payload.get("masked") is not True:
        raise Refused("截图要先在标注里把密钥、账号这类信息涂掉，确认打过码再交")
    return WebAsk(category, text.strip(), job_id, tuple(files))


IMAGE_HEADS = ((b"\x89PNG\r\n\x1a\n", "image/png"), (b"\xff\xd8\xff", "image/jpeg"))


def image_kind(head: bytes) -> str:
    """The IMAGE_MIMES type the first bytes of a file say it is; '' for anything else."""
    for magic, mime in IMAGE_HEADS:
        if head.startswith(magic):
            return mime
    return "image/webp" if head[:4] == b"RIFF" and head[8:12] == b"WEBP" else ""


def folder(state_dir) -> Path:
    return Path(state_dir) / FOLDER


def path(state_dir, fid) -> Path:
    return folder(state_dir) / f"{fid}.json"


def files_dir(state_dir, fid) -> Path:
    """The report's own folder: its brief and its pictures."""
    return folder(state_dir) / str(fid)


def masked(value, limit) -> str:
    """``value`` as text with what looks like a secret hidden, its blank ends gone, at most ``limit`` characters with "…" when
    cut. Lines are kept: the owner's words and a conclusion read as written."""
    text = redact(value).strip()
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def number(fid) -> int:
    """The number of ``fid`` ("F12" → 12); 0 when it is not a report's id."""
    found = ID.fullmatch(str(fid or ""))
    return int(found[1]) if found else 0


def read(state_dir, fid) -> dict:
    """The record of ``fid``; {} when there is none or it cannot be read."""
    return read_object(path(state_dir, fid)) if number(fid) else {}


def records(state_dir) -> list[dict]:
    """Every record, newest first."""
    base = folder(state_dir)
    if not base.is_dir():
        return []
    found = []
    for each in base.glob("F*.json"):
        if number(each.stem):
            record = read_object(each)
            if record.get("id") == each.stem:
                found.append(record)
    return sorted(found, key=lambda record: number(record["id"]), reverse=True)


def open_records(state_dir) -> list[dict]:
    """The records whose state may still move."""
    return [record for record in records(state_dir) if record.get("state") not in ENDED]


def _clean(draft: Draft) -> dict:
    """The fields of a new record from ``draft``, checked: Refused says what is wrong."""
    if draft.category not in CATEGORY_WORDS:
        raise Refused(f"分类只能是 {'、'.join(CATEGORIES)} 之一")
    if draft.via not in VIA_WORDS:
        raise Refused("反馈的来路不对")
    text = masked(draft.text, TEXT_CHARS)
    if not text and not draft.topic_id:
        raise Refused("写一句遇到了什么问题")
    steps = [masked(" ".join(str(step).split()), STEP_CHARS) for step in draft.steps if str(step).strip()]
    return {"category": draft.category, "text": text, "via": draft.via, "reporter": draft.reporter,
            "chat_id": draft.chat_id, "topic_id": draft.topic_id, "topic_label": draft.topic_label,
            "job_id": int(draft.job_id or 0), "job_key": draft.job_key, "harness": draft.harness, "model": draft.model,
            "version": masked(draft.version, 300), "diag": masked(draft.diag, DIAG_CHARS),
            "steps": steps[-STEPS_KEPT:]}


def create(state_dir, draft: Draft, now: float, images=()) -> dict:
    """A new record of ``draft`` in state RECEIVED, its number the next one; ``images`` (paths of pictures already taken in,
    at most IMAGES_MAX) are moved into its folder. The record as written; Refused when the draft cannot be taken."""
    fields = _clean(draft)
    images = list(images)
    if len(images) > IMAGES_MAX:
        raise Refused(f"一次最多带 {IMAGES_MAX} 张截图")
    base = folder(state_dir)
    base.mkdir(parents=True, exist_ok=True)
    with resource_lock("record", base / NEW_LOCK):
        n = max((number(each.stem) for each in base.glob("F*.json")), default=0) + 1
        fid = f"F{n}"
        own = files_dir(state_dir, fid)
        own.mkdir(parents=True, exist_ok=True)
        kept = []
        for index, image in enumerate(images, 1):
            image = Path(image)
            target = own / f"image-{index}{image.suffix.lower() or '.png'}"
            shutil.move(str(image), str(target))
            kept.append({"name": target.name, "size": target.stat().st_size})
        record = {"id": fid, "n": n, **fields, "images": kept, "state": RECEIVED, "created_at": now, "updated_at": now,
                  "history": [{"state": RECEIVED, "at": now, "note": ""}], "notified": [RECEIVED], "links": [],
                  "conclusion": "", "handoff": {}}
        write_json(path(state_dir, fid), record, ensure_ascii=False, indent=2)
    return record


def change(state_dir, fid, edit) -> dict:
    """``edit(record)`` under the record's lock: the dict it returns is written (and returned), None writes nothing and
    returns the record as it is. {} without the record; Unreadable (core/state.py) when it cannot be read."""
    target = path(state_dir, fid)
    with resource_lock("record", target):
        current = read_for_write(target)
        if not current:
            return {}
        new = edit(dict(current))
        if new is None:
            return current
        write_json(target, new, ensure_ascii=False, indent=2)
        return new


def moved(record, to, now, note="") -> dict | None:
    """``record`` moved to state ``to`` (TRANSITIONS), with a history line; None when it may not move there (the same state,
    an ended one, or backwards)."""
    if to not in TRANSITIONS.get(record.get("state"), ()):
        return None
    history = [*record.get("history", []), {"state": to, "at": now, "note": masked(note, NOTE_CHARS)}]
    return {**record, "state": to, "updated_at": now, "history": history[-HISTORY_KEPT:]}


def advance(state_dir, fid, to, now, *, note="", conclusion="") -> tuple[dict, bool]:
    """Move ``fid`` to ``to`` (``moved``), keeping ``conclusion`` (a summary, or why not to fix) when given: (the record,
    whether it moved). A conclusion given where the state cannot move is still kept when the record has none yet."""
    changed = [False]

    def edit(record):
        kept = masked(conclusion, SUMMARY_CHARS)
        new = moved(record, to, now, note)
        if new is None:
            return {**record, "conclusion": kept, "updated_at": now} if kept and not record.get("conclusion") else None
        changed[0] = True
        return {**new, "conclusion": kept} if kept else new

    return change(state_dir, fid, edit), changed[0]


def link(state_dir, fid, topic_id, label, role, now) -> tuple[dict, bool]:
    """``topic_id`` (its T label) added to ``fid``'s links as ``role`` (LINK_ROLES): (the record, whether it was new)."""
    added = [False]

    def edit(record):
        if not topic_id or any(row.get("topic_id") == topic_id for row in record.get("links", [])):
            return None
        added[0] = True
        row = {"topic_id": topic_id, "label": label, "role": role, "at": now}
        return {**record, "links": [*record.get("links", []), row], "updated_at": now}

    return change(state_dir, fid, edit), added[0]


def handed(state_dir, fid, now, **fields) -> dict:
    """``fields`` (state, message_id, butler_job, why) merged into ``fid``'s ``handoff``: what became of its hand-on."""
    return change(state_dir, fid, lambda record: {**record, "handoff": {**record.get("handoff", {}), **fields, "at": now}})


def due_notice(record) -> str:
    """The state the reporter has not been told of yet ('' when none): only the newest counts, the ones a report jumped past
    are never told one by one."""
    state = record.get("state")
    return state if state in STATE_WORDS and state not in record.get("notified", []) else ""


def claim_notice(state_dir, fid, state) -> bool:
    """Whether ``state`` is ``fid``'s state and nobody told the reporter of it yet: marked told (with every state before it)
    under the record's lock before the message goes, so it goes once at most."""
    claimed = [False]

    def edit(record):
        if record.get("state") != state or state in record.get("notified", []):
            return None
        claimed[0] = True
        order = STATES.index(state)
        told = {*record.get("notified", []), *(name for name in STATES[:order] if name != WONTFIX), state}
        return {**record, "notified": [name for name in STATES if name in told]}

    change(state_dir, fid, edit)
    return claimed[0]


def wanted(checkpoint) -> Ask | None:
    """A checkpoint's ``feedback`` ({"id": "F12", "state"?: one of TOPIC_STATES, "summary"?}) as an Ask; None when it has none
    or it cannot be read (an id that is no report's, a state a topic may not write)."""
    raw = (checkpoint or {}).get("feedback")
    if not isinstance(raw, dict) or not number(raw.get("id")):
        return None
    state = raw.get("state") or ""
    if state and state not in TOPIC_STATES:
        return None
    summary = raw.get("summary") if isinstance(raw.get("summary"), str) else ""
    return Ask(str(raw["id"]), state, masked(summary, SUMMARY_CHARS))


def topic_ref(record) -> dict | None:
    """The topic a report came from as the page shows it: {key, label}; None without one."""
    topic = record.get("topic_id") or ""
    return {"key": topic, "label": record.get("topic_label") or ""} if topic else None


def view(record) -> dict:
    """A record as the web page lists it (data contract v107 ``FeedbackItem``): no open_id, no chat, no local path, no
    diagnosis block; what the owner wrote, where it came from and where it is."""
    state = record.get("state") or RECEIVED
    return {
        "id": record["id"], "n": int(record.get("n") or number(record["id"])), "state": state,
        "state_words": STATE_WORDS.get(state, state), "category": record.get("category") or "other",
        "category_words": CATEGORY_WORDS.get(record.get("category"), "其他"), "text": record.get("text") or "",
        "via": record.get("via") or "web", "topic": topic_ref(record), "job_id": int(record.get("job_id") or 0),
        "images": len(record.get("images") or ()), "conclusion": record.get("conclusion") or "",
        "links": [{"key": row["topic_id"], "label": row.get("label") or ""} for row in record.get("links", [])],
        "handed": (record.get("handoff") or {}).get("state") or "",
        "history": [{"state": row["state"], "words": STATE_WORDS.get(row["state"], row["state"]), "at": row["at"],
                     "note": row.get("note") or ""} for row in record.get("history", [])],
        "created_at": record.get("created_at") or 0, "updated_at": record.get("updated_at") or 0,
    }


def listing(state_dir) -> dict:
    """The web page's 我的反馈 (data contract v107 ``FeedbackData``): the newest LIST_MAX records' views, the count of all of
    them, and the choices and limits its form uses."""
    found = records(state_dir)
    return {"items": [view(record) for record in found[:LIST_MAX]], "total": len(found),
            "categories": [{"key": key, "words": words} for key, words in CATEGORY_WORDS.items()],
            "limits": {"text": TEXT_CHARS, "images": IMAGES_MAX, "image_bytes": IMAGE_BYTES, "image_mimes": list(IMAGE_MIMES)}}


def stamps(state_dir) -> tuple:
    """What says the records changed (each file's name, size and mtime), for the web page's push."""
    base = folder(state_dir)
    if not base.is_dir():
        return ()
    found = []
    for each in base.glob("F*.json"):
        try:
            stat = each.stat()
        except OSError:
            continue
        found.append((each.name, stat.st_size, stat.st_mtime_ns))
    return tuple(sorted(found))
