"""Validated ``POST /api/v1/ops`` inbox writing directly to ``workflows(kind='page_op')`` via ``page_op.put``.

Enforces the Step-1 write whitelist (``say``, ``stop``, ``recover``, ``answer``), strict payload key
and mutual-exclusion validation, attachment rejection and idempotent 202/200/409/503 receipts without
waiting on the Bridge process. Standard library and ``covey.hub`` only.
"""
from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
import re
import time
from collections.abc import Mapping

from covey.hub import http_proto, protocol, read_views, state_bridge
from covey.state import wire

MAX_OP_BODY_BYTES = 2 * 1024 * 1024
SAY_TEXT_MAX_CHARS = 20_000
SEEN_STATUS_MAX_CHARS = 64
NOTE_MAX_CHARS = 20_000
RECOVERY_PROBE_TIMEOUT = 2.0

OP_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}\Z")
POS_INT_STR_RE = re.compile(r"^[1-9][0-9]{0,17}\Z")
QUESTION_TOKEN_RE = re.compile(r"^[0-9A-Za-z_-]{6,128}\Z")

ALLOWED_KINDS = frozenset({"say", "stop", "recover", "answer"})
_ENVELOPE_KEYS = frozenset({"kind", "target", "payload"})
_TARGET_KEYS = frozenset({"topic_id", "bot_id"})
_SAY_KEYS = frozenset({"text", "delivery", "seen_status"})
_STOP_KEYS = frozenset({"target_job_id", "job_id", "seen_status"})
_RECOVER_KEYS = frozenset({"job_id", "action", "seen_status"})
_ANSWER_ACTION_KEYS = (
    "skip",
    "delegate",
    "aside",
    "restore",
    "hold_auto",
    "stop_auto",
    "override_auto",
)
_ANSWER_ALLOWED_BY_MODE: dict[str, frozenset[str]] = {
    "normal": frozenset({"token", "answers", "note", "from_project_inline"}),
    "skip": frozenset({"token", "skip", "answers", "note", "from_project_inline"}),
    "delegate": frozenset({"token", "delegate", "note", "from_project_inline"}),
    "aside": frozenset({"token", "aside", "from_project_inline"}),
    "restore": frozenset({"token", "restore", "from_project_inline"}),
    "hold_auto": frozenset({"token", "hold_auto", "from_project_inline"}),
    "stop_auto": frozenset({"token", "stop_auto", "from_project_inline"}),
    "override_auto": frozenset({"token", "override_auto", "from_project_inline"}),
}


@dataclasses.dataclass(frozen=True)
class ParsedPageOp:
    """Validated ``POST /api/v1/ops`` envelope ready for ``page_op.put``."""

    op_id: str
    kind: str
    topic_id: str
    bot_id: str
    payload: Mapping[str, object]
    req_hash: str


def _bad(message: str, code: str = "bad_request", status: int = 400) -> http_proto.HttpError:
    return http_proto.HttpError(status, code, message)


def _check_text(value: object, name: str, max_len: int, *, require_nonempty: bool = False) -> str:
    if not isinstance(value, str) or "\x00" in value:
        raise _bad(f"{name} must be a valid string")
    if require_nonempty and not value.strip():
        raise _bad(f"{name} cannot be empty")
    if len(value.strip() if require_nonempty else value) > max_len:
        raise _bad(f"{name} exceeds {max_len} characters")
    return value


def _check_seen_status(payload: Mapping[str, object]) -> None:
    if "seen_status" in payload:
        _check_text(payload["seen_status"], "seen_status", SEEN_STATUS_MAX_CHARS)


def _check_pos_int_str(value: object, name: str) -> str:
    if not isinstance(value, str) or not POS_INT_STR_RE.fullmatch(value):
        raise _bad(f"{name} must be a positive integer string")
    return value


def _check_extra_keys(payload: Mapping[str, object], allowed: frozenset[str], label: str) -> None:
    extra = sorted(set(payload) - allowed)
    if extra:
        raise _bad(f"{label} contains unsupported field(s): {', '.join(extra)}")


def _validate_say(payload: Mapping[str, object]) -> dict[str, object]:
    _check_extra_keys(payload, _SAY_KEYS, "say")
    _check_text(payload.get("text"), "text", SAY_TEXT_MAX_CHARS, require_nonempty=True)
    if "delivery" in payload and payload["delivery"] not in ("steer", "queue"):
        raise _bad("delivery must be 'steer' or 'queue'")
    _check_seen_status(payload)
    return dict(payload)


def _validate_stop(payload: Mapping[str, object]) -> dict[str, object]:
    _check_extra_keys(payload, _STOP_KEYS, "stop")
    has_target = "target_job_id" in payload
    has_job = "job_id" in payload
    if has_target == has_job:
        raise _bad("stop requires exactly one of target_job_id or job_id")
    if has_target:
        _check_pos_int_str(payload["target_job_id"], "target_job_id")
    else:
        _check_pos_int_str(payload["job_id"], "job_id")
    _check_seen_status(payload)
    return dict(payload)


