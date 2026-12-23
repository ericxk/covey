"""Pure-stdlib per-turn static plugin skill and stdio MCP injector with multi-Harness budget guards.

Reads installed enabled plugins via ``PluginStaticView`` (zero child process spawns, safe inside
``task_runner=True``) and ``<COVEY_DATA_HOME>/plugins/active-skills/``, expands ``${plugin_dir}`` /
``${plugin_venv}`` to absolute paths, blocks bare shell commands statically, gates restricted turns
(``CONSULT`` / ``PROXY`` / ``READ``) and filters entries by turn scope (``topic`` / ``butler`` / ``lead``).

A plugin skill is on demand by default: the turn gets one line that names it and points to the plugin index
(``active-skills/INDEX.md``, core/plugin_store.py ``rebuild_active_skills``: one line of what each does and where its
SKILL.md is), so the skills of every plugin installed do not fill each turn's skill list (Antigravity's budget is shared
with its MCP tools). It is mounted (the Antigravity home of the turn, the workspace's ``.skills/_covey_plugins/``, else
named by its path) only when its plugin is marked resident (``skills_resident`` in the registry) or the turn's 专项 or
repositories allow it (core/skill_scope.py); one they deny the turn does not get at all.
Standard library only.
"""
from __future__ import annotations

import copy
import dataclasses
import hashlib
import json
import logging
import os
import re
import shutil
import sys
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from covey.core import mcp_tap, paths as covey_paths, plugin_cache, plugin_manifest, plugin_store, skill_scope
from covey.core.browser_client import MCP_SERVER as BROWSER_SERVER
from covey.core.butler import MCP_SERVER
from covey.core.file_lock import file_lock
from covey.core.state import read_object
from covey.core.tool_limits_map import CONSULT, LEAD, PROXY, READ, limit as tool_limit

LOG = logging.getLogger(__name__)

# Antigravity budget cap for all plugin MCP tools combined on an ordinary topic turn (leaves 7 KB buffer).
PLUGIN_EAGER_BYTES = 8000
# Warning threshold for a single plugin MCP server's total tool description + schema bytes.
PLUGIN_TOOLS_WARN_BYTES = 4000
# Hard cap on concurrent panel-bound MCP servers injected into a single topic turn.
MAX_CONCURRENT_PANEL_MCPS = 2
# Optional per-turn panel policy option key (allow / deny lists).
PANEL_POLICY_OPTION = "panel_policy"
# Core Bridge MCP server names that always precede plugin MCP servers and keep priority, in their order: the butler's and
# a lead's tools, the devices' reading tools, a topic's browser tools (core/browser_client.py).
CORE_ORDER = (MCP_SERVER, "bridge_workspace", BROWSER_SERVER)
CORE_MCP_SERVERS = frozenset(CORE_ORDER)
# Tool limits where plugin MCP and skill injection are strictly blocked.
BLOCKED_TOOL_LIMITS = frozenset({CONSULT, PROXY, READ})

SCOPE_TOPIC = "topic"
SCOPE_BUTLER = "butler"
SCOPE_LEAD = "lead"
VALID_SCOPES = frozenset({SCOPE_TOPIC, SCOPE_BUTLER, SCOPE_LEAD})
# Coordinator roles (butler and project lead) only triage and dispatch work; never inject plugin skills into them.
COORDINATOR_SCOPES = frozenset({SCOPE_BUTLER, SCOPE_LEAD})

# Subdirectory under a workspace's ``.skills/`` reserved for managed plugin skill symlinks.
PLUGIN_SKILLS_SUBDIR = "_covey_plugins"

# Keys written into ``ctx.options`` for downstream Harness adapters.
MCP_META_OPTION = "plugin_mcp_meta"
SKILLS_DIR_OPTION = "plugin_skills_dir"
SKILLS_OPTION = "plugin_skills"
TURN_SCOPE_OPTION = "plugin_turn_scope"

# Matches strict Harness MCP server name validation ([A-Za-z0-9_-]{1,32}).
SERVER_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_PLACEHOLDER_RE = re.compile(r"\$\{[^}]+\}")
_DISALLOWED_BASENAMES = frozenset({
    "sh", "bash", "zsh", "dash", "ksh", "csh", "fish", "curl", "wget", "env",
})
_UNHEALTHY_AUTH_STATES = frozenset({"expired", "error"})
_SYSTEM_HOME_ROOTS = frozenset({"/", "/root", "/tmp", "/var/tmp", "/dev/shm", "/usr", "/etc", "/bin"})


class PluginStaticView:
    """Zero-process read-only view of installed plugins and ``active-skills/`` for ``task_runner=True``."""

    def __init__(self, paths: plugin_store.PluginPaths):
        self.paths = paths

    def enabled_entries(self) -> list[tuple[dict[str, Any], Path, plugin_manifest.Manifest]]:
        """Return ``(registry_record, resolved_version_dir, manifest)`` for every enabled v1 plugin. Read at every turn's start:
        built again only when a plugin file changed (core/plugin_cache.py), each record handed out as a copy."""
        kept = plugin_cache.kept(("enabled_entries", self.paths), self._enabled_entries)
        return [(copy.deepcopy(record), version_dir, manifest) for record, version_dir, manifest in kept]

    def _enabled_entries(self) -> tuple[tuple[dict[str, Any], Path, plugin_manifest.Manifest], ...]:
        out: list[tuple[dict[str, Any], Path, plugin_manifest.Manifest]] = []
        for plugin_id, record in sorted(plugin_store.read_registry(self.paths).items()):
            if not isinstance(record, dict) or not record.get("enabled"):
                continue
            version = str(record.get("current_version", "")).strip()
            if not version:
                continue
            version_dir = self.paths.plugin_version_dir(plugin_id, version).resolve()
            try:
                manifest = plugin_store.installed_manifest(version_dir)
            except plugin_manifest.ManifestError as exc:
                LOG.warning("skipping unreadable manifest for %s: %s", plugin_id, exc)
                continue
            if manifest is not None:
                out.append((record, version_dir, manifest))
        return tuple(out)

    def enabled_manifests(self) -> list[plugin_manifest.Manifest]:
        """Load static ``covey-plugin.json`` manifests for all enabled plugins without spawning any process."""
        return [manifest for _, _, manifest in self.enabled_entries()]

    def runtime_snapshots(self) -> dict[str, dict[str, Any]]:
        """Read persisted per-plugin runtime snapshots from ``runtime.json`` (read-only, no subprocesses)."""
        data = read_object(self.paths.runtime_file)
        plugins = data.get("plugins")
        if not isinstance(plugins, dict):
            return {}
        return {str(pid): dict(row) for pid, row in plugins.items() if isinstance(row, dict)}

    def active_skills_dir(self) -> Path:
        return self.paths.active_skills_dir

    def health_snapshot(self) -> dict[str, dict[str, Any]]:
        """Read-only empty health snapshot before ``PluginManager`` starts (or inside ``task_runner=True``)."""
        return {}


