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
import ipaddress
import json
import logging
import re
import secrets
import socket
import ssl
import struct
import threading
import time
import urllib.request
from datetime import timezone
from pathlib import Path
from urllib.parse import urlsplit

from covey.hub import auth_store, config as hub_config

_LOG = logging.getLogger(__name__)

DEFAULT_VAPID_SUBJECT = "https://github.com/ericxk/covey"
DEFAULT_TTL = 43200
MAX_RETRIES = 3
BASE_BACKOFF = 1.0
MAX_RETRY_AFTER = 120.0
RECORD_SIZE = 4096
MAX_PLAINTEXT_BYTES = 3993
MAX_RESPONSE_BYTES = 65536
MAX_POOL_CONNS = 32
POOL_IDLE_TTL = 60.0
_B64URL_RE = re.compile(r"^[A-Za-z0-9_-]*={0,2}\Z")
_BLOCKED_V4_NETS = (
    ipaddress.IPv4Network(((100 << 24) | (64 << 16), 10)),  # CGNAT (RFC 6598)
)
_BLOCKED_V6_NETS = (
    ipaddress.ip_network("64:ff9b::/96"),    # NAT64 well-known prefix (RFC 6052)
    ipaddress.ip_network("64:ff9b:1::/48"),  # NAT64 local-use prefix (RFC 8215)
)


def _is_global_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Strictly require a globally routable IP, unwrapping IPv4-mapped/6to4/Teredo and blocking NAT64/CGNAT."""
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return _is_global_ip(ip.ipv4_mapped)
        if ip.sixtofour is not None and not _is_global_ip(ip.sixtofour):
            return False
        if ip.teredo is not None:
            server_ip, client_ip = ip.teredo
            if not _is_global_ip(server_ip) or not _is_global_ip(client_ip):
                return False
        if any(ip in net for net in _BLOCKED_V6_NETS):
            return False
    else:
        if any(ip in net for net in _BLOCKED_V4_NETS):
            return False
    return bool(
        ip.is_global
        and not ip.is_multicast
        and not ip.is_private
        and not ip.is_loopback
        and not ip.is_link_local
        and not ip.is_unspecified
        and not ip.is_reserved
    )


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    cleaned = str(text or "").strip()
    if not cleaned or not cleaned.isascii() or not _B64URL_RE.fullmatch(cleaned):
        raise WebPushError("invalid base64url key material")
    raw = cleaned.encode("ascii")
    try:
        return base64.urlsafe_b64decode(raw + b"=" * ((-len(raw)) % 4))
    except ValueError:
        raise WebPushError("invalid base64url key material") from None


class WebPushError(Exception):
    """Raised when VAPID, endpoint validation or RFC 8291 Web Push encryption cannot run."""


def validate_push_endpoint(endpoint: str) -> tuple[str, str, int, str]:
    """Validate that ``endpoint`` is a safe public HTTPS port-443 URL; return ``(host, aud, port, target)``."""
    raw = str(endpoint or "").strip()
    if not raw or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw):
        raise WebPushError("invalid push endpoint")
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError:
        raise WebPushError(f"invalid push endpoint: {endpoint}") from None
    if parts.scheme.lower() != "https" or not parts.hostname:
        raise WebPushError("push endpoint must use https:// with a valid host")
    if parts.username is not None or parts.password is not None or parts.fragment:
        raise WebPushError("push endpoint must not contain userinfo or fragment")
    resolved_port = 443 if port is None else int(port)
    if resolved_port != 443:
        raise WebPushError("push endpoint must use HTTPS port 443")

    host = parts.hostname.lower().rstrip(".")
    if not host or host in ("localhost", "localhost.localdomain") or host.endswith((".local", ".localhost", ".internal")):
        raise WebPushError(f"push endpoint host not allowed: {host}")
    try:
        literal_ip = ipaddress.ip_address(host)
    except ValueError:
        literal_ip = None
    if literal_ip is not None and not _is_global_ip(literal_ip):
        raise WebPushError(f"push endpoint IP is not globally routable: {host}")

    host_fmt = f"[{host}]" if ":" in host else host
    aud = f"https://{host_fmt}"
    target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    return host, aud, resolved_port, target


def resolve_global_ips(host: str, port: int = 443) -> list[str]:
    """Resolve ``host`` via DNS and require every returned IP address to be globally routable."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise WebPushError(f"DNS lookup failed for {host}: {exc}") from None
    ips: list[str] = []
    for _family, _socktype, _proto, _canon, sockaddr in infos:
        addr = str(sockaddr[0]).split("%", 1)[0]
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            raise WebPushError(f"invalid resolved IP for {host}: {addr}") from None
        if not _is_global_ip(ip):
            raise WebPushError(f"push endpoint {host} resolves to non-global IP {addr}")
        if addr not in ips:
            ips.append(addr)
    if not ips:
        raise WebPushError(f"push endpoint {host} resolved to no addresses")
    return ips


