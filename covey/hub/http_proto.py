"""Pure-stdlib asyncio HTTP/1.1 parser, response serializer and precompressed static asset server.

Preserves multi-value headers (including multiple ``Set-Cookie`` headers), supports Keep-Alive and
chunked request bodies, emits standard security headers and negotiates ``.br`` / ``.gz`` static files.
Standard library only.
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
import math
import mimetypes
import os
import re
import stat
import time
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from covey.hub import protocol

HEAD_MAX = 16 * 1024
BODY_MAX = 10 * 1024 * 1024
UNAUTH_BODY_MAX = 64 * 1024
STATIC_FILE_MAX = 32 * 1024 * 1024
CHUNK_LINE_MAX = 1024
MAX_CHUNKS = 16384
MAX_TRAILER_LINES = 64
MAX_TRAILER_BYTES = 8 * 1024
HEAD_TIMEOUT = 10.0
BODY_TIMEOUT = 30.0

_HEADER_NAME_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_CHUNK_SIZE_RE = re.compile(rb"^[0-9A-Fa-f]{1,16}$")
_OWS = " \t"

STATUS_REASONS = {
    101: "Switching Protocols",
    200: "OK",
    201: "Created",
    204: "No Content",
    206: "Partial Content",
    302: "Found",
    304: "Not Modified",
    400: "Bad Request",
    401: "Unauthorized",
    403: "Forbidden",
    404: "Not Found",
    405: "Method Not Allowed",
    409: "Conflict",
    413: "Payload Too Large",
    429: "Too Many Requests",
    500: "Internal Server Error",
    502: "Bad Gateway",
    503: "Service Unavailable",
}

STATIC_MIME_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".webmanifest": "application/manifest+json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".txt": "text/plain; charset=utf-8",
}


class HttpError(Exception):
    """HTTP parsing or framing failure mapped directly to a status code and API error code."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


@dataclasses.dataclass(frozen=True)
class HttpRequest:
    """Parsed HTTP/1.1 request with multi-value headers preserved in wire order."""

    method: str
    target: str
    path: str
    query: tuple[tuple[str, str], ...]
    version: str
    headers: tuple[tuple[str, str], ...]
    body: bytes = b""
    peer: str = ""
    via_tunnel: bool = False
    is_https: bool = False

    def header(self, name: str, default: str = "") -> str:
        """First value of header ``name`` (case-insensitive), or ``default``."""
        want = name.lower()
        for key, value in self.headers:
            if key == want:
                return value
        return default

    def header_values(self, name: str) -> tuple[str, ...]:
        """All values of header ``name`` (case-insensitive) in wire order."""
        want = name.lower()
        return tuple(value for key, value in self.headers if key == want)

    def query_param(self, name: str, default: str = "") -> str:
        """First query parameter matching ``name``, or ``default``."""
        for key, value in self.query:
            if key == name:
                return value
        return default

    def cookies(self) -> dict[str, str]:
        """Parsed request cookies across all ``Cookie`` headers (first value wins per name)."""
        found: dict[str, str] = {}
        for raw in self.header_values("cookie"):
            for part in raw.split(";"):
                name, sep, value = part.partition("=")
                key = name.strip()
                if sep and key and key not in found:
                    found[key] = value.strip()
        return found

    def json_body(self) -> dict:
        """Decode the request body as a JSON object; raises ``HttpError(400)`` on invalid input."""
        if not self.body:
            return {}
        def _reject_const(token: str) -> None:
            raise ValueError(f"unsupported JSON constant {token}")

        try:
            parsed = json.loads(self.body.decode("utf-8"), parse_constant=_reject_const)
        except (UnicodeDecodeError, ValueError):
            raise HttpError(400, "bad_request", "invalid JSON body") from None
        if not isinstance(parsed, dict):
            raise HttpError(400, "bad_request", "JSON body must be an object")
        return parsed

    @property
    def keep_alive(self) -> bool:
        """Whether the connection should stay open after answering this request."""
        conn = ",".join(self.header_values("connection")).lower()
        tokens = {part.strip() for part in conn.split(",") if part.strip()}
        if self.version == "HTTP/1.1":
            return "close" not in tokens
        if self.version == "HTTP/1.0":
            return "keep-alive" in tokens
        return False


