"""Read endpoints and canonical entity serializers for the Covey 2.0 direct Hub.

Serves ``/api/v1/bootstrap``, ``/api/v1/topics/by-number/<n>``, ``/api/v1/topics/<id>``,
``/api/v1/topics/<id>/turns``, ``/api/v1/turns/<job_key>``, ``/api/v1/turns/<job_key>/steps`` and
``/api/v1/questions/<token>`` directly from the host-local page database via ``StateBridgeRegistry``.
Standard library and ``covey.hub`` only.
"""
from __future__ import annotations

import asyncio
import json
import math
import time
from collections.abc import Iterable, Mapping
from urllib.parse import unquote

from covey.hub import http_proto, protocol, state_bridge, version as hub_version

BRIDGE_ONLINE_WINDOW_SECONDS = 30.0
BOOTSTRAP_TURNS_LIMIT = 200
BOOTSTRAP_QUESTIONS_WINDOW_SECONDS = 24 * 3600.0
BOOTSTRAP_OPS_WINDOW_SECONDS = 10 * 60.0
TOPIC_TURNS_DEFAULT_LIMIT = 50
TOPIC_TURNS_MAX_LIMIT = 200
TOPIC_QUESTIONS_LIMIT = 50
TURN_STEPS_DEFAULT_LIMIT = 500
TURN_STEPS_MAX_LIMIT = 500
_TERMINAL_PAGE_OP_STATES = frozenset({"done", "failed", "expired", "uncertain"})
_PENDING_QUESTION_STATUSES = frozenset({"open", "submitting", "uncertain"})
_RAW_QUESTION_STATUS_MAP = {
    "pending": "open",
    "superseded": "cancelled",
    "set_aside": "cancelled",
}


def parse_json_dict(raw: object) -> dict[str, object]:
    """Decode a JSON object column or return an empty dict on non-object values."""
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw:
        try:
            decoded = json.loads(raw)
        except ValueError:
            return {}
        if isinstance(decoded, dict):
            return decoded
    return {}


def parse_json_list(raw: object) -> list[object]:
    """Decode a JSON array column or return an empty list on non-list values."""
    if isinstance(raw, list):
        return raw
    if isinstance(raw, str) and raw:
        try:
            decoded = json.loads(raw)
        except ValueError:
            return []
        if isinstance(decoded, list):
            return decoded
    return []


def _opt_float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    out = float(value)
    return out if math.isfinite(out) else None


def _opt_positive_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str) and value.isascii() and value.isdigit():
        parsed = int(value)
        return parsed if parsed > 0 else None
    return None


def _nonempty_str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def resolve_bridge(
    bridges: state_bridge.StateBridgeRegistry,
    raw_bot_id: str = "",
) -> state_bridge.BotStateBridge:
    """Resolve an explicit ``bot_id`` (404 when missing) or the default mounted bot (503 when none)."""
    bot_id = str(raw_bot_id or "").strip()
    bridge = bridges.resolve(bot_id)
    if bridge is None:
        if bot_id:
            raise http_proto.HttpError(404, "not_found", f"unknown bot_id: {bot_id}")
        raise http_proto.HttpError(503, "hub_unavailable", "no page state service is mounted")
    return bridge


def bridge_status_from_kv(
    row_or_doc: Mapping[str, object] | None,
    now: float | None = None,
) -> dict[str, object]:
    """Normalize ``kv_settings(page, bridge)`` into the A6 ``bridge`` status object."""
    doc = parse_json_dict(row_or_doc.get("value_json")) if isinstance(row_or_doc, Mapping) and "value_json" in row_or_doc else (
        dict(row_or_doc) if isinstance(row_or_doc, Mapping) else {}
    )
    ts = _opt_float(doc.get("ts"))
    copy_ok_at = _opt_float(doc.get("copy_ok_at"))
    current = time.time() if now is None else float(now)
    online = (
        ts is not None
        and (current - ts) <= BRIDGE_ONLINE_WINDOW_SECONDS
        and (copy_ok_at is None or (current - copy_ok_at) <= BRIDGE_ONLINE_WINDOW_SECONDS)
    )
    return {
        "online": online,
        "at": ts,
        "version": doc.get("version") if isinstance(doc.get("version"), str) else None,
        "copy_ok_at": copy_ok_at,
        "reconcile_ok_at": _opt_float(doc.get("reconcile_ok_at")),
        "reconcile_ms": _opt_float(doc.get("reconcile_ms")),
        "reconcile_degraded": bool(doc.get("reconcile_degraded", False)),
    }


