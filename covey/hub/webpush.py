"""VAPID 0600 key management, RFC 8291 ``aes128gcm`` encryption and async Web Push delivery.

Uses lazy ``cryptography`` imports to stay standard-library-safe at module load time, pools Keep-Alive
HTTP/HTTPS connections, respects outbound proxy settings and honors ``HTTP 429 Retry-After`` backoff.
"""
from __future__ import annotations

import asyncio
import base64
import dataclasses
import email.utils
import http.client
import json
import logging
import secrets
import ssl
import struct
import threading
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from covey.hub import auth_store, config as hub_config

_LOG = logging.getLogger(__name__)

DEFAULT_VAPID_SUBJECT = "mailto:covey-hub@localhost"
DEFAULT_TTL = 43200
MAX_RETRIES = 3
BASE_BACKOFF = 1.0
MAX_RETRY_AFTER = 120.0
RECORD_SIZE = 4096


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    raw = str(text or "").strip().encode("ascii")
    return base64.urlsafe_b64decode(raw + b"=" * ((-len(raw)) % 4))


class WebPushError(Exception):
    """Raised when VAPID or RFC 8291 Web Push encryption cannot run."""


class VapidKeys:
    """Manage the ``0600`` EC P-256 VAPID keypair at ``<data_home>/hub/vapid.pem``."""

    def __init__(self, data_home: Path | str, subject: str = DEFAULT_VAPID_SUBJECT):
        self.hub_dir = hub_config.hub_dir(data_home)
        self.pem_path = self.hub_dir / hub_config.VAPID_KEY_FILE
        self.subject = subject
        self._lock = threading.Lock()
        self._private_key = None
        self._public_key_b64 = ""
        self._error = ""

    def ensure_loaded(self) -> bool:
        """Load or generate ``vapid.pem`` (0600); returns ``False`` if ``cryptography`` is absent."""
        with self._lock:
            if self._private_key is not None:
                return True
            try:
                from cryptography.hazmat.primitives import serialization
                from cryptography.hazmat.primitives.asymmetric import ec
            except ImportError as exc:
                self._error = str(exc)
                return False

            if self.pem_path.is_file():
                pem_bytes = self.pem_path.read_bytes()
                private_key = serialization.load_pem_private_key(pem_bytes, password=None)
            else:
                private_key = ec.generate_private_key(ec.SECP256R1())
                pem_bytes = private_key.private_bytes(
                    encoding=serialization.Encoding.PEM,
                    format=serialization.PrivateFormat.PKCS8,
                    encryption_algorithm=serialization.NoEncryption(),
                )
                auth_store.atomic_write_private_bytes(self.pem_path, pem_bytes)

            pub_bytes = private_key.public_key().public_bytes(
                encoding=serialization.Encoding.X962,
                format=serialization.PublicFormat.UncompressedPoint,
            )
            self._private_key = private_key
            self._public_key_b64 = _b64url_encode(pub_bytes)
            self._error = ""
            return True

    @property
    def public_key_b64(self) -> str:
        """Base64url 65-byte uncompressed P-256 ``applicationServerKey``, or ``''`` if unavailable."""
        if not self.ensure_loaded():
            return ""
        return self._public_key_b64

    @property
    def error(self) -> str:
        return self._error

    def auth_headers(self, endpoint: str, ttl: int = DEFAULT_TTL, now: float | None = None) -> dict[str, str]:
        """Build RFC 8292 ``Authorization: vapid t=..., k=...`` headers for ``endpoint``."""
        if not self.ensure_loaded():
            raise WebPushError(f"VAPID unavailable: {self._error or 'cryptography missing'}")
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec, utils

        parts = urlsplit(endpoint)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise WebPushError(f"invalid push endpoint: {endpoint}")
        default_port = 443 if parts.scheme == "https" else 80
        host_fmt = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
        aud = f"{parts.scheme}://{host_fmt}" + (f":{parts.port}" if parts.port and parts.port != default_port else "")

        ts = int(time.time() if now is None else now)
        header_b64 = _b64url_encode(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode("utf-8"))
        claims = {"aud": aud, "exp": ts + min(int(ttl), 86400), "sub": self.subject}
        claims_b64 = _b64url_encode(json.dumps(claims, separators=(",", ":")).encode("utf-8"))
        signing_input = f"{header_b64}.{claims_b64}".encode("ascii")

        der_sig = self._private_key.sign(signing_input, ec.ECDSA(hashes.SHA256()))
        r_int, s_int = utils.decode_dss_signature(der_sig)
        raw_sig = r_int.to_bytes(32, "big") + s_int.to_bytes(32, "big")
        jwt_token = f"{header_b64}.{claims_b64}.{_b64url_encode(raw_sig)}"
        return {
            "Authorization": f"vapid t={jwt_token}, k={self._public_key_b64}",
            "TTL": str(max(60, int(ttl))),
        }


