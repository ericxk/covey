"""Cross-channel entity IDs: legacy prefix-free Feishu IDs and colon-free external namespaces.

Feishu official IDs (``oc_...``, ``ou_...``, ``om_...``, ``edit-om_...``) stay prefix-free forever
so existing topic directories, 26k+ aliases, saved-result signatures, and live card callbacks keep
working without migration. Pure web spaces and external channel plugins use colon-free namespaces
(``ch_...``, ``u_...``, ``m_...``) strictly within ``[A-Za-z0-9_-]{1,128}``.
Standard library only.
"""
from __future__ import annotations

import hashlib
import re
from typing import Any

FEISHU = "feishu"
WEB = "web"

WEB_OWNER_SPACE = "ch_web_owner"
LOCAL_OWNER_ACTOR = "u_local_owner"
WEB_MESSAGE_PREFIX = "web-"

DIRECT_MESSAGE_PREFIXES = ("om_", WEB_MESSAGE_PREFIX, "m_")

CHAT_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
CHANNEL_SLUG = re.compile(r"[a-z][a-z0-9-]{0,23}")
FEISHU_CHAT_ID = re.compile(r"oc_[A-Za-z0-9_-]{1,120}")
FEISHU_OPEN_ID = re.compile(r"ou_[A-Za-z0-9_-]{1,120}")
FEISHU_MESSAGE_ID = re.compile(r"om_[A-Za-z0-9_-]{1,120}")

WEB_CHAT_ID = re.compile(r"ch_web_[A-Za-z0-9_-]{1,110}")
LOCAL_ACTOR_ID = re.compile(r"u_local_[A-Za-z0-9_-]{1,110}")
WEB_MESSAGE_ID = re.compile(r"web-[A-Za-z0-9_-]{1,120}")

EXTERNAL_CHAT_ID = re.compile(r"ch_([a-z][a-z0-9-]{0,23})__([A-Za-z0-9-]{1,16})__([A-Za-z0-9_-]{1,64})")
EXTERNAL_ACTOR_ID = re.compile(r"u_([a-z][a-z0-9-]{0,23})__([A-Za-z0-9-]{1,16})__([A-Za-z0-9_-]{1,64})")
EXTERNAL_MESSAGE_ID = re.compile(r"m_([a-z][a-z0-9-]{0,23})__([A-Za-z0-9-]{1,16})__([A-Za-z0-9_-]{1,64})")

ACTOR_ID = re.compile(
    r"(?:ou_[A-Za-z0-9_-]{1,120}"
    r"|u_local_[A-Za-z0-9_-]{1,110}"
    r"|u_[a-z][a-z0-9-]{0,23}__[A-Za-z0-9-]{1,16}__[A-Za-z0-9_-]{1,64})"
)

_SAFE_INLINE_KEY = re.compile(r"[A-Za-z0-9_-]{1,32}")
# Task card replacements append ``-replacement-<ms>`` to the original job message ID; that suffix
# must never pass the Feishu ``om_...`` allowlist.
REPLACEMENT_SUFFIX = re.compile(r"-replacement-\d+$")
EDIT_PREFIX = "edit-"  # The owner's edit of a message, sent on as a message of its own (``unwrap_edit_id``).
_EDIT_STAMP = re.compile(r"-\d{10,}$")  # Its update time: epoch milliseconds, seconds in an old record.

# Synthetic IDs that are not Feishu ``om_...`` messages, yet may still carry the owner's own words
# (web console input, question card answers, held notes, requeued supplements, quick asks, lead talks).
OWNER_SYNTHETIC_PREFIXES = (
    "web-",
    "answer-",
    "ask-",
    "quick-",
    "note-",
    "talk-",
    "requeue-",
)

# Synthetic IDs created for Bridge-initiated turns where no owner spoke (revisits, hand-ons,
# retries, scheduled wakes, peer collaborations, lead wakes, reviews, recalls).
BRIDGE_SYNTHETIC_PREFIXES = (
    "recall-",
    "lead-",
    "project-lead-",
    "project-pause-",
    "collab-",
    "main-",
    "peer-",
    "revisit-",
    "bg-wake-",
    "recover-",
    "retry-",
    "auto-retry-",
    "policy-retry-",
    "cron-",
    "schedule-",
    "wake-",
    "question-output-",
    "review-",
)