@dataclasses.dataclass(frozen=True)
class HttpResponse:
    """HTTP/1.1 response carrying ordered multi-value headers (safe for multiple ``Set-Cookie``)."""

    status: int
    body: bytes = b""
    headers: tuple[tuple[str, str], ...] = ()

    def with_header(self, name: str, value: str) -> HttpResponse:
        """Return a new response with ``(name, value)`` appended."""
        return HttpResponse(self.status, self.body, (*self.headers, (name, value)))

    def with_headers(self, extra: tuple[tuple[str, str], ...]) -> HttpResponse:
        """Return a new response with ``extra`` headers appended."""
        return HttpResponse(self.status, self.body, (*self.headers, *extra))


def parse_request_head(
    raw_head: bytes,
    peer: str = "",
    via_tunnel: bool = False,
    is_https: bool = False,
) -> HttpRequest:
    """Parse raw HTTP request head bytes (up to ``\\r\\n\\r\\n``) into an ``HttpRequest``."""
    if b"\x00" in raw_head:
        raise HttpError(400, "bad_request", "NUL byte in HTTP head")
    try:
        text = raw_head.decode("latin-1")
    except UnicodeDecodeError:
        raise HttpError(400, "bad_request", "invalid HTTP head encoding") from None
    lines = text.split("\r\n")
    if not lines or not lines[0]:
        raise HttpError(400, "bad_request", "empty request line")
    for line in lines:
        if "\r" in line or "\n" in line:
            raise HttpError(400, "bad_request", "bare CR or LF inside HTTP head")

    req_line = lines[0]
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in req_line):
        raise HttpError(400, "bad_request", "control character in request line")
    parts = req_line.split(" ")
    if len(parts) != 3:
        raise HttpError(400, "bad_request", "malformed request line")
    method, target, version = parts
    if version not in ("HTTP/1.1", "HTTP/1.0"):
        raise HttpError(400, "bad_request", f"unsupported HTTP version {version}")
    if not method.isascii() or not method.isalpha() or not method.isupper():
        raise HttpError(400, "bad_request", "invalid HTTP method")
    if not target:
        raise HttpError(400, "bad_request", "empty request target")

    headers: list[tuple[str, str]] = []
    for row in lines[1:]:
        if not row:
            raise HttpError(400, "bad_request", "unexpected empty header line")
        if row[0] in _OWS:
            raise HttpError(400, "bad_request", "obs-fold headers are forbidden")
        name, sep, value = row.partition(":")
        if not sep or not _HEADER_NAME_RE.fullmatch(name):
            raise HttpError(400, "bad_request", "malformed header name")
        clean_val = value.strip(_OWS)
        if any((ord(ch) < 0x20 and ch != "\t") or ord(ch) == 0x7F for ch in clean_val):
            raise HttpError(400, "bad_request", "control character in header value")
        headers.append((name.lower(), clean_val))

    host_values = [val for key, val in headers if key == "host"]
    if version == "HTTP/1.1":
        if len(host_values) != 1 or not host_values[0] or any(ch.isspace() for ch in host_values[0]):
            raise HttpError(400, "bad_request", "HTTP/1.1 requires exactly one valid Host header")
    elif len(host_values) > 1:
        raise HttpError(400, "bad_request", "multiple Host headers are forbidden")

    try:
        split = urlsplit(target)
    except ValueError:
        raise HttpError(400, "bad_request", "invalid request target") from None
    path = target.split("?", 1)[0].split("#", 1)[0] if target.startswith("//") else (split.path or "/")
    query_pairs: list[tuple[str, str]] = []
    for key, values in parse_qs(split.query, keep_blank_values=True).items():
        for value in values:
            query_pairs.append((key, value))
    return HttpRequest(
        method=method,
        target=target,
        path=path,
        query=tuple(query_pairs),
        version=version,
        headers=tuple(headers),
        peer=peer,
        via_tunnel=via_tunnel,
        is_https=is_https,
    )


