"""Bridge panel-events UDS listener, monotonic sequence ring buffer, and JSONL reader for sandboxed panels.

Listens on ``<instance_dir>/panel-events.sock`` (same-UID ``SO_PEERCRED`` + per-turn HMAC token check), maintains a
monotonic ``seq`` and 16-entry ring buffer per ``(topic_key, panel_id)``, ingests ``panel.event`` notifications from
plugin backends, and exposes JSONL reading primitives for downstream web sync consumers.
"""
from __future__ import annotations

import collections
import json
import logging
import os
import socket
import struct
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from covey.core import browser_client, mcp_tap, plugin_store
from covey.core.state import ensure_private_dir

LOG = logging.getLogger(__name__)

RING_SIZE = 16
MAX_UDS_PACKET_BYTES = 128 * 1024
MAX_JSONL_READ_LIMIT = 500
_SEEN_IDS_CAP = 64
_PANEL_EVENT_KINDS = frozenset({"tool_input", "tool_result", "tool_error", "panel_state", "server_event"})
_PANEL_EVENT_PHASES = frozenset({"call", "progress", "result", "error", "event", "state"})


def read_jsonl(
    events_dir: Path,
    topic_key: str,
    panel_id: str,
    *,
    after_seq: int = 0,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """Read persisted ``PanelEvent`` records from ``<events_dir>/<topic_key>/<panel_id>.jsonl``."""
    try:
        path = mcp_tap.event_jsonl_path(events_dir, topic_key, panel_id)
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
        return {sanitizer(str(k)): _apply_sanitizer(v, sanitizer, _depth + 1) for k, v in value.items()}
    if isinstance(value, list):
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
        self._rings: dict[tuple[str, str], collections.deque[dict[str, Any]]] = {}
        self._seqs: dict[tuple[str, str], int] = {}
        self._seen_ids: dict[tuple[str, str], collections.deque[str]] = {}
        self._refs: dict[tuple[str, str], dict[str, Any]] = {}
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
        conn.settimeout(0.2)
        if not _peer_uid_matches(conn):
            self._log("panel events uds rejected peer with different UID")
            return
        chunks: list[bytes] = []
        total = 0
        while total < MAX_UDS_PACKET_BYTES:
            part = conn.recv(8192)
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

    def _ingest_uds_packet(self, packet: dict[str, Any]) -> dict[str, Any] | None:
        topic_key = str(packet.get("topic_key", "")).strip()
        panel_id = str(packet.get("panel_id", "")).strip()
        plugin_id = str(packet.get("plugin_id", "")).strip()
        turn_key = str(packet.get("turn_key", "")).strip()
        if not turn_key:
            turn_key = str(packet.get("job_id", "")).strip()
        if not topic_key or not panel_id or not plugin_id:
            return None
        try:
            mcp_tap.safe_segment(topic_key)
            mcp_tap.safe_segment(panel_id)
        except ValueError:
            return None
        token = str(packet.pop("token", "") or "").strip()
        if self._require_token and not mcp_tap.verify_turn_token(self.paths.instance_dir, topic_key, turn_key, token):
            self._log(f"panel events uds rejected invalid token for {plugin_id}:{panel_id}")
            return None
        persisted = bool(packet.pop("persisted", False))
        kind = str(packet.get("kind") or "server_event")
        if kind not in _PANEL_EVENT_KINDS:
            kind = "server_event"
        phase = str(packet.get("phase") or "event")
        if phase not in _PANEL_EVENT_PHASES:
            phase = "event"
        packet["kind"] = kind
        packet["phase"] = phase
        return self._record_event(packet, persist_jsonl=not persisted)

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
        record = plugin_store.get_installed(self.paths, plugin_id)
        if not record or not record.get("enabled"):
            return None
        version = str(record.get("current_version") or "").strip()
        manifest = plugin_store.installed_manifest(self.paths.plugin_version_dir(plugin_id, version)) if version else None
        if manifest is None or not manifest.permissions.panel_open:
            return None
        topic_key = str(params.get("topic_key", "")).strip()
        if not topic_key:
            topic_key = str(params.get("topic_id", "")).strip()
        panel_id = str(params.get("panel_id", "")).strip()
        if not topic_key or not panel_id:
            return None
        if not any(p.id == panel_id for p in manifest.panels):
            return None
        try:
            mcp_tap.safe_segment(topic_key)
            mcp_tap.safe_segment(panel_id)
        except ValueError:
            return None
        raw_event = str(params.get("event", "")).strip()
        if not raw_event:
            raw_event = str(params.get("tool", "")).strip() or "panel_event"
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
        return self._record_event(event, persist_jsonl=True)

    def _next_seq_locked(self, topic_key: str, panel_id: str, event_id: str = "") -> int:
        key = (topic_key, panel_id)
        current = self._seqs.get(key)
        if current is None:
            # Recover monotonic high-water mark from existing JSONL after restart.
            # If the tap shim already appended this event_id (and possibly later events concurrently),
            # anchor strictly to this event_id's position so concurrent appends never inflate seq.
            disk_rows = read_jsonl(self.events_dir, topic_key, panel_id, after_seq=0, limit=MAX_JSONL_READ_LIMIT)
            if event_id:
                for row in disk_rows:
                    if str(row.get("event_id") or "") == event_id:
                        existing_seq = int(row.get("seq") or 1)
                        self._seqs[key] = existing_seq
                        return existing_seq
            current = max((int(row.get("seq") or 0) for row in disk_rows), default=0)
        next_seq = current + 1
        self._seqs[key] = next_seq
        return next_seq

    def _record_event(self, event: dict[str, Any], persist_jsonl: bool = True) -> dict[str, Any] | None:
        topic_key = str(event.get("topic_key") or "").strip()
        panel_id = str(event.get("panel_id") or "").strip()
        if not topic_key or not panel_id:
            return None
        key = (topic_key, panel_id)
        event_id = str(event.get("event_id") or "").strip()
        with self._lock:
            seen = self._seen_ids.setdefault(key, collections.deque(maxlen=_SEEN_IDS_CAP))
            if event_id and event_id in seen:
                return None
            seq = self._next_seq_locked(topic_key, panel_id, event_id=event_id)
            stored = {**event, "seq": seq}
            if event_id:
                seen.append(event_id)
            ring = self._rings.setdefault(key, collections.deque(maxlen=RING_SIZE))
            ring.append(stored)
            summary_obj = stored.get("summary")
            summary_text = str(summary_obj.get("text") or "") if isinstance(summary_obj, Mapping) else ""
            attention = bool(summary_obj.get("attention")) if isinstance(summary_obj, Mapping) else False
            self._refs[key] = {
                "plugin_id": str(stored.get("plugin_id") or ""),
                "panel_id": panel_id,
                "last_seq": seq,
                "updated_at": int(stored.get("ts") or int(time.time() * 1000)),
                "turn_key": str(stored.get("turn_key") or ""),
                "attention": attention,
                "summary": summary_text,
            }
            listeners = list(self._listeners)
        if persist_jsonl:
            try:
                mcp_tap.append_event_jsonl(self.events_dir, topic_key, panel_id, stored)
            except (OSError, ValueError) as exc:
                self._log(f"panel event jsonl append failed: {exc}")
        for cb in listeners:
            try:
                cb(dict(stored))
            except Exception as exc:  # noqa: BLE001 - isolate downstream listeners
                self._log(f"panel event listener failed: {type(exc).__name__}: {exc}")
        return stored

    def last_seq(self, topic_key: str, panel_id: str) -> int:
        key = (topic_key, panel_id)
        with self._lock:
            if key in self._seqs:
                return self._seqs[key]
        rows = read_jsonl(self.events_dir, topic_key, panel_id, after_seq=0, limit=MAX_JSONL_READ_LIMIT)
        return max((int(row.get("seq") or 0) for row in rows), default=0)

    def recent(
        self,
        topic_key: str,
        panel_id: str,
        *,
        limit: int = RING_SIZE,
        after_seq: int = 0,
    ) -> list[dict[str, Any]]:
        """Return recent events from the 16-entry ring buffer, falling back to JSONL when older history is requested."""
        cap = max(1, min(MAX_JSONL_READ_LIMIT, int(limit)))
        key = (topic_key, panel_id)
        with self._lock:
            ring = list(self._rings.get(key) or ())
        if ring:
            oldest_seq = int(ring[0].get("seq") or 0)
            if after_seq >= oldest_seq - 1 and cap <= len(ring):
                filtered = [dict(item) for item in ring if int(item.get("seq") or 0) > after_seq]
                return filtered[-cap:]
            if after_seq == 0 and cap <= RING_SIZE and len(ring) >= cap:
                return [dict(item) for item in ring[-cap:]]
            if after_seq >= oldest_seq:
                filtered = [dict(item) for item in ring if int(item.get("seq") or 0) > after_seq]
                return filtered[-cap:]
        disk = read_jsonl(self.events_dir, topic_key, panel_id, after_seq=after_seq, limit=cap)
        if disk:
            return disk
        return [dict(item) for item in ring if int(item.get("seq") or 0) > after_seq][-cap:]

    def panel_refs(self, topic_key: str) -> list[dict[str, Any]]:
        """Return lightweight per-panel summary entries for ``topic_key``."""
        with self._lock:
            items = [dict(ref) for (tk, _pid), ref in self._refs.items() if tk == topic_key]
        items.sort(key=lambda item: (-int(item.get("updated_at") or 0), str(item.get("panel_id") or "")))
        return items
