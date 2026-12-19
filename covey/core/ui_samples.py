"""样张 (docs/ui.md 12 改外观先选样张): a checkpoint question's option may carry ``sample``, either the absolute path of a
CardKit JSON file (schema 2.0 or the part being compared) or an image file (or ``{"path", "caption"?}``), so the owner
compares visual options directly on the card or the web workbench without bouncing back and forth.

``carry`` reads each option's file once, when the question is registered (app/questions/checkpoint_questions.py ``defer``), and keeps
in its place what the question card draws (``{"elements": [...], "colors": {...}}`` for CardKit JSON), a controlled read-only
cached image reference (``{"kind": "image", "id", "cache", "name", ...}`` via ``stage_image``), or why it cannot
(``{"note": ...}``): a card drawn again later draws the same, whatever became of the source file. CardKit samples are made
inert (``inert``): every ``behaviors``, button callback ``value``, ``confirm`` and ``required`` is taken off, a ``form``
becomes a plain column, each ``element_id`` and ``name`` is renamed for its sample, a ``header`` becomes its title as a
bold line, and fake test images become a grey mark.

Standard library and core/card_limits.py only.
"""
from __future__ import annotations

import json
import re
from pathlib import Path, PurePosixPath

from covey.core import card_limits

FIELD = "sample"  # An option's: the path the turn wrote, then what ``carry`` kept.
MOST = 4  # Options of one question that get their sample drawn; the docs ask for 2 or 3.
FILE_BYTES = card_limits.UI_SAMPLE_FILE_BYTES  # A CardKit JSON sample file larger than this is not read.
SAMPLE_BYTES = card_limits.UI_SAMPLE_BYTES  # One sample's JSON once inert; a card is at most 30 KB (scripts/cardkit_check.py LIMITS).
SAMPLE_NODES = card_limits.UI_SAMPLE_NODES  # One sample's tagged nodes once inert; a card is at most 200.
COLORS = 40  # Custom colours (config.style.color) a sample brings at most.
# Image samples synced into the controlled read-only cache (<state>/question-samples/) and served via the authenticated web image channel.
IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff"})
IMAGE_MAX_BYTES = 10 * 1024 * 1024
IMAGE_MAX_PIXELS = 25_000_000
SAMPLE_CACHE_DIR = "question-samples"
CAPTION_CHARS = 120
NAME_CHARS = 80
CARD_PREVIEW_LINES = 8
CARD_PREVIEW_CHARS = 480
MIME_EXT = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/bmp": ".bmp",
    "image/tiff": ".tif",
}
# What a click would do, and what only a form's field may say (CardKit refuses ``required`` outside a form).
DROPPED = frozenset({"behaviors", "confirm", "form_action_type", "multi_url", "url", "required"})
_FAKE_IMAGE = re.compile(r"fake|^img_?$", re.IGNORECASE)
_FONT_TAG = re.compile(r"</?font\b[^>]*>", re.IGNORECASE)
_SAFE_NAME_CHARS = re.compile(r"[^\w.\-\u4e00-\u9fff ]+")
IMAGE_MARK = "<font color='grey'>［图］</font>"

NOT_ABSOLUTE = "样张路径不是绝对路径"
NOT_READ = "样张文件读不到"
TOO_BIG = "样张太大，没有画"
NOT_CARD = "样张文件不是卡片 JSON"
NOT_IMAGE = "样张文件不是能显示的图片格式"
IMAGE_TOO_BIG = "样张图片超过大小或像素上限，没有展示"
DENIED = "样张文件属于受限目录或软链，不能展示"
ON_DEVICE = "设备上的话题的样张文件 Bridge 读不到"
DEVICE_UNAVAILABLE = "设备暂时不可达，样张未同步"


def _clip(text: object, limit: int) -> str:
    if not isinstance(text, str):
        return ""
    clean = " ".join(text.split())
    if len(clean) <= limit:
        return clean
    return clean[: max(1, limit - 1)].rstrip() + "…"


