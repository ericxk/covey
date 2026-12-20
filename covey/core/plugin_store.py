"""Plugin storage layout and locked state records under ``<COVEY_DATA_HOME>/plugins/`` and ``<state_dir>/plugins/``.

Manages ``registry.json``, ``markets.json``, ``connections.json``, per-plugin ``config/<id>.json``, the atomic
``active-skills/`` and ``active-panels/`` projections, and panel runtime path definitions. Every read-modify-write
holds ``core/file_lock.py`` and uses ``core/state.py`` ``update_json`` / ``read_for_write`` so torn or transient disk
errors never overwrite state. Standard library only.
"""
from __future__ import annotations

import copy
import json
import logging
import os
import re
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from covey.core import extensions, local_paths, paths as core_paths, plugin_cache
from covey.core.file_lock import file_lock
from covey.core.plugin_manifest import (AUTH_STATES, MANIFEST_FILENAME, Manifest, ManifestError, load_manifest,
                                        parse_manifest_bytes, validate_plugin_id)
from covey.core.state import atomic_write_bytes, ensure_private_dir, read_for_write, read_object, update_json, utc_now_iso

LOG = logging.getLogger(__name__)

SCHEMA_VERSION = 1
MAX_MARKETS = 8
SKILL_BUDGET_WARN_BYTES = 8192
MAX_SINGLE_SKILL_DESC_BYTES = 1024
# The plugin index in ``active-skills/`` (``rebuild_active_skills``): one line per skill, what it does (its description's
# first sentence, at most ``INDEX_SUMMARY_CHARS``) and the path of its SKILL.md. A turn reads it on demand
# (core/plugin_inject.py), instead of having every plugin skill in its skill list.
INDEX_FILE = "INDEX.md"
INDEX_SUMMARY_CHARS = 60
ACTIVE_PANELS_DIR = "active-panels"
TOPIC_BINDINGS_FILE = "topic-bindings.json"
TOPIC_STEERS_FILE = "topic-steers.json"
PANEL_EVENTS_SOCK = "panel-events.sock"
# A registry record's key: its plugin's skills are mounted on every topic's turn instead of being read on demand from
# the index (core/plugin_inject.py).
RESIDENT_KEY = "skills_resident"
_FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", re.S)


@dataclass(frozen=True)
class PluginPaths:
    data_home: Path
    state_dir: Path | None = None

    @property
    def root(self) -> Path:
        return self.data_home / "plugins"

    @property
    def registry_file(self) -> Path:
        return self.root / "registry.json"

    @property
    def markets_file(self) -> Path:
        return self.root / "markets.json"

    @property
    def market_cache_dir(self) -> Path:
        return local_paths.core_cache_dir(self.data_home, "market-cache", probe_write=False)

    @property
    def installed_dir(self) -> Path:
        return self.root / "installed"

    @property
    def staging_dir(self) -> Path:
        return self.root / "staging"

    @property
    def config_dir(self) -> Path:
        return self.root / "config"

    @property
    def credentials_dir(self) -> Path:
        return self.root / "credentials"

    @property
    def plugin_secrets_dir(self) -> Path:
        return self.credentials_dir / "plugins"

    @property
    def connection_secrets_dir(self) -> Path:
        return self.credentials_dir / "connections"

    @property
    def connections_file(self) -> Path:
        return self.credentials_dir / "connections.json"

    @property
    def master_key_file(self) -> Path:
        return self.credentials_dir / "master.key"

    @property
    def data_dir(self) -> Path:
        return self.root / "data"

    @property
    def active_skills_dir(self) -> Path:
        return self.root / "active-skills"

    @property
    def active_panels_dir(self) -> Path:
        return self.root / ACTIVE_PANELS_DIR

    @property
    def active_panels_index_file(self) -> Path:
        return self.active_panels_dir / INDEX_FILE

    @property
    def logs_dir(self) -> Path:
        return local_paths.plugin_logs_root(self.data_home, probe_write=False)

    @property
    def legacy_logs_dir(self) -> Path:
        return self.root / "logs"

    @property
    def instance_dir(self) -> Path:
        base = self.state_dir if self.state_dir is not None else self.root / "runtime"
        return base / "plugins" if self.state_dir is not None else base

    @property
    def runtime_file(self) -> Path:
        return self.instance_dir / "runtime.json"

    @property
    def ops_file(self) -> Path:
        return self.instance_dir / "ops.json"

    @property
    def topic_bindings_file(self) -> Path:
        return self.instance_dir / TOPIC_BINDINGS_FILE

    @property
    def topic_steers_file(self) -> Path:
        return self.instance_dir / TOPIC_STEERS_FILE

    @property
    def panel_events_sock(self) -> Path:
        return self.instance_dir / PANEL_EVENTS_SOCK

    @property
    def auth_dir(self) -> Path:
        return self.instance_dir / "auth"

    def plugin_install_root(self, plugin_id: str) -> Path:
        _require_id(plugin_id)
        return self.installed_dir / plugin_id

    def plugin_version_dir(self, plugin_id: str, version: str) -> Path:
        _require_id(plugin_id)
        return self.installed_dir / plugin_id / version

    def plugin_config_file(self, plugin_id: str) -> Path:
        _require_id(plugin_id)
        return self.config_dir / f"{plugin_id}.json"

    def plugin_data_dir(self, plugin_id: str) -> Path:
        _require_id(plugin_id)
        return self.data_dir / plugin_id

    def plugin_cache_dir(self, plugin_id: str) -> Path:
        _require_id(plugin_id)
        return local_paths.plugin_cache_dir(self.data_home, plugin_id, probe_write=False)

    def plugin_tmp_dir(self, plugin_id: str) -> Path:
        _require_id(plugin_id)
        return local_paths.plugin_tmp_dir(self.data_home, plugin_id, probe_write=False)

    def plugin_log_dir(self, plugin_id: str) -> Path:
        _require_id(plugin_id)
        return local_paths.plugin_log_dir(self.data_home, plugin_id, probe_write=False)

    def plugin_log_file(self, plugin_id: str) -> Path:
        _require_id(plugin_id)
        return local_paths.plugin_log_file(self.data_home, plugin_id, probe_write=False)

    def legacy_plugin_log_file(self, plugin_id: str) -> Path:
        _require_id(plugin_id)
        return self.legacy_logs_dir / f"{plugin_id}.log"

    def legacy_plugin_log_dir(self, plugin_id: str) -> Path:
        _require_id(plugin_id)
        return self.legacy_logs_dir / plugin_id

    def plugin_secret_file(self, plugin_id: str) -> Path:
        _require_id(plugin_id)
        return self.plugin_secrets_dir / f"{plugin_id}.enc"

    def connection_secret_file(self, connection_id: str) -> Path:
        safe = _safe_connection_filename(connection_id)
        return self.connection_secrets_dir / f"{safe}.enc"


