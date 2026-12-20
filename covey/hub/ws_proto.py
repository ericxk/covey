"""RFC 6455 WebSocket handshake and frame codec shared by ``covey-hub`` and browser live channels.

Supports both server-side unmasked frames (with client mask enforcement) and client-side masked frames
for upstream proxy connections. Standard library only.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import os

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
CONT = 0
TEXT = 1
BINARY = 2
CLOSE = 8
PING = 9
PONG = 10

MESSAGE_MAX = 8 * 1024 * 1024
CONTROL_PAYLOAD_MAX = 125
CLOSE_REASON_MAX = 123
MAX_FRAGMENTS = 1024
_FORBIDDEN_WIRE_CLOSE_CODES = frozenset({1005, 1006, 1015})


class ProtocolError(Exception):
    """Raised when an incoming WebSocket frame violates RFC 6455."""

    def __init__(self, message: str, close_code: int = 1002):
        super().__init__(message)
        self.close_code = int(close_code)


def validate_client_key(client_key: str) -> str:
    """Validate that ``client_key`` is a pure-ASCII base64 encoding of exactly 16 random bytes."""
    if not isinstance(client_key, str) or not client_key.isascii():
        raise ProtocolError("Sec-WebSocket-Key must be ASCII")
    clean = client_key.strip(" \t")
    if not clean:
        raise ProtocolError("missing Sec-WebSocket-Key")
    try:
        raw = base64.b64decode(clean.encode("ascii"), validate=True)
    except ValueError:
        raise ProtocolError("invalid base64 in Sec-WebSocket-Key") from None
    if len(raw) != 16:
        raise ProtocolError("Sec-WebSocket-Key must decode to 16 bytes")
    return clean


def accept_key(client_key: str) -> str:
    """Compute the ``Sec-WebSocket-Accept`` header value for ``client_key``."""
    if not isinstance(client_key, str) or not client_key.isascii():
        raise ProtocolError("Sec-WebSocket-Key must be ASCII")
    digest = hashlib.sha1((client_key.strip() + GUID).encode("ascii")).digest()
    return base64.b64encode(digest).decode("ascii")


def make_client_key() -> str:
    """Generate a random 16-byte base64 ``Sec-WebSocket-Key`` for an outbound WS handshake."""
    return base64.b64encode(os.urandom(16)).decode("ascii")


def unmask(data: bytes, mask: bytes) -> bytes:
    """Apply RFC 6455 4-byte XOR masking/unmasking to ``data``."""
    if not data:
        return b""
    size = len(data)
    key = (mask * (size // 4 + 1))[:size]
    return (int.from_bytes(data, "big") ^ int.from_bytes(key, "big")).to_bytes(size, "big")


def encode(opcode: int, payload: bytes = b"", masked: bool = False, fin: bool = True) -> bytes:
    """Encode a single RFC 6455 frame (unmasked for servers, randomly masked for clients)."""
    first = (0x80 if fin else 0x00) | (opcode & 0x0F)
    size = len(payload)
    mask_bit = 0x80 if masked else 0x00
    if size < 126:
        head = bytes([first, mask_bit | size])
    elif size < 1 << 16:
        head = bytes([first, mask_bit | 126]) + size.to_bytes(2, "big")
    else:
        head = bytes([first, mask_bit | 127]) + size.to_bytes(8, "big")
    if not masked:
        return head + payload
    mask = os.urandom(4)
    return head + mask + unmask(payload, mask)


def _clip_utf8(text: str, max_bytes: int) -> bytes:
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return encoded
    clipped = encoded[: max_bytes - 3]
    while clipped and (clipped[-1] & 0xC0) == 0x80:
        clipped = clipped[:-1]
    if clipped and (clipped[-1] & 0x80):
        # Drop any incomplete leading multi-byte UTF-8 sequence before appending ellipsis.
        try:
            clipped.decode("utf-8")
        except UnicodeDecodeError:
            clipped = clipped[:-1]
    return clipped + b"..."


def encode_close(code: int | None = 1000, reason: str = "", masked: bool = False) -> bytes:
    """Encode a CLOSE control frame; maps forbidden wire codes (1005/1006/1015) to 1000 and allows empty close."""
    if code is None:
        return encode(CLOSE, b"", masked=masked)
    safe_code = 1000 if int(code) in _FORBIDDEN_WIRE_CLOSE_CODES else int(code)
    body = safe_code.to_bytes(2, "big") + (_clip_utf8(reason, CLOSE_REASON_MAX) if reason else b"")
    return encode(CLOSE, body, masked=masked)


def validate_close_payload(payload: bytes) -> tuple[int | None, str]:
    """Validate an incoming RFC 6455 CLOSE payload; raises ``ProtocolError`` on 1-byte, bad code or bad UTF-8."""
    if not payload:
        return None, ""
    if len(payload) == 1:
        raise ProtocolError("1-byte CLOSE payload is invalid", close_code=1002)
    code = int.from_bytes(payload[:2], "big")
    valid_code = (1000 <= code <= 1003) or (1007 <= code <= 1011) or (3000 <= code <= 4999)
    if not valid_code:
        raise ProtocolError(f"invalid CLOSE status code {code}", close_code=1002)
    try:
        reason = payload[2:].decode("utf-8")
    except UnicodeDecodeError:
        raise ProtocolError("invalid UTF-8 in CLOSE reason", close_code=1007) from None
    return code, reason


def decode_close(payload: bytes) -> tuple[int, str]:
    """Decode a CLOSE control frame payload into ``(status_code, reason)`` (1005 if empty)."""
    if len(payload) < 2:
        return 1005, ""
    code = int.from_bytes(payload[:2], "big")
    reason = payload[2:].decode("utf-8", errors="replace")
    return code, reason


async def read_frame(
    reader: asyncio.StreamReader,
    require_masked: bool = True,
    max_size: int = MESSAGE_MAX,
) -> tuple[bool, int, bytes]:
    """Read one RFC 6455 frame as ``(fin, opcode, payload)`` from ``reader``."""
    first, second = await reader.readexactly(2)
    if first & 0x70:
        raise ProtocolError("reserved bits set")
    is_masked = bool(second & 0x80)
    if require_masked and not is_masked:
        raise ProtocolError("client frame must be masked")
    if not require_masked and is_masked:
        raise ProtocolError("server frame must not be masked")
    size = second & 0x7F
    if size == 126:
        size = int.from_bytes(await reader.readexactly(2), "big")
        if size < 126:
            raise ProtocolError("non-minimal 16-bit frame length")
    elif size == 127:
        size = int.from_bytes(await reader.readexactly(8), "big")
        if size & (1 << 63):
            raise ProtocolError("64-bit frame length MSB must be 0")
        if size < 65536:
            raise ProtocolError("non-minimal 64-bit frame length")
    fin = bool(first & 0x80)
    opcode = first & 0x0F
    if opcode not in (CONT, TEXT, BINARY, CLOSE, PING, PONG):
        raise ProtocolError(f"unsupported opcode {opcode}")
    if opcode >= CLOSE and (size > CONTROL_PAYLOAD_MAX or not fin):
        raise ProtocolError("invalid control frame (too big or fragmented)")
    if size > max_size:
        raise ProtocolError(f"frame payload {size} is too big (exceeds limit {max_size})")
    if is_masked:
        mask = await reader.readexactly(4)
        body = unmask(await reader.readexactly(size), mask) if size else b""
    else:
        body = await reader.readexactly(size) if size else b""
    return fin, opcode, body


async def read_message(
    reader: asyncio.StreamReader,
    on_ping=None,
    quiet: float | None = None,
    require_masked: bool = True,
    max_size: int = MESSAGE_MAX,
    max_fragments: int = MAX_FRAGMENTS,
    on_pong=None,
) -> tuple[int, bytes]:
    """Read one complete WebSocket message (TEXT, BINARY or CLOSE), reassembling fragments and handling PING/PONG."""
    kind: int | None = None
    parts: list[bytes] = []
    total = 0
    fragments = 0
    while True:
        coro = read_frame(reader, require_masked=require_masked, max_size=max_size)
        fin, opcode, payload = await (asyncio.wait_for(coro, quiet) if quiet is not None else coro)
        if opcode == PING:
            if on_ping is not None:
                await on_ping(payload)
            continue
        if opcode == PONG:
            if on_pong is not None:
                await on_pong(payload)
            continue
        if opcode == CLOSE:
            validate_close_payload(payload)
            return CLOSE, payload
        if opcode in (TEXT, BINARY):
            if kind is not None:
                raise ProtocolError("nested data frame inside fragmented message")
            kind = opcode
            fragments = 1
        elif opcode == CONT:
            if kind is None:
                raise ProtocolError("unexpected continuation frame")
            fragments += 1
            if fragments > max_fragments:
                raise ProtocolError(f"message fragment count exceeds limit {max_fragments}")
        else:
            raise ProtocolError(f"unsupported opcode {opcode}")
        total += len(payload)
        if total > max_size:
            raise ProtocolError(f"reassembled message {total} is too big (exceeds limit {max_size})")
        parts.append(payload)
        if fin:
            full = b"".join(parts)
            if kind == TEXT:
                try:
                    full.decode("utf-8")
                except UnicodeDecodeError:
                    raise ProtocolError("invalid UTF-8 in TEXT frame", close_code=1007) from None
            return kind, full


async def write_frame(writer: asyncio.StreamWriter, data: bytes, timeout: float = 30.0) -> None:
    """Write an encoded frame to ``writer`` and drain with a write deadline."""
    writer.write(data)
    await asyncio.wait_for(writer.drain(), timeout)
