"""The images of a turn on the web page (docs/web.md, COVEY_WEB=1, data contract v19): the ones the owner sent with his
words and the ones a task showed him (its checkpoint's ``show_images``), sent up once each, and the turn says which by id alone.

- Which: an owner line's images are the files its words list under "收到的附件" (feishu/media.py), those of the messages it quotes
  or forwards, or name in plain words (a hand-on that quotes a screenshot), and only files in a topic's ``incoming_media/`` of this
  state directory; a task's are its checkpoint's
  ``show_images`` (app/turns/turn_images.py ``wanted``), none of a task on a device. At most PER_TURN a turn, none over MAX_SOURCE bytes.
- Sent: a thumbnail (long side THUMB_SIDE) and a large one (FULL_SIDE), WebP, each at most as many bytes as the page takes in one image
  (``Client.image_bytes``: MAX_PART to a page that does not say, so the request stays under its 1 MiB body limit; up to 3 MB to one of
  data contract v44 that says more); Pillow makes them. Without Pillow a PNG, JPEG, WebP or GIF of at most that many bytes goes up as it is, both
  sizes the same file; a larger one is not sent. The id is the SHA-256 of the file (its first ID_CHARS hex digits): the same image goes
  up once. The page keeps an image KEEP_DAYS after the message it came with (``expires_at``), and so does this side: an image of an
  older message is not sent and its ref says ``gone``. The same image in a later message (a screenshot shown again, a picture sent
  twice) needs the page to keep it longer: it goes up again with the later expiry (the page keeps the later one) once that is more than
  EXTEND_SLACK later than what the page has, and a ref to an image the page has already dropped waits for that upload, so the page is
  never asked for an image it no longer has while its message is younger than KEEP_DAYS.
- Never on the page: a local path. ``scrub`` takes them out of the words (the attachment blocks become their "附件：…" line).
- ``<state>/web/images.json``: the ids the page has (with their size and expiry) and which file was which id, so a restart neither
  sends nor hashes them again."""
from __future__ import annotations

import base64
import contextlib
import functools
import hashlib
import io
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from covey.app.turns.turn_images import wanted
from covey.core import web_sync
from covey.core.attachments import (ATTACHMENT_LINE_RE, ATTACHMENTS_HEADER, ATTACHMENTS_HINT, FAILED_HEADER, attachment_summary,
                                    listed_attachments, strip_topic_root)
from covey.core.checkpoint import read_checkpoint
from covey.core.state import read_object, write_json
from covey.feishu.message_parts import (is_card_fallback_image_file, is_card_fallback_image_id,
                                        strip_card_fallback_lines)

LEDGER_FILE = "images.json"
PER_TURN = 9
MAX_SOURCE = 20 * 1024 * 1024
MAX_PART = web_sync.IMAGE_PART  # Bytes of one encoded image to a page that does not say its limits: base64 in its request stays under 1 MiB.
THUMB_SIDE, FULL_SIDE = 480, 2048
MAX_PIXELS = 60_000_000
ID_CHARS = 32
KEEP_DAYS = 90
EXTEND_SLACK = 86400  # Seconds: a later message's expiry this much past the page's sends the image again (WebImages.lasts).
UPLOADS_PER_STEP = 8  # Images sent in one push step, and at most UPLOAD_SECONDS of it: a step must keep moving (web_sync STUCK_SECONDS).
UPLOAD_SECONDS = 20.0
TOUCH_UPLOAD_SECONDS = 8.0  # The touch's upload of what the page just sent (web_sync.WebSync.touch_once): its step is stuck after 15 s.
PUT_WAIT = 5.0  # Seconds a plugin's chat picture waits for another upload to let go of the images (WebImages.put_bytes).
PUT_BATCH_WORKERS = 4  # Parallel image encode/upload workers for avatar batches.
PLUGIN_KEEP_DAYS = 7  # A plugin's chat picture is asked for again after this: the plugin still has it.
FILES_KEPT = 20000
BAD_KEPT = 2000
MEDIA = "incoming_media"
RAW_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif"}
# A path to a received file in plain words (a hand-on's "截图: /…/incoming_media/x.png"), in backquotes or not.
# Backquoted paths allow parentheses directly (web_files.UNSAFE permits () and （） in uploaded filenames); bare paths
# allow balanced parenthesized segments inside the filename while still stopping before an outer closing paren or bracket.
PATH_RE = re.compile(
    r"`(/[^`\n]*/" + MEDIA + r"/[^`\n]+)`"
    r"|(/[^\s`'\"<>()（）\[\]]*/" + MEDIA + r"/(?:[^\s`'\"<>()（）\[\]，。；]|\([^\s`'\"<>()（）\[\]，。；]+\)|（[^\s`'\"<>()（）\[\]，。；]+）)+)"
)
IMAGE_WORD = "（图片）"
CARD_PLACEHOLDER_WORD = "[卡片消息]"
# Owner lines cleaned for the page (``scrub``, ``clean_card_fallback``), kept by their words: a running lead's whole history (hundreds
# of lines) is built again every second, and the same words come out the same each time (12-09: 3 % of the Bridge's CPU).
TEXTS_KEPT = 8192
_ATTACHMENT_IMAGE_RE = re.compile(r"^附件：图片 (\d+) 张(?:、(.+))?$")
_ATTACHMENT_IMAGE_FAILED_RE = re.compile(r"^附件：图片 (\d+) 张(，.+)$")

