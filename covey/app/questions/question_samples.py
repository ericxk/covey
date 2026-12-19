"""Controlled read-only staging and resolution for question option visual samples.

Image samples (local or on a remote device) are validated, magic-byte & pixel-checked, and copied once
at question registration time into ``<state>/question-samples/<topic_slug>/<sha256[:32]><ext>`` so the
web workbench serves them strictly through the authenticated ``WebImages`` channel without ever exposing
arbitrary local paths, symlinks, SVG/HTML content, or sensitive credential directories.
"""
from __future__ import annotations

import errno
import hashlib
import io
import json
import logging
import math
import os
import re
import stat
import threading
import time
from collections.abc import Mapping
from pathlib import Path, PurePosixPath

from covey.app import artifact_policy
from covey.app.nodes import device_files
from covey.core import device_transport as dt
from covey.core import devices, plugin_media, ui_samples
from covey.core.state import atomic_write_bytes, ensure_private_dir

try:
    from PIL import Image, ImageOps
except ImportError:  # pragma: no cover - depends on the machine
    Image = ImageOps = None

_log = logging.getLogger(__name__)
_SLUG_BAD = re.compile(r"[^A-Za-z0-9._-]+")
_SLUG_MAX = 64
_ID_CHARS = 32
REMOTE_BUDGET_SECONDS = 15.0
_CHANNEL_ERRORS = (dt.LinkError, TimeoutError, devices.UnknownDevice, devices.DeviceConfigError)
_REL_CACHE = re.compile(r"^([A-Za-z0-9._-]{1,64})/([0-9a-f]{32}\.(?:png|jpg|jpeg|webp|gif|bmp|tif|tiff))$")
_PIL_FORMATS = {
    "PNG": ("image/png", ".png"),
    "JPEG": ("image/jpeg", ".jpg"),
    "WEBP": ("image/webp", ".webp"),
    "GIF": ("image/gif", ".gif"),
    "BMP": ("image/bmp", ".bmp"),
    "TIFF": ("image/tiff", ".tif"),
}


def cache_root(state_dir) -> Path:
    """Root directory holding controlled read-only cached question samples."""
    return Path(state_dir) / ui_samples.SAMPLE_CACHE_DIR


def safe_topic_slug(topic_id: object) -> str:
    """Return a single safe directory name for ``topic_id`` with no separators or traversal segments."""
    raw = _SLUG_BAD.sub("_", str(topic_id or "")).strip(".")
    if not raw or raw in (".", ".."):
        return "topic"
    if len(raw) > _SLUG_MAX:
        return hashlib.sha256(str(topic_id).encode("utf-8")).hexdigest()[:_ID_CHARS]
    return raw


def resolve_cached(state_dir, rel_cache: object, topic_id: object = None) -> Path | None:
    """Resolve a stored relative cache token back to a verified regular file inside ``cache_root(state_dir)``.

    When ``topic_id`` is provided, strictly requires the cached entry to live under that topic's own slug directory.
    Refuses path traversal, symlinks (``O_NOFOLLOW``), non-regular files and files outside size bounds.
    """
    if not isinstance(rel_cache, str):
        return None
    match = _REL_CACHE.fullmatch(rel_cache)
    if match is None:
        return None
    slug, filename = match.group(1), match.group(2)
    if slug in (".", ".."):
        return None
    if topic_id is not None and slug != safe_topic_slug(topic_id):
        return None
    root = cache_root(state_dir)
    try:
        base = root.resolve(strict=True)
    except OSError:
        return None
    target = base / slug / filename
    try:
        if not target.is_relative_to(base):
            return None
        dir_fd = os.open(base / slug, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return None
    try:
        leaf = os.open(filename, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0), dir_fd=dir_fd)
    except OSError:
        return None
    finally:
        os.close(dir_fd)
    try:
        info = os.fstat(leaf)
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= ui_samples.IMAGE_MAX_BYTES:
            return None
    finally:
        os.close(leaf)
    return target


