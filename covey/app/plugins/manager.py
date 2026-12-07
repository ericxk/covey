"""High-level PluginManager coordinating store, secrets, markets, supervisor, auth flow and startup reconciliation.

Designed to be attached as a lazy part of the Bridge without touching ``app/unified.py`` startup in this step.
Also exposes ``PluginStaticView`` for ``task_runner=True`` processes so per-turn runners read static manifests
and ``active-skills/`` with zero child process spawns.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from covey.app.plugins.auth_flow import AuthFlowManager
from covey.app.plugins.supervisor import PluginSupervisor
from covey.core import (
    extensions,
    plugin_catalog,
    plugin_manifest,
    plugin_market,
    plugin_ops,
    plugin_rpc,
    plugin_secrets,
    plugin_store,
)

LOG = logging.getLogger(__name__)

UPGRADE_OBSERVE_SECONDS = 35.0
ON_CALL_PROBE_TIMEOUT = 10.0


class PluginStaticView:
    """Zero-process read-only view of installed plugins and ``active-skills/`` for ``task_runner=True``."""

    def __init__(self, paths: plugin_store.PluginPaths):
        self.paths = paths

    def enabled_manifests(self) -> list[plugin_manifest.Manifest]:
        """Load static ``covey-plugin.json`` manifests for all enabled plugins without spawning any process."""
        out: list[plugin_manifest.Manifest] = []
        for plugin_id, record in sorted(plugin_store.read_registry(self.paths).items()):
            if not record.get("enabled"):
                continue
            version = str(record.get("current_version", "")).strip()
            if not version:
                continue
            version_dir = self.paths.plugin_version_dir(plugin_id, version)
            if (version_dir / plugin_manifest.MANIFEST_FILENAME).is_file():
                try:
                    out.append(plugin_manifest.load_manifest(version_dir))
                except plugin_manifest.ManifestError as exc:
                    LOG.warning("skipping unreadable manifest for %s: %s", plugin_id, exc)
        return out

    def active_skills_dir(self) -> Path:
        return self.paths.active_skills_dir


class PluginManager:
    """Central backend coordinator for installed plugins, dual markets, multi-step login and runtime health."""

    def __init__(
        self,
        paths: plugin_store.PluginPaths,
        *,
        covey_version: str = plugin_market.DEFAULT_COVEY_VERSION,
        repo_root: Path = extensions.ROOT,
        supervisor: PluginSupervisor | None = None,
    ):
        self.paths = paths
        self.covey_version = covey_version
        self.repo_root = repo_root
        self.supervisor = supervisor or PluginSupervisor(paths, covey_version=covey_version)
        self.auth = AuthFlowManager(paths, self.supervisor)

    def reconcile_on_startup(self) -> dict[str, Any]:
        """Reconcile interrupted uninstalls, orphaned ops, expired previews, auth state and runtime records."""
        plugin_store.ensure_layout(self.paths)
        uninstalls = plugin_market.reconcile_uninstalls(self.paths)
        settled_ops = plugin_ops.reconcile_ops_on_startup(self.paths)
        expired_previews = plugin_market.cleanup_expired_previews(self.paths)
        self.auth.clear_temp_state_on_startup()
        reset_runtime = self.supervisor.reconcile_runtime_on_startup()
        skills = plugin_store.rebuild_active_skills(self.paths)
        return {
            "uninstalls": uninstalls,
            "settled_ops": len(settled_ops),
            "expired_previews": expired_previews,
            "reset_runtime": reset_runtime,
            "skills_count": len(skills["skills"]),
        }

    def start(self, background: bool = True) -> dict[str, Any]:
        """Reconcile disk state and launch enabled ``on_startup`` plugins asynchronously."""
        report = self.reconcile_on_startup()
        self.supervisor.start_all_on_startup(background=background)
        return report

    def close(self) -> dict[str, bool]:
        """Stop all running plugins cleanly within the Bridge shutdown budget."""
        return self.supervisor.stop_all()

    def preview_install(self, target: str, market_id: str = "", include_official: bool = True) -> dict[str, Any]:
        """Step 1: verify package SHA-256, manifest and permissions into a staged plan."""
        return plugin_market.preview_install(
            self.paths,
            target,
            market_id=market_id,
            covey_version=self.covey_version,
            include_official=include_official,
        )

    def commit_install(
        self,
        plan_id: str,
        plan_hash: str,
        *,
        risk_acknowledged: bool = False,
        enable_after: bool = True,
        install_deps: bool = True,
        observe_seconds: float = UPGRADE_OBSERVE_SECONDS,
    ) -> dict[str, Any]:
        """Step 2: commit a previewed install or upgrade with health verification and auto-rollback on upgrade."""
        stage_root = self.paths.staging_dir / plan_id
        from covey.core.state import read_object
        plan = read_object(stage_root / "plan.json")
        plugin_id = str(plan.get("plugin_id", "unknown"))
        is_upgrade = bool(plan.get("is_upgrade", False))
        kind = "upgrade" if is_upgrade else "install"
        op = plugin_ops.start_op(self.paths, plugin_id, kind, ("stop", "install", "start"))
        op_id = op["op_run_id"]

        was_enabled = False
        if is_upgrade:
            prev_rec = plugin_store.get_installed(self.paths, plugin_id)
            was_enabled = bool(prev_rec and prev_rec.get("enabled"))
            plugin_ops.update_step(self.paths, op_id, "stop", "running")
            self.supervisor.stop_plugin(plugin_id)
            plugin_ops.update_step(self.paths, op_id, "stop", "done")
        else:
            plugin_ops.update_step(self.paths, op_id, "stop", "skipped")

        plugin_ops.update_step(self.paths, op_id, "install", "running")
        try:
            result = plugin_market.commit_install(
                self.paths,
                plan_id,
                plan_hash,
                risk_acknowledged=risk_acknowledged,
                enable_after=was_enabled if is_upgrade else enable_after,
                install_deps=install_deps,
            )
        except Exception as exc:  # noqa: BLE001
            plugin_ops.update_step(self.paths, op_id, "install", "failed", error=str(exc))
            plugin_ops.finish_op(self.paths, op_id, "failed", error=str(exc), retryable=True)
            raise
        plugin_ops.update_step(self.paths, op_id, "install", "done")

        record = result["record"]
        needs_login = result.get("next_action") == "auth"
        should_start = bool(record.get("enabled")) and not needs_login and record.get("runtime_kind") != "declarative"

        if not should_start:
            plugin_ops.update_step(self.paths, op_id, "start", "skipped")
            plugin_ops.finish_op(self.paths, op_id, "succeeded", next_action=result.get("next_action", ""))
            return {**result, "op_run_id": op_id, "rolled_back": False}

        plugin_ops.update_step(self.paths, op_id, "start", "running")
        activation = str(record.get("activation", "on_call"))
        try:
            if is_upgrade:
                self._verify_upgraded_plugin(plugin_id, activation, observe_seconds=observe_seconds)
            elif activation == "on_startup":
                self.supervisor.start_plugin(plugin_id)
        except Exception as exc:  # noqa: BLE001
            err_msg = str(exc)
            plugin_ops.update_step(self.paths, op_id, "start", "failed", error=err_msg)
            if is_upgrade and record.get("previous_version"):
                rb = self._auto_rollback_upgrade(plugin_id, was_enabled=was_enabled)
                plugin_ops.finish_op(
                    self.paths,
                    op_id,
                    "failed",
                    error=f"新版本健康检查失败，已自动回滚至 {rb['current_version']}：{err_msg}",
                    retryable=False,
                )
                return {
                    "ok": False,
                    "plugin_id": plugin_id,
                    "rolled_back": True,
                    "current_version": rb["current_version"],
                    "skipped_versions": rb["skipped_versions"],
                    "error": err_msg,
                    "op_run_id": op_id,
                }
            plugin_ops.finish_op(self.paths, op_id, "failed", error=err_msg, retryable=True)
            raise

        plugin_ops.update_step(self.paths, op_id, "start", "done")
        plugin_ops.finish_op(self.paths, op_id, "succeeded", next_action=result.get("next_action", ""))
        return {**result, "op_run_id": op_id, "rolled_back": False}

    def _verify_upgraded_plugin(self, plugin_id: str, activation: str, observe_seconds: float) -> None:
        if activation == "on_call":
            # Short probe for on_call upgrades: initialize + ping within 10s, then gracefully stop.
            self.supervisor.start_plugin(plugin_id)
            try:
                self.supervisor.call(plugin_id, "ping", {}, timeout=ON_CALL_PROBE_TIMEOUT)
            finally:
                self.supervisor.stop_plugin(plugin_id)
            return

        # Resident on_startup plugin: start and observe for observe_seconds (default 35s).
        self.supervisor.start_plugin(plugin_id)
        deadline = time.monotonic() + max(0.0, float(observe_seconds))
        managed = self.supervisor.get_managed(plugin_id)
        while time.monotonic() < deadline:
            snap = managed.snapshot()
            if snap["status"] in ("error", "error_paused", "incompatible") or not snap["pid_alive"]:
                raise RuntimeError(snap["last_error"] or f"升级观察期内异常退出（status={snap['status']}）")
            time.sleep(min(0.2, max(0.01, deadline - time.monotonic())))
        self.supervisor.call(plugin_id, "ping", {}, timeout=5.0)

    def _auto_rollback_upgrade(self, plugin_id: str, was_enabled: bool) -> dict[str, Any]:
        self.supervisor.stop_plugin(plugin_id)
        self.supervisor.reset_circuit(plugin_id)
        rb = plugin_market.rollback_plugin(self.paths, plugin_id, record_bad_version=True)
        record = rb["record"]
        if was_enabled and record.get("activation") == "on_startup":
            try:
                self.supervisor.start_plugin(plugin_id)
            except Exception as exc:  # noqa: BLE001
                LOG.warning("failed to restart rolled-back plugin %s: %s", plugin_id, exc)
        return rb

    def rollback_plugin(self, plugin_id: str) -> dict[str, Any]:
        """Manual single-step rollback to ``previous_version``."""
        op = plugin_ops.start_op(self.paths, plugin_id, "rollback", ("stop", "install", "start"))
        op_id = op["op_run_id"]
        plugin_ops.update_step(self.paths, op_id, "stop", "running")
        self.supervisor.stop_plugin(plugin_id)
        self.supervisor.reset_circuit(plugin_id)
        plugin_ops.update_step(self.paths, op_id, "stop", "done")
        plugin_ops.update_step(self.paths, op_id, "install", "running")
        try:
            rb = plugin_market.rollback_plugin(self.paths, plugin_id, record_bad_version=False)
        except Exception as exc:  # noqa: BLE001
            plugin_ops.update_step(self.paths, op_id, "install", "failed", error=str(exc))
            plugin_ops.finish_op(self.paths, op_id, "failed", error=str(exc), retryable=True)
            raise
        plugin_ops.update_step(self.paths, op_id, "install", "done")
        record = rb["record"]
        if record.get("enabled") and record.get("activation") == "on_startup" and record.get("runtime_kind") != "declarative":
            plugin_ops.update_step(self.paths, op_id, "start", "running")
            self.supervisor.start_plugin(plugin_id)
            plugin_ops.update_step(self.paths, op_id, "start", "done")
        else:
            plugin_ops.update_step(self.paths, op_id, "start", "skipped")
        plugin_ops.finish_op(self.paths, op_id, "succeeded")
        return {**rb, "op_run_id": op_id}

    def uninstall_plugin(self, plugin_id: str, keep_data: bool = True) -> dict[str, Any]:
        """Stop subprocess, wipe secret redactor state and execute two-phase uninstall with mandatory secret shred."""
        op = plugin_ops.start_op(self.paths, plugin_id, "uninstall", ("stop", "remove"))
        op_id = op["op_run_id"]
        plugin_ops.update_step(self.paths, op_id, "stop", "running")
        self.supervisor.clear_plugin(plugin_id)
        plugin_ops.update_step(self.paths, op_id, "stop", "done")
        plugin_ops.update_step(self.paths, op_id, "remove", "running")
        try:
            result = plugin_market.uninstall_plugin(self.paths, plugin_id, keep_data=keep_data)
        except Exception as exc:  # noqa: BLE001
            plugin_ops.update_step(self.paths, op_id, "remove", "failed", error=str(exc))
            plugin_ops.finish_op(self.paths, op_id, "failed", error=str(exc), retryable=True)
            raise
        plugin_ops.update_step(self.paths, op_id, "remove", "done")
        plugin_ops.finish_op(self.paths, op_id, "succeeded")
        return {**result, "op_run_id": op_id}

    def enable_plugin(self, plugin_id: str) -> dict[str, Any]:
        """Hot-enable an installed v1 plugin (clearing any crash circuit breaker) and start if ``on_startup``."""
        record = plugin_store.set_enabled(self.paths, plugin_id, True)
        plugin_store.rebuild_active_skills(self.paths)
        self.supervisor.reset_circuit(plugin_id)
        if record.get("runtime_kind") != "declarative" and record.get("activation") == "on_startup":
            snap = self.supervisor.start_plugin(plugin_id)
        else:
            managed = self.supervisor.get_managed(plugin_id)
            with managed.lock:
                managed.status = "running" if record.get("runtime_kind") == "declarative" else "stopped"
            snap = managed.snapshot()
        return {"ok": True, "plugin_id": plugin_id, "enabled": True, "runtime": snap}

    def disable_plugin(self, plugin_id: str) -> dict[str, Any]:
        """Hot-disable an installed v1 plugin, stopping its process group and removing active skill links."""
        plugin_store.set_enabled(self.paths, plugin_id, False)
        snap = self.supervisor.stop_plugin(plugin_id, mark_disabled=True)
        plugin_store.rebuild_active_skills(self.paths)
        return {"ok": True, "plugin_id": plugin_id, "enabled": False, "runtime": snap}

    def save_config(
        self,
        plugin_id: str,
        new_config: dict[str, Any],
        *,
        secret_updates: Mapping[str, str | None] | None = None,
        run_check: bool = True,
    ) -> dict[str, Any]:
        """Validate, probe via ``settings.check``, run Fail-Closed ``SetConfigClearing`` and notify live plugin."""
        record = plugin_store.get_installed(self.paths, plugin_id)
        if record is None:
            raise KeyError(f"未安装插件: {plugin_id}")
        manifest = plugin_manifest.load_manifest(
            self.paths.plugin_version_dir(plugin_id, str(record["current_version"]))
        )
        managed = self.supervisor.get_managed(plugin_id)
        current_status = managed.snapshot()["status"]

        if run_check and record.get("enabled") and manifest.settings_check.enabled and new_config and current_status != "needs_setup":
            candidate_secrets = {k: v for k, v in (secret_updates or {}).items() if isinstance(v, str) and v}
            probe = self.supervisor.check_settings(plugin_id, new_config, candidate_secrets=candidate_secrets)
            if not probe["ok"]:
                return {"ok": False, "message": probe["message"], "cleared_secrets": []}

        saved, cleared = plugin_secrets.save_config_with_clearing(
            self.paths,
            plugin_id,
            manifest,
            new_config,
            secret_updates=secret_updates,
        )
        updated_secrets = plugin_secrets.read_plugin_secrets(self.paths, plugin_id) if manifest.secrets else {}
        managed.log_ring.set_secrets(updated_secrets.values())

        with managed.lock:
            client = managed.client
        if client is not None and client.is_alive and client.initialized:
            try:
                client.notify("config.update", {"config": saved, "secrets": updated_secrets})
            except plugin_rpc.PluginRpcError as exc:
                managed.log_ring.append(f"推送配置更新失败: {exc}", source="host", level="warn")
        return {
            "ok": True,
            "config": saved,
            "cleared_secrets": cleared,
            "secrets": plugin_secrets.describe_secrets(manifest.secrets, updated_secrets),
        }

    def list_plugins(self, env_map: dict[str, str] | None = None, include_official: bool = True) -> dict[str, Any]:
        """Return the unified plugin catalog combining v1 plugins, ``core_hook`` projections and runtime states."""
        updates = plugin_market.check_available_updates(self.paths, include_official=include_official)
        return plugin_catalog.unified_catalog(
            self.paths,
            env_map=env_map,
            repo_root=self.repo_root,
            runtime_states=self.supervisor.all_snapshots(),
            market_updates=updates,
            covey_version=self.covey_version,
        )

    def tail_logs(self, plugin_id: str, *, after_seq: int = 0, limit: int = 200,
                  source: str = "", query: str = "") -> dict[str, Any]:
        return self.supervisor.log_ring(plugin_id).tail(after_seq=after_seq, limit=limit, source=source, query=query)

    def health_snapshot(self) -> dict[str, dict[str, Any]]:
        return self.supervisor.health_snapshot()
