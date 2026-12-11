"""Per-plugin 2000-line memory ring logs with dual-layer redaction and rotating ``0o600`` disk storage.

Every stderr line and host lifecycle event passes through two redaction layers (generic token/cookie/header
patterns plus exact known-secret stripping in raw, URL-encoded and Base64 forms) and explicit 4096-byte UTF-8
truncation before entering the ring buffer or disk log. Standard library only.
"""
from __future__ import annotations

import base64
import collections
import os
import re
import threading
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any
from urllib.parse import quote

from covey.core import text as core_text
from covey.core.state import ensure_private_dir

DEFAULT_MAX_LINES = 2000
MAX_LINE_BYTES = 4096
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_TAIL_BYTES = 128 * 1024
MIN_SECRET_FINGERPRINT_LEN = 6
REDACTED = "[已隐藏]"

# Extends core/text.py redact() for web cookies, auth headers, sessions and verification codes.
_EXTRA_SECRET_RE = re.compile(
    r"""(?P<prefix>(?:set-cookie|cookie|authorization|x-api-key|access[_-]?token|refresh[_-]?token|"""
    r"""bot[_-]?token|web[_-]?session|session(?:[_-]?id)?|passport_web_did|frontier_ticket|"""
    r"""verify[_-]?code|pin_?code)["']?\s*[=:]\s*)"""
    r"""(?P<value>"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[^\s,;]+)""",
    re.IGNORECASE,
)


def _utf8_truncate(text: str, max_bytes: int = MAX_LINE_BYTES) -> str:
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    suffix = f"…[已截断，原长 {len(raw)} B]"
    budget = max(16, max_bytes - len(suffix.encode("utf-8")))
    cut = raw[:budget].decode("utf-8", errors="ignore")
    return cut + suffix


def _build_fingerprints(values: Iterable[str]) -> tuple[str, ...]:
    variants: set[str] = set()
    for raw in values:
        if not isinstance(raw, str) or len(raw) < MIN_SECRET_FINGERPRINT_LEN:
            continue
        variants.add(raw)
        encoded_url = quote(raw, safe="")
        if len(encoded_url) >= MIN_SECRET_FINGERPRINT_LEN:
            variants.add(encoded_url)
        encoded_b64 = base64.b64encode(raw.encode("utf-8")).decode("ascii")
        if len(encoded_b64) >= MIN_SECRET_FINGERPRINT_LEN:
            variants.add(encoded_b64)
    return tuple(sorted(variants, key=len, reverse=True))


def redact_text(value: str, known_secrets: Iterable[str] = ()) -> str:
    """Apply both generic secret-pattern redaction and exact known-secret stripping."""
    text = "" if value is None else str(value)
    text = core_text.redact(text)
    text = _EXTRA_SECRET_RE.sub(lambda m: m.group("prefix") + REDACTED, text)
    for token in _build_fingerprints(known_secrets):
        if token in text:
            text = text.replace(token, REDACTED)
    return text