def _verify_image_bytes(data: bytes) -> tuple[str, str, int, int] | str:
    """Verify raster image header dimensions BEFORE pixel decode (never mutating global ``Image.MAX_IMAGE_PIXELS``)."""
    if not data:
        return ui_samples.NOT_IMAGE
    if len(data) > ui_samples.IMAGE_MAX_BYTES:
        return ui_samples.IMAGE_TOO_BIG
    sniffed = plugin_media.sniff(data)
    if Image is not None:
        try:
            with Image.open(io.BytesIO(data)) as source:
                fmt = str(source.format or "").upper()
                if fmt not in _PIL_FORMATS:
                    return ui_samples.NOT_IMAGE
                raw_w, raw_h = source.size
                if raw_w <= 0 or raw_h <= 0 or raw_w * raw_h > ui_samples.IMAGE_MAX_PIXELS:
                    return ui_samples.IMAGE_TOO_BIG
                source.seek(0)
                transposed = ImageOps.exif_transpose(source)
                width, height = transposed.size
                if width <= 0 or height <= 0 or width * height > ui_samples.IMAGE_MAX_PIXELS:
                    return ui_samples.IMAGE_TOO_BIG
                transposed.load()
                mime, ext = _PIL_FORMATS[fmt]
                return mime, ext, int(width), int(height)
        except Image.DecompressionBombError:
            return ui_samples.IMAGE_TOO_BIG
        except Exception as exc:  # noqa: BLE001 - malformed TIFF/EXIF headers can raise TypeError/struct errors
            _log.warning("question sample image decode failed: %s", type(exc).__name__)
            return ui_samples.NOT_IMAGE
    if sniffed is None:
        return ui_samples.NOT_IMAGE
    ext = ui_samples.MIME_EXT.get(sniffed, ".png")
    return sniffed, ext, 0, 0


def _fail_image(note: str, *, name: str = "", source: str = "local", caption: str = "") -> dict:
    return {
        "kind": "image",
        "note": note,
        "source": source,
        **({"name": name} if name else {}),
        **({"caption": caption} if caption else {}),
    }


def _store_sample(state_dir, topic_id: str, raw_name: str, data: bytes, *, source: str, caption: str = "") -> dict:
    safe_name = ui_samples.safe_sample_name(raw_name)
    checked = _verify_image_bytes(data)
    if isinstance(checked, str):
        return _fail_image(checked, name=safe_name, source=source, caption=caption)
    mime, ext, width, height = checked
    ident = hashlib.sha256(data).hexdigest()[:_ID_CHARS]
    slug = safe_topic_slug(topic_id)
    folder = cache_root(state_dir) / slug
    ensure_private_dir(folder)
    filename = f"{ident}{ext}"
    dest = folder / filename
    if dest.exists():
        try:
            os.utime(dest, None)
        except OSError:
            pass
    else:
        try:
            atomic_write_bytes(dest, data, prefix=".sample-", suffix=".tmp", notify=False)
        except FileNotFoundError:
            ensure_private_dir(folder)
            atomic_write_bytes(dest, data, prefix=".sample-", suffix=".tmp", notify=False)
    return {
        "kind": "image",
        "id": ident,
        "cache": f"{slug}/{filename}",
        "name": ui_samples.safe_sample_name(raw_name, mime),
        "mime": mime,
        "size": len(data),
        "w": width,
        "h": height,
        "source": source,
        **({"caption": caption} if caption else {}),
    }


def _safe_int_size(item: Mapping) -> int | None:
    raw = item.get("size")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw):
        return None
    size = int(raw)
    return size if size >= 0 else None


