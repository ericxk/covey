"""Public model metadata from the Claude initialization response, never account data."""

from __future__ import annotations

import dataclasses
import logging
import re
import subprocess
import threading
import time

from covey.backends.claude.argv import stream_argv
from covey.backends.claude.process import ClaudeProcess
from covey.backends.gateway import connection
from covey.core import extensions, gateways, model_names, model_overrides
from covey.core.defaults import ULTRACODE, ULTRACODE_RUNS_AS
from covey.core.state import read_json, write_json

_LOCK = threading.RLock()
_CACHE = {}
EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max", ULTRACODE})
GATEWAY_ONLY_EFFORTS = frozenset({"none", "minimal"})
GATEWAY_EFFORTS = EFFORTS | GATEWAY_ONLY_EFFORTS
STANDARD_EFFORTS = ("low", "medium", "high", "xhigh", "max")


def levels_with_ultracode(efforts):
    """``efforts`` with ``ultracode`` added where ``xhigh`` is offered, as on Claude Code's own models. A model
    gateway's or an extension's model gets it too: ultracode is Claude Code's own orchestration on top of xhigh, so
    any model that takes xhigh runs it (the request upstream carries xhigh)."""
    efforts = list(efforts)
    return efforts + [ULTRACODE] if ULTRACODE_RUNS_AS in efforts and ULTRACODE not in efforts else efforts


def catalog_row(slug, display_name, description, efforts, default, *, resolved_model="", override_pinned=False):
    """One model of Claude's list."""
    row = {"slug": slug, "display_name": display_name, "description": description, "visibility": "list",
           "supported_reasoning_levels": [{"effort": effort} for effort in levels_with_ultracode(efforts)],
           "default_reasoning_level": default}
    if resolved_model:
        row["resolved_model"] = resolved_model
    if override_pinned:
        row["override_pinned"] = True
    return row


_VERSION_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9])\d+(?:\.\d+)*(?![A-Za-z0-9])")
_PARENS_SUFFIX_RE = re.compile(r"\s*(\([^()]+\))\s*$")


def resolve_display_name(slug: str, raw_display: str, description: str = "", resolved_model: str = "") -> str:
    """Enrich an unversioned Claude display name (e.g. ``Opus``) using ``description`` or ``resolvedModel``."""
    display = str(raw_display or slug).strip() or slug
    if slug == "default":
        return display
    suffix_match = _PARENS_SUFFIX_RE.search(display)
    base = display[:suffix_match.start()].strip() if suffix_match else display
    suffix = f" {suffix_match.group(1)}" if suffix_match else ""
    if _VERSION_TOKEN_RE.search(base):
        return display
    desc = str(description or "").strip()
    if desc and base:
        found = re.match(rf"^(?:Claude\s+)?{re.escape(base)}\s+(\d+(?:\.\d+)*)\b", desc, re.I)
        if found:
            return f"{base} {found.group(1)}{suffix}"
    for candidate in (resolved_model, slug):
        named = model_names.claude_version_name(candidate)
        if named:
            return f"{named}{suffix}"
    return display


# Claude Code lists a gateway's models (claude-opus-5, …) from one cache filed under the base URL it was
# fetched from, refreshed in the background, so a probe after another Claude Code fetched it from another base URL
# comes back without any of them (Opus 5 left the launch and 换配置 menus for minutes; turns behind a relay did that
# until they stopped fetching it). The last list that had
# them stands in for this long.
GATEWAY_KEEP = 24 * 3600