def _derive_op_id(job_key: str, payload: Mapping[str, object]) -> str | None:
    explicit = _nonempty_str(payload.get("op_id"))
    if explicit is not None:
        return explicit
    for prefix in ("web-", "recover-"):
        if job_key.startswith(prefix) and len(job_key) > len(prefix):
            return job_key[len(prefix) :]
    return None


def turn_object(
    row: Mapping[str, object],
    *,
    include_body: bool = True,
    checkpoint: dict[str, object] | None = None,
    with_checkpoint_key: bool = False,
) -> dict[str, object]:
    """Serialize one ``turns`` row to the A6 ``TurnObject`` (preserving unknown status verbatim)."""
    job_key = str(row.get("job_key") or "")
    payload = parse_json_dict(row.get("payload_json"))
    live_raw = parse_json_dict(row.get("live_state_json"))
    created_at = _opt_float(row.get("created_at")) or 0.0
    updated_at = _opt_float(row.get("updated_at")) or 0.0
    finished_raw = _opt_float(payload.get("finished_at"))
    started_raw = _opt_float(payload.get("started_at"))

    item: dict[str, object] = {
        "id": job_key,
        "job_key": job_key,
        "job_id": _opt_positive_int(row.get("job_id")),
        "topic_id": str(row.get("topic_id") or ""),
        "track": int(row.get("track") or 0),
        "status": str(row.get("status") or ""),
        "execution_status": str(row.get("execution_status") or ""),
        "merged_into_job_id": _opt_positive_int(row.get("merged_into_job_id")),
        "never_started": bool(payload.get("never_started", False)),
        "retry_of": _opt_positive_int(row.get("retry_of")),
        "op_id": _derive_op_id(job_key, payload),
        "model": _nonempty_str(row.get("model")),
        "tool_step_count": int(row.get("tool_step_count") or 0),
        "live_state": live_raw if live_raw else None,
        "created_at": created_at,
        "started_at": started_raw if started_raw is not None else created_at,
        "finished_at": finished_raw if (finished_raw is not None and finished_raw > 0) else None,
        "updated_at": updated_at,
        "rev": int(row.get("revision") or 0),
    }
    if include_body:
        item["user_text"] = str(payload.get("user_text") or "")
        item["text"] = str(row.get("final_text") or "")
        item["status_message"] = payload.get("status_message") if isinstance(payload.get("status_message"), str) else None
        item["failure_reason"] = payload.get("failure_reason") if isinstance(payload.get("failure_reason"), str) else None
    if with_checkpoint_key:
        item["checkpoint"] = checkpoint
    return item


def checkpoint_object(row: Mapping[str, object]) -> dict[str, object]:
    """Serialize one ``checkpoints`` row to the A6 ``CheckpointObject``."""
    job_key = str(row.get("job_key") or "")
    payload = parse_json_dict(row.get("payload_json"))
    raw_plan = payload.get("plan")
    plan: list[dict[str, str]] = []
    if isinstance(raw_plan, list):
        for entry in raw_plan:
            if isinstance(entry, Mapping):
                plan.append({
                    "title": str(entry.get("title") or ""),
                    "status": str(entry.get("status") or "todo"),
                })
    raw_next = row.get("next_step")
    next_step = str(raw_next) if isinstance(raw_next, str) and raw_next else None
    return {
        "id": job_key,
        "job_key": job_key,
        "topic_id": str(row.get("topic_id") or ""),
        "phase": str(row.get("phase") or ""),
        "next_step": next_step,
        "requires_user": bool(row.get("requires_user")),
        "plan": plan,
        "updated_at": _opt_float(row.get("updated_at")) or 0.0,
        "rev": int(row.get("revision") or 0),
    }


def _normalize_source_topics(raw: object) -> list[int]:
    if not isinstance(raw, list):
        return []
    out: list[int] = []
    for item in raw:
        num = _opt_positive_int(item.get("number") if isinstance(item, Mapping) else item)
        if num is not None:
            out.append(num)
    return out


