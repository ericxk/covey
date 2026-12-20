"""Authentication, ``covey_hub_session`` cookies, CSRF/Origin guards and Ed25519 tunnel verification.

Supports one-time ``/pair`` confirmation flows, 6-digit terminal approval codes, ``scrypt`` passwords,
WebAuthn Passkeys, instant WebSocket revocation on device removal, ``GET /api/v1/auth/capabilities`` reporting
and mandatory Ed25519 + ``typ``/``aud`` + ``jti`` anti-replay + ``owner_uid`` verification on ``tunnel.sock``.
"""
from __future__ import annotations

import asyncio
import base64
import dataclasses
import hashlib
import hmac
import html
import ipaddress
import json
import math
import re
import secrets
import threading
import time
from collections import deque
from collections.abc import Iterable
from urllib.parse import urlsplit

from covey.hub import auth_store, config as hub_config, http_proto, passkey, protocol, webpush

TUNNEL_OWNER_HEADER = "X-Covey-Verified-Owner"
TUNNEL_ASSERTION_TYP = "covey-owner-assert"
TUNNEL_ASSERTION_AUD = "covey-hub-owner"
SCRYPT_N = 16384
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32
SCRYPT_MAXMEM = 32 * 1024 * 1024
PASSWORD_MAX_BYTES = 1024
APPROVAL_TTL = 300.0
APPROVAL_CODE_DIGITS = 6
APPROVAL_MAX_PENDING = 5
JTI_TTL = 120.0
JTI_MAX_ENTRIES = 65536
RATE_WINDOW_SECONDS = 60.0
RATE_MAX_ATTEMPTS = 12
RATE_MAX_KEYS = 4096
RATE_GLOBAL_MAX_ATTEMPTS = 240
SCRYPT_MAX_CONCURRENCY = 4
_B64URL_STRICT_RE = re.compile(r"^[A-Za-z0-9_-]+={0,2}\Z")