def _valid_utf8_path(raw_path: object) -> bool:
    """Whether ``raw_path`` is a valid absolute UTF-8 POSIX path (rejects NUL bytes and lone surrogates)."""
    if not isinstance(raw_path, str) or not raw_path.startswith("/") or "\x00" in raw_path:
        return False
    try:
        raw_path.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _run_with_budget(deadline: float, fn):
    """Run ``fn(remaining_seconds)`` under a hard wall-clock ``deadline`` so slow device I/O never stalls card emission."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("question sample remote budget exhausted")
    box: dict = {}

    def worker() -> None:
        try:
            box["value"] = fn(remaining)
        except BaseException as exc:  # noqa: BLE001 - propagate exact failure to caller thread
            box["error"] = exc

    thread = threading.Thread(target=worker, daemon=True, name="question-sample-remote")
    thread.start()
    thread.join(timeout=remaining)
    if thread.is_alive():
        raise TimeoutError("question sample remote budget exhausted")
    if "error" in box:
        raise box["error"]
    return box.get("value")


def _close_quietly(link) -> None:
    close = getattr(link, "close", None)
    if callable(close):
        try:
            close()
        except Exception as exc:  # noqa: BLE001 - cleanup must never mask timeout/error
            _log.warning("question sample remote link close failed: %s", type(exc).__name__)


def stage_local_image(state_dir, topic_id: str, raw_path: str, caption: str = "") -> dict:
    """Safely validate and copy a local image sample into ``<state>/question-samples/``. Never raises."""
    safe_name = ""
    try:
        if not isinstance(raw_path, str) or not raw_path or "\x00" in raw_path or not Path(raw_path).is_absolute():
            return _fail_image(ui_samples.NOT_ABSOLUTE, source="local", caption=caption)
        safe_name = ui_samples.safe_sample_name(raw_path)
        if not ui_samples.is_image_path(raw_path):
            return _fail_image(ui_samples.NOT_IMAGE, name=safe_name, source="local", caption=caption)
        policy = artifact_policy.device_policy()
        raw_obj = Path(raw_path)
        try:
            resolved = raw_obj.resolve()
        except (OSError, RuntimeError, ValueError):
            return _fail_image(ui_samples.NOT_READ, name=safe_name, source="local", caption=caption)
        if policy.denied(PurePosixPath(raw_obj.as_posix())) or policy.denied(PurePosixPath(resolved.as_posix())):
            return _fail_image(ui_samples.DENIED, name=safe_name, source="local", caption=caption)
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        try:
            fd = os.open(raw_path, flags)
        except OSError as exc:
            why = ui_samples.DENIED if exc.errno == errno.ELOOP else ui_samples.NOT_READ
            return _fail_image(why, name=safe_name, source="local", caption=caption)
        try:
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode):
                    return _fail_image(ui_samples.NOT_READ, name=safe_name, source="local", caption=caption)
                if info.st_size <= 0:
                    return _fail_image(ui_samples.NOT_READ, name=safe_name, source="local", caption=caption)
                if info.st_size > ui_samples.IMAGE_MAX_BYTES:
                    return _fail_image(ui_samples.IMAGE_TOO_BIG, name=safe_name, source="local", caption=caption)
                data = stream.read(ui_samples.IMAGE_MAX_BYTES + 1)
        except OSError:
            return _fail_image(ui_samples.NOT_READ, name=safe_name, source="local", caption=caption)
        if len(data) > ui_samples.IMAGE_MAX_BYTES:
            return _fail_image(ui_samples.IMAGE_TOO_BIG, name=safe_name, source="local", caption=caption)
        return _store_sample(state_dir, topic_id, raw_obj.name, data, source="local", caption=caption)
    except Exception as exc:  # noqa: BLE001 - staging must never block question card emission
        _log.warning("question sample local stage failed: %s", type(exc).__name__)
        return _fail_image(ui_samples.NOT_READ, name=safe_name, source="local", caption=caption)


def _remote_image_attempt(ctx, raw_path: str, caption: str, *, link=None, stat_item=None, deadline: float | None = None) -> tuple[dict, bool]:
    """Return ``(sample_dict, channel_failed)`` so only transport/timeout errors trip the turn-wide circuit breaker."""
    safe_name = ""
    try:
        alias = str(getattr(ctx, "device", "") or "")
        if not alias:
            return stage_local_image(ctx.state_dir, ctx.topic_id, raw_path, caption), False
        if not isinstance(raw_path, str) or not raw_path.startswith("/") or "\x00" in raw_path:
            return _fail_image(ui_samples.NOT_ABSOLUTE, source="device", caption=caption), False
        safe_name = ui_samples.safe_sample_name(raw_path)
        if not _valid_utf8_path(raw_path):
            return _fail_image(ui_samples.NOT_READ, name=safe_name, source="device", caption=caption), False
        if not ui_samples.is_image_path(raw_path):
            return _fail_image(ui_samples.NOT_IMAGE, name=safe_name, source="device", caption=caption), False
        policy = artifact_policy.device_policy()
        if policy.denied(PurePosixPath(raw_path)):
            return _fail_image(ui_samples.DENIED, name=safe_name, source="device", caption=caption), False
        base = str(getattr(ctx, "remote_workdir", "") or "~")
        active_deadline = deadline if deadline is not None else time.monotonic() + REMOTE_BUDGET_SECONDS
        active_link = link
        try:
            if active_link is None:
                active_link = _run_with_budget(active_deadline, lambda _rem: device_files.link_to(ctx.state_dir, alias))
            if stat_item is None:
                found = _run_with_budget(
                    active_deadline,
                    lambda rem: device_files.look(
                        ctx.state_dir, alias, [raw_path], policy, base=base, link=active_link,
                        patience=min(device_files.STAT_SECONDS, rem),
                    ),
                )
                item = found[0] if isinstance(found, list) and found else None
            else:
                item = stat_item
            if not isinstance(item, Mapping):
                return _fail_image(ui_samples.NOT_READ, name=safe_name, source="device", caption=caption), False
            real = str(item.get("realpath") or "")
            if item.get("denied") or (real and policy.denied(PurePosixPath(real))):
                return _fail_image(ui_samples.DENIED, name=safe_name, source="device", caption=caption), False
            if not item.get("exists") or not item.get("is_file") or not real.startswith("/"):
                return _fail_image(ui_samples.NOT_READ, name=safe_name, source="device", caption=caption), False
            size = _safe_int_size(item)
            if size is None or size == 0:
                return _fail_image(ui_samples.NOT_READ, name=safe_name, source="device", caption=caption), False
            if size > ui_samples.IMAGE_MAX_BYTES:
                return _fail_image(ui_samples.IMAGE_TOO_BIG, name=safe_name, source="device", caption=caption), False
            data = _run_with_budget(
                active_deadline,
                lambda rem: active_link.get_file(real, max_bytes=ui_samples.IMAGE_MAX_BYTES, patience=rem),
            )
        except dt.TooLarge:
            return _fail_image(ui_samples.IMAGE_TOO_BIG, name=safe_name, source="device", caption=caption), False
        except dt.ShimError as exc:
            _log.warning("question sample remote file read failed: %s", type(exc).__name__)
            return _fail_image(ui_samples.NOT_READ, name=safe_name, source="device", caption=caption), False
        except (*_CHANNEL_ERRORS, dt.DeviceError) as exc:
            _log.warning("question sample remote fetch failed: %s", type(exc).__name__)
            if isinstance(exc, TimeoutError):
                _close_quietly(active_link)
            return _fail_image(ui_samples.DEVICE_UNAVAILABLE, name=safe_name, source="device", caption=caption), True
        except (OSError, ValueError) as exc:
            _log.warning("question sample remote fetch failed: %s", type(exc).__name__)
            return _fail_image(ui_samples.NOT_READ, name=safe_name, source="device", caption=caption), False
        try:
            return _store_sample(ctx.state_dir, ctx.topic_id, PurePosixPath(real).name, data, source="device", caption=caption), False
        except Exception as exc:  # noqa: BLE001 - local cache failure must not trip remote device circuit breaker
            _log.warning("question sample cache write failed: %s", type(exc).__name__)
            return _fail_image(ui_samples.NOT_READ, name=safe_name, source="device", caption=caption), False
    except Exception as exc:  # noqa: BLE001 - staging must never block question card emission
        _log.warning("question sample remote stage failed: %s", type(exc).__name__)
        return _fail_image(ui_samples.NOT_READ, name=safe_name, source="device", caption=caption), False


def stage_remote_image(ctx, raw_path: str, caption: str = "", *, link=None, stat_item=None, deadline: float | None = None) -> dict:
    """Safely pull an image sample from ``ctx.device`` into the hub's controlled sample cache. Never raises."""
    res, _ = _remote_image_attempt(ctx, raw_path, caption, link=link, stat_item=stat_item, deadline=deadline)
    return res


