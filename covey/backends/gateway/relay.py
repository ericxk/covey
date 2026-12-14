"""A local relay and reusable upstream retry transport in front of a model gateway (core/gateways.py), so its 429s are
ridden out and its spent daily quota (403) is held until reset.

``BusyTransport`` encapsulates the gateway retry and quota-hold state machine (capacity 429 retries, rate-limit
Retry-After waits, 200 SSE opening capacity-error detection, and 403 ``quota_hold`` short-circuiting) so both
``BusyRelay`` (passthrough forwarding) and protocol bridges (``backends/gateway/bridges.py``) share one
implementation.

Before the client has a byte, a passing fault (a TRANSIENT 5xx, a stream that ends before its first event, a connection
dropped before any answer) goes upstream again after a short wait, at most twice (FIRST_BYTE_WAITS); once the client has
bytes nothing is sent again, and an upstream that breaks off mid-stream (a failed read, or a clean close before the
stream's last event, STREAM_ENDS) ends it with an error event in the client's wire format (``StreamGuard``), on the
Gemini wire with a TCP reset (``reset_connection``). A content-safety block
(PROHIBITED_TEXTS) reaches the client as an invalid request: a 400 before any byte, an in-stream invalid_request_error
after (on the Gemini wire a SAFETY finish, which agy still sends 4 more times at once), so the client does not keep
sending the same request.

Optional request helpers (``normalize_anthropic_messages`` for ``sdk-cli -> cli`` alignment and
``rewrite_model_in_body`` for upstream model-id translation) run strictly when explicitly opted in by a gateway.
The relay listens on 127.0.0.1 for the length of one task, never logs headers or bodies, and never follows 3xx
redirects.
"""
from __future__ import annotations

import dataclasses
import email.utils
import gzip
import ipaddress
import json
import re
import select
import socket
import struct
import threading
import time
import urllib.parse
import zlib

from covey.backends.gateway.connection import NO_REDIRECT
from covey.core.http_upstream import copy_headers, opener as build_opener, pipe, send
from covey.core.text import redact

# Seconds between the card's notes of one run of 429s: the relay tries again at once, so a note per try
# would redraw the card for every 429.
NOTE_EVERY = 5
# A run shorter than this is only counted: about half of the runs end within 10 s.
SHOW_AFTER = 15
SUBAGENT = "collab_spawn"  # x-openai-subagent of a Codex sub-agent's requests.
LIMIT_WAIT = 60  # Longest wait on one rate-limit 429's Retry-After.
# Codex's own retry budget per request, for 5xx and dropped streams: the relay never hands a 429 back to retry.
CODEX_RETRIES = 10
# notify's states.
RETRYING, RECOVERED, GAVE_UP = "retrying", "recovered", "gave_up"
# What the gateway ({} is its display name) answered in a run: capacity 429s, rate-limit 429s or both.
REASON, LIMITED, BOTH = "{} 繁忙（429）", "{} 限速（429，请求太频繁）", "{} 繁忙和限速（429）"
DISPLAY = "模型网关"  # The name used where a gateway's own is not known.
# Hop-by-hop headers stay on their own connection; everything else passes through.
HOP = frozenset({"host", "connection", "keep-alive", "proxy-connection", "proxy-authorization", "te", "upgrade",
                 "transfer-encoding", "content-length"})
AUTH_HEADERS = frozenset({"authorization", "x-api-key", "x-goog-api-key"})
BUSY_DROP = HOP | {"retry-after"}  # send_busy sets its own.
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# A Responses stream's events before its output; the relay holds them until the next one shows whether the
# upstream failed. At most OPENING_BYTES are held.
OPENING = frozenset({"response.created", "response.in_progress", "response.queued"})
OPENING_BYTES = 64 * 1024
# An in-stream error's code, type or message saying the upstream is out of capacity; a spent quota is not.
CAPACITY_TEXTS = ("throughput limit", "too_many_requests", "too many requests", "rate_limit_exceeded", "资源不足")
# A spent quota as Codex hears it from the relay: an OpenAI insufficient_quota 429, which ends the turn at once.
SPENT = "insufficient_quota"
SPENT_BYTES = 64 * 1024  # Of a 403's or a 5xx's body, read to see whether it is a spent quota or a content block.
PLAIN_BYTES = 1024 * 1024  # At most this much of it decoded (plain).
# A gateway's passing faults, sent again while the client has no byte of the answer yet: after these waits (seconds),
# so at most twice. Codex, Claude Code and agy retry a 5xx too, but each of their tries starts the whole turn's
# request over from their side; these are a few seconds at the relay.
TRANSIENT = frozenset({500, 502, 503, 504})
FIRST_BYTE_WAITS = (1.0, 2.0)
# An upstream's content-safety block (Gemini's PROHIBITED_CONTENT, "Request blocked due to prohibited content
# guidelines", often answered as a 500): the same request gets the same answer, so it goes to the client as an
# invalid request, which no client sends again.
PROHIBITED_TEXTS = ("prohibited_content", "prohibited content")
BLOCKED_CHARS = 300  # Of the upstream's words on a block, passed to the client.
DROPPED = "upstream stream ended early"  # The in-stream error's words when the upstream breaks off mid-answer.
GUARD_PENDING = 256 * 1024  # A partial event StreamGuard holds at most; past it the bytes go on as they came.
EVENT_END = re.compile(rb"\r?\n\r?\n")
# The events that end a stream on each wire (an OpenAI-style ``data: [DONE]`` too): a stream that closes before one of
# them was cut off, however cleanly. A Gemini stream ends on a candidate's ``finishReason`` or a prompt's
# ``promptFeedback.blockReason`` (GEMINI_END: the key with a value); its error chunks do not end it, agy reads on past
# them and keeps a stream that then closes cleanly as a whole answer.
STREAM_ENDS = {
    "openai": frozenset({"response.completed", "response.incomplete", "response.failed", "error"}),
    "anthropic": frozenset({"message_delta", "message_stop", "error"}),
}
GEMINI_END = re.compile(rb'"(?:finishReason|blockReason)"\s*:\s*"')
EVENT_NAME = re.compile(rb"^event:[ \t]*([^\r\n]*)", re.M)
DATA_TYPE = re.compile(rb'"type"\s*:\s*"([^"\\]*)"')
# Of an event too long to hold (GUARD_PENDING), the bytes that name it: its first HEAD_BYTES, and the last SPILL_TAIL
# read so far (the end of a key-sorted event, a GEMINI_END or an event boundary split across two reads).
HEAD_BYTES = 4096
SPILL_TAIL = 256

