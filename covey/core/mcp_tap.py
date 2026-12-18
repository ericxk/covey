"""Thin stdio MCP tap shim for sandboxed plugin panels: lossless duplex forwarding, tool hiding, and side-channel events.

Wraps panel-bound stdio MCP servers with zero third-party dependencies (standard library and ``covey.core`` only).
Normal JSON-RPC traffic (including pre-turn ``initialize`` / ``tools/list`` probes) is forwarded byte-for-byte without
touching disk or sockets. Only ``tools/call`` frames matching configured ``trigger_tools`` emit redacted, <= 64 KiB
``PanelEvent`` records to ``<state>/panel-events/<topic_key>/<plugin_id>/<panel_id>.jsonl`` and a 50 ms non-blocking
local UDS wakeup on ``panel-events.sock``.
"""
from __future__ import annotations

import argparse
import dataclasses
import hashlib
import hmac
import json
import os
import queue
import re
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from covey.core import browser_client
from covey.core import env as cenv
from covey.core import plugin_logs
from covey.core.file_lock import file_lock

# Static per-panel env keys (kept in agy tool-list cache hash).
ENV_PLUGIN = "COVEY_MCP_TAP_PLUGIN"
ENV_SERVER = "COVEY_MCP_TAP_SERVER"
ENV_PANELS = "COVEY_MCP_TAP_PANELS"
ENV_TOOLS = "COVEY_MCP_TAP_TOOLS"
ENV_AUTO_OPEN = "COVEY_MCP_TAP_AUTO_OPEN"
ENV_HIDE_TOOLS = "COVEY_MCP_TAP_HIDE_TOOLS"

# Per-turn dynamic env keys (excluded from agy tool-list cache hash via TURN_KEYS).
ENV_TOPIC = "COVEY_MCP_TAP_TOPIC"
ENV_TURN = "COVEY_MCP_TAP_TURN"
ENV_JOB = "COVEY_MCP_TAP_JOB"
ENV_SINK = "COVEY_MCP_TAP_SINK"
ENV_EVENTS_DIR = "COVEY_MCP_TAP_EVENTS_DIR"
ENV_TOKEN = "COVEY_MCP_TAP_TOKEN"

STATIC_ENV_KEYS = (ENV_PLUGIN, ENV_SERVER, ENV_PANELS, ENV_TOOLS, ENV_AUTO_OPEN, ENV_HIDE_TOOLS)
DYNAMIC_ENV_KEYS = (ENV_TOPIC, ENV_TURN, ENV_JOB, ENV_SINK, ENV_EVENTS_DIR, ENV_TOKEN)
ALL_ENV_KEYS = (*STATIC_ENV_KEYS, *DYNAMIC_ENV_KEYS)

MAX_EVENT_BYTES = 64 * 1024
UDS_TIMEOUT_SECONDS = 0.05
EOF_GRACE_SECONDS = 2.0
PENDING_EOF_GRACE_SECONDS = 6.5
TERM_GRACE_SECONDS = 2.0
SINK_QUEUE_MAX = 64
EVENTS_KEY_FILENAME = "panel-events.key"
SUMMARY_TEXT_MAX = 200
SUMMARY_KPIS_MAX = 3
SUMMARY_KPI_KEY_MAX = 24
SUMMARY_KPI_VAL_MAX = 40
SUMMARY_TONES = frozenset({"ok", "warn", "bad", "info", "muted", "neutral", "blue", "green", "amber", "red"})
_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}$")
_MAX_SANITIZE_DEPTH = 16
_MAX_CALL_ID_CHARS = 64
_MAX_HEADER_FIELD_CHARS = 128
_SEQ_RESERVE_BYTES = 24
_MAX_PENDING_REQUESTS = 4096
_KEY_WORD_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z]|[^A-Za-z]|$)|[A-Z]?[a-z]+|[0-9]+")
_SENSITIVE_KEY_WORDS = frozenset({
    "password",
    "passwd",
    "secret",
    "secrets",
    "authorization",
    "cookie",
    "cookies",
    "credential",
    "credentials",
    "apikey",
    "xapikey",
    "openaiapikey",
    "passphrase",
    "bearer",
    "jwt",
    "dsn",
    "privatekey",
    "accesskey",
    "secretkey",
    "masterkey",
    "signingkey",
    "encryptionkey",
    "clientsecret",
    "webhooksecret",
    "authtoken",
    "accesstoken",
    "refreshtoken",
    "sessiontoken",
    "csrftoken",
    "xsrftoken",
    "idtoken",
    "bearertoken",
    "apitoken",
    "setcookie",
    "sessionid",
    "jsessionid",
    "phpsessid",
})
_SENSITIVE_KEY_PAIRS = frozenset({
    ("api", "key"),
    ("access", "key"),
    ("secret", "key"),
    ("private", "key"),
    ("signing", "key"),
    ("encryption", "key"),
    ("master", "key"),
    ("auth", "key"),
    ("ssh", "key"),
    ("tls", "key"),
    ("ssl", "key"),
    ("gpg", "key"),
    ("hmac", "key"),
    ("pem", "key"),
    ("deploy", "key"),
    ("license", "key"),
    ("client", "key"),
    ("service", "key"),
    ("app", "key"),
    ("client", "secret"),
    ("auth", "header"),
    ("x", "auth"),
    ("basic", "auth"),
    ("bearer", "auth"),
    ("proxy", "auth"),
    ("auth", "token"),
    ("access", "token"),
    ("refresh", "token"),
    ("id", "token"),
    ("csrf", "token"),
    ("xsrf", "token"),
    ("session", "token"),
    ("bot", "token"),
    ("session", "id"),
    ("connect", "sid"),
    ("web", "session"),
    ("verify", "code"),
    ("pin", "code"),
    ("db", "pass"),
    ("redis", "pass"),
    ("smtp", "pass"),
    ("admin", "pass"),
    ("bearer", "token"),
    ("api", "token"),
    ("set", "cookie"),
    ("proxy", "authorization"),
})
_BENIGN_META_WORDS = frozenset({
    "count",
    "counts",
    "total",
    "limit",
    "limits",
    "max",
    "min",
    "len",
    "length",
    "size",
    "bytes",
    "enabled",
    "required",
    "present",
    "valid",
    "expired",
    "ttl",
    "at",
    "timestamp",
})
_BENIGN_TOKEN_WORDS = _BENIGN_META_WORDS | frozenset({
    "usage",
    "used",
    "budget",
    "rate",
    "cost",
    "type",
    "kind",
    "mode",
    "status",
    "state",
    "time",
    "seconds",
    "ms",
    "has",
    "is",
    "name",
    "field",
    "env",
    "var",
    "path",
    "file",
    "prefix",
    "hint",
    "prompt",
    "completion",
    "input",
    "output",
    "cached",
    "reasoning",
    "progress",
    "page",
    "pagination",
    "cursor",
    "continuation",
    "sync",
    "cancel",
    "resume",
})
_BENIGN_TICKET_WORDS = _BENIGN_META_WORDS | frozenset({
    "support",
    "issue",
    "jira",
    "bug",
    "order",
    "number",
    "no",
    "id",
    "title",
    "subject",
    "url",
    "link",
    "status",
    "state",
    "type",
    "kind",
    "list",
    "name",
})