def _require_id(plugin_id: str) -> str:
    if not validate_plugin_id(plugin_id):
        raise ValueError(f"非法插件 ID: {plugin_id!r}")
    return plugin_id


def _safe_connection_filename(connection_id: str) -> str:
    if not isinstance(connection_id, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_.:-]{1,95}", connection_id):
        raise ValueError(f"非法连接 ID: {connection_id!r}")
    return connection_id.replace(":", "__")


def resolve_paths(data_home: Path | None = None, state_dir: Path | None = None,
                  environ: dict[str, str] | None = None, repo_root: Path | None = None) -> PluginPaths:
    """Resolve ``PluginPaths`` from explicit paths or ``COVEY_DATA_HOME``."""
    if data_home is not None:
        base = Path(data_home).expanduser().resolve()
    elif environ is not None:
        base = extensions.data_home(environ, repo_root or core_paths.tool_root())
    else:
        base = core_paths.data_home(repo_root)
    state = Path(state_dir).expanduser().resolve() if state_dir is not None else None
    return PluginPaths(data_home=base, state_dir=state)


def ensure_layout(paths: PluginPaths) -> None:
    """Create the private ``0o700`` plugin directory tree if missing."""
    for directory in (
        paths.root,
        paths.market_cache_dir,
        paths.installed_dir,
        paths.staging_dir,
        paths.config_dir,
        paths.credentials_dir,
        paths.plugin_secrets_dir,
        paths.connection_secrets_dir,
        paths.data_dir,
        paths.logs_dir,
        paths.instance_dir,
        paths.auth_dir,
    ):
        ensure_private_dir(directory)


# --- Registry (registry.json) ---


def _kept_object(path: Path) -> dict[str, Any]:
    """The JSON object in ``path`` as core/plugin_cache.py keeps it: its stamp looked at on every use, read again only when it
    moved or this process wrote a plugin file ({} when it is missing, cannot be read or holds anything else, as
    ``read_object`` gives it; a failed read is read again at the next use). Shared between threads: copied by the caller."""
    def build() -> dict[str, Any]:
        try:
            value = json.loads(plugin_cache.read_bytes(path))
        except (OSError, ValueError):
            return {}
        return value if isinstance(value, dict) else {}

    return plugin_cache.kept(("json", str(path)), build)


def read_registry(paths: PluginPaths) -> dict[str, dict[str, Any]]:
    """Read installed plugin records from ``registry.json`` (read-only snapshot: a copy of what ``_kept_object`` keeps)."""
    plugins = _kept_object(paths.registry_file).get("plugins")
    return copy.deepcopy(plugins) if isinstance(plugins, dict) else {}


def installed_manifest(version_dir: Path) -> Manifest | None:
    """``covey-plugin.json`` of an installed version folder, for a value core/plugin_cache.py keeps: None when the folder has
    none, ManifestError when it cannot be read or is not valid. The file is noted either way, so the value is built again
    once it changes."""
    target = Path(version_dir) / MANIFEST_FILENAME
    try:
        raw = plugin_cache.read_bytes(target)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ManifestError("manifest", f"读取清单失败（{target.name}）: {exc}") from exc
    return parse_manifest_bytes(raw)


def get_installed(paths: PluginPaths, plugin_id: str) -> dict[str, Any] | None:
    """One installed plugin's record (a copy of it alone: every plugin operation reads its record, and copying the whole
    registry for each was most of what reading it cost)."""
    _require_id(plugin_id)
    plugins = _kept_object(paths.registry_file).get("plugins")
    entry = plugins.get(plugin_id) if isinstance(plugins, dict) else None
    return copy.deepcopy(entry) if isinstance(entry, dict) else None


def resolve_local_origin(
    existing: dict[str, Any] | None,
    requested_market_id: str = "",
    preserve_existing: bool = True,
) -> tuple[str, str, bool]:
    """Resolve ``(origin_market_id, source, preserved)`` for a local package install or upgrade.

    Upgrading an installed plugin from a local archive or directory preserves its existing ``origin_market_id``
    (and market ``source``) by default so future updates from that market stay visible. Pass
    ``requested_market_id="local"`` or ``preserve_existing=False`` to detach explicitly.
    """
    existing_origin = str(existing.get("origin_market_id", "")).strip() if isinstance(existing, dict) else ""
    existing_source = str(existing.get("source", "")).strip() if isinstance(existing, dict) else ""
    wanted = str(requested_market_id or "").strip()
    if wanted == "local" or not preserve_existing:
        return "", "local", False
    if wanted:
        if not validate_plugin_id(wanted):
            raise ValueError(f"非法市场源 ID: {wanted!r}")
        if existing_origin and existing_origin != wanted:
            raise ValueError(f"插件已锁定来源市场 {existing_origin}，请先传 --market local 解绑后再改绑 {wanted}")
        source = existing_source if existing_origin == wanted and existing_source else "local"
        return wanted, source, existing_origin == wanted
    if existing_origin:
        return existing_origin, existing_source or "local", True
    return "", "local", False


