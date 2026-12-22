"""代发: a message a topic drafted, sent as the owner by the 代答 sender once the owner confirmed it on its card
(docs/proxy.md 代发). A topic that has to tell someone something as the owner otherwise has no way: lark-cli as the
owner may lack im:message.send_as_user, the bot may not see the person, and the text ends in a file the owner forwards
by hand. The 代答 sender sends as the owner; it took only a 代答 batch.

A topic puts ``send_as_owner`` into its checkpoint (core/owner_send.py ``drafts``; the rule each turn reads,
``turn_note``). Once its runner exited and the turn ended well with an authorized reply (rule 5), the Bridge
(``collect``) finds the recipient with the owner's login (``resolve``: e-mail, open_id of the owner's app, a name,
or a chat) and sends the 代发草稿 card in the topic's thread (cards/owner_send.py), and a line at the chat's top level
pointing to it. Only the owner's click sends (app/access.py, through the caller): 发送 sends what the card's box holds,
the owner may have changed it; 不发 drops it; a name that found several people offers each to choose; 先问一句 (``ask``)
takes the owner's question about the draft to its topic and leaves the draft as it is. The click only
decides, under the record's lock (records, no Feishu: rule 1), and the send runs after the acknowledgement (``send``):
under Proxy.web_lock (one run of the send tool at a time, with 代答's sends and its QR login), through the sender of
the ``proxy_sender`` hook (ProxySend.web_send) with the draft standing in for a 代答 contact and batch, so its key is
the same for the same text (a send tried again is the tool's record answering). Certainly not sent: the card says why
and offers 重新发送; may have been sent: read back as the owner, else ``uncertain``, never sent again (rules 1 and 6).
Each outcome is drawn on the card and said in a line in the topic; the topic's later turns read it (``turn_note``), with
the drafts still waiting on their cards.

A topic does not pile up cards the owner has to clear (T825): a draft of an id the topic drafted before supersedes the
older one still waiting; once its card is out, a draft to the same person or chat supersedes the topic's older ones
waiting from other turns (not the ones this turn wrote again); an entry {"id", "withdraw": true} takes one back
(``withdraw``: declined, its card says the topic took it back); and a draft a later turn copied as it was (same id, same
text) while that one waits, is being or was sent, gets no second card.

Off without a sender (``enabled``: proxy_send.available) or with COVEY_OWNER_SEND=0: no rule in the turns, a draft in
a checkpoint gets one line in the topic saying it cannot be sent here. Not in a 代答 topic, nor the butler's private
chat. Records: <state>/owner-send/ (core/owner_send.py), written by the Bridge alone.
"""
from __future__ import annotations

import dataclasses
import functools
import re
import threading
import time
from pathlib import Path

from covey.app.access import top_level_allowed
from covey.app.answers import ask_id, ask_title
from covey.app.card_actions import form_fields
from covey.app.card_lanes import after_ack
from covey.app.channels.plain_presenter import (
    PlainPresenter,
    external_source_heading,
    is_external_channel,
    is_isolated_external,
    private_owner_chat,
    render_owner_send_draft,
    resolve_plain_channel,
)
from covey.app.form_cards import replace_form_card
from covey.app.proxy.proxy_commands import chat_info, search_groups, search_people
from covey.app.proxy.proxy_send import PLUGIN_LOGIN_HINT, PluginSearchError, available
from covey.cards.owner_send import (ASK, ASK_FIELD, ASK_LABEL, DROP, PICK, PICKS, SEND, TEXT_FIELD, editable,
                                    owner_send_card, top_card)
from covey.core import owner_send as records
from covey.core import agent_command, turn_source
from covey.core.butler import is_butler_topic
from covey.core.checkpoint import read_checkpoint
from covey.core.jobs import context_for_job, find_job_record
from covey.core.locks import resource_lock
from covey.core.message_ref import is_feishu_message_id
from covey.core.spoken import said
from covey.core.text import cut
from covey.core.topics import proxy_topic, remember_topic_message, topic_label
from covey.feishu.messenger import CardWriteOp, deliver_card
from covey.feishu.transport import last_failure

ENDED_WELL = ("done", "waiting_user")
WEB_WAIT = 120  # Seconds a confirmed send waits for the send tool (a 代答 send or its QR login holding it).
NOT_SENT = ("validation", "unsupported", "auth", "failed", "launch")
OWNER_ONLY = "⚠️ 仅机器人的使用者可以发送或放弃代发草稿。"
CHANGED = "⚠️ 卡片刚更新过，草稿已经换了，这次点击没有执行。请看卡上现在的内容再点。"
EMPTY = "⚠️ 正文是空的，没有发送。"
TOO_LONG = f"⚠️ 正文超过 {records.TEXT_LIMIT} 字，没有发送。"
OFF = "⚠️ 这一轮写了以你的身份发消息的草稿，但这个部署没有配置代答发送器，没有发。"
BLANK = "⚠️ 正文里还有没填的占位符（{shown}），没有发送。请在框里改掉再点发送。"
BLANK_FIXED = "⚠️ 正文里还有没填的占位符（{shown}），没有发送；这条在卡上不能改，请在话题里说，让它重写草稿。"
# 先问一句 (T604 #13): what the topic's model reads (``ask_message``), and the lines the topic gets when nothing was asked.
ASK_START = ("用户看了你起草的代发消息，先问一句。还没发出：草稿卡还开着，等他确认。这一轮只回答他问的；"
             "他要你改，就在检查点里用同一个 id 重写这条草稿。")
ASK_EMPTY = f"⚠️ 先问一句没有问：先在代发草稿卡上“{ASK_LABEL}”那一行写上你想问的，再点“{ASK_LABEL}”。"
ASK_GONE = "⚠️ 先问一句没有问：写这条草稿的话题找不到了（换了 Harness 或已关闭），可以直接在话题里说。"
WITHDRAWN = "话题撤回了这条草稿"
WITHDRAWN_NOTICE = "话题撤回了这条草稿，不发了。"
REPEATS = ("drafted", "unsent", "sending", "sent", "uncertain")  # An older draft of the same id and text: no second card.
TOP_SETTLED = frozenset({
    "sent", "unsent", "uncertain", "declined", "superseded", "choose", "drafted", "unresolved",
})  # States repainted on the top card (excluding transient ``sending``).
WEB_ACTIONS = ("send", "drop", "pick", "ask")
WEB_SETTLED_REASONS = {
    "sending": "这条草稿正在发送中，请勿重复操作",
    "sent": "这条草稿已经发出了",
    "uncertain": "这条草稿可能已发出但没能确认，不会自动重发，请到会话里看一眼",
    "declined": "这条草稿已经作废，不再发送",
    "superseded": "这条草稿已被话题的新草稿替换",
}


def enabled(state_dir=None) -> bool:
    """配置了代答发送器（v1 代答插件或传统 proxy_sender 扩展）时默认开启代发。"""
    return available(state_dir)


def allowed(job, ctx, access=None) -> str:
    """'' when ``job``'s turn may offer 代发 drafts (WAVE12 C2), else why not, one word for the log; the one test of
    ``turn_note`` (the rule a turn is told) and ``collect`` (the drafts of its checkpoint), so no turn is told a rule
    it may not use. Not when:
    - ``source``: its 轮次来源 drafts none (core/turn_source.py ``owner_send``: a 协作 ask, a lead's wake-up, a lead's answer
      for the owner, 话题转交管家, a kind this release does not know);
    - ``not-his``: a stamped turn whose words are not the owner's level (a lead's work for a topic, the butler's hand-on of
      no message of his, a 协作 reply; core/turn_source.py ``level``): RT-2, the words an agent sent cannot draft in his name;
    - ``proxy-topic`` (a 代答 topic), ``main-thread`` (the butler's family, its lead topics too);
    - ``not-owner``: the message that started the turn is someone else's (app/access.py ``owner_turn`` of its sender: a
      group member's, in a topic of his own), when ``access`` is given; a turn that kept no sender (a hand-on, a
      continuation, an older record) is judged by its source above, as before.
    A turn of no source (the owner's message, an older release's hand-on or continuation) is judged by the rest, as before."""
    chat = str(getattr(job, "chat_id", "") or (job.get("chat_id") if isinstance(job, dict) else "") or "")
    topic = str(getattr(job, "topic_id", "") or (job.get("topic_id") if isinstance(job, dict) else "")
                or getattr(ctx, "topic_id", "") or "")
    if not turn_source.behavior(job).owner_send:
        return "source"
    if (turn_source.of(job) is not None
            and turn_source.level(job) != turn_source.LEVEL_OWNER
            and turn_source.kind(job) not in turn_source.OWNER_SEND_AGENT_KINDS):
        return "not-his"
    if proxy_topic(ctx):
        return "proxy-topic"
    if topic and is_butler_topic(topic, chat):
        return "main-thread"
    sender = str(getattr(job, "sender_id", "") or (job.get("sender_id") if isinstance(job, dict) else "") or "")
    if access is not None and sender:
        try:
            if not access.owner_turn(chat, sender):
                return "not-owner"
        except Exception:  # noqa: BLE001 - not known to be his
            return "not-owner"
    return ""