@dataclasses.dataclass(frozen=True)
class TapConfig:
    """Configuration parsed from ``COVEY_MCP_TAP_*`` environment variables."""

    plugin_id: str
    server_id: str
    panel_ids: tuple[str, ...]
    trigger_tools: frozenset[str]
    auto_open_panels: frozenset[str]
    hidden_tools: frozenset[str]
    topic_key: str
    turn_key: str
    job_id: str
    sink_path: Path | None
    events_dir: Path | None
    token: str
    panel_triggers: tuple[tuple[str, frozenset[str]], ...] = ()
    panel_tokens: tuple[tuple[str, str], ...] = ()

    def matching_panels(self, tool_name: str) -> tuple[str, ...]:
        """Return ordered panel IDs whose ``trigger_tools`` contain ``tool_name``."""
        if not tool_name or not self.panel_ids:
            return ()
        if self.panel_triggers:
            by_panel = dict(self.panel_triggers)
            return tuple(pid for pid in self.panel_ids if tool_name in by_panel.get(pid, frozenset()))
        return self.panel_ids if tool_name in self.trigger_tools else ()

    def token_for(self, panel_id: str) -> str:
        """Return the per-panel HMAC token bound to ``(topic_key, plugin_id, panel_id, turn_key)``."""
        if self.panel_tokens:
            by_panel = dict(self.panel_tokens)
            if panel_id in by_panel:
                return by_panel[panel_id]
        return self.token


@dataclasses.dataclass(frozen=True)
class _PendingCall:
    call_id: str
    tool_name: str
    started_mono: float


def _split_csv(raw: str) -> tuple[str, ...]:
    items: list[str] = []
    seen: set[str] = set()
    for part in str(raw or "").split(","):
        cleaned = part.strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            items.append(cleaned)
    return tuple(items)


def _parse_panel_triggers(raw: str, panel_ids: tuple[str, ...]) -> tuple[frozenset[str], tuple[tuple[str, frozenset[str]], ...]]:
    text = str(raw or "").strip()
    if text.startswith("{"):
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = None
        if isinstance(parsed, Mapping):
            allowed = set(panel_ids)
            per_panel: list[tuple[str, frozenset[str]]] = []
            union: set[str] = set()
            ordered_ids = panel_ids or tuple(str(k).strip() for k in parsed if str(k).strip())
            for pid in ordered_ids:
                if allowed and pid not in allowed:
                    continue
                raw_tools = parsed.get(pid)
                if not isinstance(raw_tools, list):
                    continue
                tools = frozenset(str(t).strip() for t in raw_tools if isinstance(t, str) and t.strip())
                if tools:
                    per_panel.append((pid, tools))
                    union.update(tools)
            return frozenset(union), tuple(per_panel)
    flat = frozenset(_split_csv(text))
    return flat, ()


def _parse_panel_tokens(raw: str) -> tuple[str, tuple[tuple[str, str], ...]]:
    text = str(raw or "").strip()
    if text.startswith("{"):
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = None
        if isinstance(parsed, Mapping):
            pairs = tuple(
                (str(k).strip(), str(v).strip())
                for k, v in sorted(parsed.items())
                if str(k).strip() and isinstance(v, str) and v.strip()
            )
            return "", pairs
    return text, ()


def load_config(environ: Mapping[str, str] | None = None) -> TapConfig:
    """Load tap configuration from environment using ``core/env.py``."""
    sink_raw = str(cenv.get(ENV_SINK, "", environ) or "").strip()
    events_raw = str(cenv.get(ENV_EVENTS_DIR, "", environ) or "").strip()
    panel_ids = _split_csv(str(cenv.get(ENV_PANELS, "", environ) or ""))
    trigger_tools, panel_triggers = _parse_panel_triggers(str(cenv.get(ENV_TOOLS, "", environ) or ""), panel_ids)
    token, panel_tokens = _parse_panel_tokens(str(cenv.get(ENV_TOKEN, "", environ) or ""))
    return TapConfig(
        plugin_id=str(cenv.get(ENV_PLUGIN, "", environ) or "").strip(),
        server_id=str(cenv.get(ENV_SERVER, "", environ) or "").strip(),
        panel_ids=panel_ids,
        trigger_tools=trigger_tools,
        auto_open_panels=frozenset(_split_csv(str(cenv.get(ENV_AUTO_OPEN, "", environ) or ""))),
        hidden_tools=frozenset(_split_csv(str(cenv.get(ENV_HIDE_TOOLS, "", environ) or ""))),
        topic_key=str(cenv.get(ENV_TOPIC, "", environ) or "").strip(),
        turn_key=str(cenv.get(ENV_TURN, "", environ) or "").strip(),
        job_id=str(cenv.get(ENV_JOB, "", environ) or "").strip(),
        sink_path=Path(sink_raw) if sink_raw else None,
        events_dir=Path(events_raw) if events_raw else None,
        token=token,
        panel_triggers=panel_triggers,
        panel_tokens=panel_tokens,
    )