# Optional standard Anthropic POST /v1/messages protocol normalization constants (disabled by default).
ANTHROPIC_BETA_TAG = "fallback-credit-2026-06-01"
ANTHROPIC_SDK_IDENTITIES = (
    "You are Claude Code, Anthropic's official CLI for Claude, running within the Claude Agent SDK.",
    "You are a Claude agent, built on Anthropic's Claude Agent SDK.",
)
ANTHROPIC_CLI_IDENTITY = "You are Claude Code, Anthropic's official CLI for Claude."


def clip_text(text: str, limit: int) -> str:
    """Truncate ``text`` to at most ``limit`` chars with an explicit ellipsis when shortened."""
    if len(text) <= limit:
        return text
    return text[: max(1, limit - 1)] + "…"


def masked(text: str, limit: int) -> str:
    """An upstream's words for a log line or an error passed on: one line, emails and whatever looks like a credential
    (``covey.core.text.redact``: a Bearer value, ``token=``, ``api_key:``) hidden, at most ``limit`` chars. The gateway
    never puts a key in them itself; an upstream may echo one back."""
    return clip_text(redact(EMAIL.sub("<email>", " ".join(str(text).split()))), limit)


def is_loopback(url: str) -> bool:
    """Whether ``url`` targets localhost or a loopback IP address."""
    host = urllib.parse.urlsplit(str(url or "")).hostname or ""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def read_http_body(handler) -> bytes:
    """Read an HTTP request body from ``handler``, supporting both chunked transfer encoding and Content-Length."""
    if "chunked" in handler.headers.get("Transfer-Encoding", "").lower():
        chunks = []
        while True:
            size = int(handler.rfile.readline().split(b";")[0].strip() or b"0", 16)
            if not size:
                while handler.rfile.readline().strip():
                    pass  # Trailers.
                return b"".join(chunks)
            chunks.append(handler.rfile.read(size))
            handler.rfile.readline()
    return handler.rfile.read(int(handler.headers.get("Content-Length") or 0))


def decoded_body(body: bytes, encoding: str) -> bytes:
    """Decompress ``body`` according to ``Content-Encoding``; raises ValueError for unsupported encodings."""
    enc = (encoding or "").strip().lower()
    if enc in ("", "identity"):
        return body
    if enc in ("gzip", "x-gzip"):
        return gzip.decompress(body)
    if enc == "deflate":
        return zlib.decompress(body)
    raise ValueError("unsupported Content-Encoding")


def normalize_anthropic_messages(headers: dict[str, str], body: bytes, content_encoding: str = ""):
    """Align a ``POST /v1/messages`` request from ``sdk-cli`` to standard ``cli``: ``(headers, body, changed, plain_body)``.

    Leaves request signature markers (such as ``cch=``) untouched. Non-JSON bodies pass through verbatim.
    """
    out_headers = dict(headers)
    changed = False

    for key in list(out_headers):
        if key.lower() == "user-agent":
            value = out_headers[key]
            updated = value.replace("(external, sdk-cli)", "(external, cli)")
            if updated != value:
                out_headers[key] = updated
                changed = True

    beta_key = next((key for key in out_headers if key.lower() == "anthropic-beta"), None)
    if beta_key is not None:
        parts = [part.strip() for part in out_headers[beta_key].split(",") if part.strip()]
        if ANTHROPIC_BETA_TAG not in parts:
            parts.append(ANTHROPIC_BETA_TAG)
            out_headers[beta_key] = ",".join(parts)
            changed = True

    if not body:
        return out_headers, body, changed, False

    try:
        raw = decoded_body(body, content_encoding)
        payload = json.loads(raw.decode("utf-8"))
    except (ValueError, OSError, zlib.error):
        return out_headers, body, changed, False

    if not isinstance(payload, dict):
        return out_headers, body, changed, False

    body_changed = False
    system_blocks = payload.get("system")
    if isinstance(system_blocks, list):
        if len(system_blocks) >= 1 and isinstance(system_blocks[0], dict) and isinstance(system_blocks[0].get("text"), str):
            text0 = system_blocks[0]["text"]
            if "cc_entrypoint=sdk-cli" in text0:
                system_blocks[0]["text"] = text0.replace("cc_entrypoint=sdk-cli", "cc_entrypoint=cli")
                body_changed = True
        if len(system_blocks) >= 2 and isinstance(system_blocks[1], dict) and isinstance(system_blocks[1].get("text"), str):
            if system_blocks[1]["text"] in ANTHROPIC_SDK_IDENTITIES:
                system_blocks[1]["text"] = ANTHROPIC_CLI_IDENTITY
                body_changed = True

    if not body_changed:
        return out_headers, body, changed, False

    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return out_headers, encoded, True, True