def question_object(row: Mapping[str, object]) -> dict[str, object]:
    """Serialize one ``questions`` row to the A6 ``QuestionObject``."""
    token = str(row.get("token") or "")
    payload = parse_json_dict(row.get("payload_json"))
    raw_status = str(payload.get("page_status") or "").strip()
    if not raw_status:
        col_status = str(row.get("status") or "").strip()
        raw_status = _RAW_QUESTION_STATUS_MAP.get(col_status, col_status)
    raw_questions = payload.get("questions")
    questions_list = raw_questions if isinstance(raw_questions, list) else parse_json_list(row.get("questions_json"))
    auto_control = payload.get("auto_control")
    raw_origin = payload.get("origin")
    origin = str(raw_origin) if isinstance(raw_origin, str) and raw_origin else str(row.get("origin") or "")
    return {
        "id": token,
        "token": token,
        "topic_id": str(row.get("topic_id") or ""),
        "project_id": _nonempty_str(payload.get("project_id")),
        "origin": origin,
        "triage_state": str(payload.get("triage_state") or ""),
        "job_key": _nonempty_str(row.get("job_key")),
        "job_id": _opt_positive_int(row.get("job_id")),
        "title": str(payload.get("title") or ""),
        "summary": str(payload.get("summary") or ""),
        "status": raw_status,
        "source_topics": _normalize_source_topics(payload.get("source_topics")),
        "questions": questions_list,
        "delegatable": bool(payload.get("delegatable", False)),
        "aside_offered": bool(payload.get("aside_offered", False)),
        "restorable": bool(payload.get("restorable", False)),
        "auto_advance_at": _opt_float(payload.get("auto_advance_at")),
        "auto_advance_mode": _nonempty_str(payload.get("auto_advance_mode")),
        "auto_advance_level": _nonempty_str(payload.get("auto_advance_level")),
        "auto_advance_label": _nonempty_str(payload.get("auto_advance_label")),
        "auto_advance_hint": _nonempty_str(payload.get("auto_advance_hint")),
        "auto_advance_holdable": bool(payload.get("auto_advance_holdable", False)),
        "auto_control": dict(auto_control) if isinstance(auto_control, Mapping) else None,
        "answer_text": payload.get("answer_text") if isinstance(payload.get("answer_text"), str) else None,
        "answered_at": _opt_float(payload.get("answered_at")),
        "closed_by": _nonempty_str(payload.get("closed_by")),
        "continuation_job_id": _opt_positive_int(
            payload.get("continuation_job_id") if payload.get("continuation_job_id") is not None else row.get("continuation_job_id")
        ),
        "created_at": _opt_float(row.get("created_at")) or 0.0,
        "rev": int(row.get("revision") or 0),
    }


def page_op_object(row: Mapping[str, object]) -> dict[str, object]:
    """Serialize one ``workflows(kind='page_op')`` row to the A6 ``PageOpObject``."""
    op_id = str(row.get("wf_id") or "")
    doc = parse_json_dict(row.get("payload_json"))
    state = str(row.get("state") or "accepted")
    created_at = _opt_float(row.get("created_at")) or 0.0
    updated_at = _opt_float(row.get("updated_at")) or 0.0
    finished_raw = _opt_float(doc.get("finished_at"))
    if finished_raw is None and state in _TERMINAL_PAGE_OP_STATES and updated_at > 0:
        finished_raw = updated_at
    raw_payload = doc.get("payload")
    return {
        "id": op_id,
        "op_id": op_id,
        "n": int(doc.get("n") or 0),
        "kind": str(doc.get("kind") or ""),
        "topic_id": str(row.get("topic_id") or ""),
        "payload": dict(raw_payload) if isinstance(raw_payload, Mapping) else {},
        "state": state,
        "message": doc.get("message") if isinstance(doc.get("message"), str) else None,
        "created_at": created_at,
        "updated_at": updated_at,
        "finished_at": finished_raw,
        "rev": int(row.get("revision") or 0),
    }


def turn_step_object(row: Mapping[str, object]) -> dict[str, object]:
    """Serialize one ``turn_steps`` row to the A6 ``TurnStepEntity`` item."""
    payload = dict(parse_json_dict(row.get("payload_json")))
    payload.setdefault("stopped", bool(row.get("stopped")))
    item: dict[str, object] = {
        "job_key": str(row.get("job_key") or ""),
        "step_seq": int(row.get("step_seq") or 0),
        "kind": str(row.get("kind") or ""),
        "status": str(row.get("status") or ""),
        "payload": payload,
    }
    ts = _opt_float(row.get("ts"))
    if ts is not None:
        item["ts"] = ts
    return item