def sample_input(raw) -> tuple[str, str]:
    """Extract ``(path, caption)`` from an uncarried ``option['sample']`` (string path or ``{path, caption?}``)."""
    if isinstance(raw, str):
        return raw.strip(), ""
    if isinstance(raw, dict) and not ("elements" in raw or "note" in raw or raw.get("kind") == "image"):
        path = raw.get("path")
        cap = raw.get("caption") if isinstance(raw.get("caption"), str) else raw.get("note")
        return (path.strip() if isinstance(path, str) else ""), _clip(cap, CAPTION_CHARS)
    return "", ""


def is_image_path(path: object) -> bool:
    """Whether ``path`` ends with a supported raster image suffix (SVG is intentionally excluded)."""
    if not isinstance(path, str) or not path.strip():
        return False
    return PurePosixPath(path.strip()).suffix.lower() in IMAGE_SUFFIXES


def safe_sample_name(name: object, mime: str = "") -> str:
    """Return a sanitized display filename without directory separators, leading dots or control chars."""
    raw = str(name or "").replace("\\", "/").rsplit("/", 1)[-1]
    cleaned = _SAFE_NAME_CHARS.sub("_", raw).strip(" ._")
    ext = MIME_EXT.get(mime, "")
    if not cleaned:
        return f"sample{ext}"
    if len(cleaned) <= NAME_CHARS:
        return cleaned
    stem, dot, suffix = cleaned.rpartition(".")
    if dot and suffix and len(suffix) <= 8:
        keep = max(1, NAME_CHARS - len(suffix) - 2)
        return f"{stem[:keep].rstrip(' ._')}….{suffix}"
    return cleaned[: NAME_CHARS - 1].rstrip(" ._") + "…"


def option_sample_error(raw, where: str) -> str:
    """Validate optional ``option['sample']`` input at checkpoint / ``project_ask`` write time; '' when valid.

    Only raw path strings or ``{"path": str, "caption"?: str}`` inputs are accepted from model turns; pre-carried
    sample structures (``kind`` / ``elements`` / ``cache`` / ``note``) are refused so turns cannot forge cached refs."""
    if raw is None:
        return ""
    if isinstance(raw, str):
        return "" if raw.strip() else f"{where}的 sample 路径不能为空"
    if isinstance(raw, dict):
        extra = set(raw) - {"path", "caption"}
        if extra:
            return f"{where}的 sample 对象只允许 path 和 caption（不支持 {', '.join(sorted(extra))}）"
        path = raw.get("path")
        if not isinstance(path, str) or not path.strip():
            return f"{where}的 sample 对象要有非空 path"
        if raw.get("caption") is not None and not isinstance(raw.get("caption"), str):
            return f"{where}的 sample.caption 要是文字"
        return ""
    return f"{where}的 sample 要是绝对路径文字或包含 path 的对象"


def has(question) -> bool:
    """Whether one of ``question``'s options carries a sample (its path or what ``carry`` kept)."""
    return isinstance(question, dict) and any(
        isinstance(option, dict) and option.get(FIELD) for option in question.get("options") or ())


def any_of(questions) -> bool:
    """Whether one of ``questions`` has an option with a sample (``has``)."""
    return any(has(question) for question in questions if isinstance(question, dict)) if isinstance(questions, list) else False


def kept(option) -> dict:
    """What ``carry`` kept of ``option``'s sample: CardKit ``{elements, colors}``, image ``{kind:'image', ...}`` or ``{note}``."""
    value = option.get(FIELD) if isinstance(option, dict) else None
    if isinstance(value, dict) and ("elements" in value or "note" in value or value.get("kind") == "image"):
        return value
    return {}


def has_image(question) -> bool:
    """Whether any option of ``question`` carries a visual image sample (carried or uncarried image path)."""
    if not isinstance(question, dict):
        return False
    for option in question.get("options") or ():
        if not isinstance(option, dict):
            continue
        carried = kept(option)
        if carried.get("kind") == "image":
            return True
        path, _ = sample_input(option.get(FIELD))
        if is_image_path(path):
            return True
    return False


def any_image(questions) -> bool:
    """Whether any question in ``questions`` carries an image sample."""
    return any(has_image(q) for q in questions if isinstance(q, dict)) if isinstance(questions, list) else False