@dataclass(frozen=True)
class PluginSkillEntry:
    plugin_id: str
    name: str
    link_name: str
    source_dir: Path
    active_link: Path
    scopes: tuple[str, ...]
    description_bytes: int
    # Its plugin is marked resident (core/plugin_store.py RESIDENT_KEY): every topic's turn has it mounted.
    resident: bool = False

    def option_dict(self) -> dict[str, Any]:
        return {
            "plugin_id": self.plugin_id,
            "name": self.name,
            "link": self.link_name,
            "path": str(self.source_dir),
            "active_link": str(self.active_link),
            "scopes": list(self.scopes),
        }


@dataclass(frozen=True)
class PluginMcpEntry:
    name: str
    plugin_id: str
    server_id: str
    command: str
    args: tuple[str, ...]
    env: tuple[tuple[str, str], ...]
    scopes: tuple[str, ...]
    eager_hint: str
    timeout_seconds: int
    healthy: bool
    runtime_status: str
    panel_ids: tuple[str, ...] = ()
    mount_mode: str = "always"
    tapped: bool = False
    hidden_tools: tuple[str, ...] = ()
    last_active_at: float = 0.0

    def env_dict(self) -> dict[str, str]:
        return dict(self.env)

    def mcp_config_entry(self) -> dict[str, Any]:
        """Standard 3-key stdio MCP server entry accepted by strict Harness schemas."""
        return {
            "command": self.command,
            "args": list(self.args),
            "env": dict(self.env),
        }

    def meta_entry(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "plugin_id": self.plugin_id,
            "server_id": self.server_id,
            "eager_hint": self.eager_hint,
            "timeout_seconds": self.timeout_seconds,
            "healthy": self.healthy,
            "runtime_status": self.runtime_status,
        }
        if self.panel_ids:
            out["panel_ids"] = list(self.panel_ids)
        if self.tapped:
            out["tapped"] = True
        if self.mount_mode != "always":
            out["mount_mode"] = self.mount_mode
        return out


@dataclass(frozen=True)
class TurnPluginBundle:
    scope: str
    tool_limit: str
    mcp_blocked: bool
    skills_blocked: bool
    active_skills_dir: Path | None
    skills: tuple[PluginSkillEntry, ...]  # Mounted: resident, or allowed by the turn's 专项 or repositories.
    mcp_servers: tuple[PluginMcpEntry, ...]
    warnings: tuple[str, ...]
    on_demand: tuple[PluginSkillEntry, ...] = ()  # Named in one line that points to ``index``.
    index: Path | None = None  # The plugin index; None when there is none yet: the on-demand ones are named by path.
    withheld: tuple[str, ...] = ()  # The names of those the turn's 专项 or repositories deny.
    # A topic turn's: every resident skill of the topics, whatever the turn's 专项 or repositories say. What the workspace's
    # shared ``.skills/_covey_plugins/`` holds (``sync_workspace_plugin_skills``): the same for every topic's turn.
    shared: tuple[PluginSkillEntry, ...] = ()
    panels_index: Path | None = None  # active-panels/INDEX.md when ordinary topic turns have enabled panels.
    available_panels: tuple[str, ...] = ()


def resolve_turn_scope(ctx, is_butler: bool = False, is_lead: bool = False) -> str:
    """Resolve the plugin scope (``topic``, ``butler`` or ``lead``) for a turn."""
    if is_lead or tool_limit(ctx) == LEAD:
        return SCOPE_LEAD
    if is_butler:
        return SCOPE_BUTLER
    return SCOPE_TOPIC


def is_plugin_healthy(
    record: Mapping[str, Any],
    manifest: plugin_manifest.Manifest,
    runtime_entry: Mapping[str, Any] | None,
) -> tuple[bool, str]:
    """Check whether a plugin's runtime state is healthy enough for fail-closed MCP mounting."""
    if not record.get("enabled", False):
        return False, "disabled"
    rt_spec = manifest.runtime
    activation = rt_spec.activation if rt_spec is not None else "declarative"
    if isinstance(runtime_entry, Mapping) and runtime_entry:
        if bool(runtime_entry.get("circuit_open", False)):
            return False, "error_paused"
        auth_state = str(runtime_entry.get("auth_state", ""))
        if auth_state in _UNHEALTHY_AUTH_STATES:
            return False, f"auth_{auth_state}"
        status = str(runtime_entry.get("status", "")).strip()
        if status in ("running", "ready"):
            return True, status
        if status == "stopped" and activation in ("on_call", "declarative"):
            return True, "stopped"
        return False, status or "unhealthy"
    if rt_spec is None:
        return True, "declarative"
    if activation == "on_call":
        return True, "stopped"
    return False, "stopped"


def _resolve_venv_dir(paths: plugin_store.PluginPaths, plugin_id: str, record: Mapping[str, Any]) -> Path | None:
    venv_name = str(record.get("venv_name", "")).strip()
    if not venv_name or "/" in venv_name or "\\" in venv_name or ".." in Path(venv_name).parts:
        return None
    install_root = paths.plugin_install_root(plugin_id).resolve()
    candidate = (install_root / venv_name).resolve()
    if not candidate.is_relative_to(install_root) or not candidate.is_dir():
        return None
    return candidate


def _check_no_shell_command(raw_command: str, expanded_command: str) -> str:
    for candidate in (raw_command, expanded_command):
        if candidate in plugin_manifest.DISALLOWED_MCP_COMMANDS:
            return f"禁止裸 shell 或下载器命令: {raw_command!r}"
        base = Path(candidate).name.lower()
        if base in _DISALLOWED_BASENAMES:
            return f"禁止裸 shell 或下载器命令: {raw_command!r}"
    return ""


def _expand_scoped_path(template: str, prefix: str, base_dir: Path, preserve_symlink: bool) -> tuple[str, str]:
    rel = template[len(prefix):]
    if not rel or "\x00" in rel or "\\" in rel or rel.startswith("/"):
        return "", f"非法路径模板: {template!r}"
    if any(part == ".." for part in Path(rel).parts):
        return "", f"禁止路径穿越: {template!r}"
    joined = Path(os.path.normpath(str(base_dir / rel)))
    base_norm = Path(os.path.normpath(str(base_dir)))
    if not joined.is_relative_to(base_norm):
        return "", f"路径越出插件目录: {template!r}"
    if not preserve_symlink:
        resolved = joined.resolve()
        if not resolved.is_relative_to(base_dir.resolve()):
            return "", f"符号链接越出插件目录: {template!r}"
        return str(resolved), ""
    return str(joined), ""