try:  # Pillow is optional: without it only small images go up as they are.
    from PIL import Image, ImageOps
except ImportError:  # pragma: no cover - depends on the machine
    Image = ImageOps = None


class BadImage(ValueError):
    """A file that is not sent: unreadable, not an image, too large."""


def scrub(text) -> str:
    """``text`` without local paths of received files: each "收到的附件" block becomes its "附件：…" line (none when the line before
    already is one, as a display text's is), a "附件下载失败" block the count of what failed, any other path to a received file
    IMAGE_WORD. The same words give the same line: kept (TEXTS_KEPT)."""
    return _scrubbed(str(text or ""))


@functools.lru_cache(maxsize=TEXTS_KEPT)
def _scrubbed(text: str) -> str:
    lines = text.split("\n")
    out, i = [], 0
    while i < len(lines):
        line = lines[i]
        head = line.strip()
        if head in (ATTACHMENTS_HEADER, FAILED_HEADER):
            images = files = failed = 0
            i += 1
            while i < len(lines):
                item = lines[i].strip()
                if not item:
                    i += 1
                    continue
                if head == ATTACHMENTS_HEADER and (match := ATTACHMENT_LINE_RE.fullmatch(item)):
                    images, files = (images + 1, files) if match[1] == "图片" else (images, files + 1)
                elif head == ATTACHMENTS_HEADER and item == ATTACHMENTS_HINT:
                    pass
                elif head == FAILED_HEADER and item.startswith("- "):
                    failed += 1
                else:
                    break
                i += 1
            summary = attachment_summary(images, files, failed)
            before = next((each for each in reversed(out) if each.strip()), "")
            if summary and not (head == ATTACHMENTS_HEADER and before.startswith("附件：")):
                out.append(f"附件：{summary}")
            continue
        out.append(PATH_RE.sub(IMAGE_WORD, line))
        i += 1
    return "\n".join(out).rstrip()


def clean_card_fallback(text, dropped_images: int = 0) -> str:
    """Remove standalone Feishu card upgrade fallback lines from displayed owner text and adjust
    ``附件：图片 N 张`` summary lines by ``dropped_images`` filtered fallback placeholders. Kept by its words (TEXTS_KEPT)."""
    return _without_fallback(str(text or ""), max(0, int(dropped_images or 0)))


@functools.lru_cache(maxsize=TEXTS_KEPT)
def _without_fallback(raw: str, dropped_images: int) -> str:
    cleaned = strip_card_fallback_lines(raw)
    changed = cleaned != raw
    remaining = dropped_images
    if remaining and cleaned:
        out = []
        for line in cleaned.split("\n"):
            stripped = line.strip()
            match = (_ATTACHMENT_IMAGE_RE.fullmatch(stripped) or _ATTACHMENT_IMAGE_FAILED_RE.fullmatch(stripped)) if remaining else None
            if match:
                count = int(match.group(1))
                rest = match.group(2) or ""
                taken = min(count, remaining)
                left = count - taken
                remaining -= taken
                changed = True
                if left:
                    sep = "" if rest.startswith("，") else ("、" if rest else "")
                    out.append(f"附件：图片 {left} 张{sep}{rest}")
                elif rest:
                    out.append(f"附件：{rest.lstrip('，')}")
                continue
            out.append(line)
        cleaned = "\n".join(out).strip()
    if not cleaned and (changed or dropped_images > 0):
        return CARD_PLACEHOLDER_WORD
    return cleaned