def keep_gateway_models(ctx, catalog, now=None):
    """``catalog`` with the gateway's models of the last probe that listed them, when this one lists none and
    that one was less than GATEWAY_KEEP ago; a probe that lists them is remembered. The gateway's models are the
    full model ids (claude-opus-5, or <gateway>/<model> where a gateway prefixes them); Claude Code's own entries
    are its tier aliases (default, opus, sonnet, haiku, fable)."""
    from covey.core import local_paths

    now = time.time() if now is None else now
    rows = {slug: row for slug, row in catalog.items() if "/" in slug or "-" in slug}
    if rows:
        write_json(local_paths.state_cache_file(ctx.state_dir, "native-models", "claude-gateway.json", for_write=True),
                   {"at": now, "models": rows}, ensure_ascii=False)
        return catalog
    try:
        saved = read_json(local_paths.state_cache_file(ctx.state_dir, "native-models", "claude-gateway.json"))
        if 0 <= now - saved["at"] <= GATEWAY_KEEP and isinstance(saved["models"], dict):
            return {**catalog, **saved["models"]}
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return catalog


def normalize_catalog(info):
    rows = info.get("models")
    if not isinstance(rows, list) or not rows:
        raise ValueError("Claude 没有返回可用模型目录，请检查 CLI 版本和授权")
    catalog = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("value"), str) or not row["value"].strip():
            raise ValueError("Claude 模型目录格式无效")
        slug = row["value"]
        if slug in catalog:
            raise ValueError("Claude 模型目录包含重复标识")
        # A level this release does not know (a newer Claude Code's) is left off that model, never the whole list: one
        # unknown value used to take every Claude model off the launch card of a new install, which has no older list.
        raw = row.get("supportedEffortLevels", [])
        known = [x for x in raw if isinstance(x, str) and x in EFFORTS] if isinstance(raw, list) else []
        levels = list(dict.fromkeys(known)) if row.get("supportsEffort") is True else []
        description = str(row.get("description") or "")
        resolved_model = str(row.get("resolvedModel") or "").strip()
        display_name = resolve_display_name(slug, str(row.get("displayName") or slug), description, resolved_model)
        override_pinned = model_overrides.custom_override_from_description(description) is not None
        catalog[slug] = catalog_row(slug, display_name, description, levels, "",
                                    resolved_model=resolved_model, override_pinned=override_pinned)  # Do not invent a model's default effort.
    return catalog


def cached_catalog(ctx):
    """Return a copy of the warm in-memory Claude catalog for ``ctx`` without spawning a CLI probe, or {}."""
    state_dir = getattr(ctx, "state_dir", None)
    workdir = getattr(ctx, "workdir", None)
    backend_cmd = getattr(ctx, "backend_cmd", None)
    if state_dir is None or workdir is None or not backend_cmd:
        return {}
    key = (str(state_dir), str(workdir), tuple(backend_cmd))
    with _LOCK:
        cached = _CACHE.get(key)
        if not cached or time.monotonic() - cached[0] >= 60:
            return {}
        return {
            k: {**v, "supported_reasoning_levels": [dict(x) for x in v["supported_reasoning_levels"]]}
            for k, v in cached[1].items()
        }


