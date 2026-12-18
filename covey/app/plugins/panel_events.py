"""Bridge panel-events UDS listener, monotonic sequence ring buffer, and JSONL reader for sandboxed panels.

Listens on ``<instance_dir>/panel-events.sock`` (same-UID ``SO_PEERCRED`` + per-panel-turn 4-tuple HMAC token check),
maintains a monotonic ``seq`` and 16-entry ring buffer per ``(topic_key, plugin_id, panel_id)`` synchronized with the
on-disk JSONL order, ingests ``panel.event`` notifications from plugin backends with binding/hard-zone/rate checks, and
exposes JSONL reading primitives for downstream web sync consumers.
"""
from __future__ import annotations

import collections
import json
import logging
import math
import os
import re
import socket
import struct
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from covey.app.plugins import plugin_topic_steer
from covey.core import browser_client, mcp_tap, plugin_inject, plugin_logs, plugin_manifest, plugin_store
from covey.core.file_lock import file_lock
from covey.core.state import ensure_private_dir

LOG = logging.getLogger(__name__)

RING_SIZE = 16
MAX_UDS_PACKET_BYTES = 128 * 1024
UDS_CONN_DEADLINE_SECONDS = 0.5
MAX_JSONL_READ_LIMIT = 500
MAX_PLUGIN_EVENTS_PER_MIN = 120
PLUGIN_EVENT_RATE_WINDOW = 60.0
_SEEN_IDS_CAP = 128
_MAX_TS_MS = 9_999_999_999_999_999
_MAX_TRUNCATED_BYTES = 10**12
_DEFAULT_EVENT_ID_BYTES = len(json.dumps("pev_" + "0" * 16).encode("utf-8"))
_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_CTRL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")
_PANEL_EVENT_KINDS = frozenset({"tool_input", "tool_result", "tool_error", "panel_state", "server_event"})
_PANEL_EVENT_PHASES = frozenset({"call", "progress", "result", "error", "event", "state"})


def _safe_int(raw: Any, default: int = 0) -> int:
    if raw is None or isinstance(raw, bool):
        return default
    if isinstance(raw, float) and not math.isfinite(raw):
        return default
    try:
        return int(raw)
    except (TypeError, ValueError, OverflowError):
        return default


def _clean_event_token(raw: str) -> str:
    return _CTRL_CHAR_RE.sub("", _ANSI_ESCAPE_RE.sub("", raw))