def validate_and_expand_mcp_command(
    raw_command: str,
    version_dir: Path,
    venv_dir: Path | None,
) -> tuple[str, str]:
    """Expand ``${plugin_dir}``/``${plugin_venv}`` to an absolute path and statically block bare shell commands."""
    if not isinstance(raw_command, str) or not raw_command.strip() or "\x00" in raw_command:
        return "", "MCP command 不能为空或包含空字节"
    cmd = raw_command.strip()
    shell_err = _check_no_shell_command(cmd, cmd)
    if shell_err:
        return "", shell_err

    if cmd.startswith("${plugin_venv}/"):
        if venv_dir is None:
            return "", "插件未准备独立 venv，无法展开 ${plugin_venv}"
        # Keep the venv interpreter symlink path intact so Python detects its virtual environment from argv[0].
        expanded, err = _expand_scoped_path(cmd, "${plugin_venv}/", venv_dir, preserve_symlink=True)
    elif cmd.startswith("${plugin_dir}/"):
        expanded, err = _expand_scoped_path(cmd, "${plugin_dir}/", version_dir, preserve_symlink=False)
    elif cmd.startswith("/"):
        return "", f"禁止直接声明插件目录外的绝对命令: {cmd!r}"
    elif _PLACEHOLDER_RE.search(cmd):
        return "", f"包含未受支持的占位符: {cmd!r}"
    else:
        expanded, err = _expand_scoped_path(f"${{plugin_dir}}/{cmd}", "${plugin_dir}/", version_dir, preserve_symlink=False)

    if err:
        return "", err
    if _PLACEHOLDER_RE.search(expanded):
        return "", f"存在未展开占位符: {cmd!r}"
    shell_err = _check_no_shell_command(cmd, expanded)
    if shell_err:
        return "", shell_err
    if not os.path.isabs(expanded) or not os.path.isfile(expanded):
        return "", f"MCP 可执行文件不存在: {expanded}"
    return expanded, ""


def expand_mcp_args(
    raw_args: list[str],
    version_dir: Path,
    venv_dir: Path | None,
) -> tuple[tuple[str, ...], str]:
    """Expand ``${plugin_dir}`` and ``${plugin_venv}`` inside MCP server argv entries safely."""
    expanded_args: list[str] = []
    for raw in raw_args:
        if not isinstance(raw, str) or "\x00" in raw:
            return (), "MCP args 包含非法参数"
        if raw.startswith("${plugin_venv}/"):
            if venv_dir is None:
                return (), "插件未准备独立 venv，无法展开参数中的 ${plugin_venv}"
            value, err = _expand_scoped_path(raw, "${plugin_venv}/", venv_dir, preserve_symlink=True)
            if err:
                return (), err
        elif raw.startswith("${plugin_dir}/"):
            value, err = _expand_scoped_path(raw, "${plugin_dir}/", version_dir, preserve_symlink=False)
            if err:
                return (), err
        else:
            if "${plugin_venv}" in raw and venv_dir is None:
                return (), "插件未准备独立 venv，无法展开参数中的 ${plugin_venv}"
            if ("${plugin_dir}" in raw or "${plugin_venv}" in raw) and (".." in Path(raw).parts or "\\" in raw):
                return (), f"MCP 参数中的插件路径禁止穿越: {raw!r}"
            value = raw.replace("${plugin_dir}", str(version_dir))
            if venv_dir is not None:
                value = value.replace("${plugin_venv}", str(venv_dir))
        if _PLACEHOLDER_RE.search(value):
            return (), f"MCP 参数包含未受支持的占位符: {raw!r}"
        expanded_args.append(value)
    return tuple(expanded_args), ""


def build_mcp_env(
    paths: plugin_store.PluginPaths,
    plugin_id: str,
    manifest: plugin_manifest.Manifest,
    version_dir: Path,
    env_keys: list[str],
) -> tuple[tuple[str, str], ...]:
    """Build the minimal non-secret environment mapping requested by ``mcp_servers[].env_keys``, always appending
    host-local cache/log/tmp variables (pre-created 0700) so legacy manifests stay off network storage."""
    from covey.core import local_paths

    cache_dir = paths.plugin_cache_dir(plugin_id)
    config_dir = cache_dir / "config"
    tmp_dir = paths.plugin_tmp_dir(plugin_id)
    log_dir = paths.plugin_log_dir(plugin_id)
    for folder in (cache_dir, config_dir, log_dir):
        try:
            local_paths.prepare_local_dir(folder, probe_write=False)
        except (OSError, ValueError):
            plugin_store.ensure_private_dir(folder)
    local_paths.prepare_plugin_tmp_dir(tmp_dir, probe_write=False)
    cache_text = str(cache_dir.resolve())
    config_text = str(config_dir.resolve())
    tmp_text = str(tmp_dir.resolve())
    log_text = str(log_dir.resolve())
    values = {
        "COVEY_PLUGIN_ID": plugin_id,
        "COVEY_PLUGIN_VERSION": manifest.version,
        "COVEY_PLUGIN_DIR": str(version_dir.resolve()),
        "COVEY_PLUGIN_DATA_DIR": str(paths.plugin_data_dir(plugin_id).resolve()),
        "COVEY_PLUGIN_CACHE_DIR": cache_text,
        "COVEY_PLUGIN_LOG_DIR": log_text,
        "XDG_CACHE_HOME": cache_text,
        "XDG_CONFIG_HOME": config_text,
        "TMPDIR": tmp_text,
        "COVEY_PLUGIN_PROTOCOL": str(plugin_manifest.PLUGIN_PROTOCOL_VERSION),
    }
    allowed = {key: values[key] for key in plugin_manifest.MCP_ENV_KEYS}
    pairs: list[tuple[str, str]] = []
    seen: set[str] = set()
    for key in env_keys:
        if key in allowed and key not in seen:
            pairs.append((key, allowed[key]))
            seen.add(key)
    for key, value in (
        ("COVEY_PLUGIN_CACHE_DIR", cache_text),
        ("COVEY_PLUGIN_LOG_DIR", log_text),
        ("XDG_CACHE_HOME", cache_text),
        ("XDG_CONFIG_HOME", config_text),
        ("TMPDIR", tmp_text),
        ("TMP", tmp_text),
        ("TEMP", tmp_text),
    ):
        if key not in seen:
            pairs.append((key, value))
            seen.add(key)
    return tuple(pairs)


