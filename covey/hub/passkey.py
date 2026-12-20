"""WebAuthn Passkey registration and authentication with pure-stdlib CBOR and lazy ``cryptography``.

Supports ``ES256`` (-7, P-256 with 32-byte zero-padded coordinates) and ``RS256`` (-257), sets
``attestation="none"`` and ``userVerification="required"``, and enforces W3C WebAuthn L2/L3 §7.2
step 21 ``signCount`` rules (allowing ``0 == 0`` for synced passkeys). Standard library at import time.
"""
from __future__ import annotations

import base64
import dataclasses
import hashlib
import hmac
import json
import re
import secrets
import struct
import threading
import time
from collections.abc import Collection

ALG_ES256 = -7
ALG_RS256 = -257
SUPPORTED_ALGS = (ALG_ES256, ALG_RS256)
CHALLENGE_TTL = 300.0
MAX_PENDING_CHALLENGES = 256
CBOR_MAX_BYTES = 64 * 1024
CBOR_MAX_ITEMS = 4096
CREDENTIAL_ID_MAX_BYTES = 1023
RSA_MIN_BITS = 2048
RSA_MAX_BITS = 4096
RSA_MIN_EXPONENT = 65537
FLAG_UP = 0x01
FLAG_UV = 0x04
FLAG_AT = 0x40
FLAG_ED = 0x80
_B64URL_RE = re.compile(r"^[A-Za-z0-9_-]*={0,2}$")


class PasskeyError(Exception):
    """Structured WebAuthn validation or dependency failure."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def b64url_encode(data: bytes) -> str:
    """Encode ``data`` as unpadded base64url ASCII."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64url_decode(text: str) -> bytes:
    """Decode padded or unpadded base64url ASCII into bytes."""
    cleaned = str(text or "").strip()
    if not cleaned.isascii() or not _B64URL_RE.fullmatch(cleaned):
        raise PasskeyError("bad_request", "invalid base64url payload")
    raw = cleaned.encode("ascii")
    pad = (-len(raw)) % 4
    try:
        return base64.urlsafe_b64decode(raw + (b"=" * pad))
    except ValueError:
        raise PasskeyError("bad_request", "invalid base64url payload") from None


def cryptography_status() -> dict[str, object]:
    """Probe real runtime availability of ``cryptography`` without bare top-level imports."""
    try:
        import cryptography
        from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa

        _ = (ec, ed25519, rsa)
        return {"available": True, "version": str(getattr(cryptography, "__version__", "")), "error": ""}
    except ImportError as exc:
        return {"available": False, "version": "", "error": str(exc)}


# Pure-stdlib CBOR decoder (RFC 8949: definite + indefinite lengths) --------------------------


def _cbor_uint(buf: bytes, pos: int, info: int) -> tuple[int, int]:
    if info < 24:
        return info, pos
    widths = {24: 1, 25: 2, 26: 4, 27: 8}
    width = widths.get(info)
    if width is None or pos + width > len(buf):
        raise ValueError("invalid CBOR integer length")
    return int.from_bytes(buf[pos : pos + width], "big"), pos + width


