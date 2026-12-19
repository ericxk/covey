"""The one way to find the topic an operation acts on, whatever its role (core/butler.py Traits): a card's click and a
换配置 (app/topics.py Topics.target and switch_target), an op of the web page (app/web/web_ops.py Ops.topic), the butler's
hand-off to a lead (app/butler/butler_projects.py lead_target) and a switch of a lead (app/binding_switch.py).

``resolve`` checks once what each of them checked on its own: a topic id, its topic.json read, its chat, its role among
the ones the caller takes, a retired topic only where the caller takes that reason, and its Harness's app here. The context
it gives is the one that topic's turns run in: an ordinary topic's by its root message, the butler's and its tracks' by
their topic.json (no root message, app/topics.py topic_target), a lead's by the 专项卡's message when the caller wants its
words in that card's thread (``via_card``), else by the lead's own alias (core/projects.py LEAD_ALIAS_PREFIX), which is no
Feishu message's: a deployment with the web page alone has no card and still reaches its leads.
"""
from __future__ import annotations

import dataclasses
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from covey.core import butler, projects
from covey.core.topics import load_topic, message_topic, move_topic_message

TOPIC_ID = re.compile("[0-9a-f]{16,128}")
WORKERS = (butler.ROLE_TOPIC,)  # Topics a card names (Traits.card_target): no lead, no butler.
PAGE_ROLES = (butler.ROLE_TOPIC, butler.ROLE_LEAD)  # What a page op on a topic's key reaches unless it takes the butler too.
FAMILY = (butler.ROLE_BUTLER, butler.ROLE_TRACK)
LIVE = frozenset({""})  # A topic not retired: the only one most callers act on.


def topic_target(app, chat_id, topic):
    """``app``'s context for the topic whose topic.json is ``topic``, as a message in its thread of ``chat_id``. A topic
    with no root message (a project's lead, the butler's) is entered by its topic.json alone (Submission.rootless_context):
    its root id of '' would give the context of no topic."""
    if not str(topic.get("root_id") or ""):
        return app.submission.rootless_context(app.harness.context, topic)
    return app.submission.event_context(app.harness.context, {"chat_id": chat_id, "message_id": topic["root_id"]})


@dataclass
class Target:
    """A topic found by ``resolve``: its Harness's app (None only for a frozen topic a switch moves off a Harness this
    Bridge no longer runs, ``carrier``), the context its turns run in, its topic.json, its row and, for a lead, its
    project's record ({} for any other)."""

    app: Any
    ctx: Any
    data: dict
    traits: butler.Traits
    project: dict

    @property
    def topic_id(self) -> str:
        return self.ctx.topic_id


def lead_context(app, state, chat, key, record, *, via_card: bool):
    """The context of the lead ``key`` of the project ``record``: by its 专项卡's message with ``via_card`` while that message
    is the lead's (app/project/project_cards.py ``_route``: a reply goes to that card's thread), else by the lead's own alias,
    written only when it names another topic now (the project loop asks every few seconds: not a write each time). A card
    message no alias names the lead's is never entered: a message no topic knows would start a topic of its own
    (core/topics.py ``_place``). None when the alias routes to another topic."""
    message = projects.card_message(record) if via_card else ""
    if message and message_topic(state, chat, message) != key:
        message = ""
    if not message:
        message = projects.LEAD_ALIAS_PREFIX + str(record["id"])
        if message_topic(state, chat, message) != key:
            move_topic_message(state, key, chat, message)
    ctx = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": message})
    return ctx if ctx.topic_id == key else None


def resolve(topics, state_dir, chat, key, *, roles=PAGE_ROLES, retired=LIVE, carrier: bool = False,
            via_card: bool = False, project: str | None = None) -> Target | None:
    """The topic ``key`` of ``chat`` when it is one of ``roles`` (core/butler.py ROLE_*), else None: an id that is no topic's,
    a topic.json that cannot be read or is another chat's, a retired one whose reason is not in ``retired`` ("" for none),
    a Harness with no app here (with ``carrier`` the default app carries the context and ``app`` is None), or a lead that is
    not of ``project`` when one is named or whose context routes elsewhere (``lead_context``)."""
    key, chat = str(key or ""), str(chat or "")
    if not TOPIC_ID.fullmatch(key) or not chat:
        return None
    state = Path(state_dir)
    row = butler.traits_at(state, key, chat)
    if row.role not in roles:
        return None
    kept = projects.topic_project(state, key) if row.role == butler.ROLE_TOPIC else None
    if kept is not None and kept.role == projects.LEAD and projects.lead_topic_id(chat, kept.id) == key:
        return None  # A lead that leads no project now (专项 off, or its project turned into a group): no one's to reach.
    try:
        data = load_topic(state, key)
    except (OSError, ValueError):
        return None
    if data.get("chat_id") != chat or str(data.get("retired") or "") not in retired:
        return None
    app = topics.apps.get(data.get("harness_id"))
    host = app if app is not None or not carrier else (topics.apps.get(topics.default) or next(iter(topics.apps.values()), None))
    if host is None:
        return None
    if row.role != butler.ROLE_LEAD:
        root = str(data.get("root_id") or "")
        owner = message_topic(state, chat, root) if root else ""
        if owner and owner != key:
            return None  # Its root message is another topic's now: entered by it, this key would get that one's context.
        if owner:
            ctx = topic_target(host, chat, data)
            return Target(app, ctx, data, row, {}) if ctx.topic_id == key else None
        # No root message (the butler's and its tracks'), or one no alias names now: by its topic.json, named by its key.
        # A message no topic knows would start a topic of its own (core/topics.py ``_place``).
        if "workdir" in data and not (isinstance(data["workdir"], str) and data["workdir"]):
            # None or "" would be a path of its own (``Path("None")``, the current directory); one not written is a KeyError.
            topics.runtime.log(f"topic={key[-8:]} has no usable context: workdir {type(data['workdir']).__name__}")
            return None
        try:
            ctx = host.submission.rootless_context(host.harness.context, {**data, "topic_id": key})
        except (KeyError, ValueError) as exc:  # A topic.json without its workdir or workspace: no context to give.
            topics.runtime.log(f"topic={key[-8:]} has no usable context: {type(exc).__name__}")
            return None
        return Target(app, dataclasses.replace(ctx, topic_id=key), data, row, {})
    record = projects.lead_record(state, key, chat)
    if not record or record.get("chat_id") != chat or (project is not None and record.get("id") != project):
        return None
    ctx = lead_context(host, state, chat, key, record, via_card=via_card)
    return Target(app, ctx, data, row, record) if ctx is not None else None
