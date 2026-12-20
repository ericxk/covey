"""The state service's protocol on its socket (docs/state-service.md): one frame is a 4-byte big-endian length and that
many bytes of a UTF-8 JSON object, at most MAX_FRAME (a frame announced larger is refused unread: the connection ends).

A request is ``{"id", "op", "args"}``; its answer ``{"id", "ok", "result" | "error": {"code", "message", ...}, "epoch",
"generation", "mode"}`` (``error`` may carry an optional structured ``"detail"`` object), the answers of one connection
in the order of its requests. A client branches on the error's
``code`` (CODES), never on its message. A list answered in one frame is cut by ``page``: at most a number of rows and
PAGE_BYTES of them, half a frame, so that no answer comes near the frame's limit whatever the rows hold. Standard library
only: a client of any release and the service use it."""
from __future__ import annotations

import json
import socket
import struct

HEADER = struct.Struct(">I")
MAX_FRAME = 8 * 1024 * 1024
PAGE_BYTES = 4 * 1024 * 1024
PAGE_ROWS = 500
WATCH_WAIT_DEFAULT_MS = 25000
WATCH_WAIT_MAX_MS = 30000
CODES = frozenset({
    "bad_request",
    "unknown_op",
    "proto_unsupported",
    "not_found",
    "conflict",
    "mode_changed",
    "cursor_expired",
    "generation_changed",
    "too_large",
    "busy",
    "corrupt",
    "internal",
})


class TooLarge(ValueError):
    """A frame over MAX_FRAME: one about to be sent, or one the other side announced."""


def encode(message: dict) -> bytes:
    body = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(body) > MAX_FRAME:
        raise TooLarge(f"a frame of {len(body)} bytes is over {MAX_FRAME}")
    return HEADER.pack(len(body)) + body


def send(sock: socket.socket, message: dict) -> None:
    sock.sendall(encode(message))


def exactly(sock: socket.socket, size: int) -> bytes | None:
    """``size`` bytes from ``sock``; None when it ends before the first, ConnectionError when it ends within them."""
    chunks, have = [], 0
    while have < size:
        chunk = sock.recv(min(size - have, 1024 * 1024))
        if not chunk:
            if have:
                raise ConnectionError(f"the connection ended {have} bytes into {size}")
            return None
        chunks.append(chunk)
        have += len(chunk)
    return b"".join(chunks)


def receive(sock: socket.socket) -> dict | None:
    """The next frame's object; None when the connection ended between frames. TooLarge for a frame announced over
    MAX_FRAME, ValueError for one that is not a JSON object, OSError as the socket raises (a timeout too)."""
    header = exactly(sock, HEADER.size)
    if header is None:
        return None
    (size,) = HEADER.unpack(header)
    if size > MAX_FRAME:
        raise TooLarge(f"a frame of {size} bytes is over {MAX_FRAME}")
    body = exactly(sock, size) if size else b""
    if body is None:
        raise ConnectionError("the connection ended after a frame's length")
    message = json.loads(body.decode("utf-8"))
    if not isinstance(message, dict):
        raise ValueError("a frame is not a JSON object")
    return message


def page(rows: list, limit: int = PAGE_ROWS) -> tuple[list, bool]:
    """The first rows of ``rows`` one answer carries: at most ``limit`` of them and at most PAGE_BYTES as JSON (the first
    row always, however large: alone it fits a frame or the answer is ``too_large``), and whether any were left out."""
    taken, size = [], 0
    for row in rows[:limit]:
        size += len(json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) + 1
        if taken and size > PAGE_BYTES:
            break
        taken.append(row)
    return taken, len(taken) < len(rows)
