"""Runtime failover state and multi-subpool matching for scheduler roles (butler and project leads).

Static backup selection lives in ``main-thread.json`` (``core/butler_settings.py`` ``FallbackChoice``, disabled by
default). Runtime activation lives separately in ``<state>/scheduler-failover.json`` under its own lock so the owner's
primary preference is never overwritten and can be restored with one click or by editing the primary setting.
"""
from __future__ import annotations

import re
import time
from pathlib import Path

from covey.core import gateways, providers, quota
from covey.core.limit_reset import cooldown_words, remaining_words, reset_clock
from covey.core.locks import resource_lock
from covey.core.state import Unreadable, read_for_write, read_object, write_json

FILE = "scheduler-failover.json"
LOCK_NAME = "scheduler-failover"
AGY_ACCOUNTS_FOLDER = "agy-accounts"
SCHEMA = 1

# Sustained rate-limit thresholds: quota exhaustion fails over immediately once the subpool matches;
# transient 429s require either a prior retry, a multi-minute reset window, or repeated hits on the same pool.
RATE_STREAK_WINDOW = 600
RATE_STREAK_THRESHOLD = 2
SUSTAINED_RESET_SECONDS = 120
STREAK_JOBS_KEPT = 8

AGY_3P_RE = re.compile(r"(?:claude|gpt|o1|o3|o4|codex|opus|sonnet|haiku)", re.I)
AGY_GEMINI_RE = re.compile(r"gemini", re.I)
POOL_MENTION_GEMINI = re.compile(r"\bgemini\b", re.I)
POOL_MENTION_3P = re.compile(r"\b(?:3p|claude|gpt|opus|sonnet|haiku)\b", re.I)


def path(state_dir) -> Path:
    """Path to ``<state>/scheduler-failover.json``."""
    return Path(state_dir) / FILE


def _triple(mapping) -> dict:
    if not isinstance(mapping, dict):
        return {"harness": "", "model": "", "effort": ""}
    raw_harness = mapping["harness"] if "harness" in mapping else mapping.get("harness_id", "")
    harness = str(raw_harness or "").strip()
    model = str(mapping.get("model") or "").strip()
    effort = str(mapping.get("effort") or "").strip()
    return {"harness": harness, "model": model, "effort": effort}


def read(state_dir) -> dict:
    """Current persisted failover record ({} when absent or invalid)."""
    raw = read_object(path(state_dir))
    return raw if isinstance(raw, dict) else {}


def _agy_group(state_dir, model: str) -> str:
    """Resolve an Antigravity model's subpool group (``gemini`` vs ``3p`` or custom group from state)."""
    name = str(model or "").strip()
    saved = read_object(Path(state_dir) / AGY_ACCOUNTS_FOLDER / "state.json")
    groups = saved.get("groups") if isinstance(saved.get("groups"), dict) else {}
    if name and isinstance(groups.get(name), str) and groups[name].strip():
        return groups[name].strip()
    if name and AGY_3P_RE.search(name):
        return "3p"
    return "gemini"


def pool_identity(state_dir, harness: str, model: str) -> dict:
    """Canonical subpool identity for ``(harness, model)`` so unrelated healthy pools are never mis-switched."""
    h = str(harness or "").strip()
    m = str(model or "").strip()
    provider = providers.provider_of(h, m) if h else None
    gw = gateways.quota_gateway(h, m) if h else None
    external = provider is not None and bool(provider.prefix) and not bool(provider.own_login)
    if external:
        key = f"gateway:{gw.name}" if gw is not None else f"{h}:provider:{provider.key}"
        return {
            "key": key,
            "harness": h,
            "group": provider.key,
            "provider": provider.key,
            "gateway": gw.name if gw is not None else "",
            "own_login": False,
        }
    if h == "agy":
        group = _agy_group(state_dir, m)
        return {
            "key": f"agy:{group}",
            "harness": h,
            "group": group,
            "provider": "",
            "gateway": "",
            "own_login": True,
        }
    if gw is not None:
        return {
            "key": f"gateway:{gw.name}",
            "harness": h,
            "group": gw.name,
            "provider": provider.key if provider is not None else "",
            "gateway": gw.name,
            "own_login": True,
        }
    return {
        "key": f"{h}:own" if h else "",
        "harness": h,
        "group": "",
        "provider": provider.key if provider is not None else "",
        "gateway": "",
        "own_login": True,
    }


def _model_matches_key(model: str, candidate: str) -> bool:
    m = str(model or "").strip().lower()
    c = str(candidate or "").strip().lower()
    if not m or not c:
        return False
    if "/" in m:
        m = m.rsplit("/", 1)[1]
    return m == c or c in m or m in c