def validate_push_keys(p256dh_b64: str, auth_secret_b64: str) -> tuple[bytes, bytes]:
    """Validate Web Push subscriber ``p256dh`` (65-byte P-256 point) and ``auth`` (>=16 bytes)."""
    ua_pub_bytes = _b64url_decode(p256dh_b64)
    auth_secret = _b64url_decode(auth_secret_b64)
    if len(ua_pub_bytes) != 65 or ua_pub_bytes[0] != 0x04:
        raise WebPushError("subscriber p256dh must be a 65-byte uncompressed P-256 point")
    if len(auth_secret) < 16:
        raise WebPushError("subscriber auth_secret must be at least 16 bytes")
    try:
        from cryptography.hazmat.primitives.asymmetric import ec
    except ImportError:
        return ua_pub_bytes, auth_secret
    try:
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_pub_bytes)
    except ValueError as exc:
        raise WebPushError(f"invalid subscriber P-256 key: {exc}") from None
    return ua_pub_bytes, auth_secret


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

    def ensure_loaded(self, create: bool = True) -> bool:
        """Load (or optionally generate) ``vapid.pem`` (0600); returns ``False`` if unavailable or unreadable."""
        with self._lock:
            if self._private_key is not None:
                return True
            try:
                from cryptography.hazmat.primitives import serialization
                from cryptography.hazmat.primitives.asymmetric import ec
            except ImportError as exc:
                self._error = str(exc)
                return False

            try:
                if self.pem_path.is_file():
                    pem_bytes = self.pem_path.read_bytes()
                    private_key = serialization.load_pem_private_key(pem_bytes, password=None)
                elif not create:
                    return False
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
            except (OSError, ValueError) as exc:
                self._error = f"{type(exc).__name__}: {exc}"
                _LOG.warning("VAPID key load/create failed: %s", exc)
                return False
            self._private_key = private_key
            self._public_key_b64 = _b64url_encode(pub_bytes)
            self._error = ""
            return True

    def peek_public_key_b64(self) -> str:
        """Return already-loaded or existing on-disk VAPID public key without creating a new file."""
        if not self.ensure_loaded(create=False):
            return ""
        return self._public_key_b64

    @property
    def public_key_b64(self) -> str:
        """Base64url 65-byte uncompressed P-256 ``applicationServerKey``, or ``''`` if unavailable."""
        if not self.ensure_loaded(create=True):
            return ""
        return self._public_key_b64

    @property
    def error(self) -> str:
        return self._error

    def auth_headers(self, endpoint: str, ttl: int = DEFAULT_TTL, now: float | None = None) -> dict[str, str]:
        """Build RFC 8292 ``Authorization: vapid t=..., k=...`` headers for an HTTPS ``endpoint``."""
        _, aud, _, _ = validate_push_endpoint(endpoint)
        if not self.ensure_loaded(create=True):
            raise WebPushError(f"VAPID unavailable: {self._error or 'cryptography missing'}")
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec, utils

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
    """Encrypt ``plaintext`` (<= 3993 bytes) into an RFC 8291 single-record ``aes128gcm`` payload."""
    if len(plaintext) > MAX_PLAINTEXT_BYTES:
        raise WebPushError(f"Web Push plaintext {len(plaintext)} exceeds {MAX_PLAINTEXT_BYTES} bytes")
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    except ImportError as exc:
        raise WebPushError(f"cryptography required for Web Push encryption: {exc}") from None

    ua_pub_bytes, auth_secret = validate_push_keys(p256dh_b64, auth_secret_b64)
    try:
        ua_pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_pub_bytes)
    except ValueError as exc:
        raise WebPushError(f"invalid subscriber P-256 key: {exc}") from None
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
    """Parse an HTTP ``Retry-After`` header (ASCII integer seconds or HTTP-date) into delay seconds."""
    text = str(value or "").strip()
    if not text:
        return None
    if text.isascii() and text.isdigit():
        return min(float(int(text)), MAX_RETRY_AFTER)
    try:
        dt = email.utils.parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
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


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPS connection pinned to a pre-validated global IP while preserving Host, SNI and cert verification."""

    def __init__(self, pinned_ip: str, sni_host: str, port: int, timeout: float, context: ssl.SSLContext):
        super().__init__(sni_host, port, timeout=timeout, context=context)
        self._pinned_ip = pinned_ip
        self._sni_host = sni_host

    def connect(self) -> None:
        raw = socket.create_connection((self._pinned_ip, self.port), self.timeout, self.source_address)
        try:
            self.sock = self._context.wrap_socket(raw, server_hostname=self._sni_host)
        except BaseException:
            raw.close()
            raise


class _ProxiedPinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPS connection via HTTP CONNECT proxy pinned to a validated global IP while keeping original SNI."""

    def __init__(
        self,
        proxy_host: str,
        proxy_port: int,
        pinned_ip: str,
        sni_host: str,
        port: int,
        timeout: float,
        context: ssl.SSLContext,
    ):
        super().__init__(proxy_host, proxy_port, timeout=timeout, context=context)
        self._sni_host = sni_host
        self.set_tunnel(pinned_ip, port)

    def connect(self) -> None:
        http.client.HTTPConnection.connect(self)
        try:
            self.sock = self._context.wrap_socket(self.sock, server_hostname=self._sni_host)
        except BaseException:
            self.close()
            raise