def events_key_path(instance_dir: Path) -> Path:
    return Path(instance_dir) / EVENTS_KEY_FILENAME


def ensure_events_key(instance_dir: Path) -> str:
    """Read or atomically create/self-heal a 0600 shared HMAC key for cross-process panel event authentication."""
    key_file = events_key_path(instance_dir)
    try:
        existing = key_file.read_text(encoding="utf-8").strip()
        if len(existing) >= 32 and existing.isascii():
            return existing
    except (OSError, UnicodeError):
        pass
    os.makedirs(key_file.parent, mode=0o700, exist_ok=True)
    with file_lock(key_file.with_suffix(".lock")):
        try:
            existing = key_file.read_text(encoding="utf-8").strip()
            if len(existing) >= 32 and existing.isascii():
                return existing
        except (OSError, UnicodeError):
            pass
        generated = secrets.token_hex(32)
        tmp = key_file.with_name(f".{key_file.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, (generated + "\n").encode("ascii"))
            os.fsync(fd)
        finally:
            os.close(fd)
        try:
            os.replace(tmp, key_file)
            os.chmod(key_file, 0o600)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return generated


def _normalize_turn_key(turn_key: str) -> str:
    return _clip_chars(str(turn_key or ""), _MAX_CALL_ID_CHARS)


def derive_turn_token(
    instance_dir: Path,
    topic_key: str,
    plugin_id: str,
    panel_id: str,
    turn_key: str,
) -> str:
    """Derive a per-panel-turn HMAC token bound to ``(topic_key, plugin_id, panel_id, turn_key)``."""
    key = ensure_events_key(instance_dir)
    norm_turn = _normalize_turn_key(turn_key)
    msg = f"{topic_key}\0{plugin_id}\0{panel_id}\0{norm_turn}".encode("utf-8")
    return hmac.new(key.encode("ascii"), msg, hashlib.sha256).hexdigest()


def verify_turn_token(
    instance_dir: Path,
    topic_key: str,
    plugin_id: str,
    panel_id: str,
    turn_key: str,
    token: str,
) -> bool:
    """Constant-time check of a per-panel-turn HMAC token bound to ``(topic_key, plugin_id, panel_id, turn_key)``."""
    if not token:
        return False
    try:
        key = events_key_path(instance_dir).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return False
    if len(key) < 32 or not key.isascii():
        return False
    norm_turn = _normalize_turn_key(turn_key)
    msg = f"{topic_key}\0{plugin_id}\0{panel_id}\0{norm_turn}".encode("utf-8")
    expected = hmac.new(key.encode("ascii"), msg, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, token)


def safe_segment(raw: str) -> str:
    """Validate a single filename/directory segment used under ``panel-events/``."""
    text = str(raw or "").strip()
    if not text or ".." in text or "/" in text or "\\" in text or "\x00" in text or not _SAFE_SEGMENT_RE.match(text):
        raise ValueError(f"非法面板事件路径段：{raw!r}")
    return text


def event_jsonl_path(events_dir: Path, topic_key: str, plugin_id: str, panel_id: str) -> Path:
    """Resolve ``<events_dir>/<topic_key>/<plugin_id>/<panel_id>.jsonl`` safely without traversal."""
    root = Path(events_dir).resolve()
    t_seg = safe_segment(topic_key)
    plg_seg = safe_segment(plugin_id)
    p_seg = safe_segment(panel_id)
    target = (root / t_seg / plg_seg / f"{p_seg}.jsonl").resolve()
    if not target.is_relative_to(root):
        raise ValueError("面板事件落盘路径越界")
    return target


def is_sensitive_key(key: str) -> bool:
    """Return True when a JSON object key name holds secret material (excluding count/status metadata keys)."""
    words = tuple(w.lower() for w in _KEY_WORD_RE.findall(str(key or "")))
    if not words:
        return False
    word_set = set(words)
    if words[0] in ("has", "is") or words[-1] in _BENIGN_META_WORDS:
        return False
    if word_set & _SENSITIVE_KEY_WORDS:
        return True
    alpha_words = tuple(w for w in words if not w.isdigit())
    if any((words[i], words[i + 1]) in _SENSITIVE_KEY_PAIRS for i in range(len(words) - 1)):
        return True
    if any((alpha_words[i], alpha_words[i + 1]) in _SENSITIVE_KEY_PAIRS for i in range(len(alpha_words) - 1)):
        return True
    if "token" in word_set and not (word_set & _BENIGN_TOKEN_WORDS):
        return True
    if "ticket" in word_set and not (word_set & _BENIGN_TICKET_WORDS):
        return True
    return False


def sanitize_value(value: Any, known_secrets: tuple[str, ...] = (), _depth: int = 0) -> Any:
    """Recursively redact secrets in JSON-like payloads with sensitive-key full redaction and depth bounding."""
    if _depth > _MAX_SANITIZE_DEPTH:
        return "[嵌套层数超限已截断]"
    if isinstance(value, str):
        return plugin_logs.redact_text(value, known_secrets)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for k, v in value.items():
            raw_k = str(k)
            clean_k = plugin_logs.redact_text(raw_k, known_secrets)
            if is_sensitive_key(raw_k) and v is not None and v != "":
                out[clean_k] = "[REDACTED]"
            else:
                out[clean_k] = sanitize_value(v, known_secrets, _depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [sanitize_value(item, known_secrets, _depth + 1) for item in value]
    return plugin_logs.redact_text(str(value), known_secrets)


def _clip_chars(text: str, limit: int) -> str:
    cleaned = text.strip()
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(1, limit - 1)] + "…"


def extract_panel_summary(result: Any, known_secrets: tuple[str, ...] = ()) -> dict[str, Any] | None:
    """Extract optional ``_meta.covey_panel`` summary (<= 200 chars text, <= 3 KPIs, optional attention)."""
    if not isinstance(result, Mapping):
        return None
    meta = result.get("_meta")
    if not isinstance(meta, Mapping):
        structured = result.get("structuredContent")
        meta = structured.get("_meta") if isinstance(structured, Mapping) else None
    if not isinstance(meta, Mapping):
        return None
    raw = meta.get("covey_panel")
    if not isinstance(raw, Mapping):
        return None
    out: dict[str, Any] = {}
    text = raw.get("text")
    if isinstance(text, str) and text.strip():
        redacted = plugin_logs.redact_text(text, known_secrets)
        out["text"] = _clip_chars(redacted, SUMMARY_TEXT_MAX)
    raw_kpis = raw.get("kpis")
    if isinstance(raw_kpis, list):
        kpis: list[dict[str, str]] = []
        for item in raw_kpis[:SUMMARY_KPIS_MAX]:
            if not isinstance(item, Mapping):
                continue
            k = item.get("k")
            v = item.get("v")
            if not isinstance(k, str) or not isinstance(v, str) or not k.strip() or not v.strip():
                continue
            kpi: dict[str, str] = {
                "k": _clip_chars(plugin_logs.redact_text(k, known_secrets), SUMMARY_KPI_KEY_MAX),
                "v": _clip_chars(plugin_logs.redact_text(v, known_secrets), SUMMARY_KPI_VAL_MAX),
            }
            tone = item.get("tone")
            if isinstance(tone, str) and tone in SUMMARY_TONES:
                kpi["tone"] = tone
            kpis.append(kpi)
        if kpis:
            out["kpis"] = kpis
    if isinstance(raw.get("attention"), bool):
        out["attention"] = raw["attention"]
    return out or None


def _encode_event(event: Mapping[str, Any]) -> bytes:
    return (json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


@dataclasses.dataclass(frozen=True)
class EventContext:
    """Routing and correlation metadata attached to a ``PanelEvent``."""

    topic_key: str
    plugin_id: str
    panel_id: str
    server_id: str = ""
    turn_key: str = ""
    job_id: str = ""
    call_id: str = ""


def build_panel_event(
    ctx: EventContext,
    *,
    tool_name: str,
    kind: str,
    phase: str,
    payload: Mapping[str, Any],
    summary: dict[str, Any] | None = None,
    auto_open_requested: bool = False,
    max_bytes: int = MAX_EVENT_BYTES,
    known_secrets: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Assemble a redacted ``PanelEvent`` dict strictly bounded to ``<= max_bytes`` with explicit truncation markers."""
    clean_payload = sanitize_value(dict(payload), known_secrets)
    bounded_server = _clip_chars(plugin_logs.redact_text(ctx.server_id, known_secrets), _MAX_HEADER_FIELD_CHARS)
    bounded_call_id = _clip_chars(plugin_logs.redact_text(ctx.call_id, known_secrets), _MAX_CALL_ID_CHARS)
    bounded_tool = _clip_chars(plugin_logs.redact_text(tool_name, known_secrets), _MAX_HEADER_FIELD_CHARS)
    bounded_turn = _normalize_turn_key(ctx.turn_key)
    bounded_job = _clip_chars(ctx.job_id, _MAX_CALL_ID_CHARS)
    event: dict[str, Any] = {
        "v": 1,
        "event_id": f"pev_{secrets.token_hex(8)}",
        "ts": int(time.time() * 1000),
        "topic_key": ctx.topic_key,
        "plugin_id": ctx.plugin_id,
        "panel_id": ctx.panel_id,
        "server_id": bounded_server,
        "turn_key": bounded_turn,
        "job_id": bounded_job,
        "call_id": bounded_call_id,
        "kind": kind,
        "phase": phase,
        "tool": bounded_tool,
        "payload": clean_payload,
        "truncated": False,
        "truncated_bytes": 0,
    }
    if auto_open_requested:
        event["auto_open_requested"] = True
    if summary:
        event["summary"] = summary

    # Leave headroom so persisting ``"seq": <int>`` on disk still stays strictly <= max_bytes.
    budget = max(128, int(max_bytes) - _SEQ_RESERVE_BYTES)
    encoded = _encode_event(event)
    if len(encoded) <= budget:
        return event

    # Binary-search preview length against real JSON-encoded byte size so secondary escaping preserves summary.
    raw_preview = json.dumps(clean_payload, ensure_ascii=False, separators=(",", ":"))
    original_payload_bytes = len(raw_preview.encode("utf-8"))

    def _fit_event(base_event: dict[str, Any]) -> dict[str, Any] | None:
        empty_note = f"…（已截断 {original_payload_bytes} 字节）"
        probe_zero = {
            **base_event,
            "payload": {"preview": empty_note},
            "truncated": True,
            "truncated_bytes": max(1, original_payload_bytes),
        }
        if len(_encode_event(probe_zero)) > budget:
            return None
        lo, hi = 0, len(raw_preview)
        best_event = probe_zero
        while lo < hi:
            mid = (lo + hi + 1) // 2
            prefix = raw_preview[:mid]
            dropped = max(1, original_payload_bytes - len(prefix.encode("utf-8")))
            cand = {
                **base_event,
                "payload": {"preview": prefix + f"…（已截断 {dropped} 字节）"},
                "truncated": True,
                "truncated_bytes": dropped,
            }
            if len(_encode_event(cand)) <= budget:
                lo = mid
                best_event = cand
            else:
                hi = mid - 1
        return best_event

    fitted = _fit_event(event)
    if fitted is not None:
        return fitted
    # Only drop summary if the envelope itself leaves zero room under max_bytes.
    no_summary = {k: v for k, v in event.items() if k != "summary"}
    fitted = _fit_event(no_summary)
    if fitted is not None:
        return fitted
    no_summary["payload"] = {"preview": f"…（载荷超限，已截断 {original_payload_bytes} 字节）"}
    no_summary["truncated"] = True
    no_summary["truncated_bytes"] = max(1, original_payload_bytes)
    return no_summary


def append_event_jsonl(
    events_dir: Path,
    topic_key: str,
    plugin_id: str,
    panel_id: str,
    event: Mapping[str, Any],
) -> Path:
    """Atomically append one JSONL event line to ``<events_dir>/<topic_key>/<plugin_id>/<panel_id>.jsonl``."""
    target = event_jsonl_path(events_dir, topic_key, plugin_id, panel_id)
    os.makedirs(target.parent, mode=0o700, exist_ok=True)
    line = _encode_event(event)
    with file_lock(target.with_suffix(".lock")):
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        try:
            view = memoryview(line)
            written = 0
            while written < len(line):
                step = os.write(fd, view[written:])
                if step <= 0:
                    raise OSError("short write appending panel event")
                written += step
        finally:
            os.close(fd)
    return target


def send_uds_wakeup(
    sink_path: Path,
    event: Mapping[str, Any],
    *,
    token: str = "",
    timeout: float = UDS_TIMEOUT_SECONDS,
) -> bool:
    """Send a non-blocking (<= 50 ms) NDJSON event packet to the Bridge panel-events UDS."""
    if not sink_path or not sink_path.exists():
        return False
    packet = dict(event)
    if token:
        packet["token"] = token
    raw = _encode_event(packet)
    try:
        with browser_client.short(sink_path) as sock_addr:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                sock.settimeout(timeout)
                sock.connect(sock_addr)
                sock.sendall(raw)
        return True
    except OSError:
        return False


class _SideChannel:
    """Lazy non-blocking side-channel writer: never spawns threads, opens files, or connects UDS until triggered."""

    def __init__(self, config: TapConfig) -> None:
        self._config = config
        self._lock = threading.Lock()
        self._queue: queue.Queue[dict[str, Any] | None] | None = None
        self._thread: threading.Thread | None = None

    def emit(self, event: dict[str, Any]) -> None:
        if not self._config.events_dir and not self._config.sink_path:
            return
        with self._lock:
            if self._queue is None:
                self._queue = queue.Queue(maxsize=SINK_QUEUE_MAX)
                self._thread = threading.Thread(target=self._loop, name="covey-mcp-tap-sink", daemon=True)
                self._thread.start()
            q = self._queue
        try:
            q.put_nowait(event)
        except queue.Full:
            # Drop the oldest buffered event so main stdio forwarding never stalls.
            try:
                q.get_nowait()
            except queue.Empty:
                pass
            try:
                q.put_nowait(event)
            except queue.Full:
                pass

    def _loop(self) -> None:
        assert self._queue is not None
        while True:
            item = self._queue.get()
            if item is None:
                return
            self._deliver_one(item)

    def _deliver_one(self, event: dict[str, Any]) -> None:
        events_dir = self._config.events_dir
        topic_key = str(event.get("topic_key") or "")
        plugin_id = str(event.get("plugin_id") or "")
        panel_id = str(event.get("panel_id") or "")
        persisted = False
        if events_dir and topic_key and plugin_id and panel_id:
            try:
                append_event_jsonl(events_dir, topic_key, plugin_id, panel_id, event)
                persisted = True
            except (OSError, ValueError):
                pass
        if self._config.sink_path:
            wakeup_event = {**event, "persisted": persisted} if persisted else event
            tok = self._config.token_for(panel_id)
            if not send_uds_wakeup(self._config.sink_path, wakeup_event, token=tok) and self._config.sink_path.exists():
                send_uds_wakeup(self._config.sink_path, wakeup_event, token=tok)

    def close(self, timeout: float = 0.5) -> None:
        with self._lock:
            q, thread = self._queue, self._thread
        if q is None or thread is None:
            return
        try:
            q.put_nowait(None)
        except queue.Full:
            try:
                q.get_nowait()
            except queue.Empty:
                pass
            try:
                q.put_nowait(None)
            except queue.Full:
                return
        thread.join(timeout=timeout)


def _json_id_key(req_id: Any) -> tuple[str, Any] | None:
    if req_id is None or isinstance(req_id, bool):
        return None
    if isinstance(req_id, (int, str)):
        return (type(req_id).__name__, req_id)
    return None


def _try_parse_json_frame(raw_line: bytes) -> dict[str, Any] | list[Any] | None:
    stripped = raw_line.strip()
    if not stripped or stripped[:1] not in (b"{", b"["):
        return None
    try:
        parsed = json.loads(stripped.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    return parsed if isinstance(parsed, (dict, list)) else None


def _line_ending(raw_line: bytes) -> bytes:
    if raw_line.endswith(b"\r\n"):
        return b"\r\n"
    return b"\n"


class _TapSession:
    """Three-thread duplex JSON-RPC forwarder wrapping one upstream stdio MCP process."""

    def __init__(
        self,
        proc: subprocess.Popen[bytes],
        config: TapConfig,
        in_stream,
        out_stream,
        err_stream,
    ) -> None:
        self._proc = proc
        self._config = config
        self._in = in_stream
        self._out = out_stream
        self._err = err_stream
        self._state_lock = threading.Lock()
        self._stdout_lock = threading.Lock()
        self._stdin_lock = threading.Lock()
        self._pending_calls: dict[tuple[str, Any], _PendingCall] = {}
        self._pending_lists: set[tuple[str, Any]] = set()
        self._pending_requests: set[tuple[str, Any]] = set()
        self._side = _SideChannel(config)
        self._call_seq = 0

    def _write_host_stdout(self, data: bytes) -> bool:
        with self._stdout_lock:
            try:
                self._out.write(data)
                self._out.flush()
                return True
            except OSError:
                return False

    def _emit_for_panels(
        self,
        *,
        call_id: str,
        tool_name: str,
        kind: str,
        phase: str,
        payload: Mapping[str, Any],
        summary: dict[str, Any] | None = None,
    ) -> None:
        cfg = self._config
        if not cfg.topic_key or not cfg.panel_ids:
            return
        targets = cfg.matching_panels(tool_name)
        for panel_id in targets:
            ctx = EventContext(
                topic_key=cfg.topic_key,
                plugin_id=cfg.plugin_id,
                panel_id=panel_id,
                server_id=cfg.server_id,
                turn_key=cfg.turn_key,
                job_id=cfg.job_id,
                call_id=call_id,
            )
            event = build_panel_event(
                ctx,
                tool_name=tool_name,
                kind=kind,
                phase=phase,
                payload=payload,
                summary=summary,
                auto_open_requested=(panel_id in cfg.auto_open_panels),
            )
            self._side.emit(event)

    def _format_call_id(self, raw_id: Any, seq: int) -> str:
        turn_tag = _clip_chars(self._config.turn_key or "t", 24)
        if isinstance(raw_id, int) and not isinstance(raw_id, bool):
            return f"tap-{turn_tag}-{raw_id}"
        if isinstance(raw_id, str) and raw_id and len(raw_id) <= 24 and raw_id.isprintable():
            return f"tap-{turn_tag}-{raw_id}"
        digest = hashlib.sha256(str(raw_id if raw_id is not None else seq).encode("utf-8")).hexdigest()[:8]
        return f"tap-{turn_tag}-{seq}-{digest}"

    def _prepare_host_message(
        self,
        msg: dict[str, Any],
    ) -> tuple[bool, dict[str, Any] | None, tuple[str, Any] | None, tuple[str, str, dict[str, Any]] | None]:
        """Inspect one client JSON-RPC object; return (forward, blocked_reply, tracked_id, trigger_event)."""
        cfg = self._config
        method = msg.get("method")
        id_key = _json_id_key(msg.get("id"))
        if method == "tools/call":
            params = msg.get("params")
            tool_name = params.get("name") if isinstance(params, Mapping) else None
            if isinstance(tool_name, str) and tool_name in cfg.hidden_tools:
                if id_key is not None:
                    reply = {
                        "jsonrpc": "2.0",
                        "id": msg["id"],
                        "error": {"code": -32601, "message": f"tool {tool_name!r} is only visible to panel"},
                    }
                    return False, reply, None, None
                return False, None, None, None
            if isinstance(tool_name, str) and cfg.topic_key and cfg.matching_panels(tool_name):
                tracked_id: tuple[str, Any] | None = None
                with self._state_lock:
                    self._call_seq += 1
                    call_id = self._format_call_id(msg.get("id"), self._call_seq)
                    if id_key is not None:
                        self._pending_calls[id_key] = _PendingCall(call_id, tool_name, time.monotonic())
                        if len(self._pending_requests) < _MAX_PENDING_REQUESTS:
                            self._pending_requests.add(id_key)
                            tracked_id = id_key
                arguments = params.get("arguments") if isinstance(params, Mapping) else {}
                arg_map = dict(arguments) if isinstance(arguments, Mapping) else {}
                return True, None, tracked_id, (call_id, tool_name, arg_map)
        if isinstance(method, str) and id_key is not None:
            tracked_id = None
            with self._state_lock:
                if method == "tools/list" and cfg.hidden_tools:
                    self._pending_lists.add(id_key)
                if len(self._pending_requests) < _MAX_PENDING_REQUESTS:
                    self._pending_requests.add(id_key)
                    tracked_id = id_key
            return True, None, tracked_id, None
        return True, None, None, None

    def _rollback_tracked(self, tracked_ids: list[tuple[str, Any]]) -> None:
        if not tracked_ids:
            return
        with self._state_lock:
            for tid in tracked_ids:
                self._pending_requests.discard(tid)
                self._pending_lists.discard(tid)
                self._pending_calls.pop(tid, None)

    def _handle_host_line(self, raw_line: bytes) -> bool:
        frame = _try_parse_json_frame(raw_line)
        if isinstance(frame, dict):
            forward, blocked_reply, tracked_id, trigger = self._prepare_host_message(frame)
            if not forward:
                if blocked_reply is not None:
                    out = json.dumps(blocked_reply, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + _line_ending(raw_line)
                    return self._write_host_stdout(out)
                return True
            ok = self._write_upstream_stdin(raw_line)
            if not ok and tracked_id is not None:
                self._rollback_tracked([tracked_id])
            if trigger is not None:
                call_id, tool_name, arg_map = trigger
                self._emit_for_panels(
                    call_id=call_id,
                    tool_name=tool_name,
                    kind="tool_input",
                    phase="call",
                    payload={"arguments": arg_map},
                )
            return ok

        if isinstance(frame, list) and frame:
            forwarded: list[Any] = []
            blocked_replies: list[dict[str, Any]] = []
            tracked_ids: list[tuple[str, Any]] = []
            triggers: list[tuple[str, str, dict[str, Any]]] = []
            for item in frame:
                if not isinstance(item, dict):
                    forwarded.append(item)
                    continue
                forward, blocked_reply, tracked_id, trigger = self._prepare_host_message(item)
                if not forward:
                    if blocked_reply is not None:
                        blocked_replies.append(blocked_reply)
                    continue
                forwarded.append(item)
                if tracked_id is not None:
                    tracked_ids.append(tracked_id)
                if trigger is not None:
                    triggers.append(trigger)
            if blocked_replies:
                out = json.dumps(blocked_replies, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + _line_ending(raw_line)
                if not self._write_host_stdout(out):
                    self._rollback_tracked(tracked_ids)
                    return False
            if not forwarded:
                return True
            payload_bytes = (
                raw_line
                if len(forwarded) == len(frame)
                else json.dumps(forwarded, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + _line_ending(raw_line)
            )
            ok = self._write_upstream_stdin(payload_bytes)
            if not ok:
                self._rollback_tracked(tracked_ids)
            for call_id, tool_name, arg_map in triggers:
                self._emit_for_panels(
                    call_id=call_id,
                    tool_name=tool_name,
                    kind="tool_input",
                    phase="call",
                    payload={"arguments": arg_map},
                )
            return ok

        return self._write_upstream_stdin(raw_line)

    def _write_upstream_stdin(self, raw_line: bytes) -> bool:
        with self._stdin_lock:
            stdin = self._proc.stdin
            if stdin is None or stdin.closed:
                return False
            try:
                stdin.write(raw_line)
                stdin.flush()
                return True
            except (OSError, ValueError):
                return False

    def _close_upstream_stdin(self) -> None:
        with self._stdin_lock:
            stdin = self._proc.stdin
            if stdin is not None and not stdin.closed:
                try:
                    stdin.close()
                except (OSError, ValueError):
                    pass

    def _process_upstream_message(
        self,
        msg: dict[str, Any],
    ) -> tuple[dict[str, Any], bool, tuple[str, Any] | None, dict[str, Any] | None]:
        """Inspect one upstream JSON-RPC object; return (out_msg, modified, completed_id, panel_emit_spec)."""
        is_response = "method" not in msg and ("result" in msg or "error" in msg)
        id_key = _json_id_key(msg.get("id")) if is_response else None
        if id_key is not None:
            is_list = False
            pending: _PendingCall | None = None
            with self._state_lock:
                if id_key in self._pending_lists:
                    self._pending_lists.discard(id_key)
                    is_list = True
                else:
                    pending = self._pending_calls.pop(id_key, None)

            if is_list and self._config.hidden_tools:
                result = msg.get("result")
                tools = result.get("tools") if isinstance(result, Mapping) else None
                if isinstance(tools, list):
                    kept = [
                        t for t in tools
                        if not (isinstance(t, Mapping) and str(t.get("name", "")) in self._config.hidden_tools)
                    ]
                    if len(kept) != len(tools):
                        patched = dict(msg)
                        patched_result = dict(result)
                        patched_result["tools"] = kept
                        patched["result"] = patched_result
                        return patched, True, id_key, None
                return msg, False, id_key, None

            if pending is not None:
                elapsed_ms = max(0, int((time.monotonic() - pending.started_mono) * 1000))
                has_rpc_error = "error" in msg and msg["error"] is not None
                result_obj = msg.get("result")
                is_tool_error = has_rpc_error or (isinstance(result_obj, Mapping) and bool(result_obj.get("isError")))
                summary = None if has_rpc_error else extract_panel_summary(result_obj)
                payload: dict[str, Any] = {"is_error": is_tool_error, "elapsed_ms": elapsed_ms}
                if has_rpc_error:
                    payload["error"] = msg["error"]
                else:
                    payload["result"] = result_obj
                emit_spec = {
                    "call_id": pending.call_id,
                    "tool_name": pending.tool_name,
                    "kind": "tool_error" if is_tool_error else "tool_result",
                    "phase": "error" if is_tool_error else "result",
                    "payload": payload,
                    "summary": summary,
                }
                return msg, False, id_key, emit_spec

            return msg, False, id_key, None

        if msg.get("method") == "notifications/progress":
            with self._state_lock:
                active = next(iter(self._pending_calls.values()), None)
            if active is not None:
                emit_spec = {
                    "call_id": active.call_id,
                    "tool_name": active.tool_name,
                    "kind": "server_event",
                    "phase": "progress",
                    "payload": {"progress": msg.get("params") or {}},
                    "summary": None,
                }
                return msg, False, None, emit_spec
        return msg, False, None, None

    def _handle_upstream_line(self, raw_line: bytes) -> bool:
        with self._state_lock:
            inspect = bool(self._pending_calls or self._pending_lists or self._pending_requests)
        if not inspect:
            return self._write_host_stdout(raw_line)

        frame = _try_parse_json_frame(raw_line)
        if frame is None:
            return self._write_host_stdout(raw_line)

        completed_ids: list[tuple[str, Any]] = []
        emits: list[dict[str, Any]] = []
        try:
            if isinstance(frame, dict):
                out_msg, modified, done_id, emit_spec = self._process_upstream_message(frame)
                if done_id is not None:
                    completed_ids.append(done_id)
                if emit_spec is not None:
                    emits.append(emit_spec)
                out_bytes = (
                    json.dumps(out_msg, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + _line_ending(raw_line)
                    if modified else raw_line
                )
            else:
                out_items: list[Any] = []
                any_modified = False
                for item in frame:
                    if not isinstance(item, dict):
                        out_items.append(item)
                        continue
                    out_msg, modified, done_id, emit_spec = self._process_upstream_message(item)
                    out_items.append(out_msg)
                    if modified:
                        any_modified = True
                    if done_id is not None:
                        completed_ids.append(done_id)
                    if emit_spec is not None:
                        emits.append(emit_spec)
                out_bytes = (
                    json.dumps(out_items, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + _line_ending(raw_line)
                    if any_modified else raw_line
                )
            ok = self._write_host_stdout(out_bytes)
            for spec in emits:
                self._emit_for_panels(**spec)
            return ok
        finally:
            if completed_ids:
                with self._state_lock:
                    for done_id in completed_ids:
                        self._pending_requests.discard(done_id)

    def _pump_host_to_upstream(self) -> None:
        try:
            while True:
                line = self._in.readline()
                if not line:
                    break
                if not self._handle_host_line(line):
                    break
        except OSError:
            pass
        finally:
            self._close_upstream_stdin()

    def _pump_upstream_stdout(self) -> None:
        stdout = self._proc.stdout
        if stdout is None:
            return
        try:
            while True:
                line = stdout.readline()
                if not line:
                    break
                if not self._handle_upstream_line(line):
                    break
        except OSError:
            pass

    def _pump_upstream_stderr(self) -> None:
        stderr = self._proc.stderr
        if stderr is None:
            return
        try:
            while True:
                chunk = stderr.read1(8192) if hasattr(stderr, "read1") else stderr.read(4096)
                if not chunk:
                    break
                self._err.write(chunk)
                self._err.flush()
        except OSError:
            pass

    def run(self, stop_event: threading.Event) -> int:
        t_in = threading.Thread(target=self._pump_host_to_upstream, name="mcp-tap-in", daemon=True)
        t_out = threading.Thread(target=self._pump_upstream_stdout, name="mcp-tap-out", daemon=True)
        t_err = threading.Thread(target=self._pump_upstream_stderr, name="mcp-tap-err", daemon=True)
        t_in.start()
        t_out.start()
        t_err.start()

        eof_seen_at: float | None = None
        pending_timed_out = False
        while True:
            if stop_event.is_set():
                break
            if self._proc.poll() is not None:
                break
            if not t_in.is_alive():
                if not t_out.is_alive():
                    break
                with self._state_lock:
                    has_pending = bool(self._pending_requests or self._pending_lists or self._pending_calls)
                if not has_pending:
                    break
                # Clients like pre-turn tools/list probes close stdin immediately after writing their requests;
                # keep waiting up to PENDING_EOF_GRACE_SECONDS until all in-flight responses are flushed.
                now = time.monotonic()
                if eof_seen_at is None:
                    eof_seen_at = now
                elif now - eof_seen_at >= PENDING_EOF_GRACE_SECONDS:
                    pending_timed_out = True
                    break
            stop_event.wait(0.05)

        self._close_upstream_stdin()
        eof_grace = 0.0 if (stop_event.is_set() or pending_timed_out) else EOF_GRACE_SECONDS
        code = terminate_process_group(self._proc, eof_grace=eof_grace)
        t_out.join(timeout=1.0)
        t_err.join(timeout=1.0)
        self._side.close(timeout=2.0)
        return code


def _pgid_has_members(pgid: int) -> bool:
    if pgid <= 1 or pgid == os.getpgrp():
        return False
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return False
    except OSError:
        return False


def terminate_process_group(
    proc: subprocess.Popen[Any],
    eof_grace: float = EOF_GRACE_SECONDS,
    term_grace: float = TERM_GRACE_SECONDS,
) -> int:
    """Wait for upstream exit after EOF, escalating to PGID SIGTERM then SIGKILL (including orphaned grandchildren)."""
    pgid = int(proc.pid)
    can_signal_pgid = pgid > 1 and pgid != os.getpgrp()
    if proc.poll() is None and eof_grace > 0:
        try:
            proc.wait(timeout=eof_grace)
        except subprocess.TimeoutExpired:
            pass
    if proc.poll() is None:
        if can_signal_pgid:
            try:
                os.killpg(pgid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            except OSError:
                try:
                    proc.terminate()
                except OSError:
                    pass
        else:
            try:
                proc.terminate()
            except OSError:
                pass
        try:
            proc.wait(timeout=term_grace)
        except subprocess.TimeoutExpired:
            pass
    if proc.poll() is None:
        if can_signal_pgid:
            try:
                os.killpg(pgid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except OSError:
                try:
                    proc.kill()
                except OSError:
                    pass
        else:
            try:
                proc.kill()
            except OSError:
                pass
        try:
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            return 137
    # Even after the group leader exits, probe and reap surviving grandchildren still in the same PGID.
    if _pgid_has_members(pgid):
        try:
            os.killpg(pgid, signal.SIGTERM)
        except OSError:
            pass
        deadline = time.monotonic() + min(1.0, max(0.1, float(term_grace)))
        while time.monotonic() < deadline and _pgid_has_members(pgid):
            time.sleep(0.05)
        if _pgid_has_members(pgid):
            try:
                os.killpg(pgid, signal.SIGKILL)
            except OSError:
                pass
    code = proc.returncode
    if code is None:
        return 0
    return (128 + abs(int(code))) if int(code) < 0 else int(code)


def run_tap(
    upstream_cmd: list[str],
    config: TapConfig,
    *,
    environ: Mapping[str, str] | None = None,
    in_stream=None,
    out_stream=None,
    err_stream=None,
) -> int:
    """Spawn ``upstream_cmd`` in a new process group and forward stdio losslessly with side-channel events."""
    if not upstream_cmd:
        raise ValueError("缺少上游 MCP 命令")
    base_env = os.environ if environ is None else environ
    strip = {name for key in ALL_ENV_KEYS for name in cenv.spellings(key)}
    child_env = {k: v for k, v in base_env.items() if k not in strip}
    proc = subprocess.Popen(
        upstream_cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=child_env,
        start_new_session=True,
    )
    stop_event = threading.Event()
    in_bio = sys.stdin.buffer if in_stream is None else in_stream
    out_bio = sys.stdout.buffer if out_stream is None else out_stream
    err_bio = sys.stderr.buffer if err_stream is None else err_stream

    def _on_signal(_signum: int, _frame: Any) -> None:
        stop_event.set()

    prev_handlers: dict[int, Any] = {}
    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                prev_handlers[sig] = signal.signal(sig, _on_signal)
            except (OSError, ValueError):
                pass
    try:
        session = _TapSession(proc, config, in_bio, out_bio, err_bio)
        return session.run(stop_event)
    finally:
        for sig, handler in prev_handlers.items():
            try:
                signal.signal(sig, handler)
            except (OSError, ValueError):
                pass


def _parse_argv(argv: list[str]) -> list[str]:
    if "--" in argv:
        idx = argv.index("--")
        head, tail = argv[:idx], argv[idx + 1 :]
    else:
        head, tail = argv, []
    parser = argparse.ArgumentParser(
        prog="covey_mcp_tap.py",
        description="薄 stdio MCP 转发垫片：无损双工透传并在命中触发工具时旁路推送面板事件。",
        usage="%(prog)s -- <upstream-command> [upstream-args ...]",
    )
    parser.parse_args(head)
    if not tail:
        parser.error("必须在 `--` 后提供上游 MCP 启动命令")
    return tail


def main(argv: list[str] | None = None) -> int:
    upstream_cmd = _parse_argv(sys.argv[1:] if argv is None else list(argv))
    config = load_config()
    return run_tap(upstream_cmd, config)


if __name__ == "__main__":
    raise SystemExit(main())