def subpool_health(snapshot: dict, model: str, now: float | None = None) -> dict | None:
    """Inspect a multi-subpool quota ``snapshot`` for ``model`` alone.

    Returns ``{"matched": bool, "usable": int, "total": int, "next_available_at": float | None, "other_spent": bool}``
    when the snapshot splits accounts by model or named subpools; returns ``None`` for a single flat shared pool.
    """
    if not isinstance(snapshot, dict):
        return None
    accounts = snapshot.get("accounts")
    if not isinstance(accounts, list) or not accounts:
        return None
    now = time.time() if now is None else now
    pooled = snapshot.get("pooled") is not False
    if not pooled:
        matched = []
        for a in accounts:
            if not isinstance(a, dict):
                continue
            label = a["alias"] if "alias" in a else a.get("name", "")
            if _model_matches_key(model, label):
                matched.append(a)
        other_spent = any(
            isinstance(a, dict) and a not in matched and a.get("state") in (quota.SPENT, quota.COOLING)
            for a in accounts
        )
        if not matched:
            return {"matched": False, "usable": 0, "total": 0, "next_available_at": None, "other_spent": other_spent}
        usable = sum(1 for a in matched if a.get("state") == quota.OK)
        backs = [float(a["available_at"]) for a in matched if isinstance(a.get("available_at"), (int, float)) and float(a["available_at"]) > now]
        return {
            "matched": True,
            "usable": usable,
            "total": len(matched),
            "next_available_at": min(backs) if usable == 0 and backs else None,
            "other_spent": other_spent,
        }
    # Check named per-account subpools (e.g. accounts[].pools with distinct pool keys).
    named_pools = [
        p for a in accounts if isinstance(a, dict)
        for p in (a.get("pools") or ())
        if isinstance(p, dict) and str(p.get("key") or "").strip()
    ]
    distinct_keys = {str(p.get("key")).strip().lower() for p in named_pools}
    if len(distinct_keys) < 2:
        return None
    matched_pools = [p for p in named_pools if _model_matches_key(model, p.get("key") or "") or _model_matches_key(model, p.get("label") or "")]
    if not matched_pools:
        return None
    usable = sum(1 for p in matched_pools if p.get("state") == quota.OK)
    backs = [float(p["available_at"]) for p in matched_pools if isinstance(p.get("available_at"), (int, float)) and float(p["available_at"]) > now]
    other_spent = any(p not in matched_pools and p.get("state") in (quota.SPENT, quota.COOLING) for p in named_pools)
    return {
        "matched": True,
        "usable": usable,
        "total": len(matched_pools),
        "next_available_at": min(backs) if usable == 0 and backs else None,
        "other_spent": other_spent,
    }


def _agy_group_healthy(state_dir, group: str, now: float) -> bool | None:
    """Whether ``agy`` account pool ``group`` has usable accounts right now (None when no snapshot exists)."""
    entry = quota.Store(state_dir).read(f"agy-{group}")
    snap = entry.get("snapshot") if isinstance(entry, dict) else None
    if not isinstance(snap, dict):
        return None
    ok_at = float(entry.get("ok_at") or 0)
    ttl = float(snap.get("ttl") or quota.MIN_TTL)
    if ok_at <= 0 or now - ok_at > max(ttl * 2, 600):
        return None
    counted = quota.pool(snap)
    if counted["total"] <= 0:
        return None
    return counted["usable"] > 0


def error_matches_active_pool(state_dir, harness: str, model: str, record: dict, *, claude_snapshot=None, now=None) -> tuple[bool, str]:
    """Verify that the failure ``record`` truly hit the active model's subpool (preventing false failover)."""
    now = time.time() if now is None else now
    active_pool = pool_identity(state_dir, harness, model)
    raw_backend = record["backend"] if "backend" in record else record.get("harness_id", "")
    record_backend = str(raw_backend or "").strip()
    record_model = str(record.get("model") or "").strip()
    if record_backend and record_backend != harness:
        return False, "backend_mismatch"
    if record_model and model and record_model != model:
        record_pool = pool_identity(state_dir, record_backend or harness, record_model)
        if record_pool["key"] != active_pool["key"]:
            return False, "model_pool_mismatch"
    limit = record.get("limit") if isinstance(record.get("limit"), dict) else {}
    raw_group = limit["group"] if "group" in limit else limit.get("pool", "")
    err_group = str(raw_group or "").strip()
    if err_group:
        if active_pool["own_login"] and harness == "agy" and err_group != active_pool["group"]:
            return False, f"group_mismatch:{err_group}!={active_pool['group']}"
        if not active_pool["own_login"] and err_group in ("gemini", "3p"):
            return False, f"external_provider_ignores_group:{err_group}"
    err_text = " ".join(
        str(record.get(k) or "") for k in ("failure_detail", "failure_said", "status_message")
    ).strip()
    if harness == "agy" and active_pool["own_login"] and err_text:
        mentions_gemini = bool(POOL_MENTION_GEMINI.search(err_text))
        mentions_3p = bool(POOL_MENTION_3P.search(err_text))
        if active_pool["group"] == "3p" and mentions_gemini and not mentions_3p:
            return False, "error_names_gemini_not_3p"
        if active_pool["group"] == "gemini" and mentions_3p and not mentions_gemini:
            return False, "error_names_3p_not_gemini"
    code = str(record.get("failure_code") or "").strip()
    if harness == "claude" and active_pool["own_login"] and isinstance(claude_snapshot, dict):
        sub = subpool_health(claude_snapshot, model, now)
        if sub is not None and sub["matched"] and sub["usable"] > 0 and (code == "quota_exhausted" or sub["other_spent"]):
            return False, "active_subpool_healthy"
    if harness == "agy" and active_pool["own_login"] and code == "quota_exhausted" and not err_group:
        healthy = _agy_group_healthy(state_dir, active_pool["group"], now)
        other = "3p" if active_pool["group"] == "gemini" else "gemini"
        other_healthy = _agy_group_healthy(state_dir, other, now)
        if healthy is True and other_healthy is False:
            return False, "other_agy_group_spent_active_healthy"
    return True, "matched"