def upsert_installed(paths: PluginPaths, plugin_id: str, record: dict[str, Any]) -> dict[str, Any]:
    """Atomically write or update one plugin entry in ``registry.json`` under lock."""
    _require_id(plugin_id)
    ensure_private_dir(paths.root)
    lock_path = paths.registry_file.with_name("registry.lock")
    saved: dict[str, Any] = {}

    def apply(data: dict[str, Any]) -> dict[str, Any]:
        plugins = data.get("plugins")
        if not isinstance(plugins, dict):
            plugins = {}
        entry = dict(record)
        entry["id"] = plugin_id
        entry["updated_at"] = utc_now_iso()
        plugins[plugin_id] = entry
        saved.clear()
        saved.update(entry)
        return {"schema_version": SCHEMA_VERSION, "plugins": plugins}

    with plugin_cache.writing(), file_lock(lock_path):
        update_json(paths.registry_file, apply, ensure_ascii=False, indent=2)
    return saved


def remove_installed(paths: PluginPaths, plugin_id: str) -> dict[str, Any] | None:
    """Remove ``plugin_id`` from ``registry.json`` under lock and return the removed record."""
    _require_id(plugin_id)
    ensure_private_dir(paths.root)
    lock_path = paths.registry_file.with_name("registry.lock")
    removed: list[dict[str, Any] | None] = [None]

    def apply(data: dict[str, Any]) -> dict[str, Any]:
        plugins = data.get("plugins")
        if not isinstance(plugins, dict):
            plugins = {}
        entry = plugins.pop(plugin_id, None)
        removed[0] = dict(entry) if isinstance(entry, dict) else None
        return {"schema_version": SCHEMA_VERSION, "plugins": plugins}

    with plugin_cache.writing(), file_lock(lock_path):
        update_json(paths.registry_file, apply, ensure_ascii=False, indent=2)
    return removed[0]


def set_enabled(paths: PluginPaths, plugin_id: str, enabled: bool) -> dict[str, Any]:
    """Toggle ``enabled`` on an installed plugin record in ``registry.json``."""
    _require_id(plugin_id)
    ensure_private_dir(paths.root)
    lock_path = paths.registry_file.with_name("registry.lock")
    updated: dict[str, Any] = {}

    def apply(data: dict[str, Any]) -> dict[str, Any]:
        plugins = data.get("plugins")
        if not isinstance(plugins, dict) or plugin_id not in plugins:
            raise KeyError(f"未安装插件: {plugin_id}")
        entry = dict(plugins[plugin_id])
        entry["enabled"] = bool(enabled)
        entry["updated_at"] = utc_now_iso()
        plugins[plugin_id] = entry
        updated.clear()
        updated.update(entry)
        return {"schema_version": SCHEMA_VERSION, "plugins": plugins}

    with plugin_cache.writing(), file_lock(lock_path):
        update_json(paths.registry_file, apply, ensure_ascii=False, indent=2)
    return updated


def add_skipped_version(paths: PluginPaths, plugin_id: str, version: str) -> dict[str, Any]:
    """Record a failed version in ``skipped_versions`` so upgrade prompts skip it."""
    _require_id(plugin_id)
    ensure_private_dir(paths.root)
    lock_path = paths.registry_file.with_name("registry.lock")
    updated: dict[str, Any] = {}

    def apply(data: dict[str, Any]) -> dict[str, Any]:
        plugins = data.get("plugins")
        if not isinstance(plugins, dict) or plugin_id not in plugins:
            raise KeyError(f"未安装插件: {plugin_id}")
        entry = dict(plugins[plugin_id])
        skipped = list(entry.get("skipped_versions") or ())
        if version not in skipped:
            skipped.append(version)
        entry["skipped_versions"] = skipped
        entry["updated_at"] = utc_now_iso()
        plugins[plugin_id] = entry
        updated.clear()
        updated.update(entry)
        return {"schema_version": SCHEMA_VERSION, "plugins": plugins}

    with plugin_cache.writing(), file_lock(lock_path):
        update_json(paths.registry_file, apply, ensure_ascii=False, indent=2)
    return updated


# --- Markets (markets.json) ---


def read_markets(paths: PluginPaths) -> list[dict[str, Any]]:
    """Read configured static market definitions from ``markets.json`` (read-only)."""
    data = read_object(paths.markets_file)
    markets = data.get("markets")
    return [dict(item) for item in markets if isinstance(item, dict)] if isinstance(markets, list) else []


def upsert_market(paths: PluginPaths, source: dict[str, Any]) -> list[dict[str, Any]]:
    """Add or update a market source in ``markets.json`` (enforces ``MAX_MARKETS``)."""
    ensure_private_dir(paths.root)
    lock_path = paths.markets_file.with_name("markets.lock")
    market_id = str(source.get("id", "")).strip()
    if not validate_plugin_id(market_id):
        raise ValueError(f"非法市场源 ID: {market_id!r}")
    saved: list[dict[str, Any]] = []

    def apply(data: dict[str, Any]) -> dict[str, Any]:
        markets = [dict(item) for item in data.get("markets", []) if isinstance(item, dict)]
        replaced = False
        entry = dict(source)
        entry["id"] = market_id
        entry.setdefault("enabled", True)
        entry.setdefault("added_at", utc_now_iso())
        for idx, existing in enumerate(markets):
            if existing.get("id") == market_id:
                markets[idx] = entry
                replaced = True
                break
        if not replaced:
            if len(markets) >= MAX_MARKETS:
                raise ValueError(f"市场源数量已达上限 {MAX_MARKETS}")
            markets.append(entry)
        saved.clear()
        saved.extend(markets)
        return {"schema_version": SCHEMA_VERSION, "markets": markets}

    with file_lock(lock_path):
        update_json(paths.markets_file, apply, ensure_ascii=False, indent=2)
    return saved