async def _read_chunked_body(
    reader: asyncio.StreamReader,
    max_body: int,
    timeout: float,
) -> bytes:
    buf = bytearray()
    deadline = time.monotonic() + max(0.05, float(timeout))
    chunk_count = 0

    def remaining() -> float:
        rem = deadline - time.monotonic()
        if rem <= 0:
            raise HttpError(400, "bad_request", "chunked body timeout")
        return rem

    try:
        while True:
            line = await asyncio.wait_for(reader.readuntil(b"\r\n"), remaining())
            if len(line) > CHUNK_LINE_MAX:
                raise HttpError(400, "bad_request", "chunk header too long")
            raw_line = line[:-2]
            if b"\r" in raw_line or b"\n" in raw_line or b"\x00" in raw_line:
                raise HttpError(400, "bad_request", "invalid character in chunk header")
            size_part, _, ext_part = raw_line.partition(b";")
            size_token = size_part.rstrip(b" \t")
            if not _CHUNK_SIZE_RE.fullmatch(size_token):
                raise HttpError(400, "bad_request", "invalid chunk size")
            if ext_part and any((byte < 0x20 and byte != 0x09) or byte == 0x7F for byte in ext_part):
                raise HttpError(400, "bad_request", "invalid character in chunk extension")
            size = int(size_token, 16)
            if size == 0:
                trailer_lines = 0
                trailer_bytes = 0
                while True:
                    trailer = await asyncio.wait_for(reader.readuntil(b"\r\n"), remaining())
                    if trailer == b"\r\n":
                        return bytes(buf)
                    trailer_lines += 1
                    trailer_bytes += len(trailer)
                    if trailer_lines > MAX_TRAILER_LINES or trailer_bytes > MAX_TRAILER_BYTES:
                        raise HttpError(400, "bad_request", "chunked trailer headers exceed limit")
                    raw_trailer = trailer[:-2]
                    if b"\r" in raw_trailer or b"\n" in raw_trailer or b"\x00" in raw_trailer:
                        raise HttpError(400, "bad_request", "invalid character in chunked trailer")
            chunk_count += 1
            if chunk_count > MAX_CHUNKS:
                raise HttpError(400, "bad_request", "too many chunks in request body")
            if len(buf) + size > max_body:
                raise HttpError(413, "bad_request", f"request body exceeds {max_body} bytes")
            data = await asyncio.wait_for(reader.readexactly(size), remaining())
            crlf = await asyncio.wait_for(reader.readexactly(2), remaining())
            if crlf != b"\r\n":
                raise HttpError(400, "bad_request", "missing CRLF after chunk payload")
            buf.extend(data)
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError):
        raise HttpError(400, "bad_request", "malformed or incomplete chunked request body") from None


async def read_request_head(
    reader: asyncio.StreamReader,
    peer: str = "",
    via_tunnel: bool = False,
    is_https: bool = False,
    max_head: int = HEAD_MAX,
    head_timeout: float = HEAD_TIMEOUT,
) -> HttpRequest | None:
    """Read and validate only the HTTP/1.1 request head; returns ``None`` on clean EOF or idle timeout."""
    try:
        raw_head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), head_timeout)
    except asyncio.IncompleteReadError as exc:
        if not exc.partial:
            return None
        raise HttpError(400, "bad_request", "truncated HTTP head") from None
    except asyncio.LimitOverrunError:
        raise HttpError(400, "bad_request", "HTTP head exceeds limit") from None
    except asyncio.TimeoutError:
        return None

    if len(raw_head) > max_head:
        raise HttpError(400, "bad_request", "HTTP head exceeds limit")
    return parse_request_head(raw_head[:-4], peer=peer, via_tunnel=via_tunnel, is_https=is_https)