def _turn_sort_key(turn: Mapping[str, object]) -> tuple[float, int, str]:
    ts = _opt_float(turn.get("created_at"))
    if not ts:
        ts = _opt_float(turn.get("started_at"))
    if not ts:
        ts = _opt_float(turn.get("updated_at")) or 0.0
    job_id = _opt_positive_int(turn.get("job_id")) or 0
    return (ts, job_id, str(turn.get("job_key") or ""))


def compute_topic_tone(
    turns: Iterable[Mapping[str, object]],
    questions: Iterable[Mapping[str, object]],
) -> str:
    """Compute topic list ``tone`` following the A4 priority algorithm."""
    for question in questions:
        if question.get("status") in ("open", "uncertain"):
            return "waiting"
    valid_turns = [
        turn
        for turn in turns
        if turn.get("merged_into_job_id") is None and turn.get("never_started") is not True
    ]
    if not valid_turns:
        return "idle"
    latest = max(valid_turns, key=_turn_sort_key)
    statuses = {str(turn.get("status") or "") for turn in valid_turns}
    latest_status = str(latest.get("status") or "")
    if latest_status == "waiting_user":
        return "waiting"
    if statuses & {"running", "cancel_requested"}:
        return "running"
    if statuses & {"queued", "waiting_workspace"}:
        return "queued"
    if latest_status in ("failed", "interrupted"):
        return "stopped"
    if latest_status == "cancelled":
        return "cancelled"
    if latest_status in ("done", "continued"):
        return "done"
    return "idle"


def topic_object(
    row: Mapping[str, object],
    tone: str = "idle",
    last_job_key: str | None = None,
) -> dict[str, object]:
    """Serialize one ``topics`` row to the A6 ``TopicObject``."""
    topic_id = str(row.get("topic_id") or "")
    extra = parse_json_dict(row.get("extra_json"))
    raw_links = extra.get("links") if isinstance(extra.get("links"), Mapping) else extra
    links = {
        "feishu": _nonempty_str(raw_links.get("feishu")),
        "old_page": _nonempty_str(raw_links.get("old_page")),
    }
    custody = "lead" if extra.get("custody") == "lead" else "owner"
    resolved_last_job = last_job_key if last_job_key is not None else _nonempty_str(extra.get("last_job_key"))
    return {
        "id": topic_id,
        "number": _opt_positive_int(row.get("topic_number")),
        "title": str(row.get("title") or ""),
        "tone": tone,
        "project_id": _nonempty_str(row.get("project_id")),
        "custody": custody,
        "pinned_at": _opt_float(extra.get("pinned_at")),
        "unread": bool(extra.get("unread", False)),
        "dismissed": bool(extra.get("dismissed", False)),
        "retired": bool(row.get("retired")),
        "updated_at": _opt_float(row.get("updated_at")) or 0.0,
        "last_job_key": resolved_last_job,
        "links": links,
        "rev": int(row.get("revision") or 0),
    }


def _clean_segment(raw: str, name: str) -> str:
    value = unquote(raw).strip()
    if not value or "/" in value or "\x00" in value or len(value) > 256:
        raise http_proto.HttpError(400, "bad_request", f"invalid {name}")
    return value


def _parse_int_query(
    request: http_proto.HttpRequest,
    name: str,
    default: int,
    *,
    minimum: int,
    maximum: int,
) -> int:
    raw = request.query_param(name).strip()
    if not raw:
        return default
    if not raw.isascii() or not raw.isdigit():
        raise http_proto.HttpError(400, "bad_request", f"{name} must be an integer")
    value = int(raw)
    if value < minimum:
        raise http_proto.HttpError(400, "bad_request", f"{name} must be at least {minimum}")
    return min(value, maximum)


async def _rpc(bridge: state_bridge.BotStateBridge, op: str, args: dict[str, object]) -> dict:
    try:
        return await bridge.query(op, args)
    except state_bridge.StateBridgeError as exc:
        if exc.code == "bad_request":
            raise http_proto.HttpError(400, "bad_request", exc.message) from None
        if exc.code == "not_found":
            raise http_proto.HttpError(404, "not_found", exc.message) from None
        raise http_proto.HttpError(503, "hub_unavailable", exc.message or "page state service unavailable") from None
    except (OSError, ConnectionError, asyncio.TimeoutError, ValueError) as exc:
        raise http_proto.HttpError(503, "hub_unavailable", f"page state service unavailable: {type(exc).__name__}") from None