# All synthetic message ID prefixes generated internally for turns without a Feishu message of their own.
SYNTHETIC_MESSAGE_PREFIXES = OWNER_SYNTHETIC_PREFIXES + BRIDGE_SYNTHETIC_PREFIXES


def unwrap_edit_id(value: Any) -> str:
    """The message ID an ``edit-<id>-<stamp>`` (app/steer/source_watch.py; or one of one) is of, ``value`` itself when it is no
    edit's, '' when nothing is wrapped. The only place an edit's ID is taken apart. The stamp is the message's update time, so
    only a run of digits that long comes off: an ID's own last part ("web-op-1") stays, and never so much that a synthetic
    ID loses its body ("web-1796458598020" wrapped with no stamp)."""
    raw = str(value or "").strip()
    while raw.startswith(EDIT_PREFIX):
        raw = raw[len(EDIT_PREFIX):]
        if raw.endswith("-"):
            return ""
        left = _EDIT_STAMP.sub("", raw)
        hollow = raw.startswith(SYNTHETIC_MESSAGE_PREFIXES) and not left.startswith(SYNTHETIC_MESSAGE_PREFIXES)
        if not hollow and not REPLACEMENT_SUFFIX.search(raw):
            raw = left
    return raw


def normalize_slug(channel: str) -> str:
    """Validate and normalize a channel slug (lowercase ASCII letters, digits, hyphens)."""
    slug = str(channel or "").strip().lower()
    if not CHANNEL_SLUG.fullmatch(slug):
        raise ValueError(f"invalid channel slug: {channel!r}")
    return slug


def account_tag(account_id: str) -> str:
    """Deterministic 8-hex account tag derived from ``account_id`` (``00000000`` when empty)."""
    raw = str(account_id or "").strip()
    if not raw:
        return "00000000"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]


def normalize_key(raw: str) -> str:
    """Normalize a raw platform peer/user/message ID into a colon-free key segment."""
    text = str(raw or "").strip()
    if not text:
        raise ValueError("entity key must not be empty")
    if _SAFE_INLINE_KEY.fullmatch(text) and "__" not in text:
        return text
    return hashlib.sha256(text.encode("utf-8")).digest()[:10].hex()


def make_chat_id(channel: str, account_id: str, raw_peer_id: str) -> str:
    """Build a canonical space/chat ID for ``channel``.

    Feishu official IDs stay prefix-free; web uses ``ch_web_...``; external channels use
    ``ch_<slug>__<acct8>__<peer_key>``.
    """
    slug = normalize_slug(channel)
    peer = str(raw_peer_id or "").strip()
    if slug == FEISHU:
        if not CHAT_ID.fullmatch(peer):
            raise ValueError(f"invalid feishu chat_id: {raw_peer_id!r}")
        return peer
    if slug == WEB:
        if not peer or peer == WEB_OWNER_SPACE:
            return WEB_OWNER_SPACE
        if WEB_CHAT_ID.fullmatch(peer):
            return peer
        return f"ch_web_{normalize_key(peer)}"
    return f"ch_{slug}__{account_tag(account_id)}__{normalize_key(peer)}"


def make_actor_id(channel: str, account_id: str, raw_user_id: str) -> str:
    """Build a canonical actor ID for ``channel``.

    Feishu official open_ids stay ``ou_...``; web uses ``u_local_...``; external channels use
    ``u_<slug>__<acct8>__<user_key>``.
    """
    slug = normalize_slug(channel)
    user = str(raw_user_id or "").strip()
    if slug == FEISHU:
        if not FEISHU_OPEN_ID.fullmatch(user):
            raise ValueError(f"invalid feishu open_id: {raw_user_id!r}")
        return user
    if slug == WEB:
        if not user or user == LOCAL_OWNER_ACTOR:
            return LOCAL_OWNER_ACTOR
        if LOCAL_ACTOR_ID.fullmatch(user):
            return user
        return f"u_local_{normalize_key(user)}"
    return f"u_{slug}__{account_tag(account_id)}__{normalize_key(user)}"


def make_message_id(channel: str, account_id: str, raw_msg_id: str) -> str:
    """Build a canonical message ID for ``channel``.

    Feishu official message IDs stay ``om_...``; web uses ``web-...``; external channels use
    ``m_<slug>__<acct8>__<msg_key>``.
    """
    slug = normalize_slug(channel)
    msg = str(raw_msg_id or "").strip()
    if slug == FEISHU:
        if not FEISHU_MESSAGE_ID.fullmatch(msg) or REPLACEMENT_SUFFIX.search(msg):
            raise ValueError(f"invalid feishu message_id: {raw_msg_id!r}")
        return msg
    if slug == WEB:
        if WEB_MESSAGE_ID.fullmatch(msg):
            return msg
        return f"{WEB_MESSAGE_PREFIX}{normalize_key(msg)}"
    return f"m_{slug}__{account_tag(account_id)}__{normalize_key(msg)}"