def _cbor_item(buf: bytes, pos: int, depth: int = 0) -> tuple[object, int]:
    if depth > 32 or pos >= len(buf):
        raise ValueError("truncated or overly nested CBOR")
    initial = buf[pos]
    pos += 1
    major = initial >> 5
    info = initial & 0x1F

    if major == 0:
        return _cbor_uint(buf, pos, info)
    if major == 1:
        val, pos = _cbor_uint(buf, pos, info)
        return -1 - val, pos
    if major in (2, 3):
        if info == 31:
            chunks: list[bytes] = []
            while True:
                if pos >= len(buf):
                    raise ValueError("unterminated indefinite CBOR string")
                if buf[pos] == 0xFF:
                    pos += 1
                    break
                chunk_initial = buf[pos]
                chunk_major = chunk_initial >> 5
                chunk_info = chunk_initial & 0x1F
                if chunk_major != major or chunk_info == 31:
                    raise ValueError("nested or mismatched indefinite CBOR string chunk")
                pos += 1
                chunk_len, pos = _cbor_uint(buf, pos, chunk_info)
                if pos + chunk_len > len(buf):
                    raise ValueError("truncated indefinite CBOR string chunk")
                raw_chunk = buf[pos : pos + chunk_len]
                pos += chunk_len
                if major == 3:
                    try:
                        raw_chunk.decode("utf-8")
                    except UnicodeDecodeError:
                        raise ValueError("invalid UTF-8 in CBOR text chunk") from None
                chunks.append(raw_chunk)
            joined = b"".join(chunks)
            if major == 2:
                return joined, pos
            try:
                return joined.decode("utf-8"), pos
            except UnicodeDecodeError:
                raise ValueError("invalid UTF-8 in CBOR text string") from None
        length, pos = _cbor_uint(buf, pos, info)
        if pos + length > len(buf):
            raise ValueError("truncated CBOR byte/text string")
        raw = buf[pos : pos + length]
        pos += length
        if major == 2:
            return raw, pos
        try:
            return raw.decode("utf-8"), pos
        except UnicodeDecodeError:
            raise ValueError("invalid UTF-8 in CBOR text string") from None
    if major == 4:
        items: list[object] = []
        if info == 31:
            while True:
                if pos >= len(buf):
                    raise ValueError("unterminated indefinite CBOR array")
                if buf[pos] == 0xFF:
                    pos += 1
                    break
                if len(items) >= CBOR_MAX_ITEMS:
                    raise ValueError("CBOR array exceeds item limit")
                elem, pos = _cbor_item(buf, pos, depth + 1)
                items.append(elem)
            return items, pos
        count, pos = _cbor_uint(buf, pos, info)
        if count > CBOR_MAX_ITEMS:
            raise ValueError("CBOR array exceeds item limit")
        for _ in range(count):
            elem, pos = _cbor_item(buf, pos, depth + 1)
            items.append(elem)
        return items, pos
    if major == 5:
        mapping: dict[object, object] = {}
        if info == 31:
            while True:
                if pos >= len(buf):
                    raise ValueError("unterminated indefinite CBOR map")
                if buf[pos] == 0xFF:
                    pos += 1
                    break
                if len(mapping) >= CBOR_MAX_ITEMS:
                    raise ValueError("CBOR map exceeds item limit")
                key, pos = _cbor_item(buf, pos, depth + 1)
                if type(key) not in (int, str, bytes):
                    raise ValueError("CBOR map key must be int, str or bytes")
                if key in mapping:
                    raise ValueError(f"duplicate CBOR map key {key!r}")
                val, pos = _cbor_item(buf, pos, depth + 1)
                mapping[key] = val
            return mapping, pos
        count, pos = _cbor_uint(buf, pos, info)
        if count > CBOR_MAX_ITEMS:
            raise ValueError("CBOR map exceeds item limit")
        for _ in range(count):
            key, pos = _cbor_item(buf, pos, depth + 1)
            if type(key) not in (int, str, bytes):
                raise ValueError("CBOR map key must be int, str or bytes")
            if key in mapping:
                raise ValueError(f"duplicate CBOR map key {key!r}")
            val, pos = _cbor_item(buf, pos, depth + 1)
            mapping[key] = val
        return mapping, pos
    if major == 6:
        _, pos = _cbor_uint(buf, pos, info)
        return _cbor_item(buf, pos, depth + 1)
    if major == 7:
        if info == 20:
            return False, pos
        if info == 21:
            return True, pos
        if info in (22, 23):
            return None, pos
        if info == 25 and pos + 2 <= len(buf):
            return struct.unpack("!e", buf[pos : pos + 2])[0], pos + 2
        if info == 26 and pos + 4 <= len(buf):
            return struct.unpack("!f", buf[pos : pos + 4])[0], pos + 4
        if info == 27 and pos + 8 <= len(buf):
            return struct.unpack("!d", buf[pos : pos + 8])[0], pos + 8
        raise ValueError(f"unsupported CBOR simple value {info}")
    raise ValueError(f"unsupported CBOR major type {major}")