def _remote_card_attempt(ctx, raw_path: str, index: int, *, link=None, stat_item=None, deadline: float | None = None) -> tuple[dict, bool]:
    """Return ``(card_sample_dict, channel_failed)`` for a remote CardKit JSON sample. Never raises."""
    try:
        alias = str(getattr(ctx, "device", "") or "")
        if not alias or not isinstance(raw_path, str) or not raw_path.startswith("/") or "\x00" in raw_path:
            return {"note": ui_samples.ON_DEVICE}, False
        if not _valid_utf8_path(raw_path):
            return {"note": ui_samples.NOT_READ}, False
        if PurePosixPath(raw_path).suffix.lower() != ".json":
            return {"note": ui_samples.NOT_CARD}, False
        policy = artifact_policy.device_policy()
        if policy.denied(PurePosixPath(raw_path)):
            return {"note": ui_samples.DENIED}, False
        base = str(getattr(ctx, "remote_workdir", "") or "~")
        active_deadline = deadline if deadline is not None else time.monotonic() + REMOTE_BUDGET_SECONDS
        active_link = link
        try:
            if active_link is None:
                active_link = _run_with_budget(active_deadline, lambda _rem: device_files.link_to(ctx.state_dir, alias))
            if stat_item is None:
                found = _run_with_budget(
                    active_deadline,
                    lambda rem: device_files.look(
                        ctx.state_dir, alias, [raw_path], policy, base=base, link=active_link,
                        patience=min(device_files.STAT_SECONDS, rem),
                    ),
                )
                item = found[0] if isinstance(found, list) and found else None
            else:
                item = stat_item
            if not isinstance(item, Mapping):
                return {"note": ui_samples.NOT_READ}, False
            real = str(item.get("realpath") or "")
            if item.get("denied") or (real and policy.denied(PurePosixPath(real))):
                return {"note": ui_samples.DENIED}, False
            if not item.get("exists") or not item.get("is_file") or not real.startswith("/"):
                return {"note": ui_samples.NOT_READ}, False
            size = _safe_int_size(item)
            if size is None or size == 0:
                return {"note": ui_samples.NOT_READ}, False
            if size > ui_samples.FILE_BYTES:
                shown = f"（文件 {size // 1000} KB，最多 {ui_samples.FILE_BYTES // 1000} KB）"
                return {"note": f"{ui_samples.TOO_BIG}{shown}"}, False
            raw = _run_with_budget(
                active_deadline,
                lambda rem: active_link.get_file(real, max_bytes=ui_samples.FILE_BYTES, patience=rem),
            )
            data = json.loads(raw.decode("utf-8"))
            return ui_samples.sample(data, index), False
        except dt.TooLarge:
            return {"note": f"{ui_samples.TOO_BIG}（最多 {ui_samples.FILE_BYTES // 1000} KB）"}, False
        except dt.ShimError as exc:
            _log.warning("question sample remote card read failed: %s", type(exc).__name__)
            return {"note": ui_samples.NOT_READ}, False
        except (RecursionError, ValueError, UnicodeDecodeError, TypeError):
            return {"note": ui_samples.NOT_CARD}, False
        except (*_CHANNEL_ERRORS, dt.DeviceError) as exc:
            _log.warning("question sample remote card fetch failed: %s", type(exc).__name__)
            if isinstance(exc, TimeoutError):
                _close_quietly(active_link)
            return {"note": ui_samples.ON_DEVICE}, True
        except OSError as exc:
            _log.warning("question sample remote card fetch failed: %s", type(exc).__name__)
            return {"note": ui_samples.NOT_READ}, False
    except Exception as exc:  # noqa: BLE001 - staging must never block question card emission
        _log.warning("question sample remote card stage failed: %s", type(exc).__name__)
        return {"note": ui_samples.NOT_READ}, False