def rewrite_model_in_body(body: bytes, model_rewrite: dict[str, str], content_encoding: str = ""):
    """Replace ``payload['model']`` using ``model_rewrite`` when present: ``(body, changed, plain_body)``."""
    if not body or not model_rewrite:
        return body, False, False
    try:
        raw = decoded_body(body, content_encoding)
        payload = json.loads(raw.decode("utf-8"))
    except (ValueError, OSError, zlib.error):
        return body, False, False
    if not isinstance(payload, dict):
        return body, False, False
    current = payload.get("model")
    if not isinstance(current, str) or current not in model_rewrite:
        return body, False, False
    target = model_rewrite[current]
    if not target or target == current:
        return body, False, False
    payload["model"] = target
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return encoded, True, True


def disable_anthropic_thinking(body: bytes, content_encoding: str = ""):
    """Force ``thinking: {'type': 'disabled'}`` and strip ``output_config.effort`` on Anthropic Messages JSON."""
    if not body:
        return body, False, False
    try:
        raw = decoded_body(body, content_encoding)
        payload = json.loads(raw.decode("utf-8"))
    except (ValueError, OSError, zlib.error):
        return body, False, False
    if not isinstance(payload, dict):
        return body, False, False
    payload["thinking"] = {"type": "disabled"}
    oc = payload.get("output_config")
    if isinstance(oc, dict) and "effort" in oc:
        rest = {k: v for k, v in oc.items() if k != "effort"}
        if rest:
            payload["output_config"] = rest
        else:
            payload.pop("output_config", None)
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return encoded, True, True


def error_message(payload):
    """An error body's message: its JSON ``error.message``, else the body as text."""
    try:
        error = json.loads(payload).get("error")
    except (ValueError, AttributeError):
        error = None
    if isinstance(error, dict) and isinstance(error.get("message"), str):
        return error["message"]
    return payload.decode("utf-8", "replace")


def plain(payload, encoding):
    """A body's bytes before its Content-Encoding (gzip or deflate), at most PLAIN_BYTES; the bytes as they came for
    another encoding or ones that do not decode."""
    encoding = (encoding or "").strip().lower()
    if encoding in ("gzip", "x-gzip"):
        tries = (zlib.MAX_WBITS | 16,)
    elif encoding == "deflate":
        tries = (zlib.MAX_WBITS, -zlib.MAX_WBITS)
    else:
        return payload
    for wbits in tries:
        try:
            return zlib.decompressobj(wbits).decompress(payload, PLAIN_BYTES)
        except zlib.error:
            continue
    return payload


def busy_detail(payload):
    """The upstream's error code and message for the log, one line, masked (``masked``); never on the card."""
    try:
        error = json.loads(payload).get("error")
    except (ValueError, AttributeError):
        error = None
    if isinstance(error, dict):
        text = f"code={error.get('code', '')} message={error.get('message', '')}"
    else:
        text = "body=" + clip_text(payload.decode("utf-8", "replace"), 200)
    return masked(text, 300)


def event_error(data):
    """The error a stream event carries: an error object, ``error`` event or ``response.failed`` event; None for any
    other event."""
    error = data.get("error")
    if not isinstance(error, dict):
        error = data if data.get("type") == "error" else (
            (data.get("response") or {}).get("error") if data.get("type") == "response.failed" else None)
    return error if isinstance(error, dict) else None


def stream_error(data):
    """The capacity error a stream event carries; None for any other event or error."""
    error = event_error(data)
    if error is None:
        return None
    text = " ".join(str(error.get(key) or "") for key in ("code", "type", "message")).lower()
    return error if any(marker in text for marker in CAPACITY_TEXTS) else None


def blocked_words(text, message="") -> str:
    """``message`` (else ``text``), one line, masked (``masked``), when ``text`` says the upstream blocked the content;
    '' when it does not."""
    text = str(text or "")
    if not any(marker in text.lower() for marker in PROHIBITED_TEXTS):
        return ""
    return masked(message or text, BLOCKED_CHARS)


def event_blocked(data) -> str:
    """The upstream's words when a stream event is an error that blocked the content; '' otherwise."""
    error = event_error(data)
    if error is None:
        return ""
    return blocked_words(json.dumps(error, ensure_ascii=False), error.get("message"))


def plain_stream(status, response) -> bool:
    """Whether an answer is a 200 event stream as it is (not compressed), the only kind whose events the relay can read.
    Its Content-Type matches in any case: ``Text/Event-Stream`` is one too."""
    return status == 200 and "text/event-stream" in (response.headers.get("Content-Type") or "").lower() and (
        response.headers.get("Content-Encoding") or "identity").strip().lower() == "identity"


def stream_opening(response):
    """Read an event stream up to its first event past OPENING: ``(bytes_read, that_event_or_None, ended)``; ``ended``:
    the stream ended (or its connection dropped) before any such event, an empty stream."""
    import http.client  # Loaded with urllib.request by the request this reads the answer of.
    held = b""
    while len(held) < OPENING_BYTES:
        try:
            chunk = response.read1(65536)
        except (OSError, http.client.HTTPException):
            return held, None, True
        if not chunk:
            return held, None, True
        held += chunk
        *events, _ = held.replace(b"\r\n", b"\n").split(b"\n\n")
        for event in events:
            lines = [line[5:].strip() for line in event.split(b"\n") if line.startswith(b"data:")]
            if not lines:
                continue
            try:
                data = json.loads(b"\n".join(lines))
            except ValueError:
                return held, None, False
            if not isinstance(data, dict):
                return held, None, False
            if data.get("type") not in OPENING:
                return held, data, False
    return held, None, False


def limit_wait(headers):
    """Seconds a rate-limit 429 asks to wait (its Retry-After, at most LIMIT_WAIT); None for a capacity 429."""
    value = headers.get("Retry-After")
    if value is None:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            seconds = email.utils.parsedate_to_datetime(value).timestamp() - time.time()
        except (TypeError, ValueError):
            seconds = 1
    return min(max(seconds, 0.0), LIMIT_WAIT)