async def read_request_body(
    reader: asyncio.StreamReader,
    request: HttpRequest,
    max_body: int = BODY_MAX,
    body_timeout: float = BODY_TIMEOUT,
) -> HttpRequest:
    """Validate framing headers (strict Transfer-Encoding/Content-Length) and read the body for ``request``."""
    te_headers = request.header_values("transfer-encoding")
    cl_headers = request.header_values("content-length")
    if te_headers:
        if cl_headers:
            raise HttpError(400, "bad_request", "both Content-Length and Transfer-Encoding set")
        tokens = [part.strip(_OWS).lower() for raw in te_headers for part in raw.split(",")]
        if tokens != ["chunked"]:
            raise HttpError(400, "bad_request", "unsupported Transfer-Encoding")
        body = await _read_chunked_body(reader, max_body=max_body, timeout=body_timeout)
    elif cl_headers:
        if any((not val) or (not val.isascii()) or (not val.isdigit()) for val in cl_headers):
            raise HttpError(400, "bad_request", "invalid Content-Length")
        stripped = [val.lstrip("0") or "0" for val in cl_headers]
        if len(set(stripped)) != 1:
            raise HttpError(400, "bad_request", "conflicting Content-Length headers")
        canon = stripped[0]
        if len(canon) > 20:
            raise HttpError(413, "bad_request", f"request body exceeds {max_body} bytes")
        if any(len(val) > 20 for val in cl_headers):
            raise HttpError(400, "bad_request", "invalid Content-Length")
        length = int(canon)
        if length > max_body:
            raise HttpError(413, "bad_request", f"request body exceeds {max_body} bytes")
        if length > 0:
            try:
                body = await asyncio.wait_for(reader.readexactly(length), body_timeout)
            except (asyncio.IncompleteReadError, asyncio.TimeoutError):
                raise HttpError(400, "bad_request", "incomplete request body") from None
        else:
            body = b""
    else:
        body = b""
    return dataclasses.replace(request, body=body)


async def read_request(
    reader: asyncio.StreamReader,
    peer: str = "",
    via_tunnel: bool = False,
    is_https: bool = False,
    max_head: int = HEAD_MAX,
    max_body: int = BODY_MAX,
    head_timeout: float = HEAD_TIMEOUT,
    body_timeout: float = BODY_TIMEOUT,
) -> HttpRequest | None:
    """Read one HTTP/1.1 request from ``reader``; returns ``None`` on clean EOF between requests."""
    head_req = await read_request_head(
        reader,
        peer=peer,
        via_tunnel=via_tunnel,
        is_https=is_https,
        max_head=max_head,
        head_timeout=head_timeout,
    )
    if head_req is None:
        return None
    return await read_request_body(reader, head_req, max_body=max_body, body_timeout=body_timeout)


def security_headers(is_https: bool = False) -> tuple[tuple[str, str], ...]:
    """Default security response headers applied to hub HTTP answers."""
    rows: list[tuple[str, str]] = [
        ("X-Content-Type-Options", "nosniff"),
        ("X-Frame-Options", "DENY"),
        ("Referrer-Policy", "same-origin"),
        (
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; "
            "connect-src 'self' ws: wss:; frame-ancestors 'none'; object-src 'none'; base-uri 'self'",
        ),
    ]
    if is_https:
        rows.append(("Strict-Transport-Security", "max-age=31536000"))
    return tuple(rows)


def build_set_cookie(
    name: str,
    value: str,
    max_age: int | None = None,
    path: str = "/",
    http_only: bool = True,
    secure: bool = False,
    same_site: str = "Lax",
) -> str:
    """Format a single ``Set-Cookie`` header value."""
    parts = [f"{name}={value}", f"Path={path}"]
    if max_age is not None:
        parts.append(f"Max-Age={int(max_age)}")
    if http_only:
        parts.append("HttpOnly")
    if secure:
        parts.append("Secure")
    if same_site:
        parts.append(f"SameSite={same_site}")
    return "; ".join(parts)


