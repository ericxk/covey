"""Lock-free 0600 atomic JSON storage for ``covey-hub`` devices, credentials, push subscriptions and pairing.

Owned exclusively by the single per-``data_home`` ``covey-hub`` process under ``<data_home>/hub/``.
Uses no SQLite, no WAL and no POSIX file locks so network filesystems cannot stall or corrupt auth records.
High-frequency activity timestamps (``last_used_at`` and ``last_ok_at``) stay in memory and flush on a
5-minute throttle, degrading gracefully to memory-only on ``EDQUOT`` / ``ENOSPC``. Standard library only.
"""
from __future__ import annotations

import contextlib
import copy
import errno
import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time
from pathlib import Path

from covey.hub import config as hub_config

_LOG = logging.getLogger(__name__)

SCHEMA_VERSION = 1
DEFAULT_SESSION_TTL = 30 * 24 * 3600
DEFAULT_PAIR_TTL = 24 * 3600
TIMESTAMP_THROTTLE_SECONDS = 300.0
MAX_PUSH_SUBSCRIPTIONS = 128
QUOTA_ERRNOS = frozenset({errno.EDQUOT, errno.ENOSPC})


def hash_token(raw_token: str) -> str:
    """Return the hex SHA-256 digest of ``raw_token`` so plaintext tokens never touch disk."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def atomic_write_private_bytes(path: Path, data: bytes) -> None:
    """Atomically write ``data`` to ``path`` with 0600 permissions, ``O_NOFOLLOW``, ``fsync`` and ``os.replace``."""
    folder = path.parent
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    with contextlib.suppress(OSError):
        os.chmod(folder, 0o700)

    tmp_name = f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    tmp_path = folder / tmp_name
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open(tmp_path, flags, 0o600)
    try:
        try:
            os.fchmod(fd, 0o600)
            view = memoryview(data)
            written = 0
            while written < len(view):
                written += os.write(fd, view[written:])
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp_path, path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp_path.unlink()
        raise
    with contextlib.suppress(OSError):
        dir_fd = os.open(folder, os.O_RDONLY | os.O_CLOEXEC)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)


def _empty_doc() -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "devices": {},
        "credentials": {},
        "push_subscriptions": {},
    }


def _normalize_doc(raw: object) -> dict:
    if not isinstance(raw, dict):
        return _empty_doc()
    devices = raw.get("devices")
    credentials = raw.get("credentials")
    subs = raw.get("push_subscriptions")
    return {
        "schema_version": SCHEMA_VERSION,
        "devices": dict(devices) if isinstance(devices, dict) else {},
        "credentials": dict(credentials) if isinstance(credentials, dict) else {},
        "push_subscriptions": dict(subs) if isinstance(subs, dict) else {},
    }


class AuthStore:
    """In-process locked store for ``<data_home>/hub/auth-store.json`` and ``pair-login.json``."""

    def __init__(
        self,
        data_home: Path | str,
        throttle_seconds: float = TIMESTAMP_THROTTLE_SECONDS,
    ):
        self.data_home = Path(data_home)
        self.hub_dir = hub_config.hub_dir(self.data_home)
        self.store_path = self.hub_dir / hub_config.AUTH_STORE_FILE
        self.pair_path = self.hub_dir / hub_config.PAIR_LOGIN_FILE
        self.throttle_seconds = max(0.0, float(throttle_seconds))
        self._lock = threading.RLock()
        self._doc = _empty_doc()
        self._token_index: dict[str, str] = {}
        self._dirty_timestamps = False
        self._last_flush_at = 0.0
        self._last_flush_attempt_at = 0.0
        self._load_failed = False
        self.last_flush_error = ""
        self.reload()

    def reload(self) -> None:
        """Load ``auth-store.json`` from disk if present without clobbering existing unreadable files."""
        with self._lock:
            try:
                text = self.store_path.read_text(encoding="utf-8")
            except FileNotFoundError:
                self._doc = _empty_doc()
                self._rebuild_index()
                self._dirty_timestamps = False
                self._load_failed = False
                return
            except (OSError, UnicodeDecodeError) as exc:
                self._load_failed = True
                self.last_flush_error = f"{type(exc).__name__}: {exc}"
                _LOG.warning("auth-store reload failed (%s); preserving in-memory state", exc)
                return

            try:
                raw = json.loads(text)
            except ValueError as exc:
                self._load_failed = True
                self.last_flush_error = f"{type(exc).__name__}: {exc}"
                _LOG.warning("auth-store JSON corrupt (%s); preserving in-memory state", exc)
                return
            if not isinstance(raw, dict):
                self._load_failed = True
                self.last_flush_error = "ValueError: auth-store root must be a JSON object"
                _LOG.warning("auth-store JSON root is not an object; preserving in-memory state")
                return

            self._doc = _normalize_doc(raw)
            self._rebuild_index()
            self._dirty_timestamps = False
            self._load_failed = False

    def _rebuild_index(self) -> None:
        index: dict[str, str] = {}
        for device_id, entry in self._doc["devices"].items():
            if not isinstance(entry, dict):
                continue
            if entry.get("revoked_at") is not None:
                continue
            digest = entry.get("session_hash")
            if isinstance(digest, str) and digest:
                index[digest] = device_id
        self._token_index = index

    def _ensure_loaded_before_write(self) -> None:
        if self._load_failed:
            self.reload()
            if self._load_failed:
                raise OSError("auth-store.json is unreadable; refusing to overwrite existing data")

    def _commit_doc(self, candidate: dict, now: float) -> None:
        self._ensure_loaded_before_write()
        payload = json.dumps(candidate, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8") + b"\n"
        atomic_write_private_bytes(self.store_path, payload)
        self._doc = candidate
        self._rebuild_index()
        self._dirty_timestamps = False
        self._last_flush_at = now
        self._last_flush_attempt_at = now
        self.last_flush_error = ""

    def _should_throttled_flush(self, ts: float) -> bool:
        return (ts - max(self._last_flush_at, self._last_flush_attempt_at)) >= self.throttle_seconds

    def _persist(self, now: float | None = None, strict: bool = True) -> bool:
        ts = time.time() if now is None else float(now)
        if self._load_failed:
            if strict:
                self._ensure_loaded_before_write()
            else:
                self._last_flush_attempt_at = ts
                return False
        payload = json.dumps(self._doc, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8") + b"\n"
        try:
            atomic_write_private_bytes(self.store_path, payload)
        except OSError as exc:
            self.last_flush_error = f"{type(exc).__name__}: {exc}"
            self._last_flush_attempt_at = ts
            if not strict:
                _LOG.warning("throttled auth-store flush degraded to memory only: %s", exc)
                return False
            raise
        self._dirty_timestamps = False
        self._last_flush_at = ts
        self._last_flush_attempt_at = ts
        self.last_flush_error = ""
        return True

    def flush_if_dirty(self, now: float | None = None, force: bool = False) -> bool:
        """Flush throttled timestamps if dirty and interval elapsed; degrades cleanly on storage errors."""
        with self._lock:
            if not self._dirty_timestamps:
                return False
            ts = time.time() if now is None else float(now)
            if not force and (ts - self._last_flush_at) < self.throttle_seconds:
                return False
            return self._persist(now=ts, strict=False)

    # Devices & sessions ------------------------------------------------------------------

    def create_device(
        self,
        label: str = "",
        ua_summary: str = "",
        ttl: float = DEFAULT_SESSION_TTL,
        now: float | None = None,
    ) -> tuple[dict, str]:
        """Create a new device session, persist atomically before committing memory and return ``(device, raw_token)``."""
        ts = time.time() if now is None else float(now)
        raw_token = secrets.token_urlsafe(32)
        digest = hash_token(raw_token)
        device_id = "dev_" + secrets.token_hex(12)
        record = {
            "device_id": device_id,
            "label": str(label or "Web Browser"),
            "ua_summary": str(ua_summary or ""),
            "session_hash": digest,
            "created_at": ts,
            "last_used_at": ts,
            "expires_at": ts + float(ttl),
            "revoked_at": None,
        }
        with self._lock:
            self._ensure_loaded_before_write()
            candidate = copy.deepcopy(self._doc)
            candidate["devices"][device_id] = record
            self._commit_doc(candidate, ts)
            return copy.deepcopy(record), raw_token

    def has_valid_session(self, raw_token: str, now: float | None = None) -> bool:
        """Pure in-memory session check without mutating timestamps or touching disk."""
        if not raw_token or not isinstance(raw_token, str):
            return False
        ts = time.time() if now is None else float(now)
        digest = hash_token(raw_token)
        with self._lock:
            device_id = self._token_index.get(digest)
            if device_id is None:
                return False
            record = self._doc["devices"].get(device_id)
            if not isinstance(record, dict):
                return False
            expected = str(record.get("session_hash") or "")
            if not expected or not hmac.compare_digest(expected, digest):
                return False
            if record.get("revoked_at") is not None:
                return False
            return float(record.get("expires_at") or 0) > ts

    def verify_session(self, raw_token: str, now: float | None = None) -> dict | None:
        """Validate ``raw_token`` against active devices and update throttled ``last_used_at``."""
        if not raw_token or not isinstance(raw_token, str):
            return None
        ts = time.time() if now is None else float(now)
        digest = hash_token(raw_token)
        with self._lock:
            device_id = self._token_index.get(digest)
            if device_id is None:
                return None
            record = self._doc["devices"].get(device_id)
            if not isinstance(record, dict):
                return None
            expected = str(record.get("session_hash") or "")
            if not expected or not hmac.compare_digest(expected, digest):
                return None
            if record.get("revoked_at") is not None:
                return None
            if float(record.get("expires_at") or 0) <= ts:
                return None
            record["last_used_at"] = ts
            self._dirty_timestamps = True
            if self._should_throttled_flush(ts):
                self._persist(now=ts, strict=False)
            return copy.deepcopy(record)

    def touch_device(self, device_id: str, now: float | None = None) -> bool:
        """Record activity on ``device_id`` in memory and persist only on the throttle interval."""
        ts = time.time() if now is None else float(now)
        with self._lock:
            if self._load_failed:
                self.reload()
            record = self._doc["devices"].get(device_id)
            if not isinstance(record, dict):
                return False
            record["last_used_at"] = ts
            self._dirty_timestamps = True
            if self._should_throttled_flush(ts):
                self._persist(now=ts, strict=False)
            return True

    def revoke_device(self, device_id: str, now: float | None = None) -> bool:
        """Immediately revoke ``device_id`` in memory and attempt synchronous persist (degrading cleanly on disk fault)."""
        ts = time.time() if now is None else float(now)
        with self._lock:
            if self._load_failed:
                self.reload()
            record = self._doc["devices"].get(device_id)
            if not isinstance(record, dict):
                return False
            if record.get("revoked_at") is None:
                record["revoked_at"] = ts
            digest = record.get("session_hash")
            if isinstance(digest, str):
                self._token_index.pop(digest, None)
            try:
                self._persist(now=ts, strict=True)
            except OSError as exc:
                self._dirty_timestamps = True
                self.last_flush_error = f"{type(exc).__name__}: {exc}"
                self._last_flush_attempt_at = ts
                _LOG.warning("device %s revoked in memory; disk persist failed (%s)", device_id, exc)
            return True

    def list_devices(self, include_revoked: bool = False) -> list[dict]:
        """Return safe device views without exposing ``session_hash``."""
        with self._lock:
            rows: list[dict] = []
            for device_id, entry in self._doc["devices"].items():
                if not isinstance(entry, dict):
                    continue
                if not include_revoked and entry.get("revoked_at") is not None:
                    continue
                rows.append({
                    "device_id": device_id,
                    "label": entry.get("label", ""),
                    "ua_summary": entry.get("ua_summary", ""),
                    "created_at": entry.get("created_at"),
                    "last_used_at": entry.get("last_used_at"),
                    "expires_at": entry.get("expires_at"),
                    "revoked_at": entry.get("revoked_at"),
                })
            rows.sort(key=lambda item: float(item.get("created_at") or 0), reverse=True)
            return rows

    # Credentials (passkey & password) ----------------------------------------------------

    def add_passkey(
        self,
        credential_id: str,
        public_key_cose_b64: str,
        sign_count: int = 0,
        transports: tuple[str, ...] | list[str] = (),
        label: str = "",
        now: float | None = None,
    ) -> dict:
        """Store a verified WebAuthn passkey credential atomically."""
        ts = time.time() if now is None else float(now)
        cred_key = "pk_" + secrets.token_hex(12)
        record = {
            "cred_id": cred_key,
            "kind": "passkey",
            "credential_id": str(credential_id),
            "public_key_cose_b64": str(public_key_cose_b64),
            "sign_count": int(sign_count),
            "transports": [str(item) for item in transports],
            "label": str(label or "Passkey"),
            "created_at": ts,
            "last_used_at": ts,
        }
        with self._lock:
            self._ensure_loaded_before_write()
            for existing in self._doc["credentials"].values():
                if existing.get("kind") == "passkey" and existing.get("credential_id") == credential_id:
                    raise ValueError("passkey credential already registered")
            candidate = copy.deepcopy(self._doc)
            candidate["credentials"][cred_key] = record
            self._commit_doc(candidate, ts)
            return copy.deepcopy(record)

    def find_passkey_by_credential_id(self, credential_id: str) -> dict | None:
        """Look up a stored passkey by its WebAuthn base64url ``credential_id``."""
        with self._lock:
            for entry in self._doc["credentials"].values():
                if isinstance(entry, dict) and entry.get("kind") == "passkey" and entry.get("credential_id") == credential_id:
                    return copy.deepcopy(entry)
            return None

    def list_passkeys(self) -> list[dict]:
        """Return all registered passkey credential records."""
        with self._lock:
            rows = [
                copy.deepcopy(entry)
                for entry in self._doc["credentials"].values()
                if isinstance(entry, dict) and entry.get("kind") == "passkey"
            ]
            rows.sort(key=lambda item: float(item.get("created_at") or 0))
            return rows

    def update_passkey_usage(self, cred_id: str, new_sign_count: int, now: float | None = None) -> bool:
        """Update passkey ``sign_count`` (strictly persisted when advancing) and ``last_used_at``."""
        ts = time.time() if now is None else float(now)
        with self._lock:
            if self._load_failed:
                self.reload()
            record = self._doc["credentials"].get(cred_id)
            if not isinstance(record, dict) or record.get("kind") != "passkey":
                return False
            old_count = int(record.get("sign_count") or 0)
            if int(new_sign_count) != old_count:
                self._ensure_loaded_before_write()
                record = self._doc["credentials"].get(cred_id)
                if not isinstance(record, dict) or record.get("kind") != "passkey":
                    return False
                candidate = copy.deepcopy(self._doc)
                candidate["credentials"][cred_id]["last_used_at"] = ts
                candidate["credentials"][cred_id]["sign_count"] = int(new_sign_count)
                self._commit_doc(candidate, ts)
            else:
                record["last_used_at"] = ts
                self._dirty_timestamps = True
                if self._should_throttled_flush(ts):
                    self._persist(now=ts, strict=False)
            return True

    def remove_credential(self, cred_id: str, kind: str | None = None, now: float | None = None) -> bool:
        """Remove a credential by ``cred_id`` or WebAuthn ``credential_id``, optionally restricted to ``kind``."""
        ts = time.time() if now is None else float(now)
        with self._lock:
            self._ensure_loaded_before_write()
            target = ""
            direct = self._doc["credentials"].get(cred_id)
            if isinstance(direct, dict) and (kind is None or direct.get("kind") == kind):
                target = cred_id
            if not target:
                for key, entry in self._doc["credentials"].items():
                    if not isinstance(entry, dict):
                        continue
                    if kind is not None and entry.get("kind") != kind:
                        continue
                    if entry.get("credential_id") == cred_id:
                        target = key
                        break
            if not target:
                return False
            candidate = copy.deepcopy(self._doc)
            candidate["credentials"].pop(target, None)
            self._commit_doc(candidate, ts)
            return True

    def set_password_hash(self, scrypt_hash: str, now: float | None = None) -> dict:
        """Set or replace the owner's scrypt password hash, persisting before committing memory."""
        ts = time.time() if now is None else float(now)
        record = {
            "cred_id": "owner_password",
            "kind": "password",
            "scrypt_hash": str(scrypt_hash),
            "created_at": ts,
            "last_used_at": ts,
        }
        with self._lock:
            self._ensure_loaded_before_write()
            candidate = copy.deepcopy(self._doc)
            candidate["credentials"]["owner_password"] = record
            self._commit_doc(candidate, ts)
            return copy.deepcopy(record)

    def get_password_hash(self) -> str:
        """Return the stored scrypt password hash, or ``''`` when no password is configured."""
        with self._lock:
            entry = self._doc["credentials"].get("owner_password")
            if isinstance(entry, dict) and entry.get("kind") == "password":
                return str(entry.get("scrypt_hash") or "")
            return ""

    # Web Push subscriptions --------------------------------------------------------------

    def upsert_push_subscription(
        self,
        device_id: str,
        endpoint: str,
        p256dh: str,
        auth_secret: str,
        platform: str = "web",
        now: float | None = None,
    ) -> dict:
        """Create or update a Web Push subscription keyed by endpoint."""
        ts = time.time() if now is None else float(now)
        with self._lock:
            self._ensure_loaded_before_write()
            existing_id = ""
            for sub_id, entry in self._doc["push_subscriptions"].items():
                if isinstance(entry, dict) and entry.get("endpoint") == endpoint:
                    existing_id = sub_id
                    break
            if not existing_id and len(self._doc["push_subscriptions"]) >= MAX_PUSH_SUBSCRIPTIONS:
                raise ValueError(f"push subscription limit ({MAX_PUSH_SUBSCRIPTIONS}) reached")
            sub_id = existing_id or ("push_" + secrets.token_hex(12))
            prev = self._doc["push_subscriptions"].get(sub_id) or {}
            record = {
                "sub_id": sub_id,
                "device_id": str(device_id),
                "endpoint": str(endpoint),
                "p256dh": str(p256dh),
                "auth_secret": str(auth_secret),
                "platform": str(platform or "web"),
                "created_at": prev.get("created_at", ts),
                "last_ok_at": prev.get("last_ok_at"),
                "fail_count": 0,
            }
            candidate = copy.deepcopy(self._doc)
            candidate["push_subscriptions"][sub_id] = record
            self._commit_doc(candidate, ts)
            return copy.deepcopy(record)

    def list_push_subscriptions(self) -> list[dict]:
        """Return all stored Web Push subscriptions."""
        with self._lock:
            return [copy.deepcopy(v) for v in self._doc["push_subscriptions"].values() if isinstance(v, dict)]

    def remove_push_subscription(self, sub_id: str, now: float | None = None) -> bool:
        """Delete a Web Push subscription by ``sub_id``."""
        ts = time.time() if now is None else float(now)
        with self._lock:
            self._ensure_loaded_before_write()
            if sub_id not in self._doc["push_subscriptions"]:
                return False
            candidate = copy.deepcopy(self._doc)
            candidate["push_subscriptions"].pop(sub_id, None)
            self._commit_doc(candidate, ts)
            return True

    def mark_push_ok(self, sub_id: str, now: float | None = None) -> bool:
        """Record a successful Web Push delivery using the 5-minute throttled persistence policy."""
        ts = time.time() if now is None else float(now)
        with self._lock:
            record = self._doc["push_subscriptions"].get(sub_id)
            if not isinstance(record, dict):
                return False
            record["last_ok_at"] = ts
            record["fail_count"] = 0
            self._dirty_timestamps = True
            if self._should_throttled_flush(ts):
                self._persist(now=ts, strict=False)
            return True

    def mark_push_failed(self, sub_id: str, now: float | None = None) -> int:
        """Increment ``fail_count`` for a subscription in memory and throttle flush."""
        ts = time.time() if now is None else float(now)
        with self._lock:
            record = self._doc["push_subscriptions"].get(sub_id)
            if not isinstance(record, dict):
                return 0
            record["fail_count"] = int(record.get("fail_count") or 0) + 1
            self._dirty_timestamps = True
            if self._should_throttled_flush(ts):
                self._persist(now=ts, strict=False)
            return int(record["fail_count"])

    # One-time /pair login token file (<data_home>/hub/pair-login.json, 0600) -------------

    def issue_pair_token(self, ttl: float = DEFAULT_PAIR_TTL, now: float | None = None) -> tuple[str, Path]:
        """Issue a one-time 0600 ``/pair`` token storing only its SHA-256 hash in ``pair-login.json``."""
        ts = time.time() if now is None else float(now)
        raw = secrets.token_urlsafe(24)
        record = {
            "schema_version": SCHEMA_VERSION,
            "kind": "hub_pair",
            "sha256": hash_token(raw),
            "issued_at": ts,
            "expires_at": ts + float(ttl),
            "used_at": None,
        }
        payload = json.dumps(record, ensure_ascii=False, indent=2).encode("utf-8") + b"\n"
        with self._lock:
            atomic_write_private_bytes(self.pair_path, payload)
        return raw, self.pair_path

    def consume_pair_token(self, raw_token: str, now: float | None = None) -> bool:
        """Verify and atomically consume a one-time ``/pair`` token."""
        token = str(raw_token or "").strip()
        if not token:
            return False
        ts = time.time() if now is None else float(now)
        digest = hash_token(token)
        with self._lock:
            if not self.pair_path.is_file():
                return False
            try:
                current = json.loads(self.pair_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return False
            if not isinstance(current, dict):
                return False
            if (
                current.get("kind") != "hub_pair"
                or current.get("used_at") is not None
                or float(current.get("expires_at") or 0) <= ts
            ):
                return False
            expected = str(current.get("sha256") or "")
            if not expected or not hmac.compare_digest(expected, digest):
                return False
            updated = {**current, "used_at": ts}
            payload = json.dumps(updated, ensure_ascii=False, indent=2).encode("utf-8") + b"\n"
            atomic_write_private_bytes(self.pair_path, payload)
            return True