class _ConnectionPool:
    """Bounded Keep-Alive HTTPS connection pool pinned to validated global IPs with idle expiry."""

    def __init__(self, timeout: float = 15.0, max_conns: int = MAX_POOL_CONNS, idle_ttl: float = POOL_IDLE_TTL):
        self.timeout = timeout
        self.max_conns = max(1, int(max_conns))
        self.idle_ttl = max(1.0, float(idle_ttl))
        self._lock = threading.Lock()
        self._conns: dict[tuple[str, int, str, str], tuple[http.client.HTTPSConnection, float]] = {}

    def _proxy_for(self, hostname: str) -> str:
        proxies = urllib.request.getproxies()
        if urllib.request.proxy_bypass(hostname):
            return ""
        if proxies.get("https"):
            return str(proxies["https"])
        return str(proxies.get("all") or "")

    def _open(self, host: str, port: int, pinned_ip: str, proxy_url: str) -> http.client.HTTPSConnection:
        ctx = ssl.create_default_context()
        if proxy_url:
            try:
                p = urlsplit(proxy_url)
                proxy_port = p.port or (443 if p.scheme == "https" else 80)
            except ValueError as exc:
                raise WebPushError(f"invalid proxy URL: {exc}") from None
            proxy_host = p.hostname or ""
            if not proxy_host:
                raise WebPushError("invalid proxy URL: missing host")
            return _ProxiedPinnedHTTPSConnection(
                proxy_host,
                proxy_port,
                pinned_ip,
                host,
                port,
                timeout=self.timeout,
                context=ctx,
            )
        return _PinnedHTTPSConnection(pinned_ip, host, port, timeout=self.timeout, context=ctx)

    def _evict_stale_locked(self, now: float) -> list[http.client.HTTPSConnection]:
        closed: list[http.client.HTTPSConnection] = []
        expired = [key for key, (_, ts) in self._conns.items() if (now - ts) > self.idle_ttl]
        for key in expired:
            conn, _ = self._conns.pop(key)
            closed.append(conn)
        while len(self._conns) >= self.max_conns:
            oldest_key = min(self._conns, key=lambda k: self._conns[k][1])
            conn, _ = self._conns.pop(oldest_key)
            closed.append(conn)
        return closed

    def post(self, endpoint: str, body: bytes, headers: dict[str, str]) -> tuple[int, dict[str, str]]:
        """Execute an HTTPS POST over a pinned global IP with bounded response reads."""
        host, _, port, target = validate_push_endpoint(endpoint)
        proxy_url = self._proxy_for(host)
        global_ips = resolve_global_ips(host, port)
        pinned_ip = global_ips[0]
        key = (host, port, pinned_ip, proxy_url)
        host_header = f"[{host}]" if ":" in host else host
        req_headers = {"Host": host_header, **headers, "Connection": "keep-alive"}

        for attempt in range(2):
            now = time.monotonic()
            conn: http.client.HTTPSConnection | None = None
            with self._lock:
                entry = self._conns.pop(key, None)
                if entry is not None and (now - entry[1]) <= self.idle_ttl:
                    conn = entry[0]
                elif entry is not None:
                    entry[0].close()
            if conn is None:
                conn = self._open(host, port, pinned_ip, proxy_url)
            try:
                conn.request("POST", target, body=body, headers=req_headers)
                resp = conn.getresponse()
                resp_body = resp.read(MAX_RESPONSE_BYTES + 1)
                oversized = len(resp_body) > MAX_RESPONSE_BYTES
                resp_headers = {k.lower(): v for k, v in resp.getheaders()}
                status = int(resp.status)
                if not oversized and resp_headers.get("connection", "").lower() != "close":
                    stale: list[http.client.HTTPSConnection] = []
                    with self._lock:
                        stale = self._evict_stale_locked(time.monotonic())
                        old = self._conns.pop(key, None)
                        self._conns[key] = (conn, time.monotonic())
                    for item in stale:
                        item.close()
                    if old is not None and old[0] is not conn:
                        old[0].close()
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
            conns = [entry[0] for entry in self._conns.values()]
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
            except WebPushError as exc:
                return PushDeliveryResult(ok=False, status=0, attempts=attempts, error=str(exc))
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
                    try:
                        self.store.remove_push_subscription(sub_id)
                    except OSError as exc:
                        _LOG.warning("failed to remove gone push subscription %s: %s", sub_id, exc)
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