def json_response(
    status: int,
    payload: object,
    headers: tuple[tuple[str, str], ...] = (),
) -> HttpResponse:
    """Serialize ``payload`` as UTF-8 JSON with ``Cache-Control: no-store``."""
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    merged = (
        ("Content-Type", "application/json; charset=utf-8"),
        ("Cache-Control", "no-store"),
        *headers,
    )
    return HttpResponse(status=status, body=body, headers=merged)


def api_error_response(
    status: int,
    code: str,
    message: str,
    detail: protocol.ApiErrorDetail | None = None,
    headers: tuple[tuple[str, str], ...] = (),
) -> HttpResponse:
    """Build a structured ``ApiError`` JSON response matching ``web/v2/src/shared/protocol.ts``."""
    err = protocol.ApiError(code=code, message=message, detail=detail)
    body: dict[str, object] = {"code": err.code, "message": err.message}
    if err.detail is not None:
        detail_dict: dict[str, object] = {}
        if err.detail.reason:
            detail_dict["reason"] = err.detail.reason
        if err.detail.generation:
            detail_dict["generation"] = err.detail.generation
        if err.detail.min_seq is not None:
            detail_dict["min_seq"] = err.detail.min_seq
        if err.detail.head_seq is not None:
            detail_dict["head_seq"] = err.detail.head_seq
        if detail_dict:
            body["detail"] = detail_dict
    return json_response(status, body, headers=headers)


def format_response(
    response: HttpResponse,
    keep_alive: bool = False,
    head_only: bool = False,
    extra_headers: tuple[tuple[str, str], ...] = (),
) -> bytes:
    """Serialize an ``HttpResponse`` into HTTP/1.1 wire bytes, preserving multi-value headers."""
    reason = STATUS_REASONS.get(response.status, "OK" if response.status < 400 else "Error")
    all_headers = list(response.headers)
    present = {name.lower() for name, _ in all_headers}
    for name, value in extra_headers:
        if name.lower() not in present:
            all_headers.append((name, value))
            present.add(name.lower())

    lines = [f"HTTP/1.1 {response.status} {reason}"]
    for name, value in all_headers:
        clean_name = str(name).replace("\r", "").replace("\n", "").encode("latin-1", errors="ignore").decode("latin-1")
        clean_val = str(value).replace("\r", "").replace("\n", "").encode("latin-1", errors="replace").decode("latin-1")
        lines.append(f"{clean_name}: {clean_val}")

    if response.status != 101:
        if "content-length" not in present and response.status not in (204, 304):
            lines.append(f"Content-Length: {len(response.body)}")
        if "connection" not in present:
            lines.append("Connection: keep-alive" if keep_alive else "Connection: close")

    raw_head = ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1")
    if head_only or response.status in (101, 204, 304):
        return raw_head
    return raw_head + response.body


def _parse_accept_encodings(header_value: str) -> dict[str, float]:
    """Parse ``Accept-Encoding`` tokens and q-values (excluding ``q <= 0``)."""
    weights: dict[str, float] = {}
    for item in str(header_value or "").split(","):
        piece = item.strip()
        if not piece:
            continue
        enc, *params = piece.split(";")
        name = enc.strip().lower()
        if not name:
            continue
        qval = 1.0
        valid = True
        for param in params:
            k, sep, v = param.strip().partition("=")
            if sep and k.strip().lower() == "q":
                try:
                    qval = float(v.strip())
                except ValueError:
                    valid = False
                    break
        if not valid or not math.isfinite(qval) or qval < 0.0 or qval > 1.0:
            continue
        if qval <= 0.0:
            weights[name] = 0.0
        else:
            weights[name] = max(weights.get(name, 0.0), qval)
    return weights