def cbor_decode(data: bytes) -> object:
    """Decode one complete CBOR value from ``data``, rejecting oversize inputs and trailing bytes."""
    if len(data) > CBOR_MAX_BYTES:
        raise ValueError(f"CBOR payload exceeds {CBOR_MAX_BYTES} bytes")
    value, end = _cbor_item(data, 0)
    if end != len(data):
        raise ValueError(f"trailing CBOR bytes at offset {end}")
    return value


def cbor_decode_prefix(data: bytes) -> tuple[object, int]:
    """Decode one CBOR value at the start of ``data`` and return ``(value, bytes_consumed)``."""
    if len(data) > CBOR_MAX_BYTES:
        raise ValueError(f"CBOR payload exceeds {CBOR_MAX_BYTES} bytes")
    return _cbor_item(data, 0)


# COSE & WebAuthn parsing ---------------------------------------------------------------------


def _pad_32(coord: bytes) -> bytes:
    if len(coord) > 32:
        raise PasskeyError("bad_request", "P-256 coordinate exceeds 32 bytes")
    return coord.rjust(32, b"\x00")


def load_cose_public_key(cose_bytes: bytes) -> tuple[int, object]:
    """Parse a COSE CBOR public key (ES256 or RS256) into ``(alg, cryptography_public_key)``."""
    try:
        cose = cbor_decode(cose_bytes)
    except ValueError as exc:
        raise PasskeyError("bad_request", f"invalid COSE public key CBOR: {exc}") from None
    if not isinstance(cose, dict):
        raise PasskeyError("bad_request", "COSE key must be a CBOR map")

    try:
        from cryptography.hazmat.primitives.asymmetric import ec, rsa
    except ImportError:
        raise PasskeyError("hub_unavailable", "cryptography package is required for Passkey verification") from None

    kty = cose.get(1)
    alg = cose.get(3)
    if type(alg) is int and type(kty) is int and alg == ALG_ES256 and kty == 2:
        crv = cose.get(-1)
        if type(crv) is not int or crv != 1:
            raise PasskeyError("bad_request", "ES256 COSE key must use P-256 curve (crv=1)")
        raw_x = cose.get(-2)
        raw_y = cose.get(-3)
        if not isinstance(raw_x, bytes) or not isinstance(raw_y, bytes):
            raise PasskeyError("bad_request", "ES256 COSE key missing x/y coordinates")
        x = int.from_bytes(_pad_32(raw_x), "big")
        y = int.from_bytes(_pad_32(raw_y), "big")
        try:
            pub = ec.EllipticCurvePublicNumbers(x, y, ec.SECP256R1()).public_key()
        except ValueError as exc:
            raise PasskeyError("bad_request", f"invalid P-256 public key: {exc}") from None
        return ALG_ES256, pub

    if type(alg) is int and type(kty) is int and alg == ALG_RS256 and kty == 3:
        raw_n = cose.get(-1)
        raw_e = cose.get(-2)
        if not isinstance(raw_n, bytes) or not isinstance(raw_e, bytes) or not raw_n or not raw_e:
            raise PasskeyError("bad_request", "RS256 COSE key missing n/e parameters")
        n = int.from_bytes(raw_n, "big")
        e = int.from_bytes(raw_e, "big")
        if e < RSA_MIN_EXPONENT or (e % 2) == 0:
            raise PasskeyError("bad_request", f"RS256 public exponent must be odd and >= {RSA_MIN_EXPONENT}")
        try:
            pub = rsa.RSAPublicNumbers(e, n).public_key()
        except ValueError as exc:
            raise PasskeyError("bad_request", f"invalid RSA public key: {exc}") from None
        if pub.key_size < RSA_MIN_BITS or pub.key_size > RSA_MAX_BITS:
            raise PasskeyError("bad_request", f"RS256 key size {pub.key_size} outside {RSA_MIN_BITS}..{RSA_MAX_BITS} bits")
        return ALG_RS256, pub

    raise PasskeyError("bad_request", f"unsupported COSE key algorithm {alg!r} / kty {kty!r}")


@dataclasses.dataclass(frozen=True)
class ParsedAuthData:
    """Decoded WebAuthn authenticator data header plus optional attested credential fields."""

    rp_id_hash: bytes
    flags: int
    sign_count: int
    credential_id: bytes = b""
    cose_public_key: bytes = b""