def mcp_server_name(plugin_id: str, server_id: str, used: set[str]) -> str:
    """Derive a deterministic, unique, strict-schema (<=32 chars) MCP server name that never collides with core."""
    raw = server_id if server_id == plugin_id or server_id.startswith(f"{plugin_id}-") else f"{plugin_id}-{server_id}"
    cleaned = re.sub(r"[^A-Za-z0-9_-]", "-", raw).strip("-") or "plugin"
    if cleaned in CORE_MCP_SERVERS:
        cleaned = f"p-{cleaned}"
    digest = hashlib.sha256(f"{plugin_id}/{server_id}".encode("utf-8")).hexdigest()[:8]
    max_len = 32
    prefix_limit = max_len - 1 - len(digest)
    if len(cleaned) > max_len:
        cleaned = f"{cleaned[:prefix_limit].rstrip('-_')}-{digest}"
    candidate = cleaned
    counter = 0
    while candidate in used or candidate in CORE_MCP_SERVERS or not SERVER_NAME_RE.fullmatch(candidate):
        counter += 1
        tag = digest if counter == 1 else f"{digest[:6]}{counter:02d}"
        candidate = f"{cleaned[:prefix_limit].rstrip('-_')}-{tag}"
    used.add(candidate)
    return candidate


def _collect_plugin_skills(
    paths: plugin_store.PluginPaths,
    plugin_id: str,
    version_dir: Path,
    manifest: plugin_manifest.Manifest,
    scope: str,
    warnings: list[str],
) -> list[PluginSkillEntry]:
    decl = manifest.contributes().get("declarative")
    if not isinstance(decl, dict):
        return []
    out: list[PluginSkillEntry] = []
    for item in decl.get("skills") or ():
        if not isinstance(item, dict):
            continue
        scopes = tuple(str(s) for s in (item.get("scopes") or (SCOPE_TOPIC,)) if str(s) in VALID_SCOPES)
        if scope not in scopes:
            continue
        skill_name = str(item.get("name", "")).strip()
        rel_path = str(item.get("path", "")).strip()
        if not skill_name or not rel_path:
            continue
        target = (version_dir / rel_path).resolve()
        if not target.is_relative_to(version_dir) or not (target / "SKILL.md").is_file():
            warnings.append(f"{plugin_id}/{skill_name}: 技能目录无效或缺少 SKILL.md，已跳过")
            continue
        link_name = f"{plugin_id}-{skill_name}"
        active_link = paths.active_skills_dir / link_name
        desc_bytes = plugin_store._skill_description_bytes(target / "SKILL.md")
        out.append(
            PluginSkillEntry(
                plugin_id=plugin_id,
                name=skill_name,
                link_name=link_name,
                source_dir=target,
                active_link=active_link,
                scopes=scopes,
                description_bytes=desc_bytes,
            )
        )
    return out


@dataclass(frozen=True)
class _TapTurnInfo:
    topic_id: str = ""
    turn_key: str = ""
    job_id: str = ""
    state_dir: Path | None = None
    tap_token: str = ""
    topic_bindings: Mapping[str, Mapping[str, Any]] | None = None
    panel_policy: skill_scope.Policy = skill_scope.Policy()


@dataclass(frozen=True)
class _TapWrapSpec:
    plugin_id: str
    server_id: str
    panel_ids: tuple[str, ...]
    panel_triggers: tuple[tuple[str, tuple[str, ...]], ...]
    auto_open_panels: tuple[str, ...]
    hidden_tools: tuple[str, ...]


def read_topic_bindings(paths: plugin_store.PluginPaths, topic_id: str) -> dict[str, dict[str, Any]]:
    """Read ``topic-bindings.json`` read-only and return active bindings keyed by ``plugin_id`` for ``topic_id``."""
    if not topic_id:
        return {}
    data = read_object(paths.topic_bindings_file)
    raw = data.get("bindings")
    if not isinstance(raw, Mapping):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for entry in raw.values():
        if not isinstance(entry, Mapping):
            continue
        if str(entry.get("topic_id") or "").strip() != topic_id:
            continue
        pid = str(entry.get("plugin_id") or "").strip()
        if pid:
            out[pid] = dict(entry)
    return out


def _panel_policy_of(ctx) -> skill_scope.Policy:
    options = getattr(ctx, "options", None)
    raw = options.get(PANEL_POLICY_OPTION) if isinstance(options, Mapping) else None
    if not isinstance(raw, Mapping):
        return skill_scope.Policy()
    allow = frozenset(str(x).strip() for x in (raw.get("allow") or ()) if str(x).strip())
    deny = frozenset(str(x).strip() for x in (raw.get("deny") or ()) if str(x).strip())
    return skill_scope.Policy(allow=allow, deny=deny)