def _resolve_static_file(root: Path, rel_path: str) -> Path | None:
    if "\0" in rel_path or "\\" in rel_path:
        return None
    parts = [part for part in rel_path.split("/") if part]
    if any(part in (".", "..") or part.startswith(".") for part in parts):
        return None
    candidate = root.joinpath(*parts) if parts else root / "index.html"
    try:
        resolved_root = root.resolve(strict=True)
        resolved = candidate.resolve(strict=True)
    except OSError:
        return None
    if not resolved.is_relative_to(resolved_root):
        return None
    try:
        info = os.lstat(candidate)
    except OSError:
        return None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        return None
    return resolved


def serve_static(
    static_dir: Path | str | None,
    req_path: str,
    accept_encoding: str = "",
    if_none_match: str = "",
    head_only: bool = False,
) -> HttpResponse | None:
    """Serve a static asset from ``static_dir`` with ``.br``/``.gz`` q-negotiation, ETag and SPA fallback."""
    if static_dir is None:
        return None
    root = Path(static_dir)
    if not root.is_dir():
        return None

    decoded_path = unquote(req_path)
    if "\0" in decoded_path or "\\" in decoded_path:
        return None
    raw_segments = [part for part in decoded_path.split("/") if part]
    if any(part in (".", "..") or part.startswith(".") for part in raw_segments):
        return None
    clean_path = decoded_path.lstrip("/")
    if clean_path.startswith("api/"):
        return None
    target = _resolve_static_file(root, clean_path)
    is_spa_fallback = False
    if target is None and "." not in Path(clean_path).name:
        target = _resolve_static_file(root, "index.html")
        is_spa_fallback = target is not None
    if target is None:
        return None

    weights = _parse_accept_encodings(accept_encoding)
    chosen = target
    content_encoding = ""
    candidates: list[tuple[float, int, str, Path]] = []
    for order, (enc, suffix) in enumerate((("br", ".br"), ("gzip", ".gz"))):
        qval = weights.get(enc, 0.0)
        if qval > 0.0:
            compressed = Path(str(target) + suffix)
            if compressed.is_file() and not compressed.is_symlink():
                candidates.append((-qval, order, enc, compressed))
    if candidates:
        candidates.sort()
        _, _, content_encoding, chosen = candidates[0]

    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        fd = os.open(chosen, flags)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return None
        if info.st_size > STATIC_FILE_MAX:
            return api_error_response(413, "bad_request", "static asset exceeds size limit")

        etag = f'"{info.st_mtime_ns:x}-{info.st_size:x}-{content_encoding or "raw"}"'
        headers: list[tuple[str, str]] = [
            ("ETag", etag),
            ("Vary", "Accept-Encoding"),
        ]
        if is_spa_fallback or target.name in ("index.html", "sw.js", "manifest.webmanifest"):
            headers.append(("Cache-Control", "no-cache"))
        elif "assets" in target.relative_to(root.resolve()).parts:
            headers.append(("Cache-Control", "public, max-age=31536000, immutable"))
        else:
            headers.append(("Cache-Control", "public, max-age=300"))

        if target.suffix.lower() == ".svg":
            headers.append(("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; sandbox"))

        if if_none_match and etag in {tag.strip() for tag in if_none_match.split(",")}:
            return HttpResponse(status=304, body=b"", headers=tuple(headers))

        mime = STATIC_MIME_TYPES.get(target.suffix.lower())
        if not mime:
            guessed, _ = mimetypes.guess_type(str(target))
            mime = guessed or "application/octet-stream"
        headers.append(("Content-Type", mime))
        if content_encoding:
            headers.append(("Content-Encoding", content_encoding))
        if head_only:
            headers.append(("Content-Length", str(info.st_size)))
            return HttpResponse(status=200, body=b"", headers=tuple(headers))

        chunks: list[bytes] = []
        read_total = 0
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            read_total += len(chunk)
            if read_total > STATIC_FILE_MAX:
                return api_error_response(413, "bad_request", "static asset exceeds size limit")
            chunks.append(chunk)
        return HttpResponse(status=200, body=b"".join(chunks), headers=tuple(headers))
    finally:
        os.close(fd)