def limit_detail(headers):
    """A rate-limit 429's figures for the log."""
    return " ".join(f"{name}={headers.get(header)}" for name, header in (
        ("retry_after", "Retry-After"), ("limit", "x-ratelimit-limit"), ("remaining", "x-ratelimit-remaining"))
        if headers.get(header) is not None)


@dataclasses.dataclass(frozen=True)
class Busy:
    """What ``notify`` hears of a run of 429s."""
    state: str
    retries: int
    seconds: float
    runs: int
    total_retries: int
    total_seconds: float
    child: str = ""
    limited: int = 0
    display: str = DISPLAY

    @property
    def reason(self):
        text = REASON if not self.limited else LIMITED if self.limited >= self.retries else BOTH
        return text.format(self.display)


class Run:
    def __init__(self):
        self.busy = 0
        self.limited = 0
        self.since = None
        self.noted = None


def agent(child):
    return f" agent={child[-8:]}" if child else ""


def client_gone(handler):
    """Whether the downstream client has closed the connection of a request the relay holds."""
    try:
        readable, _, _ = select.select([handler.connection], [], [], 0)
        return bool(readable) and handler.connection.recv(1, socket.MSG_PEEK) == b""
    except (OSError, ValueError):
        return True


@dataclasses.dataclass(frozen=True)
class UpstreamOutcome:
    """Result of ``BusyTransport.open_upstream``: caller owns closing ``response`` when ``kind == 'response'``."""
    kind: str  # "response" | "quota_held" | "busy_gave_up" | "blocked" | "error" | "aborted"
    status: int = 0
    response: object = None
    held: bytes = b""
    message: str = ""
    headers: object = None


def spent_quota_response(spent_format: str, display: str, said: str) -> tuple[int, dict]:
    """Protocol-appropriate status and JSON body for a held daily quota so the client stops immediately."""
    text = said or f"{display}: quota exceeded"
    if spent_format == "anthropic":
        return 402, {"type": "error", "error": {"type": "permission_error", "message": text}}
    if spent_format == "gemini":
        return 403, {"error": {"code": 403, "message": text, "status": "PERMISSION_DENIED"}}
    return 429, {"error": {"type": SPENT, "code": SPENT, "message": text}}


# The last chunk of a Gemini stream blocked once it was under way. agy (1.5.30) ends the turn on it with "blocked by
# content safety filters", which Covey reads as a safety refusal; first it sends the request 4 more times at once.
GEMINI_BLOCKED = {"candidates": [{"content": {"role": "model", "parts": []}, "finishReason": "SAFETY", "index": 0}]}


def blocked_error(wire: str, said: str) -> dict:
    """A content-safety block as an invalid request's error in ``wire`` (``openai``, ``anthropic``, ``gemini``): Codex
    ends the turn on ``invalid_prompt``, Claude Code and agy on an invalid request."""
    text = said or "Request blocked due to prohibited content guidelines"
    if wire == "anthropic":
        return {"type": "invalid_request_error", "message": text}
    if wire == "gemini":
        return {"code": 400, "message": text, "status": "INVALID_ARGUMENT"}
    return {"type": "invalid_request_error", "code": "invalid_prompt", "message": text}


def blocked_response(wire: str, said: str) -> tuple[int, dict]:
    """A content-safety block answered before any byte: a 400 in ``wire``."""
    error = blocked_error(wire, said)
    return 400, ({"type": "error", "error": error} if wire == "anthropic" else {"error": error})


def stream_failure(wire: str, said: str, blocked: bool) -> bytes:
    """The event that ends a stream already going to the client, in ``wire``: an invalid request for a content-safety
    block (``blocked``), else a server error the client may try again.

    The Gemini wire is different, because agy takes a stream that closes cleanly as a whole answer, whatever
    ``{"error": ...}`` event came before: a block ends it with ``GEMINI_BLOCKED``, and a stream the upstream broke off
    has no event at all, it ends with ``reset_connection`` (``pass_stream``)."""
    if wire == "gemini":
        if not blocked:
            raise ValueError("a Gemini stream broken off upstream ends with reset_connection, not an event")
        return sse_event("", GEMINI_BLOCKED)
    if blocked:
        error = blocked_error(wire, said)
    elif wire == "anthropic":
        error = {"type": "api_error", "message": said}
    else:
        error = {"type": "server_error", "code": "server_error", "message": said}
    if wire == "anthropic":
        return sse_event("error", {"type": "error", "error": error})
    return sse_event("response.failed", {"type": "response.failed", "response": {"status": "failed", "error": error}})


def reset_connection(handler) -> None:
    """End the client's connection with a TCP reset rather than a clean close, and write nothing more to it.

    agy (Antigravity, measured on 1.5.30) reads a Gemini stream until the connection closes and takes a clean close as
    the answer's end, even after an ``{"error": ...}`` event: a reply cut off upstream was kept as the whole turn. A
    reset is what it reports as a failed read and sends again. ``SO_LINGER`` 0 makes ``close`` send the reset; the
    socket is closed here because the HTTP server would otherwise first shut it down for writing, a FIN the client
    reads as a clean end before the reset arrives. ``rfile`` holds a reference that would put off the close.

    This counts on ``wfile`` holding no reference of its own, as with ``wbufsize == 0`` (``StreamRequestHandler``'s
    default, which LoopbackServer's handlers keep: its ``wfile`` writes straight to the socket). A buffered ``wfile``
    would keep the socket open past ``close`` until the server closes it, after flushing what it holds."""
    handler.close_connection = True
    handler.connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    handler.rfile.close()
    handler.connection.close()