def read_jsonl(
    events_dir: Path,
    topic_key: str,
    plugin_id: str,
    panel_id: str,
    *,
    after_seq: int = 0,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """Read persisted ``PanelEvent`` records from ``<events_dir>/<topic_key>/<plugin_id>/<panel_id>.jsonl``."""
    try:
        path = mcp_tap.event_jsonl_path(events_dir, topic_key, plugin_id, panel_id)
    except ValueError:
        return []
    if not path.is_file():
        return []
    cap = max(1, min(MAX_JSONL_READ_LIMIT, int(limit)))
    rows: list[dict[str, Any]] = []
    seq = 0
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            for raw in handle:
                text = raw.strip()
                if not text:
                    continue
                try:
                    item = json.loads(text)
                except ValueError:
                    continue
                if not isinstance(item, dict):
                    continue
                raw_seq = item.get("seq")
                if isinstance(raw_seq, int) and not isinstance(raw_seq, bool) and raw_seq > seq:
                    seq = raw_seq
                else:
                    seq += 1
                    item["seq"] = seq
                if seq > after_seq:
                    rows.append(item)
    except OSError as exc:
        LOG.warning("panel events jsonl read failed (%s): %s", path, exc)
        return []
    if len(rows) > cap:
        return rows[-cap:]
    return rows


def _apply_sanitizer(value: Any, sanitizer: Callable[[str], str], _depth: int = 0) -> Any:
    if _depth > 16:
        return "[嵌套层数超限已截断]"
    if isinstance(value, str):
        return sanitizer(value)
    if isinstance(value, Mapping):
        return {
            sanitizer(str(k)): (
                "[REDACTED]" if (mcp_tap.is_sensitive_key(str(k)) and v is not None and v != "")
                else _apply_sanitizer(v, sanitizer, _depth + 1)
            )
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_apply_sanitizer(item, sanitizer, _depth + 1) for item in value]
    return value


def _peer_uid_matches(conn: socket.socket) -> bool:
    so_peercred = getattr(socket, "SO_PEERCRED", None)
    if so_peercred is None:
        return True
    try:
        creds = conn.getsockopt(socket.SOL_SOCKET, so_peercred, struct.calcsize("3i"))
        _pid, uid, _gid = struct.unpack("3i", creds)
        return uid == os.getuid()
    except OSError:
        return False


class PanelEventsService:
    """In-process panel event receiver (UDS + ``panel.event`` notifications) with per-panel seq and 16-item rings."""

    def __init__(
        self,
        paths: plugin_store.PluginPaths,
        state_dir: Path,
        runtime: Any = None,
        require_token: bool = True,
    ) -> None:
        self.paths = paths
        self.state_dir = Path(state_dir)
        self.events_dir = self.state_dir / "panel-events"
        self._runtime = runtime
        self._require_token = require_token
        self._lock = threading.RLock()
        self._rings: dict[tuple[str, str, str], collections.deque[dict[str, Any]]] = {}
        self._seqs: dict[tuple[str, str, str], int] = {}
        self._seen_ids: dict[tuple[str, str, str], collections.deque[str]] = {}
        self._refs: dict[tuple[str, str, str], dict[str, Any]] = {}
        self._disk_state: dict[tuple[str, str, str], tuple[int, int, int, int]] = {}
        self._rate_windows: dict[tuple[str, str], collections.deque[float]] = {}
        self._listeners: list[Callable[[dict[str, Any]], None]] = []
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    def _log(self, msg: str) -> None:
        logger = getattr(self._runtime, "log", None)
        if callable(logger):
            logger(msg)
        else:
            LOG.info("%s", msg)

    @property
    def sock_path(self) -> Path:
        return self.paths.panel_events_sock

    def add_listener(self, listener: Callable[[dict[str, Any]], None]) -> None:
        with self._lock:
            if listener not in self._listeners:
                self._listeners.append(listener)

    def remove_listener(self, listener: Callable[[dict[str, Any]], None]) -> None:
        with self._lock:
            if listener in self._listeners:
                self._listeners.remove(listener)

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            ensure_private_dir(self.sock_path.parent)
            ensure_private_dir(self.events_dir)
            mcp_tap.ensure_events_key(self.paths.instance_dir)
            if self.sock_path.exists() or self.sock_path.is_symlink():
                try:
                    self.sock_path.unlink()
                except OSError:
                    pass
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                with browser_client.short(self.sock_path) as addr:
                    srv.bind(addr)
                try:
                    os.chmod(self.sock_path, 0o600)
                except OSError:
                    pass
                srv.listen(32)
                srv.settimeout(0.25)
            except OSError:
                srv.close()
                raise
            self._sock = srv
            self._thread = threading.Thread(target=self._accept_loop, name="panel-events-uds", daemon=True)
            self._thread.start()

    def close(self) -> None:
        self._stop.set()
        with self._lock:
            srv, thread = self._sock, self._thread
            self._sock = None
            self._thread = None
        if srv is not None:
            try:
                srv.close()
            except OSError:
                pass
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
        if self.sock_path.exists() or self.sock_path.is_symlink():
            try:
                self.sock_path.unlink()
            except OSError:
                pass

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            srv = self._sock
            if srv is None:
                return
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                if self._stop.is_set():
                    return
                time.sleep(0.05)
                continue
            try:
                self._handle_conn(conn)
            except Exception as exc:  # noqa: BLE001 - isolate malformed local UDS client
                self._log(f"panel events uds error: {type(exc).__name__}: {exc}")
            finally:
                try:
                    conn.close()
                except OSError:
                    pass

    def _handle_conn(self, conn: socket.socket) -> None:
        if not _peer_uid_matches(conn):
            self._log("panel events uds rejected peer with different UID")
            return
        deadline = time.monotonic() + UDS_CONN_DEADLINE_SECONDS
        chunks: list[bytes] = []
        total = 0
        while total < MAX_UDS_PACKET_BYTES:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            conn.settimeout(min(0.2, remaining))
            try:
                part = conn.recv(8192)
            except socket.timeout:
                break
            if not part:
                break
            chunks.append(part)
            total += len(part)
            if b"\n" in part:
                break
        if not chunks:
            return
        raw_text = b"".join(chunks).decode("utf-8", errors="replace")
        for line in raw_text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                packet = json.loads(line)
            except ValueError:
                continue
            if isinstance(packet, dict):
                self._ingest_uds_packet(packet)

    def _validate_plugin_panel(
        self,
        plugin_id: str,
        topic_key: str,
        panel_id: str,
        *,
        require_topic_allowed: bool = True,
    ) -> bool:
        try:
            mcp_tap.safe_segment(topic_key)
            mcp_tap.safe_segment(plugin_id)
            mcp_tap.safe_segment(panel_id)
        except ValueError:
            return False
        try:
            record = plugin_store.get_installed(self.paths, plugin_id)
        except ValueError:
            return False
        if not record or not record.get("enabled"):
            return False
        version = str(record.get("current_version") or "").strip()
        try:
            manifest = plugin_store.installed_manifest(self.paths.plugin_version_dir(plugin_id, version)) if version else None
        except (plugin_manifest.ManifestError, OSError, ValueError):
            return False
        if manifest is None or not manifest.permissions.panel_open:
            return False
        if not any(p.id == panel_id for p in manifest.panels):
            return False
        bindings = plugin_inject.read_topic_bindings(self.paths, topic_key)
        binding = bindings.get(plugin_id)
        if not isinstance(binding, Mapping):
            return False
        raw_panel_ids = binding.get("panel_ids")
        if not isinstance(raw_panel_ids, (list, tuple)):
            return False
        bound_panels = [pid.strip() for pid in raw_panel_ids if isinstance(pid, str) and pid.strip()]
        if not bound_panels or panel_id not in bound_panels:
            return False
        if require_topic_allowed:
            access = getattr(self._runtime, "access", None)
            try:
                plugin_topic_steer.check_topic_allowed(self.state_dir, access, topic_key)
            except PermissionError:
                return False
        return True

    def _allow_plugin_event_rate(self, plugin_id: str, topic_key: str) -> bool:
        now = time.monotonic()
        cutoff = now - PLUGIN_EVENT_RATE_WINDOW
        key = (plugin_id, topic_key)
        with self._lock:
            window = self._rate_windows.setdefault(key, collections.deque())
            while window and window[0] < cutoff:
                window.popleft()
            if len(window) >= MAX_PLUGIN_EVENTS_PER_MIN:
                return False
            window.append(now)
            return True

    def _sanitize_inbound_event(self, packet: Mapping[str, Any]) -> dict[str, Any]:
        topic_key = str(packet.get("topic_key") or "").strip()
        plugin_id = str(packet.get("plugin_id") or "").strip()
        panel_id = str(packet.get("panel_id") or "").strip()
        kind = str(packet.get("kind") or "server_event")
        if kind not in _PANEL_EVENT_KINDS:
            kind = "server_event"
        phase = str(packet.get("phase") or "event")
        if phase not in _PANEL_EVENT_PHASES:
            phase = "event"
        raw_payload = packet.get("payload")
        payload = dict(raw_payload) if isinstance(raw_payload, Mapping) else {"value": raw_payload}
        raw_summary = packet.get("summary")
        summary = (
            mcp_tap.extract_panel_summary({"_meta": {"covey_panel": raw_summary}})
            if isinstance(raw_summary, Mapping) else None
        )
        ctx = mcp_tap.EventContext(
            topic_key=topic_key,
            plugin_id=plugin_id,
            panel_id=panel_id,
            server_id=str(packet.get("server_id") or "").strip(),
            turn_key=str(packet.get("turn_key") or "").strip(),
            job_id=str(packet.get("job_id") or "").strip(),
            call_id=str(packet.get("call_id") or "").strip(),
        )
        orig_id = _clean_event_token(str(packet.get("event_id") or "")).strip()
        keep_id = orig_id if (orig_id and len(orig_id) <= 64) else ""
        orig_ts = _safe_int(packet.get("ts"), 0)
        keep_ts = orig_ts if (0 < orig_ts <= _MAX_TS_MS) else 0
        orig_truncated = bool(packet.get("truncated"))
        keep_tb = min(_MAX_TRUNCATED_BYTES, max(1, _safe_int(packet.get("truncated_bytes"), 1))) if orig_truncated else 0
        extra_bytes = 0
        if keep_id:
            extra_bytes += max(0, len(json.dumps(keep_id, ensure_ascii=False).encode("utf-8")) - _DEFAULT_EVENT_ID_BYTES)
        if keep_ts:
            extra_bytes += max(0, len(str(keep_ts)) - 13)
        if orig_truncated:
            extra_bytes += len(str(keep_tb)) + 2
        clean_tool = _clean_event_token(str(packet.get("tool") or "panel_event")).strip() or "panel_event"
        rebuilt = mcp_tap.build_panel_event(
            ctx,
            tool_name=clean_tool,
            kind=kind,
            phase=phase,
            payload=payload,
            summary=summary,
            auto_open_requested=bool(packet.get("auto_open_requested")),
            max_bytes=max(512, mcp_tap.MAX_EVENT_BYTES - extra_bytes),
        )
        if keep_id:
            rebuilt["event_id"] = keep_id
        if keep_ts:
            rebuilt["ts"] = keep_ts
        if orig_truncated and not rebuilt.get("truncated"):
            rebuilt["truncated"] = True
            rebuilt["truncated_bytes"] = keep_tb
        encoded_size = len(mcp_tap._encode_event(rebuilt))
        if encoded_size + mcp_tap._SEQ_RESERVE_BYTES > mcp_tap.MAX_EVENT_BYTES:
            overflow = encoded_size + mcp_tap._SEQ_RESERVE_BYTES - mcp_tap.MAX_EVENT_BYTES
            rebuilt = mcp_tap.build_panel_event(
                ctx,
                tool_name=clean_tool,
                kind=kind,
                phase=phase,
                payload=payload,
                summary=summary,
                auto_open_requested=bool(packet.get("auto_open_requested")),
                max_bytes=max(512, mcp_tap.MAX_EVENT_BYTES - extra_bytes - overflow),
            )
            if keep_id:
                rebuilt["event_id"] = keep_id
            if keep_ts:
                rebuilt["ts"] = keep_ts
            if orig_truncated and not rebuilt.get("truncated"):
                rebuilt["truncated"] = True
                rebuilt["truncated_bytes"] = keep_tb
        return rebuilt

    def _ingest_uds_packet(self, packet: dict[str, Any]) -> dict[str, Any] | None:
        topic_key = str(packet.get("topic_key", "")).strip()
        panel_id = str(packet.get("panel_id", "")).strip()
        plugin_id = str(packet.get("plugin_id", "")).strip()
        turn_key = str(packet.get("turn_key", "")).strip()
        if not turn_key:
            turn_key = str(packet.get("job_id", "")).strip()
        if not topic_key or not panel_id or not plugin_id:
            return None
        token = str(packet.pop("token", "") or "").strip()
        if self._require_token and not mcp_tap.verify_turn_token(
            self.paths.instance_dir, topic_key, plugin_id, panel_id, turn_key, token
        ):
            self._log(f"panel events uds rejected invalid token for {plugin_id}:{panel_id}")
            return None
        if not self._validate_plugin_panel(plugin_id, topic_key, panel_id, require_topic_allowed=True):
            self._log(f"panel events uds rejected unbound or disallowed panel {plugin_id}:{panel_id} on {topic_key}")
            return None
        if not self._allow_plugin_event_rate(plugin_id, topic_key):
            self._log(f"panel events uds rate limited for {plugin_id} on {topic_key}")
            return None
        persisted = bool(packet.pop("persisted", False))
        if persisted:
            return self._ingest_persisted_wakeup(topic_key, plugin_id, panel_id)
        sanitized = self._sanitize_inbound_event(packet)
        return self._append_and_record(sanitized)

    def ingest_plugin_event(
        self,
        plugin_id: str,
        params: Mapping[str, Any],
        *,
        known_secrets: tuple[str, ...] = (),
        sanitizer: Callable[[str], str] | None = None,
    ) -> dict[str, Any] | None:
        """Accept a ``panel.event`` notification emitted by a running plugin backend."""
        if not isinstance(params, Mapping):
            return None
        topic_key = str(params.get("topic_key", "")).strip()
        if not topic_key:
            topic_key = str(params.get("topic_id", "")).strip()
        panel_id = str(params.get("panel_id", "")).strip()
        if not topic_key or not panel_id:
            return None
        if not self._validate_plugin_panel(plugin_id, topic_key, panel_id, require_topic_allowed=True):
            return None
        if not self._allow_plugin_event_rate(plugin_id, topic_key):
            self._log(f"panel.event rate limited for {plugin_id} on {topic_key}")
            return None
        raw_event = str(params.get("event", "")).strip()
        if not raw_event:
            raw_event = str(params.get("tool", "")).strip() or "panel_event"
        # Strip ANSI/control characters before redaction so split secrets cannot reassemble into plaintext.
        raw_event = _clean_event_token(raw_event).strip()
        if sanitizer is not None:
            raw_event = sanitizer(raw_event)
        raw_event = plugin_logs.redact_text(raw_event, known_secrets)
        raw_event = _clean_event_token(raw_event).strip() or "panel_event"
        event_name = raw_event if len(raw_event) <= 64 else (raw_event[:63] + "…")
        raw_kind = str(params.get("kind") or "panel_state").strip()
        kind = raw_kind if raw_kind in _PANEL_EVENT_KINDS else "panel_state"
        raw_data = params.get("data")
        payload = dict(raw_data) if isinstance(raw_data, Mapping) else {"value": raw_data}
        if sanitizer is not None:
            payload = _apply_sanitizer(payload, sanitizer)
        raw_summary = params.get("summary")
        if sanitizer is not None and isinstance(raw_summary, Mapping):
            raw_summary = _apply_sanitizer(dict(raw_summary), sanitizer)
        summary = (
            mcp_tap.extract_panel_summary({"_meta": {"covey_panel": raw_summary}}, known_secrets)
            if isinstance(raw_summary, Mapping) else None
        )
        ctx = mcp_tap.EventContext(
            topic_key=topic_key,
            plugin_id=plugin_id,
            panel_id=panel_id,
            turn_key=str(params.get("turn_key") or "").strip(),
            job_id=str(params.get("job_id") or "").strip(),
        )
        event = mcp_tap.build_panel_event(
            ctx,
            tool_name=event_name,
            kind=kind,
            phase="state" if kind == "panel_state" else "event",
            payload=payload,
            summary=summary,
            known_secrets=known_secrets,
        )
        return self._append_and_record(event)

    def _put_memory_locked(self, key: tuple[str, str, str], stored: dict[str, Any]) -> bool:
        event_id = str(stored.get("event_id") or "").strip()
        seen = self._seen_ids.setdefault(key, collections.deque(maxlen=_SEEN_IDS_CAP))
        if event_id and event_id in seen:
            return False
        if event_id:
            seen.append(event_id)
        seq = _safe_int(stored.get("seq"), 0)
        self._seqs[key] = max(self._seqs.get(key, 0), seq)
        ring = self._rings.setdefault(key, collections.deque(maxlen=RING_SIZE))
        ring.append(stored)
        prev_ref = self._refs.get(key)
        summary_obj = stored.get("summary")
        if isinstance(summary_obj, Mapping):
            raw_text = str(summary_obj.get("text") or "")
            summary_text = raw_text if raw_text else (str(prev_ref.get("summary") or "") if prev_ref else "")
            if isinstance(summary_obj.get("attention"), bool):
                attention = summary_obj["attention"]
            else:
                attention = bool(prev_ref.get("attention")) if prev_ref else False
        else:
            summary_text = str(prev_ref.get("summary") or "") if prev_ref else ""
            attention = bool(prev_ref.get("attention")) if prev_ref else False
        updated_at = _safe_int(stored.get("ts"), int(time.time() * 1000))
        self._refs[key] = {
            "plugin_id": key[1],
            "panel_id": key[2],
            "last_seq": self._seqs[key],
            "updated_at": updated_at,
            "turn_key": str(stored.get("turn_key") or ""),
            "attention": attention,
            "summary": summary_text,
        }
        return True

    def _sync_disk_locked(self, topic_key: str, plugin_id: str, panel_id: str) -> list[dict[str, Any]]:
        """Read any unseen JSONL lines for ``(topic_key, plugin_id, panel_id)`` in disk order to keep seq exact."""
        key = (topic_key, plugin_id, panel_id)
        try:
            target = mcp_tap.event_jsonl_path(self.events_dir, topic_key, plugin_id, panel_id)
        except ValueError:
            return []
        if not target.is_file():
            return []
        try:
            st = target.stat()
        except OSError:
            return []
        size, dev, ino = st.st_size, st.st_dev, st.st_ino
        prev = self._disk_state.get(key)
        if prev is not None:
            offset, disk_seq, prev_dev, prev_ino = prev
            if size < offset or (dev, ino) != (prev_dev, prev_ino):
                # File was truncated, rotated, or atomically replaced: reset in-memory view to match disk.
                self._rings.pop(key, None)
                self._seqs.pop(key, None)
                self._seen_ids.pop(key, None)
                self._refs.pop(key, None)
                offset, disk_seq = 0, 0
            elif size == offset:
                return []
        else:
            offset, disk_seq = 0, 0
        emitted: list[dict[str, Any]] = []
        new_offset = offset
        try:
            with open(target, "rb") as handle:
                handle.seek(offset)
                while True:
                    raw = handle.readline()
                    if not raw or not raw.endswith(b"\n"):
                        break
                    new_offset += len(raw)
                    text = raw.decode("utf-8", errors="replace").strip()
                    if not text:
                        continue
                    try:
                        item = json.loads(text)
                    except ValueError:
                        continue
                    if not isinstance(item, dict):
                        continue
                    raw_seq = item.get("seq")
                    if isinstance(raw_seq, int) and not isinstance(raw_seq, bool) and raw_seq > disk_seq:
                        disk_seq = raw_seq
                    else:
                        disk_seq += 1
                    sanitized = self._sanitize_inbound_event(item)
                    sanitized["seq"] = disk_seq
                    if self._put_memory_locked(key, sanitized):
                        emitted.append(sanitized)
        except OSError as exc:
            self._log(f"panel event jsonl sync failed ({target}): {exc}")
            return emitted
        self._disk_state[key] = (new_offset, disk_seq, dev, ino)
        return emitted

    def _notify_listeners(self, listeners: list[Callable[[dict[str, Any]], None]], events: list[dict[str, Any]]) -> None:
        for ev in events:
            for cb in listeners:
                try:
                    cb(dict(ev))
                except Exception as exc:  # noqa: BLE001 - isolate downstream listeners
                    self._log(f"panel event listener failed: {type(exc).__name__}: {exc}")

    def _ingest_persisted_wakeup(self, topic_key: str, plugin_id: str, panel_id: str) -> dict[str, Any] | None:
        try:
            target = mcp_tap.event_jsonl_path(self.events_dir, topic_key, plugin_id, panel_id)
        except ValueError:
            return None
        with self._lock:
            if target.parent.is_dir():
                with file_lock(target.with_suffix(".lock")):
                    emitted = self._sync_disk_locked(topic_key, plugin_id, panel_id)
            else:
                emitted = []
            listeners = list(self._listeners)
        if emitted:
            self._notify_listeners(listeners, emitted)
            return emitted[-1]
        return None

    def _append_and_record(self, event: dict[str, Any]) -> dict[str, Any] | None:
        topic_key = str(event.get("topic_key") or "").strip()
        plugin_id = str(event.get("plugin_id") or "").strip()
        panel_id = str(event.get("panel_id") or "").strip()
        if not topic_key or not plugin_id or not panel_id:
            return None
        key = (topic_key, plugin_id, panel_id)
        try:
            target = mcp_tap.event_jsonl_path(self.events_dir, topic_key, plugin_id, panel_id)
        except ValueError:
            return None
        os.makedirs(target.parent, mode=0o700, exist_ok=True)
        event_id = str(event.get("event_id") or "").strip()
        with self._lock:
            with file_lock(target.with_suffix(".lock")):
                synced = self._sync_disk_locked(topic_key, plugin_id, panel_id)
                seen = self._seen_ids.setdefault(key, collections.deque(maxlen=_SEEN_IDS_CAP))
                if event_id and event_id in seen:
                    listeners = list(self._listeners)
                    stored = None
                else:
                    prev_state = self._disk_state.get(key)
                    offset = prev_state[0] if prev_state is not None else 0
                    disk_seq = prev_state[1] if prev_state is not None else 0
                    seq = max(self._seqs.get(key, 0), disk_seq) + 1
                    stored = {**event, "seq": seq}
                    line = mcp_tap._encode_event(stored)
                    try:
                        cur_size = target.stat().st_size if target.exists() else 0
                    except OSError:
                        cur_size = offset
                    raw_write = (b"\n" + line) if cur_size > offset else line
                    try:
                        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
                        written = 0
                        pre_size = 0
                        try:
                            pre_size = os.fstat(fd).st_size
                            view = memoryview(raw_write)
                            while written < len(raw_write):
                                step = os.write(fd, view[written:])
                                if step <= 0:
                                    raise OSError("short write appending panel event")
                                written += step
                            end_st = os.fstat(fd)
                        except OSError:
                            if written > 0:
                                try:
                                    os.ftruncate(fd, pre_size)
                                except OSError:
                                    pass
                            raise
                        finally:
                            os.close(fd)
                        self._disk_state[key] = (end_st.st_size, seq, end_st.st_dev, end_st.st_ino)
                    except OSError as exc:
                        self._log(f"panel event jsonl append failed: {exc}")
                        stored = None
                    else:
                        self._put_memory_locked(key, stored)
                    listeners = list(self._listeners)
        to_notify = [*synced, stored] if stored is not None else synced
        if to_notify:
            self._notify_listeners(listeners, to_notify)
        return stored

    def _refresh_if_disk_advanced(self, topic_key: str, plugin_id: str, panel_id: str) -> None:
        """Lightweight ``stat().st_size`` check so a dropped final UDS wakeup or cold restart stays synchronized."""
        key = (topic_key, plugin_id, panel_id)
        try:
            target = mcp_tap.event_jsonl_path(self.events_dir, topic_key, plugin_id, panel_id)
        except ValueError:
            return
        try:
            st = target.stat()
        except OSError:
            return
        with self._lock:
            prev = self._disk_state.get(key)
            if prev is not None and st.st_size == prev[0] and st.st_dev == prev[2] and st.st_ino == prev[3]:
                return
            with file_lock(target.with_suffix(".lock")):
                emitted = self._sync_disk_locked(topic_key, plugin_id, panel_id)
            listeners = list(self._listeners)
        if emitted:
            self._notify_listeners(listeners, emitted)

    def last_seq(self, topic_key: str, plugin_id: str, panel_id: str) -> int:
        self._refresh_if_disk_advanced(topic_key, plugin_id, panel_id)
        key = (topic_key, plugin_id, panel_id)
        with self._lock:
            if key in self._seqs:
                return self._seqs[key]
        rows = read_jsonl(self.events_dir, topic_key, plugin_id, panel_id, after_seq=0, limit=MAX_JSONL_READ_LIMIT)
        return max((_safe_int(row.get("seq"), 0) for row in rows), default=0)

    def recent(
        self,
        topic_key: str,
        plugin_id: str,
        panel_id: str,
        *,
        limit: int = RING_SIZE,
        after_seq: int = 0,
    ) -> list[dict[str, Any]]:
        """Return recent events from the 16-entry ring buffer, falling back to JSONL when older history is requested."""
        self._refresh_if_disk_advanced(topic_key, plugin_id, panel_id)
        cap = max(1, min(MAX_JSONL_READ_LIMIT, int(limit)))
        key = (topic_key, plugin_id, panel_id)
        with self._lock:
            ring = list(self._rings.get(key) or ())
        if ring:
            oldest_seq = _safe_int(ring[0].get("seq"), 0)
            if after_seq >= oldest_seq - 1:
                filtered = [dict(item) for item in ring if _safe_int(item.get("seq"), 0) > after_seq]
                return filtered[-cap:]
            if after_seq == 0 and len(ring) >= cap:
                return [dict(item) for item in ring[-cap:]]
        disk = read_jsonl(self.events_dir, topic_key, plugin_id, panel_id, after_seq=after_seq, limit=cap)
        if disk:
            return disk
        return [dict(item) for item in ring if _safe_int(item.get("seq"), 0) > after_seq][-cap:]

    def panel_refs(self, topic_key: str) -> list[dict[str, Any]]:
        """Return lightweight per-panel summary entries for ``topic_key`` (cold-booting from JSONL if needed)."""
        try:
            t_seg = mcp_tap.safe_segment(topic_key)
        except ValueError:
            return []
        topic_dir = self.events_dir / t_seg
        if topic_dir.is_dir() and not topic_dir.is_symlink():
            try:
                plugin_dirs = sorted(topic_dir.iterdir())
            except OSError:
                plugin_dirs = []
            for plg_dir in plugin_dirs:
                if not plg_dir.is_dir() or plg_dir.is_symlink():
                    continue
                plg_id = plg_dir.name
                try:
                    panel_files = sorted(plg_dir.iterdir())
                except OSError:
                    continue
                for pfile in panel_files:
                    if not pfile.is_file() or pfile.is_symlink() or pfile.suffix != ".jsonl":
                        continue
                    self._refresh_if_disk_advanced(t_seg, plg_id, pfile.stem)
        with self._lock:
            items = [dict(ref) for (tk, _plg, _pid), ref in self._refs.items() if tk == t_seg]
        items.sort(
            key=lambda item: (
                -_safe_int(item.get("updated_at"), 0),
                str(item.get("plugin_id") or ""),
                str(item.get("panel_id") or ""),
            )
        )
        return items