# 命中日常发消息说法或存在待确认草稿时，在 turn_note 里补全完整的 send_as_owner 字段说明；
# 未命中时仍由 SHORT_RULE 常驻（经 Runs._system_notes 或 turn_note(system=False)）。
TRIGGER = re.compile(
    r"发给|发送给|通知|转告|转达|同步给|同步一下|私聊|私信|联系|提醒|问一下|问问|催一下|催催|"
    r"告诉.{0,8}(?:同事|他|她|一声|一下|群)|跟.{1,10}(?:说|同步|讲|沟通|确认|打个招呼)|"
    r"和.{1,10}(?:说一声|说一下|同步|沟通)|群里|发到.{0,12}群|在.{0,12}群.{0,6}(?:发|说|通知|同步|问)|"
    r"发消息|发条|发一条|发个消息|发句话|发封|发邮件|代发|以.{0,4}身份|send_as_owner"
)


def triggered(job) -> bool:
    """Whether ``job``'s words (the owner's, and the message the turn reads) ask to tell someone something (``TRIGGER``)."""
    return bool(TRIGGER.search(f"{getattr(job, 'prompt_text', '') or ''}\n{getattr(job, 'user_text', '') or ''}"))


def short_rule(ctx, job, access=None) -> str:
    """Permanent 1–2 sentence owner-send rule injected into system rules for every turn allowed to draft."""
    try:
        topic = str(getattr(job, "topic_id", "") or getattr(ctx, "topic_id", "") or "")
        if not enabled(ctx.state_dir) or not topic or allowed(job, ctx, access):
            return ""
        return records.SHORT_RULE
    except Exception:  # noqa: BLE001 - a turn never fails for its note
        return ""


def turn_note(ctx, job, access=None, *, system: bool = False) -> str:
    """What a topic's turn is told at its message's tail while 代发 is on: the full rule with open drafts when there
    is one or the turn's words match ``TRIGGER``; otherwise the short rule unless ``system`` already carries it; plus
    recent ended outcomes (core/owner_send.py turn_lines). '' when off or disallowed."""
    try:
        topic = str(getattr(job, "topic_id", "") or getattr(ctx, "topic_id", "") or "")
        if not enabled(ctx.state_dir) or not topic or allowed(job, ctx, access):
            return ""
        waiting = records.open_lines(ctx.state_dir, topic)
        lines = records.turn_lines(ctx.state_dir, topic)
        if waiting or triggered(job):
            rule = records.RULE + ("\n" + records.OPEN_HEAD + "\n" + "\n".join(waiting) if waiting else "")
        else:
            rule = "" if system else records.SHORT_RULE
        ended = "之前的代发草稿：\n" + "\n".join(lines) if lines else ""
        text = "\n".join(part for part in (rule, ended) if part)
        return "\n\n" + text if text else ""
    except Exception:  # noqa: BLE001 - a turn never fails for its note
        return ""


def untaken(ctx, job, prior):
    """``prior``, the earlier checkpoint a turn is shown (app/turns/runs.py _checkpoint_note), without the ``send_as_owner``
    entries the Bridge took in already (a record of that id in the topic): where they stand is in ``turn_note``, and a
    turn that copies them back as they were only makes a card it never meant (T825). Those never taken in (their turn
    failed) stay. ``prior`` itself when there is nothing to leave out; never raises. Read only: a task runner calls it."""
    try:
        topic = str(getattr(job, "topic_id", "") or getattr(ctx, "topic_id", "") or "")
        nested = isinstance(prior, dict) and isinstance(prior.get("checkpoint"), dict)
        checkpoint = prior.get("checkpoint") if nested else prior
        entries = checkpoint.get(records.FIELD) if isinstance(checkpoint, dict) else None
        if not topic or not isinstance(entries, list) or not entries:
            return prior
        taken = {record.get("ref") for record in records.topic_records(ctx.state_dir, topic)}
        left = [entry for entry in entries if not (isinstance(entry, dict) and str(entry.get("id") or "").strip()
                                                   and " ".join(str(entry["id"]).split())[:records.REF_CHARS] in taken)]
        if len(left) == len(entries):
            return prior
        checkpoint = {k: v for k, v in checkpoint.items() if k != records.FIELD} | ({records.FIELD: left} if left else {})
        return {**prior, "checkpoint": checkpoint} if nested else checkpoint
    except Exception:  # noqa: BLE001 - the note goes on as it was
        return prior


def ask_message(record, words) -> str:
    """What the topic's model reads for a 先问一句 on draft ``record``: what it is (not a decision on the draft), which
    draft (its id and whom it is for; not its text, which may hold a key), and the owner's ``words``."""
    who = record.get("to_label") or (record.get("to") or {}).get("name") or "对方"
    return f"{ASK_START}\n草稿 {record.get('ref') or ''}，发给 {who}。\n他问：\n{words}"


def person(candidate) -> dict:
    """A proxy_commands ``person`` as the recipient a record keeps."""
    return {"kind": "p2p", "open_id": candidate["target"], "chat_id": candidate.get("chat_id") or "",
            "name": candidate.get("name") or "", "department": "" if candidate.get("detail") == "人" else candidate.get("detail") or "",
            "email": candidate.get("email") or ""}


def _first_str(mapping: dict, *keys: str) -> str:
    """First non-empty stripped string value among ordered schema keys on an external boundary payload."""
    for key in keys:
        value = str(mapping.get(key) or "").strip()
        if value:
            return value
    return ""


def _group_from_cli(candidate) -> dict:
    """A proxy_commands ``group`` as the recipient a record keeps."""
    members = candidate.get("members")
    detail = f"{members} 人" if isinstance(members, int) and not isinstance(members, bool) and members > 0 else ""
    return {"kind": "group", "open_id": "", "chat_id": _first_str(candidate, "chat_id", "target"),
            "name": str(candidate.get("name") or ""), "department": detail, "email": ""}


def _split_platform_ids(raw_primary: str, raw_secondary: str, raw_open: str, *, open_prefix: str) -> tuple[str, str]:
    """Keep both numeric/primary ID and open ID (e.g. ``ou_`` / ``oc_``) without discarding either."""
    candidates = [v for v in (raw_primary, raw_secondary, raw_open) if v]
    open_id = raw_open
    if not open_id:
        for val in candidates:
            if val.startswith(open_prefix):
                open_id = val
                break
    numeric_id = next((val for val in candidates if val.isdigit()), "")
    primary_id = numeric_id or raw_primary or raw_secondary or open_id
    return primary_id, open_id


def _prefer_send_id(recipient: dict, primary_key: str, open_key: str) -> str:
    """Prefer a pure numeric ID when calling a plugin sender; fall back to the open ID otherwise."""
    primary = str(recipient.get(primary_key) or "").strip()
    fallback = str(recipient.get(open_key) or "").strip()
    if primary.isdigit():
        return primary
    if fallback.isdigit():
        return fallback
    return primary or fallback


def _plugin_person(row: dict) -> dict | None:
    """Normalize one ``im.contacts_search`` / ``im.search`` contact row into an owner-send recipient."""
    if str(row.get("kind") or "").strip().lower() == "bot":
        return None
    user_id, open_id = _split_platform_ids(
        str(row.get("user_id") or "").strip(),
        str(row.get("contact_id") or "").strip(),
        str(row.get("open_id") or "").strip(),
        open_prefix="ou_",
    )
    if not open_id and not user_id:
        return None
    name = str(row.get("name") or "").strip()
    subtitle = str(row.get("subtitle") or "").strip()
    email = str(row.get("email") or "").strip()
    department = str(row.get("department") or "").strip()
    if not email and "@" in subtitle and " " not in subtitle:
        email = subtitle
    elif not department and subtitle and subtitle != email:
        department = subtitle
    chat_id, open_chat_id = _split_platform_ids(
        str(row.get("chat_id") or "").strip(),
        str(row.get("existing_chat_id") or "").strip(),
        str(row.get("open_chat_id") or "").strip(),
        open_prefix="oc_",
    )
    return {
        "kind": "p2p",
        "open_id": open_id,
        "user_id": user_id,
        "chat_id": chat_id,
        **({"open_chat_id": open_chat_id} if open_chat_id else {}),
        "name": name,
        "department": department,
        "email": email,
    }


def _plugin_group(row: dict) -> dict | None:
    """Normalize one ``im.chats_search`` / ``im.search`` chat row into a group owner-send recipient."""
    chat_type = (_first_str(row, "chat_type", "kind") or "group").lower()
    if chat_type == "p2p":
        return None
    chat_id, open_chat_id = _split_platform_ids(
        str(row.get("chat_id") or "").strip(),
        "",
        str(row.get("open_chat_id") or "").strip(),
        open_prefix="oc_",
    )
    name = _first_str(row, "title", "name")
    if not chat_id:
        return None
    parts: list[str] = []
    count = row.get("member_count")
    if isinstance(count, int) and not isinstance(count, bool) and count > 0:
        parts.append(f"{count} 人")
    subtitle = _first_str(row, "subtitle", "description")
    if subtitle:
        parts.append(subtitle)
    return {
        "kind": "group",
        "open_id": "",
        "chat_id": chat_id,
        **({"open_chat_id": open_chat_id} if open_chat_id else {}),
        "name": name,
        "department": " · ".join(parts),
        "email": "",
    }