def hash_password(password: str) -> str:
    """Hash ``password`` with stdlib ``hashlib.scrypt`` and a 16-byte random salt."""
    if not isinstance(password, str) or len(password) < 8:
        raise ValueError("password must be at least 8 characters")
    raw_bytes = password.encode("utf-8")
    if len(raw_bytes) > PASSWORD_MAX_BYTES:
        raise ValueError(f"password must be at most {PASSWORD_MAX_BYTES} bytes")
    salt = secrets.token_bytes(16)
    derived = hashlib.scrypt(
        raw_bytes,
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
    if not isinstance(password, str) or not password or not encoded:
        return False
    raw_bytes = password.encode("utf-8")
    if len(raw_bytes) > PASSWORD_MAX_BYTES:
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
    if n_val <= 1 or n_val > 65536 or (n_val & (n_val - 1)) != 0 or not (1 <= r_val <= 16) or not (1 <= p_val <= 4):
        return False
    if 128 * n_val * r_val + 128 * r_val * p_val > SCRYPT_MAXMEM:
        return False
    if not expected or len(expected) > 128:
        return False
    try:
        derived = hashlib.scrypt(
            raw_bytes,
            salt=salt,
            n=n_val,
            r=r_val,
            p=p_val,
            maxmem=SCRYPT_MAXMEM,
            dklen=len(expected),
        )
    except ValueError:
        return False
    return hmac.compare_digest(derived, expected)


def _normalize_ip_literal(host: str) -> str | None:
    clean = host.split("%", 1)[0]
    try:
        ip = ipaddress.ip_address(clean)
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return str(ip.ipv4_mapped)
    return str(ip)


def _peer_ip(peer: str) -> str:
    """Extract and normalize the client IP from ``peer`` (stripping ports and unwrapping ``::ffff:``)."""
    text = str(peer or "").strip()
    if not text:
        return "local"
    if text.startswith("[") and "]" in text:
        host = text[1 : text.index("]")]
        return _normalize_ip_literal(host) or host
    direct = _normalize_ip_literal(text)
    if direct is not None:
        return direct
    if ":" in text:
        host, port = text.rsplit(":", 1)
        if port.isascii() and port.isdigit():
            normalized = _normalize_ip_literal(host)
            if normalized is not None:
                return normalized
            if text.count(":") == 1:
                return host
    return text


def _normalize_origin(raw: str) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        return ""
    scheme = parts.scheme.lower()
    if (
        scheme not in ("http", "https")
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
    ):
        return ""
    if port is not None and (port <= 0 or port > 65535):
        return ""
    host = parts.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    default_port = 80 if scheme == "http" else 443
    return f"{scheme}://{host}" + (f":{port}" if port and port != default_port else "")


def build_allowed_origins(cfg: hub_config.HubConfig, extra_origins: Iterable[str] = ()) -> frozenset[str]:
    """Compute exact allowed ``Origin`` values for loopback HTTP, public HTTPS and optional tunnel origins."""
    origins: set[str] = set()
    if cfg.port > 0:
        port_suffix = "" if cfg.port == 80 else f":{cfg.port}"
        for host in ("127.0.0.1", "localhost", "[::1]"):
            origins.add(f"http://{host}{port_suffix}")
    if cfg.public_enabled and cfg.public_port > 0:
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


def _decode_b64url_strict(text: str, label: str) -> bytes:
    if not isinstance(text, str) or not text or not text.isascii() or not _B64URL_STRICT_RE.fullmatch(text):
        raise TunnelAuthError(f"invalid base64url in {label}")
    if "=" in text:
        if len(text) % 4 != 0 or "=" in text.rstrip("="):
            raise TunnelAuthError(f"invalid base64url padding in {label}")
    elif len(text) % 4 == 1:
        raise TunnelAuthError(f"invalid base64url length in {label}")
    raw = text.encode("ascii")
    try:
        return base64.urlsafe_b64decode(raw + b"=" * ((-len(raw)) % 4))
    except ValueError:
        raise TunnelAuthError(f"invalid base64url in {label}") from None


def _load_ed25519_public_key(raw: bytes | str):
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ed25519
    except ImportError as exc:
        raise TunnelAuthError(f"cryptography required for tunnel Ed25519 verification: {exc}") from None

    data = raw.encode("utf-8") if isinstance(raw, str) else bytes(raw)
    if b"BEGIN PUBLIC KEY" in data:
        try:
            key = serialization.load_pem_public_key(data)
        except (ValueError, TypeError) as exc:
            raise TunnelAuthError(f"invalid Ed25519 PEM public key: {exc}") from None
        if not isinstance(key, ed25519.Ed25519PublicKey):
            raise TunnelAuthError("tunnel public key is not Ed25519")
        return key
    if len(data) == 32:
        try:
            return ed25519.Ed25519PublicKey.from_public_bytes(data)
        except ValueError as exc:
            raise TunnelAuthError(f"invalid Ed25519 public key bytes: {exc}") from None
    try:
        text_key = data.decode("ascii").strip()
    except UnicodeDecodeError:
        raise TunnelAuthError("invalid Ed25519 public key encoding") from None
    decoded = _decode_b64url_strict(text_key, "Ed25519 public key")
    if len(decoded) != 32:
        raise TunnelAuthError("Ed25519 public key must be 32 bytes or PEM")
    try:
        return ed25519.Ed25519PublicKey.from_public_bytes(decoded)
    except ValueError as exc:
        raise TunnelAuthError(f"invalid Ed25519 public key bytes: {exc}") from None


class TunnelVerifier:
    """Enforce Ed25519 signature, ``typ``/``aud``, ``exp``, ``jti`` anti-replay and ``owner_uid`` on ``tunnel.sock``."""

    def __init__(
        self,
        owner_uid: str = "",
        public_keys: dict[str, bytes | str] | None = None,
        machine_id: str = "",
        jti_ttl: float = JTI_TTL,
        max_exp_ahead: float = JTI_TTL,
        max_jti_entries: int = JTI_MAX_ENTRIES,
    ):
        self.owner_uid = str(owner_uid or "").strip()
        self.machine_id = str(machine_id or "").strip()
        self.jti_ttl = min(max(1.0, float(jti_ttl)), JTI_TTL)
        self.max_exp_ahead = min(max(1.0, float(max_exp_ahead)), self.jti_ttl)
        self.max_jti_entries = max(1, int(max_jti_entries))
        self._raw_keys: dict[str, bytes | str] = dict(public_keys or {})
        self._parsed_keys: dict[str, object] = {}
        self._key_errors: dict[str, str] = {}
        for kid, raw_key in self._raw_keys.items():
            clean_kid = str(kid).strip()
            if not clean_kid:
                continue
            try:
                self._parsed_keys[clean_kid] = _load_ed25519_public_key(raw_key)
            except TunnelAuthError as exc:
                self._key_errors[clean_kid] = str(exc)
        self._lock = threading.Lock()
        self._seen_jti: dict[str, float] = {}

    @property
    def configured(self) -> bool:
        return bool(self.owner_uid and self._parsed_keys)

    @property
    def key_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._parsed_keys))

    def _prune_jti(self, now: float) -> None:
        expired = [jti for jti, exp_at in self._seen_jti.items() if exp_at < now]
        for jti in expired:
            self._seen_jti.pop(jti, None)

    def verify(self, header_value: str, now: float | None = None) -> TunnelIdentity:
        """Verify ``X-Covey-Verified-Owner``; raises ``TunnelAuthError`` (mapped to HTTP 403) on any defect."""
        if not self.owner_uid or not (self._parsed_keys or self._key_errors):
            raise TunnelAuthError("tunnel verifier is not configured with owner_uid and public keys")
        token = str(header_value or "").strip()
        if not token or not token.isascii():
            raise TunnelAuthError(f"missing or non-ASCII {TUNNEL_OWNER_HEADER} header")
        parts = token.split(".")
        if len(parts) != 3 or not all(parts):
            raise TunnelAuthError(f"malformed {TUNNEL_OWNER_HEADER} assertion")
        kid, payload_b64, sig_b64 = parts
        pub_key = self._parsed_keys.get(kid)
        if pub_key is None:
            if kid in self._key_errors:
                raise TunnelAuthError(f"invalid tunnel signing key {kid!r}: {self._key_errors[kid]}")
            raise TunnelAuthError(f"unknown tunnel signing key id {kid!r}")

        try:
            from cryptography.exceptions import InvalidSignature
        except ImportError as exc:
            raise TunnelAuthError(f"cryptography missing: {exc}") from None

        sig_bytes = _decode_b64url_strict(sig_b64, "tunnel assertion signature")
        payload_bytes = _decode_b64url_strict(payload_b64, "tunnel assertion payload")

        signing_input = f"{kid}.{payload_b64}".encode("ascii")
        try:
            pub_key.verify(sig_bytes, signing_input)  # type: ignore[union-attr]
        except InvalidSignature:
            raise TunnelAuthError("invalid Ed25519 tunnel assertion signature") from None

        def _reject_const(tok: str) -> None:
            raise ValueError(f"unsupported JSON constant {tok}")

        try:
            payload = json.loads(payload_bytes.decode("utf-8"), parse_constant=_reject_const)
        except (UnicodeDecodeError, ValueError):
            raise TunnelAuthError("invalid tunnel assertion JSON payload") from None
        if not isinstance(payload, dict):
            raise TunnelAuthError("tunnel assertion payload must be an object")

        raw_typ = payload.get("typ")
        raw_aud = payload.get("aud")
        if (
            not isinstance(raw_typ, str)
            or not hmac.compare_digest(raw_typ, TUNNEL_ASSERTION_TYP)
            or not isinstance(raw_aud, str)
            or not hmac.compare_digest(raw_aud, TUNNEL_ASSERTION_AUD)
        ):
            raise TunnelAuthError("tunnel assertion typ or aud mismatch")

        raw_owner = payload.get("owner_uid")
        raw_machine = payload.get("machine_id")
        raw_jti = payload.get("jti")
        raw_exp = payload.get("exp")
        if (
            not isinstance(raw_owner, str)
            or not raw_owner.strip()
            or not isinstance(raw_jti, str)
            or not raw_jti.strip()
            or (raw_machine is not None and not isinstance(raw_machine, str))
            or not isinstance(raw_exp, (int, float))
            or isinstance(raw_exp, bool)
        ):
            raise TunnelAuthError("tunnel assertion missing owner_uid, jti, valid machine_id or numeric exp")
        try:
            exp = float(raw_exp)
        except OverflowError:
            raise TunnelAuthError("tunnel assertion exp overflow") from None
        if not math.isfinite(exp):
            raise TunnelAuthError("tunnel assertion exp must be finite")

        owner_uid = raw_owner
        jti = raw_jti
        machine_id = raw_machine or ""

        ts = time.time() if now is None else float(now)
        if exp < ts:
            raise TunnelAuthError("tunnel assertion expired")
        if exp > ts + self.max_exp_ahead:
            raise TunnelAuthError("tunnel assertion exp too far in future")
        if not hmac.compare_digest(owner_uid, self.owner_uid):
            raise TunnelAuthError("tunnel assertion owner_uid mismatch")
        if self.machine_id and (not machine_id or not hmac.compare_digest(machine_id, self.machine_id)):
            raise TunnelAuthError("tunnel assertion machine_id mismatch")

        with self._lock:
            self._prune_jti(ts)
            if jti in self._seen_jti:
                raise TunnelAuthError("tunnel assertion jti replay detected")
            if len(self._seen_jti) >= self.max_jti_entries:
                raise TunnelAuthError("tunnel jti replay cache full")
            self._seen_jti[jti] = exp

        return TunnelIdentity(kid=kid, owner_uid=owner_uid, machine_id=machine_id, exp=exp, jti=jti)