def encrypt_aes128gcm(plaintext: bytes, p256dh_b64: str, auth_secret_b64: str) -> bytes:
    """Encrypt ``plaintext`` into an RFC 8291 ``aes128gcm`` Web Push payload."""
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    except ImportError as exc:
        raise WebPushError(f"cryptography required for Web Push encryption: {exc}") from None

    ua_pub_bytes = _b64url_decode(p256dh_b64)
    auth_secret = _b64url_decode(auth_secret_b64)
    if len(ua_pub_bytes) != 65 or ua_pub_bytes[0] != 0x04:
        raise WebPushError("subscriber p256dh must be a 65-byte uncompressed P-256 point")
    if len(auth_secret) < 16:
        raise WebPushError("subscriber auth_secret must be at least 16 bytes")

    ua_pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_pub_bytes)
    as_priv = ec.generate_private_key(ec.SECP256R1())
    as_pub_bytes = as_priv.public_key().public_bytes(
        encoding=serialization.Encoding.X962,
        format=serialization.PublicFormat.UncompressedPoint,
    )

    shared_secret = as_priv.exchange(ec.ECDH(), ua_pub)
    ikm = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=auth_secret,
        info=b"WebPush: info\x00" + ua_pub_bytes + as_pub_bytes,
    ).derive(shared_secret)

    salt = secrets.token_bytes(16)
    cek = HKDF(
        algorithm=hashes.SHA256(),
        length=16,
        salt=salt,
        info=b"Content-Encoding: aes128gcm\x00",
    ).derive(ikm)
    nonce = HKDF(
        algorithm=hashes.SHA256(),
        length=12,
        salt=salt,
        info=b"Content-Encoding: nonce\x00",
    ).derive(ikm)

    # RFC 8188 final record delimiter byte 0x02 appended to plaintext.
    ciphertext = AESGCM(cek).encrypt(nonce, plaintext + b"\x02", b"")
    header = salt + struct.pack(">IB", RECORD_SIZE, len(as_pub_bytes)) + as_pub_bytes
    return header + ciphertext


def parse_retry_after(value: str, now: float | None = None) -> float | None:
    """Parse an HTTP ``Retry-After`` header (integer seconds or HTTP-date) into delay seconds."""
    text = str(value or "").strip()
    if not text:
        return None
    if text.isdigit():
        return min(float(int(text)), MAX_RETRY_AFTER)
    try:
        dt = email.utils.parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    ts = time.time() if now is None else float(now)
    return max(0.0, min(dt.timestamp() - ts, MAX_RETRY_AFTER))


@dataclasses.dataclass(frozen=True)
class PushDeliveryResult:
    """Outcome of one Web Push send attempt sequence."""

    ok: bool
    status: int
    gone: bool = False
    attempts: int = 1
    error: str = ""


class _ConnectionPool:
    """Keep-Alive ``http.client`` connection pool keyed by ``(scheme, host, port, proxy)``."""

    def __init__(self, timeout: float = 15.0):
        self.timeout = timeout
        self._lock = threading.Lock()
        self._conns: dict[tuple[str, str, int, str], http.client.HTTPConnection] = {}

    def _proxy_for(self, scheme: str, hostname: str) -> str:
        proxies = urllib.request.getproxies()
        if urllib.request.proxy_bypass(hostname):
            return ""
        if scheme in proxies and proxies[scheme]:
            return str(proxies[scheme])
        return str(proxies.get("all") or "")

    def _open(self, scheme: str, host: str, port: int, proxy_url: str) -> http.client.HTTPConnection:
        if proxy_url:
            p = urlsplit(proxy_url)
            proxy_host = p.hostname or ""
            proxy_port = p.port or (443 if p.scheme == "https" else 80)
            if scheme == "https":
                conn: http.client.HTTPConnection = http.client.HTTPSConnection(
                    proxy_host, proxy_port, timeout=self.timeout, context=ssl.create_default_context()
                )
                conn.set_tunnel(host, port)
                return conn
            return http.client.HTTPConnection(proxy_host, proxy_port, timeout=self.timeout)
        if scheme == "https":
            return http.client.HTTPSConnection(
                host, port, timeout=self.timeout, context=ssl.create_default_context()
            )
        return http.client.HTTPConnection(host, port, timeout=self.timeout)

    def post(self, endpoint: str, body: bytes, headers: dict[str, str]) -> tuple[int, dict[str, str]]:
        """Execute a POST over a reused Keep-Alive connection with one stale-connection retry."""
        parts = urlsplit(endpoint)
        scheme = parts.scheme.lower()
        host = parts.hostname or ""
        port = parts.port or (443 if scheme == "https" else 80)
        proxy_url = self._proxy_for(scheme, host)
        key = (scheme, host, port, proxy_url)
        target = endpoint if (proxy_url and scheme == "http") else (parts.path or "/") + (
            f"?{parts.query}" if parts.query else ""
        )
        req_headers = {**headers, "Connection": "keep-alive"}

        for attempt in range(2):
            with self._lock:
                conn = self._conns.pop(key, None)
            if conn is None:
                conn = self._open(scheme, host, port, proxy_url)
            try:
                conn.request("POST", target, body=body, headers=req_headers)
                resp = conn.getresponse()
                resp.read()
                resp_headers = {k.lower(): v for k, v in resp.getheaders()}
                status = int(resp.status)
                if resp_headers.get("connection", "").lower() != "close":
                    with self._lock:
                        old = self._conns.get(key)
                        self._conns[key] = conn
                    if old is not None and old is not conn:
                        old.close()
                else:
                    conn.close()
                return status, resp_headers
            except (http.client.HTTPException, OSError):
                conn.close()
                if attempt == 1:
                    raise
        raise OSError("push request failed")

    def close_all(self) -> None:
        with self._lock:
            conns = list(self._conns.values())
            self._conns.clear()
        for conn in conns:
            conn.close()