def _rate_hits_sustained(state_dir, pool_key: str, job_key: str, record: dict, now: float) -> bool:
    """Whether a ``rate_limited`` failure on ``pool_key`` represents sustained throttling rather than a single blip."""
    if int(record.get("auto_retry") or 0) >= 1:
        return True
    reset_at = record.get("auto_retry_reset_at")
    if reset_at is None and isinstance(record.get("limit"), dict):
        reset_at = record["limit"].get("reset_at")
    if isinstance(reset_at, (int, float)) and not isinstance(reset_at, bool) and float(reset_at) - now >= SUSTAINED_RESET_SECONDS:
        return True
    with resource_lock(LOCK_NAME, state_dir):
        try:
            saved = read_for_write(path(state_dir))
        except Unreadable:
            return False
        streaks = dict(saved.get("streaks") or {}) if isinstance(saved.get("streaks"), dict) else {}
        entry = streaks.get(pool_key) if isinstance(streaks.get(pool_key), dict) else {}
        hits = [
            item for item in (entry.get("hits") or ())
            if isinstance(item, dict) and now - float(item.get("at") or 0) <= RATE_STREAK_WINDOW
        ]
        if job_key and not any(item.get("job") == job_key for item in hits):
            hits.append({"job": job_key, "at": now})
        hits = hits[-STREAK_JOBS_KEPT:]
        streaks[pool_key] = {"hits": hits, "last_at": now}
        saved["schema_version"] = SCHEMA
        saved["streaks"] = streaks
        write_json(path(state_dir), saved, ensure_ascii=False, indent=1)
    return len(hits) >= RATE_STREAK_THRESHOLD


def clear_streak(state_dir, harness: str, model: str) -> None:
    """Clear rate-limit streak for ``(harness, model)`` after a healthy scheduler turn."""
    pool_key = pool_identity(state_dir, harness, model)["key"]
    if not pool_key or not path(state_dir).exists():
        return
    with resource_lock(LOCK_NAME, state_dir):
        try:
            saved = read_for_write(path(state_dir))
        except Unreadable:
            return
        streaks = saved.get("streaks")
        if not isinstance(streaks, dict) or pool_key not in streaks:
            return
        next_streaks = {k: v for k, v in streaks.items() if k != pool_key}
        saved["streaks"] = next_streaks
        write_json(path(state_dir), saved, ensure_ascii=False, indent=1)


def should_failover(
    state_dir,
    harness: str,
    model: str,
    record: dict,
    backup: dict,
    *,
    claude_snapshot=None,
    now=None,
) -> tuple[bool, str]:
    """Decide whether a failed scheduler turn should switch from ``(harness, model)`` to ``backup``."""
    now = time.time() if now is None else now
    fb = _triple(backup)
    if not fb["harness"]:
        return False, "backup_unconfigured"
    code = str(record.get("failure_code") or "").strip()
    if code not in ("quota_exhausted", "rate_limited"):
        return False, f"unsupported_code:{code or 'none'}"
    active_pool = pool_identity(state_dir, harness, model)
    backup_pool = pool_identity(state_dir, fb["harness"], fb["model"])
    if active_pool["key"] and active_pool["key"] == backup_pool["key"]:
        return False, "same_pool_backup"
    matched, why = error_matches_active_pool(
        state_dir, harness, model, record, claude_snapshot=claude_snapshot, now=now,
    )
    if not matched:
        return False, why
    if code == "quota_exhausted":
        return True, "quota_exhausted"
    raw_key = record["key"] if "key" in record else record.get("message_id", "")
    job_key = str(raw_key or "")
    if _rate_hits_sustained(state_dir, active_pool["key"], job_key, record, now):
        return True, "sustained_rate_limited"
    return False, "transient_rate_limit"