# Approval codes & rate limiting --------------------------------------------------------------


@dataclasses.dataclass
class _ApprovalEntry:
    request_id: str
    code: str
    label: str
    ua_summary: str
    peer_ip: str
    expires_at: float
    approved: bool = False
    consumed: bool = False


class _RateLimiter:
    def __init__(
        self,
        window: float = RATE_WINDOW_SECONDS,
        limit: int = RATE_MAX_ATTEMPTS,
        max_keys: int = RATE_MAX_KEYS,
        global_limit: int = RATE_GLOBAL_MAX_ATTEMPTS,
    ):
        self.window = window
        self.limit = limit
        self.max_keys = max(1, int(max_keys))
        self.global_limit = max(limit, int(global_limit))
        self._lock = threading.Lock()
        self._hits: dict[str, deque[float]] = {}
        self._global_hits: deque[float] = deque()

    def _prune_locked(self, cutoff: float) -> None:
        while self._global_hits and self._global_hits[0] < cutoff:
            self._global_hits.popleft()
        empty_keys: list[str] = []
        for bucket_key, bucket in self._hits.items():
            while bucket and bucket[0] < cutoff:
                bucket.popleft()
            if not bucket:
                empty_keys.append(bucket_key)
        for bucket_key in empty_keys:
            self._hits.pop(bucket_key, None)

    def allow(self, key: str, now: float | None = None) -> bool:
        ts = time.time() if now is None else float(now)
        cutoff = ts - self.window
        with self._lock:
            self._prune_locked(cutoff)
            if len(self._global_hits) >= self.global_limit:
                return False
            bucket = self._hits.get(key)
            if bucket is None:
                if len(self._hits) >= self.max_keys:
                    return False
                bucket = deque()
                self._hits[key] = bucket
            if len(bucket) >= self.limit:
                return False
            bucket.append(ts)
            self._global_hits.append(ts)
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
        self._scrypt_sem: asyncio.Semaphore | None = None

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
        """Require exactly one non-empty exact-match ``Origin`` header (prevents CSRF and CSWSH)."""
        origins = request.header_values("origin")
        if len(origins) != 1 or not origins[0]:
            return http_proto.api_error_response(403, "origin_invalid", "exactly one Origin header is required")
        raw = origins[0]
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
        """Enforce mandatory single-header Ed25519 verification on every request arriving via ``tunnel.sock``."""
        if not request.via_tunnel:
            return None
        headers = request.header_values(TUNNEL_OWNER_HEADER)
        if len(headers) != 1:
            return http_proto.api_error_response(403, "forbidden", f"exactly one {TUNNEL_OWNER_HEADER} header is required")
        try:
            self.tunnel_verifier.verify(headers[0])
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
            try:
                parts = urlsplit(origin)
            except ValueError:
                parts = None
            if parts is not None and parts.hostname:
                return parts.hostname.lower()
        host = request.header("host").split(":", 1)[0].strip("[]").lower()
        return host or "localhost"

    # Approval codes (6-digit unique terminal confirmation) -------------------------------

    def _prune_approvals(self, now: float) -> None:
        expired = [rid for rid, entry in self._approvals.items() if entry.expires_at <= now or entry.consumed]
        for rid in expired:
            self._approvals.pop(rid, None)

    def list_pending_approvals(self, now: float | None = None) -> list[dict]:
        """Return unapproved pending approval requests with device label, UA and source IP."""
        ts = time.time() if now is None else float(now)
        with self._lock:
            self._prune_approvals(ts)
            return [
                {
                    "request_id": entry.request_id,
                    "label": entry.label,
                    "ua_summary": entry.ua_summary,
                    "peer_ip": entry.peer_ip,
                    "expires_at": entry.expires_at,
                    "approved": entry.approved,
                }
                for entry in self._approvals.values()
                if not entry.consumed and entry.expires_at > ts
            ]

    def start_approval(
        self,
        label: str = "",
        ua_summary: str = "",
        peer: str = "",
        now: float | None = None,
    ) -> dict:
        """Create a pending unique 6-digit approval login request within the global pending queue cap."""
        ts = time.time() if now is None else float(now)
        request_id = "apr_" + secrets.token_hex(12)
        peer_ip = _peer_ip(peer)
        modulus = 10**APPROVAL_CODE_DIGITS
        with self._lock:
            self._prune_approvals(ts)
            if len(self._approvals) >= APPROVAL_MAX_PENDING:
                raise http_proto.HttpError(429, "rate_limited", "too many pending approval requests")
            active_codes = {item.code for item in self._approvals.values()}
            code = ""
            for _ in range(32):
                candidate = f"{secrets.randbelow(modulus):0{APPROVAL_CODE_DIGITS}d}"
                if candidate not in active_codes:
                    code = candidate
                    break
            if not code:
                raise http_proto.HttpError(429, "rate_limited", "unable to allocate unique approval code")
            entry = _ApprovalEntry(
                request_id=request_id,
                code=code,
                label=str(label or "Web Browser"),
                ua_summary=str(ua_summary or ""),
                peer_ip=peer_ip,
                expires_at=ts + APPROVAL_TTL,
            )
            self._approvals[request_id] = entry
        return {"request_id": request_id, "code": code, "expires_at": entry.expires_at}

    def approve_login_detail(self, code_or_request_id: str, now: float | None = None) -> dict | None:
        """Approve a single unambiguous pending login request and return its device metadata, or ``None``."""
        target = str(code_or_request_id or "").strip()
        if not target:
            return None
        ts = time.time() if now is None else float(now)
        with self._lock:
            self._prune_approvals(ts)
            matches = [
                entry
                for entry in self._approvals.values()
                if entry.expires_at > ts
                and not entry.consumed
                and not entry.approved
                and (hmac.compare_digest(entry.request_id, target) or hmac.compare_digest(entry.code, target))
            ]
            if len(matches) != 1:
                return None
            matched = matches[0]
            matched.approved = True
            return {
                "request_id": matched.request_id,
                "label": matched.label,
                "ua_summary": matched.ua_summary,
                "peer_ip": matched.peer_ip,
            }

    def approve_login(self, code_or_request_id: str, now: float | None = None) -> bool:
        """Approve a pending login request from a trusted local terminal or ctrl UDS."""
        return self.approve_login_detail(code_or_request_id, now=now) is not None

    def finish_approval(self, request_id: str, now: float | None = None) -> tuple[dict, str] | None:
        """Exchange an approved login request for a new ``covey_hub_session`` device."""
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
        crypto_ok = bool(crypto["available"])
        vapid_pub = self.vapid.peek_public_key_b64() if crypto_ok else ""
        passkey_list = self.store.list_passkeys()
        return {
            "cryptography": crypto,
            "passkey": {
                "available": crypto_ok,
                "algorithms": ["ES256", "RS256"],
                "attestation": "none",
                "registered_count": len(passkey_list),
            },
            "webpush": {
                "available": crypto_ok,
                "vapid_public_key": vapid_pub,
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

    def _matches_auth_prefix(self, path: str) -> bool:
        auth_base = f"{protocol.API_PREFIX}/auth"
        push_base = f"{protocol.API_PREFIX}/push"
        return (
            path == auth_base
            or path.startswith(f"{auth_base}/")
            or path == push_base
            or path.startswith(f"{push_base}/")
        )

    async def handle_http_async(self, request: http_proto.HttpRequest) -> http_proto.HttpResponse | None:
        """Async wrapper executing ``scrypt`` and ``AuthStore`` disk writes off the event loop."""
        path = request.path
        if not ((path == "/pair" and request.method in ("GET", "HEAD")) or self._matches_auth_prefix(path)):
            return None
        is_scrypt = path in (f"{protocol.API_PREFIX}/auth/password", f"{protocol.API_PREFIX}/auth/password/set")
        if is_scrypt:
            if self._scrypt_sem is None:
                self._scrypt_sem = asyncio.Semaphore(SCRYPT_MAX_CONCURRENCY)
            async with self._scrypt_sem:
                return await asyncio.to_thread(self.handle_http, request)
        return await asyncio.to_thread(self.handle_http, request)

    def handle_http(self, request: http_proto.HttpRequest) -> http_proto.HttpResponse | None:
        """Dispatch ``/pair``, ``/api/v1/auth/*`` and ``/api/v1/push/*`` endpoints; return ``None`` if unmatched."""
        path = request.path
        method = request.method

        if path == "/pair" and method in ("GET", "HEAD"):
            return self._render_pair_confirm_page(request.query_param("token"))

        if not self._matches_auth_prefix(path):
            return None

        if path == f"{protocol.API_PREFIX}/auth/capabilities" and method == "GET":
            return http_proto.json_response(200, self.capabilities())

        csrf_err = self.check_csrf_and_origin(request)
        if csrf_err is not None:
            return csrf_err

        client_ip = _peer_ip(request.peer)

        # Unauthenticated auth entrypoints ------------------------------------------------
        if path == f"{protocol.API_PREFIX}/auth/pair" and method == "POST":
            if not self._rate.allow(f"pair:{client_ip}"):
                return http_proto.api_error_response(429, "rate_limited", "too many pairing attempts")
            body = request.json_body()
            return self._handle_pair_consume(request, str(body.get("token") or ""), label=str(body.get("label") or ""))

        if path == f"{protocol.API_PREFIX}/auth/approval/start" and method == "POST":
            if not self._rate.allow(f"apr:{client_ip}"):
                return http_proto.api_error_response(429, "rate_limited", "too many approval attempts")
            body = request.json_body()
            started = self.start_approval(
                label=str(body.get("label") or "Web Browser"),
                ua_summary=request.header("user-agent"),
                peer=request.peer,
            )
            return http_proto.json_response(200, started)

        if path == f"{protocol.API_PREFIX}/auth/approval/finish" and method == "POST":
            if not self._rate.allow(f"aprf:{client_ip}"):
                return http_proto.api_error_response(429, "rate_limited", "too many approval finish attempts")
            body = request.json_body()
            try:
                issued = self.finish_approval(str(body.get("request_id") or ""))
            except OSError:
                return http_proto.api_error_response(503, "hub_unavailable", "auth store unavailable")
            if issued is None:
                return http_proto.api_error_response(401, "unauthorized", "approval request pending, invalid or expired")
            device, token = issued
            cookie = self._session_cookie_header(token, request, max_age=auth_store.DEFAULT_SESSION_TTL)
            return http_proto.json_response(200, {"ok": True, "device_id": device["device_id"]}, headers=(cookie,))

        if path == f"{protocol.API_PREFIX}/auth/password" and method == "POST":
            if not self._rate.allow(f"pwd:{client_ip}"):
                return http_proto.api_error_response(429, "rate_limited", "too many password attempts")
            body = request.json_body()
            stored = self.store.get_password_hash()
            if not stored or not verify_password(str(body.get("password") or ""), stored):
                return http_proto.api_error_response(401, "unauthorized", "invalid password")
            try:
                device, token = self.store.create_device(
                    label=str(body.get("label") or "Web Browser"),
                    ua_summary=request.header("user-agent"),
                )
            except OSError:
                return http_proto.api_error_response(503, "hub_unavailable", "auth store unavailable")
            cookie = self._session_cookie_header(token, request, max_age=auth_store.DEFAULT_SESSION_TTL)
            return http_proto.json_response(200, {"ok": True, "device_id": device["device_id"]}, headers=(cookie,))

        if path == f"{protocol.API_PREFIX}/auth/passkey/login/options" and method == "POST":
            if not self._rate.allow(f"pkopt:{client_ip}"):
                return http_proto.api_error_response(429, "rate_limited", "too many passkey login attempts")
            allow_ids = [item["credential_id"] for item in self.store.list_passkeys()]
            try:
                options = self.passkeys.begin_authentication(self._rp_id_for(request), allow_credential_ids=allow_ids)
            except passkey.PasskeyError as exc:
                status = 429 if exc.code == "rate_limited" else 400
                return http_proto.api_error_response(status, exc.code, exc.message)
            return http_proto.json_response(200, options)

        if path == f"{protocol.API_PREFIX}/auth/passkey/login/verify" and method == "POST":
            if not self._rate.allow(f"pkver:{client_ip}"):
                return http_proto.api_error_response(429, "rate_limited", "too many passkey login attempts")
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
            return http_proto.json_response(
                200,
                {"ok": True, "persisted": not bool(self.store.last_flush_error)},
                headers=(self._clear_cookie_header(request),),
            )

        if path == f"{protocol.API_PREFIX}/auth/devices" and method == "GET":
            return http_proto.json_response(200, {"devices": self.store.list_devices()})

        if path.startswith(f"{protocol.API_PREFIX}/auth/devices/") and path.endswith("/revoke") and method == "POST":
            target_id = path[len(f"{protocol.API_PREFIX}/auth/devices/") : -len("/revoke")].strip("/")
            if not target_id or not self.store.revoke_device(target_id):
                return http_proto.api_error_response(404, "not_found", "device not found")
            self._notify_revoked(target_id)
            headers = (self._clear_cookie_header(request),) if target_id == device["device_id"] else ()
            return http_proto.json_response(
                200,
                {"ok": True, "device_id": target_id, "persisted": not bool(self.store.last_flush_error)},
                headers=headers,
            )

        if path == f"{protocol.API_PREFIX}/auth/password/set" and method == "POST":
            body = request.json_body()
            try:
                encoded = hash_password(str(body.get("password") or ""))
            except ValueError as exc:
                return http_proto.api_error_response(400, "bad_request", str(exc))
            try:
                self.store.set_password_hash(encoded)
            except OSError:
                return http_proto.api_error_response(503, "hub_unavailable", "auth store unavailable")
            return http_proto.json_response(200, {"ok": True})

        if path == f"{protocol.API_PREFIX}/auth/passkey/register/options" and method == "POST":
            exclude = [item["credential_id"] for item in self.store.list_passkeys()]
            try:
                options = self.passkeys.begin_registration(self._rp_id_for(request), exclude_credential_ids=exclude)
            except passkey.PasskeyError as exc:
                status = 429 if exc.code == "rate_limited" else 400
                return http_proto.api_error_response(status, exc.code, exc.message)
            return http_proto.json_response(200, options)

        if path == f"{protocol.API_PREFIX}/auth/passkey/register/verify" and method == "POST":
            return self._handle_passkey_register_verify(request)

        if path.startswith(f"{protocol.API_PREFIX}/auth/passkey/") and method == "DELETE":
            cred_id = path[len(f"{protocol.API_PREFIX}/auth/passkey/") :].strip("/")
            try:
                removed = bool(cred_id) and self.store.remove_credential(cred_id, kind="passkey")
            except OSError:
                return http_proto.api_error_response(503, "hub_unavailable", "auth store unavailable")
            if not removed:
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
            try:
                webpush.validate_push_endpoint(endpoint)
                webpush.validate_push_keys(p256dh, auth_secret)
            except webpush.WebPushError as exc:
                return http_proto.api_error_response(400, "bad_request", str(exc))
            try:
                sub = self.store.upsert_push_subscription(
                    device_id=device["device_id"],
                    endpoint=endpoint,
                    p256dh=p256dh,
                    auth_secret=auth_secret,
                    platform=str(body.get("platform") or "web"),
                )
            except ValueError as exc:
                return http_proto.api_error_response(429, "rate_limited", str(exc))
            except OSError:
                return http_proto.api_error_response(503, "hub_unavailable", "auth store unavailable")
            return http_proto.json_response(200, {"ok": True, "sub_id": sub["sub_id"]})

        if path.startswith(f"{protocol.API_PREFIX}/push/subscriptions/") and method == "DELETE":
            sub_id = path[len(f"{protocol.API_PREFIX}/push/subscriptions/") :].strip("/")
            try:
                removed = bool(sub_id) and self.store.remove_push_subscription(sub_id)
            except OSError:
                return http_proto.api_error_response(503, "hub_unavailable", "auth store unavailable")
            if not removed:
                return http_proto.api_error_response(404, "not_found", "push subscription not found")
            return http_proto.json_response(200, {"ok": True, "sub_id": sub_id})

        return http_proto.api_error_response(404, "not_found", f"unknown auth route {path}")

    def _render_pair_confirm_page(self, token: str) -> http_proto.HttpResponse:
        """Render a read-only HTML confirmation page for ``GET /pair`` with per-response CSP nonce."""
        safe_token = html.escape(str(token or "").strip(), quote=True)
        nonce = secrets.token_urlsafe(16)
        page = (
            "<!doctype html><meta charset=\"utf-8\">"
            "<meta name=\"referrer\" content=\"no-referrer\">"
            "<title>Covey Hub Pairing</title>"
            "<body style=\"font-family:system-ui,sans-serif;max-width:420px;margin:48px auto;padding:16px\">"
            "<h1>确认配对登录</h1>"
            "<p>点击下方按钮完成一次性设备配对并建立会话（页面预览不会消耗配对码）。</p>"
            f"<input id=\"pair-tok\" type=\"hidden\" value=\"{safe_token}\">"
            "<button id=\"pair-btn\" type=\"button\" style=\"padding:10px 18px;font-size:15px\">确认登录</button>"
            "<p id=\"pair-msg\" style=\"color:#666;font-size:13px\"></p>"
            f"<script nonce=\"{nonce}\">"
            "document.getElementById('pair-btn').addEventListener('click',async()=>{"
            "const m=document.getElementById('pair-msg');m.textContent='正在验证...';"
            "const tok=document.getElementById('pair-tok').value;"
            f"const r=await fetch('{protocol.API_PREFIX}/auth/pair',{{"
            f"method:'POST',headers:{{'Content-Type':'application/json','{protocol.CSRF_HEADER}':'{protocol.CSRF_VALUE}'}},"
            "body:JSON.stringify({token:tok})});"
            "if(r.ok){location.replace('/');}else{m.textContent='配对码无效、已过期或已使用';}"
            "});"
            "</script></body>"
        ).encode("utf-8")
        headers = (
            ("Content-Type", "text/html; charset=utf-8"),
            ("Cache-Control", "no-store"),
            ("Referrer-Policy", "no-referrer"),
            (
                "Content-Security-Policy",
                f"default-src 'self'; script-src 'nonce-{nonce}'; style-src 'self' 'unsafe-inline'; "
                "connect-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'self'",
            ),
        )
        return http_proto.HttpResponse(status=200, body=page, headers=headers)

    def _handle_pair_consume(
        self,
        request: http_proto.HttpRequest,
        token: str,
        label: str = "",
    ) -> http_proto.HttpResponse:
        try:
            consumed = self.store.consume_pair_token(token)
        except OSError:
            return http_proto.api_error_response(503, "hub_unavailable", "auth store unavailable")
        if not consumed:
            return http_proto.api_error_response(401, "unauthorized", "pair token invalid, expired or already used")
        try:
            device, session_token = self.store.create_device(
                label=label or "Paired Browser",
                ua_summary=request.header("user-agent"),
            )
        except OSError:
            return http_proto.api_error_response(503, "hub_unavailable", "auth store unavailable")
        cookie = self._session_cookie_header(session_token, request, max_age=auth_store.DEFAULT_SESSION_TTL)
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
            status = (
                503
                if exc.code == "hub_unavailable"
                else 429
                if exc.code == "rate_limited"
                else 403
                if exc.code in ("forbidden", "origin_invalid")
                else 400
            )
            return http_proto.api_error_response(status, exc.code, exc.message)
        except ValueError as exc:
            return http_proto.api_error_response(409, "bad_request", str(exc))
        except OSError:
            return http_proto.api_error_response(503, "hub_unavailable", "auth store unavailable")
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
            status = (
                503
                if exc.code == "hub_unavailable"
                else 429
                if exc.code == "rate_limited"
                else 403
                if exc.code in ("forbidden", "origin_invalid")
                else 400
            )
            return http_proto.api_error_response(status, exc.code, exc.message)

        try:
            self.store.update_passkey_usage(record["cred_id"], new_count)
            req_label = str(body.get("label") or "").strip()
            device_label = req_label if req_label else str(record.get("label") or "Passkey Device")
            device, session_token = self.store.create_device(
                label=device_label,
                ua_summary=request.header("user-agent"),
            )
        except OSError:
            return http_proto.api_error_response(503, "hub_unavailable", "auth store unavailable")
        cookie = self._session_cookie_header(session_token, request, max_age=auth_store.DEFAULT_SESSION_TTL)
        return http_proto.json_response(200, {"ok": True, "device_id": device["device_id"]}, headers=(cookie,))