class WebPushSender:
    """Async RFC 8291 Web Push sender with connection reuse, proxy support and 429 ``Retry-After`` backoff."""

    def __init__(
        self,
        vapid: VapidKeys,
        store: auth_store.AuthStore,
        timeout: float = 15.0,
        max_retries: int = MAX_RETRIES,
        base_backoff: float = BASE_BACKOFF,
    ):
        self.vapid = vapid
        self.store = store
        self.max_retries = max(0, int(max_retries))
        self.base_backoff = max(0.0, float(base_backoff))
        self._pool = _ConnectionPool(timeout=timeout)

    def close(self) -> None:
        """Close all pooled outbound HTTP/HTTPS connections."""
        self._pool.close_all()

    async def _post_once(self, endpoint: str, body: bytes, headers: dict[str, str]) -> tuple[int, dict[str, str]]:
        return await asyncio.to_thread(self._pool.post, endpoint, body, headers)

    async def send(
        self,
        subscription: dict,
        payload: dict | bytes,
        ttl: int = DEFAULT_TTL,
    ) -> PushDeliveryResult:
        """Encrypt and send a Web Push message to ``subscription``, honoring 429 ``Retry-After``."""
        sub_id = str(subscription.get("sub_id") or "")
        endpoint = str(subscription.get("endpoint") or "")
        p256dh = str(subscription.get("p256dh") or "")
        auth_secret = str(subscription.get("auth_secret") or "")
        raw_bytes = (
            payload
            if isinstance(payload, bytes)
            else json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        )
        try:
            encrypted = encrypt_aes128gcm(raw_bytes, p256dh, auth_secret)
            headers = self.vapid.auth_headers(endpoint, ttl=ttl)
        except WebPushError as exc:
            return PushDeliveryResult(ok=False, status=0, error=str(exc))

        headers.update({
            "Content-Encoding": "aes128gcm",
            "Content-Type": "application/octet-stream",
            "Content-Length": str(len(encrypted)),
        })

        attempts = 0
        for attempt in range(self.max_retries + 1):
            attempts = attempt + 1
            try:
                status, resp_headers = await self._post_once(endpoint, encrypted, headers)
            except (http.client.HTTPException, OSError) as exc:
                if attempt < self.max_retries:
                    await asyncio.sleep(self.base_backoff * (2**attempt))
                    continue
                if sub_id:
                    self.store.mark_push_failed(sub_id)
                return PushDeliveryResult(ok=False, status=0, attempts=attempts, error=f"{type(exc).__name__}: {exc}")

            if 200 <= status < 300:
                if sub_id:
                    self.store.mark_push_ok(sub_id)
                return PushDeliveryResult(ok=True, status=status, attempts=attempts)
            if status in (404, 410):
                if sub_id:
                    self.store.remove_push_subscription(sub_id)
                return PushDeliveryResult(ok=False, status=status, gone=True, attempts=attempts, error="subscription gone")
            if status == 429 and attempt < self.max_retries:
                retry_after = parse_retry_after(resp_headers.get("retry-after", ""))
                delay = retry_after if retry_after is not None else (self.base_backoff * (2**attempt))
                await asyncio.sleep(delay)
                continue
            if 500 <= status < 600 and attempt < self.max_retries:
                await asyncio.sleep(self.base_backoff * (2**attempt))
                continue

            if sub_id:
                self.store.mark_push_failed(sub_id)
            return PushDeliveryResult(ok=False, status=status, attempts=attempts, error=f"push service returned {status}")

        return PushDeliveryResult(ok=False, status=429, attempts=attempts, error="rate limited after retries")