def parse_channel(id_str: Any) -> str:
    """Infer the channel slug of a canonical chat, actor, or message ID, or '' if synthetic/unknown."""
    raw = str(id_str or "").strip()
    if not raw:
        return ""
    if raw.startswith(EDIT_PREFIX):
        raw = unwrap_edit_id(raw)
        if not raw:
            return ""
    if REPLACEMENT_SUFFIX.search(raw):
        return ""
    if FEISHU_CHAT_ID.fullmatch(raw) or FEISHU_OPEN_ID.fullmatch(raw) or FEISHU_MESSAGE_ID.fullmatch(raw):
        return FEISHU
    if WEB_CHAT_ID.fullmatch(raw) or LOCAL_ACTOR_ID.fullmatch(raw) or WEB_MESSAGE_ID.fullmatch(raw):
        return WEB
    for pattern in (EXTERNAL_CHAT_ID, EXTERNAL_ACTOR_ID, EXTERNAL_MESSAGE_ID):
        match = pattern.fullmatch(raw)
        if match:
            return match.group(1)
    return ""


def is_external_message_id(value: Any, unwrap_edit: bool = True) -> bool:
    """Whether ``value`` is a canonical external-channel message ID (``m_<slug>__<acct8>__<key>``)."""
    raw = unwrap_edit_id(value) if unwrap_edit else str(value or "").strip()
    if not raw or REPLACEMENT_SUFFIX.search(raw):
        return False
    return bool(EXTERNAL_MESSAGE_ID.fullmatch(raw))


def is_owner_direct_message_id(mid: Any, include_edit: bool = True) -> bool:
    """Whether ``mid`` is a direct user-originated message ID from Feishu, web, or an external channel.

    Accepts ``om_...``, ``web-...``, ``m_<slug>__<acct8>__<key>``, and (when ``include_edit`` is True)
    their ``edit-<id>-<stamp>`` wrappers. Rejects replacement cards and Bridge synthetic IDs.
    """
    raw = str(mid or "").strip()
    if not raw:
        return False
    if raw.startswith(EDIT_PREFIX):
        if not include_edit:
            return False
        raw = unwrap_edit_id(raw)
        if not raw:
            return False
    if REPLACEMENT_SUFFIX.search(raw):
        return False
    if FEISHU_MESSAGE_ID.fullmatch(raw):
        return True
    if WEB_MESSAGE_ID.fullmatch(raw):
        return True
    return bool(EXTERNAL_MESSAGE_ID.fullmatch(raw))


def is_feishu_open_id(value: Any) -> bool:
    """Whether ``value`` is a Feishu ``ou_...`` open_id."""
    return bool(FEISHU_OPEN_ID.fullmatch(str(value or "").strip()))


def is_actor_id(value: Any) -> bool:
    """Whether ``value`` is a valid canonical actor ID across Feishu, local web, or external channels."""
    return bool(ACTOR_ID.fullmatch(str(value or "").strip()))


def is_owner_actor_id(actor_id: Any, runtime: Any = None) -> bool:
    """Whether ``actor_id`` identifies the owner across Feishu, local web, or external channels.

    When ``runtime`` is provided, delegates to ``runtime.access.is_owner`` if available, otherwise checks
    ``runtime.owner_open_id`` and ``LOCAL_OWNER_ACTOR``. When ``runtime`` is None (offline record reads
    such as ``core.failure.is_owner_cancel``), accepts canonical actor IDs (``ou_...``, ``u_local_...``,
    ``u_<slug>__...``) while rejecting non-owner role markers such as ``member`` or ``lead``.
    """
    raw = str(actor_id or "").strip()
    if not raw:
        return False
    if runtime is not None:
        access = getattr(runtime, "access", None)
        check = getattr(access, "is_owner", None)
        if callable(check):
            return bool(check(raw))
        owner_id = str(getattr(runtime, "owner_open_id", "") or "").strip()
        if owner_id:
            return raw == owner_id or raw == LOCAL_OWNER_ACTOR
    return bool(ACTOR_ID.fullmatch(raw))