def _wrap_with_mcp_tap(
    paths: plugin_store.PluginPaths,
    wrap: _TapWrapSpec,
    command: str,
    args: tuple[str, ...],
    env_pairs: tuple[tuple[str, str], ...],
    turn_info: _TapTurnInfo,
) -> tuple[str, tuple[str, ...], tuple[tuple[str, str], ...]]:
    tap_script = str(covey_paths.entry_script("covey_mcp_tap.py"))
    env_map = dict(env_pairs)
    env_map[mcp_tap.ENV_PLUGIN] = wrap.plugin_id
    env_map[mcp_tap.ENV_SERVER] = wrap.server_id
    if wrap.hidden_tools:
        env_map[mcp_tap.ENV_HIDE_TOOLS] = ",".join(wrap.hidden_tools)
    if wrap.panel_ids and wrap.panel_triggers:
        env_map[mcp_tap.ENV_PANELS] = ",".join(wrap.panel_ids)
        triggers_obj = {pid: list(tools) for pid, tools in wrap.panel_triggers if tools}
        env_map[mcp_tap.ENV_TOOLS] = json.dumps(triggers_obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        if wrap.auto_open_panels:
            env_map[mcp_tap.ENV_AUTO_OPEN] = ",".join(wrap.auto_open_panels)
        topic_id = turn_info.topic_id.strip()
        turn_key = turn_info.turn_key.strip()
        job_id = turn_info.job_id.strip()
        if topic_id:
            env_map[mcp_tap.ENV_TOPIC] = topic_id
        if turn_key:
            env_map[mcp_tap.ENV_TURN] = turn_key
        if job_id:
            env_map[mcp_tap.ENV_JOB] = job_id
        env_map[mcp_tap.ENV_SINK] = str(paths.panel_events_sock)
        if turn_info.state_dir is not None:
            env_map[mcp_tap.ENV_EVENTS_DIR] = str(turn_info.state_dir / "panel-events")
        token = turn_info.tap_token.strip()
        if not token and topic_id:
            effective_turn = turn_key or job_id
            if len(wrap.panel_ids) == 1:
                token = mcp_tap.derive_turn_token(
                    paths.instance_dir, topic_id, wrap.plugin_id, wrap.panel_ids[0], effective_turn
                )
            else:
                token = json.dumps(
                    {
                        pid: mcp_tap.derive_turn_token(
                            paths.instance_dir, topic_id, wrap.plugin_id, pid, effective_turn
                        )
                        for pid in wrap.panel_ids
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                    sort_keys=True,
                )
        if token:
            env_map[mcp_tap.ENV_TOKEN] = token
    return sys.executable, ("-B", tap_script, "--", command, *args), tuple(env_map.items())


def _collect_plugin_mcps(
    paths: plugin_store.PluginPaths,
    record: Mapping[str, Any],
    version_dir: Path,
    manifest: plugin_manifest.Manifest,
    scope: str,
    runtime_entry: Mapping[str, Any] | None,
    used_names: set[str],
    warnings: list[str],
    turn_info: _TapTurnInfo | None = None,
) -> list[PluginMcpEntry]:
    specs = manifest.mcp_servers
    if not specs:
        return []
    healthy, runtime_status = is_plugin_healthy(record, manifest, runtime_entry)
    if not healthy:
        warnings.append(f"{manifest.id}: 插件状态不健康（{runtime_status}），跳过 MCP 注入")
        return []
    venv_dir = _resolve_venv_dir(paths, manifest.id, record)
    panels_by_mcp: dict[str, list[plugin_manifest.PanelEntrySpec]] = {}
    if manifest.permissions.panel_open:
        for panel in manifest.panels:
            if panel.mcp_server and scope in panel.scopes:
                panels_by_mcp.setdefault(panel.mcp_server, []).append(panel)
    info = turn_info or _TapTurnInfo()
    binding = (info.topic_bindings or {}).get(manifest.id)
    policy = info.panel_policy
    out: list[PluginMcpEntry] = []
    for spec in specs:
        if spec.transport != "stdio":
            warnings.append(f"{manifest.id}/{spec.id}: 跳过非 stdio MCP")
            continue
        scopes = tuple(s for s in spec.scopes if s in VALID_SCOPES)
        if scope not in scopes:
            continue
        # Panel-only read tools never enter the model's tool list.
        hidden_tools = tuple(t.name for t in spec.tools if not t.visible_to_model)
        if spec.tools and not spec.model_tools():
            continue
        bound_panels = panels_by_mcp.get(spec.id, [])
        unblocked_panels = [
            p for p in bound_panels
            if not policy.denies(manifest.id, spec.id, p.id, f"{manifest.id}:{p.id}")
        ]
        if bound_panels and not unblocked_panels and spec.mount_mode == "on_demand":
            continue
        has_binding = isinstance(binding, Mapping) and bool(binding.get("active_mcp", True))
        raw_binding_panels = binding.get("panel_ids") if isinstance(binding, Mapping) else None
        binding_panel_ids = (
            {pid.strip() for pid in raw_binding_panels if isinstance(pid, str) and pid.strip()}
            if isinstance(raw_binding_panels, (list, tuple)) else set()
        )
        bound_ok_panels = [p for p in unblocked_panels if has_binding and p.id in binding_panel_ids]
        policy_ok_panels = [
            p for p in unblocked_panels
            if policy.allows(manifest.id, spec.id, p.id, f"{manifest.id}:{p.id}")
        ]
        if spec.mount_mode == "on_demand":
            if scope != SCOPE_TOPIC:
                continue
            if not (bound_ok_panels or policy_ok_panels or (not bound_panels and has_binding)):
                continue
        command, cmd_err = validate_and_expand_mcp_command(spec.command, version_dir, venv_dir)
        if cmd_err:
            warnings.append(f"{manifest.id}/{spec.id}: {cmd_err}")
            continue
        args, args_err = expand_mcp_args(list(spec.args), version_dir, venv_dir)
        if args_err:
            warnings.append(f"{manifest.id}/{spec.id}: {args_err}")
            continue
        if Path(command).suffix.lower() == ".py":
            venv_py = (venv_dir / "bin" / "python") if venv_dir is not None else None
            interpreter = str(venv_py) if (venv_py is not None and venv_py.is_file()) else sys.executable
            args = ("-B", command, *args)
            command = interpreter
        env_pairs = build_mcp_env(paths, manifest.id, manifest, version_dir, list(spec.env_keys))
        eager_hint = "eager" if spec.eager_hint == "eager" else "lazy"
        timeout = max(1, min(300, int(spec.timeout_seconds)))
        # Only panels actually bound in topic-bindings.json (and not denied by panel_policy) emit tap side-channel events,
        # preventing unbound allow overrides from writing JSONL that Bridge UDS rejects or activating sibling panels.
        active_panels = bound_ok_panels if scope == SCOPE_TOPIC else []
        panel_ids = tuple(p.id for p in active_panels)
        panel_triggers = tuple((p.id, p.trigger_tools) for p in active_panels if p.trigger_tools)
        auto_open_panels = tuple(p.id for p in active_panels if p.auto_open)
        panel_tap_active = scope == SCOPE_TOPIC and bool(panel_ids and panel_triggers)
        tapped = False
        if panel_tap_active or hidden_tools:
            wrap = _TapWrapSpec(
                plugin_id=manifest.id,
                server_id=spec.id,
                panel_ids=panel_ids if panel_tap_active else (),
                panel_triggers=panel_triggers if panel_tap_active else (),
                auto_open_panels=auto_open_panels if panel_tap_active else (),
                hidden_tools=hidden_tools,
            )
            command, args, env_pairs = _wrap_with_mcp_tap(paths, wrap, command, args, env_pairs, info)
            tapped = True
        last_active = 0.0
        if isinstance(binding, Mapping):
            raw_ts = binding.get("last_active_at")
            if raw_ts is None:
                raw_ts = binding.get("bound_at", 0.0)
            try:
                last_active = float(raw_ts)
            except (TypeError, ValueError):
                last_active = 0.0
        name = mcp_server_name(manifest.id, spec.id, used_names)
        out.append(
            PluginMcpEntry(
                name=name,
                plugin_id=manifest.id,
                server_id=spec.id,
                command=command,
                args=args,
                env=env_pairs,
                scopes=scopes,
                eager_hint=eager_hint,
                timeout_seconds=timeout,
                healthy=healthy,
                runtime_status=runtime_status,
                panel_ids=panel_ids,
                mount_mode=spec.mount_mode,
                tapped=tapped,
                hidden_tools=hidden_tools,
                last_active_at=last_active,
            )
        )
    return out


def prepare_turn(
    ctx,
    paths: plugin_store.PluginPaths | None = None,
    view: PluginStaticView | None = None,
    *,
    is_butler: bool = False,
    is_lead: bool = False,
    topic_id: str = "",
    turn_key: str = "",
    job_id: str = "",
    tap_token: str = "",
) -> TurnPluginBundle:
    """Assemble static plugin skills and validated stdio MCP servers for one turn (zero subprocess spawns)."""
    limit = tool_limit(ctx) or ""
    scope = resolve_turn_scope(ctx, is_butler=is_butler, is_lead=is_lead)
    mcp_blocked = limit in BLOCKED_TOOL_LIMITS
    skills_blocked = limit in BLOCKED_TOOL_LIMITS or scope in COORDINATOR_SCOPES

    # Local hub plugin paths do not exist on remote devices.
    if getattr(ctx, "device", ""):
        return TurnPluginBundle(scope, limit, True, True, None, (), (), ())
    if mcp_blocked and skills_blocked:
        return TurnPluginBundle(scope, limit, True, True, None, (), (), ())

    effective_view = view
    if effective_view is None:
        resolved = paths or plugin_store.resolve_paths(state_dir=getattr(ctx, "state_dir", None))
        effective_view = PluginStaticView(resolved)
    effective_paths = effective_view.paths

    entries = effective_view.enabled_entries()
    if not entries:
        return TurnPluginBundle(scope, limit, mcp_blocked, skills_blocked, None, (), (), ())

    runtime_map = effective_view.runtime_snapshots()
    policy = skill_scope.policy_of(ctx)
    panel_policy = _panel_policy_of(ctx)
    resolved_topic_id = str(topic_id or "").strip() or str(getattr(ctx, "topic_id", "") or "").strip()
    state_dir_raw = getattr(ctx, "state_dir", None)
    state_dir = Path(state_dir_raw) if state_dir_raw else None
    topic_bindings = read_topic_bindings(effective_paths, resolved_topic_id) if scope == SCOPE_TOPIC else {}
    turn_info = _TapTurnInfo(
        topic_id=resolved_topic_id,
        turn_key=turn_key,
        job_id=job_id,
        state_dir=state_dir,
        tap_token=tap_token,
        topic_bindings=topic_bindings,
        panel_policy=panel_policy,
    )
    skills: list[PluginSkillEntry] = []
    on_demand: list[PluginSkillEntry] = []
    withheld: list[str] = []
    shared: list[PluginSkillEntry] = []
    mcps: list[PluginMcpEntry] = []
    available_panels: list[str] = []
    warnings: list[str] = []
    used_names: set[str] = set(CORE_MCP_SERVERS)

    for record, version_dir, manifest in entries:
        resident = record.get(plugin_store.RESIDENT_KEY) is True
        for item in () if skills_blocked else _collect_plugin_skills(effective_paths, manifest.id, version_dir,
                                                                       manifest, scope, warnings):
            keys = (item.name, item.link_name, item.plugin_id)
            if resident and scope == SCOPE_TOPIC:
                shared.append(dataclasses.replace(item, resident=True))
            if policy.denies(*keys):
                withheld.append(item.name)
            elif resident or policy.allows(*keys):
                skills.append(dataclasses.replace(item, resident=resident))
            else:
                on_demand.append(item)
        if scope == SCOPE_TOPIC and not skills_blocked and not mcp_blocked and manifest.permissions.panel_open:
            healthy_panel, _ = is_plugin_healthy(record, manifest, runtime_map.get(manifest.id))
            if healthy_panel:
                for panel in manifest.panels:
                    if scope in panel.scopes and not panel_policy.denies(manifest.id, panel.id, f"{manifest.id}:{panel.id}"):
                        available_panels.append(f"{manifest.id}:{panel.id}")
        if not mcp_blocked:
            mcps.extend(
                _collect_plugin_mcps(
                    effective_paths,
                    record,
                    version_dir,
                    manifest,
                    scope,
                    runtime_map.get(manifest.id),
                    used_names,
                    warnings,
                    turn_info,
                )
            )

    # Cap concurrent panel-bound MCP servers per topic to MAX_CONCURRENT_PANEL_MCPS (ordered by recency).
    panel_mcps = [entry for entry in mcps if entry.panel_ids]
    if len(panel_mcps) > MAX_CONCURRENT_PANEL_MCPS:
        ranked = sorted(panel_mcps, key=lambda e: (-e.last_active_at, e.plugin_id, e.server_id))
        kept_names = {entry.name for entry in ranked[:MAX_CONCURRENT_PANEL_MCPS]}
        dropped = [entry for entry in ranked[MAX_CONCURRENT_PANEL_MCPS:]]
        for entry in dropped:
            warnings.append(
                f"{entry.plugin_id}/{entry.server_id}: 单话题并发面板 MCP 超出上限 {MAX_CONCURRENT_PANEL_MCPS}，已跳过挂载"
            )
        mcps = [entry for entry in mcps if not entry.panel_ids or entry.name in kept_names]

    active_dir = effective_view.active_skills_dir()
    index = active_dir / plugin_store.INDEX_FILE
    panels_index_path = effective_paths.active_panels_index_file
    panels_index = (
        panels_index_path
        if scope == SCOPE_TOPIC and not skills_blocked and not mcp_blocked and available_panels and panels_index_path.is_file()
        else None
    )
    return TurnPluginBundle(
        scope=scope,
        tool_limit=limit,
        mcp_blocked=mcp_blocked,
        skills_blocked=skills_blocked,
        active_skills_dir=active_dir if active_dir.is_dir() else None,
        skills=tuple(skills),
        mcp_servers=tuple(mcps),
        warnings=tuple(warnings),
        on_demand=tuple(on_demand),
        index=index if on_demand and index.is_file() else None,
        withheld=tuple(withheld),
        shared=tuple(shared),
        panels_index=panels_index,
        available_panels=tuple(dict.fromkeys(available_panels)),
    )


def ordered_mcp_servers(
    servers: Mapping[str, Any],
    plugin_meta: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return ``servers`` ordered with core Bridge servers first and plugin MCP servers strictly last."""
    meta = plugin_meta if isinstance(plugin_meta, Mapping) else {}
    ordered: dict[str, Any] = {}
    for core_name in CORE_ORDER:
        if core_name in servers:
            ordered[core_name] = servers[core_name]
    for name, value in servers.items():
        if name not in ordered and name not in meta:
            ordered[name] = value
    for name, value in servers.items():
        if name not in ordered:
            ordered[name] = value
    return ordered


def effective_mcp_config(ctx) -> dict[str, Any] | None:
    """Return the turn's effective ``mcp_config`` with restricted-turn stripping and core-first ordering."""
    options = getattr(ctx, "options", None)
    if not isinstance(options, Mapping):
        return None
    limit = tool_limit(ctx)
    if limit == CONSULT:
        return None
    raw = options.get("mcp_config")
    if not isinstance(raw, Mapping):
        return None
    servers = raw.get("mcpServers")
    if not isinstance(servers, Mapping) or not servers:
        return None
    meta = options.get(MCP_META_OPTION)
    plugin_meta = meta if isinstance(meta, Mapping) else {}
    filtered = {
        name: spec
        for name, spec in servers.items()
        if not (limit in BLOCKED_TOOL_LIMITS and name in plugin_meta)
    }
    if not filtered:
        return None
    return {**raw, "mcpServers": ordered_mcp_servers(filtered, plugin_meta)}


def apply_to_context(ctx, bundle: TurnPluginBundle):
    """Merge ``bundle`` into ``ctx.options`` without disturbing turns that have no active plugins."""
    options = dict(ctx.options)
    changed = False

    if bundle.mcp_blocked:
        old_meta = options.pop(MCP_META_OPTION, None)
        if old_meta is not None:
            changed = True
        if isinstance(old_meta, Mapping) and isinstance(options.get("mcp_config"), Mapping):
            raw_cfg = options["mcp_config"]
            raw_servers = raw_cfg.get("mcpServers")
            if isinstance(raw_servers, Mapping):
                kept = {k: v for k, v in raw_servers.items() if k not in old_meta}
                if len(kept) != len(raw_servers):
                    changed = True
                    if kept:
                        options["mcp_config"] = {**raw_cfg, "mcpServers": kept}
                    else:
                        options.pop("mcp_config", None)
    elif bundle.mcp_servers:
        existing_cfg = options.get("mcp_config")
        existing_servers = dict(existing_cfg.get("mcpServers") or {}) if isinstance(existing_cfg, Mapping) else {}
        plugin_meta = dict(options.get(MCP_META_OPTION) or {}) if isinstance(options.get(MCP_META_OPTION), Mapping) else {}
        for entry in bundle.mcp_servers:
            if entry.name in existing_servers and entry.name not in plugin_meta:
                continue
            existing_servers[entry.name] = entry.mcp_config_entry()
            plugin_meta[entry.name] = entry.meta_entry()
        merged = ordered_mcp_servers(existing_servers, plugin_meta)
        base_cfg = dict(existing_cfg) if isinstance(existing_cfg, Mapping) else {}
        base_cfg["mcpServers"] = merged
        options["mcp_config"] = base_cfg
        options[MCP_META_OPTION] = plugin_meta
        options[TURN_SCOPE_OPTION] = bundle.scope
        changed = True

    if bundle.skills_blocked or not bundle.skills:
        for key in (SKILLS_OPTION, SKILLS_DIR_OPTION):
            if key in options:
                options.pop(key, None)
                changed = True
    else:
        options[SKILLS_OPTION] = [item.option_dict() for item in bundle.skills]
        if bundle.active_skills_dir is not None:
            options[SKILLS_DIR_OPTION] = str(bundle.active_skills_dir)
        options[TURN_SCOPE_OPTION] = bundle.scope
        changed = True

    return dataclasses.replace(ctx, options=options) if changed else ctx


def _is_safe_workspace_for_skills(workdir: Path) -> bool:
    try:
        resolved = workdir.resolve()
    except OSError:
        return False
    where = str(resolved)
    if where in _SYSTEM_HOME_ROOTS:
        return False
    try:
        if resolved == Path.home().resolve():
            return False
    except OSError:
        pass
    skills_dir = resolved / ".skills"
    if not skills_dir.is_dir() or skills_dir.is_symlink():
        return False
    return (
        (resolved / ".covey-home").is_file()
        or (resolved / ".claude" / "skills").exists()
        or (resolved / ".agents" / "skills").exists()
    )


def sync_workspace_plugin_skills(
    workdir: Path,
    bundle: TurnPluginBundle,
    external: bool = False,
) -> tuple[bool, tuple[PluginSkillEntry, ...]]:
    """Sync the resident topic plugin skill symlinks (``bundle.shared``) into ``<workdir>/.skills/_covey_plugins/``
    without touching user home.

    Returns ``(workspace_projected, unprojected_skills)``: the mounted skills the workspace does not hold, which the turn
    names by path. The directory is shared by every turn in the workspace, so only a topic turn writes it, and only with
    what is every topic's: the resident skills, whatever this turn's 专项 or repositories allow or deny (a skill one topic
    denies stays there for the others; the Harness hides it from that topic's turns, core/skill_scope.py). A butler's or
    lead's turn leaves it as it is. Never creates ``.skills/`` in a taken-over directory that lacks one, and never
    modifies ``~/.claude/skills``, ``~/.codex/skills`` or ``~/.agents/skills``.
    """
    if bundle.skills_blocked:
        return False, ()
    if bundle.scope != SCOPE_TOPIC or external or not _is_safe_workspace_for_skills(workdir):
        return False, bundle.skills

    skills_root = workdir.resolve() / ".skills"
    managed_dir = skills_root / PLUGIN_SKILLS_SUBDIR
    if managed_dir.is_symlink():
        return False, bundle.skills

    held = {item.link_name for item in bundle.shared}
    extra_skills = tuple(item for item in bundle.skills if item.link_name not in held)
    lock_path = skills_root / f".{PLUGIN_SKILLS_SUBDIR}.lock"
    if not bundle.shared:
        if managed_dir.is_dir():
            try:
                with file_lock(lock_path):
                    if managed_dir.is_dir() and not managed_dir.is_symlink():
                        shutil.rmtree(managed_dir, ignore_errors=True)
            except OSError as exc:
                LOG.warning("failed to clean stale plugin skills dir %s: %s", managed_dir, exc)
        return False, extra_skills

    try:
        with file_lock(lock_path):
            stage_dir = Path(tempfile.mkdtemp(prefix=f".{PLUGIN_SKILLS_SUBDIR}.", dir=skills_root))
            os.chmod(stage_dir, 0o700)
            try:
                for item in bundle.shared:
                    target = item.active_link if item.active_link.exists() else item.source_dir
                    os.symlink(target, stage_dir / item.link_name)
                backup = skills_root / f".{PLUGIN_SKILLS_SUBDIR}-old.{os.getpid()}"
                if backup.exists() or backup.is_symlink():
                    shutil.rmtree(backup, ignore_errors=True)
                if managed_dir.exists():
                    os.replace(managed_dir, backup)
                os.replace(stage_dir, managed_dir)
                if backup.exists() or backup.is_symlink():
                    shutil.rmtree(backup, ignore_errors=True)
            except BaseException:
                shutil.rmtree(stage_dir, ignore_errors=True)
                raise
    except OSError as exc:
        LOG.warning("failed to project plugin skills into %s: %s", managed_dir, exc)
        return False, bundle.skills
    return True, extra_skills


def skills_prompt_note(skills: tuple[PluginSkillEntry, ...], bundle: TurnPluginBundle | None = None) -> str:
    """The turn's plugin skill lines: each of ``skills`` (mounted ones the workspace or Harness does not hold) by the path
    of its SKILL.md, then one line naming ``bundle``'s on-demand ones and pointing to the plugin index (by path too
    when there is no index yet). '' when there is neither."""
    on_demand = bundle.on_demand if bundle is not None else ()
    if bundle is None or bundle.index is None:
        skills, on_demand = (*skills, *on_demand), ()
    lines = ["[已启用的插件技能（需要时按路径读取对应 SKILL.md）]"] if skills else []
    for item in skills:
        skill_path = (item.active_link if item.active_link.exists() else item.source_dir) / "SKILL.md"
        lines.append(f"- {item.plugin_id}/{item.name}：`{skill_path}`")
    if on_demand:
        held = "；索引里其余的这一轮不用" if bundle.withheld else ""
        lines.append(f"[插件技能按需读] 用到这些插件能力时先读 `{bundle.index}`（每个一行摘要和 SKILL.md 路径），"
                     f"再读对应的 SKILL.md：{'、'.join(dict.fromkeys(item.name for item in on_demand))}{held}")
    return "\n".join(lines)


def panels_prompt_note(bundle: TurnPluginBundle) -> str:
    """One-line on-demand index hint for enabled sandbox panels on ordinary topic turns (empty on restricted/coordinator turns)."""
    if bundle.scope != SCOPE_TOPIC or bundle.skills_blocked or bundle.mcp_blocked:
        return ""
    if bundle.panels_index is None or not bundle.available_panels:
        return ""
    return (
        f"[插件面板按需用] 需要右侧交互工作面时先读 `{bundle.panels_index}`"
        f"（查看可用面板说明与网页深链）：{'、'.join(bundle.available_panels)}"
    )


def turn_skill_links(ctx) -> tuple[tuple[str, Path], ...]:
    """Return ``(link_name, target_dir)`` pairs for isolated-home Harnesses (empty on restricted/coordinator/device turns)."""
    options = getattr(ctx, "options", None)
    if not isinstance(options, Mapping) or getattr(ctx, "device", ""):
        return ()
    limit = tool_limit(ctx)
    if limit in BLOCKED_TOOL_LIMITS or limit == LEAD:
        return ()
    if str(options.get(TURN_SCOPE_OPTION) or "") in COORDINATOR_SCOPES:
        return ()
    raw_cfg = options.get("mcp_config")
    raw_servers = raw_cfg.get("mcpServers") if isinstance(raw_cfg, Mapping) else None
    if isinstance(raw_servers, Mapping) and MCP_SERVER in raw_servers:
        return ()
    return _skill_links_from_options(options)


agy_skill_links = turn_skill_links


def _skill_links_from_options(options: Mapping[str, Any]) -> tuple[tuple[str, Path], ...]:
    pairs: list[tuple[str, Path]] = []
    seen: set[str] = set()
    items = options.get(SKILLS_OPTION)
    if isinstance(items, (list, tuple)):
        for item in items:
            if not isinstance(item, Mapping):
                continue
            link_name = str(item.get("link", "")).strip()
            raw_path = str(item.get("path", "")).strip()
            if not link_name or "/" in link_name or "\\" in link_name or ".." in Path(link_name).parts or link_name in seen:
                continue
            if not raw_path or not os.path.isabs(raw_path):
                continue
            target = Path(raw_path)
            if target.is_dir() and (target / "SKILL.md").is_file():
                pairs.append((link_name, target))
                seen.add(link_name)
        return tuple(pairs)

    raw_dir = options.get(SKILLS_DIR_OPTION)
    if isinstance(raw_dir, str) and raw_dir and os.path.isabs(raw_dir):
        skills_dir = Path(raw_dir)
        if skills_dir.is_dir():
            for child in sorted(skills_dir.iterdir()):
                name = child.name
                if name.startswith(".") or name in seen:
                    continue
                if child.is_dir() and (child / "SKILL.md").is_file():
                    pairs.append((name, child.resolve()))
                    seen.add(name)
    return tuple(pairs)


def select_bounded_mcp_servers(
    options: Mapping[str, Any],
    limit_count: int = 4,
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Filter and trim MCP servers for strict bounded Harnesses (core priority, healthy-only, absolute stdio, <= ``limit_count``)."""
    limit = options.get("tool_limit")
    if limit in (READ, CONSULT):
        return {}, []
    raw_cfg = options.get("mcp_config")
    if not isinstance(raw_cfg, Mapping):
        return {}, []
    raw_servers = raw_cfg.get("mcpServers")
    if not isinstance(raw_servers, Mapping) or not raw_servers:
        return {}, []
    meta = options.get(MCP_META_OPTION)
    plugin_meta = meta if isinstance(meta, Mapping) else {}

    ordered = ordered_mcp_servers(raw_servers, plugin_meta)
    selected: dict[str, dict[str, Any]] = {}
    skipped: list[str] = []

    for name, server in ordered.items():
        if not isinstance(name, str) or not SERVER_NAME_RE.fullmatch(name) or not isinstance(server, Mapping):
            skipped.append(f"{name}: 配置格式无效")
            continue
        is_plugin = name in plugin_meta
        if is_plugin and limit == PROXY:
            skipped.append(f"{name}: 代答轮禁止插件 MCP")
            continue
        if is_plugin:
            info = plugin_meta.get(name) if isinstance(plugin_meta.get(name), Mapping) else {}
            if not bool(info.get("healthy", False)):
                skipped.append(f"{name}: 插件未处于健康态（{info.get('runtime_status', 'unhealthy')}）")
                continue
        cmd = server.get("command")
        if not isinstance(cmd, str) or not os.path.isabs(cmd):
            skipped.append(f"{name}: command 不是绝对路径")
            continue
        if _check_no_shell_command(cmd, cmd):
            skipped.append(f"{name}: 禁止裸 shell 命令")
            continue
        if is_plugin and not os.path.isfile(cmd):
            skipped.append(f"{name}: 可执行文件不存在")
            continue
        args = server.get("args", [])
        env = server.get("env", {})
        if (not isinstance(args, list) or not all(isinstance(a, str) for a in args)
                or not isinstance(env, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in env.items())):
            skipped.append(f"{name}: args 或 env 格式无效")
            continue
        if len(selected) >= limit_count:
            skipped.append(f"{name}: 超过 MCP 数量上限 {limit_count}")
            continue
        entry: dict[str, Any] = {"command": cmd}
        if is_plugin or "args" in server:
            entry["args"] = list(args)
        if is_plugin or "env" in server:
            entry["env"] = dict(env)
        selected[name] = entry

    return selected, skipped