def _resolve_via_plugin(searcher, ctx, to) -> tuple[dict, list, str, bool]:
    """Resolve ``to`` through an enabled v1 plugin's standard IM search RPCs, returning ``(recipient, candidates, reason, auth_blocked)``."""
    if to.get("chat_id"):
        cid = str(to["chat_id"]).strip()
        try:
            info = searcher.chat_info(ctx, cid)
        except PluginSearchError as exc:
            if exc.auth:
                return {}, [], str(exc), True
            return {}, [], f"查不到会话 {cid}（{cut(str(exc), 80)}），请改写群名或对方姓名", False
        if not info:
            return {}, [], f"查不到会话 {cid}，请改写群名或对方姓名", False
        raw_type = _first_str(info, "chat_type", "chat_mode").lower()
        if raw_type == "p2p":
            kind = "p2p"
        elif raw_type:
            kind = "group"
        else:
            kind = "group" if records.target_group(to) else "p2p"
        chat_id, open_chat_id = _split_platform_ids(
            str(info.get("chat_id") or "").strip(),
            cid,
            str(info.get("open_chat_id") or "").strip(),
            open_prefix="oc_",
        )
        return {
            "kind": kind,
            "open_id": "",
            "chat_id": chat_id or cid,
            **({"open_chat_id": open_chat_id} if open_chat_id else {}),
            "name": _first_str(info, "title", "name"),
            "department": "",
            "email": "",
        }, [], "", False

    group_query = records.target_group(to)
    if group_query:
        try:
            raw_chats = searcher.search_chats(ctx, group_query, limit=PICKS * 2)
        except PluginSearchError as exc:
            return {}, [], str(exc), bool(exc.auth)
        found = [g for g in (_plugin_group(row) for row in raw_chats) if g]
        exact = [g for g in found if g["name"] == group_query]
        pool = exact or found
        if len(pool) == 1:
            return pool[0], [], "", False
        if len(pool) > 1:
            return {}, pool[:PICKS], "", False
        return {}, [], f"按群名“{group_query}”没查到群", False

    tried: list[str] = []
    for kind in ("email", "open_id", "name"):
        query = to.get(kind)
        if not query:
            continue
        try:
            raw_people = searcher.search_contacts(ctx, query, limit=PICKS * 2)
        except PluginSearchError as exc:
            if exc.auth:
                return {}, [], str(exc), True
            tried.append(f"按{kind}查失败：{cut(str(exc), 60)}")
            continue
        found = [p for p in (_plugin_person(row) for row in raw_people) if p]
        if kind == "email":
            with_email = [p for p in found if p.get("email")]
            if with_email:
                found = [p for p in with_email if p["email"].lower() == query.lower()]
        elif kind == "open_id":
            with_oid = [p for p in found if p.get("open_id")]
            if with_oid:
                found = [p for p in with_oid if p["open_id"] == query]
        elif kind == "name":
            exact = [p for p in found if p["name"] == query]
            found = exact or found
        if len(found) == 1:
            return found[0], [], "", False
        if len(found) > 1:
            return {}, found[:PICKS], "", False
        if kind == "name":
            # 若模型把群名写进 name 且按人未查到，兜底查一次群名避免误判找不到。
            try:
                raw_groups = searcher.search_chats(ctx, query, limit=PICKS * 2)
            except PluginSearchError as exc:
                if exc.auth:
                    return {}, [], str(exc), True
                raw_groups = []
            groups = [g for g in (_plugin_group(row) for row in raw_groups) if g]
            exact_groups = [g for g in groups if g["name"] == query]
            gpool = exact_groups or groups
            if len(gpool) == 1:
                return gpool[0], [], "", False
            if len(gpool) > 1:
                return {}, gpool[:PICKS], "", False
        tried.append(f"按{kind}没查到")
    return {}, [], "；".join(tried) or "没有收件人", False


def resolve(profile, to, *, searcher=None, ctx=None, is_plugin: bool = False) -> tuple[dict, list, str]:
    """(recipient, candidates, why neither) of a draft's ``to``: prefers enabled v1 plugin search RPCs when
    ``searcher`` and ``ctx`` are available, falling back to legacy ``profile`` (COVEY_PROXY_PROFILE) otherwise."""
    if searcher is not None and ctx is not None and searcher.can_search(ctx):
        return _resolve_via_plugin(searcher, ctx, to)[:3]
    if not profile:
        if is_plugin:
            return {}, [], f"插件尚未就绪或未登录，{PLUGIN_LOGIN_HINT}"
        return {}, [], "没有配置用户本人身份的 lark-cli profile（COVEY_PROXY_PROFILE）"
    if to.get("chat_id"):
        try:
            chat = chat_info(profile, to["chat_id"])
        except RuntimeError as exc:
            return {}, [], f"查不到会话 {to['chat_id']}：{cut(str(exc), 80)}"
        if not chat:
            return {}, [], f"查不到会话 {to['chat_id']}"
        return {"kind": "group" if chat.get("chat_mode") == "group" else "p2p", "chat_id": to["chat_id"],
                "name": chat.get("name") or ""}, [], ""
    group_query = records.target_group(to)
    if group_query:
        try:
            found = [_group_from_cli(c) for c in search_groups(profile, group_query)]
        except RuntimeError as exc:
            return {}, [], f"按群名查失败：{cut(str(exc), 60)}"
        exact = [g for g in found if g["name"] == group_query]
        pool = exact or found
        if len(pool) == 1:
            return pool[0], [], ""
        if len(pool) > 1:
            return {}, pool[:PICKS], ""
        return {}, [], f"按群名“{group_query}”没查到群"
    tried = []
    for kind in ("email", "open_id", "name"):
        query = to.get(kind)
        if not query:
            continue
        try:
            found = [person(c) for c in search_people(profile, query)]
        except RuntimeError as exc:
            tried.append(f"按{kind}查失败：{cut(str(exc), 60)}")
            continue
        if kind == "email":
            found = [p for p in found if p["email"].lower() == query.lower()]
        elif kind == "name":
            found = [p for p in found if p["name"] == query] or found
        if len(found) == 1:
            return found[0], [], ""
        if len(found) > 1:
            return {}, found[:PICKS], ""
        tried.append(f"按{kind}没查到")
    return {}, [], "；".join(tried) or "没有收件人"