def read_remote_card(ctx, raw_path: str, index: int, *, link=None, stat_item=None, deadline: float | None = None) -> dict:
    """Pull a CardKit JSON sample from ``ctx.device``; falls back cleanly on error. Never raises."""
    res, _ = _remote_card_attempt(ctx, raw_path, index, link=link, stat_item=stat_item, deadline=deadline)
    return res


def _collect_remote_paths(questions, policy, trust_kept: bool = False) -> list[str]:
    """Unique valid-UTF-8 remote candidate sample paths worth batching into a single ``device_files.look`` call."""
    paths: list[str] = []
    seen: set[str] = set()
    for question in questions if isinstance(questions, list) else ():
        if not isinstance(question, dict) or question.get("multiple"):
            continue
        drawn = 0
        for option in question.get("options") or ():
            if not isinstance(option, dict) or not option.get(ui_samples.FIELD):
                continue
            if drawn >= ui_samples.MOST:
                break
            drawn += 1
            if trust_kept and ui_samples.kept(option):
                continue
            raw_path, _ = ui_samples.sample_input(option.get(ui_samples.FIELD))
            if not _valid_utf8_path(raw_path) or raw_path in seen:
                continue
            suffix = PurePosixPath(raw_path).suffix.lower()
            if suffix not in ui_samples.IMAGE_SUFFIXES and suffix != ".json":
                continue
            if policy.denied(PurePosixPath(raw_path)):
                continue
            seen.add(raw_path)
            paths.append(raw_path)
    return paths