def _collect_card_lines(value, out: list[str]) -> None:
    if len(out) >= CARD_PREVIEW_LINES:
        return
    if isinstance(value, list):
        for child in value:
            _collect_card_lines(child, out)
            if len(out) >= CARD_PREVIEW_LINES:
                return
        return
    if not isinstance(value, dict):
        return
    tag = value.get("tag")
    if tag in ("markdown", "plain_text"):
        raw = str(value.get("content") or "")
        for part in raw.splitlines():
            clean = _FONT_TAG.sub("", part).replace("**", "").strip()
            if clean:
                out.append(_clip(clean, 120))
                if len(out) >= CARD_PREVIEW_LINES:
                    return
        return
    if tag == "button":
        label = str((value.get("text") or {}).get("content") or "").strip() if isinstance(value.get("text"), dict) else ""
        if label:
            out.append(f"[{_clip(label, 40)}]")
        return
    for key in ("text", "elements", "columns"):
        if key in value:
            _collect_card_lines(value[key], out)


def card_preview(kept_sample: dict) -> dict | None:
    """Convert a carried CardKit JSON sample into a safe, compact structured text preview for the web workbench."""
    if not isinstance(kept_sample, dict) or not isinstance(kept_sample.get("elements"), list):
        return None
    elements = kept_sample["elements"]
    lines: list[str] = []
    _collect_card_lines(elements, lines)
    bounded, used = [], 0
    for line in lines:
        if bounded and used + len(line) > CARD_PREVIEW_CHARS:
            break
        bounded.append(line)
        used += len(line)
    title = bounded[0] if bounded else "卡片样张"
    body = bounded[1:] if len(bounded) > 1 else []
    return {"kind": "card", "title": title, "lines": body, "elements_count": nodes(elements)}


def _title(header) -> list:
    """A ``header``'s title and subtitle as one markdown element: the sample's title bar, which a card in a card cannot have."""
    if not isinstance(header, dict):
        return []
    words = [str((header.get(key) or {}).get("content") or "").strip() for key in ("title", "subtitle")
             if isinstance(header.get(key), dict)]
    title, sub = (words + ["", ""])[:2]
    content = "\n".join(part for part in (f"**{title}**" if title else "", f"<font color='grey'>{sub}</font>" if sub else "")
                        if part)
    return [{"tag": "markdown", "content": content}] if content else []


def inert(value, index: int, counter=None):
    """``value`` (an element or a list of them) as sample ``index`` draws it, unable to do anything (module docstring)."""
    counter = counter if counter is not None else [0]
    if isinstance(value, list):
        return [inert(child, index, counter) for child in value]
    if not isinstance(value, dict):
        return value
    tag = value.get("tag")
    if tag == "img" and _FAKE_IMAGE.search(str(value.get("img_key") or "")):
        return {"tag": "markdown", "content": IMAGE_MARK}
    if tag == "form":
        return {"tag": "column_set", "columns": [{"tag": "column", "width": "weighted", "weight": 1,
                                                  "elements": inert(value.get("elements") or [], index, counter)}]}
    out = {}
    for key, child in value.items():
        # A button's callback ``value`` (an option's is a string); a key the Bridge never sends (``_ask``, cards/ui.py).
        if key in DROPPED or key == "value" and isinstance(child, dict) or key.startswith("_"):
            continue
        if key in ("element_id", "name") and isinstance(child, str):
            counter[0] += 1
            out[key] = f"s{index}{'x' if key == 'element_id' else 'n'}{counter[0]}"
        else:
            out[key] = inert(child, index, counter)
    return out


def nodes(value) -> int:
    """The tagged nodes in ``value`` (core/card_limits.py element_count, which cards/elements.py names too)."""
    return card_limits.element_count(value)


def size(value) -> int:
    return card_limits.json_size(value)


