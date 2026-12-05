"""Feishu slash shortcuts to reach project leads directly (docs/usage.md, docs/feishu-app.md):

- Option 1: fixed ``/p`` (aliases ``/lead``, ``/负责人``, ``/专项``) in owner private chats and personal groups:
  - ``/p`` alone opens a minimal picker card (wired through ``BotMenu`` so a newer ``/p`` recalls the previous
    one and tapping again folds/unfolds it) with quick recent active buttons plus an inline select+input form.
  - ``/p <keyword> <message>`` fuzzy-matches active/paused/folded projects in the chat, delivering straight to
    the lead via ``app.handle_event(..., routed=True)`` (preserving quotes, images, files, reactions, and
    top-level replies without a butler hop). Ambiguous or missing matches open a lightweight pick card that
    preserves the original event for 1-click delivery.
- Option 2: throttled incremental background sync of the top ``COVEY_PROJECT_SLASH_TOP`` (default 5) active
  projects onto Feishu's official ``/`` panel under deterministic ``p_<slug>_<id4>`` / ``p_<id6>`` names.
  Triggering a dynamic command delivers straight to that lead (with body/quote/attachments) or opens its
  ``ProjectTalk`` direct form (when sent bare)."""
from __future__ import annotations

import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

from covey.app.card_actions import form_fields
from covey.app.card_lanes import after_ack
from covey.app.project.project_talk import browse_card_lock, card_url_of, repaint_card, write_card_locked
from covey.cards import project_slash as cards
from covey.cards.steer_form import project_talk_sent
from covey.core import app_manifest, butler as butler_contract, file_cache, inbound_ledger, project_slash as core, projects, timing
from covey.core.locks import resource_lock
from covey.core.state import read_for_write, read_object, utc_now_iso, write_json
from covey.core.text import cut
from covey.core.topics import remember_topic_message
from covey.feishu import slash_commands
from covey.feishu.message_parts import collect_message_parts, text_message_texts
from covey.feishu.messenger import CardWriteOp, deliver_card

MESSAGE_TYPES = frozenset({"", "text", "post"})
START_WAIT = 15  # Seconds after Bridge start before the first dynamic slash check.
TICK = 15  # Lightweight digest check cadence (0 API calls when unchanged).
TOP_ZERO_MAX_FAILURES = 6  # Stop background cleanup after consecutive failures when TOP=0.
TOP_ZERO_MAX_WAIT = 300  # Max backoff seconds between failed TOP=0 cleanup retries.
SYNC_MIN_SECONDS = 30  # Coalesce bursts of creates/renames/state changes.
QUOTE_FALLBACK = "请看引用的消息"


def _first_text(event: dict) -> str:
    if str(event.get("message_type") or "") not in MESSAGE_TYPES:
        return ""
    raw = str(event.get("content") or "")
    parts, _, _ = collect_message_parts(raw)
    if not parts:
        parts = text_message_texts(raw, plain=True)
    return "\n".join(parts) if parts else ""


def _load_projects(state: Path, chat_id: str | None = None) -> tuple[list[dict], dict[str, float]]:
    """Read project records and their lead/member topics' latest job activity via ``file_cache``."""
    with file_cache.reading(keep=False):
        recs = projects.records(state, chat_id)
        activity = core.topic_activity_map(state, recs)
    return recs, activity


def _project_rows(records: list[dict], topic_activity: dict[str, float] | None = None) -> list[dict]:
    return [
        {"id": str(r["id"]), "name": str(r.get("name") or "专项"), "state": core.state_word(r)}
        for r in core.usable_projects(records, topic_activity=topic_activity)
    ]