def carry_for_turn(ctx, questions, trust_kept: bool = False) -> list:
    """Resolve and stage all question samples for a turn (local or remote device) via ``ui_samples.carry``.

    Remote device turns reuse one transport connection, batch all valid-UTF-8 paths into a single ``look``,
    short-circuit only on transport/timeout failures, and enforce a hard ``REMOTE_BUDGET_SECONDS`` wall-clock cap.
    """
    alias = str(getattr(ctx, "device", "") or "")
    if not alias:
        return ui_samples.carry(
            questions,
            device=False,
            trust_kept=trust_kept,
            stage_image=lambda path, caption: stage_local_image(ctx.state_dir, ctx.topic_id, path, caption),
        )

    policy = artifact_policy.device_policy()
    candidates = _collect_remote_paths(questions, policy, trust_kept=trust_kept)
    deadline = time.monotonic() + REMOTE_BUDGET_SECONDS
    state: dict = {"link": None, "stats": {}, "down": False}

    if candidates:
        base = str(getattr(ctx, "remote_workdir", "") or "~")
        try:
            def _connect_and_look(rem: float):
                link = device_files.link_to(ctx.state_dir, alias)
                state["link"] = link
                left = max(0.05, deadline - time.monotonic())
                results = device_files.look(
                    ctx.state_dir, alias, candidates, policy, base=base, link=link,
                    patience=min(device_files.STAT_SECONDS, left, rem),
                )
                return link, results

            link, results = _run_with_budget(deadline, _connect_and_look)
            state["link"] = link
            if isinstance(results, list):
                for raw_path, item in zip(candidates, results):
                    state["stats"][raw_path] = item
        except Exception as exc:  # noqa: BLE001 - batch connect/look failure short-circuits remote samples in this turn
            _log.warning("question sample remote batch look failed: %s", type(exc).__name__)
            if isinstance(exc, TimeoutError):
                _close_quietly(state.get("link"))
            state["down"] = True

    def fetch_image(path: str, caption: str) -> dict:
        safe_name = ui_samples.safe_sample_name(path)
        if not isinstance(path, str) or not path.startswith("/") or "\x00" in path:
            return _fail_image(ui_samples.NOT_ABSOLUTE, source="device", caption=caption)
        if not _valid_utf8_path(path):
            return _fail_image(ui_samples.NOT_READ, name=safe_name, source="device", caption=caption)
        if not ui_samples.is_image_path(path):
            return _fail_image(ui_samples.NOT_IMAGE, name=safe_name, source="device", caption=caption)
        if policy.denied(PurePosixPath(path)):
            return _fail_image(ui_samples.DENIED, name=safe_name, source="device", caption=caption)
        if state["down"] or time.monotonic() >= deadline:
            return _fail_image(ui_samples.DEVICE_UNAVAILABLE, name=safe_name, source="device", caption=caption)
        res, channel_down = _remote_image_attempt(
            ctx, path, caption, link=state["link"], stat_item=state["stats"].get(path), deadline=deadline,
        )
        if channel_down:
            state["down"] = True
        return res

    def fetch_card(path: str, index: int) -> dict:
        if not isinstance(path, str) or not path.startswith("/") or "\x00" in path:
            return {"note": ui_samples.ON_DEVICE}
        if not _valid_utf8_path(path):
            return {"note": ui_samples.NOT_READ}
        if PurePosixPath(path).suffix.lower() != ".json":
            return {"note": ui_samples.NOT_CARD}
        if policy.denied(PurePosixPath(path)):
            return {"note": ui_samples.DENIED}
        if state["down"] or time.monotonic() >= deadline:
            return {"note": ui_samples.ON_DEVICE}
        res, channel_down = _remote_card_attempt(
            ctx, path, index, link=state["link"], stat_item=state["stats"].get(path), deadline=deadline,
        )
        if channel_down:
            state["down"] = True
        return res

    return ui_samples.carry(
        questions,
        device=True,
        trust_kept=trust_kept,
        stage_image=fetch_image,
        read_remote_card=fetch_card,
    )