def remove_market(paths: PluginPaths, market_id: str) -> bool:
    """Delete ``market_id`` from ``markets.json``; return True if removed."""
    ensure_private_dir(paths.root)
    lock_path = paths.markets_file.with_name("markets.lock")
    removed = [False]

    def apply(data: dict[str, Any]) -> dict[str, Any]:
        markets = [dict(item) for item in data.get("markets", []) if isinstance(item, dict)]
        kept = [item for item in markets if item.get("id") != market_id]
        removed[0] = len(kept) != len(markets)
        return {"schema_version": SCHEMA_VERSION, "markets": kept}

    with file_lock(lock_path):
        update_json(paths.markets_file, apply, ensure_ascii=False, indent=2)
    return removed[0]


# --- Connections (credentials/connections.json, zero plaintext secrets) ---


def _kept_connections(paths: PluginPaths) -> dict[str, Any]:
    """The ``connections`` object of ``credentials/connections.json`` as core/plugin_cache.py keeps it (shared: copy it).
    The page's plugin list, a plugin's start, the 代答 sender's sign-in check and the inbox's catalog each read it; on the
    network disk it was the plugin file most often caught in a slow open (9.8-10.3 s, 2026-12-12)."""
    conns = _kept_object(paths.connections_file).get("connections")
    return conns if isinstance(conns, dict) else {}


def read_connections(paths: PluginPaths) -> dict[str, dict[str, Any]]:
    """Read account connection metadata from ``credentials/connections.json`` (no secrets; a copy of what is kept)."""
    return {k: copy.deepcopy(v) for k, v in _kept_connections(paths).items() if isinstance(v, dict)}


def get_connection(paths: PluginPaths, connection_id: str) -> dict[str, Any] | None:
    _safe_connection_filename(connection_id)
    entry = _kept_connections(paths).get(connection_id)
    return copy.deepcopy(entry) if isinstance(entry, dict) else None


def upsert_connection(paths: PluginPaths, connection_id: str, record: dict[str, Any]) -> dict[str, Any]:
    """Create or update a connection metadata record while enforcing the Single Owner invariant."""
    _safe_connection_filename(connection_id)
    owner = str(record.get("owner_plugin_id", "")).strip()
    _require_id(owner)
    auth_state = str(record.get("auth_state", "signed_out"))
    if auth_state not in AUTH_STATES:
        raise ValueError(f"非法连接认证态: {auth_state!r}")
    ensure_private_dir(paths.credentials_dir)
    lock_path = paths.connections_file.with_name("connections.lock")
    saved: dict[str, Any] = {}

    def apply(data: dict[str, Any]) -> dict[str, Any]:
        conns = data.get("connections")
        if not isinstance(conns, dict):
            conns = {}
        existing = conns.get(connection_id)
        if isinstance(existing, dict):
            prev_owner = existing.get("owner_plugin_id")
            if prev_owner and prev_owner != owner:
                raise ValueError(f"连接 {connection_id} 已归属插件 {prev_owner}，禁止被 {owner} 覆盖")
            merged = dict(existing)
        else:
            merged = {
                "id": connection_id,
                "provider": str(record.get("provider", connection_id.split(":", 1)[0])),
                "account_id": "",
                "display_name": "",
                "owner_plugin_id": owner,
                "shared_with": [],
                "auth_state": "signed_out",
                "auth_epoch": 0,
                "last_verified_at": "",
                "last_alert_epoch": 0,
                "last_alert_at": "",
            }
        for key in ("provider", "account_id", "display_name", "auth_state", "last_verified_at",
                    "last_alert_epoch", "last_alert_at"):
            if key in record:
                merged[key] = record[key]
        if "shared_with" in record:
            merged["shared_with"] = sorted({p for p in record["shared_with"] if validate_plugin_id(p) and p != owner})
        if "auth_epoch" in record:
            merged["auth_epoch"] = int(record["auth_epoch"])
        merged["id"] = connection_id
        merged["owner_plugin_id"] = owner
        conns[connection_id] = merged
        saved.clear()
        saved.update(merged)
        return {"schema_version": SCHEMA_VERSION, "connections": conns}

    with plugin_cache.writing(), file_lock(lock_path):
        update_json(paths.connections_file, apply, ensure_ascii=False, indent=2)
    return saved


def bump_auth_epoch(paths: PluginPaths, connection_id: str, owner_plugin_id: str, *,
                    provider: str = "", auth_state: str = "signed_in",
                    account_id: str = "", display_name: str = "") -> dict[str, Any]:
    """Increment ``auth_epoch`` after successful login and update masked account metadata."""
    _safe_connection_filename(connection_id)
    _require_id(owner_plugin_id)
    if auth_state not in AUTH_STATES:
        raise ValueError(f"非法认证态: {auth_state!r}")
    ensure_private_dir(paths.credentials_dir)
    lock_path = paths.connections_file.with_name("connections.lock")
    saved: dict[str, Any] = {}

    def apply(data: dict[str, Any]) -> dict[str, Any]:
        conns = data.get("connections")
        if not isinstance(conns, dict):
            conns = {}
        existing = conns.get(connection_id)
        if isinstance(existing, dict):
            prev_owner = existing.get("owner_plugin_id")
            if prev_owner and prev_owner != owner_plugin_id:
                raise ValueError(f"连接 {connection_id} 已归属插件 {prev_owner}，禁止被 {owner_plugin_id} 改写")
            entry = dict(existing)
        else:
            entry = {
                "id": connection_id,
                "provider": provider or connection_id.split(":", 1)[0],
                "account_id": "",
                "display_name": "",
                "owner_plugin_id": owner_plugin_id,
                "shared_with": [],
                "auth_state": auth_state,
                "auth_epoch": 0,
                "last_verified_at": "",
                "last_alert_epoch": 0,
                "last_alert_at": "",
            }
        entry["auth_epoch"] = int(entry.get("auth_epoch", 0)) + 1
        entry["auth_state"] = auth_state
        entry["last_verified_at"] = utc_now_iso()
        if account_id:
            entry["account_id"] = account_id
        if display_name:
            entry["display_name"] = display_name
        conns[connection_id] = entry
        saved.clear()
        saved.update(entry)
        return {"schema_version": SCHEMA_VERSION, "connections": conns}

    with plugin_cache.writing(), file_lock(lock_path):
        update_json(paths.connections_file, apply, ensure_ascii=False, indent=2)
    return saved