class ProjectSlash:
    """Feature + panel controller (app/unified.py PARTS, PANELS, features) for ``/p`` and dynamic project
    slash commands."""

    def __init__(self, env, project_talk, sync_fn=None, butler=None) -> None:
        self.env = env
        self.runtime = env.runtime
        self.messenger = env.messenger
        self.voice = env.voice
        self.project_talk = project_talk
        self.butler = butler
        self._sync_fn = sync_fn
        self._sync_lock = threading.Lock()
        self._forward_timers_lock = threading.Lock()
        self._forward_timers: dict[str, threading.Timer] = {}

    # BotMenu integration (/p picker card keeps only newest + supports fold/unfold) ----------------

    def menu_items(self) -> dict:
        return {core.FIXED_KEY: self.open_picker}

    def menu_folds(self) -> dict:
        return {core.FIXED_KEY: self.fold_picker}

    def open_picker(self, ctx, chat_id, source, shown=None) -> str:
        """Send the minimal ``/p`` picker card in ``chat_id`` and report its message id to ``BotMenu``."""
        state = Path(ctx.state_dir)
        recs, activity = _load_projects(state, chat_id)
        rows = _project_rows(recs, topic_activity=activity)
        built = cards.picker_card(rows)
        sent = deliver_card(self.messenger, CardWriteOp.CREATE_AND_SEND, ctx.profile,
                            chat_id=chat_id, card=built, key=self.voice.key("project-picker", source),
                            voice=self.voice)
        cid, mid = sent.card_id, sent.message_id
        if not mid:
            self.runtime.log(f"project picker card not sent chat={chat_id[-8:]}")
            return ""
        self._save_card(state, mid, {"kind": "project_picker", "chat_id": chat_id, "folded": False,
                                     "card_id": cid, "sequence": 0})
        if shown is not None:
            shown(mid)
        return mid

    def fold_picker(self, ctx, chat_id, source, message_id) -> str:
        """Fold or unfold the newest ``/p`` picker card in place."""
        if not message_id:
            return ""
        state = Path(ctx.state_dir)
        path = self._card_path(state, message_id)
        with browse_card_lock(state, self.voice, message_id):
            saved = read_for_write(path) if path.exists() else {}
            if saved.get("kind") != "project_picker" or saved.get("chat_id") != chat_id or saved.get("sent"):
                return ""
            folded = bool(saved.get("folded"))
            if folded:
                recs, activity = _load_projects(state, chat_id)
                built = cards.picker_card(_project_rows(recs, topic_activity=activity))
            else:
                built = cards.folded_picker_card()
            if not write_card_locked(ctx, self.messenger, self.voice, message_id, saved, built,
                                     tag="project-picker", updates={"folded": not folded}):
                return ""
            return "unfold" if folded else "fold"

    # Incoming slash message routing (before butler) ----------------------------------------------

    def handle_event(self, ctx, event, admitted, *, personal_group: bool = False, menu=None) -> bool:
        """Handle top-level ``/p`` (plus aliases) and dynamic ``/p_<...>`` commands from the owner.
        Returns True when handled, False to continue normal routing."""
        if not projects.enabled() or not getattr(admitted, "owner", False):
            return False
        if admitted.group and not personal_group:
            return False
        if str(event.get("thread_id") or ""):
            return False
        text = _first_text(event)
        parsed = core.parse_slash(text)
        if parsed is None:
            return False
        chat = str(event.get("chat_id") or "")
        mid = str(event.get("message_id") or "")
        if not mid:
            mid = str(event.get("id") or "")
        if not chat or not mid:
            return False

        kind, cmd, rest = parsed
        raw_content = str(event.get("content") or "")
        _, images, files = collect_message_parts(raw_content)
        has_media = bool(images or files)
        quoted = str(event.get("parent_id") or "")
        if not quoted:
            quoted = str(event.get("reply_to") or "")
        claimed_bare = None
        if not quoted and self.butler is not None:
            # Feishu sends a merged forward and its dialog comment as two consecutive messages: claim the still-held
            # bare forward from the butler so /p carries the full conversation and attachments straight to the lead.
            claimed_bare = self.butler.claim_pending_bare(chat)
            if claimed_bare is not None:
                bare_mid = str(claimed_bare.get("message_id") or "")
                if bare_mid:
                    self._cancel_forward_timer(chat)
                    event = {**event, "parent_id": bare_mid}
                    quoted = bare_mid
                pick_mid = str(claimed_bare.get("pick_card_mid") or "")
                if pick_mid:
                    self._settle_forward_card(ctx, chat, pick_mid, "已随 /p 指令转交", "合并转发已与附言合并直达负责人。")
        chat_records, activity = _load_projects(Path(ctx.state_dir), chat)

        if kind == "dynamic":
            return self._handle_dynamic(ctx, event, chat, mid, cmd, rest, chat_records, has_media=has_media, quoted=quoted)
        return self._handle_fixed(ctx, event, chat, mid, rest, chat_records, activity, has_media=has_media,
                                  quoted=quoted, menu=menu)

    def _handle_fixed(self, ctx, event, chat, mid, rest, chat_records, activity, *, has_media, quoted, menu) -> bool:
        if not rest:
            if not has_media and not quoted:
                if menu is not None and core.FIXED_KEY in getattr(menu, "actions", ()):
                    menu.run(ctx, core.FIXED_KEY, chat, mid)
                else:
                    self.open_picker(ctx, chat, mid)
                inbound_ledger.note(ctx.state_dir, mid, "command")
                timing.outcome("project_slash:picker")
                return True
            stripped = self._strip_event(event, kw_tokens=0, has_quote=bool(quoted), has_media=has_media)
            self._send_pick_card(ctx, chat, mid, query="", candidates=[], all_records=chat_records,
                                 activity=activity, preview="", source_event=stripped, has_body=True,
                                 has_media=has_media, has_quote=bool(quoted), ambiguous=False)
            inbound_ledger.note(ctx.state_dir, mid, "command")
            timing.outcome("project_slash:pick_media")
            return True

        status, keyword, matches, body_text, kw_tokens = core.split_fixed_args(chat_records, rest,
                                                                               topic_activity=activity)
        has_body = bool(body_text.strip() or has_media or quoted)
        if status == "unique":
            record = matches[0]
            if not has_body:
                self.project_talk.open_for(ctx, chat, record, mid)
                inbound_ledger.note(ctx.state_dir, mid, "command")
                timing.outcome("project_slash:form")
                return True
            stripped = self._strip_event(event, kw_tokens=kw_tokens, has_quote=bool(quoted), has_media=has_media)
            self.deliver_event(ctx, chat, record, stripped, mid)
            timing.outcome("project_slash:direct")
            return True

        if status == "ambiguous":
            stripped = (self._strip_event(event, kw_tokens=kw_tokens, has_quote=bool(quoted), has_media=has_media)
                        if has_body else None)
            self._send_pick_card(ctx, chat, mid, query=keyword, candidates=matches, all_records=chat_records,
                                 activity=activity, preview=body_text, source_event=stripped, has_body=has_body,
                                 has_media=has_media, has_quote=bool(quoted), ambiguous=True)
            inbound_ledger.note(ctx.state_dir, mid, "command")
            timing.outcome("project_slash:ambiguous")
            return True

        stripped = (self._strip_event(event, kw_tokens=kw_tokens, has_quote=bool(quoted), has_media=has_media)
                    if has_body else None)
        self._send_pick_card(ctx, chat, mid, query=keyword, candidates=[], all_records=chat_records,
                             activity=activity, preview=body_text, source_event=stripped, has_body=has_body,
                             has_media=has_media, has_quote=bool(quoted), ambiguous=False)
        inbound_ledger.note(ctx.state_dir, mid, "command")
        timing.outcome("project_slash:miss")
        return True

    def _handle_dynamic(self, ctx, event, chat, mid, cmd, rest, chat_records, *, has_media, quoted) -> bool:
        managed = self.managed_map(ctx.state_dir)
        record = core.resolve_dynamic(chat_records, managed, cmd)
        if record is None:
            if cmd in managed:
                self.messenger.send_message(ctx.profile, chat, "这个专项已经不在了，发 /p 可选择其他专项。",
                                            self.voice.key("project-slash-gone", mid), voice=self.voice)
                inbound_ledger.note(ctx.state_dir, mid, "command")
                timing.outcome("project_slash:gone")
                return True
            return False
        if projects.state_of(record) == projects.CANCELLED:
            name = cut(record.get("name"), 30) or "专项"
            self.messenger.send_message(ctx.profile, chat, f"专项「{name}」已结束，不能再发消息。",
                                        self.voice.key("project-slash-closed", mid), voice=self.voice)
            inbound_ledger.note(ctx.state_dir, mid, "command")
            timing.outcome("project_slash:closed")
            return True
        has_body = bool(rest.strip() or has_media or quoted)
        if not has_body:
            self.project_talk.open_for(ctx, chat, record, mid)
            inbound_ledger.note(ctx.state_dir, mid, "command")
            timing.outcome("project_slash:dyn_form")
            return True
        stripped = self._strip_event(event, kw_tokens=0, has_quote=bool(quoted), has_media=has_media)
        self.deliver_event(ctx, chat, record, stripped, mid)
        timing.outcome("project_slash:dyn_direct")
        return True

    @staticmethod
    def _strip_event(event: dict, *, kw_tokens: int, has_quote: bool, has_media: bool) -> dict:
        stripped = core.strip_command_content(str(event.get("content") or ""), kw_tokens=kw_tokens)
        parts, images, files = collect_message_parts(stripped)
        if not parts and not images and not files and has_quote:
            stripped = QUOTE_FALLBACK
        elif not stripped.strip() and not has_media and has_quote:
            stripped = QUOTE_FALLBACK
        return {**event, "content": stripped}

    def deliver_event(self, ctx, chat: str, record: dict, stripped_event: dict, message_id: str, *,
                      error_key: str = "") -> bool:
        """Deliver an owner Feishu message straight to ``record``'s lead topic (preserving quote, attachments,
        reactions, steering while running, auto-reopen of paused/folded/done, and top-level reply)."""
        from covey.app.butler import butler_projects

        state = Path(ctx.state_dir)
        pid, lead = str(record["id"]), str(record.get("lead_topic_id") or "")
        name = cut(record.get("name"), 30) or "专项"
        notice_key = error_key or message_id
        if projects.state_of(record) == projects.CANCELLED:
            reason = f"专项「{name}」已结束，不能再发消息。"
            self.messenger.send_message(ctx.profile, chat, reason,
                                        self.voice.key("project-slash-closed", notice_key), voice=self.voice)
            inbound_ledger.note(ctx.state_dir, message_id, "refused", reason=reason)
            return False
        found = butler_projects.lead_target(SimpleNamespace(state_dir=ctx.state_dir, topics=self.env.topics), record)
        if found is None:
            reason = f"专项「{name}」的负责人话题读不到，这次没有发出。"
            self.messenger.send_message(ctx.profile, chat, reason,
                                        self.voice.key("project-slash-no-lead", notice_key), voice=self.voice)
            inbound_ledger.note(ctx.state_dir, message_id, "not_queued", reason=reason)
            return False
        app, lead_ctx = found
        if lead:
            remember_topic_message(state, lead, chat, message_id)
        self.runtime.log(f"project slash direct project={pid[:8]} lead={lead[-8:]} message={message_id[-10:]}")
        app.handle_event(stripped_event, lead_ctx, routed=True)
        return True

    def _send_pick_card(self, ctx, chat, mid, *, query, candidates, all_records, preview, source_event,
                        has_body, has_media, has_quote, ambiguous, activity=None) -> str:
        state = Path(ctx.state_dir)
        if ambiguous:
            cand_rows = [{"id": str(r["id"]), "name": str(r.get("name") or "专项"), "state": core.state_word(r)}
                         for r in candidates]
            built = cards.disambig_card(query, cand_rows, preview, has_media=has_media, has_quote=has_quote,
                                        has_body=has_body)
        else:
            built = cards.not_found_card(query, _project_rows(all_records, topic_activity=activity), preview,
                                         has_media=has_media, has_quote=has_quote, has_body=has_body)
        sent = deliver_card(self.messenger, CardWriteOp.CREATE_AND_SEND, ctx.profile,
                            chat_id=chat, card=built, key=self.voice.key("project-pick", mid), voice=self.voice)
        cid, card_mid = sent.card_id, sent.message_id
        if not card_mid:
            return ""
        self._save_card(state, card_mid, {
            "kind": "project_pick",
            "chat_id": chat,
            "card_id": cid,
            "sequence": 0,
            "query": query,
            "has_body": bool(has_body),
            "preview": preview,
            "source_event": source_event if has_body else None,
            "source_message_id": mid,
            "has_media": bool(has_media),
            "has_quote": bool(has_quote),
            "sent": False,
        })
        return card_mid

    # Card callback claims (PANELS) ---------------------------------------------------------------

    @staticmethod
    def matches(raw) -> bool:
        return isinstance(raw, dict) and raw.get("kind") in cards.KINDS

    def claim(self, ctx, event, raw, owner):
        """Handle inline ``/p`` picker submit and disambiguation/not-found pick clicks; owner-only."""
        if not self.matches(raw):
            return None
        if not owner:
            return "owner_only"
        chat = str(event.get("chat_id") or "")
        source = str(event.get("message_id") or "")
        if not chat or not source:
            return "project_slash_stale"
        if raw["kind"] == cards.PICKER_SEND_KIND:
            after_ack(lambda: self._picker_submit(ctx, chat, source, event))
            return "project_picker_send"
        after_ack(lambda: self._pick_submit(ctx, chat, source, raw, event))
        return "project_pick_send"

    def _picker_submit(self, ctx, chat: str, source: str, event: dict) -> None:
        state = Path(ctx.state_dir)
        saved = self._read_card(state, source)
        event_id = str(event.get("event_id") or "")
        if saved.get("kind") != "project_picker" or saved.get("chat_id") != chat:
            self.messenger.send_message(ctx.profile, chat, "这张选人卡已失效，请重新发 /p。",
                                        self.voice.key("project-picker-stale", source), voice=self.voice)
            return
        fields = form_fields(event) or {}
        pid = str(fields.get("project_id") or "").strip()
        text = str(fields.get("message") or "").strip()
        recs, activity = _load_projects(state, chat)
        rows = _project_rows(recs, topic_activity=activity)
        if not text:
            notice = "还没写要说的话。"
            self._repaint(ctx, chat, source, cards.picker_card(rows, selected_id=pid, notice=notice),
                          fallback_text=notice, event_id=event_id)
            return
        record = projects.read_record(state, pid) if pid else {}
        if not record or record.get("chat_id") != chat:
            notice = "这个专项已经不在了，请另选一个专项。"
            self._repaint(ctx, chat, source, cards.picker_card(rows, text=text, notice=notice),
                          fallback_text=notice, event_id=event_id)
            return
        path = self._card_path(state, source)
        already = None
        with browse_card_lock(state, self.voice, source):
            current = read_for_write(path)
            if current.get("sent"):
                sent_name = str(current.get("sent_name") or "") or str(record.get("name") or "")
                already = (cut(sent_name, 30) or "专项", str(current.get("sent_text") or text))
            else:
                write_json(path, {**current, "sent": True, "sent_project": pid,
                                  "sent_name": str(record.get("name") or "专项"), "sent_text": text})
        if already is not None:
            chosen_name, sent_text = already
            self._repaint(ctx, chat, source, project_talk_sent(
                chosen_name, sent_text, card_url=card_url_of(state, record, getattr(ctx, "profile", None))),
                fallback_text=f"已发给「{chosen_name}」负责人。", event_id=event_id)
            return
        self.project_talk.deliver_text(
            ctx, chat, record, source, text,
            on_retry=lambda notice, _running: (
                self._reset_card_sent(state, source),
                self._repaint(ctx, chat, source, cards.picker_card(rows, selected_id=pid, text=text, notice=notice),
                              fallback_text=notice, event_id=event_id),
            ),
            event_id=event_id,
        )

    def _reset_card_sent(self, state: Path, source: str) -> None:
        path = self._card_path(state, source)
        with browse_card_lock(state, self.voice, source):
            write_json(path, {**read_for_write(path), "sent": False})

    def _pick_submit(self, ctx, chat: str, source: str, raw: dict, event: dict) -> None:
        state = Path(ctx.state_dir)
        saved = self._read_card(state, source)
        event_id = str(event.get("event_id") or "")
        attempt = event_id or uuid.uuid4().hex[:12]
        if saved.get("kind") != "project_pick" or saved.get("chat_id") != chat:
            self.messenger.send_message(ctx.profile, chat, "这张确认卡已失效，请重新发 /p。",
                                        self.voice.key("project-pick-stale", source), voice=self.voice)
            return
        if raw.get("mode") == "forward_butler":
            self._handle_forward_butler(ctx, chat, source, saved, event_id=event_id)
            return
        fields = form_fields(event) or {}
        pid = str(raw.get("project_id") or "").strip()
        if not pid:
            pid = str(fields.get("project_id") or "").strip()
        record = projects.read_record(state, pid) if pid else {}
        if not record or record.get("chat_id") != chat:
            self.messenger.send_message(ctx.profile, chat, "这个专项已经不在了。",
                                        self.voice.key("project-pick-missing", f"{source}-{attempt}"), voice=self.voice)
            return
        name = cut(record.get("name"), 30) or "专项"
        url = card_url_of(state, record, getattr(ctx, "profile", None))
        if projects.state_of(record) == projects.CANCELLED:
            note_text = f"专项「{name}」已结束，这条消息没有发出。"
            self._repaint(ctx, chat, source, project_talk_sent(
                name, str(saved.get("preview") or ""), card_url=url, note_text=note_text),
                fallback_text=note_text, event_id=event_id)
            return

        # Atomically claim this pick card under the shared browse-card lock so double-clicks and CardKit
        # sequence writes cannot race.
        path = self._card_path(state, source)
        already = None
        with browse_card_lock(state, self.voice, source):
            current = read_for_write(path)
            if current.get("sent"):
                already = (str(current.get("sent_name") or name), bool(current.get("has_body")),
                           str(current.get("preview") or ""), str(current.get("sent_mode") or ""))
            else:
                write_json(path, {**current, "sent": True, "sent_project": pid, "sent_name": name,
                                  "sent_mode": str(saved.get("mode") or "")})
        if already is not None:
            chosen_name, had_body, prev_text, sent_mode = already
            if sent_mode == "forward_butler":
                self._repaint(ctx, chat, source, cards.forward_settled_card("已交给管家处理"),
                              fallback_text="已交给管家处理。", event_id=event_id)
                return
            if had_body:
                self._repaint(ctx, chat, source, project_talk_sent(chosen_name, prev_text, card_url=url),
                              fallback_text=f"已发给「{chosen_name}」负责人。", event_id=event_id)
            else:
                self._repaint(ctx, chat, source, cards.opened_pick_card(chosen_name, card_url=url),
                              fallback_text=f"已打开「{chosen_name}」负责人对话卡。", event_id=event_id)
            return

        if saved.get("mode") == "forward_pick":
            orig_mid = str(saved.get("source_message_id") or "")
            if self.butler is not None:
                claimed = self.butler.claim_pending_bare(chat, message_id=orig_mid)
                if claimed is None:
                    self._repaint(ctx, chat, source, cards.forward_settled_card(
                        "这条合并转发已开始由管家处理", "避免重复执行，未再转给负责人。"),
                        fallback_text="这条合并转发已开始由管家处理，未重复转发。", event_id=event_id)
                    return
            src_event = saved.get("source_event")
            if isinstance(src_event, dict):
                ok = self.deliver_event(ctx, chat, record, src_event, orig_mid or source,
                                        error_key=f"{orig_mid or source}-{attempt}")
                if not ok:
                    self._reset_card_sent(state, source)
                    return
                self._repaint(ctx, chat, source, cards.forward_settled_card(
                    f"已转发给「{name}」负责人", "聊天记录与附件已一并送达。", card_url=url),
                    fallback_text=f"已转发给「{name}」负责人。", event_id=event_id)
                return

        if not saved.get("has_body"):
            if not self.project_talk.open_for(ctx, chat, record, f"{source}-{attempt}"):
                self._reset_card_sent(state, source)
                self.messenger.send_message(
                    ctx.profile, chat, f"「{name}」负责人对话卡未能发出，请再点一次重试。",
                    self.voice.key("project-pick-open-failed", f"{source}-{attempt}"), voice=self.voice)
                return
            self._repaint(ctx, chat, source, cards.opened_pick_card(name, card_url=url),
                          fallback_text=f"已打开「{name}」负责人对话卡。", event_id=event_id)
            return

        src_event = saved.get("source_event")
        orig_mid = str(saved.get("source_message_id") or source)
        if isinstance(src_event, dict):
            ok = self.deliver_event(ctx, chat, record, src_event, orig_mid, error_key=f"{orig_mid}-{attempt}")
            if not ok:
                self._reset_card_sent(state, source)
                return
            self._repaint(ctx, chat, source, project_talk_sent(name, str(saved.get("preview") or ""), card_url=url),
                          fallback_text=f"已发给「{name}」负责人。", event_id=event_id)
            return

        preview = str(saved.get("preview") or "").strip()
        if not preview:
            self._reset_card_sent(state, source)
            self.messenger.send_message(
                ctx.profile, chat, "原消息内容已失效，请重新发送消息或重新打开专项选择卡。",
                self.voice.key("project-pick-empty", f"{source}-{attempt}"), voice=self.voice)
            return

        def on_pick_retry(notice, _running):
            self._reset_card_sent(state, source)
            retry_key = event_id or uuid.uuid4().hex[:12]
            self.messenger.send_message(
                ctx.profile, chat, notice,
                self.voice.key("project-pick-retry", f"{source}-{retry_key}"), voice=self.voice)

        self.project_talk.deliver_text(ctx, chat, record, source, preview,
                                       on_retry=on_pick_retry, event_id=event_id)

    # Pure merge_forward routing card after calibrated wait ---------------------------------------

    def watch_bare_forward(self, ctx, chat: str, event: dict, job) -> None:
        """After ``FORWARD_PICK_WAIT_SECONDS``, if a bare merged forward is still waiting on butler hold with no
        follow-up words, post a compact routing card and extend the hold window so the owner can pick a lead."""
        if not projects.enabled() or self.butler is None:
            return
        mid = str(event.get("message_id") or "")
        if not mid:
            return
        wait = butler_contract.FORWARD_PICK_WAIT_SECONDS

        def fire() -> None:
            with self._forward_timers_lock:
                self._forward_timers.pop(chat, None)
            if self.runtime.shutdown.is_set():
                return
            if not self.butler.is_pending_bare_held(chat, mid):
                return
            state = Path(ctx.state_dir)
            recs, activity = _load_projects(state, chat)
            rows = _project_rows(recs, topic_activity=activity)
            if not rows:
                return
            if not self.butler.extend_pending_bare(chat, mid, butler_contract.FORWARD_PICK_HOLD_EXTEND):
                return
            built = cards.forward_pick_card(rows, wait_seconds=wait)
            sent = deliver_card(self.messenger, CardWriteOp.CREATE_AND_SEND, ctx.profile,
                                chat_id=chat, card=built, key=self.voice.key("project-forward-pick", mid),
                                voice=self.voice)
            cid, card_mid = sent.card_id, sent.message_id
            if not card_mid:
                return
            self._save_card(state, card_mid, {
                "kind": "project_pick",
                "mode": "forward_pick",
                "chat_id": chat,
                "card_id": cid,
                "sequence": 0,
                "query": "",
                "has_body": True,
                "preview": "合并转发聊天记录",
                "source_event": dict(event),
                "source_message_id": mid,
                "has_media": True,
                "has_quote": False,
                "sent": False,
            })
            ok = self.butler.extend_pending_bare(
                chat, mid, butler_contract.FORWARD_PICK_HOLD_EXTEND, pick_card_mid=card_mid,
                on_settled=lambda _reason: self._settle_forward_card(
                    ctx, chat, card_mid, "已按你的补充交给管家处理", "合并转发已与后续消息一起发送给管家。"),
            )
            if not ok:
                self._settle_forward_card(ctx, chat, card_mid, "这条合并转发已在处理", "无需再次选择。")

        timer = threading.Timer(wait, fire)
        timer.daemon = True
        with self._forward_timers_lock:
            prev = self._forward_timers.pop(chat, None)
            if prev is not None:
                prev.cancel()
            self._forward_timers[chat] = timer
        timer.start()

    def _cancel_forward_timer(self, chat: str) -> None:
        with self._forward_timers_lock:
            prev = self._forward_timers.pop(chat, None)
        if prev is not None:
            prev.cancel()

    def _handle_forward_butler(self, ctx, chat: str, source: str, saved: dict, *, event_id: str = "") -> None:
        state = Path(ctx.state_dir)
        path = self._card_path(state, source)
        already = False
        with browse_card_lock(state, self.voice, source):
            current = read_for_write(path)
            if current.get("sent"):
                already = True
            else:
                write_json(path, {**current, "sent": True, "sent_mode": "forward_butler", "sent_name": "管家"})
        if already:
            self._repaint(ctx, chat, source, cards.forward_settled_card("这条合并转发已处理"),
                          fallback_text="这条合并转发已处理。", event_id=event_id)
            return
        orig_mid = str(saved.get("source_message_id") or "")
        released = bool(self.butler is not None and orig_mid and self.butler.release_pending_bare(chat, orig_mid))
        summary = "已交给管家处理" if released else "这条合并转发已在处理中"
        self._repaint(ctx, chat, source, cards.forward_settled_card(summary),
                      fallback_text=summary, event_id=event_id)

    def _settle_forward_card(self, ctx, chat: str, card_mid: str, summary: str, detail: str = "") -> None:
        state = Path(ctx.state_dir)
        path = self._card_path(state, card_mid)
        with browse_card_lock(state, self.voice, card_mid):
            current = read_for_write(path)
            if not current or current.get("sent"):
                return
            write_json(path, {**current, "sent": True, "sent_mode": "settled"})
        self._repaint(ctx, chat, card_mid, cards.forward_settled_card(summary, detail=detail), fallback_text=summary)

    def _repaint(self, ctx, chat: str, source: str, built: dict, *, fallback_text: str = "",
                 event_id: str = "") -> None:
        repaint_card(ctx, self.messenger, self.voice, chat, source, built,
                     fallback_text=fallback_text, tag="project-slash", event_id=event_id)

    def _card_path(self, state: Path, message_id: str) -> Path:
        return state / "browse-cards" / (self.voice.safe_key(message_id) + ".json")

    def _read_card(self, state: Path, message_id: str) -> dict:
        return read_object(self._card_path(state, message_id)) if message_id else {}

    def _save_card(self, state: Path, message_id: str, payload: dict) -> None:
        if message_id:
            with browse_card_lock(state, self.voice, message_id):
                write_json(self._card_path(state, message_id), payload)

    # Option 2: throttled incremental sync of active Top-N projects onto Feishu '/' panel ---------

    def threads(self):
        """Background sync thread when dynamic Top-N slash sync is on, or once to clean up stale managed
        ``/p_*`` commands after ``COVEY_PROJECT_SLASH_TOP`` is set to 0."""
        if core.top_limit() > 0:
            return (("project-slash", self.sync_loop),)
        state = getattr(self.runtime, "state_dir", None)
        saved = read_object(self.managed_path(state)) if state is not None else {}
        if saved.get("managed") or (saved and not (saved.get("ok") is True
                                                   and saved.get("last_digest") == core.specs_digest([]))):
            return (("project-slash", self.sync_loop),)
        return ()

    def sync_loop(self, ctx) -> None:
        wait = START_WAIT
        failures = 0
        while not self.runtime.shutdown.wait(wait):
            wait = TICK
            failed = False
            try:
                res = self.sync_dynamic(ctx)
                if core.top_limit() <= 0:
                    if res.get("skipped") not in ("throttled", "busy"):
                        if res.get("ok"):
                            failures = 0
                            if not self.managed_map(ctx.state_dir):
                                saved = read_object(self.managed_path(ctx.state_dir))
                                if not saved or (saved.get("ok") is True
                                                 and saved.get("last_digest") == core.specs_digest([])):
                                    return
                        else:
                            failed = True
                else:
                    failures = 0
            except Exception as exc:  # noqa: BLE001 - safe degradation, never disrupts main loop
                self.runtime.log(f"project slash sync failed: {type(exc).__name__}: {cut(str(exc), 160)}")
                failed = core.top_limit() <= 0
            if failed:
                failures += 1
                if failures >= TOP_ZERO_MAX_FAILURES:
                    self.runtime.log(f"project slash cleanup giving up after {failures} consecutive failures")
                    return
                wait = min(TICK * (2 ** failures), TOP_ZERO_MAX_WAIT)

    @staticmethod
    def managed_path(state_dir) -> Path:
        return Path(state_dir) / core.MANAGED_FILE

    def managed_map(self, state_dir) -> dict:
        data = read_object(self.managed_path(state_dir))
        managed = data.get("managed")
        return managed if isinstance(managed, dict) else {}

    def desired_specs(self, state_dir, limit: int | None = None) -> tuple[list, dict[str, dict]]:
        """``(specs, by_command_record)`` for the owner's private chat recently active Top-N projects."""
        owner_chat = self.runtime.access.owner_chat()
        all_records, activity = _load_projects(Path(state_dir), owner_chat or None)
        if not owner_chat and not all_records:
            return [], {}
        chosen = core.top_projects(all_records, limit=limit, topic_activity=activity)
        specs, by_cmd = [], {}
        for rec in chosen:
            spec = core.command_spec(rec)
            if spec.command and spec.command not in by_cmd:
                specs.append(spec)
                by_cmd[spec.command] = rec
        return specs, by_cmd

    def sync_dynamic(self, ctx, force: bool = False, now: float | None = None) -> dict:
        """Incrementally sync active Top-N projects to Feishu's ``/`` panel; throttled & failure-safe."""
        cap = core.top_limit()
        state = Path(ctx.state_dir)
        path = self.managed_path(state)
        saved = read_for_write(path)
        prev_managed = saved.get("managed") if isinstance(saved.get("managed"), dict) else {}
        specs, by_cmd = self.desired_specs(state, limit=cap) if cap > 0 else ([], {})
        digest = core.specs_digest(specs)
        stamp = time.time() if now is None else float(now)

        if not force:
            if saved.get("ok") is True and saved.get("last_digest") == digest:
                return {"ok": True, "skipped": "unchanged", "synced": [], "unchanged": [s.command for s in specs],
                        "deleted": [], "failed": []}
            last_at = saved.get("last_sync_at")
            if isinstance(last_at, (int, float)) and stamp - last_at < SYNC_MIN_SECONDS:
                return {"ok": True, "skipped": "throttled", "synced": [], "unchanged": [], "deleted": [], "failed": []}

        if not self._sync_lock.acquire(blocking=False):
            return {"ok": True, "skipped": "busy", "synced": [], "unchanged": [], "deleted": [], "failed": []}
        try:
            fixed_names = {item.command for item in app_manifest.SLASH_COMMANDS}
            # Include any previously managed dynamic commands plus deterministic names of inactive projects
            # in case a previous process died before writing project-slash.json.
            candidate_managed = set(prev_managed.keys())
            for rec in projects.records(state):
                cmd = core.command_name(rec)
                if cmd and cmd not in fixed_names:
                    candidate_managed.add(cmd)
            runner_fn = self._sync_fn or slash_commands.sync_dynamic
            result = runner_fn(ctx.profile, specs, candidate_managed, fixed_names=fixed_names)
            ids = result.get("ids") if isinstance(result.get("ids"), dict) else {}
            deleted = set(result.get("deleted") or ())
            new_managed = {}
            for spec in specs:
                rec = by_cmd.get(spec.command)
                if rec is None:
                    continue
                old_entry = prev_managed.get(spec.command) if isinstance(prev_managed.get(spec.command), dict) else {}
                cmd_id = str(ids.get(spec.command) or "")
                if not cmd_id:
                    cmd_id = str(old_entry.get("command_id") or "")
                new_managed[spec.command] = {
                    "project_id": str(rec["id"]),
                    "command_id": cmd_id,
                    "name": str(rec.get("name") or ""),
                    "description": spec.description,
                }
            # Keep stale entries that failed to delete so the next sync retries removal.
            for cmd, entry in prev_managed.items():
                if cmd not in new_managed and cmd not in deleted and isinstance(entry, dict):
                    if any(item[0] == cmd for item in (result.get("failed") or ())):
                        new_managed[cmd] = entry
            with resource_lock("project-slash", str(path)):
                existing_doc = read_for_write(path)
                write_json(path, {
                    "managed": new_managed,
                    "last_digest": digest if result.get("ok") else str(existing_doc.get("last_digest") or ""),
                    "last_sync_at": stamp,
                    "updated_at": utc_now_iso(),
                    "ok": bool(result.get("ok")),
                    "error": str(result.get("error") or ""),
                    "detail": str(result.get("detail") or ""),
                }, ensure_ascii=False, indent=2)
            synced_n = len(result.get("synced") or ())
            unchanged_n = len(result.get("unchanged") or ())
            if synced_n or deleted or not result.get("ok"):
                self.runtime.log(
                    f"project slash sync ok={bool(result.get('ok'))} synced={synced_n} "
                    f"unchanged={unchanged_n} deleted={len(deleted)} "
                    f"error={result.get('error') or '-'}"
                )
            return result
        finally:
            self._sync_lock.release()