def active(state_dir, primary: dict) -> dict | None:
    """Active failover state when enabled and still matching ``primary``, else ``None``."""
    saved = read(state_dir)
    if saved.get("active") is not True:
        return None
    fb = _triple(saved.get("backup"))
    if not fb["harness"]:
        return None
    if primary and _triple(saved.get("primary")) != _triple(primary):
        return None
    return saved


def activate(
    state_dir,
    *,
    primary: dict,
    backup: dict,
    reason_code: str,
    reason_detail: str = "",
    reset_at: float | None = None,
    pool_key: str = "",
    triggered_by_job: str = "",
    triggered_role: str = "butler",
    now: float | None = None,
) -> dict:
    """Persist active scheduler failover state under lock (without mutating ``main-thread.json``)."""
    now = time.time() if now is None else now
    clean_reset = float(reset_at) if isinstance(reset_at, (int, float)) and not isinstance(reset_at, bool) and float(reset_at) > 0 else None
    with resource_lock(LOCK_NAME, state_dir):
        try:
            saved = read_for_write(path(state_dir))
        except Unreadable:
            return {}
        streaks = saved.get("streaks") if isinstance(saved.get("streaks"), dict) else {}
        record = {
            "schema_version": SCHEMA,
            "active": True,
            "at": now,
            "primary": _triple(primary),
            "backup": _triple(backup),
            "reason_code": str(reason_code or ""),
            "reason_detail": str(reason_detail or ""),
            "reset_at": clean_reset,
            "pool_key": str(pool_key or ""),
            "triggered_by_job": str(triggered_by_job or ""),
            "triggered_role": str(triggered_role or "butler"),
            "streaks": streaks,
        }
        write_json(path(state_dir), record, ensure_ascii=False, indent=1)
        return record


def restore(state_dir, reason: str = "manual", now: float | None = None) -> dict | None:
    """Deactivate active scheduler failover state; returns the previous active record or ``None``."""
    now = time.time() if now is None else now
    with resource_lock(LOCK_NAME, state_dir):
        try:
            saved = read_for_write(path(state_dir))
        except Unreadable:
            return None
        if saved.get("active") is not True:
            return None
        previous = dict(saved)
        updated = {
            "schema_version": SCHEMA,
            "active": False,
            "restored_at": now,
            "restored_reason": str(reason or "manual"),
            "last_primary": _triple(saved.get("primary")),
            "last_backup": _triple(saved.get("backup")),
            "streaks": {},
        }
        write_json(path(state_dir), updated, ensure_ascii=False, indent=1)
        return previous


def clear_if_primary_changed(state_dir, primary: dict) -> bool:
    """Deactivate failover if the owner edited the primary scheduler config."""
    if not path(state_dir).exists():
        return False
    saved = read(state_dir)
    if saved.get("active") is not True:
        return False
    if _triple(saved.get("primary")) == _triple(primary):
        return False
    return restore(state_dir, reason="primary_changed") is not None


def _display_choice(choice: dict, titles: dict | None = None) -> str:
    c = _triple(choice)
    titles = titles or {}
    h = titles.get(c["harness"], c["harness"])
    parts = [p for p in (h, c["model"], c["effort"]) if p]
    return " · ".join(parts)


def status_view(state_dir, primary: dict, *, titles: dict | None = None, restore_kind: str = "", now: float | None = None) -> dict | None:
    """Serializable status block pushed in web settings ``config.backup.status`` (None when not in failover)."""
    now = time.time() if now is None else now
    cur = active(state_dir, primary)
    if cur is None:
        return None
    reset_at = cur.get("reset_at")
    has_reset = isinstance(reset_at, (int, float)) and not isinstance(reset_at, bool) and float(reset_at) > now
    return {
        "active": True,
        "at": float(cur.get("at") or 0),
        "reason_code": str(cur.get("reason_code") or ""),
        "reason_detail": str(cur.get("reason_detail") or ""),
        "primary": _triple(cur.get("primary")),
        "backup": _triple(cur.get("backup")),
        "primary_label": _display_choice(cur.get("primary"), titles),
        "backup_label": _display_choice(cur.get("backup"), titles),
        "reset_at": float(reset_at) if has_reset else None,
        "remaining": remaining_words(reset_at, now) if has_reset else "",
        "reset_clock": reset_clock(reset_at, now) if has_reset else "",
        "cooldown": cooldown_words(reset_at, now) if has_reset else "",
        "triggered_role": str(cur.get("triggered_role") or "butler"),
        "restore_kind": restore_kind,
    }