def _validate_recover(payload: Mapping[str, object]) -> dict[str, object]:
    _check_extra_keys(payload, _RECOVER_KEYS, "recover")
    _check_pos_int_str(payload.get("job_id"), "job_id")
    if payload.get("action") != "retry":
        raise _bad("recover only supports action='retry'")
    _check_seen_status(payload)
    return dict(payload)


def _validate_answer_value(key: str, value: object) -> None:
    if isinstance(value, str):
        if "\x00" in value:
            raise _bad(f"answer for {key!r} contains NUL byte")
        return
    if isinstance(value, list):
        if not value or not all(isinstance(item, str) and "\x00" not in item for item in value):
            raise _bad(f"multi-choice answer for {key!r} must be a non-empty list of strings")
        return
    if isinstance(value, dict):
        if set(value) == {"skip"} and value["skip"] is True:
            return
    raise _bad(f"answer for {key!r} has an invalid value")


def _validate_answer(payload: Mapping[str, object]) -> dict[str, object]:
    token = payload.get("token")
    if not isinstance(token, str) or not QUESTION_TOKEN_RE.fullmatch(token):
        raise _bad("token must match [0-9A-Za-z_-]{6,128}")
    if "from_project_inline" in payload and type(payload["from_project_inline"]) is not bool:
        raise _bad("from_project_inline must be a boolean")

    active_actions: list[str] = []
    for action_key in _ANSWER_ACTION_KEYS:
        if action_key in payload:
            if payload[action_key] is not True:
                raise _bad(f"answer action {action_key} must be true when present")
            active_actions.append(action_key)
    if len(active_actions) > 1:
        raise _bad(f"answer actions are mutually exclusive: {', '.join(active_actions)}")

    mode = active_actions[0] if active_actions else "normal"
    _check_extra_keys(payload, _ANSWER_ALLOWED_BY_MODE[mode], f"answer({mode})")

    if mode == "normal":
        answers = payload.get("answers")
        if not isinstance(answers, dict):
            raise _bad("normal answer requires an answers object")
        for q_key, q_val in answers.items():
            if not isinstance(q_key, str) or not q_key.strip() or "\x00" in q_key or len(q_key) > 512:
                raise _bad("answers keys must be non-empty strings")
            _validate_answer_value(q_key, q_val)
        note = ""
        if "note" in payload:
            note = _check_text(payload["note"], "note", NOTE_MAX_CHARS)
        if not answers and not note.strip():
            raise _bad("normal answer cannot have both empty answers and blank note")
    elif mode == "skip":
        _check_text(payload.get("note"), "note", NOTE_MAX_CHARS, require_nonempty=True)
        if "answers" in payload:
            if not isinstance(payload["answers"], dict) or payload["answers"]:
                raise _bad("skip mode answers must be an empty object {}")
    elif mode == "delegate":
        if "note" in payload:
            _check_text(payload["note"], "note", NOTE_MAX_CHARS)
    return dict(payload)