class OwnerSend:
    """Proxy's ``owner_send``: drafts in, cards out, clicks, sends."""

    def __init__(self, proxy) -> None:
        self.proxy = proxy
        self.on_change = None  # Optional callback(topic_id) when a draft is created or changes (e.g. WebSync).

    def _notify_change(self, topic_id) -> None:
        hook = self.on_change
        if not topic_id or hook is None:
            return
        try:
            hook(str(topic_id))
        except Exception as exc:  # noqa: BLE001 - web sync notification must not disrupt draft handling
            self.proxy.runtime.log(f"owner send on_change failed topic={str(topic_id)[-8:]}: {type(exc).__name__}")

    @staticmethod
    def lock(ctx, draft_id):
        return resource_lock("owner-send", records.path(ctx.state_dir, draft_id))

    # Drafts in ----------------------------------------------------------------------------------------------

    def collect(self, job, ctx) -> None:
        """The drafts of ``job``'s finished turn, each opened (``open``), as the module says. Never raises."""
        try:
            record = find_job_record(ctx.state_dir, str(getattr(job, "message_id", "") or ""))
            path = str((record or {}).get("checkpoint_path") or "")
            checkpoint = read_checkpoint(Path(path)) if path else {}
            drafts, withdrawn = records.drafts(checkpoint), records.withdrawals(checkpoint)
            if not drafts and not withdrawn:
                return
            jctx = context_for_job(ctx, job)
            reason = ("not-finished" if record.get("status") not in ENDED_WELL
                      else "not-authorized" if not record.get("verified_reply_authorized")
                      else allowed(record, jctx, getattr(self.proxy.runtime, "access", None)))
            if reason:
                self.proxy.runtime.log(f"owner send ignored reason={reason} job=#{record.get('job_id')}")
                return
            if not enabled(jctx.state_dir):
                target_chat = str(record.get("chat_id") or "")
                reply_to = jctx.reply_to_message_id
                if is_isolated_external(self.proxy.runtime, record, jctx):
                    target_chat = private_owner_chat(self.proxy.runtime)
                    reply_to = ""
                elif not self.proxy.runtime.access.feishu_deliverable(target_chat):
                    target_chat = ""  # A chat no Feishu message goes to (the web page's alone, another channel's): nothing said.
                if target_chat:
                    self.proxy.messenger.send_message(jctx.profile, target_chat, OFF,
                                                      self.proxy.voice.key("owner-send-off", record.get("key") or ""),
                                                      voice=self.proxy.voice, reply_to_message_id=reply_to)
                return
            for ref in withdrawn:
                self.withdraw(jctx, record, ref)
            kept = {draft["ref"] for draft in drafts}
            for draft in drafts:
                self.open(jctx, record, draft, kept)
        except Exception as exc:  # noqa: BLE001 - the turn's ending goes on; the checkpoint keeps the drafts
            self.proxy.runtime.log(f"owner send collect failed job=#{getattr(job, 'job_id', '?')}: {type(exc).__name__}: {str(exc)[:200]}")

    def withdraw(self, ctx, job_record, ref) -> None:
        """The topic's drafts of id ``ref`` still waiting for the owner (records.OPEN), taken back: declined, the card
        redrawn saying the topic took it back. Not this turn's own (it cannot draft and take back one id at once)."""
        topic = str(job_record.get("topic_id") or "")
        for older in records.topic_records(ctx.state_dir, topic):
            if older.get("ref") != ref or older.get("status") not in records.OPEN or older.get("job_key") == job_record.get("key"):
                continue
            failed = None
            with self.lock(ctx, older["id"]):
                moved = records.move(ctx.state_dir, older, "declined", reason=WITHDRAWN)
                if moved and moved.get("message_id"):
                    if not self.publish(ctx, moved, {"state": "declined", "notice": WITHDRAWN_NOTICE,
                                                     **({"hide": True} if (moved.get("view") or {}).get("hide") else {})}):
                        failed = (last_failure(), self.proxy.messenger.last_outcome())
            self.proxy.runtime.log(f"owner send withdrawn draft={older['id'][:8]} job=#{job_record.get('job_id')} "
                                   f"{'ok' if moved else 'stale'}")
            if moved:
                self.notify_not_updated(ctx, moved, failed, where="话题已撤回这条草稿，不会发出，只是卡面没刷新")
                self.refresh_top(ctx, moved, "declined")
                self._notify_change(moved.get("topic_id"))

    def supersede(self, ctx, record, older, reason) -> None:
        """``older``, still waiting for the owner, superseded by ``record``: its card redrawn."""
        failed = None
        with self.lock(ctx, older["id"]):
            moved = records.move(ctx.state_dir, older, "superseded", reason=reason, superseded_by=record["id"])
            if moved and moved.get("message_id"):
                if not self.publish(ctx, moved, {"state": "superseded",
                                                 **({"hide": True} if (moved.get("view") or {}).get("hide") else {})}):
                    failed = (last_failure(), self.proxy.messenger.last_outcome())
        if moved:
            self.proxy.runtime.log(f"owner send superseded draft={older['id'][:8]} by={record['id'][:8]}")
            self.notify_not_updated(ctx, moved, failed, where="这条草稿已被新草稿替换，只是旧卡面没刷新")
            self.refresh_top(ctx, moved, "superseded")
            self._notify_change(moved.get("topic_id"))

    @staticmethod
    def repeated(state_dir, topic, job_key, draft) -> dict:
        """The topic's older draft (another turn's) that ``draft`` repeats as it was, same id and same text, while it waits,
        is being or was sent (REPEATS): a later turn that copied it gets no second card. {} for none."""
        text = records.digest(draft["text"])
        return next((older for older in records.topic_records(state_dir, topic)
                     if older.get("ref") == draft["ref"] and older.get("job_key") != job_key and not draft["problem"]
                     and older.get("status") in REPEATS and records.digest(older.get("text")) == text), {})

    def _plugin_problem_hint(self, ctx, settings) -> tuple[str, bool]:
        """Return ``(message, is_auth)`` when an enabled v1 proxy plugin is not logged in or unhealthy, else ``('', False)``."""
        web = self.proxy.web
        if not hasattr(web, "is_plugin_sender") or not web.is_plugin_sender(ctx.state_dir):
            return "", False
        problems = [str(p).strip() for p in (web.problems(ctx, settings) or ()) if str(p).strip()]
        if not problems:
            return "", False
        first = problems[0]
        is_auth = "登录" in first or "扫码" in first
        if is_auth and "重新发送" not in first:
            first = f"{first}，再点“重新发送”"
        return first, is_auth

    def _resolve_target(self, ctx, settings, to) -> tuple[dict, list, str, bool]:
        web = self.proxy.web
        is_plugin = bool(hasattr(web, "is_plugin_sender") and web.is_plugin_sender(ctx.state_dir))
        searcher = web.plugin_searcher(ctx.state_dir) if is_plugin and hasattr(web, "plugin_searcher") else None
        if searcher is not None and searcher.can_search(ctx):
            return _resolve_via_plugin(searcher, ctx, to)
        recipient, candidates, reason = resolve(
            settings.get("user_profile", ""), to, searcher=searcher, ctx=ctx, is_plugin=is_plugin,
        )
        auth_blocked = bool(
            not recipient and not candidates and reason
            and ("登录" in reason or "扫码" in reason or (is_plugin and "尚未就绪" in reason))
        )
        return recipient, candidates, reason, auth_blocked

    def open(self, ctx, job_record, draft, kept=frozenset()) -> None:
        """One draft: its record (once: a turn read twice drafts once; none when it repeats a waiting or sent one,
        ``repeated``), the topic's older open draft of the same id superseded, the recipient looked up, the card sent in
        the topic's thread and a line at the top level; then the topic's older drafts to the same recipient from other
        turns superseded, but those of an id this turn wrote again (``kept``)."""
        state_dir = ctx.state_dir
        draft_id = records.record_id(str(job_record.get("key") or ""), draft["ref"])
        topic = str(job_record.get("topic_id") or "")
        with self.lock(ctx, draft_id):
            if records.read(state_dir, draft_id):
                return
        same = self.repeated(state_dir, topic, job_record.get("key"), draft)
        if same:
            self.proxy.runtime.log(f"owner send repeated draft={draft_id[:8]} as={same['id'][:8]} status={same.get('status')} "
                                   f"job=#{job_record.get('job_id')}: no second card")
            return
        with self.lock(ctx, draft_id):
            if records.read(state_dir, draft_id):
                return
            now = time.time()
            short_id = records.next_short_id(state_dir)
            ch_fields = {
                name: str(job_record.get(name) or "")
                for name in ("reply_channel", "reply_account", "reply_chat_id", "reply_peer_id")
                if job_record.get(name)
            }
            draft_source = turn_source.draft_source_label(job_record)
            record = {"id": draft_id, "short_id": short_id, "ref": draft["ref"], "status": "drafted",
                      "job_key": job_record.get("key"), "job_id": job_record.get("job_id"),
                      "topic_id": topic, "chat_id": str(job_record.get("chat_id") or ""),
                      "reply_to": ctx.reply_to_message_id, "to": draft["to"], "text": draft["text"], "why": draft["why"],
                      "topic_label": topic_label(Path(state_dir), topic) if topic else "", "created_at": now,
                      "updated_at": now, "history": [["drafted", now, ""]], **ch_fields,
                      **({"draft_source": draft_source} if draft_source else {}),
                      # A page's turn on a 直答话题 opened outside (data contract v106): 先问一句 goes on the way that turn went.
                      **({agent_command.WEB_REPLY: agent_command.web_reply(job_record)} if agent_command.web_reply(job_record) else {})}
            records.write(state_dir, record)
        record = records.read(state_dir, draft_id)
        for older in records.topic_records(state_dir, topic):
            if older["id"] != draft_id and older.get("ref") == draft["ref"] and older.get("status") in records.OPEN:
                self.supersede(ctx, record, older, "话题出了同一 id 的新草稿")
        settings = self.proxy.settings(ctx)
        plugin_hint, _plugin_auth = self._plugin_problem_hint(ctx, settings)
        auth_blocked = False
        if draft["problem"]:
            recipient, candidates, reason = {}, [], draft["problem"]
        else:
            recipient, candidates, reason, auth_blocked = self._resolve_target(ctx, settings, draft["to"])
        if recipient:
            state = "drafted"
        elif candidates:
            state = "choose"
        elif not draft["problem"] and (auth_blocked or plugin_hint):
            # 插件未登录/过期导致暂时查不到收件人时，草稿仍保存为 unsent，方便扫码后直接点「重新发送」。
            state = "unsent"
            reason = plugin_hint or reason
        else:
            state = "unresolved"
        isolated = is_isolated_external(self.proxy.runtime, job_record, ctx)
        owner_chat = private_owner_chat(self.proxy.runtime) if isolated else ""
        plain_route = None if isolated else resolve_plain_channel(self.proxy.runtime, job_record, ctx)
        use_plain = (not isolated) and (plain_route is not None or bool(is_external_channel(job_record, ctx)))
        private_web_only = not owner_chat and not use_plain and (
            isolated or not self.proxy.runtime.access.feishu_deliverable(str(job_record.get("chat_id") or "")))
        fallback_label = str(recipient.get("name") or "").strip()
        if not fallback_label:
            fallback_label = records.target_group(draft["to"]) or str(draft["to"].get("name") or "").strip()
        with self.lock(ctx, draft_id):
            record = {**records.read(state_dir, draft_id), "recipient": recipient, "candidates": candidates,
                      "reason": reason, "to_label": fallback_label}
            if isolated:
                record["topic_label"] = external_source_heading(state_dir, topic)
                if owner_chat:
                    record["delivery_chat_id"] = owner_chat
                    record["reply_to"] = ""
            if state == "unresolved":
                record = records.move(state_dir, record, "declined", reason=reason, recipient={}, candidates=[],
                                      to_label=record["to_label"]) or record
            elif state == "unsent":
                record = records.move(state_dir, record, "unsent", reason=reason, recipient={}, candidates=[],
                                      to_label=record["to_label"]) or record
            else:
                records.write(state_dir, record)
            view: dict = {"state": state}
            if plugin_hint and state in ("drafted", "choose"):
                view["auth_notice"] = plugin_hint
            if use_plain or private_web_only:
                records.write(state_dir, {**record, "view": view})
                card_id = ""
                message_id = ""
            else:
                send_chat = owner_chat or record["chat_id"]
                send_reply_to = "" if owner_chat else record["reply_to"]
                card_id = deliver_card(self.proxy.messenger, CardWriteOp.CREATE, ctx.profile,
                                       card=owner_send_card(record, view)).card_id
                if not card_id:
                    # Refused, maybe by Feishu's audit of what the text holds: once more without the text.
                    view = {**view, "hide": True}
                    card_id = deliver_card(self.proxy.messenger, CardWriteOp.CREATE, ctx.profile,
                                           card=owner_send_card(record, view)).card_id
                if not card_id:
                    self.proxy.runtime.log(f"owner send card not created draft={draft_id[:8]}")
                    if state in ("drafted", "choose", "unsent"):
                        records.write(state_dir, {**record, "view": view})
                    message_id = ""
                else:
                    record = {**record, "card_id": card_id, "sequence": 0, "view": view}
                    records.write(state_dir, record)
                    message_id = deliver_card(
                        self.proxy.messenger, CardWriteOp.SEND, ctx.profile,
                        chat_id=send_chat, card_id=card_id,
                        key=self.proxy.voice.key("owner-send", draft_id), voice=self.proxy.voice,
                        reply_to_message_id=send_reply_to).message_id
                    if message_id:
                        records.write(state_dir, {**record, "message_id": message_id})
                        if owner_chat:
                            remember_topic_message(state_dir, topic, owner_chat, message_id)
        if private_web_only:
            if state in ("drafted", "choose", "unsent"):
                self._notify_change(topic)
            return
        if use_plain:
            if plain_route is not None:
                adapter, target = plain_route
                tag = str(record.get("short_id") or draft_id[:6])
                who = str(record.get("to_label") or "对方")
                if state == "unresolved":
                    plain_text = f"【代发草稿 #{tag}】没找到收件人（{who}）：{reason or '未知原因'}，未发出。"
                else:
                    plain_text = render_owner_send_draft(
                        tag, recipient=who, text=str(record.get("text") or ""), why=str(record.get("why") or ""),
                    )
                    if state == "unsent" and reason:
                        plain_text += f"\n（暂未就绪：{reason}）"
                presenter = getattr(self.proxy.runtime, "plain_presenter", None) or PlainPresenter()
                presenter.deliver_text(adapter, target, delivery_key=f"owner-send:{draft_id}", text=plain_text, kind="ask")
            if state in ("drafted", "choose", "unsent"):
                self._notify_change(topic)
            return
        if not card_id:
            if state in ("drafted", "choose", "unsent"):
                self._notify_change(topic)
            return
        self.proxy.runtime.log(f"owner send drafted draft={draft_id[:8]} job=#{job_record.get('job_id')} state={state} "
                               f"card={'sent' if message_id else 'failed'}")
        if message_id and state == "drafted":
            mine = records.recipient_keys(record)
            for older in records.topic_records(state_dir, topic):
                if (older.get("status") in records.OPEN and older.get("job_key") != record.get("job_key")
                        and older.get("ref") not in kept and mine & records.recipient_keys(older)):
                    self.supersede(ctx, record, older, f"话题给{record.get('to_label') or '对方'}写了新的草稿")
        if message_id and not owner_chat:
            self.top_line(ctx, record, state=state)
        if state in ("drafted", "choose", "unsent"):
            self._notify_change(topic)

    def top_line(self, ctx, record, state="drafted") -> None:
        """A small card at the chat's top level for a draft in its topic (personal spaces only: never in a team,
        external or proxy group); remembers ``top_message_id`` under the record lock so settled states can refresh it
        in place (``refresh_top``). Never raises."""
        try:
            if not top_level_allowed(ctx.state_dir, record.get("chat_id"), ctx, getattr(self.proxy.runtime, "access", None)):
                return
            who = record.get("to_label") or "别人"
            if state == "unresolved":
                line = " · ".join(p for p in (record.get("topic_label"), f"代发草稿没找到收件人（{who}），没有发出") if p)
            else:
                line = " · ".join(p for p in (record.get("topic_label"), f"有一条以你的身份发给{who}的草稿等你确认") if p)
            from covey.app.topic_links import topic_thread_link

            url = topic_thread_link(ctx.state_dir, record["topic_id"], profile=ctx.profile)[0]
            if url:
                line += f"（[到话题里看 ›]({url})）"
            top = dataclasses.replace(ctx, reply_to_message_id="")
            small = top_card(record.get("topic_label"), record.get("to_label"), url,
                             state=state, reason=record.get("reason") or "")  # A card; the line if it is refused.
            sent = []
            returned = self.proxy.messenger.send_message(
                top.profile, record["chat_id"], line,
                self.proxy.voice.key("owner-send-top", record["id"]), voice=self.proxy.voice,
                card=small, on_sent=sent.append)
            top_mid = sent[0] if sent else (returned if isinstance(returned, str) and is_feishu_message_id(returned) else "")
            if top_mid:
                with self.lock(ctx, record["id"]):
                    current = records.read(ctx.state_dir, record["id"])
                    if current:
                        records.write(ctx.state_dir, {**current, "top_message_id": top_mid})
        except Exception as exc:  # noqa: BLE001 - the card is in the topic
            self.proxy.runtime.log(f"owner send top line failed draft={record['id'][:8]}: {type(exc).__name__}")

    def refresh_top(self, ctx, record, state) -> None:
        """Patch the top-level notice card in place once ``record`` reaches a settled state (skipping transient states
        so a late write cannot overwrite a settled outcome). Called outside ``self.lock``; never raises."""
        if state not in TOP_SETTLED or not isinstance(record, dict):
            return
        top_mid = str(record.get("top_message_id") or "")
        if not top_mid:
            return
        try:
            from covey.app.topic_links import topic_thread_link

            url = topic_thread_link(ctx.state_dir, record["topic_id"], profile=ctx.profile)[0]
            small = top_card(record.get("topic_label"), record.get("to_label"), url,
                             state=state, reason=record.get("reason") or "")
            if not deliver_card(self.proxy.messenger, CardWriteOp.PATCH, ctx.profile,
                                message_id=top_mid, card=small).ok:
                self.proxy.runtime.log(f"owner send top refresh not applied draft={record['id'][:8]} state={state}")
        except Exception as exc:  # noqa: BLE001 - the card in the topic is already updated
            self.proxy.runtime.log(f"owner send top refresh failed draft={record['id'][:8]}: {type(exc).__name__}")

    # The card ----------------------------------------------------------------------------------------------

    def publish(self, ctx, record, view) -> bool:
        """The whole card of ``record`` drawn as ``view``, saved with it. The caller holds the record's lock."""
        path = records.path(ctx.state_dir, record["id"])
        return replace_form_card(ctx, path, record, {**record, "view": view}, owner_send_card(record, view),
                                 self.proxy.messenger, "owner-send")

    def notify_not_updated(self, ctx, record, failed, *, where="", defer=False) -> None:
        """Report a failed card update under the draft card outside the record lock."""
        if failed is None or not record.get("message_id"):
            return
        failure, how = failed
        target_chat = str(record["delivery_chat_id"]) if record.get("delivery_chat_id") else str(record.get("chat_id") or "")
        work = functools.partial(
            self.proxy.messenger.tell_not_updated,
            ctx.profile, record["message_id"], failure, how,
            voice=self.proxy.voice, chat_id=target_chat,
            what="代发草稿卡", where=where,
        )
        if defer:
            after_ack(work)
        else:
            work()

    @staticmethod
    def matches(value):
        return value.get("kind") in (SEND, DROP, PICK, ASK)

    def claim(self, ctx, event, raw, owner):
        """The click's outcome when it is a 代发草稿 card's, else None (app/unified.py PANELS)."""
        return self.click(ctx, event, raw, owner) if self.matches(raw) else None

    def click(self, ctx, event, value, owner):
        draft_id = value.get("draft")
        if not isinstance(draft_id, str) or not re.fullmatch("[0-9a-f]{32}", draft_id):
            return "owner_send_unknown"
        failed = None
        with self.lock(ctx, draft_id):
            record = records.read(ctx.state_dir, draft_id)
            if not record.get("card_id") or record.get("message_id") != event.get("message_id"):
                return "owner_send_unknown"
            shown = record.get("view") or {}
            if not owner:
                if not self.publish(ctx, record, {**shown, "notice": OWNER_ONLY}):
                    failed = (last_failure(), self.proxy.messenger.last_outcome())
                outcome = "owner_only"
            elif value.get("kind") == ASK and record.get("status") in ("drafted", "unsent") and shown.get("state") != "choose":
                # The card is not redrawn: what the owner changed in the draft's box stays.
                words = (form_fields(event) or {}).get(ASK_FIELD)
                words = words.strip() if isinstance(words, str) else ""
                after_ack(functools.partial(self.ask, ctx, record, words, str(event.get("operator_id") or ""),
                                            str(event.get("event_id") or event.get("message_id") or "")))
                return "owner_send_ask" if words else "owner_send_ask_empty"
            else:
                view, outcome, record = self.decide(ctx, record, value, event, shown)
                if not self.publish(ctx, record, {**view, **({"hide": True} if shown.get("hide") else {})}):
                    failed = (last_failure(), self.proxy.messenger.last_outcome())
        where = {"owner_send": "草稿已开始发送，结果会发在话题里",
                 "owner_send_drop": "这条草稿已作废，不会发出，只是卡面没刷新"}.get(outcome, "")
        self.notify_not_updated(ctx, record, failed, where=where, defer=True)
        if outcome == "owner_send":
            self.proxy.runtime.log(f"owner send confirmed draft={draft_id[:8]} edited={bool(record.get('edited'))}")
            self._notify_change(record.get("topic_id"))
            after_ack(functools.partial(self.send, ctx, draft_id))
        elif outcome == "owner_send_drop":
            self.refresh_top(ctx, record, "declined")
            self._notify_change(record.get("topic_id"))
        elif outcome == "owner_send_pick":
            self.refresh_top(ctx, record, "drafted")
            self._notify_change(record.get("topic_id"))
        return outcome

    def decide(self, ctx, record, value, event, shown):
        """(view, outcome, record to draw) of the owner's click. Under the record's lock: records only, no Feishu."""
        status, kind = record.get("status"), value.get("kind")
        state = "choose" if shown.get("state") == "choose" else status
        if status not in ("drafted", "unsent") or kind == ASK:  # A 先问一句 here: a card that offers it no more.
            return {"state": state if status in ("drafted", "unsent") else status}, "owner_send_stale", record
        if kind == PICK:
            pick = value.get("pick")
            candidates = record.get("candidates") or []
            if state != "choose" or not isinstance(pick, int) or isinstance(pick, bool) or not 0 <= pick < len(candidates):
                return {"state": state}, "owner_send_stale", record
            record = {**record, "recipient": candidates[pick], "candidates": [], "to_label": candidates[pick].get("name") or ""}
            records.write(ctx.state_dir, record)
            next_view = {"state": "drafted", **({"auth_notice": shown["auth_notice"]} if shown.get("auth_notice") else {})}
            return next_view, "owner_send_pick", record
        if kind == DROP and not (value.get("confirm") and shown.get("confirm")):
            # 不发送 asks in place (U38), also from an older card; 取消 draws the card as it was. Only 确认不发 on a card that
            # asked drops it: nothing is dropped here.
            return {"state": state, **({} if value.get("cancel") else {"confirm": True})}, \
                "owner_send_keep" if value.get("cancel") else "owner_send_drop_ask", record
        if kind == DROP:
            moved = records.move(ctx.state_dir, record, "declined", reason="用户点了不发",
                                 by=str(event.get("operator_id") or ""))
            return ({"state": "declined"}, "owner_send_drop", moved) if moved else ({"state": status}, "owner_send_stale", record)
        if state == "choose" or (not record.get("recipient") and status != "unsent"):
            return {"state": state}, "owner_send_stale", record
        if value.get("text") != records.digest(record.get("text")):
            return {"state": state, "notice": CHANGED}, "owner_send_stale", record
        if editable(record.get("text")) and not shown.get("hide"):
            text = (form_fields(event) or {}).get(TEXT_FIELD)
            text = text.strip() if isinstance(text, str) else ""
        else:
            text = str(record.get("text") or "")  # Drawn read only: what the topic wrote.
        if not text:
            return {"state": state, "notice": EMPTY}, "owner_send_refused", record
        if len(text) > records.TEXT_LIMIT:
            return {"state": state, "notice": TOO_LONG}, "owner_send_refused", record
        blanks = records.placeholders(text)  # T604 #41: a draft with a blank left in it is not sent as it is.
        if blanks:
            words = BLANK if editable(record.get("text")) and not shown.get("hide") else BLANK_FIXED
            return {"state": state, "notice": words.format(shown="、".join(blanks[:3]))}, "owner_send_refused", record
        moved = records.move(ctx.state_dir, record, "sending", text=text,
                             edited=bool(record.get("edited")) or text != str(record.get("text") or "").strip(),
                             confirmed_by=str(event.get("operator_id") or ""), attempts=int(record.get("attempts") or 0) + 1,
                             send_started_at=time.time(), reason="")
        return ({"state": "sending"}, "owner_send", moved) if moved else ({"state": status}, "owner_send_stale", record)

    def _spawn_send(self, ctx, draft_id: str) -> None:
        """Run ``send`` in a daemon thread so web confirmation never blocks the topic's outbox lane."""
        def run() -> None:
            try:
                self.send(ctx, draft_id)
            except Exception as exc:  # noqa: BLE001 - async send failure must be logged, never silent
                detail = str(exc)
                shown = detail if len(detail) <= 160 else detail[:159] + "…"
                self.proxy.runtime.log(f"owner send web async failed draft={draft_id[:8]}: {type(exc).__name__}: {shown}")
        threading.Thread(target=run, name=f"owner-send-{draft_id[:8]}", daemon=True).start()

    def web_act(
        self,
        ctx,
        draft_id: str,
        action: str,
        payload: dict | None = None,
        *,
        owner: bool = False,
        operator_id: str = "",
        op_id: str = "",
        chat_id: str = "",
    ) -> tuple[bool, str]:
        """Handle a web workbench action on draft ``draft_id`` (``send`` / ``drop`` / ``pick`` / ``ask``).

        Owner-only; reuses the record lock, state machine, digest guard, ``TEXT_LIMIT`` and placeholder checks,
        updates the Feishu draft card and top notice card in sync, and notifies WebSync on every state change.
        """
        if not owner:
            return False, "仅机器人的使用者可以操作代发草稿"
        if not enabled(ctx.state_dir):
            return False, "当前部署未配置代答发送器，不能操作代发草稿"
        if not isinstance(draft_id, str) or not re.fullmatch("[0-9a-f]{32}", draft_id):
            return False, "草稿编号不合法"
        if action not in WEB_ACTIONS:
            shown = str(action) if len(str(action)) <= 20 else str(action)[:19] + "…"
            return False, f"不支持的代发操作：{shown}"
        data = payload if isinstance(payload, dict) else {}
        expected_topic = str(getattr(ctx, "topic_id", "") or "")
        failed = None
        updated = None
        ask_snapshot = None
        ask_words = ""

        with self.lock(ctx, draft_id):
            record = records.read(ctx.state_dir, draft_id)
            if not record or not record.get("id"):
                return False, "找不到这条代发草稿"
            if expected_topic and str(record.get("topic_id") or "") != expected_topic:
                return False, "这条草稿不属于当前话题"
            if chat_id and str(record.get("chat_id") or "") != chat_id:
                return False, "这条草稿不在当前会话里"
            status = str(record.get("status") or "")
            shown = record.get("view") if isinstance(record.get("view"), dict) else {}
            candidates = record.get("candidates") if isinstance(record.get("candidates"), list) else []
            state = "choose" if status == "drafted" and (shown.get("state") == "choose" or (not record.get("recipient") and bool(candidates))) else status
            if status not in ("drafted", "unsent"):
                return False, WEB_SETTLED_REASONS.get(status, "这条草稿已处理，无法继续操作")

            if action == "ask":
                raw_words = data.get("words")
                if not isinstance(raw_words, str) or not raw_words.strip():
                    return False, "先写上你想问话题的话，再点先问一句"
                ask_words = raw_words.strip()
                if len(ask_words) > records.TEXT_LIMIT:
                    return False, f"追问内容超过 {records.TEXT_LIMIT} 字"
                ask_snapshot = dict(record)
            elif action == "pick":
                if state != "choose":
                    return False, "这条草稿已选好收件人，无需再选"
                pick = data.get("pick")
                if not isinstance(pick, int) or isinstance(pick, bool) or not 0 <= pick < len(candidates):
                    return False, "收件人选项不合法，请刷新后重试"
                chosen = candidates[pick]
                next_view = {"state": "drafted", **({"hide": True} if shown.get("hide") else {}),
                             **({"auth_notice": shown["auth_notice"]} if shown.get("auth_notice") else {})}
                updated = {**record, "recipient": chosen, "candidates": [], "to_label": str(chosen.get("name") or ""),
                           "updated_at": time.time(), "view": next_view}
                records.write(ctx.state_dir, updated)
                if updated.get("card_id"):
                    if not self.publish(ctx, updated, next_view):
                        failed = (last_failure(), self.proxy.messenger.last_outcome())
            elif action == "drop":
                moved = records.move(ctx.state_dir, record, "declined", reason="用户点了不发", by=operator_id or "web")
                if not moved:
                    return False, "草稿状态刚发生变化，请刷新后再看"
                next_view = {"state": "declined", **({"hide": True} if shown.get("hide") else {})}
                if moved.get("card_id"):
                    if not self.publish(ctx, moved, next_view):
                        failed = (last_failure(), self.proxy.messenger.last_outcome())
                else:
                    records.write(ctx.state_dir, {**moved, "view": next_view})
                updated = moved
            else:
                if state == "choose" or (not record.get("recipient") and status != "unsent"):
                    return False, "请先选择收件人再发送"
                given_digest = str(data.get("digest") or "").strip()
                if not given_digest or given_digest != records.digest(record.get("text")):
                    return False, "草稿正文刚更新过，请刷新确认后再发送"
                raw_text = data.get("text")
                if raw_text is not None:
                    if not isinstance(raw_text, str):
                        return False, "正文要是文字"
                    text = raw_text.strip()
                else:
                    text = str(record.get("text") or "").strip()
                if not text:
                    return False, "正文是空的，没有发送"
                if len(text) > records.TEXT_LIMIT:
                    return False, f"正文超过 {records.TEXT_LIMIT} 字，没有发送"
                blanks = records.placeholders(text)
                if blanks:
                    return False, f"正文里还有没填的占位符（{'、'.join(blanks[:3])}），请改掉后再发送"
                moved = records.move(
                    ctx.state_dir,
                    record,
                    "sending",
                    text=text,
                    edited=bool(record.get("edited")) or text != str(record.get("text") or "").strip(),
                    confirmed_by=operator_id or "web",
                    attempts=int(record.get("attempts") or 0) + 1,
                    send_started_at=time.time(),
                    reason="",
                )
                if not moved:
                    return False, "草稿状态刚发生变化，没有发送"
                next_view = {"state": "sending", **({"hide": True} if shown.get("hide") else {})}
                if moved.get("card_id"):
                    if not self.publish(ctx, moved, next_view):
                        failed = (last_failure(), self.proxy.messenger.last_outcome())
                else:
                    records.write(ctx.state_dir, {**moved, "view": next_view})
                updated = moved

        if action == "ask":
            event_id = op_id or f"web-{int(time.time() * 1000)}"
            job = self.ask(ctx, ask_snapshot, ask_words, operator_id, event_id, tell_missing=False)
            if job is None:
                return False, "写这条草稿的话题找不到了（换了 Harness 或已关闭），可以直接在话题里说"
            return True, "已把追问发给话题，草稿保持原样未发出"

        if action == "pick":
            self.notify_not_updated(ctx, updated, failed, where="已选好收件人，只是飞书草稿卡面没刷新", defer=True)
            self.refresh_top(ctx, updated, "drafted")
            self._notify_change(updated.get("topic_id"))
            who = str(updated.get("to_label") or "对方")
            return True, f"已选收件人：{who}"

        if action == "drop":
            self.notify_not_updated(ctx, updated, failed, where="这条草稿已作废，不会发出，只是飞书草稿卡面没刷新", defer=True)
            self.refresh_top(ctx, updated, "declined")
            self._notify_change(updated.get("topic_id"))
            return True, "已作废这条代发草稿，不会发出"

        self.proxy.runtime.log(f"owner send confirmed via web draft={draft_id[:8]} edited={bool(updated.get('edited'))}")
        self.notify_not_updated(ctx, updated, failed, where="草稿已开始发送，结果会发在话题里，只是飞书草稿卡面没刷新", defer=True)
        self._notify_change(updated.get("topic_id"))
        after_ack(functools.partial(self._spawn_send, ctx, draft_id))
        who = str(updated.get("to_label") or "对方")
        return True, f"已开始以你的身份发给{who}，发送结果会同步到话题"

    def channel_act(self, ctx, draft_tag, action, event, owner_action_token="", text_router=None) -> tuple[bool, str]:
        """Confirm (``send``) or cancel (``drop``) an owner-send draft from a plain-text channel.

        Confirming ``send`` strictly requires a valid single-use ``oa_`` token minted from a real
        external owner inbound event and burned via ``text_router.consume_owner_token``.
        """
        if action not in ("send", "drop"):
            return False, "不支持的代发操作"
        found = records.find_by_short_id(ctx.state_dir, draft_tag)
        if not found:
            return False, f"找不到编号 #{str(draft_tag or '').lstrip('#')} 的代发草稿"
        draft_id = str(found["id"])
        if action == "send":
            verified = bool(
                text_router is not None
                and owner_action_token
                and text_router.consume_owner_token(
                    owner_action_token,
                    channel=str(getattr(event, "channel", "") or ""),
                    actor_id=str(getattr(event, "actor_id", "") or ""),
                    message_id=str(getattr(event, "message_id", "") or ""),
                )
            )
            if not verified:
                self.proxy.runtime.log(f"owner send plain confirm denied without valid oa_ token draft={draft_id[:8]}")
                return False, "高危代发确认令牌无效或已过期，未发出，请重新回复确认命令"
        return self.web_act(
            ctx,
            draft_id,
            action,
            {"digest": records.digest(found.get("text"))},
            owner=bool(getattr(event, "is_owner", False)),
            operator_id=str(getattr(event, "actor_id", "") or ""),
            op_id=str(getattr(event, "message_id", "") or ""),
        )

    def ask(self, ctx, record, words, sender, event_id, *, tell_missing: bool = True):
        """先问一句 on draft ``record``'s card (T604 #13), after the click's acknowledgement: ``words`` go to the topic that
        drafted it the way a message of the topic goes (app/questions/questions.py queue_ask: into the task it runs, else as its
        next turn), with the drafting turn's checkpoint; the draft stays as it is, unsent. A line in the topic when
        nothing was asked (no words; the topic gone or on a Harness this Bridge no longer has)."""
        topic, chat = str(record.get("topic_id") or ""), str(record.get("chat_id") or "")
        found = self.proxy.topics.target(ctx.state_dir, topic, chat) if words else None
        if found is None:
            if tell_missing:
                self.tell(ctx, record, ASK_EMPTY if not words else ASK_GONE, f"ask-{event_id}")
            return None
        app, target, _ = found
        drafted = find_job_record(ctx.state_dir, str(record.get("job_key") or "")) or {}
        prior = read_checkpoint(Path(drafted["checkpoint_path"])) if drafted.get("checkpoint_path") else None
        job = app.questions.queue_ask(target, chat, words, ask_message(record, words), ask_id(record["id"], event_id),
                                      title=ask_title(words), prior=prior, sender=sender, spoken=said(words, sender),
                                      web_reply=agent_command.web_reply(record))
        self.proxy.runtime.log(f"owner send asked draft={record['id'][:8]} job=#{getattr(job, 'job_id', None)}")
        return job

    def tell(self, ctx, record, words, key) -> None:
        """``words`` as a line in the draft's topic thread. Never raises."""
        try:
            if is_isolated_external(self.proxy.runtime, record, ctx):
                target_chat = str(record.get("delivery_chat_id") or "") or private_owner_chat(self.proxy.runtime)
                if not target_chat:
                    return
                self.proxy.messenger.send_message(ctx.profile, target_chat, words,
                                                  self.proxy.voice.key("owner-send-tell", f"{record['id']}-{key}"),
                                                  voice=self.proxy.voice, reply_to_message_id="")
                return
            plain_route = resolve_plain_channel(self.proxy.runtime, record, ctx)
            if plain_route is not None:
                presenter = getattr(self.proxy.runtime, "plain_presenter", None) or PlainPresenter()
                presenter.deliver_text(
                    plain_route[0], plain_route[1],
                    delivery_key=f"owner-send-tell:{record['id']}:{key}", text=words, kind="note",
                )
                return
            if not self.proxy.runtime.access.feishu_deliverable(record["chat_id"]):
                return  # The web page's draft: it shows what came of it.
            self.proxy.messenger.send_message(ctx.profile, record["chat_id"], words,
                                              self.proxy.voice.key("owner-send-tell", f"{record['id']}-{key}"),
                                              voice=self.proxy.voice, reply_to_message_id=record.get("reply_to") or "")
        except Exception as exc:  # noqa: BLE001 - nothing was asked; the card stays
            self.proxy.runtime.log(f"owner send line failed draft={record['id'][:8]}: {type(exc).__name__}")

    # The send ----------------------------------------------------------------------------------------------

    def send(self, ctx, draft_id) -> None:
        """The confirmed draft sent as the owner (outside every record lock), its outcome kept, drawn and said."""
        proxy = self.proxy
        record = records.read(ctx.state_dir, draft_id)
        if record.get("status") != "sending":
            return
        settings = proxy.settings(ctx)
        recipient = record.get("recipient") or {}
        text = record["text"]
        plugin_hint, plugin_auth = self._plugin_problem_hint(ctx, settings)
        result: dict | None = None
        if plugin_hint:
            result = {
                "ok": False, "submitted": False,
                "type": "auth" if plugin_auth else "failed",
                "error": plugin_hint,
            }
        elif not recipient:
            # 起草时因插件未登录尚未查出收件人：用户扫码后点「重新发送」，在此先补查收件人。
            resolved, candidates, reason, auth_blocked = self._resolve_target(ctx, settings, record.get("to") or {})
            if resolved:
                recipient = resolved
                with self.lock(ctx, draft_id):
                    current = records.read(ctx.state_dir, draft_id) or record
                    new_label = str(recipient.get("name") or "").strip() or str(current.get("to_label") or "")
                    record = {**current, "recipient": recipient, "candidates": [], "to_label": new_label}
                    records.write(ctx.state_dir, record)
            elif candidates:
                failed = None
                with self.lock(ctx, draft_id):
                    moved = records.move(ctx.state_dir, record, "drafted", candidates=candidates, reason="")
                    if moved:
                        next_view = {"state": "choose", **({"hide": True} if (record.get("view") or {}).get("hide") else {})}
                        if moved.get("card_id"):
                            if not self.publish(ctx, moved, next_view):
                                failed = (last_failure(), self.proxy.messenger.last_outcome())
                        else:
                            records.write(ctx.state_dir, {**moved, "view": next_view})
                if moved:
                    self.refresh_top(ctx, moved, "choose")
                    self.notify_not_updated(ctx, record, failed, where="已找到多个候选收件人，只是卡面没刷新")
                    self._notify_change(moved.get("topic_id"))
                return
            elif not auth_blocked and not any(tok in reason for tok in ("查失败", "通信中断", "超时")):
                # 扫码恢复后补查仍确认查无此人/群：转为 unresolved（declined）终态，避免无限重点「重新发送」。
                failed = None
                err_reason = reason or "没找到收件人"
                with self.lock(ctx, draft_id):
                    moved = records.move(ctx.state_dir, record, "declined", reason=err_reason, recipient={}, candidates=[])
                    if moved:
                        next_view = {"state": "unresolved", **({"hide": True} if (record.get("view") or {}).get("hide") else {})}
                        if moved.get("card_id"):
                            if not self.publish(ctx, moved, next_view):
                                failed = (last_failure(), self.proxy.messenger.last_outcome())
                        else:
                            records.write(ctx.state_dir, {**moved, "view": next_view})
                proxy.runtime.log(f"owner send draft={draft_id[:8]} status=declined reason={cut(err_reason, 80)}")
                if moved:
                    self.refresh_top(ctx, moved, "unresolved")
                    self.say(ctx, moved)
                    self.notify_not_updated(ctx, record, failed, where="未找到收件人，草稿已关闭，只是卡面没刷新")
                    self._notify_change(moved.get("topic_id"))
                return
            else:
                result = {
                    "ok": False, "submitted": False,
                    "type": "auth" if auth_blocked else "failed",
                    "error": reason or "没找到收件人",
                }
        rec_kind = "group" if recipient.get("kind") == "group" else "p2p"
        is_plugin = bool(hasattr(proxy.web, "is_plugin_sender") and proxy.web.is_plugin_sender(ctx.state_dir))
        if rec_kind == "group":
            target_uid = ""
        elif is_plugin:
            target_uid = _prefer_send_id(recipient, "user_id", "open_id")
        else:
            target_uid = _first_str(recipient, "open_id", "user_id")
        target_chat = (
            _prefer_send_id(recipient, "chat_id", "open_chat_id")
            if is_plugin
            else _first_str(recipient, "open_chat_id", "chat_id")
        )
        contact = {
            "key": f"owner-send:{draft_id}",
            "kind": rec_kind,
            "target": target_uid,
            "chat_id": target_chat,
            "name": str(recipient.get("name") or ""),
            **({"allow_open_p2p": True} if rec_kind == "p2p" else {}),
        }
        batch = {"id": draft_id, "messages": [],
                 "send_started_at": record.get("send_started_at") or time.time(), "reply": text}
        if result is None:
            if not proxy.web_lock.acquire(timeout=WEB_WAIT):
                result = {"ok": False, "submitted": False, "type": "busy",
                          "error": "发送工具一直被占用（代答在发或在扫码登录）"}
            else:
                try:
                    result = proxy.web.web_send(ctx, settings, contact, batch, text)
                except Exception as exc:  # noqa: BLE001 - it may have run: counted as maybe sent
                    result = {"ok": False, "submitted": True, "type": "error", "error": f"{type(exc).__name__}: {cut(str(exc), 200)}"}
                finally:
                    proxy.web_lock.release()
        found = {}
        read_back_chat = _first_str(recipient, "open_chat_id", "chat_id")
        if not result.get("ok") and result.get("submitted") and read_back_chat and settings.get("owner_user_id"):
            found = proxy.web.read_back(settings, {**contact, "chat_id": read_back_chat}, batch, tries=2)
        if result.get("ok") or found:
            status, fields = "sent", {"message_id": result.get("message_id") or found.get("id") or "",
                                      "sent_at_text": time.strftime("%H:%M")}
        elif not result.get("submitted") or result.get("type") in NOT_SENT:
            status, fields = "unsent", {"reason": result.get("error") or "发送失败"}
            if result.get("type") == "auth":
                proxy.web_login.login_gone(ctx)
        else:
            status, fields = "uncertain", {"reason": result.get("error") or "没有结果"}
        failed = None
        with self.lock(ctx, draft_id):
            moved = records.move(ctx.state_dir, record, status, **fields)
            if moved:
                next_view = {"state": status, **({"hide": True} if (record.get("view") or {}).get("hide") else {})}
                if moved.get("card_id"):
                    if not self.publish(ctx, moved, next_view):
                        failed = (last_failure(), self.proxy.messenger.last_outcome())
                else:
                    records.write(ctx.state_dir, {**moved, "view": next_view})
        proxy.runtime.log(f"owner send draft={draft_id[:8]} status={status} type={result.get('type')} "
                          f"message_id={fields.get('message_id') or None}")
        if moved:
            self.refresh_top(ctx, moved, status)
            self.say(ctx, moved)
            self.notify_not_updated(ctx, record, failed, where="发送结果以上一条消息为准，只是卡面没刷新")
            self._notify_change(moved.get("topic_id"))

    def say(self, ctx, record) -> None:
        """The outcome as a line in the topic's thread. Never raises."""
        who = record.get("to_label") or "对方"
        words = {
            "sent": f"✅ 已以你的身份发给{who}（{record.get('sent_at_text', '')}）。",
            "unsent": f"⚠️ 代发给{who}的消息没发出：{record.get('reason') or '发送失败'}。处理好后在卡上点“重新发送”（要改正文就先在框里改）。",
            "uncertain": f"⚠️ 代发给{who}的消息可能已发出但没能确认，不会自动重发，请到会话里看一眼。",
            "declined": f"⚠️ 代发给{who}的消息没发出（没找到收件人：{record.get('reason') or '查不到'}），已取消，请补充更准确的群名、姓名或邮箱后重新起草。",
        }[record["status"]]
        try:
            if is_isolated_external(self.proxy.runtime, record, ctx):
                target_chat = str(record.get("delivery_chat_id") or "") or private_owner_chat(self.proxy.runtime)
                if not target_chat:
                    return
                self.proxy.messenger.send_message(ctx.profile, target_chat, words,
                                                  self.proxy.voice.key("owner-send-said", f"{record['id']}-{len(record['history'])}"),
                                                  voice=self.proxy.voice, reply_to_message_id="")
                return
            plain_route = resolve_plain_channel(self.proxy.runtime, record, ctx)
            if plain_route is not None:
                presenter = getattr(self.proxy.runtime, "plain_presenter", None) or PlainPresenter()
                presenter.deliver_text(
                    plain_route[0], plain_route[1],
                    delivery_key=f"owner-send-said:{record['id']}:{len(record['history'])}", text=words, kind="note",
                )
                return
            if not self.proxy.runtime.access.feishu_deliverable(record["chat_id"]):
                return  # The web page's draft: it shows what came of it.
            self.proxy.messenger.send_message(ctx.profile, record["chat_id"], words,
                                              self.proxy.voice.key("owner-send-said", f"{record['id']}-{len(record['history'])}"),
                                              voice=self.proxy.voice, reply_to_message_id=record.get("reply_to") or "")
        except Exception as exc:  # noqa: BLE001 - the card shows it
            self.proxy.runtime.log(f"owner send line failed draft={record['id'][:8]}: {type(exc).__name__}")


def collect(gateway, job, ctx) -> None:
    """After a task's runner exited (app/turns/detached.py, app/turns/job_dispatch.py): its drafts. Nothing without the Bridge's proxy,
    nor for a turn that may draft none (``allowed``, which ``OwnerSend.collect`` asks of its record)."""
    if not turn_source.behavior(job).owner_send:
        return
    proxy = getattr(gateway, "proxy", None)
    if proxy is not None and hasattr(proxy, "owner_send"):
        proxy.owner_send.collect(job, ctx)