def parse_auth_data(raw: bytes, expect_attested: bool = False) -> ParsedAuthData:
    """Parse binary WebAuthn ``authenticatorData`` (and optional attested credential data)."""
    if len(raw) < 37:
        raise PasskeyError("bad_request", "authenticatorData shorter than 37 bytes")
    rp_id_hash, flags, sign_count = struct.unpack_from(">32sBI", raw, 0)
    if not expect_attested:
        trailing = raw[37:]
        if trailing:
            if not (flags & FLAG_ED):
                raise PasskeyError("bad_request", "unexpected trailing bytes in authData without ED flag")
            try:
                ext_obj = cbor_decode(trailing)
            except ValueError as exc:
                raise PasskeyError("bad_request", f"invalid authData extension CBOR: {exc}") from None
            if not isinstance(ext_obj, dict):
                raise PasskeyError("bad_request", "authData extensions must be a CBOR map")
        return ParsedAuthData(rp_id_hash=rp_id_hash, flags=flags, sign_count=sign_count)
    if not (flags & FLAG_AT):
        raise PasskeyError("bad_request", "attested credential data flag not set")
    if len(raw) < 55:
        raise PasskeyError("bad_request", "attested credential data truncated")
    # Skip 16-byte AAGUID at raw[37:53].
    (cred_len,) = struct.unpack(">H", raw[53:55])
    if cred_len < 1 or cred_len > CREDENTIAL_ID_MAX_BYTES:
        raise PasskeyError("bad_request", f"credential ID length {cred_len} outside 1..{CREDENTIAL_ID_MAX_BYTES}")
    if len(raw) < 55 + cred_len:
        raise PasskeyError("bad_request", "credential ID truncated")
    credential_id = raw[55 : 55 + cred_len]
    cose_slice = raw[55 + cred_len :]
    try:
        _, consumed = cbor_decode_prefix(cose_slice)
    except ValueError as exc:
        raise PasskeyError("bad_request", f"invalid COSE key in authData: {exc}") from None
    trailing = cose_slice[consumed:]
    if trailing:
        if not (flags & FLAG_ED):
            raise PasskeyError("bad_request", "unexpected trailing bytes in attested authData without ED flag")
        try:
            ext_obj = cbor_decode(trailing)
        except ValueError as exc:
            raise PasskeyError("bad_request", f"invalid attested authData extension CBOR: {exc}") from None
        if not isinstance(ext_obj, dict):
            raise PasskeyError("bad_request", "attested authData extensions must be a CBOR map")
    return ParsedAuthData(
        rp_id_hash=rp_id_hash,
        flags=flags,
        sign_count=sign_count,
        credential_id=credential_id,
        cose_public_key=cose_slice[:consumed],
    )


def verify_sign_count(stored_count: int, new_count: int) -> None:
    """Enforce W3C WebAuthn L2/L3 §7.2 step 21: allow ``0 == 0``; reject non-advancing non-zero counts."""
    if stored_count > 0 or new_count > 0:
        if new_count <= stored_count:
            raise PasskeyError("forbidden", f"passkey signCount rollback ({new_count} <= {stored_count})")