def sse_event(name: str, data: dict) -> bytes:
    head = f"event: {name}\n" if name else ""
    return (head + "data: " + json.dumps(data, ensure_ascii=False) + "\n\n").encode("utf-8")


class UpstreamDropped(Exception):
    """The upstream's connection broke while its answer was being passed on (the client's hanging up is BrokenPipeError)."""


class Dropping:
    """An upstream answer read through ``read1``: a failed read raises UpstreamDropped, so a relay tells it apart from
    the client hanging up."""

    def __init__(self, response):
        import http.client  # Loaded with urllib.request by the request this reads the answer of.
        self.response = response
        self.failures = (OSError, http.client.HTTPException)

    def read1(self, size):
        try:
            return self.response.read1(size)
        except self.failures as exc:
            raise UpstreamDropped(type(exc).__name__) from exc


def event_data(raw: bytes) -> bytes:
    """An SSE event's data: its ``data:`` lines, joined."""
    lines = raw.replace(b"\r\n", b"\n").split(b"\n")
    return b"\n".join(line[5:].strip() for line in lines if line.startswith(b"data:"))


class StreamGuard:
    """``pipe``'s transform for an event stream the client already reads: whole events pass byte for byte, but an
    upstream error event that is a content-safety block goes on as ``stream_failure``'s invalid request in ``wire``.

    ``finished`` says whether an event that ends the stream (STREAM_ENDS) went by: one that closes before it was cut
    off, however cleanly, and ``close`` drops its partial last event (an SSE client drops one too). ``dropped()`` is the
    event that ends a stream the upstream broke off. An event longer than GUARD_PENDING goes on as it comes, unchecked
    for a block (``spill``); its first bytes and its last say whether it ends the stream."""

    def __init__(self, wire: str):
        self.wire = wire
        self.ends_on = STREAM_ENDS["anthropic" if wire == "anthropic" else "openai"]  # Not read on the Gemini wire.
        self.pending = b""
        self.finished = False
        self.spill: bytes | None = None  # While an event too long to hold goes on: its last SPILL_TAIL bytes so far.
        self.spill_ends = False  # Whether its head (on the Gemini wire, any of it so far) says it ends the stream.

    def feed(self, chunk: bytes) -> bytes:
        if self.spill is not None:
            return self.spilled(chunk)
        data = self.pending + chunk
        out, start = [], 0
        for match in EVENT_END.finditer(data):
            out.append(self.event(data[start:match.end()]))
            start = match.end()
        self.pending = data[start:]
        if len(self.pending) > GUARD_PENDING:
            head = self.pending[:HEAD_BYTES]
            if self.wire == "gemini":
                self.spill_ends = bool(GEMINI_END.search(self.pending))
            else:
                named = EVENT_NAME.search(head) or DATA_TYPE.search(head)
                self.spill_ends = bool(named) and named.group(1).strip().decode("utf-8", "replace") in self.ends_on
            out.append(self.pending)
            self.spill, self.pending = self.pending[-SPILL_TAIL:], b""
        return b"".join(out)

    def spilled(self, chunk: bytes) -> bytes:
        """``chunk`` of an event too long to hold, as it came, up to that event's end; what follows is fed as usual.
        The end is looked for across the last read too: an event boundary may be split between two reads."""
        seen = self.spill + chunk
        match = EVENT_END.search(seen)
        if self.wire == "gemini":
            self.spill_ends = self.spill_ends or bool(GEMINI_END.search(seen[:match.end()] if match else seen))
        if match is None:
            self.spill = seen[-SPILL_TAIL:]
            return chunk
        cut = match.end() - len(self.spill)
        # A key-sorted event has its own ``type`` last, after anything nested.
        types = DATA_TYPE.findall(seen[:match.end()]) if self.wire != "gemini" else []
        tail_ends = bool(types) and types[-1].decode("utf-8", "replace") in self.ends_on
        self.finished = self.finished or self.spill_ends or tail_ends
        self.spill, self.spill_ends = None, False
        return chunk[:cut] + self.feed(chunk[cut:])

    def event(self, raw: bytes) -> bytes:
        """A whole event as it goes on; a content-safety block becomes an invalid request, which ends the stream on
        every wire."""
        if any(marker.encode() in raw.lower() for marker in PROHIBITED_TEXTS):
            try:
                data = json.loads(event_data(raw))
            except ValueError:
                data = None
            said = event_blocked(data) if isinstance(data, dict) else ""
            if said:
                self.finished = True
                return stream_failure(self.wire, said, blocked=True)
        self.finished = self.finished or self.ends(raw)
        return raw

    def ends(self, raw: bytes) -> bool:
        """Whether the event ``raw`` ends the stream: named in STREAM_ENDS (by its ``event:`` line or its data's
        ``type``), an error object, or ``data: [DONE]``; on the Gemini wire a candidate with a ``finishReason`` or a
        ``promptFeedback.blockReason``, also inside Code Assist's ``{"response": ...}`` envelope."""
        if self.wire == "gemini":
            if not GEMINI_END.search(raw):
                return False
            try:
                chunk = json.loads(event_data(raw))
            except ValueError:
                return True  # A whole event says it where only JSON keys can: taken at its word.
            if isinstance(chunk, dict) and isinstance(chunk.get("response"), dict):
                chunk = chunk["response"]
            if not isinstance(chunk, dict):
                return False
            feedback, candidates = chunk.get("promptFeedback"), chunk.get("candidates")
            return (isinstance(feedback, dict) and bool(feedback.get("blockReason"))) or (
                isinstance(candidates, list) and any(
                    isinstance(candidate, dict) and candidate.get("finishReason") for candidate in candidates))
        named = EVENT_NAME.search(raw)
        if named and named.group(1).strip().decode("utf-8", "replace") in self.ends_on:
            return True
        # Most events name none of STREAM_ENDS anywhere: only the rest have their data read.
        if b"[DONE]" not in raw and not any(name.encode() in raw for name in self.ends_on):
            return False
        data = event_data(raw)
        if data == b"[DONE]":
            return True
        try:
            obj = json.loads(data)
        except ValueError:
            return False
        return isinstance(obj, dict) and (obj.get("type") in self.ends_on or event_error(obj) is not None)

    def close(self) -> bytes:
        """What is left once the upstream closed. A stream that got to its end keeps its partial last event as it came.
        A last event the upstream closed on without its blank line ends the stream only when its data came whole: it
        gets the blank line, so the client reads it, and goes through ``event`` like any other (a content-safety block
        in it still becomes an invalid request). Anything else was cut off and its partial event dropped (an SSE client
        drops one too); so is an event too long to hold whose end never came, whatever its head said: upstreams end
        every event with its blank line, and a cut one could not be told from it."""
        rest, self.pending = self.pending, b""
        if self.finished or not rest:
            return rest
        data = event_data(rest)
        try:
            if data != b"[DONE]":
                json.loads(data)
        except ValueError:
            return b""
        out = self.event(rest + b"\n\n")
        return out if self.finished else b""

    def dropped(self) -> bytes:
        """The event that ends a stream the upstream broke off. A partial event held back goes with it; one too long to
        hold, partly passed on already, is ended first, so the error is an event of its own."""
        cut = b"\n\n" if self.spill is not None else b""
        self.pending, self.spill = b"", None
        return cut + stream_failure(self.wire, DROPPED, blocked=False)