def parse_page_op(request: http_proto.HttpRequest) -> ParsedPageOp:
    """Validate HTTP headers, body budget, envelope and per-kind whitelist for ``POST /api/v1/ops``."""
    if len(request.body) > MAX_OP_BODY_BYTES:
        raise _bad(f"request body exceeds {MAX_OP_BODY_BYTES} bytes", status=413)

    content_type = request.header("content-type").split(";", 1)[0].strip().lower()
    if content_type != "application/json":
        raise _bad("Content-Type must be application/json")

    op_id = request.header(protocol.OP_ID_HEADER).strip()
    if not op_id:
        raise _bad(f"{protocol.OP_ID_HEADER} is required", code="op_id_missing")
    if not OP_ID_RE.fullmatch(op_id):
        raise _bad("op_id must match ^[A-Za-z0-9_-]{8,64}$")

    body = request.json_body()
    if "expect_rev" in body:
        raise _bad("expect_rev is not accepted on step-1 /api/v1/ops")
    _check_extra_keys(body, _ENVELOPE_KEYS, "operation envelope")

    kind = body.get("kind")
    if not isinstance(kind, str) or kind not in ALLOWED_KINDS:
        raise _bad(f"unsupported write operation: {kind!r}", code="unsupported_op")

    target = body.get("target")
    payload = body.get("payload")
    if not isinstance(target, dict) or not isinstance(payload, dict):
        raise _bad("target and payload must be JSON objects")
    _check_extra_keys(target, _TARGET_KEYS, "operation target")

    raw_topic = target.get("topic_id")
    if not isinstance(raw_topic, str) or not raw_topic.strip() or len(raw_topic.strip()) > 256 or "\x00" in raw_topic:
        raise _bad("target.topic_id must be a non-empty string")
    topic_id = raw_topic.strip()

    raw_target_bot = target.get("bot_id")
    if raw_target_bot is not None and (not isinstance(raw_target_bot, str) or "\x00" in raw_target_bot):
        raise _bad("target.bot_id must be a string")
    query_bot = request.query_param("bot_id").strip()
    target_bot = raw_target_bot.strip() if isinstance(raw_target_bot, str) else ""
    if query_bot and target_bot and query_bot != target_bot:
        raise _bad("conflicting bot_id in query and target")
    bot_id = target_bot or query_bot

    if "files" in payload or "reuse_images" in payload:
        raise _bad("带附件请到旧页面回答")

    if kind == "say":
        clean_payload = _validate_say(payload)
    elif kind == "stop":
        clean_payload = _validate_stop(payload)
    elif kind == "recover":
        clean_payload = _validate_recover(payload)
    else:
        clean_payload = _validate_answer(payload)

    canonical = json.dumps(
        {"kind": kind, "topic_id": topic_id, "payload": clean_payload},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    req_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return ParsedPageOp(
        op_id=op_id,
        kind=kind,
        topic_id=topic_id,
        bot_id=bot_id,
        payload=clean_payload,
        req_hash=req_hash,
    )


def _receipt_response(
    op_id: str,
    row: Mapping[str, object],
    generation: str,
    *,
    duplicate: bool,
    seq: int,
) -> http_proto.HttpResponse:
    status = 200 if duplicate else 202
    return http_proto.json_response(
        status,
        {
            "op_id": op_id,
            "ok": True,
            "result": {
                "duplicate": duplicate,
                "op": read_views.page_op_object(row),
            },
            "generation": generation,
            "seq": 0 if duplicate else int(seq),
        },
    )


class PageInboxRouter:
    """Async API router handling ``POST /api/v1/ops`` against the page database."""

    async def handle(self, request: http_proto.HttpRequest, ctx) -> http_proto.HttpResponse | None:
        if request.path != protocol.OPS_PATH:
            return None
        if request.method != "POST":
            return http_proto.api_error_response(405, "bad_request", "POST is required for /api/v1/ops")

        parsed = parse_page_op(request)
        bridge = read_views.resolve_bridge(ctx.state_bridges, parsed.bot_id)
        try:
            res = await bridge.query(
                "page_op.put",
                {
                    "op_id": parsed.op_id,
                    "topic_id": parsed.topic_id,
                    "kind": parsed.kind,
                    "req_hash": parsed.req_hash,
                    "payload": dict(parsed.payload),
                    "created_at": time.time(),
                },
            )
        except state_bridge.StateBridgeError as exc:
            if exc.code == "conflict":
                return http_proto.api_error_response(409, "op_id_conflict", "op_id already used with different payload")
            if exc.code == "bad_request":
                return http_proto.api_error_response(400, "bad_request", exc.message)
            return await self._recover_uncertain(bridge, parsed)
        except (OSError, ConnectionError, asyncio.TimeoutError, wire.TooLarge, ValueError):
            return await self._recover_uncertain(bridge, parsed)

        duplicate = bool(res.get("duplicate"))
        row = res.get("row") if isinstance(res.get("row"), Mapping) else {}
        seq = int(res.get("seq") or 0)
        return _receipt_response(parsed.op_id, row, bridge.generation, duplicate=duplicate, seq=seq)

    async def _recover_uncertain(
        self,
        bridge: state_bridge.BotStateBridge,
        parsed: ParsedPageOp,
    ) -> http_proto.HttpResponse:
        """Probe the page DB by ``op_id`` after an unanswered write before returning 503 for safe retry."""
        try:
            found_res = await bridge.query(
                "table.get",
                {"table": "workflows", "key": {"kind": "page_op", "wf_id": parsed.op_id}},
                timeout=RECOVERY_PROBE_TIMEOUT,
            )
        except (state_bridge.StateBridgeError, OSError, ConnectionError, asyncio.TimeoutError, wire.TooLarge, ValueError):
            return http_proto.api_error_response(503, "hub_unavailable", "page state service unavailable; retry with same op_id")

        if not found_res.get("found") or not isinstance(found_res.get("row"), Mapping):
            return http_proto.api_error_response(503, "hub_unavailable", "page state service unavailable; retry with same op_id")
        row = found_res["row"]
        stored_doc = read_views.parse_json_dict(row.get("payload_json"))
        if stored_doc.get("req_hash") != parsed.req_hash:
            return http_proto.api_error_response(409, "op_id_conflict", "op_id already used with different payload")
        return _receipt_response(parsed.op_id, row, bridge.generation, duplicate=True, seq=0)
