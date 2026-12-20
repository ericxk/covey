"""Authentication, ``covey_hub_session`` cookies, CSRF/Origin guards and Ed25519 tunnel verification.

Supports one-time ``/pair`` links, 4-digit terminal approval codes, ``scrypt`` passwords, WebAuthn Passkeys,
instant WebSocket revocation on device removal, ``GET /api/v1/auth/capabilities`` reporting and mandatory
Ed25519 + ``jti`` anti-replay + ``owner_uid`` verification for every request entering ``tunnel.sock``.
"""
from __future__ import annotations

import base64
import dataclasses
import hashlib
import hmac
import json
import secrets
import threading
import time
from collections import deque
from collections.abc import Iterable
from urllib.parse import urlsplit

from covey.hub import auth_store, config as hub_config, http_proto, passkey, protocol, webpush

TUNNEL_OWNER_HEADER = "X-Covey-Verified-Owner"
SCRYPT_N = 16384
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32
APPROVAL_TTL = 300.0
JTI_TTL = 120.0
JTI_MAX_ENTRIES = 65536
RATE_WINDOW_SECONDS = 60.0
RATE_MAX_ATTEMPTS = 12


def hash_password(password: str) -> str:
    """Hash ``password`` with stdlib ``hashlib.scrypt`` and a 16-byte random salt."""
    if not password or len(password) < 8:
        raise ValueError("password must be at least 8 characters")
    salt = secrets.token_bytes(16)
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=SCRYPT_DKLEN,
    )
    salt_b64 = base64.b64encode(salt).decode("ascii")
    hash_b64 = base64.b64encode(derived).decode("ascii")
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt_b64}${hash_b64}"


def verify_password(password: str, encoded: str) -> bool:
    """Verify ``password`` against a ``hash_password`` record in constant time."""
    if not password or not encoded:
        return False
    parts = encoded.split("$")
    if len(parts) != 6 or parts[0] != "scrypt":
        return False
    try:
        n_val, r_val, p_val = int(parts[1]), int(parts[2]), int(parts[3])
        salt = base64.b64decode(parts[4])
        expected = base64.b64decode(parts[5])
    except ValueError:
        return False
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=n_val,
        r=r_val,
        p=p_val,
        dklen=len(expected),
    )
    return hmac.compare_digest(derived, expected)


def _normalize_origin(raw: str) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    try:
        parts = urlsplit(text)
    except ValueError:
        return ""
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or not parts.hostname or parts.path not in ("", "/") or parts.query or parts.fragment:
        return ""
    host = parts.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    default_port = 80 if scheme == "http" else 443
    port = parts.port
    return f"{scheme}://{host}" + (f":{port}" if port and port != default_port else "")


def build_allowed_origins(cfg: hub_config.HubConfig, extra_origins: Iterable[str] = ()) -> frozenset[str]:
    """Compute exact allowed ``Origin`` values for loopback HTTP, public HTTPS and optional tunnel origins."""
    origins: set[str] = set()
    port_suffix = "" if cfg.port == 80 else f":{cfg.port}"
    for host in ("127.0.0.1", "localhost", "[::1]"):
        origins.add(f"http://{host}{port_suffix}")
    if cfg.public_enabled:
        pub_suffix = "" if cfg.public_port == 443 else f":{cfg.public_port}"
        for name in cfg.public_names:
            origins.add(f"https://{hub_config.url_host(name).lower()}{pub_suffix}")
    for raw in extra_origins:
        norm = _normalize_origin(raw)
        if norm:
            origins.add(norm)
    return frozenset(origins)


# Ed25519 tunnel assertion verifier (mandatory on hub-<data_key>-tunnel.sock) -----------------


class TunnelAuthError(Exception):
    """Raised whenever an inbound request on ``tunnel.sock`` fails Ed25519 verification."""


@dataclasses.dataclass(frozen=True)
class TunnelIdentity:
    """Verified identity extracted from ``X-Covey-Verified-Owner``."""

    kid: str
    owner_uid: str
    machine_id: str
    exp: float
    jti: str


