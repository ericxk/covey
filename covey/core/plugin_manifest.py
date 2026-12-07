"""Parse and validate ``covey-plugin.json`` v1 manifests, capability slots, SemVer ranges and permissions digests.

The host reads a plugin's static manifest without starting any child process or importing plugin code, allowing
compatibility checks, permission previews, upgrade diffing and per-turn static skill/MCP assembly. Standard library only.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from covey.core import plugin_schema

MANIFEST_FILENAME = "covey-plugin.json"
MANIFEST_VERSION = 1
PLUGIN_PROTOCOL_VERSION = 1
MAX_MANIFEST_BYTES = 256 * 1024
MAX_SECRETS = 32
MAX_NAME_CHARS = 40
MAX_DESCRIPTION_CHARS = 200
MAX_RISK_NOTICE_CHARS = 400
MAX_SKILL_DESCRIPTION_BYTES = 1024
MAX_SETTINGS_CHECK_TIMEOUT = 15

# Unified across runtime, channel adapters and web plugin center (2-32 chars).
PLUGIN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,31}$")
HYPHEN_PLUGIN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,31}$")
SEMVER_RE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$")
SECRET_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
HOST_RE = re.compile(r"^(?=.{1,253}$)(?:\*\.)?(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)*[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$")

RUN_STATUSES = (
    "running",
    "stopped",
    "starting",
    "needs_setup",
    "disabled",
    "error",
    "error_paused",
    "incompatible",
)
AUTH_STATES = (
    "none",
    "signed_in",
    "signed_out",
    "pending",
    "expired",
    "error",
    "unknown",
)
RUNTIME_KINDS = ("python_venv", "binary", "node_cli", "core_hook")
ACTIVATION_MODES = ("on_startup", "on_call")
CAPABILITY_SLOTS = ("channel", "connector", "declarative", "core_hook")
AUTH_MODES = ("multi_step", "fields", "none")
AUTH_STEP_KINDS = ("qr", "scanned", "pin", "fields", "external_verify")
RISK_LEVELS = ("low", "medium", "high")
RISK_RANK = {"low": 0, "medium": 1, "high": 2}
WRITE_CONFIRMATIONS = ("none", "confirm_external", "confirm_always")
WRITE_CONFIRM_RANK = {"confirm_always": 2, "confirm_external": 1, "none": 0}
SCOPES_ALLOWED = frozenset({"topic", "butler", "lead"})
DISALLOWED_MCP_COMMANDS = frozenset({
    "sh", "bash", "zsh", "dash", "ksh", "csh", "fish", "curl", "wget", "env",
    "/bin/sh", "/bin/bash", "/usr/bin/env", "/bin/zsh", "/bin/dash",
})

TOP_KEYS = frozenset({
    "manifest_version",
    "id",
    "name",
    "version",
    "description",
    "publisher",
    "homepage",
    "license",
    "official_protocol",
    "risk_notice",
    "engines",
    "runtime",
    "contributes",
    "auth",
    "configuration",
    "secrets",
    "settings_check",
    "permissions",
})
KNOWN_CONTRIBUTES_KEYS = frozenset({"channel", "connector", "declarative", "mcp_servers"})
ENGINES_KEYS = frozenset({"covey", "plugin_protocol"})
RUNTIME_KEYS = frozenset({
    "kind",
    "entry",
    "python_requires",
    "requirements",
    "activation",
    "idle_timeout_seconds",
    "ready_timeout_seconds",
    "rpc_timeout_seconds",
})
AUTH_KEYS = frozenset({"connection_provider", "mode", "supported_steps", "requires_login_after_install"})
SECRET_SPEC_KEYS = frozenset({"key", "title", "description", "managed_by", "required"})
SETTINGS_CHECK_KEYS = frozenset({"enabled", "timeout_seconds"})
PERMISSIONS_KEYS = frozenset({
    "network_hosts",
    "local_data",
    "connections",
    "write_confirmation",
    "risk_level",
    "summary",
})
CHANNEL_KEYS = frozenset({"id", "display_name", "connection_provider", "capabilities", "yields"})
CONNECTOR_KEYS = frozenset({"id", "capabilities", "connection_provider", "read_tools", "write_actions"})
DECLARATIVE_KEYS = frozenset({"skills", "prompts"})
SKILL_SPEC_KEYS = frozenset({"name", "path", "scopes", "description_bytes_max"})
MCP_SERVER_KEYS = frozenset({"id", "transport", "command", "args", "scopes", "eager_hint", "timeout_seconds", "env_keys"})
INDEX_MATCH_FIELDS = (
    "id",
    "version",
    "engines",
    "runtime",
    "contributes",
    "configuration",
    "secrets",
    "permissions",
    "official_protocol",
    "risk_notice",
)


class ManifestError(ValueError):
    """Raised when a plugin manifest fails schema, size or security validation."""

    def __init__(self, field: str, message: str):
        super().__init__(f"{field}: {message}" if field else message)
        self.field = field
        self.detail = message


@dataclass(frozen=True)
class SecretSpec:
    key: str
    title: str
    managed_by: str
    required: bool
    description: str = ""

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "key": self.key,
            "title": self.title,
            "managed_by": self.managed_by,
            "required": self.required,
        }
        if self.description:
            out["description"] = self.description
        return out


@dataclass(frozen=True)
class RuntimeSpec:
    kind: str
    entry: tuple[str, ...]
    activation: str
    python_requires: str = ""
    requirements: str = ""
    idle_timeout_seconds: int = 600
    ready_timeout_seconds: int = 30
    rpc_timeout_seconds: int = 60

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "kind": self.kind,
            "entry": list(self.entry),
            "activation": self.activation,
            "idle_timeout_seconds": self.idle_timeout_seconds,
            "ready_timeout_seconds": self.ready_timeout_seconds,
            "rpc_timeout_seconds": self.rpc_timeout_seconds,
        }
        if self.python_requires:
            out["python_requires"] = self.python_requires
        if self.requirements:
            out["requirements"] = self.requirements
        return out


@dataclass(frozen=True)
class AuthSpec:
    connection_provider: str
    mode: str
    supported_steps: tuple[str, ...]
    requires_login_after_install: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "connection_provider": self.connection_provider,
            "mode": self.mode,
            "supported_steps": list(self.supported_steps),
            "requires_login_after_install": self.requires_login_after_install,
        }


@dataclass(frozen=True)
class SettingsCheckSpec:
    enabled: bool = False
    timeout_seconds: int = 10

    def to_dict(self) -> dict[str, Any]:
        return {"enabled": self.enabled, "timeout_seconds": self.timeout_seconds}


@dataclass(frozen=True)
class PermissionsSpec:
    network_hosts: tuple[str, ...]
    local_data: bool
    connections: tuple[str, ...]
    write_confirmation: str
    risk_level: str
    summary: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "network_hosts": list(self.network_hosts),
            "local_data": self.local_data,
            "connections": list(self.connections),
            "write_confirmation": self.write_confirmation,
            "risk_level": self.risk_level,
            "summary": list(self.summary),
        }


@dataclass(frozen=True)
class Manifest:
    manifest_version: int
    id: str
    name: str
    version: str
    description: str
    publisher: str
    homepage: str
    license: str
    official_protocol: bool
    risk_notice: str
    covey_engine: str
    plugin_protocol: int
    runtime: RuntimeSpec | None
    slots: tuple[str, ...]
    auth: AuthSpec | None
    secrets: tuple[SecretSpec, ...]
    settings_check: SettingsCheckSpec
    permissions: PermissionsSpec
    permissions_digest: str
    warnings: tuple[str, ...]
    raw_json: str

    @property
    def is_declarative_only(self) -> bool:
        return self.runtime is None

    def to_dict(self) -> dict[str, Any]:
        return json.loads(self.raw_json)

    def configuration(self) -> dict[str, Any] | None:
        return self.to_dict().get("configuration")

    def contributes(self) -> dict[str, Any]:
        return self.to_dict().get("contributes", {})


def validate_plugin_id(plugin_id: str) -> bool:
    """Return True when ``plugin_id`` conforms to the unified plugin identifier pattern."""
    return isinstance(plugin_id, str) and bool(PLUGIN_ID_RE.fullmatch(plugin_id))


def parse_semver(text: str) -> tuple[int, int, int, tuple[tuple[int, Any], ...]]:
    """Parse strict SemVer ``MAJOR.MINOR.PATCH[-prerelease]`` (forbidding ``+build``)."""
    if not isinstance(text, str):
        raise ValueError("版本号必须是字符串")
    match = SEMVER_RE.fullmatch(text.strip())
    if not match:
        raise ValueError(f"不符合 SemVer 规范（禁止 +build 元数据）: {text!r}")
    major, minor, patch, pre = match.groups()
    if not pre:
        return (int(major), int(minor), int(patch), ())
    pre_parts: list[tuple[int, Any]] = []
    for part in pre.split("."):
        if part.isdigit():
            pre_parts.append((0, int(part)))
        else:
            pre_parts.append((1, part))
    return (int(major), int(minor), int(patch), tuple(pre_parts))


def compare_semver(left: str, right: str) -> int:
    """Compare two SemVer strings: -1 if left < right, 0 if equal, 1 if left > right."""
    l_maj, l_min, l_pat, l_pre = parse_semver(left)
    r_maj, r_min, r_pat, r_pre = parse_semver(right)
    if (l_maj, l_min, l_pat) != (r_maj, r_min, r_pat):
        return -1 if (l_maj, l_min, l_pat) < (r_maj, r_min, r_pat) else 1
    if not l_pre and not r_pre:
        return 0
    if not l_pre:
        return 1
    if not r_pre:
        return -1
    if l_pre == r_pre:
        return 0
    return -1 if l_pre < r_pre else 1


def _strip_v_and_build(version: str) -> str:
    cleaned = str(version or "").strip()
    if cleaned.startswith("v"):
        cleaned = cleaned[1:]
    if "+" in cleaned:
        cleaned = cleaned.split("+", 1)[0]
    return cleaned


def satisfies_range(version: str, spec: str) -> bool:
    """Evaluate whether ``version`` satisfies a SemVer constraint string (e.g. ``>=1.0.0, <2.0.0`` or ``^1.2.0``)."""
    spec_text = str(spec or "").strip()
    if not spec_text or spec_text == "*":
        return True
    cleaned = _strip_v_and_build(version)
    try:
        parse_semver(cleaned)
    except ValueError:
        return False

    tokens = [tok.strip() for tok in re.split(r"[,\s]+", spec_text) if tok.strip()]
    for token in tokens:
        if token == "*":
            continue
        match = re.fullmatch(r"(>=|<=|==|>|<|=|\^|~)?(.+)", token)
        if not match:
            return False
        op, target_raw = match.groups()
        target = _strip_v_and_build(target_raw)
        try:
            t_maj, t_min, t_pat, _ = parse_semver(target)
        except ValueError:
            return False
        cmp = compare_semver(cleaned, target)
        if op in (None, "=", "=="):
            if cmp != 0:
                return False
        elif op == ">=":
            if cmp < 0:
                return False
        elif op == "<=":
            if cmp > 0:
                return False
        elif op == ">":
            if cmp <= 0:
                return False
        elif op == "<":
            if cmp >= 0:
                return False
        elif op == "^":
            if cmp < 0:
                return False
            upper = f"{t_maj + 1}.0.0" if t_maj > 0 else (f"0.{t_min + 1}.0" if t_min > 0 else f"0.0.{t_pat + 1}")
            if compare_semver(cleaned, upper) >= 0:
                return False
        elif op == "~":
            if cmp < 0:
                return False
            upper = f"{t_maj}.{t_min + 1}.0"
            if compare_semver(cleaned, upper) >= 0:
                return False
    return True


def permissions_digest(permissions: dict[str, Any]) -> str:
    """Compute a stable SHA-256 digest over a normalized plugin ``permissions`` object."""
    normalized = {
        "network_hosts": sorted(set(permissions.get("network_hosts") or ())),
        "local_data": bool(permissions.get("local_data", False)),
        "connections": sorted(set(permissions.get("connections") or ())),
        "write_confirmation": str(permissions.get("write_confirmation", "confirm_always")),
        "risk_level": str(permissions.get("risk_level", "low")),
        "summary": list(permissions.get("summary") or ()),
    }
    encoded = json.dumps(normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def diff_permissions(old_perms: dict[str, Any] | None, new_perms: dict[str, Any]) -> dict[str, Any]:
    """Compare old and new permission blocks and determine whether privileges expanded."""
    if not old_perms:
        return {
            "expanded": False,
            "added_hosts": list(new_perms.get("network_hosts") or ()),
            "added_connections": list(new_perms.get("connections") or ()),
            "local_data_added": bool(new_perms.get("local_data", False)),
            "risk_increased": False,
            "write_confirmation_relaxed": False,
            "added_summary": list(new_perms.get("summary") or ()),
        }
    old_hosts = set(old_perms.get("network_hosts") or ())
    new_hosts = set(new_perms.get("network_hosts") or ())
    added_hosts = sorted(new_hosts - old_hosts)

    old_conns = set(old_perms.get("connections") or ())
    new_conns = set(new_perms.get("connections") or ())
    added_connections = sorted(new_conns - old_conns)

    local_data_added = bool(new_perms.get("local_data", False)) and not bool(old_perms.get("local_data", False))
    risk_increased = RISK_RANK.get(str(new_perms.get("risk_level", "low")), 0) > RISK_RANK.get(
        str(old_perms.get("risk_level", "low")), 0
    )
    write_relaxed = WRITE_CONFIRM_RANK.get(str(new_perms.get("write_confirmation", "confirm_always")), 2) < (
        WRITE_CONFIRM_RANK.get(str(old_perms.get("write_confirmation", "confirm_always")), 2)
    )
    old_summary = set(old_perms.get("summary") or ())
    added_summary = [line for line in (new_perms.get("summary") or ()) if line not in old_summary]
    expanded = bool(added_hosts or added_connections or local_data_added or risk_increased or write_relaxed)
    return {
        "expanded": expanded,
        "added_hosts": added_hosts,
        "added_connections": added_connections,
        "local_data_added": local_data_added,
        "risk_increased": risk_increased,
        "write_confirmation_relaxed": write_relaxed,
        "added_summary": added_summary,
    }


def _check_keys(obj: Any, allowed: frozenset[str], field: str) -> dict[str, Any]:
    if not isinstance(obj, dict):
        raise ManifestError(field, "必须是 JSON 对象")
    unknown = set(obj) - allowed
    if unknown:
        raise ManifestError(field, f"包含未知字段: {', '.join(sorted(unknown))}")
    return obj


def _require_str(obj: dict[str, Any], key: str, max_len: int = 0, allow_empty: bool = False) -> str:
    value = obj.get(key)
    if not isinstance(value, str):
        raise ManifestError(key, "必须是字符串")
    if not allow_empty and not value.strip():
        raise ManifestError(key, "不能为空")
    if max_len and len(value) > max_len:
        raise ManifestError(key, f"长度超过上限 {max_len}")
    return value


def _check_relative_path(raw: str, field: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ManifestError(field, "路径不能为空")
    if raw.startswith("/") or "\\" in raw or "\x00" in raw:
        raise ManifestError(field, f"只允许包内相对路径: {raw!r}")
    parts = Path(raw).parts
    if any(part in ("..", "") for part in parts):
        raise ManifestError(field, f"禁止路径穿越: {raw!r}")
    return raw


def _parse_runtime(raw: Any, allow_core_hook: bool) -> RuntimeSpec | None:
    if raw is None:
        return None
    obj = _check_keys(raw, RUNTIME_KEYS, "runtime")
    kind = obj.get("kind")
    if kind not in RUNTIME_KINDS:
        raise ManifestError("runtime.kind", f"不支持的运行载体: {kind!r}")
    if kind == "core_hook" and not allow_core_hook:
        raise ManifestError("runtime.kind", "远程或外部插件不允许声明 core_hook 运行载体")
    entry = obj.get("entry")
    if not isinstance(entry, list) or not entry or not all(isinstance(part, str) and part.strip() for part in entry):
        raise ManifestError("runtime.entry", "entry 必须是非空字符串数组")
    for idx, part in enumerate(entry):
        if ".." in Path(part).parts:
            raise ManifestError(f"runtime.entry[{idx}]", f"启动参数禁止路径穿越: {part!r}")
    activation = obj.get("activation", "on_call")
    if activation not in ACTIVATION_MODES:
        raise ManifestError("runtime.activation", f"activation 须为 {'/'.join(ACTIVATION_MODES)}")

    requirements = obj.get("requirements", "")
    if requirements:
        _check_relative_path(requirements, "runtime.requirements")
    python_requires = obj.get("python_requires", "")
    if not isinstance(python_requires, str):
        raise ManifestError("runtime.python_requires", "python_requires 必须是字符串")

    idle = obj.get("idle_timeout_seconds", 600)
    ready = obj.get("ready_timeout_seconds", 30)
    rpc = obj.get("rpc_timeout_seconds", 60)
    for name, val, lo, hi in (
        ("idle_timeout_seconds", idle, 30, 86400),
        ("ready_timeout_seconds", ready, 1, 120),
        ("rpc_timeout_seconds", rpc, 1, 300),
    ):
        if isinstance(val, bool) or not isinstance(val, int) or not (lo <= val <= hi):
            raise ManifestError(f"runtime.{name}", f"须为 {lo}..{hi} 之间的整数")

    return RuntimeSpec(
        kind=kind,
        entry=tuple(entry),
        activation=activation,
        python_requires=python_requires,
        requirements=requirements,
        idle_timeout_seconds=idle,
        ready_timeout_seconds=ready,
        rpc_timeout_seconds=rpc,
    )


def _validate_mcp_server(entry: Any, idx: int) -> None:
    path = f"contributes.mcp_servers[{idx}]"
    obj = _check_keys(entry, MCP_SERVER_KEYS, path)
    sid = obj.get("id")
    if not isinstance(sid, str) or not PLUGIN_ID_RE.fullmatch(sid):
        raise ManifestError(f"{path}.id", f"MCP Server ID 不合法: {sid!r}")
    if obj.get("transport", "stdio") != "stdio":
        raise ManifestError(f"{path}.transport", "目前仅支持 stdio 传输")
    cmd = obj.get("command")
    if not isinstance(cmd, str) or not cmd.strip():
        raise ManifestError(f"{path}.command", "command 不能为空")
    base_cmd = Path(cmd).name if not cmd.startswith("${") else cmd
    if cmd in DISALLOWED_MCP_COMMANDS or base_cmd in DISALLOWED_MCP_COMMANDS:
        raise ManifestError(f"{path}.command", f"禁止直接使用裸 shell 或下载器命令: {cmd!r}")
    if not cmd.startswith(("${plugin_venv}/", "${plugin_dir}/")):
        _check_relative_path(cmd, f"{path}.command")
    args = obj.get("args", [])
    if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
        raise ManifestError(f"{path}.args", "args 必须是字符串列表")
    scopes = obj.get("scopes", ["topic"])
    if not isinstance(scopes, list) or not scopes or any(s not in SCOPES_ALLOWED for s in scopes):
        raise ManifestError(f"{path}.scopes", f"scopes 只允许 {sorted(SCOPES_ALLOWED)}")
    eager_hint = obj.get("eager_hint", "lazy")
    if eager_hint not in ("lazy", "eager"):
        raise ManifestError(f"{path}.eager_hint", "eager_hint 须为 lazy 或 eager")
    timeout = obj.get("timeout_seconds", 60)
    if isinstance(timeout, bool) or not isinstance(timeout, int) or not (1 <= timeout <= 300):
        raise ManifestError(f"{path}.timeout_seconds", "timeout_seconds 须为 1..300 的整数")
    env_keys = obj.get("env_keys", [])
    if not isinstance(env_keys, list) or not all(isinstance(k, str) and k.strip() for k in env_keys):
        raise ManifestError(f"{path}.env_keys", "env_keys 必须是字符串列表")


def _parse_contributes(raw: Any, runtime: RuntimeSpec | None, warnings: list[str]) -> tuple[str, ...]:
    if not isinstance(raw, dict):
        raise ManifestError("contributes", "contributes 必须是 JSON 对象")
    slots: list[str] = []
    for key in raw:
        if key not in KNOWN_CONTRIBUTES_KEYS:
            warnings.append(f"忽略未知扩展点 contributes.{key}（可能需要更新 Covey 版本）")

    if "channel" in raw and raw["channel"] is not None:
        ch = _check_keys(raw["channel"], CHANNEL_KEYS, "contributes.channel")
        if runtime is None:
            raise ManifestError("contributes.channel", "声明 channel 能力槽必须提供 runtime")
        if not isinstance(ch.get("id"), str) or not PLUGIN_ID_RE.fullmatch(ch["id"]):
            raise ManifestError("contributes.channel.id", "channel.id 不合法")
        if not isinstance(ch.get("display_name"), str) or not ch["display_name"].strip():
            raise ManifestError("contributes.channel.display_name", "channel.display_name 不能为空")
        if "capabilities" in ch and not isinstance(ch["capabilities"], dict):
            raise ManifestError("contributes.channel.capabilities", "capabilities 必须是对象")
        if "yields" in ch and (not isinstance(ch["yields"], list) or not all(isinstance(y, str) for y in ch["yields"])):
            raise ManifestError("contributes.channel.yields", "yields 必须是字符串列表")
        slots.append("channel")

    if "connector" in raw and raw["connector"] is not None:
        conn = _check_keys(raw["connector"], CONNECTOR_KEYS, "contributes.connector")
        if runtime is None:
            raise ManifestError("contributes.connector", "声明 connector 能力槽必须提供 runtime")
        if not isinstance(conn.get("id"), str) or not PLUGIN_ID_RE.fullmatch(conn["id"]):
            raise ManifestError("contributes.connector.id", "connector.id 不合法")
        caps = conn.get("capabilities")
        if not isinstance(caps, list) or not caps or not all(isinstance(c, str) for c in caps):
            raise ManifestError("contributes.connector.capabilities", "connector.capabilities 必须是非空字符串数组")
        allowed_caps = {"status", "auth", "inbox", "read_tools", "write_actions"}
        bad_caps = set(caps) - allowed_caps
        if bad_caps:
            raise ManifestError("contributes.connector.capabilities", f"未知 connector 子能力: {', '.join(sorted(bad_caps))}")
        slots.append("connector")

    if "declarative" in raw and raw["declarative"] is not None:
        decl = _check_keys(raw["declarative"], DECLARATIVE_KEYS, "contributes.declarative")
        skills = decl.get("skills", [])
        if not isinstance(skills, list):
            raise ManifestError("contributes.declarative.skills", "skills 必须是数组")
        for idx, item in enumerate(skills):
            spath = f"contributes.declarative.skills[{idx}]"
            sobj = _check_keys(item, SKILL_SPEC_KEYS, spath)
            if not isinstance(sobj.get("name"), str) or not PLUGIN_ID_RE.fullmatch(sobj["name"]):
                raise ManifestError(f"{spath}.name", "skill 名称不合法")
            _check_relative_path(sobj.get("path", ""), f"{spath}.path")
            scopes = sobj.get("scopes", ["topic"])
            if not isinstance(scopes, list) or not scopes or any(s not in SCOPES_ALLOWED for s in scopes):
                raise ManifestError(f"{spath}.scopes", f"scopes 只允许 {sorted(SCOPES_ALLOWED)}")
            desc_max = sobj.get("description_bytes_max", MAX_SKILL_DESCRIPTION_BYTES)
            if isinstance(desc_max, bool) or not isinstance(desc_max, int) or not (1 <= desc_max <= MAX_SKILL_DESCRIPTION_BYTES):
                raise ManifestError(f"{spath}.description_bytes_max", f"须为 1..{MAX_SKILL_DESCRIPTION_BYTES} 整数")
        prompts = decl.get("prompts", [])
        if not isinstance(prompts, list):
            raise ManifestError("contributes.declarative.prompts", "prompts 必须是数组")
        if skills or prompts or runtime is None:
            slots.append("declarative")

    if "mcp_servers" in raw and raw["mcp_servers"] is not None:
        servers = raw["mcp_servers"]
        if not isinstance(servers, list):
            raise ManifestError("contributes.mcp_servers", "mcp_servers 必须是数组")
        for idx, entry in enumerate(servers):
            _validate_mcp_server(entry, idx)

    if runtime is not None and runtime.kind == "core_hook" and "core_hook" not in slots:
        slots.append("core_hook")
    if not slots:
        if runtime is None:
            slots.append("declarative")
        else:
            raise ManifestError("contributes", "至少需要声明一个能力槽（channel/connector/declarative）")
    return tuple(slots)


def _parse_auth(raw: Any) -> AuthSpec | None:
    if raw is None:
        return None
    obj = _check_keys(raw, AUTH_KEYS, "auth")
    provider = _require_str(obj, "connection_provider", max_len=64)
    mode = obj.get("mode", "multi_step")
    if mode not in AUTH_MODES:
        raise ManifestError("auth.mode", f"mode 须为 {'/'.join(AUTH_MODES)}")
    steps = obj.get("supported_steps", [])
    if not isinstance(steps, list) or not all(isinstance(s, str) for s in steps):
        raise ManifestError("auth.supported_steps", "supported_steps 必须是字符串列表")
    bad_steps = [s for s in steps if s not in AUTH_STEP_KINDS]
    if bad_steps:
        raise ManifestError("auth.supported_steps", f"不支持的登录步骤（数字验证码统一为 pin）: {', '.join(bad_steps)}")
    req_login = obj.get("requires_login_after_install", False)
    if not isinstance(req_login, bool):
        raise ManifestError("auth.requires_login_after_install", "必须是布尔值")
    return AuthSpec(
        connection_provider=provider,
        mode=mode,
        supported_steps=tuple(steps),
        requires_login_after_install=req_login,
    )


def _parse_secrets(raw: Any) -> tuple[SecretSpec, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ManifestError("secrets", "secrets 必须是数组")
    if len(raw) > MAX_SECRETS:
        raise ManifestError("secrets", f"密钥项数量超过上限 {MAX_SECRETS}")
    seen: set[str] = set()
    specs: list[SecretSpec] = []
    for idx, entry in enumerate(raw):
        path = f"secrets[{idx}]"
        obj = _check_keys(entry, SECRET_SPEC_KEYS, path)
        key = obj.get("key")
        if not isinstance(key, str) or not SECRET_KEY_RE.fullmatch(key):
            raise ManifestError(f"{path}.key", f"密钥名不合法: {key!r}")
        if key in seen:
            raise ManifestError(f"{path}.key", f"密钥名重复: {key!r}")
        seen.add(key)
        title = obj.get("title")
        if not isinstance(title, str) or not title.strip() or len(title) > 60:
            raise ManifestError(f"{path}.title", "title 必须是 1..60 字字符串")
        managed_by = obj.get("managed_by", "user")
        if managed_by not in ("user", "auth"):
            raise ManifestError(f"{path}.managed_by", "managed_by 须为 user 或 auth")
        required = obj.get("required", False)
        if not isinstance(required, bool):
            raise ManifestError(f"{path}.required", "required 必须是布尔值")
        desc = obj.get("description", "")
        if not isinstance(desc, str) or len(desc) > 200:
            raise ManifestError(f"{path}.description", "description 必须是 200 字以内字符串")
        specs.append(SecretSpec(key=key, title=title, managed_by=managed_by, required=required, description=desc))
    return tuple(specs)


def _parse_settings_check(raw: Any) -> SettingsCheckSpec:
    if raw is None:
        return SettingsCheckSpec()
    obj = _check_keys(raw, SETTINGS_CHECK_KEYS, "settings_check")
    enabled = obj.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ManifestError("settings_check.enabled", "enabled 必须是布尔值")
    timeout = obj.get("timeout_seconds", 10)
    if isinstance(timeout, bool) or not isinstance(timeout, int) or not (1 <= timeout <= MAX_SETTINGS_CHECK_TIMEOUT):
        raise ManifestError("settings_check.timeout_seconds", f"timeout_seconds 须为 1..{MAX_SETTINGS_CHECK_TIMEOUT} 整数")
    return SettingsCheckSpec(enabled=enabled, timeout_seconds=timeout)


def _parse_permissions(raw: Any) -> PermissionsSpec:
    obj = _check_keys(raw, PERMISSIONS_KEYS, "permissions")
    hosts = obj.get("network_hosts", [])
    if not isinstance(hosts, list) or not all(isinstance(h, str) and HOST_RE.fullmatch(h) for h in hosts):
        raise ManifestError("permissions.network_hosts", "network_hosts 必须是纯域名列表（不含协议或路径）")
    local_data = obj.get("local_data", False)
    if not isinstance(local_data, bool):
        raise ManifestError("permissions.local_data", "local_data 必须是布尔值")
    conns = obj.get("connections", [])
    if not isinstance(conns, list) or not all(isinstance(c, str) and c.strip() for c in conns):
        raise ManifestError("permissions.connections", "connections 必须是非空字符串列表")
    write_conf = obj.get("write_confirmation", "confirm_always")
    if write_conf not in WRITE_CONFIRMATIONS:
        raise ManifestError("permissions.write_confirmation", f"write_confirmation 须为 {'/'.join(WRITE_CONFIRMATIONS)}")
    risk_level = obj.get("risk_level", "low")
    if risk_level not in RISK_LEVELS:
        raise ManifestError("permissions.risk_level", f"risk_level 须为 {'/'.join(RISK_LEVELS)}")
    summary = obj.get("summary")
    if not isinstance(summary, list) or not summary or not all(isinstance(s, str) and s.strip() for s in summary):
        raise ManifestError("permissions.summary", "summary 必须是非空白话说明列表")
    return PermissionsSpec(
        network_hosts=tuple(hosts),
        local_data=local_data,
        connections=tuple(conns),
        write_confirmation=write_conf,
        risk_level=risk_level,
        summary=tuple(summary),
    )


def parse_manifest_dict(data: Any, allow_core_hook: bool = False) -> Manifest:
    """Validate a decoded ``covey-plugin.json`` dictionary and return an immutable ``Manifest``."""
    obj = _check_keys(data, TOP_KEYS, "manifest")
    if obj.get("manifest_version") != MANIFEST_VERSION or isinstance(obj.get("manifest_version"), bool):
        raise ManifestError("manifest_version", f"manifest_version 必须固定为整数 {MANIFEST_VERSION}")

    plugin_id = obj.get("id")
    if not validate_plugin_id(plugin_id):
        raise ManifestError("id", "插件 id 须匹配 ^[a-z0-9][a-z0-9_-]{1,31}$（2–32 位）")
    warnings: list[str] = []
    runtime = _parse_runtime(obj.get("runtime"), allow_core_hook=allow_core_hook)
    if "_" in plugin_id and (runtime is None or runtime.kind != "core_hook"):
        warnings.append(f"插件 id {plugin_id!r} 建议使用连字符而非下划线")

    name = _require_str(obj, "name", max_len=MAX_NAME_CHARS)
    version = _require_str(obj, "version", max_len=64)
    try:
        parse_semver(version)
    except ValueError as exc:
        raise ManifestError("version", str(exc)) from exc
    description = _require_str(obj, "description", max_len=MAX_DESCRIPTION_CHARS)
    publisher = _require_str(obj, "publisher", max_len=80)
    homepage = _require_str(obj, "homepage", max_len=300, allow_empty=True)
    if homepage:
        parts = urlsplit(homepage)
        if parts.scheme != "https" or not parts.netloc:
            raise ManifestError("homepage", "homepage 仅允许 https:// 链接或空字符串")
    license_id = _require_str(obj, "license", max_len=80)

    official = obj.get("official_protocol")
    if not isinstance(official, bool):
        raise ManifestError("official_protocol", "official_protocol 必须是布尔值")
    risk_notice = obj.get("risk_notice", "")
    if not isinstance(risk_notice, str) or len(risk_notice) > MAX_RISK_NOTICE_CHARS:
        raise ManifestError("risk_notice", f"risk_notice 必须是 {MAX_RISK_NOTICE_CHARS} 字以内字符串")
    if not official and not risk_notice.strip():
        raise ManifestError("risk_notice", "非官方协议插件（official_protocol=false）必须填写 risk_notice 风险说明")

    engines = _check_keys(obj.get("engines"), ENGINES_KEYS, "engines")
    covey_engine = engines.get("covey")
    if not isinstance(covey_engine, str) or not covey_engine.strip():
        raise ManifestError("engines.covey", "engines.covey 不能为空")
    protocol = engines.get("plugin_protocol")
    if isinstance(protocol, bool) or not isinstance(protocol, int):
        raise ManifestError("engines.plugin_protocol", "engines.plugin_protocol 必须是整数")

    slots = _parse_contributes(obj.get("contributes"), runtime, warnings)
    auth = _parse_auth(obj.get("auth"))
    secrets = _parse_secrets(obj.get("secrets"))
    secret_keys = tuple(item.key for item in secrets)
    if obj.get("configuration") is not None:
        try:
            plugin_schema.validate_schema(obj["configuration"], secret_keys=secret_keys)
        except plugin_schema.SchemaError as exc:
            raise ManifestError(exc.path, exc.detail) from exc
    settings_check = _parse_settings_check(obj.get("settings_check"))
    permissions = _parse_permissions(obj.get("permissions"))
    digest = permissions_digest(permissions.to_dict())

    raw_json = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return Manifest(
        manifest_version=MANIFEST_VERSION,
        id=plugin_id,
        name=name,
        version=version,
        description=description,
        publisher=publisher,
        homepage=homepage,
        license=license_id,
        official_protocol=official,
        risk_notice=risk_notice,
        covey_engine=covey_engine,
        plugin_protocol=protocol,
        runtime=runtime,
        slots=slots,
        auth=auth,
        secrets=secrets,
        settings_check=settings_check,
        permissions=permissions,
        permissions_digest=digest,
        warnings=tuple(warnings),
        raw_json=raw_json,
    )


def parse_manifest_bytes(raw: bytes, allow_core_hook: bool = False) -> Manifest:
    """Validate raw UTF-8 bytes of ``covey-plugin.json`` (<= 256 KiB, no UTF-8 BOM)."""
    if len(raw) > MAX_MANIFEST_BYTES:
        raise ManifestError("manifest", f"清单文件超过上限 {MAX_MANIFEST_BYTES} 字节")
    if raw.startswith(b"\xef\xbb\xbf"):
        raise ManifestError("manifest", "清单文件禁止包含 UTF-8 BOM")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ManifestError("manifest", f"清单 JSON 解析失败: {exc}") from exc
    return parse_manifest_dict(data, allow_core_hook=allow_core_hook)


def load_manifest(path: Path, allow_core_hook: bool = False) -> Manifest:
    """Read and validate ``covey-plugin.json`` from a file path or plugin root directory."""
    target = Path(path)
    if target.is_dir():
        target = target / MANIFEST_FILENAME
    try:
        raw = target.read_bytes()
    except OSError as exc:
        raise ManifestError("manifest", f"读取清单失败（{target.name}）: {exc}") from exc
    return parse_manifest_bytes(raw, allow_core_hook=allow_core_hook)


def check_compatibility(manifest: Manifest, covey_version: str = "1.0.0") -> list[str]:
    """Return compatibility blockers for ``manifest`` on this host, empty list when compatible."""
    issues: list[str] = []
    if manifest.plugin_protocol != PLUGIN_PROTOCOL_VERSION:
        issues.append(
            f"插件协议版本不兼容：需要 plugin_protocol={manifest.plugin_protocol}，当前宿主支持 {PLUGIN_PROTOCOL_VERSION}"
        )
    if not satisfies_range(covey_version, manifest.covey_engine):
        issues.append(f"宿主版本不兼容：插件要求 covey {manifest.covey_engine}，当前为 {covey_version}")
    return issues


def manifest_matches_index(pkg_manifest: Manifest, index_manifest: Manifest) -> list[str]:
    """Compare security-critical fields between an unpacked package manifest and the market index entry."""
    pkg_dict = pkg_manifest.to_dict()
    idx_dict = index_manifest.to_dict()
    mismatches: list[str] = []
    for key in INDEX_MATCH_FIELDS:
        pkg_val = json.dumps(pkg_dict.get(key), ensure_ascii=False, sort_keys=True)
        idx_val = json.dumps(idx_dict.get(key), ensure_ascii=False, sort_keys=True)
        if pkg_val != idx_val:
            mismatches.append(f"字段 {key} 与市场索引声明不一致")
    return mismatches
