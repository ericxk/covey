"""Web workbench Plugin Center controller: compact ``plugin:index`` / ``plugin:item:<id>`` snapshots and ``plugin_op`` actions.

Bridges the web Settings Plugin Center (data contract v80) to ``PluginManager`` (``app/plugins/manager.py``), static
markets, multi-step authentication, redacted logs, write-only secrets, async heavy lifecycle tasks and read-only
plugin inbox / sync-state extension points without modifying Bridge main startup.
"""
from __future__ import annotations

import json
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from covey.app.card_lanes import after_ack
from covey.app.launch import home_switch
from covey.app.plugins.auth_flow import AuthFlowError
from covey.app.plugins.manager import PluginManager, UPGRADE_OBSERVE_SECONDS
from covey.core import (
    extensions,
    paths as cpaths,
    plugin_catalog,
    plugin_logs,
    plugin_manifest,
    plugin_market,
    plugin_ops,
    plugin_rpc,
    plugin_schema,
    plugin_secrets,
    plugin_store,
    web_sync,
)
from covey.core.file_lock import file_lock
from covey.core.state import epoch_seconds, read_object, update_json
from covey.service import plugins as service_plugins

INDEX_KEY = "plugin:index"
ITEM_PREFIX = "plugin:item:"
INDEX_MAX_BYTES = 32 * 1024
ITEM_MAX_BYTES = 64 * 1024
CATALOG_MAX_BYTES = 512 * 1024
LOGS_MAX_BYTES = 256 * 1024
INBOX_MAX_BYTES = 64 * 1024
PREVIEW_MAX_BYTES = 128 * 1024
SECRET_MAX_BYTES = 16 * 1024
CONFIG_MAX_BYTES = 64 * 1024
FIELDS_MAX = 16
FIELD_VAL_MAX = 1024
ACTIVE_OP_KEEP_SECONDS = 300.0
MAX_ACTIVE_OPS = 4

READ_ACTIONS = ("catalog_fetch", "logs_fetch", "inbox_fetch", "auth_poll", "preview_status")
WRITE_ACTIONS = (
    "preview",
    "preview_cancel",
    "install",
    "upgrade",
    "rollback",
    "uninstall",
    "toggle",
    "restart",
    "config_save",
    "secret_set",
    "secret_clear",
    "auth_start",
    "auth_submit",
    "auth_logout",
    "check_updates",
    "market_sync",
    "auto_upgrade_set",
)
ALL_ACTIONS = READ_ACTIONS + WRITE_ACTIONS
HEAVY_ACTIONS = ("install", "upgrade", "rollback", "uninstall")
NO_PUSH_ACTIONS = frozenset({"catalog_fetch", "logs_fetch", "inbox_fetch", "preview", "preview_status", "preview_cancel"})

_SECRET_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_TRACK_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_MARKET_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,96}$")
_PREVIEW_ID_RE = re.compile(r"^preview-[0-9a-f]{24}$")
_DIGEST_RE = re.compile(r"^[A-Za-z0-9_.:-]{8,128}$")
_VERSION_RE = re.compile(r"^[A-Za-z0-9._+-]{1,64}$")
_PIN_RE = re.compile(r"^\d{4,12}$")

_VALID_SOURCES = frozenset({"builtin", "official", "private", "local"})
_VALID_CAPABILITIES = frozenset({"channel", "connector", "declarative", "core_hook", "acp_agent", "quota_source"})
_VALID_CATEGORIES = frozenset({"channel", "connector", "tool", "agent"})
_VALID_UPGRADE_STATES = frozenset({"available", "needs_permission", "waiting_idle", "skipped", "failed"})
_VALID_OP_STEP_KEYS = frozenset({"download", "verify", "unpack", "check", "install", "start", "stop", "remove"})
_STEP_RUNNING = plugin_ops.VALID_STEP_STATES[1]
_STEP_DONE = plugin_ops.VALID_STEP_STATES[2]
_STEP_FAILED = plugin_ops.VALID_STEP_STATES[3]
_STEP_SKIPPED = plugin_ops.VALID_STEP_STATES[4]

HOOK_LABELS: dict[str, str] = {
    "proxy_sender": "飞书代答发送与登录",
    "service_hosting": "本机服务托管启动",
    "deploy_check": "发版前环境预检",
    "claude_turn": "Claude Code 请求中继与网关接入",
    "claude_models": "Claude Code 扩展模型目录",
    "quota_sources": "账号与额度数据源",
    "agy_models": "Antigravity 扩展模型目录",
    "agy_turn": "Antigravity 请求拦截与网关接入",
}