def listed(text) -> str:
    """The images ``text`` lists (a task's prompt): under "收到的附件" and those of the messages it quotes or forwards
    (core/attachments.py listed_attachments), one backquoted path a line; '' for none."""
    return "\n".join(f"`{item.path}`" for item in listed_attachments(text) if item.kind == "image")


def _is_fallback_sent(path, ident="") -> bool:
    if ident:
        return is_card_fallback_image_id(ident)
    return is_card_fallback_image_file(path)


def media_paths(text, state) -> list[Path]:
    """The received images ``text`` names (its attachment blocks and plain paths), in order, once each: files in
    ``<state>/topics/<topic>/incoming_media/`` only, skipping TOPIC_ROOT_HEAD background blocks."""
    root = Path(state).resolve() / "topics"
    found, seen = [], set()
    for match in PATH_RE.finditer(strip_topic_root(str(text or ""))):
        raw = match.group(1) or match.group(2)
        path = Path(raw)
        if path.suffix.lower() not in RAW_TYPES and path.suffix.lower() not in (".bmp", ".tif", ".tiff"):
            continue
        try:
            real = path.resolve()
        except (OSError, RuntimeError):
            continue
        if real.parent.name != MEDIA or real.parent.parent.parent != root or real in seen:
            continue
        seen.add(real)
        found.append(real)
    return found[:PER_TURN]


def encode(path, max_part=MAX_PART) -> tuple:
    """(width, height, thumb, full, mime) of the image at ``path``, each at most ``max_part`` bytes: WebP bytes from Pillow, or the
    file itself without it."""
    path = Path(path)
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise BadImage(type(exc).__name__) from None
    if not 0 < size <= MAX_SOURCE:
        raise BadImage("size")
    if Image is None:
        mime = RAW_TYPES.get(path.suffix.lower())
        if mime is None or size > max_part:
            raise BadImage("no Pillow")
        data = path.read_bytes()
        return 0, 0, data, data, mime
    return _encoded(path, max_part)


def encode_bytes(data: bytes, mime: str, max_part=MAX_PART, *, thumb_only: bool = False) -> tuple:
    """``encode`` for a picture already read into memory (a plugin's chat picture), of the type ``mime`` its bytes say."""
    if not 0 < len(data) <= MAX_SOURCE:
        raise BadImage("size")
    if Image is None:
        if mime not in RAW_TYPES.values() or len(data) > max_part:
            raise BadImage("no Pillow")
        return 0, 0, data, (None if thumb_only else data), mime
    return _encoded(io.BytesIO(data), max_part, thumb_only=thumb_only)


def _encoded(source_file, max_part, thumb_only: bool = False) -> tuple:
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    try:
        with Image.open(source_file) as source:
            source.seek(0)
            image = ImageOps.exif_transpose(source)
            image.load()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise BadImage(type(exc).__name__) from None
    if image.mode not in ("RGB", "RGBA"):
        image = image.convert("RGBA" if "A" in image.mode or "transparency" in image.info else "RGB")
    width, height = image.size
    thumb = _webp(image, THUMB_SIDE, 80, max_part)
    full = None if thumb_only else _webp(image, FULL_SIDE, 85, max_part)
    return width, height, thumb, full, "image/webp"


def _webp(image, side, quality, max_part=MAX_PART) -> bytes:
    """``image`` within ``side`` × ``side`` as WebP, at ``quality`` or lower (and smaller) until it is at most ``max_part`` bytes."""
    while True:
        copy = image.copy()
        copy.thumbnail((side, side))
        buffer = io.BytesIO()
        copy.save(buffer, "WEBP", quality=quality, method=4)
        data = buffer.getvalue()
        if len(data) <= max_part or side < 256:
            return data
        if quality > 60:
            quality -= 10
        else:
            side = int(side * 0.8)


