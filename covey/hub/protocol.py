"""Shared HTTP/WebSocket protocol constants, error codes and canonical write commands for ``covey-hub``.

Both the Python hub runtime and the ``web/v2`` frontend consume this contract: REST endpoints under ``/api/v1``,
single multiplexed cursor stream at ``/api/v1/ws``, cookie/CSRF/idempotency headers and the 39 canonical write
operations accepted by ``POST /api/v1/ops``.

Standard library only.
"""
from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType

API_VERSION = 1
API_PREFIX = "/api/v1"
BOOTSTRAP_PATH = f"{API_PREFIX}/bootstrap"
OPS_PATH = f"{API_PREFIX}/ops"
WS_PATH = f"{API_PREFIX}/ws"
BROWSER_WS_PATH = f"{API_PREFIX}/browser/ws"
BLOBS_PATH = f"{API_PREFIX}/blobs"
UPLOADS_PATH = f"{API_PREFIX}/uploads"

# Isolated from the legacy self-hosted ``covey_session`` cookie so both can coexist on localhost.
SESSION_COOKIE = "covey_hub_session"
CSRF_HEADER = "X-Covey-CSRF"
CSRF_VALUE = "1"
OP_ID_HEADER = "X-Covey-Op-Id"

CLIENT_OP_SCOPE = "web_op"
CLIENT_OP_TTL_SECONDS = 7 * 24 * 3600

# WebSocket frame contract (/api/v1/ws).
WS_CLIENT_FRAMES = ("hello", "sub", "unsub", "ping", "pong")
WS_SERVER_FRAMES = (
    "hello_ok",
    "resync_required",
    "delta",
    "turn_live",
    "turn_step",
    "bridge",
    "hub_restarting",
    "ping",
    "pong",
)
WS_FRAME_TYPES = frozenset((*WS_CLIENT_FRAMES, *WS_SERVER_FRAMES))

WS_ENTITY_TYPES = (
    "topic",
    "topic_desk",
    "project",
    "turn",
    "question",
    "checkpoint",
    "page_op",
    "timer",
    "account",
    "memory",
    "plugin",
)
WS_DELTA_OPS = ("upsert", "delete")
WS_RESYNC_REASONS = ("generation_changed", "cursor_expired", "slow_consumer")

WS_CLOSE_GOING_AWAY = 1001
WS_CLOSE_SLOW_CONSUMER = 4008
WS_CLOSE_REPLACED = 4009
WS_CLOSE_SSO_EXPIRED = 4401

WS_OUTBOUND_MAX_FRAMES = 512
WS_OUTBOUND_MAX_BYTES = 4 * 1024 * 1024
WS_PING_SECONDS = 25
WS_IDLE_TIMEOUT_SECONDS = 60
WS_RESTART_GRACE_SECONDS = 30

# Structured API error codes shared with web/v2/src/shared/protocol.ts.
ERROR_CODES = (
    "unauthorized",
    "forbidden",
    "csrf_invalid",
    "origin_invalid",
    "not_found",
    "bad_request",
    "op_id_missing",
    "op_id_conflict",
    "rev_conflict",
    "unsupported_op",
    "generation_changed",
    "cursor_expired",
    "slow_consumer",
    "devbox_offline",
    "hub_unavailable",
    "rate_limited",
    "internal_error",
)
ERROR_CODE_SET = frozenset(ERROR_CODES)

# 39 canonical idempotent write commands accepted by POST /api/v1/ops:
# 38 grouped from the 49 legacy outbox write kinds + 1 ``room_read`` replacing legacy PUT /api/room/read.
WRITE_OPS = (
    # Conversation & execution (10)
    "say",
    "launch",
    "answer",
    "stop",
    "queue_edit",
    "recover",
    "switch",
    "revisit_cancel",
    "bg_stop",
    "owner_send_act",
    # Topic & workbench state (11)
    "seen",
    "mark_unseen",
    "dismiss",
    "topic_pin",
    "topic_rename",
    "topic_move",
    "topic_autonomy",
    "topic_desk",
    "topic_custody",
    "sidebar_prefs",
    "room_read",
    # Co-creation branch (3)
    "branch_distill",
    "branch_merge",
    "branch_discard",
    # Project & group (3)
    "project_update",
    "project_lifecycle",
    "group_op",
    # Tidy & memory (3)
    "tidy_op",
    "memory_edit",
    "memory_undo",
    # Settings & system (5)
    "settings",
    "upgrade",
    "quota_op",
    "schedule_op",
    "usage_report_dm",
    # External & subdomain writes (4)
    "browser_op",
    "share_doc",
    "note_write",
    "plugin_write",
)
WRITE_OP_SET = frozenset(WRITE_OPS)

# Legacy outbox kinds retired to direct HTTP GET endpoints or /api/v1/auth/*.
LEGACY_READ_OR_AUTH_KINDS = frozenset({
    "steps_fetch",
    "artifact_fetch",
    "im_assist",
    "history_search",
    "topic_fetch",
    "login",
})

# Exact mapping from the 49 legacy outbox write kinds to the 38 canonical write kinds above.
LEGACY_WRITE_OP_MAP = MappingProxyType({
    "say": "say",
    "launch": "launch",
    "answer": "answer",
    "stop": "stop",
    "queue_edit": "queue_edit",
    "recover": "recover",
    "switch": "switch",
    "revisit_cancel": "revisit_cancel",
    "bg_stop": "bg_stop",
    "owner_send_act": "owner_send_act",
    "seen": "seen",
    "mark_unseen": "mark_unseen",
    "dismiss": "dismiss",
    "topic_pin": "topic_pin",
    "topic_rename": "topic_rename",
    "topic_move": "topic_move",
    "topic_autonomy": "topic_autonomy",
    "topic_desk": "topic_desk",
    "topic_custody": "topic_custody",
    "sidebar_prefs": "sidebar_prefs",
    "branch_distill": "branch_distill",
    "branch_merge": "branch_merge",
    "branch_discard": "branch_discard",
    "project_rename": "project_update",
    "project_avatar": "project_update",
    "project_autonomy": "project_update",
    "project_stop": "project_lifecycle",
    "project_finish": "project_lifecycle",
    "reopen": "project_lifecycle",
    "group_create": "group_op",
    "group_upgrade": "group_op",
    "group_downgrade": "group_op",
    "group_dissolve": "group_op",
    "tidy": "tidy_op",
    "tidy_decide": "tidy_op",
    "memory_edit": "memory_edit",
    "forget": "memory_edit",
    "memory_undo": "memory_undo",
    "settings": "settings",
    "upgrade": "upgrade",
    "quota_refresh": "quota_op",
    "quota_account": "quota_op",
    "schedule_save": "schedule_op",
    "schedule_remove": "schedule_op",
    "usage_report_dm": "usage_report_dm",
    "browser_op": "browser_op",
    "share_doc": "share_doc",
    "note_op": "note_write",
    "plugin_op": "plugin_write",
})


@dataclass(frozen=True)
class ApiErrorDetail:
    """Optional structured cursor/resync detail attached to an ``ApiError``."""

    reason: str = ""
    generation: str = ""
    min_seq: int | None = None
    head_seq: int | None = None


@dataclass(frozen=True)
class ApiError:
    """Structured error body returned by ``/api/v1/*`` endpoints."""

    code: str
    message: str
    detail: ApiErrorDetail | None = None


def is_write_op(kind: str) -> bool:
    """Whether ``kind`` is one of the canonical write operations accepted by ``POST /api/v1/ops``."""
    return kind in WRITE_OP_SET