class PluginLogRing:
    """Bounded 2000-line in-memory ring buffer paired with a rotating ``0o600`` log file."""

    def __init__(self, plugin_id: str, log_path: Path | None = None, *,
                 max_lines: int = DEFAULT_MAX_LINES, max_file_bytes: int = MAX_FILE_BYTES):
        self.plugin_id = plugin_id
        self.log_path = Path(log_path) if log_path is not None else None
        self.max_lines = max(1, int(max_lines))
        self.max_file_bytes = max(4096, int(max_file_bytes))
        self._lock = threading.RLock()
        self._ring: collections.deque[dict[str, Any]] = collections.deque(maxlen=self.max_lines)
        self._seq = 0
        self._scoped_secrets: dict[str, tuple[str, ...]] = {}
        self._fingerprints: tuple[str, ...] = ()

    def set_secrets(self, values: Iterable[str], scope: str = "plugin") -> None:
        """Replace the known secrets of one ``scope`` and keep the others: ``plugin`` is the plugin's own secrets,
        ``connection:<id>`` one account connection's credentials. Saving settings or one connection logging in again
        refreshes its own part without dropping the redaction of the rest."""
        kept = tuple(v for v in values if isinstance(v, str))
        with self._lock:
            self._scoped_secrets[scope] = kept
            self._fingerprints = _build_fingerprints(v for group in self._scoped_secrets.values() for v in group)

    def clear_secrets(self) -> None:
        """Drop all secret fingerprints from memory (e.g. on plugin uninstall)."""
        with self._lock:
            self._scoped_secrets = {}
            self._fingerprints = ()

    def sanitize(self, text: str, extra_secrets: Iterable[str] = ()) -> str:
        """Redact a message or error string with current known secrets plus optional extra secrets."""
        with self._lock:
            fingerprints = self._fingerprints
        cleaned = core_text.redact("" if text is None else str(text))
        cleaned = _EXTRA_SECRET_RE.sub(lambda m: m.group("prefix") + REDACTED, cleaned)
        extra = _build_fingerprints(extra_secrets) if extra_secrets else ()
        combined = fingerprints if not extra else tuple(sorted(set(fingerprints) | set(extra), key=len, reverse=True))
        for token in combined:
            if token in cleaned:
                cleaned = cleaned.replace(token, REDACTED)
        return cleaned

    def strip_known(self, text: str) -> str:
        """``text`` with only the plugin's own registered secrets hidden, none of the generic patterns: for words people wrote in a
        chat, where ``token=`` or ``Bearer`` is ordinary prose or a code span, and the patterns would eat its closing backtick."""
        with self._lock:
            fingerprints = self._fingerprints
        cleaned = "" if text is None else str(text)
        for token in fingerprints:
            if token in cleaned:
                cleaned = cleaned.replace(token, REDACTED)
        return cleaned

    def append(self, text: str, source: str = "plugin", level: str = "info") -> dict[str, Any]:
        """Redact, truncate, store in the ring buffer and append to the rotating ``0o600`` log file."""
        clean_source = source if source in ("plugin", "host") else "plugin"
        clean_level = level if level in ("info", "warn", "error") else "info"
        one_line = ("" if text is None else str(text)).replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")
        sanitized = _utf8_truncate(self.sanitize(one_line), MAX_LINE_BYTES)
        now = time.time()
        with self._lock:
            self._seq += 1
            entry = {
                "seq": self._seq,
                "ts": round(now, 3),
                "source": clean_source,
                "level": clean_level,
                "text": sanitized,
            }
            self._ring.append(entry)
            if self.log_path is not None:
                self._append_disk_locked(entry)
            return dict(entry)

    def _append_disk_locked(self, entry: dict[str, Any]) -> None:
        assert self.log_path is not None
        try:
            ensure_private_dir(self.log_path.parent)
            if self.log_path.exists() and self.log_path.stat().st_size >= self.max_file_bytes:
                rotated = self.log_path.with_name(self.log_path.name + ".1")
                if rotated.exists():
                    rotated.unlink(missing_ok=True)
                os.replace(self.log_path, rotated)
            stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(entry["ts"]))
            line = f"{stamp} [{entry['source']}:{entry['level']}] {entry['text']}\n".encode("utf-8")
            fd = os.open(self.log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_CLOEXEC, 0o600)
            try:
                os.fchmod(fd, 0o600)
                os.write(fd, line)
            finally:
                os.close(fd)
        except OSError:
            pass

    def tail(self, *, after_seq: int = 0, limit: int = 200, source: str = "", query: str = "") -> dict[str, Any]:
        """Return bounded log entries after ``after_seq`` (capped at ``limit`` lines and 128 KiB)."""
        cap = max(1, min(int(limit), self.max_lines))
        needle = str(query or "").strip().lower()
        with self._lock:
            items = list(self._ring)
            last_seq = self._seq
        filtered: list[dict[str, Any]] = []
        for entry in items:
            if entry["seq"] <= after_seq:
                continue
            if source and entry["source"] != source:
                continue
            if needle and needle not in entry["text"].lower():
                continue
            filtered.append(dict(entry))
        if len(filtered) > cap:
            filtered = filtered[-cap:]
            truncated = True
        else:
            truncated = False

        # Enforce 128 KiB serialized response budget while keeping newest lines.
        kept: list[dict[str, Any]] = []
        used = 0
        for entry in reversed(filtered):
            cost = len(entry["text"].encode("utf-8")) + 80
            if kept and used + cost > MAX_TAIL_BYTES:
                truncated = True
                break
            kept.append(entry)
            used += cost
        kept.reverse()
        return {
            "plugin_id": self.plugin_id,
            "lines": kept,
            "last_seq": last_seq,
            "total_buffered": len(items),
            "truncated": truncated,
        }


def read_disk_tail(log_path: Path, limit: int = 200) -> list[str]:
    """Read the last ``limit`` lines from a plugin's persisted redacted disk log."""
    cap = max(1, min(int(limit), DEFAULT_MAX_LINES))
    target = Path(log_path)
    if not target.is_file():
        return []
    ring: collections.deque[str] = collections.deque(maxlen=cap)
    try:
        with target.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                ring.append(line.rstrip("\r\n"))
    except OSError:
        return []
    return list(ring)