def _upload_parts(client, ident: str, expires: float, encoded: tuple, moved=None, *, thumb_only: bool = False) -> tuple[int, int]:
    width, height, thumb, full, mime = encoded
    parts = (("thumb", thumb),) if thumb_only else (("thumb", thumb), ("full", full))
    for part, data in parts:
        try:
            client.request("POST", "/sync/image", {"id": ident, "v": part, "mime": mime, "w": width, "h": height,
                                                   "expires_at": int(expires), "data": base64.b64encode(data).decode()})
        except Exception as exc:
            if getattr(exc, "status", 0) in (400, 413):
                raise BadImage(f"refused {exc.status}") from None
            raise
        if moved is not None:
            moved()
    return width, height


def file_id(path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()[:ID_CHARS]


def resolve_local_files(state_dir, image_ids) -> list[tuple[str, Path]]:
    """Resolve previously synced web image ids back to readable local files inside ``state_dir`` via
    ``<state>/web/images.json`` (used when forwarding a turn's existing images to a project lead without re-uploading)."""
    wanted_ids = list(dict.fromkeys(
        ident for x in (image_ids or ())
        if (ident := str(x).strip().lower()) and not is_card_fallback_image_id(ident)
    ))[:PER_TURN]
    if not wanted_ids:
        return []
    state = Path(state_dir).resolve()
    data = read_object(state / web_sync.FOLDER / LEDGER_FILE)
    files = data.get("files") if isinstance(data.get("files"), dict) else {}
    by_id: dict[str, Path] = {}
    for raw_path, meta in files.items():
        if not (isinstance(meta, list) and len(meta) == 3):
            continue
        img_id = str(meta[2] or "").strip().lower()
        if img_id not in wanted_ids or img_id in by_id:
            continue
        try:
            real = Path(raw_path).resolve()
            if state not in real.parents or not real.is_file():
                continue
            if not 0 < real.stat().st_size <= MAX_SOURCE:
                continue
        except OSError:
            continue
        by_id[img_id] = real
    return [(img_id, by_id[img_id]) for img_id in wanted_ids if img_id in by_id]


class WebImages:
    """The images of the turns the push builds: ``refs`` says what a turn carries and remembers what is still to be sent;
    ``upload`` sends some of it and says which topics to build again. The quick looks' thread and the pass's both build turns
    (app/web/web_sync.py): what they change here is one dict entry at a time (a file's id, a pending image), which needs no lock. The
    pass's thread uploads, and so does the touch's, the images of the topics the page just acted on (an image the owner sent there is
    on the page within seconds, not after a pass step slowed by the network disk): one at a time (``lock``), which alone changes
    ``ids`` and ``bad`` and saves."""

    def __init__(self, state, log=None) -> None:
        self.state = Path(state)
        self.log = log
        self.loaded = False
        self.ids = {}  # id -> [width, height, expires_at]: on the page.
        self.files = {}  # str(path) -> [size, mtime_ns, id]
        self.bad = {}  # id -> why it is not sent (not an image, too large, refused)
        self.pending = {}  # str(path) -> (topic, expires_at), in the order the turns asked; the latest expiry a turn asked for
        self.unextended = set()  # ids on the page the page refused to take again (a later expiry): not asked again in this process
        self.thumb_only_ids = set()  # ids uploaded with thumb_only=True in this process (upgraded if full is requested later)
        self.checkpoints = {}  # (checkpoint path, mtime_ns) -> [(path, note)]
        self.named = {}  # an owner line's words -> media_paths of them (a hot topic is built every second: no path resolved again)
        self.backfilled = 0.0  # When every topic's turns were built once with their images (the first pass after this came).
        self.changed = False
        self.lock = threading.RLock()  # An upload, and a save, one at a time (the pass's thread and the touch's).
        self.load()

    # -- the ledger -----------------------------------------------------------------------------------------------------

    def path(self) -> Path:
        return self.state / web_sync.FOLDER / LEDGER_FILE

    def load(self) -> None:
        self.loaded = True
        data = read_object(self.path())
        ids, files, bad = data.get("ids"), data.get("files"), data.get("bad")
        self.ids = {key: value for key, value in (ids if isinstance(ids, dict) else {}).items()
                    if isinstance(value, list) and len(value) == 3}
        self.files = {key: value for key, value in (files if isinstance(files, dict) else {}).items()
                      if isinstance(value, list) and len(value) == 3}
        self.bad = dict(bad) if isinstance(bad, dict) else {}
        self.backfilled = data.get("backfilled") if isinstance(data.get("backfilled"), (int, float)) else 0.0

    def save(self, now=None) -> None:
        with self.lock:
            if not self.changed:
                return
            now = time.time() if now is None else now
            self.ids = {key: value for key, value in self.ids.items() if (value[2] or now) >= now - 30 * 86400}
            if len(self.files) > FILES_KEPT:
                self.files = dict(list(self.files.items())[-FILES_KEPT:])
            if len(self.bad) > BAD_KEPT:
                self.bad = dict(list(self.bad.items())[-BAD_KEPT:])
            try:
                self.path().parent.mkdir(parents=True, exist_ok=True)
                write_json(self.path(), {"ids": self.ids, "files": self.files, "bad": self.bad, "backfilled": self.backfilled})
                self.changed = False
            except OSError:
                pass

    def mark_backfilled(self, now) -> None:
        self.backfilled, self.changed = now, True
        self.save(now)

    # -- what a turn carries --------------------------------------------------------------------------------------------

    def sent(self, text, topic, at, now) -> list:
        """The refs of the images the owner's line ``text`` (said at ``at``) came with."""
        return self.sent_with_dropped(text, topic, at, now)[0]

    def sent_with_dropped(self, text, topic, at, now) -> tuple[list, int]:
        """(refs, dropped_fallback_count) of the images the owner's line ``text`` came with."""
        text = str(text or "")
        if "/" + MEDIA + "/" not in text:
            return [], 0
        paths = self.named.get(text)
        if paths is None:
            if len(self.named) > 4096:
                self.named.clear()
            paths = self.named[text] = media_paths(text, self.state)
        kept, dropped = [], 0
        for path in paths:
            cached = self.files.get(str(path))
            if _is_fallback_sent(path, cached[2] if cached else ""):
                dropped += 1
                continue
            kept.append((path, ""))
        return self.refs(kept, "sent", topic, at, now, stable=True), dropped

    def shown(self, record, topic, at, now) -> list:
        """The refs of the images the task ``record`` showed its owner (its checkpoint's ``show_images``); none of a device's task."""
        raw = record.get("checkpoint_path") if isinstance(record, dict) else None
        if not raw or record.get("device"):
            return []
        path = Path(raw)
        try:
            stamp = path.stat().st_mtime_ns
        except OSError:
            return []
        found = self.checkpoints.get((raw, stamp))
        if found is None:
            if len(self.checkpoints) > 4096:
                self.checkpoints.clear()
            found = self.checkpoints[(raw, stamp)] = [(each, note) for each, note, _ in wanted(read_checkpoint(path))]
        return self.refs(found[:PER_TURN], "shown", topic, at, now)

    def refs(self, images, kind, topic, at, now, stable=False) -> list:
        """[{id, w, h, kind, note?, gone?}] of the ``images`` ((path, note)) already on the page, or gone with their message (no
        id then); the others wait in ``pending`` (``upload``)."""
        if not self.loaded:
            self.load()
        expires = (at or now) + KEEP_DAYS * 86400
        out = []
        for path, note in images:
            if kind == "sent":
                cached = self.files.get(str(path))
                if _is_fallback_sent(path, cached[2] if cached else ""):
                    continue
            if expires < now:  # Its message is older than KEEP_DAYS: the page has dropped it, nothing to hash or send.
                out.append({"id": "", "kind": kind, "gone": True, **({"note": note} if note else {})})
                continue
            ident = self.known(path, stable)
            if ident is None or ident in self.bad or (kind == "sent" and is_card_fallback_image_id(ident)):
                continue
            ref = {"id": ident, "kind": kind}
            if note:
                ref["note"] = note
            have = self.ids.get(ident)
            if have is None or (have[2] and have[2] <= now):  # Not on the page, or the page has dropped it: it waits for the upload.
                self.want(path, topic, expires)
                continue
            if not self.lasts(ident, expires, now) and ident not in self.unextended:
                self.want(path, topic, expires)  # On the page, but not as long as this message needs: sent again, the ref goes on.
            if have[0] and have[1]:
                ref.update(w=have[0], h=have[1])
            out.append(ref)
        return out

    def want(self, path, topic, expires) -> None:
        """``path`` waits for ``upload``, with the latest expiry a turn asked for (and that turn's topic)."""
        key = str(path)
        old = self.pending.get(key)
        if old is None or old[1] < expires:
            self.pending[key] = (topic, expires)

    def lasts(self, ident, expires, now) -> bool:
        """Whether the page has ``ident`` now and keeps it until ``expires`` (EXTEND_SLACK early is close enough: the same image of
        two messages a few minutes apart is not sent twice)."""
        have = self.ids.get(ident)
        return have is not None and (not have[2] or (have[2] > now and have[2] >= expires - EXTEND_SLACK))

    def known(self, path, stable=False):
        """The id of the file at ``path`` (hashed once per size and modification time); None for one that is not sent. ``stable``: a
        received file, never written again, so one hashed before is not even looked at."""
        if stable and str(path) in self.files:
            return self.files[str(path)][2]
        try:
            stat = Path(path).stat()
        except OSError:
            return None
        key = str(path)
        if not 0 < stat.st_size <= MAX_SOURCE:
            return None
        row = self.files.get(key)
        if row and row[0] == stat.st_size and row[1] == stat.st_mtime_ns:
            return row[2]
        try:
            ident = file_id(path)
        except OSError:
            return None
        self.files[key] = [stat.st_size, stat.st_mtime_ns, ident]
        self.changed = True
        return ident

    # -- sending --------------------------------------------------------------------------------------------------------

    def _has_fresh(self, ident: str, expires: float, now: float, *, thumb_only: bool) -> bool:
        if not self.lasts(ident, expires, now):
            return False
        if not thumb_only and ident in self.thumb_only_ids:
            return False
        return True

    def _record_uploaded(self, ident: str, width: int, height: int, expires: float, *, thumb_only: bool) -> None:
        before = self.ids.get(ident)
        prev_w = before[0] if before else 0
        prev_h = before[1] if before else 0
        prev_exp = before[2] if before else 0
        self.ids[ident] = [width or prev_w, height or prev_h, int(max(expires, prev_exp))]
        if thumb_only and (before is None or ident in self.thumb_only_ids):
            self.thumb_only_ids.add(ident)
        elif not thumb_only:
            self.thumb_only_ids.discard(ident)
        self.changed = True

    def send(self, client, raw, ident, expires, moved, encoded=None, *, thumb_only: bool = False) -> None:
        """Both sizes (or thumb alone when ``thumb_only``) of the image at ``raw`` to the page, as large as it takes
        (``client.image_bytes``; MAX_PART for a client without it), or of ``encoded`` (``encode``'s answer) when the caller
        encoded it already. BadImage: not an image to send, or one the page refused (400, 413)."""
        if encoded is None:
            most = getattr(client, "image_bytes", None)
            try:
                encoded = encode(raw, most() if callable(most) else MAX_PART)
            except OSError as exc:
                raise BadImage(type(exc).__name__) from None
        width, height = _upload_parts(client, ident, expires, encoded, moved, thumb_only=thumb_only)
        before = self.ids.get(ident)
        prev_w = before[0] if before else 0
        prev_h = before[1] if before else 0
        prev_exp = before[2] if before else 0
        self.ids[ident] = [width or prev_w, height or prev_h, int(max(expires, prev_exp))]
        thumb_only_ids = getattr(self, "thumb_only_ids", None)
        if isinstance(thumb_only_ids, set):
            if thumb_only and (before is None or ident in thumb_only_ids):
                thumb_only_ids.add(ident)
            elif not thumb_only:
                thumb_only_ids.discard(ident)
        self.changed = True

    def put_bytes(self, client, data: bytes, mime: str, now=None, *, thumb_only: bool = False) -> dict:
        """A picture held in memory (a plugin's chat picture, app/web/web_plugins.py im_media) on the page now, kept there
        PLUGIN_KEEP_DAYS: {"id", "w", "h", "mime"}. Its id is its bytes' digest, so the same picture goes up once. Network I/O
        and WebP encoding run outside ``self.lock`` so interactive uploads do not block on background pushes; TimeoutError if
        metadata lock acquisition exceeds PUT_WAIT; BadImage for one the page will not take."""
        ident = hashlib.sha256(data).hexdigest()[:ID_CHARS]
        now = time.time() if now is None else now
        expires = now + PLUGIN_KEEP_DAYS * 86400
        if not self.lock.acquire(timeout=PUT_WAIT):
            raise TimeoutError("images busy")
        try:
            if ident in self.bad:
                raise BadImage(self.bad[ident])
            if self._has_fresh(ident, expires, now, thumb_only=thumb_only):
                width, height, _ = self.ids[ident]
                return {"id": ident, "w": width, "h": height, "mime": mime}
        finally:
            self.lock.release()

        have_body = {"ids": [ident], **({"v": "thumb"} if thumb_only else {})}
        answer = client.request("POST", "/sync/images/have", have_body)
        server_has = ident in {str(each) for each in answer.get("have") or []}
        uploaded_dims: tuple[int, int] | None = None
        if not server_has:
            most = getattr(client, "image_bytes", None)
            max_part = most() if callable(most) else MAX_PART
            try:
                encoded = encode_bytes(data, mime, max_part, thumb_only=thumb_only)
                uploaded_dims = _upload_parts(client, ident, expires, encoded, None, thumb_only=thumb_only)
            except BadImage as exc:
                if self.lock.acquire(timeout=PUT_WAIT):
                    try:
                        self.bad[ident] = str(exc)
                        self.changed = True
                        self.save(now)
                    finally:
                        self.lock.release()
                raise

        if not self.lock.acquire(timeout=PUT_WAIT):
            raise TimeoutError("images busy")
        try:
            if uploaded_dims is not None:
                self._record_uploaded(ident, uploaded_dims[0], uploaded_dims[1], expires, thumb_only=thumb_only)
            elif server_has and not self._has_fresh(ident, expires, now, thumb_only=thumb_only):
                self._record_uploaded(ident, 0, 0, expires, thumb_only=thumb_only)
            self.save(now)
            width, height, _ = self.ids[ident]
            return {"id": ident, "w": width, "h": height, "mime": mime}
        finally:
            self.lock.release()

    def put_batch(
        self,
        client,
        items: list[tuple[bytes, str]],
        *,
        thumb_only: bool = False,
        now=None,
        workers: int = PUT_BATCH_WORKERS,
    ) -> list[dict | None]:
        """Batch-upload pictures (e.g. avatar batches): one bulk ``/sync/images/have``, parallel off-lock encode/upload
        (up to ``workers`` threads), and a single ``images.json`` write at the end. Failed items become ``None`` without
        discarding the rest of the batch."""
        if not items:
            return []
        now = time.time() if now is None else now
        expires = now + PLUGIN_KEEP_DAYS * 86400
        item_idents: list[str] = []
        unique: dict[str, tuple[bytes, str]] = {}
        for data, mime in items:
            ident = hashlib.sha256(data).hexdigest()[:ID_CHARS]
            item_idents.append(ident)
            unique.setdefault(ident, (data, mime))

        resolved: dict[str, tuple[int, int]] = {}
        need_ids: list[str] = []
        if not self.lock.acquire(timeout=PUT_WAIT):
            raise TimeoutError("images busy")
        try:
            for ident in unique:
                if ident in self.bad:
                    continue
                if self._has_fresh(ident, expires, now, thumb_only=thumb_only):
                    w, h, _ = self.ids[ident]
                    resolved[ident] = (w, h)
                else:
                    need_ids.append(ident)
        finally:
            self.lock.release()

        have_hits: set[str] = set()
        if need_ids:
            have_body = {"ids": need_ids, **({"v": "thumb"} if thumb_only else {})}
            answer = client.request("POST", "/sync/images/have", have_body)
            have_hits = {str(each) for each in answer.get("have") or []} & set(need_ids)

        to_upload = [ident for ident in need_ids if ident not in have_hits]
        uploaded: dict[str, tuple[int, int]] = {}
        bad_updates: dict[str, str] = {}

        if to_upload:
            most = getattr(client, "image_bytes", None)
            max_part = most() if callable(most) else MAX_PART
            # Propagate caller thread's urgent flag into pool workers because Client.urgent() is thread-local.
            caller_urgent = bool(getattr(getattr(client, "local", None), "urgent", False))
            urgent_fn = getattr(client, "urgent", None) if caller_urgent else None

            def _upload_one(ident: str) -> tuple[str, tuple[int, int] | None, str | None]:
                raw_bytes, raw_mime = unique[ident]
                ctx = urgent_fn() if callable(urgent_fn) else contextlib.nullcontext()
                with ctx:
                    try:
                        encoded = encode_bytes(raw_bytes, raw_mime, max_part, thumb_only=thumb_only)
                        dims = _upload_parts(client, ident, expires, encoded, None, thumb_only=thumb_only)
                        return ident, dims, None
                    except BadImage as exc:
                        return ident, None, str(exc)
                    except Exception as exc:  # noqa: BLE001 - isolate single-item failure from the rest of the batch
                        if self.log:
                            self.log(f"web image batch item {ident[:8]} failed: {type(exc).__name__}: {exc}")
                        return ident, None, None

            pool_workers = max(1, min(int(workers), len(to_upload)))
            if pool_workers == 1:
                results = [_upload_one(ident) for ident in to_upload]
            else:
                with ThreadPoolExecutor(max_workers=pool_workers, thread_name_prefix="web-img") as pool:
                    results = list(pool.map(_upload_one, to_upload))
            for ident, dims, bad_reason in results:
                if dims is not None:
                    uploaded[ident] = dims
                elif bad_reason is not None:
                    bad_updates[ident] = bad_reason

        if have_hits or uploaded or bad_updates:
            if not self.lock.acquire(timeout=PUT_WAIT):
                raise TimeoutError("images busy")
            try:
                for ident in have_hits:
                    if not self._has_fresh(ident, expires, now, thumb_only=thumb_only):
                        self._record_uploaded(ident, 0, 0, expires, thumb_only=thumb_only)
                    w, h, _ = self.ids[ident]
                    resolved[ident] = (w, h)
                for ident, (w, h) in uploaded.items():
                    self._record_uploaded(ident, w, h, expires, thumb_only=thumb_only)
                    resolved[ident] = (w, h)
                for ident, reason in bad_updates.items():
                    self.bad[ident] = reason
                    self.changed = True
                self.save(now)
            finally:
                self.lock.release()

        out: list[dict | None] = []
        for ident, (_, mime) in zip(item_idents, items):
            dims = resolved.get(ident)
            out.append({"id": ident, "w": dims[0], "h": dims[1], "mime": mime} if dims is not None else None)
        return out

    def upload(self, client, now=None, moved=None, only=None) -> set:
        """Send up to UPLOADS_PER_STEP pending images (UPLOAD_SECONDS at most); the topics whose turns now have more of their
        images. ``only`` (the touch's): just the images of those topics, up to PER_TURN of them in TOUCH_UPLOAD_SECONDS. None while
        the other thread uploads (``lock``): it says which topics to build again itself. Raises the client's error when the page
        refuses; what was sent before stays sent."""
        if not self.pending or not self.lock.acquire(blocking=False):
            return set()
        try:
            return self.upload_some(client, time.time() if now is None else now, moved, only)
        finally:
            self.lock.release()

    def upload_some(self, client, now, moved, only) -> set:
        began = time.monotonic()
        if only is None:
            batch, seconds = list(self.pending.items())[:UPLOADS_PER_STEP], UPLOAD_SECONDS
        else:
            batch = [(raw, wants) for raw, wants in list(self.pending.items()) if wants[0] in only][:PER_TURN]
            seconds = TOUCH_UPLOAD_SECONDS
        if not batch:
            return set()
        idents = {}
        for raw, _ in batch:
            row = self.files.get(raw)
            if row:
                idents[raw] = row[2]
        have = set()
        asked = sorted({ident for ident in idents.values() if ident not in self.ids})
        if asked:
            answer = client.request("POST", "/sync/images/have", {"ids": asked})
            have = {str(each) for each in answer.get("have") or []}
        topics = set()
        for raw, (topic, expires) in batch:
            if time.monotonic() - began > seconds:
                break
            ident = idents.get(raw)
            if ident is not None and ident not in self.ids and ident in have:
                self.ids[ident] = [0, 0, int(expires)]  # On the page already (sent before this ledger): its size is the page's.
                self.changed = True
            if ident is not None and not self.lasts(ident, expires, now):
                again = ident in self.ids and bool(self.ids[ident][2]) and self.ids[ident][2] > now
                try:
                    self.send(client, raw, ident, expires, moved)
                except BadImage as exc:
                    if again:  # Still on the page until its old expiry: its refs stay, it is not asked again.
                        self.unextended.add(ident)
                    else:
                        self.bad[ident] = str(exc)[:80]
                        self.changed = True
                    ident = None
            self.pending.pop(raw, None)  # Only now: a request that failed leaves it to the next step.
            if ident is not None:
                topics.add(topic)
        self.save(now)
        return topics