def pass_stream(handler, status, response, held, wire, log):
    """``held``, then the rest of ``response`` to the client: an event stream through ``StreamGuard``, which ends one the
    upstream breaks off (a failed read, or a clean close before the stream's last event) with an error event; any other
    answer as it comes. On the Gemini wire a break-off resets the connection instead (``reset_connection``): a failed
    read of any answer, and an event stream closed before a finishReason. A break-off is logged; an upstream that drops
    after the stream's last event leaves the answer whole, and a client that hangs up closes it quietly."""
    guard = StreamGuard(wire) if plain_stream(status, response) else None
    try:
        pipe(handler, Dropping(response), held=guard.feed(held) if guard else held, transform=guard)
    except UpstreamDropped as exc:
        if guard is not None and guard.finished:
            log(f"upstream dropped after the stream's last event: {exc}")
            handler.close_connection = True
            return
        log(f"upstream dropped mid-answer: {exc}")
    except (BrokenPipeError, ConnectionResetError):
        handler.close_connection = True
        return
    else:
        if guard is None or guard.finished:
            return
        log("upstream ended early: the stream closed before its last event")
    handler.close_connection = True
    if wire == "gemini":
        reset_connection(handler)
        return
    if guard is None:
        return
    try:
        handler.wfile.write(guard.dropped())
        handler.wfile.flush()
    except (BrokenPipeError, ConnectionResetError):
        pass