def elements_of(data):
    """(elements, header, colours) of what a sample file holds: a card, {"elements": [...]} or a list of elements; None
    for anything else."""
    if isinstance(data, list):
        return (data, None, {}) if data else None
    if not isinstance(data, dict):
        return None
    body = data.get("body")
    elements = body.get("elements") if isinstance(body, dict) else data.get("elements")
    if not isinstance(elements, list) or not elements:
        return None
    style = (data.get("config") or {}).get("style") if isinstance(data.get("config"), dict) else None
    colors = style.get("color") if isinstance(style, dict) else None
    return elements, data.get("header"), colors if isinstance(colors, dict) else {}


def sample(data, index: int) -> dict:
    """What a question card keeps of sample ``index``, the parsed ``data`` of its file: {"elements", "colors"} or {"note"}."""
    found = elements_of(data)
    if not found or not all(isinstance(element, dict) and element.get("tag") for element in found[0]):
        return {"note": NOT_CARD}
    elements, header, colors = found
    drawn = _title(header) + inert(elements, index)
    if size(drawn) > SAMPLE_BYTES or nodes(drawn) > SAMPLE_NODES:
        return {"note": f"{TOO_BIG}（{size(drawn) // 1000} KB、{nodes(drawn)} 个元素，一版最多 "
                        f"{SAMPLE_BYTES // 1000} KB、{SAMPLE_NODES} 个：只放要比的那一块）"}
    kept_colors = {str(name): value for name, value in list(colors.items())[:COLORS]
                   if isinstance(value, dict) and re.fullmatch(r"[\w-]{1,40}", str(name))}
    return {"elements": drawn, **({"colors": kept_colors} if kept_colors else {})}


def read(path, index: int) -> dict:
    """Sample ``index`` from the file at ``path`` (``sample``); {"note"} when it cannot be read. Never raises."""
    if not isinstance(path, str) or not Path(path).is_absolute():
        return {"note": NOT_ABSOLUTE}
    try:
        file = Path(path)
        if file.stat().st_size > FILE_BYTES:
            return {"note": f"{TOO_BIG}（文件 {file.stat().st_size // 1000} KB，最多 {FILE_BYTES // 1000} KB）"}
        data = json.loads(file.read_text(encoding="utf-8"))
        return sample(data, index)
    except (OSError, ValueError, UnicodeDecodeError, RecursionError):
        return {"note": NOT_READ}


def carry(questions, *, device=False, stage_image=None, read_remote_card=None, trust_kept=False) -> list:
    """``questions`` with each option's ``sample`` path replaced by what the card or web page draws of it: the first MOST
    options with one, on a single-choice question only (the owner picks one of them); the others' taken off.
    Image samples use ``stage_image(path, caption)`` when provided; CardKit JSON samples on a remote ``device`` use
    ``read_remote_card(path, index)`` when provided, else keep ``{"note": ON_DEVICE}``. When ``trust_kept`` is False,
    pre-shaped dicts from untrusted checkpoints are never trusted verbatim. Questions without samples stay as-is."""
    out = []
    for question in questions:
        if not has(question):
            out.append(question)
            continue
        single = not (question.get("multiple") or question.get("multiSelect"))
        drawn, options = 0, []
        for option in question.get("options") or ():
            if not isinstance(option, dict) or not option.get(FIELD):
                options.append(option)
                continue
            rest = {key: value for key, value in option.items() if key != FIELD}
            if not single or drawn >= MOST:
                options.append(rest)
                continue
            already = kept(option) if trust_kept else {}
            if already:
                options.append({**rest, FIELD: already})
                drawn += 1
                continue
            raw = option[FIELD]
            raw_path, caption = sample_input(raw)
            if not raw_path:
                carried = {"note": NOT_ABSOLUTE}
            elif is_image_path(raw_path):
                if callable(stage_image):
                    carried = stage_image(raw_path, caption)
                else:
                    carried = {
                        "kind": "image",
                        "note": ON_DEVICE if device else NOT_READ,
                        "source": "device" if device else "local",
                        **({"caption": caption} if caption else {}),
                    }
            elif device:
                carried = read_remote_card(raw_path, drawn) if callable(read_remote_card) else {"note": ON_DEVICE}
            else:
                carried = read(raw_path, drawn)
            options.append({**rest, FIELD: carried})
            drawn += 1
        out.append({**question, "options": options})
    return out