def _verify_client_data(
    client_data_bytes: bytes,
    expected_type: str,
    expected_challenge: str,
    allowed_origins: Collection[str],
) -> None:
    try:
        payload = json.loads(client_data_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise PasskeyError("bad_request", "invalid clientDataJSON") from None
    if not isinstance(payload, dict):
        raise PasskeyError("bad_request", "clientDataJSON must be an object")
    if payload.get("type") != expected_type:
        raise PasskeyError("bad_request", f"unexpected clientDataJSON type {payload.get('type')!r}")
    if payload.get("crossOrigin") is True:
        raise PasskeyError("origin_invalid", "crossOrigin WebAuthn assertions are not allowed")
    got_challenge = str(payload.get("challenge") or "")
    if not got_challenge or not hmac.compare_digest(got_challenge, expected_challenge):
        raise PasskeyError("forbidden", "WebAuthn challenge mismatch")
    origin = str(payload.get("origin") or "").strip().lower()
    normalized_allowed = {item.strip().lower() for item in allowed_origins if item}
    if not origin or origin not in normalized_allowed:
        raise PasskeyError("origin_invalid", f"WebAuthn origin not allowed: {origin}")


@dataclasses.dataclass(frozen=True)
class _PendingChallenge:
    kind: str
    rp_id: str
    expires_at: float


class PasskeyManager:
    """Stateful WebAuthn challenge manager and registration/authentication verifier."""

    def __init__(
        self,
        rp_name: str = "Covey Hub",
        challenge_ttl: float = CHALLENGE_TTL,
        max_challenges: int = MAX_PENDING_CHALLENGES,
    ):
        self.rp_name = rp_name
        self.challenge_ttl = float(challenge_ttl)
        self.max_challenges = max(1, int(max_challenges))
        self._lock = threading.Lock()
        self._challenges: dict[str, _PendingChallenge] = {}

    def _prune(self, now: float) -> None:
        expired = [tok for tok, entry in self._challenges.items() if entry.expires_at <= now]
        for tok in expired:
            self._challenges.pop(tok, None)

    def _issue_challenge(self, kind: str, rp_id: str, now: float) -> str:
        token = b64url_encode(secrets.token_bytes(32))
        with self._lock:
            self._prune(now)
            if len(self._challenges) >= self.max_challenges:
                raise PasskeyError("rate_limited", "too many pending WebAuthn challenges")
            self._challenges[token] = _PendingChallenge(kind=kind, rp_id=rp_id, expires_at=now + self.challenge_ttl)
        return token

    def _consume_challenge(self, token: str, kind: str, now: float) -> _PendingChallenge:
        with self._lock:
            self._prune(now)
            entry = self._challenges.pop(str(token or ""), None)
        if entry is None or entry.kind != kind or entry.expires_at <= now:
            raise PasskeyError("forbidden", "WebAuthn challenge unknown or expired")
        return entry

    def begin_registration(
        self,
        rp_id: str,
        user_name: str = "owner",
        exclude_credential_ids: Collection[str] = (),
        now: float | None = None,
    ) -> dict:
        """Build ``PublicKeyCredentialCreationOptions`` with ``attestation="none"`` and ES256/RS256."""
        ts = time.time() if now is None else float(now)
        challenge = self._issue_challenge("register", rp_id, ts)
        return {
            "challenge": challenge,
            "rp": {"id": rp_id, "name": self.rp_name},
            "user": {
                "id": b64url_encode(hashlib.sha256(f"covey:{rp_id}:{user_name}".encode("utf-8")).digest()[:16]),
                "name": user_name,
                "displayName": user_name,
            },
            "pubKeyCredParams": [
                {"type": "public-key", "alg": ALG_ES256},
                {"type": "public-key", "alg": ALG_RS256},
            ],
            "timeout": int(self.challenge_ttl * 1000),
            "attestation": "none",
            "authenticatorSelection": {
                "residentKey": "preferred",
                "userVerification": "required",
            },
            "excludeCredentials": [{"type": "public-key", "id": cid} for cid in exclude_credential_ids],
        }

    def finish_registration(
        self,
        challenge: str,
        client_data_b64: str,
        attestation_object_b64: str,
        allowed_origins: Collection[str],
        transports: Collection[str] = (),
        require_uv: bool = True,
        now: float | None = None,
    ) -> dict:
        """Verify registration attestation and return normalized credential fields ready for ``AuthStore``."""
        ts = time.time() if now is None else float(now)
        pending = self._consume_challenge(challenge, "register", ts)
        client_data_bytes = b64url_decode(client_data_b64)
        _verify_client_data(client_data_bytes, "webauthn.create", challenge, allowed_origins)

        att_raw = b64url_decode(attestation_object_b64)
        try:
            att = cbor_decode(att_raw)
        except ValueError as exc:
            raise PasskeyError("bad_request", f"invalid attestationObject CBOR: {exc}") from None
        if not isinstance(att, dict) or not isinstance(att.get("authData"), bytes):
            raise PasskeyError("bad_request", "attestationObject missing authData")

        auth_data = parse_auth_data(att["authData"], expect_attested=True)
        expected_rp_hash = hashlib.sha256(pending.rp_id.encode("utf-8")).digest()
        if not hmac.compare_digest(auth_data.rp_id_hash, expected_rp_hash):
            raise PasskeyError("forbidden", "rpIdHash mismatch")
        if not (auth_data.flags & FLAG_UP):
            raise PasskeyError("forbidden", "user presence flag not set")
        if require_uv and not (auth_data.flags & FLAG_UV):
            raise PasskeyError("forbidden", "user verification flag not set")

        alg, _ = load_cose_public_key(auth_data.cose_public_key)
        return {
            "credential_id": b64url_encode(auth_data.credential_id),
            "public_key_cose_b64": base64.b64encode(auth_data.cose_public_key).decode("ascii"),
            "sign_count": auth_data.sign_count,
            "alg": alg,
            "transports": [str(item) for item in transports],
        }

    def begin_authentication(
        self,
        rp_id: str,
        allow_credential_ids: Collection[str] = (),
        now: float | None = None,
    ) -> dict:
        """Build ``PublicKeyCredentialRequestOptions`` requiring user verification."""
        ts = time.time() if now is None else float(now)
        challenge = self._issue_challenge("authenticate", rp_id, ts)
        return {
            "challenge": challenge,
            "rpId": rp_id,
            "timeout": int(self.challenge_ttl * 1000),
            "userVerification": "required",
            "allowCredentials": [{"type": "public-key", "id": cid} for cid in allow_credential_ids],
        }

    def finish_authentication(
        self,
        challenge: str,
        credential_record: dict,
        client_data_b64: str,
        authenticator_data_b64: str,
        signature_b64: str,
        allowed_origins: Collection[str],
        require_uv: bool = True,
        now: float | None = None,
    ) -> int:
        """Verify WebAuthn assertion signature and ``signCount``; return updated ``sign_count``."""
        ts = time.time() if now is None else float(now)
        pending = self._consume_challenge(challenge, "authenticate", ts)
        client_data_bytes = b64url_decode(client_data_b64)
        _verify_client_data(client_data_bytes, "webauthn.get", challenge, allowed_origins)

        auth_data_raw = b64url_decode(authenticator_data_b64)
        auth_data = parse_auth_data(auth_data_raw, expect_attested=False)
        expected_rp_hash = hashlib.sha256(pending.rp_id.encode("utf-8")).digest()
        if not hmac.compare_digest(auth_data.rp_id_hash, expected_rp_hash):
            raise PasskeyError("forbidden", "rpIdHash mismatch")
        if not (auth_data.flags & FLAG_UP):
            raise PasskeyError("forbidden", "user presence flag not set")
        if require_uv and not (auth_data.flags & FLAG_UV):
            raise PasskeyError("forbidden", "user verification flag not set")

        cose_bytes = base64.b64decode(str(credential_record.get("public_key_cose_b64") or ""))
        alg, pub_key = load_cose_public_key(cose_bytes)
        signature = b64url_decode(signature_b64)
        signed_payload = auth_data_raw + hashlib.sha256(client_data_bytes).digest()

        try:
            from cryptography.exceptions import InvalidSignature
            from cryptography.hazmat.primitives import hashes
            from cryptography.hazmat.primitives.asymmetric import ec, padding
        except ImportError:
            raise PasskeyError("hub_unavailable", "cryptography package is required for Passkey verification") from None

        try:
            if alg == ALG_ES256:
                pub_key.verify(signature, signed_payload, ec.ECDSA(hashes.SHA256()))
            elif alg == ALG_RS256:
                pub_key.verify(signature, signed_payload, padding.PKCS1v15(), hashes.SHA256())
            else:
                raise PasskeyError("bad_request", f"unsupported passkey algorithm {alg}")
        except InvalidSignature:
            raise PasskeyError("forbidden", "invalid passkey assertion signature") from None

        stored_count = int(credential_record.get("sign_count") or 0)
        verify_sign_count(stored_count, auth_data.sign_count)
        return auth_data.sign_count