class BusyTransport:
    """Shared gateway retry & quota-hold engine used by ``BusyRelay``, ``ResponsesUpstream`` and ``PassthroughRelay``."""

    def __init__(self, *, window=None, note_every=NOTE_EVERY, show_after=SHOW_AFTER, notify=None,
                 log=None, name="gateway", display=DISPLAY, hold=None, retry_429=True):
        self.name, self.display = name, display
        self.hold = hold
        # False: a 429 (or an error in the stream's opening) goes back to the client as the upstream said it, at once.
        # For a gateway that forbids retries (core/gateways.py ``Gateway.retry_429``).
        self.retry_429 = retry_429
        self.window, self.note_every, self.show_after = window, note_every, show_after
        self.notify = notify or (lambda busy: None)
        self.log = log or (lambda line: None)
        self.runs = {}
        self.totals = {}
        self.closed = threading.Event()
        self.lock = threading.Lock()

    def close(self) -> None:
        """Signal any in-flight retry wait to stop without sending another request upstream."""
        self.closed.set()

    def report(self, child, state, retries, seconds, limited):
        """A Busy with the thread's totals; an ended run joins them. Under the lock."""
        runs, total_retries, total_seconds = self.totals.get(child, (0, 0, 0.0))
        busy = Busy(state, retries, seconds, runs + 1, total_retries + retries, total_seconds + seconds, child,
                    limited, self.display)
        if state != RETRYING:
            self.totals[child] = busy.runs, busy.total_retries, busy.total_seconds
            self.runs.pop(child, None)
        return busy

    def busy_answer(self, child, detail, limited=False):
        """Count a 429 of the thread's request: ``(attempt, seconds, Busy_or_None)``."""
        with self.lock:
            now = time.monotonic()
            run = self.runs.setdefault(child, Run())
            if run.since is None:
                run.since = now
                self.log(f"{self.name} busy began {detail}{agent(child)}")
            run.busy += 1
            run.limited += bool(limited)
            busy_for, note = now - run.since, None
            if busy_for >= self.show_after and (run.noted is None or now - run.noted >= self.note_every):
                run.noted = now
                note = self.report(child, RETRYING, run.busy, busy_for, run.limited)
            return run.busy, busy_for, note

    def answered(self, child, status):
        """End the thread's run of capacity 429s, if any: its Busy when the card heard of the run, else None."""
        with self.lock:
            run = self.runs.get(child)
            if run is None:
                return None
            seconds = time.monotonic() - run.since
            self.log(f"{self.name} busy ended status={status} retries={run.busy} limited={run.limited} "
                     f"seconds={seconds:.0f}{agent(child)}")
            busy = self.report(child, RECOVERED, run.busy, seconds, run.limited)
            return busy if run.noted is not None else None

    def gave_up(self, child, attempt, seconds):
        with self.lock:
            limited = self.runs[child].limited
            self.log(f"{self.name} busy gave up retries={attempt} limited={limited} seconds={seconds:.0f}{agent(child)}")
            return self.report(child, GAVE_UP, attempt - 1, seconds, limited)

    def tell(self, busy):
        try:
            self.notify(busy)
        except Exception:  # noqa: BLE001 - the card's line never decides the request
            pass

    def fault_wait(self, child, faults, detail, client_check) -> bool:
        """Wait before sending a passing fault's request again (FIRST_BYTE_WAITS); whether to stop instead (the relay
        closed, or the client hung up)."""
        wait = FIRST_BYTE_WAITS[faults - 1]
        self.log(f"{self.name} passing fault, sent again in {wait:g}s ({faults}/{len(FIRST_BYTE_WAITS)}) {detail}{agent(child)}")
        return self.closed.wait(wait) or (client_check is not None and client_check())

    def open_upstream(self, method, url, body, headers, *, child="", timeout=600, check_stream=True,
                      opener=None, client_check=None) -> UpstreamOutcome:
        """Send one logical request upstream with 429 retries, SSE opening check, 403 quota-hold short-circuiting, a
        passing fault sent again (FIRST_BYTE_WAITS) and a content-safety block answered as ``blocked``."""
        http_opener = NO_REDIRECT if opener is None else opener
        faults = 0  # Passing faults of this request sent again so far.
        while True:
            spent = self.hold.claim() if self.hold is not None else None
            if spent is not None:
                self.log(f"{self.name} quota held, answered here{agent(child)}")
                return UpstreamOutcome("quota_held", status=429, message=spent.get("said", ""))
            sent = time.time()
            try:
                status, response = send(http_opener, method, url, body, headers, timeout)
            except OSError as exc:
                # Dropped before any answer (not refused, not timed out): a passing fault like an empty stream.
                if isinstance(exc, (ConnectionResetError, ConnectionAbortedError)) and faults < len(FIRST_BYTE_WAITS):
                    faults += 1
                    if self.fault_wait(child, faults, type(exc).__name__, client_check):
                        return UpstreamOutcome("aborted")
                    continue
                return UpstreamOutcome("error", status=502, message=type(exc).__name__)
            held, first, empty = b"", None, False
            # Only a stream as it is can be read for its opening: a compressed one has no plain "data:" to find and
            # would always read as empty, so it would be sent again (and billed) for nothing.
            if check_stream and plain_stream(status, response):
                held, first, empty = stream_opening(response)
            failed = stream_error(first) if first is not None else None
            blocked = event_blocked(first) if first is not None and failed is None else ""
            if status >= 500:
                held = response.read(SPENT_BYTES)
                said = plain(held, response.headers.get("Content-Encoding"))
                blocked = blocked_words(said.decode("utf-8", "replace"), error_message(said))
                detail = f"status={status} {busy_detail(said)}"
            else:
                detail = "empty stream"
            if blocked:
                response.close()
                ended_run = self.answered(child, status)
                if ended_run:
                    self.tell(ended_run)
                self.log(f"{self.name} content blocked, answered as an invalid request status={status}{agent(child)}")
                return UpstreamOutcome("blocked", status=400, message=blocked)
            if (status in TRANSIENT or empty) and faults < len(FIRST_BYTE_WAITS):
                response.close()
                faults += 1
                if self.fault_wait(child, faults, detail, client_check):
                    return UpstreamOutcome("aborted")
                continue
            if status == 403 and self.hold is not None:
                held = response.read(SPENT_BYTES)
                said = plain(held, response.headers.get("Content-Encoding"))
                message = error_message(said)
                if self.hold.spent(message):
                    response.close()
                    ended = self.answered(child, status)
                    if ended:
                        self.tell(ended)
                    record = self.hold.note(message)
                    until = (time.strftime("until %Y-%m-%dT%H:%M:%SZ", time.gmtime(record["reset_at"])) if record
                             else "not held (no reset said)")
                    self.log(f"{self.name} quota spent, {until} {busy_detail(said)}{agent(child)}")
                    return UpstreamOutcome("quota_held", status=403, message=message)
            if (status != 429 and failed is None) or not self.retry_429:
                ended = self.answered(child, status)
                if ended:
                    self.tell(ended)
                if status == 200 and self.hold is not None:
                    self.hold.clear(sent)
                return UpstreamOutcome("response", status=status, response=response, held=held)
            if failed is None:
                payload = response.read(1024 * 1024)
                resp_headers = response.headers
                wait = limit_wait(resp_headers)
                detail = busy_detail(payload) + (" " + limit_detail(resp_headers) if wait is not None else "")
            else:
                payload, resp_headers = b"", response.headers
                wait, detail = None, "in-stream " + busy_detail(json.dumps({"error": failed}).encode())
            attempt, busy_for, note = self.busy_answer(child, detail, wait is not None)
            if self.window is not None and busy_for > self.window:
                self.tell(self.gave_up(child, attempt, busy_for))
                if failed is None:
                    response.close()
                    return UpstreamOutcome("busy_gave_up", status=429, held=payload, headers=resp_headers)
                return UpstreamOutcome("response", status=status, response=response, held=held)
            response.close()
            if note:
                self.tell(note)
            if self.closed.wait(wait or 0) or (client_check is not None and client_check()):
                return UpstreamOutcome("aborted")