async def _query_rows(
    bridge: state_bridge.BotStateBridge,
    table: str,
    *,
    where: dict[str, object] | None = None,
    order_by: list[str] | None = None,
    limit: int = 200,
) -> tuple[list[dict], bool]:
    collected: list[dict] = []
    offset = 0
    has_more = False
    while len(collected) < limit:
        remaining = limit - len(collected)
        args: dict[str, object] = {
            "table": table,
            "limit": remaining,
            "offset": offset,
            "columns": "full",
        }
        if where:
            args["where"] = where
        if order_by:
            args["order_by"] = order_by
        res = await _rpc(bridge, "table.list", args)
        batch = res.get("rows") if isinstance(res.get("rows"), list) else []
        collected.extend(row for row in batch if isinstance(row, dict))
        has_more = bool(res.get("more"))
        next_offset = int(res.get("next_offset") or (offset + len(batch)))
        if not has_more or not batch or next_offset <= offset:
            break
        offset = next_offset
    return collected[:limit], has_more


async def _query_by_ids(
    bridge: state_bridge.BotStateBridge,
    table: str,
    column: str,
    ids: Iterable[str],
) -> list[dict]:
    unique = sorted({item for item in ids if item})
    if not unique:
        return []
    rows, _ = await _query_rows(
        bridge,
        table,
        where={column: {"in": unique}},
        limit=len(unique),
    )
    return rows