def saved_native_models(ctx):
    """Claude Code's own models (its tier aliases: no "/" or "-", see keep_gateway_models) in the launch list last
    written (app/launch_models.py refresh_catalog), as catalog rows; {} when there is none."""
    from covey.core import local_paths

    state_dir = getattr(ctx, "state_dir", None)
    if not state_dir:
        return {}
    try:
        saved = read_json(local_paths.state_cache_file(state_dir, "launch-models", "claude.json"))["models"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    if not isinstance(saved, dict):
        return {}
    return {slug: catalog_row(slug, row.get("display_name") or slug, "", row.get("levels") or (), row.get("default") or "")
            for slug, row in saved.items() if isinstance(row, dict) and "/" not in slug and "-" not in slug}


def model_catalog(backend, ctx, env, *, refresh=False):
    key = (str(ctx.state_dir), str(ctx.workdir), tuple(ctx.backend_cmd))
    with _LOCK:
        cached = _CACHE.get(key)
        if not refresh and cached and time.monotonic() - cached[0] < 60:
            return {
                k: {**v, "supported_reasoning_levels": [dict(x) for x in v["supported_reasoning_levels"]]}
                for k, v in cached[1].items()
            }
        _CACHE.pop(key, None)
        # A fresh context prevents catalog controls from claiming a task's SID
        # or process. Bounded initialization does not submit a model request.
        # The launch-catalog thread (``refresh``) waits longer: at load ~420 Claude Code took over 30 s to answer
        # (the launch card lost its Claude models).
        # It keeps only --claude-login-shell: the probe starts claude as the turns do.
        probe = dataclasses.replace(ctx, timeout=60 if refresh else 30,
                                    options={"login_shell": True} if ctx.options.get("login_shell") else {})
        process = ClaudeProcess(stream_argv(backend, probe, catalog=True), probe, env)
        try:
            info = process.initialize()
            catalog = keep_gateway_models(probe, normalize_catalog(info))
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("Claude 模型目录查询超时，请稍后刷新") from exc
        finally:
            if not process.close():
                raise RuntimeError("Claude 模型目录进程清理未确认")
        if refresh:
            _record_override_diagnostics(backend, probe, env, info)
        _CACHE[key] = (time.monotonic(), catalog)
        return {
            k: {**v, "supported_reasoning_levels": [dict(x) for x in v["supported_reasoning_levels"]]}
            for k, v in catalog.items()
        }


def _tier_resolved_models(info: dict) -> dict[str, str]:
    found: dict[str, str] = {}
    for row in (info.get("models") if isinstance(info, dict) else None) or ():
        if not isinstance(row, dict):
            continue
        slug = str(row.get("value") or "").strip().lower()
        resolved = str(row.get("resolvedModel") or "").strip()
        if slug in model_overrides.TIER_LABELS and resolved:
            found[slug] = resolved
    return found


def _record_override_diagnostics(backend, probe, env: dict, info: dict) -> None:
    """Persist public wrapper/env override comparison metadata during background refresh; never breaks catalog refresh."""
    from covey.core.model_settings import command_fingerprint

    try:
        wrapper_pins: dict[str, str] = {}
        for row in (info.get("models") if isinstance(info, dict) else None) or ():
            if not isinstance(row, dict):
                continue
            parsed = model_overrides.custom_override_from_description(str(row.get("description") or ""))
            if parsed is not None:
                slug = str(row.get("value") or parsed[0]).strip().lower()
                resolved = str(row.get("resolvedModel") or parsed[1]).strip()
                if slug in model_overrides.TIER_LABELS and resolved:
                    wrapper_pins[slug] = resolved
        env_overrides = model_overrides.extract_model_override_env(env)
        native_defaults: dict[str, str] = {}
        cache_key = [str(command_fingerprint(probe.backend_cmd)), [[k, v] for k, v in sorted(env_overrides.items())]]
        previous = model_overrides.read_refresh_cache(probe.state_dir)
        if not env_overrides and not wrapper_pins:
            native_defaults = _tier_resolved_models(info)
        elif env_overrides:
            if previous.get("cache_key") == cache_key and isinstance(previous.get("native_defaults"), dict):
                native_defaults = dict(previous["native_defaults"])
            else:
                clean_env = dict(env)
                model_overrides.strip_model_override_env(clean_env)
                clean_proc = ClaudeProcess(stream_argv(backend, probe, catalog=True), probe, clean_env)
                try:
                    native_defaults = _tier_resolved_models(clean_proc.initialize())
                except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as exc:
                    LOG.warning("claude clean-env override baseline skipped: %s", type(exc).__name__)
                finally:
                    clean_proc.close()
        elif isinstance(previous.get("native_defaults"), dict):
            native_defaults = dict(previous["native_defaults"])
        model_overrides.write_refresh_cache(probe.state_dir, {
            "checked_at": time.time(),
            "cache_key": cache_key,
            "native_defaults": native_defaults,
            "wrapper_pins": wrapper_pins,
        })
    except Exception as exc:  # noqa: BLE001 - diagnostic cache never interrupts catalog refresh
        LOG.warning("claude override diagnostics skipped: %s", type(exc).__name__)


LOG = logging.getLogger(__name__)
_REPORTED = set()  # What was logged already, so a bad row or a failing hook is one line, not one per refresh.
EXTENSION_MODELS_TIMEOUT = 5.0


def _report(key, message):
    if key not in _REPORTED:
        _REPORTED.add(key)
        LOG.warning("%s", message)


def extension_models():
    """The rows of the enabled packages' ``claude_models`` hooks (``models() -> list of catalog_row``). A row is kept
    only when its slug starts with a prefix the same package's PROVIDERS declare for the Claude Harness, so
    core/providers.py can label it; the rest is dropped with one log line. A hook that raises or takes longer than
    EXTENSION_MODELS_TIMEOUT adds nothing."""
    rows = {}
    for extension in extensions.manifests():
        if "claude_models" not in extension.hooks:
            continue
        prefixes = [p["prefix"] for p in extension.providers if p.get("harness") == "claude" and p.get("prefix")]
        found, failed = [], []

        def ask(package=extension.package):
            try:
                found.extend(dict(row) for row in extensions.hook_module(package, "claude_models").models())
            except Exception as error:  # noqa: BLE001: an extension's failure must not touch the native catalog.
                failed.append(error)

        worker = threading.Thread(target=ask, daemon=True)
        worker.start()
        worker.join(EXTENSION_MODELS_TIMEOUT)
        if worker.is_alive() or failed:
            why = "timed out" if worker.is_alive() else f"{type(failed[0]).__name__}: {failed[0]}"
            _report((extension.package, "hook"), f"extension {extension.package!r} claude_models gave no models ({why})")
            continue
        for row in found:
            slug = row.get("slug") if isinstance(row, dict) else None
            levels = row.get("supported_reasoning_levels") if isinstance(row, dict) else None
            if (not isinstance(slug, str) or not isinstance(levels, list)
                    or not any(slug.startswith(prefix) for prefix in prefixes)):
                _report((extension.package, str(slug)), f"extension {extension.package!r} claude_models row {slug!r} "
                        "dropped: its slug must start with a prefix its PROVIDERS declare for claude")
            elif slug not in rows:
                rows[slug] = row
    return rows


def gateway_models(ctx, refresh: bool = False) -> dict:
    """Unified model gateways (core/gateways.py) matching ``claude``, formatted as Claude catalog rows."""
    state_dir = getattr(ctx, "state_dir", None)
    if not state_dir:
        return {}
    rows = {}
    for gateway in gateways.for_harness("claude"):
        if not gateway.prefix:
            continue
        try:
            fetched = connection.catalog_for_harness(gateway, state_dir, "claude", refresh=refresh)
        except ValueError:
            continue
        _proto, bridged = gateway.wire_for("claude")
        for model, row in fetched.items():
            slug = gateway.prefix + model
            if slug in rows:
                continue
            raw_levels = [
                item["effort"] for item in row.get("supported_reasoning_levels") or []
                if isinstance(item, dict) and item.get("effort") in GATEWAY_EFFORTS
            ]
            # A row that lists no levels gets the standard ones when bridged or when the directory names no protocols;
            # one whose list is empty is a model without reasoning (connection.parse_catalog) and gets none.
            standard = (bridged or gateway.protocol_mode == "default") and not row.get("no_reasoning")
            levels = raw_levels or (list(STANDARD_EFFORTS) if standard else [])
            display = str(row.get("display_name") or model) + f" ({gateway.display})"
            desc = str(row.get("description") or gateway.display)
            default = str(row.get("default_reasoning_level") or "")
            rows[slug] = catalog_row(slug, display, desc, levels, default if default in levels else "")
    return rows


def with_extension_models(catalog):
    """``catalog`` with the extensions' models added after its own; a slug the catalog has stays as it is."""
    try:
        extra = extension_models()
    except Exception as error:  # noqa: BLE001: the manifests failing to load is reported where they are used.
        _report(("manifests", type(error).__name__), f"claude_models skipped: {error}")
        return catalog
    return {**catalog, **{slug: row for slug, row in extra.items() if slug not in catalog}} if extra else catalog