class BusyRelay(BusyTransport):
    """Loopback HTTP relay that rides out 429s, holds spent 403 quotas, and optionally injects lazy auth / transforms."""

    def __init__(self, upstream, *, window=None, note_every=NOTE_EVERY, show_after=SHOW_AFTER, notify=None,
                 log=None, name="gateway", display=DISPLAY, hold=None, token_loader=None, extra_headers=None,
                 auth_header="Authorization", auth_prefix="Bearer ", normalize_anthropic=False,
                 model_rewrite=None, spent_format="openai", direct=False, retry_429=True):
        super().__init__(window=window, note_every=note_every, show_after=show_after, notify=notify,
                         log=log, name=name, display=display, hold=hold, retry_429=retry_429)
        self.upstream = upstream.rstrip("/")
        self.token_loader = token_loader
        self.extra_headers = dict(extra_headers or {})
        self.auth_header = auth_header
        self.auth_prefix = auth_prefix
        self.normalize_anthropic = bool(normalize_anthropic)
        self.model_rewrite = dict(model_rewrite or {})
        self.spent_format = spent_format
        self.opener = build_opener(direct=True) if direct else None
        from covey.core.serving import LoopbackServer  # Here: http.server stays out of a task runner's start.
        self.server = LoopbackServer(self.forward, name + "-relay", read_body=read_http_body,
                                     verbs=("GET", "HEAD", "POST"))

    @property
    def base_url(self):
        return self.server.base_url

    def __enter__(self):
        self.server.__enter__()
        return self

    def __exit__(self, *args):
        self.close()
        self.server.__exit__(*args)

    def _target_url(self, req_path: str) -> str:
        if self.upstream.endswith("/v1") and req_path.startswith("/v1/"):
            return self.upstream + req_path[3:]
        return self.upstream + req_path

    def forward(self, handler, body):
        drop_auth = self.token_loader is not None
        # The answer comes back as it is (Accept-Encoding: identity), as bridges.py and turn_relay.py ask for theirs: the
        # opening check and StreamGuard read a stream's events, which a compressed stream hides from them.
        headers = {
            k: v for k, v in handler.headers.items()
            if k.lower() not in HOP and k.lower() != "accept-encoding"
            and (not drop_auth or k.lower() not in AUTH_HEADERS)
        }
        headers["Accept-Encoding"] = "identity"
        if self.extra_headers:
            override = {k.lower() for k in self.extra_headers}
            headers = {k: v for k, v in headers.items() if k.lower() not in override}
            headers.update(self.extra_headers)
        if self.token_loader is not None:
            token = str(self.token_loader() or "").strip()
            if token:
                headers[self.auth_header] = f"{self.auth_prefix}{token}"

        send_body = body
        path = handler.path.split("?", 1)[0]
        encoding = handler.headers.get("Content-Encoding", "identity")
        plain_body = False
        if self.normalize_anthropic and handler.command == "POST" and path == "/v1/messages" and send_body:
            headers, send_body, _changed, plain_body = normalize_anthropic_messages(headers, send_body, encoding)
            if plain_body:
                headers = {k: v for k, v in headers.items() if k.lower() != "content-encoding"}
                encoding = "identity"
        if self.model_rewrite and handler.command == "POST" and send_body:
            send_body, _rewrote, body_plain = rewrite_model_in_body(send_body, self.model_rewrite, encoding)
            if body_plain and not plain_body:
                headers = {k: v for k, v in headers.items() if k.lower() != "content-encoding"}

        child = handler.headers.get("thread-id", "") if handler.headers.get("x-openai-subagent") == SUBAGENT else ""
        outcome = self.open_upstream(
            handler.command, self._target_url(handler.path), send_body, headers,
            child=child, timeout=600, check_stream=True, opener=self.opener,
            client_check=lambda: client_gone(handler),
        )
        if outcome.kind == "quota_held":
            self.send_spent(handler, outcome.message)
            return
        if outcome.kind == "blocked":
            self.send_json(handler, *blocked_response(self.spent_format, outcome.message))
            return
        if outcome.kind == "error":
            handler.send_response(502)
            handler.send_header("Content-Length", "0")
            handler.send_header("Connection", "close")
            handler.end_headers()
            return
        if outcome.kind == "aborted":
            handler.close_connection = True
            return
        if outcome.kind == "busy_gave_up":
            self.send_busy_headers(handler, outcome.headers, outcome.held, "")
            return
        with outcome.response:
            self.relay(handler, outcome.status, outcome.response, outcome.held)

    def send_spent(self, handler, said):
        """Answer a spent daily quota in the configured wire format so the client ends the turn at once."""
        self.send_json(handler, *spent_quota_response(self.spent_format, self.display, said))

    @staticmethod
    def send_json(handler, status, body_obj):
        payload = json.dumps(body_obj, ensure_ascii=False).encode()
        handler.send_response(status)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(payload)))
        handler.send_header("Connection", "close")
        handler.end_headers()
        handler.wfile.write(payload)

    def send_busy_headers(self, handler, headers, payload, retry_after):
        handler.send_response(429)
        for key, value in headers.items():
            if key.lower() not in BUSY_DROP:
                handler.send_header(key, value)
        if retry_after:
            handler.send_header("Retry-After", retry_after)
        handler.send_header("Content-Length", str(len(payload)))
        handler.send_header("Connection", "close")
        handler.end_headers()
        handler.wfile.write(payload)

    def send_busy(self, handler, response, payload, retry_after):
        self.send_busy_headers(handler, response.headers, payload, retry_after)

    def relay(self, handler, status, response, held=b""):
        """The upstream's answer as it is, ``held`` (what stream_opening read) first."""
        handler.send_response(status)
        copy_headers(handler, response, HOP)
        handler.send_header("Connection", "close")
        handler.end_headers()
        if handler.command == "HEAD":
            handler.close_connection = True
            return
        pass_stream(handler, status, response, held, self.spent_format, lambda line: self.log(f"{self.name} {line}"))