def set_connection_auth_state(paths: PluginPaths, connection_id: str, auth_state: str) -> dict[str, Any] | None:
    """Update ``auth_state`` of an existing connection without erasing configuration."""
    _safe_connection_filename(connection_id)
    if auth_state not in AUTH_STATES:
        raise ValueError(f"非法认证态: {auth_state!r}")
    ensure_private_dir(paths.credentials_dir)
    lock_path = paths.connections_file.with_name("connections.lock")
    saved: list[dict[str, Any] | None] = [None]

    def apply(data: dict[str, Any]) -> dict[str, Any]:
        conns = data.get("connections")
        if not isinstance(conns, dict) or connection_id not in conns:
            return {"schema_version": SCHEMA_VERSION, "connections": conns if isinstance(conns, dict) else {}}
        entry = dict(conns[connection_id])
        entry["auth_state"] = auth_state
        conns[connection_id] = entry
        saved[0] = entry
        return {"schema_version": SCHEMA_VERSION, "connections": conns}

    with plugin_cache.writing(), file_lock(lock_path):
        update_json(paths.connections_file, apply, ensure_ascii=False, indent=2)
    return saved[0]


def mark_connection_alerted(paths: PluginPaths, connection_id: str, epoch: int) -> dict[str, Any] | None:
    """Record that an auth-expired notice has been sent for ``epoch`` to prevent alert storms."""
    _safe_connection_filename(connection_id)
    ensure_private_dir(paths.credentials_dir)
    lock_path = paths.connections_file.with_name("connections.lock")
    saved: list[dict[str, Any] | None] = [None]

    def apply(data: dict[str, Any]) -> dict[str, Any]:
        conns = data.get("connections")
        if not isinstance(conns, dict) or connection_id not in conns:
            return {"schema_version": SCHEMA_VERSION, "connections": conns if isinstance(conns, dict) else {}}
        entry = dict(conns[connection_id])
        entry["last_alert_epoch"] = int(epoch)
        entry["last_alert_at"] = utc_now_iso()
        conns[connection_id] = entry
        saved[0] = entry
        return {"schema_version": SCHEMA_VERSION, "connections": conns}

    with plugin_cache.writing(), file_lock(lock_path):
        update_json(paths.connections_file, apply, ensure_ascii=False, indent=2)
    return saved[0]


def share_connection(paths: PluginPaths, connection_id: str, plugin_id: str) -> dict[str, Any]:
    """Explicitly grant ``plugin_id`` access to reuse ``connection_id``."""
    _safe_connection_filename(connection_id)
    _require_id(plugin_id)
    ensure_private_dir(paths.credentials_dir)
    lock_path = paths.connections_file.with_name("connections.lock")
    saved: dict[str, Any] = {}

    def apply(data: dict[str, Any]) -> dict[str, Any]:
        conns = data.get("connections")
        if not isinstance(conns, dict) or connection_id not in conns:
            raise KeyError(f"连接不存在: {connection_id}")
        entry = dict(conns[connection_id])
        if entry.get("owner_plugin_id") != plugin_id:
            shared = set(entry.get("shared_with") or ())
            shared.add(plugin_id)
            entry["shared_with"] = sorted(shared)
        conns[connection_id] = entry
        saved.clear()
        saved.update(entry)
        return {"schema_version": SCHEMA_VERSION, "connections": conns}

    with plugin_cache.writing(), file_lock(lock_path):
        update_json(paths.connections_file, apply, ensure_ascii=False, indent=2)
    return saved


def unshare_connection(paths: PluginPaths, connection_id: str, plugin_id: str) -> dict[str, Any] | None:
    """Remove ``plugin_id`` from ``shared_with`` of ``connection_id``."""
    _safe_connection_filename(connection_id)
    _require_id(plugin_id)
    ensure_private_dir(paths.credentials_dir)
    lock_path = paths.connections_file.with_name("connections.lock")
    saved: list[dict[str, Any] | None] = [None]

    def apply(data: dict[str, Any]) -> dict[str, Any]:
        conns = data.get("connections")
        if not isinstance(conns, dict) or connection_id not in conns:
            return {"schema_version": SCHEMA_VERSION, "connections": conns if isinstance(conns, dict) else {}}
        entry = dict(conns[connection_id])
        entry["shared_with"] = [p for p in (entry.get("shared_with") or ()) if p != plugin_id]
        conns[connection_id] = entry
        saved[0] = entry
        return {"schema_version": SCHEMA_VERSION, "connections": conns}

    with plugin_cache.writing(), file_lock(lock_path):
        update_json(paths.connections_file, apply, ensure_ascii=False, indent=2)
    return saved[0]


def remove_connection(paths: PluginPaths, connection_id: str) -> dict[str, Any] | None:
    """Remove ``connection_id`` from ``connections.json`` under lock."""
    _safe_connection_filename(connection_id)
    ensure_private_dir(paths.credentials_dir)
    lock_path = paths.connections_file.with_name("connections.lock")
    removed: list[dict[str, Any] | None] = [None]

    def apply(data: dict[str, Any]) -> dict[str, Any]:
        conns = data.get("connections")
        if not isinstance(conns, dict):
            conns = {}
        entry = conns.pop(connection_id, None)
        removed[0] = dict(entry) if isinstance(entry, dict) else None
        return {"schema_version": SCHEMA_VERSION, "connections": conns}

    with plugin_cache.writing(), file_lock(lock_path):
        update_json(paths.connections_file, apply, ensure_ascii=False, indent=2)
    return removed[0]