def _load_ed25519_public_key(raw: bytes | str):
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ed25519
    except ImportError as exc:
        raise TunnelAuthError(f"cryptography required for tunnel Ed25519 verification: {exc}") from None

    data = raw.encode("utf-8") if isinstance(raw, str) else bytes(raw)
    if b"BEGIN PUBLIC KEY" in data:
        key = serialization.load_pem_public_key(data)
        if not isinstance(key, ed25519.Ed25519PublicKey):
            raise TunnelAuthError("tunnel public key is not Ed25519")
        return key
    if len(data) == 32:
        return ed25519.Ed25519PublicKey.from_public_bytes(data)
    try:
        decoded = base64.urlsafe_b64decode(data + b"=" * ((-len(data)) % 4))
    except ValueError:
        raise TunnelAuthError("invalid Ed25519 public key encoding") from None
    if len(decoded) != 32:
        raise TunnelAuthError("Ed25519 public key must be 32 bytes or PEM")
    return ed25519.Ed25519PublicKey.from_public_bytes(decoded)


class TunnelVerifier:
    """Enforce Ed25519 signature, ``exp``, 120s ``jti`` anti-replay and ``owner_uid`` on ``tunnel.sock``."""

    def __init__(
        self,
        owner_uid: str = "",
        public_keys: dict[str, bytes | str] | None = None,
        machine_id: str = "",
        jti_ttl: float = JTI_TTL,
        max_exp_ahead: float = 300.0,
    ):
        self.owner_uid = str(owner_uid or "").strip()
        self.machine_id = str(machine_id or "").strip()
        self.jti_ttl = float(jti_ttl)
        self.max_exp_ahead = float(max_exp_ahead)
        self._raw_keys: dict[str, bytes | str] = dict(public_keys or {})
        self._lock = threading.Lock()
        self._seen_jti: dict[str, float] = {}

    @property
    def configured(self) -> bool:
        return bool(self.owner_uid and self._raw_keys)

    @property
    def key_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._raw_keys))

    def _prune_jti(self, now: float) -> None:
        cutoff = now - self.jti_ttl
        expired = [jti for jti, seen_at in self._seen_jti.items() if seen_at < cutoff]
        for jti in expired:
            self._seen_jti.pop(jti, None)
        if len(self._seen_jti) > JTI_MAX_ENTRIES:
            oldest = sorted(self._seen_jti.items(), key=lambda item: item[1])[: len(self._seen_jti) - JTI_MAX_ENTRIES]
            for jti, _ in oldest:
                self._seen_jti.pop(jti, None)

    def verify(self, header_value: str, now: float | None = None) -> TunnelIdentity:
        """Verify ``X-Covey-Verified-Owner``; raises ``TunnelAuthError`` (mapped to HTTP 403) on any defect."""
        if not self.owner_uid or not self._raw_keys:
            raise TunnelAuthError("tunnel verifier is not configured with owner_uid and public keys")
        token = str(header_value or "").strip()
        if not token:
            raise TunnelAuthError(f"missing {TUNNEL_OWNER_HEADER} header")
        parts = token.split(".")
        if len(parts) != 3 or not all(parts):
            raise TunnelAuthError(f"malformed {TUNNEL_OWNER_HEADER} assertion")
        kid, payload_b64, sig_b64 = parts
        raw_key = self._raw_keys.get(kid)
        if raw_key is None:
            raise TunnelAuthError(f"unknown tunnel signing key id {kid!r}")

        pub_key = _load_ed25519_public_key(raw_key)
        try:
            from cryptography.exceptions import InvalidSignature
        except ImportError as exc:
            raise TunnelAuthError(f"cryptography missing: {exc}") from None

        try:
            sig_bytes = base64.urlsafe_b64decode(sig_b64.encode("ascii") + b"=" * ((-len(sig_b64)) % 4))
            payload_bytes = base64.urlsafe_b64decode(payload_b64.encode("ascii") + b"=" * ((-len(payload_b64)) % 4))
        except ValueError:
            raise TunnelAuthError("invalid base64url in tunnel assertion") from None

        signing_input = f"{kid}.{payload_b64}".encode("ascii")
        try:
            pub_key.verify(sig_bytes, signing_input)
        except InvalidSignature:
            raise TunnelAuthError("invalid Ed25519 tunnel assertion signature") from None

        try:
            payload = json.loads(payload_bytes.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise TunnelAuthError("invalid tunnel assertion JSON payload") from None
        if not isinstance(payload, dict):
            raise TunnelAuthError("tunnel assertion payload must be an object")

        owner_uid = str(payload.get("owner_uid") or "")
        machine_id = str(payload.get("machine_id") or "")
        jti = str(payload.get("jti") or "")
        raw_exp = payload.get("exp")
        if not owner_uid or not jti or not isinstance(raw_exp, (int, float)) or isinstance(raw_exp, bool):
            raise TunnelAuthError("tunnel assertion missing owner_uid, jti or numeric exp")

        ts = time.time() if now is None else float(now)
        exp = float(raw_exp)
        if exp < ts:
            raise TunnelAuthError("tunnel assertion expired")
        if exp > ts + self.max_exp_ahead:
            raise TunnelAuthError("tunnel assertion exp too far in future")
        if not hmac.compare_digest(owner_uid, self.owner_uid):
            raise TunnelAuthError("tunnel assertion owner_uid mismatch")
        if self.machine_id and not hmac.compare_digest(machine_id, self.machine_id):
            raise TunnelAuthError("tunnel assertion machine_id mismatch")

        with self._lock:
            self._prune_jti(ts)
            if jti in self._seen_jti:
                raise TunnelAuthError("tunnel assertion jti replay detected")
            self._seen_jti[jti] = ts

        return TunnelIdentity(kid=kid, owner_uid=owner_uid, machine_id=machine_id, exp=exp, jti=jti)


# Approval codes & rate limiting --------------------------------------------------------------


@dataclasses.dataclass
class _ApprovalEntry:
    request_id: str
    code: str
    label: str
    ua_summary: str
    expires_at: float
    approved: bool = False
    consumed: bool = False


class _RateLimiter:
    def __init__(self, window: float = RATE_WINDOW_SECONDS, limit: int = RATE_MAX_ATTEMPTS):
        self.window = window
        self.limit = limit
        self._lock = threading.Lock()
        self._hits: dict[str, deque[float]] = {}

    def allow(self, key: str, now: float | None = None) -> bool:
        ts = time.time() if now is None else float(now)
        cutoff = ts - self.window
        with self._lock:
            bucket = self._hits.setdefault(key, deque())
            while bucket and bucket[0] < cutoff:
                bucket.popleft()
            if len(bucket) >= self.limit:
                return False
            bucket.append(ts)
            return True


class AuthService:
    """Coordinate hub login methods, CSRF/Origin checks, device sessions, Passkeys and Web Push."""

    def __init__(
        self,
        store: auth_store.AuthStore,
        cfg: hub_config.HubConfig,
        passkeys: passkey.PasskeyManager,
        vapid: webpush.VapidKeys,
        tunnel_verifier: TunnelVerifier | None = None,
        extra_origins: Iterable[str] = (),
    ):
        self.store = store
        self.cfg = cfg
        self.passkeys = passkeys
        self.vapid = vapid
        self.tunnel_verifier = tunnel_verifier or TunnelVerifier()
        self.allowed_origins = build_allowed_origins(cfg, extra_origins=extra_origins)
        self._lock = threading.Lock()
        self._approvals: dict[str, _ApprovalEntry] = {}
        self._revocation_listeners: list = []
        self._rate = _RateLimiter()

    def add_revocation_listener(self, callback) -> None:
        """Register ``callback(device_id)`` invoked immediately when a device session is revoked."""
        with self._lock:
            self._revocation_listeners.append(callback)

    def _notify_revoked(self, device_id: str) -> None:
        with self._lock:
            listeners = list(self._revocation_listeners)
        for callback in listeners:
            callback(device_id)

    def check_origin(self, request: http_proto.HttpRequest) -> http_proto.HttpResponse | None:
        """Require a non-empty exact-match ``Origin`` header (prevents CSRF and CSWSH)."""
        raw = request.header("origin")
        if not raw:
            return http_proto.api_error_response(403, "origin_invalid", "Origin header is required")
        normalized = _normalize_origin(raw)
        if not normalized or normalized != raw.strip().lower() or normalized not in self.allowed_origins:
            return http_proto.api_error_response(403, "origin_invalid", f"Origin not allowed: {raw}")
        return None

    def check_csrf_and_origin(self, request: http_proto.HttpRequest) -> http_proto.HttpResponse | None:
        """Enforce ``X-Covey-CSRF: 1`` plus exact ``Origin`` on all non-GET API calls."""
        if request.method in ("GET", "HEAD", "OPTIONS"):
            return None
        origin_err = self.check_origin(request)
        if origin_err is not None:
            return origin_err
        csrf = request.header(protocol.CSRF_HEADER)
        if csrf != protocol.CSRF_VALUE:
            return http_proto.api_error_response(
                403,
                "csrf_invalid",
                f"missing or invalid {protocol.CSRF_HEADER} header",
            )
        return None

    def check_tunnel(self, request: http_proto.HttpRequest) -> http_proto.HttpResponse | None:
        """Enforce mandatory Ed25519 verification on every request arriving via ``tunnel.sock``."""
        if not request.via_tunnel:
            return None
        try:
            self.tunnel_verifier.verify(request.header(TUNNEL_OWNER_HEADER))
        except TunnelAuthError as exc:
            return http_proto.api_error_response(403, "forbidden", str(exc))
        return None

    def current_device(self, request: http_proto.HttpRequest) -> dict | None:
        """Return the authenticated device record from the ``covey_hub_session`` cookie, or ``None``."""
        token = request.cookies().get(protocol.SESSION_COOKIE, "")
        return self.store.verify_session(token) if token else None

    def _session_cookie_header(self, raw_token: str, request: http_proto.HttpRequest, max_age: int) -> tuple[str, str]:
        secure = bool(request.is_https or request.via_tunnel)
        cookie = http_proto.build_set_cookie(
            protocol.SESSION_COOKIE,
            raw_token,
            max_age=max_age,
            path="/",
            http_only=True,
            secure=secure,
            same_site="Lax",
        )
        return ("Set-Cookie", cookie)

    def _clear_cookie_header(self, request: http_proto.HttpRequest) -> tuple[str, str]:
        return self._session_cookie_header("", request, max_age=0)

    def _rp_id_for(self, request: http_proto.HttpRequest) -> str:
        origin = request.header("origin")
        if origin:
            parts = urlsplit(origin)
            if parts.hostname:
                return parts.hostname.lower()
        host = request.header("host").split(":", 1)[0].strip("[]").lower()
        return host or "localhost"

    # Approval codes (4-digit terminal confirmation) --------------------------------------

    def _prune_approvals(self, now: float) -> None:
        expired = [rid for rid, entry in self._approvals.items() if entry.expires_at <= now or entry.consumed]
        for rid in expired:
            self._approvals.pop(rid, None)

    def start_approval(self, label: str = "", ua_summary: str = "", now: float | None = None) -> dict:
        """Create a pending 4-digit approval login request."""
        ts = time.time() if now is None else float(now)
        request_id = "apr_" + secrets.token_hex(12)
        code = f"{secrets.randbelow(10000):04d}"
        entry = _ApprovalEntry(
            request_id=request_id,
            code=code,
            label=str(label or "Web Browser"),
            ua_summary=str(ua_summary or ""),
            expires_at=ts + APPROVAL_TTL,
        )
        with self._lock:
            self._prune_approvals(ts)
            self._approvals[request_id] = entry
        return {"request_id": request_id, "code": code, "expires_at": entry.expires_at}

    def approve_login(self, code_or_request_id: str, now: float | None = None) -> bool:
        """Approve a pending login request from a trusted local terminal or ctrl UDS."""
        target = str(code_or_request_id or "").strip()
        if not target:
            return False
        ts = time.time() if now is None else float(now)
        with self._lock:
            self._prune_approvals(ts)
            for entry in self._approvals.values():
                if entry.expires_at > ts and not entry.consumed and (
                    hmac.compare_digest(entry.request_id, target) or hmac.compare_digest(entry.code, target)
                ):
                    entry.approved = True
                    return True
        return False

    def finish_approval(self, request_id: str, now: float | None = None) -> tuple[dict, str] | None:
        """Exchange an approved 4-digit login request for a new ``covey_hub_session`` device."""
        ts = time.time() if now is None else float(now)
        with self._lock:
            self._prune_approvals(ts)
            entry = self._approvals.get(str(request_id or ""))
            if entry is None or not entry.approved or entry.consumed or entry.expires_at <= ts:
                return None
            entry.consumed = True
            self._approvals.pop(entry.request_id, None)
        return self.store.create_device(label=entry.label, ua_summary=entry.ua_summary, now=ts)

    # Capabilities & HTTP route dispatcher ------------------------------------------------

    def capabilities(self) -> dict:
        """Report live probed capabilities for ``cryptography``, Passkey, Web Push and tunnel verification."""
        crypto = passkey.cryptography_status()
        vapid_ok = self.vapid.ensure_loaded() if crypto["available"] else False
        passkey_list = self.store.list_passkeys()
        return {
            "cryptography": crypto,
            "passkey": {
                "available": bool(crypto["available"]),
                "algorithms": ["ES256", "RS256"],
                "attestation": "none",
                "registered_count": len(passkey_list),
            },
            "webpush": {
                "available": bool(vapid_ok),
                "vapid_public_key": self.vapid.public_key_b64 if vapid_ok else "",
                "subscription_count": len(self.store.list_push_subscriptions()),
            },
            "password": {
                "configured": bool(self.store.get_password_hash()),
            },
            "tunnel": {
                "configured": self.tunnel_verifier.configured,
                "owner_uid_configured": bool(self.tunnel_verifier.owner_uid),
                "key_ids": list(self.tunnel_verifier.key_ids),
            },
        }

    def handle_http(self, request: http_proto.HttpRequest) -> http_proto.HttpResponse | None:
        """Dispatch ``/pair``, ``/api/v1/auth/*`` and ``/api/v1/push/*`` endpoints; return ``None`` if unmatched."""
        path = request.path
        method = request.method

        if path == "/pair" and method == "GET":
            return self._handle_pair_consume(request, request.query_param("token"))

        if not (path.startswith(f"{protocol.API_PREFIX}/auth") or path.startswith(f"{protocol.API_PREFIX}/push")):
            return None

        if path == f"{protocol.API_PREFIX}/auth/capabilities" and method == "GET":
            return http_proto.json_response(200, self.capabilities())

        csrf_err = self.check_csrf_and_origin(request)
        if csrf_err is not None:
            return csrf_err

        # Unauthenticated auth entrypoints ------------------------------------------------
        if path == f"{protocol.API_PREFIX}/auth/pair" and method == "POST":
            body = request.json_body()
            return self._handle_pair_consume(request, str(body.get("token") or ""), label=str(body.get("label") or ""))

        if path == f"{protocol.API_PREFIX}/auth/approval/start" and method == "POST":
            if not self._rate.allow(f"apr:{request.peer or 'local'}"):
                return http_proto.api_error_response(429, "rate_limited", "too many approval attempts")
            body = request.json_body()
            started = self.start_approval(
                label=str(body.get("label") or "Web Browser"),
                ua_summary=request.header("user-agent"),
            )
            return http_proto.json_response(200, started)

        if path == f"{protocol.API_PREFIX}/auth/approval/finish" and method == "POST":
            body = request.json_body()
            issued = self.finish_approval(str(body.get("request_id") or ""))
            if issued is None:
                return http_proto.api_error_response(401, "unauthorized", "approval request pending, invalid or expired")
            device, token = issued
            cookie = self._session_cookie_header(token, request, max_age=auth_store.DEFAULT_SESSION_TTL)
            return http_proto.json_response(200, {"ok": True, "device_id": device["device_id"]}, headers=(cookie,))

        if path == f"{protocol.API_PREFIX}/auth/password" and method == "POST":
            if not self._rate.allow(f"pwd:{request.peer or 'local'}"):
                return http_proto.api_error_response(429, "rate_limited", "too many password attempts")
            body = request.json_body()
            stored = self.store.get_password_hash()
            if not stored or not verify_password(str(body.get("password") or ""), stored):
                return http_proto.api_error_response(401, "unauthorized", "invalid password")
            device, token = self.store.create_device(
                label=str(body.get("label") or "Web Browser"),
                ua_summary=request.header("user-agent"),
            )
            cookie = self._session_cookie_header(token, request, max_age=auth_store.DEFAULT_SESSION_TTL)
            return http_proto.json_response(200, {"ok": True, "device_id": device["device_id"]}, headers=(cookie,))

        if path == f"{protocol.API_PREFIX}/auth/passkey/login/options" and method == "POST":
            allow_ids = [item["credential_id"] for item in self.store.list_passkeys()]
            options = self.passkeys.begin_authentication(self._rp_id_for(request), allow_credential_ids=allow_ids)
            return http_proto.json_response(200, options)

        if path == f"{protocol.API_PREFIX}/auth/passkey/login/verify" and method == "POST":
            return self._handle_passkey_login_verify(request)

        # Authenticated endpoints ---------------------------------------------------------
        device = self.current_device(request)
        if device is None:
            return http_proto.api_error_response(401, "unauthorized", "valid covey_hub_session cookie required")

        if path == f"{protocol.API_PREFIX}/auth/me" and method == "GET":
            return http_proto.json_response(
                200,
                {
                    "authenticated": True,
                    "device_id": device["device_id"],
                    "label": device["label"],
                    "expires_at": device["expires_at"],
                },
            )

        if path == f"{protocol.API_PREFIX}/auth/logout" and method == "POST":
            self.store.revoke_device(device["device_id"])
            self._notify_revoked(device["device_id"])
            return http_proto.json_response(200, {"ok": True}, headers=(self._clear_cookie_header(request),))

        if path == f"{protocol.API_PREFIX}/auth/devices" and method == "GET":
            return http_proto.json_response(200, {"devices": self.store.list_devices()})

        if path.startswith(f"{protocol.API_PREFIX}/auth/devices/") and path.endswith("/revoke") and method == "POST":
            target_id = path[len(f"{protocol.API_PREFIX}/auth/devices/") : -len("/revoke")].strip("/")
            if not target_id or not self.store.revoke_device(target_id):
                return http_proto.api_error_response(404, "not_found", "device not found")
            self._notify_revoked(target_id)
            headers = (self._clear_cookie_header(request),) if target_id == device["device_id"] else ()
            return http_proto.json_response(200, {"ok": True, "device_id": target_id}, headers=headers)

        if path == f"{protocol.API_PREFIX}/auth/password/set" and method == "POST":
            body = request.json_body()
            try:
                encoded = hash_password(str(body.get("password") or ""))
            except ValueError as exc:
                return http_proto.api_error_response(400, "bad_request", str(exc))
            self.store.set_password_hash(encoded)
            return http_proto.json_response(200, {"ok": True})

        if path == f"{protocol.API_PREFIX}/auth/passkey/register/options" and method == "POST":
            exclude = [item["credential_id"] for item in self.store.list_passkeys()]
            options = self.passkeys.begin_registration(self._rp_id_for(request), exclude_credential_ids=exclude)
            return http_proto.json_response(200, options)

        if path == f"{protocol.API_PREFIX}/auth/passkey/register/verify" and method == "POST":
            return self._handle_passkey_register_verify(request)

        if path.startswith(f"{protocol.API_PREFIX}/auth/passkey/") and method == "DELETE":
            cred_id = path[len(f"{protocol.API_PREFIX}/auth/passkey/") :].strip("/")
            if not cred_id or not self.store.remove_credential(cred_id):
                return http_proto.api_error_response(404, "not_found", "passkey credential not found")
            return http_proto.json_response(200, {"ok": True, "cred_id": cred_id})

        if path == f"{protocol.API_PREFIX}/push/vapid-key" and method == "GET":
            pub = self.vapid.public_key_b64
            if not pub:
                return http_proto.api_error_response(503, "hub_unavailable", "Web Push VAPID unavailable")
            return http_proto.json_response(200, {"public_key": pub})

        if path == f"{protocol.API_PREFIX}/push/subscribe" and method == "POST":
            body = request.json_body()
            endpoint = str(body.get("endpoint") or "").strip()
            keys = body.get("keys") if isinstance(body.get("keys"), dict) else {}
            p256dh = str(keys.get("p256dh") or "").strip()
            auth_secret = str(keys.get("auth") or "").strip()
            if not endpoint.startswith("https://") or not p256dh or not auth_secret:
                return http_proto.api_error_response(400, "bad_request", "https endpoint, keys.p256dh and keys.auth are required")
            sub = self.store.upsert_push_subscription(
                device_id=device["device_id"],
                endpoint=endpoint,
                p256dh=p256dh,
                auth_secret=auth_secret,
                platform=str(body.get("platform") or "web"),
            )
            return http_proto.json_response(200, {"ok": True, "sub_id": sub["sub_id"]})

        if path.startswith(f"{protocol.API_PREFIX}/push/subscriptions/") and method == "DELETE":
            sub_id = path[len(f"{protocol.API_PREFIX}/push/subscriptions/") :].strip("/")
            if not sub_id or not self.store.remove_push_subscription(sub_id):
                return http_proto.api_error_response(404, "not_found", "push subscription not found")
            return http_proto.json_response(200, {"ok": True, "sub_id": sub_id})

        return http_proto.api_error_response(404, "not_found", f"unknown auth route {path}")

    def _handle_pair_consume(
        self,
        request: http_proto.HttpRequest,
        token: str,
        label: str = "",
    ) -> http_proto.HttpResponse:
        if not self.store.consume_pair_token(token):
            return http_proto.api_error_response(401, "unauthorized", "pair token invalid, expired or already used")
        device, session_token = self.store.create_device(
            label=label or "Paired Browser",
            ua_summary=request.header("user-agent"),
        )
        cookie = self._session_cookie_header(session_token, request, max_age=auth_store.DEFAULT_SESSION_TTL)
        if request.method == "GET":
            return http_proto.HttpResponse(status=302, body=b"", headers=(cookie, ("Location", "/")))
        return http_proto.json_response(200, {"ok": True, "device_id": device["device_id"]}, headers=(cookie,))

    def _handle_passkey_register_verify(self, request: http_proto.HttpRequest) -> http_proto.HttpResponse:
        body = request.json_body()
        try:
            verified = self.passkeys.finish_registration(
                challenge=str(body.get("challenge") or ""),
                client_data_b64=str(body.get("clientDataJSON") or ""),
                attestation_object_b64=str(body.get("attestationObject") or ""),
                allowed_origins=self.allowed_origins,
                transports=body.get("transports") if isinstance(body.get("transports"), list) else (),
            )
            stored = self.store.add_passkey(
                credential_id=verified["credential_id"],
                public_key_cose_b64=verified["public_key_cose_b64"],
                sign_count=verified["sign_count"],
                transports=verified["transports"],
                label=str(body.get("label") or "Passkey"),
            )
        except passkey.PasskeyError as exc:
            status = 503 if exc.code == "hub_unavailable" else 403 if exc.code in ("forbidden", "origin_invalid") else 400
            return http_proto.api_error_response(status, exc.code, exc.message)
        except ValueError as exc:
            return http_proto.api_error_response(409, "bad_request", str(exc))
        return http_proto.json_response(
            200,
            {"ok": True, "cred_id": stored["cred_id"], "credential_id": stored["credential_id"]},
        )

    def _handle_passkey_login_verify(self, request: http_proto.HttpRequest) -> http_proto.HttpResponse:
        body = request.json_body()
        credential_id = str(body.get("credentialId") or "")
        record = self.store.find_passkey_by_credential_id(credential_id)
        if record is None:
            return http_proto.api_error_response(401, "unauthorized", "unknown passkey credential")
        try:
            new_count = self.passkeys.finish_authentication(
                challenge=str(body.get("challenge") or ""),
                credential_record=record,
                client_data_b64=str(body.get("clientDataJSON") or ""),
                authenticator_data_b64=str(body.get("authenticatorData") or ""),
                signature_b64=str(body.get("signature") or ""),
                allowed_origins=self.allowed_origins,
            )
        except passkey.PasskeyError as exc:
            status = 503 if exc.code == "hub_unavailable" else 403 if exc.code in ("forbidden", "origin_invalid") else 400
            return http_proto.api_error_response(status, exc.code, exc.message)

        self.store.update_passkey_usage(record["cred_id"], new_count)
        req_label = str(body.get("label") or "").strip()
        device_label = req_label if req_label else str(record.get("label") or "Passkey Device")
        device, session_token = self.store.create_device(
            label=device_label,
            ua_summary=request.header("user-agent"),
        )
        cookie = self._session_cookie_header(session_token, request, max_age=auth_store.DEFAULT_SESSION_TTL)
        return http_proto.json_response(200, {"ok": True, "device_id": device["device_id"]}, headers=(cookie,))