def _json_bytes(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _clip_chars(text: Any, limit: int) -> str:
    raw = str(text or "").strip()
    if len(raw) <= limit:
        return raw
    return raw[: max(1, limit - 1)] + "…"


def _to_unix_sec(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return int(value) if value > 0 else 0
    if isinstance(value, str) and value.strip():
        parsed = epoch_seconds(value.strip())
        return int(parsed) if parsed is not None and parsed > 0 else 0
    return 0


def _map_source(raw: Any) -> str:
    text = str(raw or "local").strip().lower()
    if text == "custom":
        return "private"
    return text if text in _VALID_SOURCES else "local"


def _map_runtime_kind(raw: Any) -> str:
    text = str(raw or "").strip().lower()
    if text == "core_hook":
        return "builtin"
    if text == "declarative":
        return "declarative"
    return "process"


def _safe_https_url(raw: Any) -> str:
    url = str(raw or "").strip()
    if not url or any(ch.isspace() for ch in url):
        return ""
    parts = urlsplit(url)
    return url if parts.scheme == "https" and parts.netloc else ""


def _stat_sig(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def _dir_sig(folder: Path, suffix: str) -> tuple[tuple[str, int, int], ...]:
    try:
        entries = sorted(folder.iterdir(), key=lambda p: p.name)
    except OSError:
        return ()
    out: list[tuple[str, int, int]] = []
    for child in entries:
        if suffix and not child.name.endswith(suffix):
            continue
        sig = _stat_sig(child)
        if sig is not None:
            out.append((child.name, sig[0], sig[1]))
    return tuple(out)


def _format_joined_list(values: list[str], limit: int = 8) -> str:
    shown = "、".join(values[:limit])
    return f"{shown} 等 {len(values)} 项" if len(values) > limit else shown


def _format_core_hook_provides(hook_details: dict[str, Any]) -> list[dict[str, str]]:
    """Build user-facing capability items for built-in extensions, decoupled from security permissions."""
    from covey.app import harnesses as app_harnesses

    out: list[dict[str, str]] = []

    harness_labels: list[str] = []
    for raw in hook_details.get("harnesses") or ():
        if isinstance(raw, dict):
            key = str(raw.get("key") or "").strip()
            title = str(raw.get("title") or "").strip()
        else:
            key = str(raw or "").strip()
            title = ""
        if not key:
            continue
        if not title:
            title = app_harnesses.title_of(key)
        harness_labels.append(title or key)
    if harness_labels:
        out.append({"key": "harnesses", "title": "Agent 后端", "detail": _format_joined_list(harness_labels)})

    gateway_labels: list[str] = []
    for raw in hook_details.get("gateways") or ():
        if isinstance(raw, dict):
            display = str(raw["display"]).strip() if "display" in raw and raw["display"] else ""
            label = display if display else str(raw["key"]).strip() if "key" in raw and raw["key"] else ""
        else:
            label = str(raw or "").strip()
        if label:
            gateway_labels.append(label)
    if gateway_labels:
        out.append({"key": "gateways", "title": "模型网关", "detail": _format_joined_list(gateway_labels)})

    provider_groups: dict[str, list[str]] = {}
    for raw in hook_details.get("providers") or ():
        if isinstance(raw, dict):
            if not str(raw.get("prefix") or "").strip():
                continue
            raw_name = str(raw["name"]).strip() if "name" in raw and raw["name"] else ""
            label = raw_name if raw_name else str(raw["key"]).strip() if "key" in raw and raw["key"] else ""
            harness_id = str(raw.get("harness") or "").strip()
        else:
            label = str(raw or "").strip()
            harness_id = ""
        if not label:
            continue
        bucket = provider_groups.setdefault(label, [])
        if harness_id and harness_id not in bucket:
            bucket.append(harness_id)
    if provider_groups:
        provider_labels = [
            f"{label}（{'、'.join(hs)}）" if hs else label
            for label, hs in provider_groups.items()
        ]
        out.append({"key": "providers", "title": "模型提供方", "detail": _format_joined_list(provider_labels)})

    hook_labels = [HOOK_LABELS.get(str(h), str(h)) for h in (hook_details.get("hooks") or ()) if str(h).strip()]
    if hook_labels:
        out.append({"key": "hooks", "title": "接入的系统能力", "detail": _format_joined_list(hook_labels)})

    return out


def _format_permissions(perms: dict[str, Any] | None) -> list[dict[str, str]]:
    if not isinstance(perms, dict):
        return []
    out: list[dict[str, str]] = []
    hosts = [str(h) for h in (perms.get("network_hosts") or ()) if isinstance(h, str) and h]
    if hosts:
        shown = ", ".join(hosts[:8]) + (f" 等 {len(hosts)} 个域名" if len(hosts) > 8 else "")
        out.append({"key": "network_hosts", "title": "访问网络域名", "detail": shown})
    if perms.get("local_data"):
        out.append({"key": "local_data", "title": "读写本地数据目录", "detail": "仅限该插件专属数据目录"})
    conns = [str(c) for c in (perms.get("connections") or ()) if isinstance(c, str) and c]
    if conns:
        out.append({"key": "connections", "title": "账号连接", "detail": "、".join(conns[:6])})
    write_conf = str(perms.get("write_confirmation") or "")
    if write_conf == "confirm_always":
        out.append({"key": "write_confirmation", "title": "外部写操作确认", "detail": "所有外部写操作均需人工确认"})
    elif write_conf == "confirm_external":
        out.append({"key": "write_confirmation", "title": "外部写操作确认", "detail": "发往外部服务前需人工确认"})
    for idx, line in enumerate(perms.get("summary") or ()):
        text = _clip_chars(line, 120)
        if text:
            out.append({"key": f"summary_{idx}", "title": "能力说明", "detail": text})
    return out[:16]


def _format_added_permissions(diff: dict[str, Any] | None) -> list[dict[str, str]]:
    if not isinstance(diff, dict) or not diff.get("expanded"):
        return []
    out: list[dict[str, str]] = []
    hosts = [str(h) for h in (diff.get("added_hosts") or ()) if isinstance(h, str) and h]
    if hosts:
        out.append({"key": "added_hosts", "title": "新增外联域名", "detail": ", ".join(hosts[:8])})
    conns = [str(c) for c in (diff.get("added_connections") or ()) if isinstance(c, str) and c]
    if conns:
        out.append({"key": "added_connections", "title": "新增账号连接", "detail": "、".join(conns[:6])})
    if diff.get("local_data_added"):
        out.append({"key": "local_data_added", "title": "新增本地数据目录权限", "detail": "允许写入插件专属数据目录"})
    if diff.get("risk_increased"):
        out.append({"key": "risk_increased", "title": "风险等级提升", "detail": "新版声明的风险等级高于当前已装版本"})
    if diff.get("write_confirmation_relaxed"):
        out.append({"key": "write_confirmation_relaxed", "title": "外部写确认放宽", "detail": "新版放宽了外部写操作的确认要求"})
    for idx, line in enumerate(diff.get("added_summary") or ()):
        text = _clip_chars(line, 120)
        if text:
            out.append({"key": f"added_{idx}", "title": "新增权限", "detail": text})
    return out[:12]


def _normalize_schema_field(raw: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    ftype = str(raw.get("type") or "string")
    out["type"] = ftype if ftype in ("string", "number", "integer", "boolean", "array", "object") else "string"
    if isinstance(raw.get("title"), str) and raw["title"]:
        out["title"] = _clip_chars(raw["title"], 60)
    if isinstance(raw.get("description"), str) and raw["description"]:
        out["description"] = _clip_chars(raw["description"], 200)
    if "default" in raw:
        out["default"] = raw["default"]
    fmt = raw.get("format")
    if fmt == "textarea":
        out["multiline"] = True
    elif fmt == "model_picker":
        out["format"] = "model"
    elif isinstance(fmt, str) and fmt:
        out["format"] = fmt
    if raw.get("multiline") is True:
        out["multiline"] = True
    min_len = raw.get("minLength", raw.get("min_length"))
    if isinstance(min_len, int) and not isinstance(min_len, bool):
        out["min_length"] = min_len
    max_len = raw.get("maxLength", raw.get("max_length"))
    if isinstance(max_len, int) and not isinstance(max_len, bool):
        out["max_length"] = max_len
    if isinstance(raw.get("pattern"), str) and raw["pattern"]:
        out["pattern"] = raw["pattern"]
    if isinstance(raw.get("enum"), list):
        out["enum"] = [str(v) for v in raw["enum"]]
    enum_labels = raw["enum_labels"] if "enum_labels" in raw else raw.get("x-enum-labels")
    if isinstance(enum_labels, dict):
        out["enum_labels"] = {str(k): str(v) for k, v in enum_labels.items()}
    if isinstance(raw.get("oneOf"), list):
        choices = []
        for entry in raw["oneOf"]:
            if isinstance(entry, dict) and "const" in entry:
                choices.append({"const": str(entry["const"]), "title": str(entry["title"] if entry.get("title") else entry["const"])})
        if choices:
            out["oneOf"] = choices
    elif out["type"] == "string" and isinstance(out.get("enum"), list) and isinstance(out.get("enum_labels"), dict):
        out["oneOf"] = [{"const": val, "title": out["enum_labels"].get(val, val)} for val in out["enum"]]
    if isinstance(raw.get("minimum"), (int, float)) and not isinstance(raw.get("minimum"), bool):
        out["minimum"] = raw["minimum"]
    if isinstance(raw.get("maximum"), (int, float)) and not isinstance(raw.get("maximum"), bool):
        out["maximum"] = raw["maximum"]
    if isinstance(raw.get("items"), dict):
        item_spec: dict[str, Any] = {}
        if isinstance(raw["items"].get("type"), str):
            item_spec["type"] = raw["items"]["type"]
        if isinstance(raw["items"].get("enum"), list):
            item_spec["enum"] = [str(v) for v in raw["items"]["enum"]]
        item_labels = raw["items"]["enum_labels"] if "enum_labels" in raw["items"] else raw["items"].get("x-enum-labels")
        if isinstance(item_labels, dict):
            item_spec["enum_labels"] = {str(k): str(v) for k, v in item_labels.items()}
        if item_spec:
            out["items"] = item_spec
    clears = raw["clears_secrets"] if "clears_secrets" in raw else raw.get("x-clears-secrets")
    if isinstance(clears, list) and clears:
        out["clears_secrets"] = [str(k) for k in clears if isinstance(k, str) and k]
    if raw.get("readOnly") is True or raw.get("readonly") is True:
        out["readonly"] = True
    placeholder = raw["placeholder"] if "placeholder" in raw else raw.get("x-placeholder")
    if isinstance(placeholder, str) and placeholder:
        out["placeholder"] = _clip_chars(placeholder, 80)
    if out["type"] == "object" and isinstance(raw.get("properties"), dict):
        out["properties"] = {
            str(k): _normalize_schema_field(v)
            for k, v in raw["properties"].items()
            if isinstance(v, dict)
        }
        if isinstance(raw.get("required"), list):
            out["required"] = [str(k) for k in raw["required"] if isinstance(k, str)]
    return out


def _normalize_config_schema(raw: dict[str, Any] | None) -> tuple[dict[str, Any] | None, dict[str, str]]:
    """Normalize a manifest JSON Schema to frontend ``PluginConfigSchema`` and extract secret -> bound_url_field map."""
    if not isinstance(raw, dict):
        return None, {}
    props_raw = raw.get("properties")
    if not isinstance(props_raw, dict):
        return None, {}
    props: dict[str, dict[str, Any]] = {}
    bound_fields: dict[str, str] = {}
    order_raw = raw["order"] if "order" in raw else raw.get("x-order")
    order_list = [str(k) for k in order_raw if isinstance(k, str)] if isinstance(order_raw, list) else []
    ordered_keys = list(dict.fromkeys([*(k for k in order_list if k in props_raw), *props_raw.keys()]))
    for key in ordered_keys:
        spec = props_raw.get(key)
        if not isinstance(spec, dict):
            continue
        field_key = str(key)
        norm = _normalize_schema_field(spec)
        props[field_key] = norm
        for sec_key in norm.get("clears_secrets") or ():
            bound_fields.setdefault(sec_key, field_key)
        if norm.get("type") == "object" and isinstance(norm.get("properties"), dict):
            for sub_key, sub_spec in norm["properties"].items():
                for sec_key in sub_spec.get("clears_secrets") or ():
                    bound_fields.setdefault(sec_key, f"{field_key}.{sub_key}")
    schema: dict[str, Any] = {"type": "object", "properties": props}
    if isinstance(raw.get("required"), list) and raw["required"]:
        schema["required"] = [str(k) for k in raw["required"] if isinstance(k, str)]
    if order_list:
        schema["order"] = order_list
    return schema, bound_fields


def _data_dir_hint(data_dir: Path, config_file: Path) -> tuple[bool, str]:
    """Bounded size estimate (depth <= 2, max 100 entries) for the plugin danger zone."""
    has_data = config_file.is_file()
    total_bytes = 0
    if has_data:
        sig = _stat_sig(config_file)
        if sig is not None:
            total_bytes += sig[1]
    if not data_dir.is_dir():
        return has_data, _human_size(total_bytes) if has_data else ""
    scanned = 0
    truncated = False
    try:
        top = sorted(data_dir.iterdir(), key=lambda p: p.name)
    except OSError:
        return has_data, _human_size(total_bytes) if has_data else ""
    if top:
        has_data = True
    for child in top:
        if scanned >= 100:
            truncated = True
            break
        scanned += 1
        if child.is_symlink():
            continue
        if child.is_file():
            sig = _stat_sig(child)
            if sig is not None:
                total_bytes += sig[1]
        elif child.is_dir():
            try:
                sub_items = sorted(child.iterdir(), key=lambda p: p.name)
            except OSError:
                continue
            for sub in sub_items:
                if scanned >= 100:
                    truncated = True
                    break
                scanned += 1
                if sub.is_symlink():
                    continue
                sig = _stat_sig(sub)
                if sig is not None and sub.is_file():
                    total_bytes += sig[1]
    if not has_data:
        return False, ""
    label = _human_size(total_bytes)
    return True, f"至少 {label}" if truncated else f"约 {label}"


def _human_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{max(0, num_bytes)} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.1f} MB"


def _enforce_index_budget(data: dict[str, Any]) -> dict[str, Any]:
    """Guarantee ``plugin:index`` stays within ``INDEX_MAX_BYTES`` (32 KiB) with explicit truncation markers."""
    if _json_bytes(data) <= INDEX_MAX_BYTES:
        return data
    for item in data.get("items") or ():
        if "summary" in item:
            item["summary"] = _clip_chars(item["summary"], 32)
        if "status_note" in item:
            item["status_note"] = _clip_chars(item["status_note"], 40)
    for mkt in data.get("markets") or ():
        if "error" in mkt:
            mkt["error"] = _clip_chars(mkt["error"], 60)
    if _json_bytes(data) <= INDEX_MAX_BYTES:
        return data
    ops = data.get("active_ops") or []
    if ops:
        data["active_ops"] = [op for op in ops if op.get("state") in ("running", "needs_consent")][:MAX_ACTIVE_OPS]
    if _json_bytes(data) <= INDEX_MAX_BYTES:
        return data
    for item in data.get("items") or ():
        item.pop("status_note", None)
        item["summary"] = _clip_chars(item.get("summary", ""), 16)
    items = data.get("items") or []
    while items and _json_bytes(data) > INDEX_MAX_BYTES:
        items.pop()
    return data


def _enforce_detail_budget(data: dict[str, Any]) -> dict[str, Any]:
    """Guarantee ``plugin:item:<id>`` stays within ``ITEM_MAX_BYTES`` (64 KiB) with explicit truncation markers."""
    if _json_bytes(data) <= ITEM_MAX_BYTES:
        return data
    if "error" in data:
        data["error"] = _clip_chars(data["error"], 200)
    if "status_note" in data:
        data["status_note"] = _clip_chars(data["status_note"], 100)
    meta = data.get("meta")
    if isinstance(meta, dict):
        if "risk_summary" in meta:
            meta["risk_summary"] = _clip_chars(meta["risk_summary"], 160)
        perms = meta.get("permissions")
        if isinstance(perms, list) and len(perms) > 8:
            meta["permissions"] = perms[:8]
        provides = meta.get("provides")
        if isinstance(provides, list) and len(provides) > 8:
            meta["provides"] = provides[:8]
    if _json_bytes(data) <= ITEM_MAX_BYTES:
        return data
    schema = data.get("config_schema")
    if isinstance(schema, dict) and isinstance(schema.get("properties"), dict):
        for spec in schema["properties"].values():
            if isinstance(spec, dict) and "description" in spec:
                spec["description"] = _clip_chars(spec["description"], 60)
    if _json_bytes(data) <= ITEM_MAX_BYTES:
        return data
    cfg = data.get("config_values")
    if isinstance(cfg, dict) and _json_bytes(cfg) > 16 * 1024:
        clipped: dict[str, Any] = {}
        for k, v in cfg.items():
            if isinstance(v, str) and len(v) > 256:
                clipped[k] = v[:255] + "…"
            else:
                clipped[k] = v
        data["config_values"] = clipped
    return data


def _project_auth_challenge(view: dict[str, Any]) -> dict[str, Any]:
    """Convert ``AuthSession.public_view()`` into frontend ``PluginAuthChallenge``."""
    raw_state = str(view.get("state") or "starting")
    expires_at = _to_unix_sec(view.get("expires_at"))
    if not expires_at and isinstance(view.get("expires_in_seconds"), (int, float)) and view["expires_in_seconds"] > 0:
        expires_at = int(time.time() + float(view["expires_in_seconds"]))
    error_text = str(view.get("error") or "").strip()
    error_code = ""
    if "verify_code_blocked" in error_text:
        error_code = "verify_code_blocked"
    elif "errcode" in error_text and "-14" in error_text:
        error_code = "-14"

    kind = "qr"
    status = "preparing"
    done = False
    mode = ""
    if raw_state == "starting":
        kind, status = "qr", "preparing"
    elif raw_state == "qr":
        kind, status = "qr", "pending"
    elif raw_state == "scanned":
        kind, status = "qr", "scanned"
    elif raw_state == "pin":
        kind, status, mode = "fields", "need_verifycode", "pin"
    elif raw_state == "fields":
        kind, status, mode = "fields", "pending", "form"
    elif raw_state == "external_verify":
        kind, status = "external_verify", "pending"
    elif raw_state == "verifying":
        kind, status = "fields", "preparing"
    elif raw_state == "succeeded":
        kind, status, done = "qr", "confirmed", True
    elif raw_state == "expired":
        kind, status = "qr", "expired"
    elif raw_state in ("failed", "cancelled"):
        kind = "qr"
        status = "blocked" if error_code == "verify_code_blocked" else "failed"

    out: dict[str, Any] = {
        "session_id": str(view.get("session_id") or ""),
        "kind": kind,
        "status": status,
        "interval_ms": int(view.get("poll_interval_ms") or 2000),
        "renew_count": int(view.get("qr_refresh_count") or 0),
        "max_renews": int(view.get("max_qr_refreshes") or 3),
    }
    if done:
        out["done"] = True
    if expires_at:
        out["expires_at"] = expires_at
    title = str(view.get("title") or "").strip()
    if title:
        out["title"] = title
    prompt = str(view.get("prompt") or "").strip()
    if prompt:
        out["message"] = prompt
    if mode:
        out["mode"] = mode
    qr_matrix = view.get("qr_matrix")
    if isinstance(qr_matrix, dict) and isinstance(qr_matrix.get("rows"), list):
        out["qr"] = {
            "size": int(qr_matrix.get("size") or len(qr_matrix["rows"])),
            "rows": [str(r) for r in qr_matrix["rows"]],
        }
    if raw_state == "pin":
        out["fields"] = [{
            "name": "pin",
            "label": "数字验证码",
            "kind": "pin",
            "placeholder": f"输入 {int(view.get('min_length') or 6)} 位数字验证码",
            "required": True,
        }]
        if isinstance(view.get("attempts_left"), int):
            out["remaining_attempts"] = int(view["attempts_left"])
    elif isinstance(view.get("fields"), list) and view["fields"]:
        fields_out = []
        for entry in view["fields"][:FIELDS_MAX]:
            if not isinstance(entry, dict) or not entry.get("name"):
                continue
            fkind = str(entry.get("kind") or "text")
            fields_out.append({
                "name": str(entry["name"]),
                "label": str(entry.get("label") or entry["name"]),
                "kind": fkind if fkind in ("text", "password", "pin") else "text",
                **({"placeholder": str(entry["placeholder"])} if entry.get("placeholder") else {}),
                **({"required": bool(entry["required"])} if "required" in entry else {}),
            })
        if fields_out:
            out["fields"] = fields_out
    if raw_state == "external_verify":
        action_url = _safe_https_url(view.get("action_url"))
        if action_url:
            out["verify_url"] = action_url
        instructions = str(view.get("instructions") or "").strip()
        if instructions:
            out["external_hint"] = instructions
    if error_text:
        out["error"] = error_text
    if error_code:
        out["error_code"] = error_code
    display_name = str(view.get("display_name") or "").strip()
    account = display_name if display_name else str(view.get("account_id") or "").strip()
    if account:
        out["account"] = account
    return out


def _validate_plugin_id(payload: dict[str, Any], action: str, required: bool = True) -> str:
    raw = payload.get("plugin_id")
    if raw is None or raw == "":
        if required:
            raise ValueError(f"plugin_op({action}) 缺少合法的 plugin_id")
        return ""
    if not isinstance(raw, str) or not web_sync.PLUGIN_ID_RE.fullmatch(raw.strip()):
        raise ValueError(f"plugin_op({action}) 的 plugin_id 不合法")
    return raw.strip()


def _check_keys(payload: dict[str, Any], allowed: tuple[str, ...], action: str) -> None:
    extra = sorted(set(payload) - set(allowed))
    if extra:
        raise ValueError(f"plugin_op({action}) 不认识 {extra[0]}")


def _opt_str(payload: dict[str, Any], key: str, pattern: re.Pattern[str] | None, label: str, max_len: int = 120) -> str:
    raw = payload.get(key)
    if raw is None or raw == "":
        return ""
    if not isinstance(raw, str):
        raise ValueError(f"{label} 不合法")
    val = raw.strip()
    if len(val) > max_len or (pattern is not None and not pattern.fullmatch(val)):
        raise ValueError(f"{label} 不合法")
    return val


def _validate_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize ``plugin_op`` payload at the Bridge boundary (mirrors ``workbench.plugins.ts``)."""
    action = str(payload.get("action") or "").strip()
    if action not in ALL_ACTIONS:
        raise ValueError("plugin_op 的 action 不合法")

    if action == "catalog_fetch":
        _check_keys(payload, ("action", "source", "cat", "q", "market_id"), action)
        return {
            "action": action,
            "source": _opt_str(payload, "source", None, "source", 32),
            "cat": _opt_str(payload, "cat", None, "cat", 32),
            "q": _opt_str(payload, "q", None, "q", 120),
            "market_id": _opt_str(payload, "market_id", _MARKET_ID_RE, "market_id", 32),
        }

    if action == "logs_fetch":
        _check_keys(payload, ("action", "plugin_id", "since_seq", "limit", "src", "q"), action)
        pid = _validate_plugin_id(payload, action, required=True)
        since_seq = payload.get("since_seq", 0)
        if isinstance(since_seq, bool) or not isinstance(since_seq, int) or since_seq < 0:
            raise ValueError("since_seq 要是非负整数")
        limit = payload.get("limit", 200)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise ValueError("limit 要在 1 到 500 之间")
        src = str(payload.get("src") or "all").strip()
        if src not in ("all", "program", "hub"):
            raise ValueError("src 只能是 all、program 或 hub")
        return {
            "action": action,
            "plugin_id": pid,
            "since_seq": since_seq,
            "limit": limit,
            "src": src,
            "q": _opt_str(payload, "q", None, "q", 120),
        }

    if action == "inbox_fetch":
        _check_keys(payload, ("action", "plugin_id", "limit"), action)
        pid = _validate_plugin_id(payload, action, required=False)
        limit = payload.get("limit", 20)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
            raise ValueError("limit 要在 1 到 50 之间")
        return {"action": action, "plugin_id": pid, "limit": limit}

    if action == "preview":
        _check_keys(payload, ("action", "plugin_id", "market_id", "version"), action)
        return {
            "action": action,
            "plugin_id": _validate_plugin_id(payload, action, required=True),
            "market_id": _opt_str(payload, "market_id", _MARKET_ID_RE, "market_id", 32),
            "version": _opt_str(payload, "version", _VERSION_RE, "version", 64),
        }

    if action in ("preview_cancel", "preview_status"):
        _check_keys(payload, ("action", "preview_id", "plugin_id"), action)
        prev_id = _opt_str(payload, "preview_id", _SESSION_ID_RE, "preview_id", 96)
        if not prev_id:
            raise ValueError(f"plugin_op({action}) 要合法的 preview_id")
        return {
            "action": action,
            "preview_id": prev_id,
            "plugin_id": _validate_plugin_id(payload, action, required=False),
        }

    if action in ("install", "upgrade"):
        _check_keys(payload, ("action", "plugin_id", "preview_id", "permissions_digest", "accept_unofficial_risk"), action)
        pid = _validate_plugin_id(payload, action, required=True)
        prev_id = _opt_str(payload, "preview_id", _SESSION_ID_RE, "preview_id", 96)
        if not prev_id:
            raise ValueError(f"plugin_op({action}) 要合法的 preview_id")
        digest = _opt_str(payload, "permissions_digest", _DIGEST_RE, "permissions_digest", 128)
        if not digest:
            raise ValueError(f"plugin_op({action}) 要合法的 permissions_digest")
        accept_risk = payload.get("accept_unofficial_risk")
        if accept_risk is not None and not isinstance(accept_risk, bool):
            raise ValueError("accept_unofficial_risk 要是布尔")
        return {
            "action": action,
            "plugin_id": pid,
            "preview_id": prev_id,
            "permissions_digest": digest,
            "accept_unofficial_risk": bool(accept_risk),
        }

    if action == "rollback":
        _check_keys(payload, ("action", "plugin_id", "version"), action)
        return {
            "action": action,
            "plugin_id": _validate_plugin_id(payload, action, required=True),
            "version": _opt_str(payload, "version", _VERSION_RE, "version", 64),
        }

    if action == "uninstall":
        _check_keys(payload, ("action", "plugin_id", "keep_data"), action)
        keep_data = payload.get("keep_data", True)
        if not isinstance(keep_data, bool):
            raise ValueError("keep_data 要是布尔")
        return {"action": action, "plugin_id": _validate_plugin_id(payload, action, required=True), "keep_data": keep_data}

    if action == "toggle":
        _check_keys(payload, ("action", "plugin_id", "enabled"), action)
        enabled = payload.get("enabled")
        if not isinstance(enabled, bool):
            raise ValueError("toggle 的 enabled 要是布尔")
        return {"action": action, "plugin_id": _validate_plugin_id(payload, action, required=True), "enabled": enabled}

    if action == "auto_upgrade_set":
        _check_keys(payload, ("action", "plugin_id", "auto_upgrade"), action)
        auto_up = payload.get("auto_upgrade")
        if not isinstance(auto_up, bool):
            raise ValueError("auto_upgrade 要是布尔")
        return {"action": action, "plugin_id": _validate_plugin_id(payload, action, required=True), "auto_upgrade": auto_up}

    if action == "restart":
        _check_keys(payload, ("action", "plugin_id"), action)
        return {"action": action, "plugin_id": _validate_plugin_id(payload, action, required=True)}

    if action == "check_updates":
        _check_keys(payload, ("action", "plugin_id"), action)
        return {"action": action, "plugin_id": _validate_plugin_id(payload, action, required=False)}

    if action == "market_sync":
        _check_keys(payload, ("action", "market_id"), action)
        return {"action": action, "market_id": _opt_str(payload, "market_id", _MARKET_ID_RE, "market_id", 32)}

    if action == "config_save":
        _check_keys(payload, ("action", "plugin_id", "config", "check"), action)
        pid = _validate_plugin_id(payload, action, required=True)
        cfg = payload.get("config")
        if not isinstance(cfg, dict):
            raise ValueError("config_save 的 config 要是对象")
        if _json_bytes(cfg) > CONFIG_MAX_BYTES:
            raise ValueError("配置内容超过 64 KB 上限")
        check_val = payload.get("check", True)
        if not isinstance(check_val, bool):
            raise ValueError("check 要是布尔")
        return {"action": action, "plugin_id": pid, "config": dict(cfg), "check": check_val}

    if action == "secret_set":
        _check_keys(payload, ("action", "plugin_id", "name", "value"), action)
        pid = _validate_plugin_id(payload, action, required=True)
        name = _opt_str(payload, "name", _SECRET_NAME_RE, "secret_set 的 name", 64)
        if not name:
            raise ValueError("secret_set 的 name 不合法")
        val = payload.get("value")
        if not isinstance(val, str) or not val.strip():
            raise ValueError("密钥不能为空")
        if len(val.encode("utf-8")) > SECRET_MAX_BYTES:
            raise ValueError("密钥超过 16 KB 上限")
        return {"action": action, "plugin_id": pid, "name": name, "value": val}

    if action == "secret_clear":
        _check_keys(payload, ("action", "plugin_id", "name"), action)
        pid = _validate_plugin_id(payload, action, required=True)
        name = _opt_str(payload, "name", _SECRET_NAME_RE, "secret_clear 的 name", 64)
        if not name:
            raise ValueError("secret_clear 的 name 不合法")
        return {"action": action, "plugin_id": pid, "name": name}

    if action in ("auth_start", "auth_logout"):
        _check_keys(payload, ("action", "plugin_id", "track_id"), action)
        return {
            "action": action,
            "plugin_id": _validate_plugin_id(payload, action, required=True),
            "track_id": _opt_str(payload, "track_id", _TRACK_ID_RE, "track_id", 32),
        }

    if action == "auth_poll":
        _check_keys(payload, ("action", "plugin_id", "session_id", "track_id"), action)
        sid = _opt_str(payload, "session_id", _SESSION_ID_RE, "session_id", 96)
        if not sid:
            raise ValueError("auth_poll 要合法的 session_id")
        return {
            "action": action,
            "plugin_id": _validate_plugin_id(payload, action, required=True),
            "session_id": sid,
            "track_id": _opt_str(payload, "track_id", _TRACK_ID_RE, "track_id", 32),
        }

    # action == "auth_submit"
    _check_keys(payload, ("action", "plugin_id", "session_id", "track_id", "pin", "fields"), action)
    pid = _validate_plugin_id(payload, action, required=True)
    sid = _opt_str(payload, "session_id", _SESSION_ID_RE, "session_id", 96)
    if not sid:
        raise ValueError("auth_submit 要合法的 session_id")
    pin = ""
    if payload.get("pin") is not None:
        raw_pin = str(payload.get("pin") or "").strip()
        if not _PIN_RE.fullmatch(raw_pin):
            raise ValueError("PIN 码要是 4 到 12 位纯数字")
        pin = raw_pin
    fields: dict[str, str] = {}
    if payload.get("fields") is not None:
        raw_fields = payload.get("fields")
        if not isinstance(raw_fields, dict):
            raise ValueError("fields 要是键值对象")
        if len(raw_fields) > FIELDS_MAX:
            raise ValueError(f"fields 最多 {FIELDS_MAX} 项")
        for k, v in raw_fields.items():
            if not isinstance(k, str) or not _SECRET_NAME_RE.fullmatch(k) or not isinstance(v, str) or len(v) > FIELD_VAL_MAX:
                raise ValueError(f"fields.{k} 不合法")
            fields[k] = v
    if not pin and not fields:
        raise ValueError("auth_submit 要提供 pin 或 fields")
    return {
        "action": action,
        "plugin_id": pid,
        "session_id": sid,
        "track_id": _opt_str(payload, "track_id", _TRACK_ID_RE, "track_id", 32),
        "pin": pin,
        "fields": fields,
    }


def _schedule_core_hook_restart(state_dir: Path, log) -> None:
    """Trigger a Manager-owned generation restart after ``/sync/ack`` when managed and safe."""
    from covey.service import manager

    if home_switch.manifest_of(state_dir) is None:
        return
    root = cpaths.service_root()
    state = Path(state_dir).expanduser().resolve()
    refusals = manager.restart_refusals(state)
    if refusals:
        log(f"plugin core_hook restart deferred: {'; '.join(refusals[:3])}")
        return
    try:
        with manager.deploy_lock(root, take=True, what="plugin-core-hook"):
            manager.set_desired(root, state, "running", restart=True)
        log("plugin core_hook restart requested via service manager")
    except (OSError, ValueError) as exc:
        log(f"plugin core_hook restart skipped: {type(exc).__name__}: {exc}")


class WebPlugins:
    """Builds compact plugin center snapshots and executes all 22 ``plugin_op`` actions."""

    def __init__(self, env, on_changed=None, upgrade_observe_seconds: float = UPGRADE_OBSERVE_SECONDS) -> None:
        self.env = env
        self.on_changed = on_changed
        self.upgrade_observe_seconds = float(upgrade_observe_seconds)
        self._lock = threading.RLock()
        self._fallback_manager: PluginManager | None = None
        self._running_heavy: set[str] = set()
        self._workers: set[threading.Thread] = set()
        self._market_status: dict[str, dict[str, Any]] = {}
        self._bump = 0

    def wait_workers(self, timeout: float = 5.0) -> None:
        """Wait for any in-flight background install/upgrade/rollback/uninstall threads to finish."""
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            with self._lock:
                alive = [t for t in self._workers if t.is_alive()]
            if not alive or time.monotonic() >= deadline:
                return
            for thread in alive:
                thread.join(max(0.01, deadline - time.monotonic()))

    def _spawn_worker(self, name: str, fn) -> None:
        def run() -> None:
            try:
                fn()
            finally:
                with self._lock:
                    self._workers.discard(threading.current_thread())

        thread = threading.Thread(target=run, name=name, daemon=True)
        with self._lock:
            self._workers.add(thread)
        thread.start()

    @property
    def runtime(self):
        return self.env.runtime

    def manager(self) -> PluginManager:
        """Resolve the live ``PluginManager`` attached to ``runtime.plugins``, or build a lazy fallback instance."""
        live = getattr(self.runtime, "plugins", None)
        if live is not None and hasattr(live, "supervisor") and hasattr(live, "auth") and hasattr(live, "paths"):
            return live
        with self._lock:
            if self._fallback_manager is not None:
                return self._fallback_manager
            if live is not None and hasattr(live, "paths"):
                paths = live.paths
            else:
                state_dir = Path(self.env.state_dir) if self.env.state_dir else None
                paths = plugin_store.resolve_paths(state_dir=state_dir)
            self._fallback_manager = PluginManager(paths)
            return self._fallback_manager

    def _bump_change(self) -> None:
        with self._lock:
            self._bump += 1

    def _notify_changed(self) -> None:
        self._bump_change()
        cb = self.on_changed
        if cb is not None:
            try:
                cb()
            except Exception as exc:  # noqa: BLE001 - background refresh failure must not crash worker
                self.runtime.log(f"web plugins push after op failed: {type(exc).__name__}")

    def _extension_features(self) -> tuple[Any, ...]:
        raw = getattr(self.env, "features", None)
        if raw is None:
            raw = getattr(self.runtime, "features", None)
        return tuple(raw) if isinstance(raw, (list, tuple)) else ()

    def _extension_sync_state(self, plugin_id: str) -> dict[str, Any]:
        """Optional read-only ``sync_state`` hook contributed by enabled extension features."""
        merged: dict[str, Any] = {}
        for feature in self._extension_features():
            hook = getattr(feature, "plugin_sync_state", None)
            if not callable(hook):
                continue
            try:
                got = hook(plugin_id)
            except Exception as exc:  # noqa: BLE001 - faulty extension hook must not break sync
                self.runtime.log(f"plugin sync_state hook failed for {plugin_id}: {type(exc).__name__}")
                continue
            if isinstance(got, dict):
                merged.update(got)
        return merged

    def _extension_stamps(self) -> tuple[Any, ...]:
        out: list[Any] = []
        for feature in self._extension_features():
            hook = getattr(feature, "plugin_sync_stamps", None)
            if not callable(hook):
                continue
            try:
                out.append(hook())
            except Exception as exc:  # noqa: BLE001 - faulty extension stamp hook logged and skipped
                self.runtime.log(f"plugin sync_stamps hook failed: {type(exc).__name__}")
        return tuple(out)

    # -- snapshots ---------------------------------------------------------------------------------------------------------

    def stamps(self, now: float | None = None) -> tuple[Any, ...]:
        """Lightweight stat + live runtime signature so unchanged passes skip rebuilding snapshots."""
        mgr = self.manager()
        paths = mgr.paths
        live_snaps = tuple(
            (
                pid,
                str(snap.get("status") or ""),
                str(snap.get("auth_state") or ""),
                int(snap.get("crash_count_10m") or 0),
                bool(snap.get("pid_alive", False)),
                str(snap.get("last_error") or ""),
            )
            for pid, snap in sorted(mgr.supervisor.all_snapshots().items())
        )
        ops = plugin_ops.list_ops(paths)
        has_recent_done = any(op.get("state") not in ("running", "needs_consent") for op in ops)
        ts_now = time.time() if now is None else float(now)
        expiry_bucket = int(ts_now // 30) if has_recent_done else 0
        with self._lock:
            bump = self._bump
        return (
            bump,
            expiry_bucket,
            _stat_sig(paths.registry_file),
            _stat_sig(paths.markets_file),
            _stat_sig(paths.connections_file),
            _stat_sig(paths.runtime_file),
            _stat_sig(paths.ops_file),
            _stat_sig(extensions.choice_path(None, mgr.repo_root)),
            _dir_sig(paths.market_cache_dir, ".json"),
            _dir_sig(paths.config_dir, ".json"),
            _dir_sig(paths.plugin_secrets_dir, ".enc"),
            _dir_sig(paths.connection_secrets_dir, ".enc"),
            live_snaps,
            self._extension_stamps(),
        )

    def _build_markets_meta(self, mgr: PluginManager) -> list[dict[str, Any]]:
        paths = mgr.paths
        configured = plugin_market.configured_markets(paths)
        out: list[dict[str, Any]] = []
        with self._lock:
            status_map = {k: dict(v) for k, v in self._market_status.items()}
        for market in configured:
            if not market.get("enabled", True):
                continue
            mid = str(market.get("id") or "")
            if not mid:
                continue
            tier = str(market.get("trust_tier") or "custom")
            kind = "official" if tier == "official" else "private"
            cached = read_object(paths.market_cache_dir / f"{mid}.json")
            plugins_list = cached.get("plugins") if isinstance(cached.get("plugins"), list) else []
            synced_at = _to_unix_sec(cached.get("synced_at"))
            last = status_map.get(mid) or {}
            err = str(last.get("error") or "")
            if last.get("signature"):
                sig = str(last["signature"])
            elif cached and isinstance(cached.get("plugins"), list):
                sig = "verified" if kind == "official" else "unsigned"
            elif err:
                sig = "invalid"
            else:
                sig = "missing"
            market_name = str(market.get("name") or "")
            if not market_name:
                market_name = str(cached.get("name") or "") or mid
            row: dict[str, Any] = {
                "id": mid,
                "name": market_name,
                "kind": kind,
                "signature": sig if sig in ("verified", "unsigned", "invalid", "missing", "key_changed") else "unsigned",
                "quarantined": bool(last.get("quarantined", False)),
                "count": len(plugins_list),
                "synced_at": synced_at,
            }
            if err:
                row["error"] = _clip_chars(err, 120)
            out.append(row)
        return out

    def _build_active_ops(self, mgr: PluginManager, now: float) -> list[dict[str, Any]]:
        raw_ops = plugin_ops.list_ops(mgr.paths)
        picked: list[tuple[int, int, dict[str, Any]]] = []
        for op in raw_ops:
            state = str(op.get("state") or "")
            if state not in plugin_ops.VALID_OP_STATES:
                continue
            updated_at = _to_unix_sec(op.get("updated_at")) or _to_unix_sec(op.get("started_at"))
            is_live = state in ("running", "needs_consent")
            if not is_live:
                finished_at = _to_unix_sec(op.get("finished_at")) or updated_at
                if finished_at and now - finished_at > ACTIVE_OP_KEEP_SECONDS:
                    continue
            steps_out: list[dict[str, Any]] = []
            for step in op.get("steps") or ():
                if not isinstance(step, dict):
                    continue
                skey = str(step.get("key") or "")
                sstate = str(step.get("state") or "")
                if skey not in _VALID_OP_STEP_KEYS or sstate not in plugin_ops.VALID_STEP_STATES:
                    continue
                srow: dict[str, Any] = {"key": skey, "state": sstate}
                if isinstance(step.get("done_bytes"), int):
                    srow["done_bytes"] = step["done_bytes"]
                if isinstance(step.get("total_bytes"), int):
                    srow["total_bytes"] = step["total_bytes"]
                if step.get("cached") is True:
                    srow["cached"] = True
                if step.get("error"):
                    srow["error"] = _clip_chars(step["error"], 120)
                steps_out.append(srow)
            row: dict[str, Any] = {
                "op_run_id": str(op.get("op_run_id") or ""),
                "plugin_id": str(op.get("plugin_id") or ""),
                "kind": str(op.get("kind") or "install"),
                "state": state,
                "steps": steps_out,
                "updated_at": updated_at,
            }
            if op.get("next") == "auth":
                row["next"] = "auth"
            if op.get("retryable"):
                row["retryable"] = True
            picked.append((0 if is_live else 1, -updated_at, row))
        picked.sort(key=lambda item: (item[0], item[1]))
        return [item[2] for item in picked[:MAX_ACTIVE_OPS]]

    def _last_update_note(self, mgr: PluginManager, plugin_id: str) -> dict[str, Any] | None:
        for op in reversed(plugin_ops.list_ops(mgr.paths)):
            if op.get("plugin_id") != plugin_id:
                continue
            kind = str(op.get("kind") or "")
            state = str(op.get("state") or "")
            if kind not in ("upgrade", "rollback") or state not in ("succeeded", "failed", "needs_consent"):
                continue
            at = _to_unix_sec(op.get("finished_at")) or _to_unix_sec(op.get("updated_at"))
            if kind == "rollback" and state == "succeeded":
                return {"kind": "rolled_back", "text": "已回滚到上一版本", "at": at}
            if kind == "upgrade" and state == "succeeded":
                return {"kind": "upgraded", "text": "已升级到最新版本", "at": at}
            if state == "needs_consent":
                return {"kind": "needs_permission", "text": "新版本需要确认权限变更", "at": at}
            err = _clip_chars(op.get("error") or "上次更新未完成", 100)
            note_kind = "rolled_back" if "已自动回滚" in err else "failed"
            return {"kind": note_kind, "text": err, "at": at}
        return None

    def _build_auth_tracks(
        self,
        mgr: PluginManager,
        plugin_id: str,
        manifest: plugin_manifest.Manifest | None,
        entry: dict[str, Any],
        extra: dict[str, Any],
    ) -> list[dict[str, Any]]:
        if isinstance(extra.get("auth_tracks"), list):
            return [dict(track) for track in extra["auth_tracks"] if isinstance(track, dict)]
        if manifest is None or manifest.auth is None:
            return []
        provider = manifest.auth.connection_provider
        owned, shared = plugin_store.connections_for_plugin(mgr.paths, plugin_id)
        matching = [c for c in owned + shared if c.get("provider") == provider]
        unofficial = not manifest.official_protocol
        tracks: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for conn in matching:
            cid = str(conn.get("id") or "")
            track_id = cid.split(":", 1)[1] if ":" in cid else "default"
            if not _TRACK_ID_RE.fullmatch(track_id) or track_id in seen_ids:
                continue
            seen_ids.add(track_id)
            state = str(conn.get("auth_state") or "signed_out")
            if state not in plugin_manifest.AUTH_STATES:
                state = "unknown"
            conn_display = str(conn.get("display_name") or "")
            account = conn_display if conn_display else str(conn.get("account_id") or "")
            track: dict[str, Any] = {
                "track_id": track_id,
                "label": "主账号登录" if track_id == "default" else track_id,
                "state": state,
                "can_login": True,
                "can_logout": state == "signed_in",
            }
            if unofficial:
                track["unofficial"] = True
            if account:
                track["account"] = account
            tracks.append(track)
        if not tracks:
            state = str(entry.get("auth_state") or "signed_out")
            if state not in plugin_manifest.AUTH_STATES:
                state = "signed_out"
            track = {
                "track_id": "default",
                "label": "账号登录",
                "state": state,
                "can_login": True,
                "can_logout": state == "signed_in",
            }
            if unofficial:
                track["unofficial"] = True
            if entry.get("auth_account"):
                track["account"] = str(entry["auth_account"])
            tracks.append(track)
        return tracks

    def build_all(self, now: float | None = None) -> dict[str, dict[str, Any]]:
        """Build ``plugin:index`` (<= 32 KiB) and every ``plugin:item:<id>`` (<= 64 KiB) snapshot."""
        ts_now = time.time() if now is None else float(now)
        mgr = self.manager()
        paths = mgr.paths
        catalog = mgr.list_plugins()
        registry = plugin_store.read_registry(paths)
        runtime_snaps = mgr.supervisor.all_snapshots()
        markets = self._build_markets_meta(mgr)
        market_names = {m["id"]: m["name"] for m in markets}
        active_market_ids = set(market_names)
        active_ops = self._build_active_ops(mgr, ts_now)
        global_auto_upgrade = True

        index_items: list[dict[str, Any]] = []
        out: dict[str, dict[str, Any]] = {}

        for entry in catalog.get("items") or ():
            if entry.get("visibility") == "internal":
                continue
            pid = str(entry.get("id") or "")
            if not web_sync.PLUGIN_ID_RE.fullmatch(pid):
                continue
            record = registry.get(pid) if isinstance(registry.get(pid), dict) else None
            rt = runtime_snaps.get(pid) if isinstance(runtime_snaps.get(pid), dict) else {}
            extra = self._extension_sync_state(pid)

            manifest: plugin_manifest.Manifest | None = None
            if record is not None:
                ver = str(record.get("current_version") or "").strip()
                vdir = paths.plugin_version_dir(pid, ver) if ver else None
                if vdir is not None and (vdir / plugin_manifest.MANIFEST_FILENAME).is_file():
                    try:
                        manifest = plugin_manifest.load_manifest(vdir)
                    except plugin_manifest.ManifestError:
                        manifest = None

            source = _map_source(entry.get("source"))
            caps = [str(c) for c in (entry.get("capabilities") or ()) if str(c) in _VALID_CAPABILITIES]
            status = str(extra["status"] if extra.get("status") else entry.get("status", "stopped"))
            if status not in plugin_manifest.RUN_STATUSES:
                status = "stopped"
            auth_state = str(extra["auth_state"] if extra.get("auth_state") else entry.get("auth_state", "none"))
            if auth_state not in plugin_manifest.AUTH_STATES:
                auth_state = "none"
            auth_account = str(extra["auth_account"] if extra.get("auth_account") else entry.get("auth_account", ""))
            status_note_raw = extra["status_note"] if extra.get("status_note") else entry.get("status_note", "")
            status_note = _clip_chars(status_note_raw, 120)
            has_inbox = bool(extra.get("has_inbox", entry.get("has_inbox", False)))
            upgradable_to = str(entry.get("upgradable_to") or "")
            upgrade_state = str(entry.get("upgrade_state") or "")
            if upgrade_state not in _VALID_UPGRADE_STATES:
                upgrade_state = ""
            rec_map = record or {}
            updated_at = (
                _to_unix_sec(rt.get("updated_at"))
                or _to_unix_sec(rec_map.get("updated_at"))
                or _to_unix_sec(rec_map.get("installed_at"))
            )
            attention = bool(
                extra.get("attention", entry.get("attention", False))
                or status in ("needs_setup", "error", "error_paused", "incompatible")
                or auth_state in ("expired", "error")
                or upgrade_state == "needs_permission"
            )

            idx_row: dict[str, Any] = {
                "id": pid,
                "name": _clip_chars(entry.get("name") or pid, 40),
                "summary": _clip_chars(entry.get("summary") or "", 80),
                "version": str(entry.get("version") or "0.0.0"),
                "source": source,
                "capabilities": caps,
                "enabled": bool(entry.get("enabled", False)),
                "status": status,
                "auth_state": auth_state,
                "attention": attention,
                "updated_at": updated_at,
            }
            if entry.get("previous_version"):
                idx_row["previous_version"] = str(entry["previous_version"])
            if entry.get("market_id"):
                idx_row["market_id"] = str(entry["market_id"])
            if status_note:
                idx_row["status_note"] = status_note
            if auth_account:
                idx_row["auth_account"] = _clip_chars(auth_account, 60)
            if upgradable_to:
                idx_row["upgradable_to"] = upgradable_to
            if upgrade_state:
                idx_row["upgrade_state"] = upgrade_state
            if entry.get("unofficial"):
                idx_row["unofficial"] = True
            if has_inbox:
                idx_row["has_inbox"] = True
            index_items.append(idx_row)

            # Build plugin:item:<id> detail payload (5 sections, zero plaintext secrets, zero local absolute paths).
            caps_ui = entry.get("capabilities_ui") if isinstance(entry.get("capabilities_ui"), dict) else {}
            disabled_reasons = caps_ui.get("disabled_reasons") if isinstance(caps_ui.get("disabled_reasons"), dict) else {}
            config_schema, bound_fields = _normalize_config_schema(manifest.configuration() if manifest is not None else None)
            config_values = dict(entry.get("config") or {}) if record is not None else {}

            secrets_out: list[dict[str, Any]] = []
            if manifest is not None and manifest.secrets:
                desc_by_key = {str(item.get("key") or ""): item for item in (entry.get("secrets") or ()) if isinstance(item, dict)}
                for spec in manifest.secrets:
                    meta_row = desc_by_key.get(spec.key) or {}
                    hint = str(meta_row.get("hint") or "").lstrip("…")
                    sec_item: dict[str, Any] = {
                        "name": spec.key,
                        "title": spec.title,
                        "required": bool(spec.required),
                        "set": bool(meta_row.get("set", False)),
                    }
                    if spec.description:
                        sec_item["description"] = _clip_chars(spec.description, 160)
                    if hint:
                        sec_item["hint"] = hint
                    if spec.key in bound_fields:
                        sec_item["bound_url_field"] = bound_fields[spec.key]
                    secrets_out.append(sec_item)

            if record is not None and manifest is not None:
                permissions_list = _format_permissions(manifest.permissions.to_dict())
                provides_list: list[dict[str, str]] = []
                publisher = manifest.publisher or "未知发布者"
                homepage = _safe_https_url(manifest.homepage)
                risk_summary = _clip_chars(manifest.risk_notice, 240) if manifest.risk_notice else ""
            elif record is not None:
                permissions_list = []
                provides_list = []
                publisher = str(record.get("publisher", "")).strip() or "未知发布者"
                homepage = ""
                risk_summary = ""
            else:
                hook_details = entry.get("core_hook_details") if isinstance(entry.get("core_hook_details"), dict) else {}
                permissions_list = []
                provides_list = _format_core_hook_provides(hook_details)
                publisher = "Covey 内置扩展"
                homepage = ""
                risk_summary = ""

            market_id = str(entry.get("market_id") or "")
            meta_block: dict[str, Any] = {
                "version": str(entry.get("version") or "bundled"),
                "publisher": publisher,
                "source": source,
                "runtime_kind": _map_runtime_kind(entry.get("runtime_kind")),
                "capabilities": caps,
                "permissions": permissions_list,
            }
            if provides_list:
                meta_block["provides"] = provides_list
            if market_id and market_id in market_names:
                meta_block["market_name"] = market_names[market_id]
            if homepage:
                meta_block["homepage"] = homepage
            if entry.get("unofficial"):
                meta_block["unofficial_protocol"] = True
            if risk_summary:
                meta_block["risk_summary"] = risk_summary

            auto_upgrade = bool((record or {}).get("auto_upgrade", False))
            updates_block: dict[str, Any] = {
                "can_update": bool(caps_ui.get("can_upgrade", False)),
                "auto_upgrade": auto_upgrade,
                "can_rollback": bool(caps_ui.get("can_rollback", False)),
            }
            if disabled_reasons.get("upgrade"):
                updates_block["update_disabled_reason"] = str(disabled_reasons["upgrade"])
            if disabled_reasons.get("rollback"):
                updates_block["rollback_disabled_reason"] = str(disabled_reasons["rollback"])
            if auto_upgrade:
                if not entry.get("enabled", False):
                    updates_block["auto_upgrade_paused"] = "disabled"
                elif market_id and market_id not in active_market_ids:
                    updates_block["auto_upgrade_paused"] = "market_removed"
                elif not global_auto_upgrade:
                    updates_block["auto_upgrade_paused"] = "global_off"
            if upgradable_to:
                updates_block["available_version"] = upgradable_to
            if upgrade_state:
                updates_block["upgrade_state"] = upgrade_state
            if entry.get("previous_version"):
                updates_block["previous_version"] = str(entry["previous_version"])
            last_note = self._last_update_note(mgr, pid)
            if last_note is not None:
                updates_block["last_note"] = last_note

            can_uninstall = bool(caps_ui.get("can_uninstall", False))
            uninstall_reason = str(disabled_reasons.get("uninstall") or "")
            if can_uninstall and record is not None:
                blockers = plugin_market.check_uninstall_blockers(paths, pid)
                if blockers:
                    can_uninstall = False
                    uninstall_reason = blockers[0]
            has_data_dir, size_hint = (
                _data_dir_hint(paths.plugin_data_dir(pid), paths.plugin_config_file(pid))
                if record is not None
                else (False, "")
            )
            danger_block: dict[str, Any] = {
                "can_uninstall": can_uninstall,
                "has_data_dir": has_data_dir,
            }
            if uninstall_reason:
                danger_block["uninstall_disabled_reason"] = uninstall_reason
            if size_hint:
                danger_block["data_size_hint"] = size_hint

            detail: dict[str, Any] = {
                "v": web_sync.PLUGINS_FROM,
                "id": pid,
                "name": idx_row["name"],
                "summary": idx_row["summary"],
                "enabled": idx_row["enabled"],
                "can_toggle": bool(caps_ui.get("can_toggle", True)),
                "status": status,
                "config_values": config_values,
                "secrets": secrets_out,
                "meta": meta_block,
                "updates": updates_block,
                "danger": danger_block,
            }
            if disabled_reasons.get("toggle"):
                detail["toggle_disabled_reason"] = str(disabled_reasons["toggle"])
            if status_note:
                detail["status_note"] = status_note
            last_err = str(rt.get("last_error") or "").strip()
            if last_err:
                detail["error"] = _clip_chars(mgr.supervisor.log_ring(pid).sanitize(last_err), 300)
            if record is not None:
                detail["crash_count_10m"] = int(entry.get("crash_count_10m") or 0)
                detail["pid_alive"] = bool(entry.get("pid_alive", False))
                detail["uptime_sec"] = int(entry.get("uptime_sec") or 0)
            if has_inbox:
                detail["has_inbox"] = True
            auth_tracks = self._build_auth_tracks(mgr, pid, manifest, entry, extra)
            if auth_tracks:
                detail["auth_tracks"] = auth_tracks
            channel_notice = str(extra.get("channel_notice") or "").strip()
            if channel_notice:
                detail["channel_notice"] = _clip_chars(channel_notice, 200)
            if config_schema is not None:
                detail["config_schema"] = config_schema
            detail["rev"] = web_sync.rev(detail)
            out[ITEM_PREFIX + pid] = _enforce_detail_budget(detail)

        index_data: dict[str, Any] = {
            "v": web_sync.PLUGINS_FROM,
            "attention_count": sum(1 for item in index_items if item.get("attention")),
            "global_auto_upgrade": global_auto_upgrade,
            "items": index_items,
            "markets": markets,
            "active_ops": active_ops,
        }
        index_data["rev"] = web_sync.rev(index_data)
        out[INDEX_KEY] = _enforce_index_budget(index_data)
        return out

    # -- action execution --------------------------------------------------------------------------------------------------

    def execute(self, payload: dict[str, Any]) -> tuple[str, dict[str, Any] | None, bool]:
        """Execute one validated ``plugin_op`` payload; return ``(message, op_data, should_push_before_ack)``."""
        clean = _validate_payload(payload)
        action = clean["action"]
        handler = {
            "catalog_fetch": self._act_catalog_fetch,
            "logs_fetch": self._act_logs_fetch,
            "inbox_fetch": self._act_inbox_fetch,
            "preview": self._act_preview,
            "preview_status": self._act_preview_status,
            "preview_cancel": self._act_preview_cancel,
            "install": self._act_install_or_upgrade,
            "upgrade": self._act_install_or_upgrade,
            "rollback": self._act_rollback,
            "uninstall": self._act_uninstall,
            "toggle": self._act_toggle,
            "restart": self._act_restart,
            "config_save": self._act_config_save,
            "secret_set": self._act_secret_set,
            "secret_clear": self._act_secret_clear,
            "auth_start": self._act_auth_start,
            "auth_poll": self._act_auth_poll,
            "auth_submit": self._act_auth_submit,
            "auth_logout": self._act_auth_logout,
            "check_updates": self._act_check_updates,
            "market_sync": self._act_market_sync,
            "auto_upgrade_set": self._act_auto_upgrade_set,
        }[action]
        return handler(clean)

    # -- read actions ------------------------------------------------------------------------------------------------------

    def _act_catalog_fetch(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        paths = mgr.paths
        markets = self._build_markets_meta(mgr)
        market_names = {m["id"]: m["name"] for m in markets}
        indexes = plugin_market.load_cached_indexes(paths)
        installed = plugin_store.read_registry(paths)

        src_filter = clean["source"]
        cat_filter = clean["cat"]
        mid_filter = clean["market_id"]
        q_filter = clean["q"].lower()

        items: list[dict[str, Any]] = []
        seen_pairs: set[tuple[str, str]] = set()
        for idx in indexes:
            mid = str(idx.get("market_id") or "")
            if mid_filter and mid != mid_filter:
                continue
            tier = str(idx.get("trust_tier") or "custom")
            item_source = "official" if tier == "official" else "private"
            if src_filter and src_filter != "all" and item_source != src_filter:
                continue
            for entry in idx.get("plugins") or ():
                pid = str(entry.get("id") or "")
                if not web_sync.PLUGIN_ID_RE.fullmatch(pid) or (mid, pid) in seen_pairs:
                    continue
                seen_pairs.add((mid, pid))
                raw_mf = entry.get("manifest") if isinstance(entry.get("manifest"), dict) else {}
                contributes = raw_mf.get("contributes") if isinstance(raw_mf.get("contributes"), dict) else {}
                caps = [k for k in ("channel", "connector", "declarative", "acp_agent", "quota_source") if k in contributes]
                raw_cat = str(entry.get("category") or "").strip().lower()
                if raw_cat in _VALID_CATEGORIES:
                    category = raw_cat
                elif "channel" in contributes:
                    category = "channel"
                elif "acp_agent" in contributes:
                    category = "agent"
                elif "connector" in contributes:
                    category = "connector"
                else:
                    category = "tool"
                if cat_filter and cat_filter != "all" and category != cat_filter and cat_filter not in caps:
                    continue
                name = _clip_chars(raw_mf.get("name") or pid, 40)
                summary = _clip_chars(raw_mf.get("description") or "", 120)
                raw_pub = str(raw_mf.get("publisher") or "")
                publisher = raw_pub if raw_pub else market_names.get(mid, mid)
                tags = [str(t) for t in (entry.get("tags") or ()) if isinstance(t, str)][:8]
                if q_filter:
                    haystack = " ".join((pid, name, summary, publisher, " ".join(tags))).lower()
                    if q_filter not in haystack:
                        continue
                compat_reason = ""
                try:
                    parsed = plugin_manifest.parse_manifest_dict(raw_mf, allow_core_hook=False)
                    issues = plugin_manifest.check_compatibility(parsed, covey_version=mgr.covey_version)
                    if issues:
                        compat_reason = issues[0]
                except plugin_manifest.ManifestError as exc:
                    compat_reason = str(exc)
                pkgs = entry.get("packages") if isinstance(entry.get("packages"), list) else []
                sha256 = str(pkgs[0].get("sha256") or "") if pkgs and isinstance(pkgs[0], dict) else ""
                inst_rec = installed.get(pid) if isinstance(installed.get(pid), dict) else None
                managed_elsewhere = bool(inst_rec and inst_rec.get("origin_market_id") and inst_rec.get("origin_market_id") != mid)
                rt_spec = raw_mf.get("runtime") if isinstance(raw_mf.get("runtime"), dict) else {}
                row: dict[str, Any] = {
                    "id": pid,
                    "name": name,
                    "summary": summary,
                    "version": str(raw_mf.get("version") or "0.0.0"),
                    "source": item_source,
                    "market_id": mid,
                    "market_name": market_names.get(mid, mid),
                    "publisher": publisher,
                    "category": category,
                    "capabilities": caps,
                    "verified": item_source == "official",
                    "permissions": _format_permissions(raw_mf.get("permissions")),
                }
                if rt_spec.get("kind"):
                    row["runtime_kind"] = str(rt_spec["kind"])
                if sha256:
                    row["sha256"] = sha256
                if raw_mf.get("official_protocol") is False:
                    row["unofficial"] = True
                if raw_mf.get("risk_notice"):
                    row["risk_summary"] = _clip_chars(raw_mf["risk_notice"], 200)
                if tags:
                    row["tags"] = tags
                homepage = _safe_https_url(raw_mf.get("homepage"))
                if homepage:
                    row["homepage"] = homepage
                if compat_reason:
                    row["incompatible_reason"] = _clip_chars(compat_reason, 120)
                if managed_elsewhere:
                    row["managed_elsewhere"] = True
                items.append(row)

        result: dict[str, Any] = {
            "markets": markets,
            "items": items,
            "fetched_at": int(time.time()),
        }
        while len(result["items"]) > 1 and _json_bytes(result) > CATALOG_MAX_BYTES:
            result["items"].pop()
        result["etag"] = web_sync.rev({"markets": result["markets"], "items": result["items"]})
        return f"已加载 {len(result['items'])} 个市场插件", result, False

    def _act_logs_fetch(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        src_map = {"all": "", "program": "plugin", "hub": "host"}
        tail = mgr.tail_logs(
            clean["plugin_id"],
            after_seq=clean["since_seq"],
            limit=clean["limit"],
            source=src_map[clean["src"]],
            query=clean["q"],
        )
        lines: list[dict[str, Any]] = []
        for entry in tail.get("lines") or ():
            if not isinstance(entry, dict):
                continue
            text = str(entry.get("text") or "").replace(plugin_logs.REDACTED, "***")
            lines.append({
                "seq": int(entry.get("seq") or 0),
                "at": str(entry.get("ts") or ""),
                "src": "hub" if entry.get("source") == "host" else "program",
                "text": text,
            })
        truncated = bool(tail.get("truncated", False))
        result: dict[str, Any] = {
            "lines": lines,
            "next_seq": int(tail.get("last_seq") or clean["since_seq"]),
            "kept": int(tail.get("total_buffered") or len(lines)),
            "truncated": truncated,
        }
        while len(result["lines"]) > 1 and _json_bytes(result) > LOGS_MAX_BYTES:
            result["lines"].pop(0)
            result["truncated"] = True
        return f"已拉取 {len(result['lines'])} 条日志", result, False

    def _act_inbox_fetch(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        pid = clean["plugin_id"]
        limit = clean["limit"]
        if not pid:
            catalog = mgr.list_plugins()
            candidates = [item for item in (catalog.get("items") or ()) if item.get("enabled") and item.get("has_inbox")]
            preferred = next((item for item in candidates if item.get("auth_state") != "signed_out"), None)
            picked = preferred or (candidates[0] if candidates else None)
            if picked is not None:
                pid = str(picked["id"])
        if not pid:
            for feature in self._extension_features():
                if callable(getattr(feature, "plugin_inbox_fetch", None)):
                    pid = str(getattr(feature, "plugin_id", "") or getattr(feature, "name", "") or "inbox")
                    break
        if not pid:
            return "当前没有可用的收件箱插件", {"items": [], "fetched_at": int(time.time()), "readonly": True}, False

        raw_items: list[dict[str, Any]] | None = None
        for feature in self._extension_features():
            hook = getattr(feature, "plugin_inbox_fetch", None)
            if not callable(hook):
                continue
            got = hook(pid, limit)
            if got is not None:
                raw_items = list(got) if isinstance(got, (list, tuple)) else []
                break

        if raw_items is None:
            record = plugin_store.get_installed(mgr.paths, pid)
            if record is None or not record.get("enabled"):
                raise ValueError(f"插件 {pid} 未安装或未启用，无法拉取收件箱")
            resp = mgr.supervisor.call(pid, "connector.inbox", {"limit": limit}, is_write=False)
            if isinstance(resp, dict) and isinstance(resp.get("items"), list):
                raw_items = resp["items"]
            elif isinstance(resp, list):
                raw_items = resp
            else:
                raw_items = []

        redactor = mgr.supervisor.log_ring(pid) if plugin_store.get_installed(mgr.paths, pid) else None
        clean_items: list[dict[str, Any]] = []
        for idx, entry in enumerate(raw_items[:limit]):
            if not isinstance(entry, dict):
                continue
            snippet_raw = str(entry.get("snippet") or "")
            snippet_safe = redactor.sanitize(snippet_raw) if redactor is not None else plugin_logs.redact_text(snippet_raw)
            row: dict[str, Any] = {
                "id": _clip_chars(entry.get("id") or f"msg-{idx}", 64),
                "chat_name": _clip_chars(entry.get("chat_name") or "未命名会话", 80),
                "sender": _clip_chars(entry.get("sender") or "", 60),
                "snippet": _clip_chars(snippet_safe.replace(plugin_logs.REDACTED, "***"), 240),
                "at": entry.get("at") if isinstance(entry.get("at"), (int, float)) and not isinstance(entry.get("at"), bool) else str(entry.get("at") or ""),
            }
            open_url = _safe_https_url(entry.get("open_url"))
            if open_url:
                row["open_url"] = open_url
            if entry.get("unread_hint"):
                row["unread_hint"] = _clip_chars(entry["unread_hint"], 32)
            clean_items.append(row)

        result: dict[str, Any] = {"items": clean_items, "fetched_at": int(time.time()), "readonly": True}
        while len(result["items"]) > 1 and _json_bytes(result) > INBOX_MAX_BYTES:
            result["items"].pop()
        return f"已拉取 {len(result['items'])} 条只读消息", result, False

    # -- preview / install / upgrade / rollback / uninstall ----------------------------------------------------------------

    def _project_preview(self, mgr: PluginManager, plan: dict[str, Any]) -> dict[str, Any]:
        markets = {m["id"]: m["name"] for m in self._build_markets_meta(mgr)}
        origin_mid = str(plan.get("origin_market_id") or "")
        plan_name = str(plan.get("name") or "")
        if not plan_name:
            plan_name = str(plan.get("plugin_id") or "")
        out: dict[str, Any] = {
            "preview_id": str(plan.get("plan_id") or ""),
            "plugin_id": str(plan.get("plugin_id") or ""),
            "name": _clip_chars(plan_name, 40),
            "version": str(plan.get("version") or "0.0.0"),
            "expires_at": int(float(plan.get("expires_at_ts") or 0)) or _to_unix_sec(plan.get("expires_at")),
            "permissions_digest": str(plan.get("permissions_digest") or ""),
            "sha256": str(plan.get("sha256") or ""),
            "permissions": _format_permissions(plan.get("permissions")),
        }
        if plan.get("is_upgrade") and plan.get("previous_version"):
            out["from_version"] = str(plan["previous_version"])
        if origin_mid:
            out["source_name"] = markets.get(origin_mid, origin_mid)
        else:
            out["source_name"] = "本地包"
        stage_pkg = mgr.paths.staging_dir / str(plan.get("plan_id") or "") / "package"
        if (stage_pkg / plugin_manifest.MANIFEST_FILENAME).is_file():
            try:
                staged_mf = plugin_manifest.load_manifest(stage_pkg, allow_core_hook=False)
                out["runtime_kind"] = "declarative" if staged_mf.runtime is None else _map_runtime_kind(staged_mf.runtime.kind)
                if staged_mf.publisher:
                    out["publisher"] = _clip_chars(staged_mf.publisher, 60)
                if staged_mf.description:
                    out["manifest_summary"] = _clip_chars(staged_mf.description, 160)
            except plugin_manifest.ManifestError:
                pass
        elif plan.get("runtime_kind"):
            out["runtime_kind"] = _map_runtime_kind(plan.get("runtime_kind"))
        added = _format_added_permissions(plan.get("permissions_diff"))
        if added:
            out["added_permissions"] = added
        if not plan.get("official_protocol") or plan.get("requires_risk_ack"):
            risk = str(plan.get("risk_notice") or "").strip()
            if not risk:
                risk = "该操作涉及非官方协议、第三方来源或权限范围扩大，请仔细核对后再确认"
            out["unofficial_risk"] = _clip_chars(risk, 320)
        warnings = [_clip_chars(w, 160) for w in (plan.get("warnings") or ()) if str(w).strip()][:8]
        if warnings:
            out["warnings"] = warnings
        return out

    def _read_staging_plan(self, mgr: PluginManager, preview_id: str) -> tuple[Path, dict[str, Any]]:
        if not _PREVIEW_ID_RE.fullmatch(preview_id):
            raise ValueError("预览编号不合法")
        staging_root = mgr.paths.staging_dir.resolve()
        stage_dir = (staging_root / preview_id).resolve()
        if not stage_dir.is_relative_to(staging_root) or not stage_dir.is_dir():
            raise ValueError("预览计划不存在或已过期，请重新预览")
        plan = read_object(stage_dir / "plan.json")
        if not plan or plan.get("plan_id") != preview_id:
            raise ValueError("预览计划已损坏，请重新预览")
        return stage_dir, plan

    def _act_preview(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        try:
            plan = mgr.preview_install(clean["plugin_id"], market_id=clean["market_id"])
        except (plugin_market.MarketError, plugin_manifest.ManifestError) as exc:
            raise ValueError(str(exc)) from exc
        want_ver = clean["version"]
        if want_ver and str(plan.get("version") or "") != want_ver:
            shutil.rmtree(mgr.paths.staging_dir / str(plan.get("plan_id") or ""), ignore_errors=True)
            raise ValueError(f"市场当前版本为 {plan.get('version')}，与请求版本 {want_ver} 不一致")
        projected = self._project_preview(mgr, plan)
        if _json_bytes(projected) > PREVIEW_MAX_BYTES:
            projected["warnings"] = (projected.get("warnings") or [])[:2]
        return "已完成安装前预检", projected, False

    def _act_preview_status(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        preview_id = clean["preview_id"]
        if not _PREVIEW_ID_RE.fullmatch(preview_id):
            return "预览不存在", {"ok": False, "status": "missing", "preview_id": preview_id}, False
        staging_root = mgr.paths.staging_dir.resolve()
        stage_dir = (staging_root / preview_id).resolve()
        if not stage_dir.is_relative_to(staging_root) or not stage_dir.is_dir():
            return "预览已过期或不存在", {"ok": False, "status": "missing", "preview_id": preview_id}, False
        plan = read_object(stage_dir / "plan.json")
        if not plan:
            return "预览已失效", {"ok": False, "status": "missing", "preview_id": preview_id}, False
        if time.time() >= float(plan.get("expires_at_ts") or 0):
            shutil.rmtree(stage_dir, ignore_errors=True)
            return "预览已过期", {"ok": False, "status": "expired", "preview_id": preview_id}, False
        projected = self._project_preview(mgr, plan)
        return "预览有效", {"ok": True, "status": "ready", **projected}, False

    def _act_preview_cancel(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        preview_id = clean["preview_id"]
        if _PREVIEW_ID_RE.fullmatch(preview_id):
            staging_root = mgr.paths.staging_dir.resolve()
            stage_dir = (staging_root / preview_id).resolve()
            if stage_dir.is_relative_to(staging_root) and stage_dir.is_dir():
                shutil.rmtree(stage_dir, ignore_errors=True)
        return "已取消安装预览", {"ok": True}, False

    def _claim_heavy(self, plugin_id: str) -> None:
        with self._lock:
            if plugin_id in self._running_heavy:
                raise ValueError(f"插件 {plugin_id} 已有安装或卸载操作正在进行，请稍候")
            self._running_heavy.add(plugin_id)

    def _release_heavy(self, plugin_id: str) -> None:
        with self._lock:
            self._running_heavy.discard(plugin_id)

    def _act_install_or_upgrade(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        paths = mgr.paths
        pid = clean["plugin_id"]
        action = clean["action"]
        stage_dir, plan = self._read_staging_plan(mgr, clean["preview_id"])
        if str(plan.get("plugin_id") or "") != pid:
            raise ValueError("预览计划与目标插件不匹配，请重新预览")
        if str(plan.get("permissions_digest") or "") != clean["permissions_digest"]:
            raise ValueError("权限摘要不匹配，请重新预览确认")
        if time.time() >= float(plan.get("expires_at_ts") or 0):
            shutil.rmtree(stage_dir, ignore_errors=True)
            raise ValueError("安装预览已超过 10 分钟有效期，请重新预览")
        if plan.get("requires_risk_ack") and not clean["accept_unofficial_risk"]:
            raise ValueError("该操作涉及非官方协议、第三方来源或权限扩大，请先勾选确认风险")

        is_upgrade = bool(plan.get("is_upgrade", False))
        op_kind = "upgrade" if (action == "upgrade" or is_upgrade) else "install"
        plan_hash = str(plan.get("plan_hash") or "")
        preview_id = clean["preview_id"]
        risk_ack = bool(clean["accept_unofficial_risk"] or not plan.get("requires_risk_ack"))

        self._claim_heavy(pid)
        steps = (
            ("download", "verify", "unpack", "check", "stop", "install", "start")
            if op_kind == "upgrade"
            else ("download", "verify", "unpack", "check", "install", "start")
        )
        try:
            op = plugin_ops.start_op(paths, pid, op_kind, steps)
            op_run_id = str(op["op_run_id"])
            for done_step in ("download", "verify", "unpack", "check"):
                plugin_ops.update_step(paths, op_run_id, done_step, _STEP_DONE)
        except Exception:
            self._release_heavy(pid)
            raise

        def worker() -> None:
            try:
                was_enabled = False
                if op_kind == "upgrade":
                    prev_rec = plugin_store.get_installed(paths, pid)
                    was_enabled = bool(prev_rec and prev_rec.get("enabled"))
                    plugin_ops.update_step(paths, op_run_id, "stop", _STEP_RUNNING)
                    mgr.supervisor.stop_plugin(pid)
                    plugin_ops.update_step(paths, op_run_id, "stop", _STEP_DONE)

                plugin_ops.update_step(paths, op_run_id, "install", _STEP_RUNNING)
                self._bump_change()
                try:
                    result = plugin_market.commit_install(
                        paths,
                        preview_id,
                        plan_hash,
                        risk_acknowledged=risk_ack,
                        enable_after=was_enabled if op_kind == "upgrade" else True,
                        install_deps=True,
                    )
                except Exception as exc:  # noqa: BLE001
                    err_text = mgr.supervisor.log_ring(pid).sanitize(str(exc))
                    plugin_ops.update_step(paths, op_run_id, "install", _STEP_FAILED, error=err_text)
                    plugin_ops.finish_op(paths, op_run_id, "failed", error=err_text, retryable=True)
                    return
                plugin_ops.update_step(paths, op_run_id, "install", _STEP_DONE)

                record = result["record"]
                needs_login = result.get("next_action") == "auth"
                activation = str(record.get("activation") or "on_call")
                should_start = (
                    bool(record.get("enabled"))
                    and not needs_login
                    and record.get("runtime_kind") != "declarative"
                    and (op_kind == "upgrade" or activation == "on_startup")
                )
                if not should_start:
                    plugin_ops.update_step(paths, op_run_id, "start", _STEP_SKIPPED)
                    plugin_ops.finish_op(paths, op_run_id, "succeeded", next_action=str(result.get("next_action") or ""))
                    return

                plugin_ops.update_step(paths, op_run_id, "start", _STEP_RUNNING)
                self._bump_change()
                try:
                    if op_kind == "upgrade":
                        mgr._verify_upgraded_plugin(pid, activation, observe_seconds=self.upgrade_observe_seconds)
                    else:
                        mgr.supervisor.start_plugin(pid)
                except Exception as exc:  # noqa: BLE001
                    err_text = mgr.supervisor.log_ring(pid).sanitize(str(exc))
                    plugin_ops.update_step(paths, op_run_id, "start", _STEP_FAILED, error=err_text)
                    if op_kind == "upgrade" and record.get("previous_version"):
                        rb = mgr._auto_rollback_upgrade(pid, was_enabled=was_enabled)
                        plugin_ops.finish_op(
                            paths,
                            op_run_id,
                            "failed",
                            error=f"新版本健康检查失败，已自动回滚至 {rb['current_version']}：{err_text}",
                            retryable=False,
                        )
                        return
                    plugin_ops.finish_op(paths, op_run_id, "failed", error=err_text, retryable=True)
                    return

                plugin_ops.update_step(paths, op_run_id, "start", _STEP_DONE)
                plugin_ops.finish_op(paths, op_run_id, "succeeded", next_action=str(result.get("next_action") or ""))
            except Exception as exc:  # noqa: BLE001 - guarantee op settles on unexpected error
                err_text = mgr.supervisor.log_ring(pid).sanitize(str(exc))
                plugin_ops.finish_op(paths, op_run_id, "failed", error=err_text, retryable=True)
                self.runtime.log(f"web plugin {op_kind} {pid} failed: {type(exc).__name__}")
            finally:
                self._release_heavy(pid)
                self._notify_changed()

        self._spawn_worker(f"plugin-{op_kind}-{pid[:16]}", worker)
        label = "升级" if op_kind == "upgrade" else "安装"
        return f"已开始{label} {pid}", {"ok": True, "op_run_id": op_run_id}, True

    def _act_rollback(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        paths = mgr.paths
        pid = clean["plugin_id"]
        existing = plugin_store.get_installed(paths, pid)
        if existing is None:
            raise ValueError(f"未安装插件：{pid}")
        prev_ver = str(existing.get("previous_version") or "").strip()
        if not prev_ver:
            raise ValueError(f"插件 {pid} 没有可回滚的上一版本")
        if clean["version"] and clean["version"] != prev_ver:
            raise ValueError(f"可回滚版本为 {prev_ver}，与请求的 {clean['version']} 不一致")

        self._claim_heavy(pid)
        try:
            op = plugin_ops.start_op(paths, pid, "rollback", ("stop", "install", "start"))
            op_run_id = str(op["op_run_id"])
        except Exception:
            self._release_heavy(pid)
            raise

        def worker() -> None:
            try:
                plugin_ops.update_step(paths, op_run_id, "stop", _STEP_RUNNING)
                mgr.supervisor.stop_plugin(pid)
                mgr.supervisor.reset_circuit(pid)
                plugin_ops.update_step(paths, op_run_id, "stop", _STEP_DONE)
                plugin_ops.update_step(paths, op_run_id, "install", _STEP_RUNNING)
                self._bump_change()
                try:
                    rb = plugin_market.rollback_plugin(paths, pid, record_bad_version=True)
                except Exception as exc:  # noqa: BLE001
                    err_text = mgr.supervisor.log_ring(pid).sanitize(str(exc))
                    plugin_ops.update_step(paths, op_run_id, "install", _STEP_FAILED, error=err_text)
                    plugin_ops.finish_op(paths, op_run_id, "failed", error=err_text, retryable=True)
                    return
                plugin_ops.update_step(paths, op_run_id, "install", _STEP_DONE)
                rec = rb["record"]
                if rec.get("enabled") and rec.get("activation") == "on_startup" and rec.get("runtime_kind") != "declarative":
                    plugin_ops.update_step(paths, op_run_id, "start", _STEP_RUNNING)
                    try:
                        mgr.supervisor.start_plugin(pid)
                    except Exception as exc:  # noqa: BLE001
                        err_text = mgr.supervisor.log_ring(pid).sanitize(str(exc))
                        plugin_ops.update_step(paths, op_run_id, "start", _STEP_FAILED, error=err_text)
                        plugin_ops.finish_op(paths, op_run_id, "failed", error=err_text, retryable=True)
                        return
                    plugin_ops.update_step(paths, op_run_id, "start", _STEP_DONE)
                else:
                    plugin_ops.update_step(paths, op_run_id, "start", _STEP_SKIPPED)
                plugin_ops.finish_op(paths, op_run_id, "succeeded")
            except Exception as exc:  # noqa: BLE001
                err_text = mgr.supervisor.log_ring(pid).sanitize(str(exc))
                plugin_ops.finish_op(paths, op_run_id, "failed", error=err_text, retryable=True)
                self.runtime.log(f"web plugin rollback {pid} failed: {type(exc).__name__}")
            finally:
                self._release_heavy(pid)
                self._notify_changed()

        self._spawn_worker(f"plugin-rollback-{pid[:16]}", worker)
        return f"已开始将 {pid} 回滚到 {prev_ver}", {"ok": True, "op_run_id": op_run_id}, True

    def _act_uninstall(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        paths = mgr.paths
        pid = clean["plugin_id"]
        keep_data = clean["keep_data"]
        existing = plugin_store.get_installed(paths, pid)
        if existing is None:
            raise ValueError(f"未安装可卸载的插件：{pid}")
        blockers = plugin_market.check_uninstall_blockers(paths, pid)
        if blockers:
            raise ValueError("；".join(blockers))

        self._claim_heavy(pid)
        try:
            op = plugin_ops.start_op(paths, pid, "uninstall", ("stop", "remove"))
            op_run_id = str(op["op_run_id"])
        except Exception:
            self._release_heavy(pid)
            raise

        def worker() -> None:
            try:
                plugin_ops.update_step(paths, op_run_id, "stop", _STEP_RUNNING)
                mgr.supervisor.clear_plugin(pid)
                plugin_ops.update_step(paths, op_run_id, "stop", _STEP_DONE)
                plugin_ops.update_step(paths, op_run_id, "remove", _STEP_RUNNING)
                self._bump_change()
                try:
                    plugin_market.uninstall_plugin(paths, pid, keep_data=keep_data)
                except Exception as exc:  # noqa: BLE001
                    err_text = str(exc)
                    plugin_ops.update_step(paths, op_run_id, "remove", _STEP_FAILED, error=err_text)
                    plugin_ops.finish_op(paths, op_run_id, "failed", error=err_text, retryable=True)
                    return
                plugin_ops.update_step(paths, op_run_id, "remove", _STEP_DONE)
                plugin_ops.finish_op(paths, op_run_id, "succeeded")
            except Exception as exc:  # noqa: BLE001
                plugin_ops.finish_op(paths, op_run_id, "failed", error=str(exc), retryable=True)
                self.runtime.log(f"web plugin uninstall {pid} failed: {type(exc).__name__}")
            finally:
                self._release_heavy(pid)
                self._notify_changed()

        self._spawn_worker(f"plugin-uninstall-{pid[:16]}", worker)
        return f"已开始卸载 {pid}", {"ok": True, "op_run_id": op_run_id}, True

    # -- light management actions ------------------------------------------------------------------------------------------

    def _find_core_hook(self, mgr: PluginManager, plugin_id: str) -> dict[str, Any] | None:
        return next(
            (item for item in plugin_catalog.project_core_hooks(root=mgr.repo_root, include_internal=True)
             if item.get("id") == plugin_id),
            None,
        )

    def _act_toggle(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        pid = clean["plugin_id"]
        enabled = clean["enabled"]
        if plugin_store.get_installed(mgr.paths, pid) is not None:
            try:
                res = mgr.enable_plugin(pid) if enabled else mgr.disable_plugin(pid)
            except (KeyError, RuntimeError, plugin_manifest.ManifestError) as exc:
                raise ValueError(str(exc)) from exc
            snap = res.get("runtime") if isinstance(res.get("runtime"), dict) else {}
            self._bump_change()
            return (
                f"已{'启用' if enabled else '停用'}插件 {pid}",
                {"ok": True, "status": snap.get("status", "stopped"), "status_note": str(snap.get("last_error") or "")},
                True,
            )

        hook = self._find_core_hook(mgr, pid)
        if hook is None:
            raise ValueError(f"找不到插件：{pid}")
        if hook.get("visibility") == "internal":
            raise ValueError("系统部署底座不可在网页停用")
        res = service_plugins.turn(pid, enabled, root=mgr.repo_root)
        if not res.get("ok"):
            raise ValueError(str(res.get("message") or f"无法切换内置扩展 {pid}"))
        self._bump_change()
        if self.env.state_dir and home_switch.manifest_of(self.env.state_dir) is not None:
            state_dir = Path(self.env.state_dir)
            after_ack(lambda: _schedule_core_hook_restart(state_dir, self.runtime.log), beside=True)
            return f"已{'启用' if enabled else '停用'}内置扩展 {pid}，正在安排平滑重启生效", {"ok": True}, True
        return f"已{'启用' if enabled else '停用'}内置扩展 {pid}（请重启服务生效）", {"ok": True}, True

    def _act_restart(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        pid = clean["plugin_id"]
        record = plugin_store.get_installed(mgr.paths, pid)
        if record is not None:
            if not record.get("enabled"):
                raise ValueError(f"插件 {pid} 当前已停用，请先启用")
            mgr.supervisor.reset_circuit(pid)
            mgr.supervisor.stop_plugin(pid)
            if record.get("runtime_kind") != "declarative":
                try:
                    snap = mgr.supervisor.start_plugin(pid)
                except (KeyError, RuntimeError, plugin_manifest.ManifestError) as exc:
                    raise ValueError(str(exc)) from exc
            else:
                snap = mgr.supervisor.get_managed(pid).snapshot()
            self._bump_change()
            return (
                f"已重启插件 {pid}",
                {"ok": True, "status": snap.get("status", "stopped"), "status_note": str(snap.get("last_error") or "")},
                True,
            )
        hook = self._find_core_hook(mgr, pid)
        if hook is None:
            raise ValueError(f"找不到插件：{pid}")
        if hook.get("visibility") == "internal":
            raise ValueError("系统部署底座不可在网页重启")
        if self.env.state_dir and home_switch.manifest_of(self.env.state_dir) is not None:
            state_dir = Path(self.env.state_dir)
            after_ack(lambda: _schedule_core_hook_restart(state_dir, self.runtime.log), beside=True)
            return f"已安排平滑重启以重载内置扩展 {pid}", {"ok": True}, False
        return f"当前服务未托管，请手动重启服务以重载 {pid}", {"ok": True}, False

    def _act_config_save(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        pid = clean["plugin_id"]
        record = plugin_store.get_installed(mgr.paths, pid)
        if record is None:
            raise ValueError(f"未安装插件：{pid}")
        manifest = plugin_manifest.load_manifest(mgr.paths.plugin_version_dir(pid, str(record["current_version"])))
        _, errors = plugin_schema.validate_config(manifest.configuration(), clean["config"], require_required=True)
        if errors:
            field_errors: dict[str, str] = {}
            for err in errors:
                if ": " in err:
                    path, detail = err.split(": ", 1)
                    field_errors.setdefault(path.strip() or "_", detail.strip())
                else:
                    field_errors.setdefault("_", err)
            return "配置校验未通过", {"ok": False, "field_errors": field_errors, "check_error": errors[0]}, False
        try:
            res = mgr.save_config(pid, clean["config"], run_check=clean["check"])
        except (KeyError, ValueError, plugin_manifest.ManifestError, plugin_secrets.CredentialError) as exc:
            raise ValueError(str(exc)) from exc
        if not res.get("ok"):
            msg = str(res.get("message") or "配置连通性校验未通过")
            return msg, {"ok": False, "check_error": msg}, False
        self._bump_change()
        cleared = list(res.get("cleared_secrets") or ())
        return "配置已保存", {"ok": True, "cleared_secrets": cleared}, True

    def _notify_secret_update(self, mgr: PluginManager, plugin_id: str, manifest: plugin_manifest.Manifest) -> None:
        updated_secrets = plugin_secrets.read_plugin_secrets(mgr.paths, plugin_id) if manifest.secrets else {}
        managed = mgr.supervisor.get_managed(plugin_id)
        managed.log_ring.set_secrets(updated_secrets.values())
        with managed.lock:
            client = managed.client
        if client is not None and client.is_alive and client.initialized:
            try:
                saved_cfg = plugin_store.read_config(mgr.paths, plugin_id)
                client.notify("config.update", {"config": saved_cfg, "secrets": updated_secrets})
            except plugin_rpc.PluginRpcError as exc:
                managed.log_ring.append(f"推送密钥更新失败: {exc}", source="host", level="warn")

    def _act_secret_set(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        pid = clean["plugin_id"]
        name = clean["name"]
        value = clean["value"]
        record = plugin_store.get_installed(mgr.paths, pid)
        if record is None:
            raise ValueError(f"未安装插件：{pid}")
        manifest = plugin_manifest.load_manifest(mgr.paths.plugin_version_dir(pid, str(record["current_version"])))
        declared = {s.key for s in manifest.secrets}
        if declared and name not in declared:
            raise ValueError(f"插件 {pid} 未声明密钥项 {name}")
        try:
            plugin_secrets.write_plugin_secrets(mgr.paths, pid, {name: value})
        except (ValueError, plugin_secrets.CredentialError) as exc:
            raise ValueError(str(exc)) from exc
        self._notify_secret_update(mgr, pid, manifest)
        self._bump_change()
        hint = plugin_secrets.secret_hint(value).lstrip("…")
        data: dict[str, Any] = {"ok": True, "set": True}
        if hint:
            data["hint"] = hint
        return f"已保存密钥 {name}", data, True

    def _act_secret_clear(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        pid = clean["plugin_id"]
        name = clean["name"]
        record = plugin_store.get_installed(mgr.paths, pid)
        if record is None:
            raise ValueError(f"未安装插件：{pid}")
        manifest = plugin_manifest.load_manifest(mgr.paths.plugin_version_dir(pid, str(record["current_version"])))
        try:
            plugin_secrets.clear_plugin_secret_keys(mgr.paths, pid, [name])
        except (ValueError, plugin_secrets.CredentialError) as exc:
            raise ValueError(str(exc)) from exc
        self._notify_secret_update(mgr, pid, manifest)
        self._bump_change()
        return f"已清除密钥 {name}", {"ok": True, "set": False}, True

    # -- auth actions ------------------------------------------------------------------------------------------------------

    def _resolve_connection_id(self, mgr: PluginManager, plugin_id: str, track_id: str) -> str:
        record = plugin_store.get_installed(mgr.paths, plugin_id)
        if record is None:
            raise ValueError(f"未安装插件：{plugin_id}")
        manifest = plugin_manifest.load_manifest(mgr.paths.plugin_version_dir(plugin_id, str(record["current_version"])))
        provider = manifest.auth.connection_provider if manifest.auth is not None else plugin_id
        suffix = track_id or "default"
        return f"{provider}:{suffix}"

    def _act_auth_start(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        pid = clean["plugin_id"]
        cid = self._resolve_connection_id(mgr, pid, clean["track_id"])
        try:
            view = mgr.auth.start(pid, connection_id=cid)
        except (AuthFlowError, plugin_manifest.ManifestError) as exc:
            raise ValueError(str(exc)) from exc
        self._bump_change()
        return "已发起登录流程", _project_auth_challenge(view), True

    def _act_auth_poll(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        pid = clean["plugin_id"]
        sid = clean["session_id"]
        existing = mgr.auth.get_session(sid)
        if existing is None or existing.get("plugin_id") != pid:
            raise ValueError("登录会话不存在或已过期，请重新发起登录")
        try:
            view = mgr.auth.poll(sid)
        except (AuthFlowError, plugin_manifest.ManifestError) as exc:
            raise ValueError(str(exc)) from exc
        challenge = _project_auth_challenge(view)
        terminal = bool(challenge.get("done") or challenge.get("status") in ("expired", "failed", "blocked"))
        if terminal:
            self._bump_change()
        return "已更新登录进度", challenge, terminal

    def _act_auth_submit(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        pid = clean["plugin_id"]
        sid = clean["session_id"]
        existing = mgr.auth.get_session(sid)
        if existing is None or existing.get("plugin_id") != pid:
            raise ValueError("登录会话不存在或已过期，请重新发起登录")
        values: dict[str, Any] = dict(clean["fields"])
        if clean["pin"]:
            values["pin"] = clean["pin"]
        try:
            view = mgr.auth.submit(sid, values)
        except (AuthFlowError, plugin_manifest.ManifestError) as exc:
            raise ValueError(str(exc)) from exc
        challenge = _project_auth_challenge(view)
        self._bump_change()
        return "已提交验证信息", challenge, True

    def _act_auth_logout(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        pid = clean["plugin_id"]
        track_id = clean["track_id"]
        default_cid = self._resolve_connection_id(mgr, pid, track_id)
        owned, _ = plugin_store.connections_for_plugin(mgr.paths, pid)
        if track_id:
            target_cids = [default_cid]
        else:
            target_cids = list(dict.fromkeys([*(str(c["id"]) for c in owned), default_cid]))
        for cid in target_cids:
            managed = mgr.supervisor.get_managed(pid)
            with managed.lock:
                alive = bool(managed.client is not None and managed.client.is_alive and managed.client.initialized)
            if alive:
                try:
                    mgr.supervisor.call(pid, "auth.logout", {"connection_id": cid}, timeout=5.0, allow_disabled=True)
                except Exception as exc:  # noqa: BLE001 - best-effort remote logout; local shred always proceeds
                    managed.log_ring.append(f"通知插件退出登录失败（已继续清理本地凭据）: {exc}", source="host", level="warn")
            plugin_secrets.shred_connection_secrets(mgr.paths, cid)
            plugin_store.set_connection_auth_state(mgr.paths, cid, "signed_out")
        managed = mgr.supervisor.get_managed(pid)
        with managed.lock:
            managed.auth_state = "signed_out"
        self._bump_change()
        return "已退出登录并清除凭据", {"ok": True}, True

    # -- market sync / check updates / auto_upgrade_set --------------------------------------------------------------------

    def _record_market_results(self, results: list[dict[str, Any]]) -> None:
        with self._lock:
            for item in results:
                mid = str(item.get("market_id") or "")
                if not mid:
                    continue
                err = str(item.get("error") or "")
                idx = item.get("index") if isinstance(item.get("index"), dict) else None
                tier = str((idx or {}).get("trust_tier") or "")
                if item.get("ok") and not err:
                    sig = "verified" if tier == "official" else "unsigned"
                elif idx is not None:
                    sig = "verified" if tier == "official" else "unsigned"
                else:
                    sig = "invalid" if err else "missing"
                self._market_status[mid] = {
                    "error": err,
                    "offline_cache": bool(item.get("offline_cache", False)),
                    "signature": sig,
                    "quarantined": False,
                }

    def _act_market_sync(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        try:
            results = plugin_market.refresh_all_markets(mgr.paths, market_id=clean["market_id"])
        except plugin_market.MarketError as exc:
            raise ValueError(str(exc)) from exc
        self._record_market_results(results)
        updates = plugin_market.check_available_updates(mgr.paths)
        upgradable = sum(1 for u in updates.values() if u.get("upgrade_state") in ("available", "needs_permission"))
        self._bump_change()
        ok_count = sum(1 for r in results if r.get("ok"))
        return (
            f"已同步 {ok_count}/{len(results)} 个插件市场",
            {"ok": True, "checked_at": int(time.time()), "upgradable_count": upgradable},
            True,
        )

    def _act_check_updates(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        results = plugin_market.refresh_all_markets(mgr.paths)
        self._record_market_results(results)
        updates = plugin_market.check_available_updates(mgr.paths)
        pid = clean["plugin_id"]
        if pid:
            entry = updates.get(pid) or {}
            upgradable = 1 if entry.get("upgrade_state") in ("available", "needs_permission") else 0
        else:
            upgradable = sum(1 for u in updates.values() if u.get("upgrade_state") in ("available", "needs_permission"))
        self._bump_change()
        return (
            f"检查完成，发现 {upgradable} 个可更新插件",
            {"ok": True, "checked_at": int(time.time()), "upgradable_count": upgradable},
            True,
        )

    def _act_auto_upgrade_set(self, clean: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        mgr = self.manager()
        paths = mgr.paths
        pid = clean["plugin_id"]
        auto_up = clean["auto_upgrade"]
        found = [False]

        def apply(data: dict[str, Any]) -> dict[str, Any]:
            plugins_map = dict(data.get("plugins") or {})
            rec = plugins_map.get(pid)
            if not isinstance(rec, dict):
                return data
            found[0] = True
            plugins_map[pid] = {**rec, "auto_upgrade": auto_up}
            return {**data, "schema_version": int(data.get("schema_version") or 1), "plugins": plugins_map}

        with file_lock(paths.registry_file.with_name("registry.lock")):
            update_json(paths.registry_file, apply, ensure_ascii=False, indent=2)
        if not found[0]:
            raise ValueError(f"未安装插件：{pid}")
        self._bump_change()
        return f"已{'开启' if auto_up else '关闭'} {pid} 的自动更新", {"ok": True}, True