def connections_for_plugin(paths: PluginPaths, plugin_id: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return ``(owned_connections, shared_connections)`` for ``plugin_id``."""
    _require_id(plugin_id)
    owned, shared = [], []
    for entry in read_connections(paths).values():
        if entry.get("owner_plugin_id") == plugin_id:
            owned.append(entry)
        elif plugin_id in (entry.get("shared_with") or ()):
            shared.append(entry)
    return owned, shared


# --- Per-plugin non-secret config (config/<plugin_id>.json) ---


def read_config(paths: PluginPaths, plugin_id: str) -> dict[str, Any]:
    """Read a plugin's non-secret user configuration (read-only snapshot: a copy of what ``_kept_object`` keeps)."""
    return copy.deepcopy(_kept_object(paths.plugin_config_file(plugin_id)))


def read_config_for_write(paths: PluginPaths, plugin_id: str) -> dict[str, Any]:
    """Read a plugin's configuration safely before writing back (raises ``Unreadable`` on corruption)."""
    return read_for_write(paths.plugin_config_file(plugin_id), expect=dict)


def write_config(paths: PluginPaths, plugin_id: str, values: dict[str, Any]) -> dict[str, Any]:
    """Write a plugin's validated configuration under lock using ``update_json``."""
    return update_config(paths, plugin_id, lambda _old: dict(values))


def update_config(paths: PluginPaths, plugin_id: str,
                  change: Callable[[dict[str, Any]], dict[str, Any]]) -> dict[str, Any]:
    """Rewrite a plugin's configuration from what is on disk now, under the same lock as ``write_config``."""
    cfg_path = paths.plugin_config_file(plugin_id)
    ensure_private_dir(paths.config_dir)
    lock_path = cfg_path.with_name(f"{plugin_id}.lock")
    with plugin_cache.writing(), file_lock(lock_path):
        return update_json(cfg_path, change, ensure_ascii=False, indent=2)


def delete_config(paths: PluginPaths, plugin_id: str) -> bool:
    """Remove ``config/<plugin_id>.json`` under lock."""
    cfg_path = paths.plugin_config_file(plugin_id)
    ensure_private_dir(paths.config_dir)
    lock_path = cfg_path.with_name(f"{plugin_id}.lock")
    with plugin_cache.writing(), file_lock(lock_path):
        try:
            cfg_path.unlink()
            return True
        except FileNotFoundError:
            return False


# --- Active skills symlink projection (active-skills/) ---


_DESC_KEY_RE = re.compile(r"^description\s*:\s*(.*)$", re.IGNORECASE)
_BLOCK_SCALAR_RE = re.compile(r"^([|>])([+-]?\d*|\d*[+-]?)(?:\s+#.*)?$")


def extract_skill_description(frontmatter: str) -> str | None:
    """Parse ``description`` from YAML frontmatter, supporting single-line and multi-line ``|``/``>`` scalars."""
    lines = frontmatter.splitlines()
    for idx, line in enumerate(lines):
        if line.startswith((" ", "\t")):
            continue
        match = _DESC_KEY_RE.match(line)
        if not match:
            continue
        rest = match.group(1).strip()
        block_match = _BLOCK_SCALAR_RE.match(rest)
        if block_match or rest == "":
            style = block_match.group(1) if block_match else ">"
            chomp = block_match.group(2) if block_match else ""
            raw_block: list[str] = []
            for follower in lines[idx + 1:]:
                if follower.strip() == "":
                    raw_block.append("")
                elif follower[0] in (" ", "\t"):
                    raw_block.append(follower)
                else:
                    break
            non_empty = [ln for ln in raw_block if ln.strip()]
            if not non_empty:
                return ""
            indent = min(len(ln) - len(ln.lstrip(" \t")) for ln in non_empty)
            dedented = [ln[indent:] if ln.strip() else "" for ln in raw_block]
            while dedented and dedented[-1] == "" and "+" not in chomp:
                dedented.pop()
            if style == "|":
                text = "\n".join(dedented)
            else:
                parts: list[str] = []
                buf: list[str] = []
                for item in dedented:
                    if item == "":
                        if buf:
                            parts.append(" ".join(buf))
                            buf = []
                        parts.append("")
                    else:
                        buf.append(item.strip())
                if buf:
                    parts.append(" ".join(buf))
                text = "\n".join(parts)
            return text.strip() if "-" in chomp or not block_match else text
        chunks = [rest]
        if not (len(rest) >= 2 and rest[0] == rest[-1] and rest[0] in ("'", '"')):
            for follower in lines[idx + 1:]:
                if follower.strip() == "" or follower[0] not in (" ", "\t"):
                    break
                chunks.append(follower.strip())
        joined = " ".join(chunks).strip()
        if len(joined) >= 2 and joined[0] == joined[-1] and joined[0] in ("'", '"'):
            return joined[1:-1]
        return joined
    return None


def skill_description(skill_md: Path) -> str:
    """A ``SKILL.md`` frontmatter's description (supports multi-line YAML); '' when it has none or cannot be read."""
    try:
        text = skill_md.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    match = _FRONTMATTER_RE.match(text)
    return (extract_skill_description(match.group(1)) or "") if match else ""


def skill_description_bytes(skill_md: Path) -> int:
    """Return UTF-8 byte length of a ``SKILL.md`` frontmatter description (supports multi-line YAML)."""
    return len(skill_description(skill_md).encode("utf-8"))


# Where a description's first sentence ends: a Chinese stop, or an English one before a space, but not the dot of a short
# abbreviation ("e.g. ", "i.e. ", "etc. ", "vs. ").
SENTENCE_END = re.compile(r"(?<=[。！？；])|(?<=[.!?;])(?<!e\.g\.)(?<!i\.e\.)(?<!etc\.)(?<!vs\.)\s")


def index_summary(description: str) -> str:
    """The plugin index's words for a skill: the first sentence of its description, cut at ``INDEX_SUMMARY_CHARS`` with
    an ellipsis."""
    text = " ".join(description.split())
    first = SENTENCE_END.split(text, maxsplit=1)[0].strip().rstrip("；;")
    return first if len(first) <= INDEX_SUMMARY_CHARS else first[:INDEX_SUMMARY_CHARS].rstrip() + "…"


_skill_description_bytes = skill_description_bytes


def rebuild_active_skills(paths: PluginPaths) -> dict[str, Any]:
    """Atomically rebuild ``<COVEY_DATA_HOME>/plugins/active-skills/`` symlinks for enabled plugins."""
    ensure_private_dir(paths.root)
    lock_path = paths.root / "active-skills.lock"
    with file_lock(lock_path):
        registry = read_registry(paths)
        stage_dir = Path(tempfile.mkdtemp(prefix=".active-skills.", dir=paths.root))
        os.chmod(stage_dir, 0o700)
        linked: list[dict[str, Any]] = []
        warnings: list[str] = []
        total_desc_bytes = 0
        try:
            for plugin_id, record in sorted(registry.items()):
                if not record.get("enabled"):
                    continue
                version = str(record.get("current_version", "")).strip()
                if not version:
                    continue
                version_dir = paths.plugin_version_dir(plugin_id, version).resolve()
                manifest_file = version_dir / MANIFEST_FILENAME
                if not manifest_file.is_file():
                    continue
                try:
                    manifest = load_manifest(manifest_file)
                except ValueError as exc:
                    warnings.append(f"{plugin_id}: 跳过无法解析清单的技能投影（{exc}）")
                    continue
                decl = manifest.contributes().get("declarative") or {}
                for skill in decl.get("skills") or ():
                    skill_name = skill["name"]
                    rel_path = skill["path"]
                    target = (version_dir / rel_path).resolve()
                    if not target.is_relative_to(version_dir) or not (target / "SKILL.md").is_file():
                        warnings.append(f"{plugin_id}/{skill_name}: 技能目录无效或缺少 SKILL.md，已跳过")
                        continue
                    description = skill_description(target / "SKILL.md")
                    desc_bytes = len(description.encode("utf-8"))
                    if desc_bytes > MAX_SINGLE_SKILL_DESC_BYTES:
                        warnings.append(f"{plugin_id}/{skill_name}: 技能描述达 {desc_bytes} B（超过上限 {MAX_SINGLE_SKILL_DESC_BYTES} B）")
                    total_desc_bytes += desc_bytes
                    link_name = f"{plugin_id}-{skill_name}"
                    os.symlink(target, stage_dir / link_name)
                    linked.append({
                        "plugin_id": plugin_id,
                        "name": skill_name,
                        "link": link_name,
                        "scopes": list(skill.get("scopes") or ("topic",)),
                        "description_bytes": desc_bytes,
                        "summary": index_summary(description),
                    })

            if total_desc_bytes > SKILL_BUDGET_WARN_BYTES:
                warnings.append(
                    f"已启用插件技能描述总计 {total_desc_bytes} B，超过警戒线 {SKILL_BUDGET_WARN_BYTES} B，建议关闭不常用插件"
                )

            live = paths.active_skills_dir
            index = ["# 插件技能索引（Covey 生成，启用、停用或升级插件时重写）", "",
                     *(f"- {item['plugin_id']}/{item['name']}：{item['summary'] or '（没有描述）'}"
                       f"（`{live / item['link'] / 'SKILL.md'}`）" for item in linked)]
            (stage_dir / INDEX_FILE).write_text("\n".join(index) + "\n", encoding="utf-8")
            backup = paths.root / f".active-skills-old.{os.getpid()}"
            if backup.exists() or backup.is_symlink():
                shutil.rmtree(backup, ignore_errors=True)
            if live.exists() or live.is_symlink():
                os.replace(live, backup)
            os.replace(stage_dir, live)
            if backup.exists() or backup.is_symlink():
                shutil.rmtree(backup, ignore_errors=True)
        except BaseException:
            shutil.rmtree(stage_dir, ignore_errors=True)
            raise
        return {
            "skills": linked,
            "total_description_bytes": total_desc_bytes,
            "warnings": warnings,
        }


def valid_panel_ids_for_manifest(manifest: Manifest) -> set[str] | None:
    """Return valid panel IDs for binding pruning: ``None`` wipes all bindings, ``set()`` keeps steer-only bindings."""
    if manifest.permissions.panel_open:
        return {p.id for p in manifest.panels}
    if manifest.permissions.topic_backend_steer:
        return set()
    return None


def _binding_files_for(paths: PluginPaths) -> list[Path]:
    """Return target ``topic-bindings.json`` paths: the explicit state dir's, or all registered services when CLI has none."""
    if paths.state_dir is not None:
        return [paths.topic_bindings_file]
    targets: list[Path] = []
    seen: set[Path] = set()
    if paths.topic_bindings_file.exists():
        resolved = paths.topic_bindings_file.resolve()
        targets.append(paths.topic_bindings_file)
        seen.add(resolved)
    services_dir = paths.data_home / "bridge-services" / "services"
    if services_dir.is_dir():
        for item in sorted(services_dir.glob("*.json")):
            manifest_obj = read_object(item)
            raw_state = str(manifest_obj.get("state_dir") or "").strip()
            if not raw_state:
                continue
            cand = Path(raw_state) / "plugins" / TOPIC_BINDINGS_FILE
            if cand.exists():
                resolved = cand.resolve()
                if resolved not in seen:
                    seen.add(resolved)
                    targets.append(cand)
    return targets


def _prune_binding_file(
    bindings_file: Path,
    plugin_id: str,
    valid_panel_ids: set[str] | None,
) -> int:
    if not bindings_file.exists():
        return 0
    removed_or_pruned = 0

    def apply(data: dict[str, Any]) -> dict[str, Any]:
        nonlocal removed_or_pruned
        raw = data.get("bindings") if isinstance(data.get("bindings"), dict) else {}
        kept: dict[str, Any] = {}
        for key, entry in raw.items():
            if not isinstance(entry, dict) or entry.get("plugin_id") != plugin_id:
                kept[key] = entry
                continue
            if valid_panel_ids is None:
                removed_or_pruned += 1
                continue
            raw_panels = entry.get("panel_ids")
            if raw_panels is None:
                kept[key] = entry
                continue
            if not isinstance(raw_panels, (list, tuple)):
                removed_or_pruned += 1
                continue
            if not raw_panels:
                kept[key] = entry
                continue
            prev_panels = [pid.strip() for pid in raw_panels if isinstance(pid, str) and pid.strip()]
            if not prev_panels or not valid_panel_ids:
                removed_or_pruned += 1
                continue
            next_panels = [pid for pid in prev_panels if pid in valid_panel_ids]
            if not next_panels:
                removed_or_pruned += 1
                continue
            if next_panels != list(raw_panels):
                removed_or_pruned += 1
                kept[key] = {**entry, "panel_ids": next_panels}
            else:
                kept[key] = entry
        return {"version": 1, "bindings": kept}

    ensure_private_dir(bindings_file.parent)
    with file_lock(bindings_file.with_name("topic-bindings.lock")):
        update_json(bindings_file, apply)
    return removed_or_pruned


def prune_topic_bindings(
    paths: PluginPaths,
    plugin_id: str,
    valid_panel_ids: set[str] | None = None,
) -> int:
    """Remove stale topic bindings for ``plugin_id`` (all when ``valid_panel_ids is None``; ``set()`` keeps steer-only)."""
    total = 0
    for target in _binding_files_for(paths):
        total += _prune_binding_file(target, plugin_id, valid_panel_ids)
    return total


def reconcile_plugin_topic_bindings(paths: PluginPaths, plugin_id: str) -> int:
    """Prune ``plugin_id`` bindings against its live enabled registry record and installed manifest."""
    try:
        record = get_installed(paths, plugin_id)
    except ValueError:
        return prune_topic_bindings(paths, plugin_id, None)
    if not record or not record.get("enabled"):
        return prune_topic_bindings(paths, plugin_id, None)
    version = str(record.get("current_version") or "").strip()
    if not version:
        return prune_topic_bindings(paths, plugin_id, None)
    try:
        manifest = installed_manifest(paths.plugin_version_dir(plugin_id, version))
    except (ManifestError, OSError, ValueError):
        return prune_topic_bindings(paths, plugin_id, None)
    if manifest is None:
        return prune_topic_bindings(paths, plugin_id, None)
    return prune_topic_bindings(paths, plugin_id, valid_panel_ids_for_manifest(manifest))


def reconcile_topic_bindings(paths: PluginPaths) -> int:
    """Reconcile all plugin entries in ``topic-bindings.json`` against currently enabled manifests."""
    targets = _binding_files_for(paths)
    if not targets:
        return 0
    plugin_ids: set[str] = set()
    for target in targets:
        raw = read_object(target).get("bindings")
        if not isinstance(raw, dict):
            continue
        for entry in raw.values():
            if isinstance(entry, dict):
                pid = str(entry.get("plugin_id") or "").strip()
                if pid:
                    plugin_ids.add(pid)
    total = 0
    for pid in sorted(plugin_ids):
        total += reconcile_plugin_topic_bindings(paths, pid)
    return total


def rebuild_active_panels(paths: PluginPaths) -> dict[str, Any]:
    """Atomically rebuild ``<COVEY_DATA_HOME>/plugins/active-panels/INDEX.md`` for enabled panel plugins."""
    ensure_private_dir(paths.root)
    ensure_private_dir(paths.active_panels_dir)
    lock_path = paths.root / "active-panels.lock"
    with file_lock(lock_path):
        registry = read_registry(paths)
        entries: list[dict[str, Any]] = []
        warnings: list[str] = []
        for plugin_id, record in sorted(registry.items()):
            if not record.get("enabled"):
                continue
            version = str(record.get("current_version", "")).strip()
            if not version:
                continue
            version_dir = paths.plugin_version_dir(plugin_id, version).resolve()
            manifest_file = version_dir / MANIFEST_FILENAME
            if not manifest_file.is_file():
                continue
            try:
                manifest = load_manifest(manifest_file)
            except ValueError as exc:
                warnings.append(f"{plugin_id}: 跳过无法解析清单的面板索引（{exc}）")
                continue
            if not manifest.panels:
                continue
            if not manifest.permissions.panel_open:
                warnings.append(f"{plugin_id}: 声明了面板但未授权 permissions.panel_open，已跳过索引")
                continue
            for panel in manifest.panels:
                clean_title = " ".join(panel.title.split())
                summary = index_summary(panel.description)
                deep_link = f"?panel={plugin_id}:{panel.id}"
                entries.append({
                    "plugin_id": plugin_id,
                    "panel_id": panel.id,
                    "title": clean_title,
                    "icon": panel.icon,
                    "placement": panel.placement,
                    "rpc_backend": panel.rpc_backend,
                    "mcp_server": panel.mcp_server,
                    "trigger_tools": list(panel.trigger_tools),
                    "auto_open": panel.auto_open,
                    "scopes": list(panel.scopes),
                    "summary": summary,
                    "deep_link": deep_link,
                })

        index_lines = [
            "# 插件面板索引（Covey 生成，启用、停用或升级插件时重写）",
            "",
            *(
                f"- {item['plugin_id']}:{item['panel_id']}（{item['title']}）："
                f"{item['summary'] or '（没有描述）'}（`{item['deep_link']}`）"
                for item in entries
            ),
        ]
        atomic_write_bytes(
            paths.active_panels_index_file,
            ("\n".join(index_lines) + "\n").encode("utf-8"),
            prefix=".INDEX.md.",
            notify=False,
        )
        return {
            "panels": entries,
            "warnings": warnings,
        }