class ReadViewsRouter:
    """Async API router serving all Step-1 direct Hub read endpoints from the page database."""

    async def handle(self, request: http_proto.HttpRequest, ctx) -> http_proto.HttpResponse | None:
        if request.method not in ("GET", "HEAD"):
            return None
        path = request.path
        prefix = protocol.API_PREFIX
        if not path.startswith(prefix + "/"):
            return None

        rel = path[len(prefix) :]
        if rel == "/bootstrap":
            bridge = resolve_bridge(ctx.state_bridges, request.query_param("bot_id"))
            return http_proto.json_response(200, await self._bootstrap(ctx, bridge))

        parts = [seg for seg in rel.split("/") if seg]
        if len(parts) == 3 and parts[0] == "topics" and parts[1] == "by-number":
            bridge = resolve_bridge(ctx.state_bridges, request.query_param("bot_id"))
            return http_proto.json_response(200, await self._topic_by_number(parts[2], bridge))

        if len(parts) == 2 and parts[0] == "topics":
            topic_id = _clean_segment(parts[1], "topic_id")
            bridge = resolve_bridge(ctx.state_bridges, request.query_param("bot_id"))
            return http_proto.json_response(200, await self._topic(topic_id, bridge))

        if len(parts) == 3 and parts[0] == "topics" and parts[2] == "turns":
            topic_id = _clean_segment(parts[1], "topic_id")
            bridge = resolve_bridge(ctx.state_bridges, request.query_param("bot_id"))
            return http_proto.json_response(200, await self._topic_turns(topic_id, request, bridge))

        if len(parts) == 2 and parts[0] == "turns":
            job_key = _clean_segment(parts[1], "job_key")
            bridge = resolve_bridge(ctx.state_bridges, request.query_param("bot_id"))
            return http_proto.json_response(200, await self._turn(job_key, bridge))

        if len(parts) == 3 and parts[0] == "turns" and parts[2] == "steps":
            job_key = _clean_segment(parts[1], "job_key")
            bridge = resolve_bridge(ctx.state_bridges, request.query_param("bot_id"))
            return http_proto.json_response(200, await self._turn_steps(job_key, request, bridge))

        if len(parts) == 2 and parts[0] == "questions":
            token = _clean_segment(parts[1], "token")
            bridge = resolve_bridge(ctx.state_bridges, request.query_param("bot_id"))
            return http_proto.json_response(200, await self._question(token, bridge))

        return None

    async def _bootstrap(self, ctx, bridge: state_bridge.BotStateBridge) -> dict[str, object]:
        # Record head_seq (= meta.last_delta_seq) FIRST before reading any domain table so subsequent WS replay
        # never misses a delta written concurrently with bootstrap reads.
        meta_res = await _rpc(
            bridge,
            "meta.get",
            {"keys": ["generation", "min_changes_seq", "last_delta_seq"]},
        )
        entries = meta_res.get("entries") if isinstance(meta_res.get("entries"), Mapping) else {}
        generation = str(entries.get("generation") or bridge.generation or "")
        min_seq = int(entries.get("min_changes_seq") or 1)
        head_seq = int(entries.get("last_delta_seq") or 0)

        now = time.time()
        (
            bridge_kv,
            (turn_rows, _),
            (active_q_rows, _),
            (recent_q_rows, _),
            (active_op_rows, _),
            (recent_op_rows, _),
        ) = await asyncio.gather(
            _rpc(bridge, "table.get", {"table": "kv_settings", "key": {"namespace": "page", "key": "bridge"}}),
            _query_rows(
                bridge,
                "turns",
                order_by=["updated_at DESC", "job_id DESC", "job_key DESC"],
                limit=BOOTSTRAP_TURNS_LIMIT,
            ),
            _query_rows(
                bridge,
                "questions",
                where={"status": {"in": ["pending", "submitting", "uncertain"]}},
                order_by=["updated_at DESC", "token DESC"],
                limit=500,
            ),
            _query_rows(
                bridge,
                "questions",
                where={"updated_at": {"gte": now - BOOTSTRAP_QUESTIONS_WINDOW_SECONDS}},
                order_by=["updated_at DESC", "token DESC"],
                limit=500,
            ),
            _query_rows(
                bridge,
                "workflows",
                where={"kind": "page_op", "state": {"in": ["accepted", "running"]}},
                order_by=["created_at ASC", "wf_id ASC"],
                limit=500,
            ),
            _query_rows(
                bridge,
                "workflows",
                where={"kind": "page_op", "updated_at": {"gte": now - BOOTSTRAP_OPS_WINDOW_SECONDS}},
                order_by=["updated_at DESC", "wf_id DESC"],
                limit=500,
            ),
        )

        active_runs = [turn_object(row, include_body=False) for row in turn_rows]

        q_by_token: dict[str, dict] = {}
        for row in (*active_q_rows, *recent_q_rows):
            tok = str(row.get("token") or "")
            if tok and tok not in q_by_token:
                q_by_token[tok] = row
        pending_questions = [
            obj
            for obj in (question_object(row) for row in q_by_token.values())
            if obj["status"] != "held"
        ]
        pending_questions.sort(
            key=lambda q: (float(q.get("created_at") or 0.0), str(q.get("token") or "")),
            reverse=True,
        )

        op_by_id: dict[str, dict] = {}
        for row in (*active_op_rows, *recent_op_rows):
            wf_id = str(row.get("wf_id") or "")
            if wf_id and wf_id not in op_by_id:
                op_by_id[wf_id] = row
        page_ops = [page_op_object(row) for row in op_by_id.values()]
        page_ops.sort(key=lambda op: (int(op.get("n") or 0), float(op.get("created_at") or 0.0), str(op.get("op_id") or "")))

        job_keys = [str(run["job_key"]) for run in active_runs if run.get("job_key")]
        topic_ids = {str(run["topic_id"]) for run in active_runs if run.get("topic_id")}
        for q in pending_questions:
            if q.get("topic_id") and q["status"] in _PENDING_QUESTION_STATUSES:
                topic_ids.add(str(q["topic_id"]))

        if topic_ids:
            cp_rows, topic_rows = await asyncio.gather(
                _query_by_ids(bridge, "checkpoints", "job_key", job_keys),
                _query_by_ids(bridge, "topics", "topic_id", topic_ids),
            )
        else:
            cp_rows, (topic_rows, _) = await asyncio.gather(
                _query_by_ids(bridge, "checkpoints", "job_key", job_keys),
                _query_rows(bridge, "topics", order_by=["updated_at DESC", "topic_id ASC"], limit=BOOTSTRAP_TURNS_LIMIT),
            )

        checkpoints = [checkpoint_object(row) for row in cp_rows]

        turns_by_topic: dict[str, list[dict[str, object]]] = {}
        for run in active_runs:
            tid = str(run.get("topic_id") or "")
            if tid:
                turns_by_topic.setdefault(tid, []).append(run)
        questions_by_topic: dict[str, list[dict[str, object]]] = {}
        for q in pending_questions:
            tid = str(q.get("topic_id") or "")
            if tid:
                questions_by_topic.setdefault(tid, []).append(q)

        desk_topics: list[dict[str, object]] = []
        seen_topics: set[str] = set()
        for row in topic_rows:
            tid = str(row.get("topic_id") or "")
            if not tid:
                continue
            seen_topics.add(tid)
            t_turns = turns_by_topic.get(tid, ())
            t_questions = questions_by_topic.get(tid, ())
            latest_turn = max(t_turns, key=_turn_sort_key) if t_turns else None
            desk_topics.append(
                topic_object(
                    row,
                    tone=compute_topic_tone(t_turns, t_questions),
                    last_job_key=str(latest_turn["job_key"]) if latest_turn else None,
                )
            )
        for tid in sorted(topic_ids - seen_topics):
            t_turns = turns_by_topic.get(tid, ())
            t_questions = questions_by_topic.get(tid, ())
            latest_turn = max(t_turns, key=_turn_sort_key) if t_turns else None
            updated_at = max(
                [float(item.get("updated_at") or 0.0) for item in t_turns]
                + [float(item.get("created_at") or 0.0) for item in t_questions]
                + [0.0]
            )
            desk_topics.append(
                {
                    "id": tid,
                    "number": None,
                    "title": "",
                    "tone": compute_topic_tone(t_turns, t_questions),
                    "project_id": None,
                    "custody": "owner",
                    "pinned_at": None,
                    "unread": False,
                    "dismissed": False,
                    "retired": False,
                    "updated_at": updated_at,
                    "last_job_key": str(latest_turn["job_key"]) if latest_turn else None,
                    "links": {"feishu": None, "old_page": None},
                    "rev": 0,
                }
            )
        desk_topics.sort(key=lambda t: (float(t.get("updated_at") or 0.0), str(t.get("id") or "")), reverse=True)

        kv_row = bridge_kv.get("row") if bridge_kv.get("found") and isinstance(bridge_kv.get("row"), Mapping) else None
        return {
            "bot_id": bridge.bot_id,
            "generation": generation,
            "head_seq": head_seq,
            "min_seq": min_seq,
            "hub_rev": str(hub_version.HUB_VERSION),
            "server_time": round(now, 3),
            "me": {
                "device_id": str(ctx.device.get("device_id") or ""),
                "label": str(ctx.device.get("label") or ""),
            },
            "bridge": bridge_status_from_kv(kv_row, now=now),
            "desk_topics": desk_topics,
            "active_runs": active_runs,
            "checkpoints": checkpoints,
            "pending_questions": pending_questions,
            "page_ops": page_ops,
        }

    async def _enrich_topic(self, row: dict, bridge: state_bridge.BotStateBridge) -> dict[str, object]:
        topic_id = str(row.get("topic_id") or "")
        (turn_rows, _), (q_rows, _) = await asyncio.gather(
            _query_rows(
                bridge,
                "turns",
                where={"topic_id": topic_id},
                order_by=["job_id DESC", "created_at DESC", "job_key DESC"],
                limit=20,
            ),
            _query_rows(
                bridge,
                "questions",
                where={"topic_id": topic_id, "status": {"in": ["pending", "submitting", "uncertain"]}},
                order_by=["updated_at DESC", "token DESC"],
                limit=50,
            ),
        )
        turns = [turn_object(item, include_body=False) for item in turn_rows]
        questions = [obj for obj in (question_object(item) for item in q_rows) if obj["status"] != "held"]
        latest_turn = max(turns, key=_turn_sort_key) if turns else None
        return topic_object(
            row,
            tone=compute_topic_tone(turns, questions),
            last_job_key=str(latest_turn["job_key"]) if latest_turn else None,
        )

    async def _topic_by_number(self, raw_number: str, bridge: state_bridge.BotStateBridge) -> dict[str, object]:
        text = unquote(raw_number).strip()
        if not text.isascii() or not text.isdigit() or int(text) <= 0:
            raise http_proto.HttpError(400, "bad_request", "topic number must be a positive integer")
        rows, _ = await _query_rows(
            bridge,
            "topics",
            where={"topic_number": int(text)},
            order_by=["updated_at DESC", "topic_id ASC"],
            limit=1,
        )
        if not rows:
            raise http_proto.HttpError(404, "not_found", f"topic #{text} not found")
        return await self._enrich_topic(rows[0], bridge)

    async def _topic(self, topic_id: str, bridge: state_bridge.BotStateBridge) -> dict[str, object]:
        res = await _rpc(bridge, "table.get", {"table": "topics", "key": {"topic_id": topic_id}})
        if not res.get("found") or not isinstance(res.get("row"), dict):
            raise http_proto.HttpError(404, "not_found", f"topic {topic_id} not found")
        return await self._enrich_topic(res["row"], bridge)

    async def _topic_turns(
        self,
        topic_id: str,
        request: http_proto.HttpRequest,
        bridge: state_bridge.BotStateBridge,
    ) -> dict[str, object]:
        limit = _parse_int_query(
            request,
            "limit",
            TOPIC_TURNS_DEFAULT_LIMIT,
            minimum=1,
            maximum=TOPIC_TURNS_MAX_LIMIT,
        )
        where: dict[str, object] = {"topic_id": topic_id}
        raw_before = request.query_param("before_job_id").strip()
        if raw_before:
            if not raw_before.isascii() or not raw_before.isdigit() or int(raw_before) <= 0:
                raise http_proto.HttpError(400, "bad_request", "before_job_id must be a positive integer")
            where["job_id"] = {"lt": int(raw_before)}

        (turn_rows, has_more), (q_rows, _) = await asyncio.gather(
            _query_rows(
                bridge,
                "turns",
                where=where,
                order_by=["job_id DESC", "created_at DESC", "job_key DESC"],
                limit=limit,
            ),
            _query_rows(
                bridge,
                "questions",
                where={"topic_id": topic_id},
                order_by=["updated_at DESC", "created_at DESC", "token DESC"],
                limit=TOPIC_QUESTIONS_LIMIT,
            ),
        )
        items = [turn_object(row, include_body=True) for row in turn_rows]
        job_keys = [str(item["job_key"]) for item in items if item.get("job_key")]
        cp_rows = await _query_by_ids(bridge, "checkpoints", "job_key", job_keys)
        checkpoints = [checkpoint_object(row) for row in cp_rows]
        questions = [obj for obj in (question_object(row) for row in q_rows) if obj["status"] != "held"]
        return {
            "items": items,
            "checkpoints": checkpoints,
            "questions": questions,
            "has_more": has_more,
        }

    async def _turn(self, job_key: str, bridge: state_bridge.BotStateBridge) -> dict[str, object]:
        turn_res, cp_res = await asyncio.gather(
            _rpc(bridge, "table.get", {"table": "turns", "key": {"job_key": job_key}}),
            _rpc(bridge, "table.get", {"table": "checkpoints", "key": {"job_key": job_key}}),
        )
        if not turn_res.get("found") or not isinstance(turn_res.get("row"), dict):
            raise http_proto.HttpError(404, "not_found", f"turn {job_key} not found")
        cp_obj = (
            checkpoint_object(cp_res["row"])
            if cp_res.get("found") and isinstance(cp_res.get("row"), dict)
            else None
        )
        return turn_object(turn_res["row"], include_body=True, checkpoint=cp_obj, with_checkpoint_key=True)

    async def _turn_steps(
        self,
        job_key: str,
        request: http_proto.HttpRequest,
        bridge: state_bridge.BotStateBridge,
    ) -> dict[str, object]:
        after_seq = _parse_int_query(request, "after_seq", 0, minimum=0, maximum=2**53 - 1)
        limit = _parse_int_query(
            request,
            "limit",
            TURN_STEPS_DEFAULT_LIMIT,
            minimum=1,
            maximum=TURN_STEPS_MAX_LIMIT,
        )
        rows, has_more = await _query_rows(
            bridge,
            "turn_steps",
            where={"job_key": job_key, "step_seq": {"gt": after_seq}},
            order_by=["step_seq ASC"],
            limit=limit,
        )
        return {
            "job_key": job_key,
            "items": [turn_step_object(row) for row in rows],
            "has_more": has_more,
        }

    async def _question(self, token: str, bridge: state_bridge.BotStateBridge) -> dict[str, object]:
        res = await _rpc(bridge, "table.get", {"table": "questions", "key": {"token": token}})
        if not res.get("found") or not isinstance(res.get("row"), dict):
            raise http_proto.HttpError(404, "not_found", f"question {token} not found")
        return question_object(res["row"])
