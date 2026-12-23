"""Where a question is shown: its element on the task card, its standalone card (whose address
survives task completion and restart), the notice for an answer not submitted yet, and the
continuation's state on the card. ``question_card_lock`` orders one question's publishing and repainting.

A 话题区's question (a topic the butler opened, with COVEY_BUTLER=1; a project's topic too, once the question is the
owner's: one held for the lead is copied when the lead hands it on, app/project/triage.py show) is also shown at the private
chat's top level (``mirror``): the same form, quoting the butler's card, with
what the turn wrote before it asked above it; one longer than MIRROR_OUTPUT_BYTES, or that would take the copy past
a card's room (cards/pages.py fits), goes on cards of its own first, each with the copy's row (``output_apart``).
Its record keeps mirror_message_id, mirror_card_id and mirror_output; every repaint of the question repaints it
too, so answering either folds both. Sent once (mirror_state creating, then sent or uncertain: rule 1). When the
asking turn's answer card in the topic shows 产物 (app/turns/answer_cards.py holds_files), the copy shows the same panel
(``copy_files``, drawn from the upload's ledger each time) and is listed with the answer cards (register_copy): the
upload's end and a 重新上传 repaint it whole (``repaint_copy``, app/artifacts.py refresh_answer_cards)."""

from __future__ import annotations

from collections.abc import Mapping
import dataclasses
import json
import time
from pathlib import Path
from types import SimpleNamespace

from covey.app.artifacts import over_page_fallback
from covey.app.card_lanes import clicked_message
from covey.app.channels.plain_presenter import (
    PlainPresenter,
    external_source_heading,
    is_external_channel,
    private_owner_chat,
    render_question_prompt,
    resolve_plain_channel,
)
from covey.core import ask_kinds, card_limits, decision_pack
from covey.core.card_sequence import file_card, reserve
from covey.core.checkpoint import QUESTION_ONLY_REPLY, checkpoint_reply_display, read_checkpoint
from covey.core.locks import resource_lock
from covey.cards import web_links
from covey.cards.pages import fits
from covey.cards.review import plain_markdown
from covey.cards.question_cards import (BY_LINE, LINKED_FIELDS, OTHERS, SCOPE_TOPIC_LINKS, SET_ASIDE, SOURCE_LINKS,
                                        SOURCE_TOTAL, SUMMARY_LINKED, WEB_URL, answer_notice_card, mirror_fit, output_pages,
                                        question_card, question_element, triage_element)
from covey.core import butler, by_line, memory_words, night_auto_advance, placement, projects, state_router, triage, waiting, web_sync
from covey.core.turn_source import PARTY_OWNER
from covey.core.jobs import find_job_record, job_field, job_key
from covey.core.state import read_json, read_object, write_private_text
from covey.core.store import update_question
from covey.core.message_ref import is_feishu_message_id, is_owner_direct_message_id
from covey.core.text import literal
from covey.core.topics import (find_topic_by_number, remember_topic_message, route_message, topic_exists, topic_file,
                               topic_label, topic_number_index, topic_title)
from covey.feishu.messenger import CardAbout, CardWriteOp, deliver_card

MIRROR_OUTPUT_BYTES = 12000  # A longer output goes on cards of its own before the top-level question card.
FEISHU_SOURCE_LIMIT = 3  # Feishu cards render at most 2 source chips plus total count; stop heavy scans once 3 are known.


def _resolve_thread_url(state_dir, topic_id: str, profile) -> str:
    """Resolve a Feishu applink opening ``topic_id``'s thread without network calls when ``profile`` is None."""
    from covey.app import topic_links

    fetch_fn = None if profile is not None else (lambda *_args, **_kw: {})
    thread_url, _ = topic_links.topic_thread_link(state_dir, topic_id, profile=profile, fetch=fetch_fn)
    if thread_url:
        return thread_url
    tdata = read_object(topic_file(Path(state_dir), topic_id))
    saved_thread = str(tdata.get("thread_id") or "").strip()
    tchat = str(tdata.get("chat_id") or "").strip()
    return topic_links.thread_link(tchat, saved_thread) if saved_thread and tchat else ""


def _escape_card_text(text: str) -> str:
    """Strip raw Markdown/secrets and escape ``text`` line-by-line while preserving real newlines."""
    lines = [line.strip() for line in plain_markdown(text).replace("\r\n", "\n").replace("\r", "\n").strip().split("\n")]
    return "\n".join(literal(line) for line in lines)


def _linkify_card_text(text: str, state_dir, chat_id: str, topic_id: str, profile) -> str:
    """Strip raw Markdown/secrets, escape ``text`` line-by-line (preserving real newlines) and turn active ``Txxxx``
    mentions into Feishu applinks; return '' when no link was added."""
    from covey.app import topic_links

    if not text or "T" not in text:
        return ""
    escaped = _escape_card_text(text)
    fetch_fn = None if profile is not None else (lambda *_args, **_kw: {})
    linked = topic_links.linkify(escaped, state_dir, chat_id, profile=profile, fetch=fetch_fn, skip=(topic_id,))
    return linked if linked != escaped else ""


def _path_exists(path: Path) -> bool:
    routed = state_router.routed_path_exists(path)
    return path.exists() if routed is None else routed


def _scope_topic_links(q: dict, state_dir, chat_id: str, profile, index=None) -> list[str]:
    """Turn ``deploy.topics`` / ``approval.topics`` on question ``q`` into clickable Feishu links (or escaped labels)."""
    raws: list[str] = []
    for scope_key in ("deploy", "approval"):
        scope = q.get(scope_key)
        if isinstance(scope, dict):
            for ref in scope.get("topics") or ():
                if isinstance(ref, str) and ref.strip() and ref.strip() not in raws:
                    raws.append(ref.strip())
    if not raws:
        return []
    out: list[str] = []
    for ref in raws:
        tid = ""
        if ref.upper().startswith("T") and ref[1:].isdigit():
            num = int(ref[1:])
            if index is not None:
                if chat_id:
                    tid = index.by_chat_num.get((chat_id, num), "")
                else:
                    found_pair = index.by_num.get(num)
                    tid = found_pair[0] if found_pair else ""
            else:
                found = find_topic_by_number(state_dir, ref, chat_id)
                if found:
                    tid = str(found["topic_id"])
        elif "/" not in ref and "\\" not in ref and not ref.startswith(".") and topic_exists(Path(state_dir), ref):
            tid = ref
        label = (topic_label(Path(state_dir), tid) if tid else "") or ref
        href = (_resolve_thread_url(state_dir, tid, profile) or web_links.conversation_url(tid)) if tid else ""
        out.append(f"[{literal(label)}]({href})" if href else literal(label))
    return out


def owner_view(ctx, record):
    """``record`` as its cards draw it (core/memory_words.py question_view): in the owner's private chat the memory short
    codes in its words are their entries' titles; the ids and the options' labels, which an answer is matched by, as they
    are. Also injects transient display provenance (``SOURCE_LINKS``, deep ``WEB_URL`` and linkified background text)
    for open pending forms only; settled cards skip those scans completely. The record itself is never changed."""
    from covey.app import topic_links
    from covey.app.web.web_pairing import resolve_question_sources

    view = memory_words.question_view(record, ctx.state_dir)
    extra = {}
    line = settled_by(ctx.state_dir, record)
    if line:
        extra[BY_LINE] = line
    if record.get("status") != "pending" or record.get("display_pending"):
        return {**view, **extra} if extra else view

    topic_id = str(record.get("topic_id") or "").strip()
    chat_id = str(record.get("chat_id") or "").strip()
    profile = getattr(ctx, "profile", None)
    project_id = ""
    if topic_id and projects.is_lead_topic(ctx.state_dir, topic_id, chat_id or None):
        lead_rec = projects.lead_record(ctx.state_dir, topic_id, chat_id or None)
        if isinstance(lead_rec, dict):
            project_id = str(lead_rec.get("id") or "")
    url = web_links.conversation_url(topic_id, project_id) or web_sync.page_url()
    if url:
        extra[WEB_URL] = url

    source_items, source_omitted = resolve_question_sources(
        record, topic_id, project=project_id, state=ctx.state_dir, limit=FEISHU_SOURCE_LIMIT,
    )
    if source_items:
        links = [
            {
                "number": src["number"],
                "title": src["title"],
                "thread_url": _resolve_thread_url(ctx.state_dir, src["topic_key"], profile),
                "web_url": web_links.conversation_url(src["topic_key"]),
            }
            for src in source_items
        ]
        extra[SOURCE_LINKS] = links
        extra[SOURCE_TOTAL] = len(links) + source_omitted

    # Batch-linkify summary and all question background fields in a single topic_links pass.
    slots: list[tuple[str, int, str, str]] = []
    raw_summary = view.get("summary")
    if isinstance(raw_summary, str) and raw_summary.strip() and "T" in raw_summary:
        slots.append(("summary", -1, "", _escape_card_text(raw_summary)))

    raw_qs = view.get("questions")
    if isinstance(raw_qs, list) and raw_qs:
        for idx, q in enumerate(raw_qs):
            if not isinstance(q, dict):
                continue
            pack = q.get("decision_pack") if isinstance(q.get("decision_pack"), dict) else {}
            for key in ("context", "background", "evidence", "cost"):
                if key == "cost":
                    text_val = (decision_pack.extract(q) or {}).get("cost")  # The one the card shows, wherever it is written.
                else:
                    text_val = pack.get(key) if (key != "context" and isinstance(pack.get(key), str) and pack[key].strip()) else q.get(key)
                if isinstance(text_val, str) and text_val.strip() and "T" in text_val:
                    slots.append(("field", idx, key, _escape_card_text(text_val)))

    linked_by_question: dict[int, dict[str, str]] = {}
    if slots:
        fetch_fn = None if profile is not None else (lambda *_args, **_kw: {})
        linked_all = topic_links.linkify_many(
            [escaped for _, _, _, escaped in slots],
            ctx.state_dir,
            chat_id,
            profile=profile,
            fetch=fetch_fn,
            skip=(topic_id,),
        )
        for (kind, idx, key, escaped), linked_val in zip(slots, linked_all):
            if linked_val != escaped:
                if kind == "summary":
                    extra[SUMMARY_LINKED] = linked_val
                else:
                    linked_by_question.setdefault(idx, {})[key] = linked_val

    if isinstance(raw_qs, list) and raw_qs:
        num_index = None
        updated_qs = []
        qs_changed = False
        for idx, q in enumerate(raw_qs):
            if not isinstance(q, dict):
                updated_qs.append(q)
                continue
            linked_fields = linked_by_question.get(idx) or {}
            has_scope = any(
                isinstance(q.get(sk), dict) and q[sk].get("topics")
                for sk in ("deploy", "approval")
            )
            if has_scope and num_index is None:
                num_index = topic_number_index(ctx.state_dir)
            scope_links = _scope_topic_links(q, ctx.state_dir, chat_id, profile, index=num_index) if has_scope else []
            if linked_fields or scope_links:
                qs_changed = True
                updated_qs.append({
                    **q,
                    **({LINKED_FIELDS: linked_fields} if linked_fields else {}),
                    **({SCOPE_TOPIC_LINKS: scope_links} if scope_links else {}),
                })
            else:
                updated_qs.append(q)
        if qs_changed:
            extra["questions"] = updated_qs
    return {**view, **extra} if extra else view


GROUP_CANCEL_REASONS = frozenset({"web_stop_group", "web_stop", "switched", "rewound"})


def settled_by(state_dir, record) -> str:
    """Who settled question ``record`` and when, "张三 · 14:05" (core/by_line.py), for a group's card to write in grey under
    what came of it; '' in a private chat, for a question still open, and for one a lead or the butler answered (the card says
    so itself). An answer or cancellation from the web page says "在网页上" after the time."""
    status, chat = record.get("status"), str(record.get("chat_id") or "")
    if status == "cancelled":
        reason = str(record.get("cancel_reason") or "")
        actor = str(record.get("cancelled_by_id") or "")
        if actor or reason in GROUP_CANCEL_REASONS or reason.endswith("_group"):
            where = by_line.WEB if reason.startswith("web_") else ""
            return by_line.line(state_dir, chat, actor, record.get("cancelled_at"), where)
        return ""
    by = record.get("answer_by") if isinstance(record.get("answer_by"), dict) else {}
    if status == SET_ASIDE or record.get("response_kind") == SET_ASIDE:
        return by_line.line(state_dir, chat, str(record.get("set_aside_by") or ""), record.get("set_aside_at"))
    if status not in ("submitting", "uncertain", "answered"):
        return ""
    if by.get("party") not in (None, "", PARTY_OWNER) and not record.get("answer_by_id"):
        return ""
    return by_line.line(state_dir, chat, str(record.get("answer_by_id") or ""), record.get("answered_at"),
                        by_line.WEB if by.get("channel") == "web" else "")


def _top_fit_from_view(ctx, view, files=None):
    """Build ``mirror_fit`` from an already-computed ``owner_view`` to avoid recomputing view links twice."""
    return mirror_fit(view, topic_label(ctx.state_dir, view["topic_id"]), view.get("mirror_output") or "",
                      ask=view.get("mirror_ask"), files=files)


def standalone_card(ctx, record):
    """The standalone card of ``record``, its topic named on it; drawn as the top-level copy when it
    is at the top level itself (``at_top``)."""
    view = owner_view(ctx, record)
    if view.get("at_top"):
        return _top_fit_from_view(ctx, view).card
    # In its topic's thread it opens with the topic's row, as the topic's other cards do (docs/ui.md 5.2 问题卡).
    return question_card(view, topic_label(ctx.state_dir, view["topic_id"]),
                         topic_title(ctx.state_dir, view["topic_id"]))


def top_card(ctx, record, files=None):
    """The top-level copy of ``record``'s card (``mirror``), its "你问" block as it was sent; ``files``: the asking
    turn's 产物 panel (QuestionDisplay.copy_files)."""
    return top_fit(ctx, record, files).card


def top_fit(ctx, record, files=None):
    """``top_card`` as cards/question_cards.py mirror_fit draws it: the card, and whether it holds all of it."""
    return _top_fit_from_view(ctx, owner_view(ctx, record), files)


QUESTION_CARD, QUESTION_COPY = "问题卡", "问题卡副本"
WEB_ANSWER = "，或到网页工作台答题"


def answer_where(ctx, record, *, copy=False, link=None) -> str:
    """Where the owner answers ``record``'s questions when a card of them could not be shown (feishu/messenger.py
    CardAbout ``where``): the card in the topic for its top-level copy (``copy``; ``link``, text -> text, makes its T
    number a link), else a reply in the topic, or at the top level for a question there itself; the web page too, the butler's
    and a lead's questions as every other (docs/web.md 答题)."""
    if copy:
        words = f"到 {topic_label(ctx.state_dir, record.get('topic_id') or '') or '话题'} 里的问题卡作答{WEB_ANSWER}"
        return link(words) if link else words
    return ("直接回复作答" if record.get("at_top") else "可以直接在话题里回复作答") + WEB_ANSWER


def owner_started(state_dir, job) -> bool:
    """Whether the turn ``job`` of a project's topic is the owner's own, not work its lead handed it: started by his message
    in the topic ("om_…") or by his answer to its question ("answer-<token>", one the lead did not answer for him,
    app/project/triage.py), an automatic retry followed back to where its chain began (app/butler/relay_targets.py origin_message). A
    turn the lead handed on (project_topic_start, project_topic_send: "main-…"), a wake-up or anything else the Bridge
    made up is not. Never raises."""
    from covey.app.butler.relay_targets import origin_message

    try:
        message = origin_message(state_dir, job)
    except Exception:  # noqa: BLE001 - as the lead's: nothing of the owner's is quoted
        return False
    if is_owner_direct_message_id(message):
        return True
    token = message.removeprefix("answer-") if message.startswith("answer-") else ""
    if not token or "/" in token or token.startswith("."):
        return False
    question = read_object(Path(state_dir) / "questions" / (token + ".json"))
    return bool(question) and triage.state(question) != triage.ANSWERED


def question_card_lock(path):
    """Orders the publishing and repainting of one question's card, in this process. It is held
    across the Feishu call; the cross-process record lock is taken inside it only to read and write."""
    return resource_lock('question-card', str(Path(path).absolute()))


_STATUS_RANK = {
    "pending": 0,
    "submitting": 1,
    "uncertain": 2,
    SET_ASIDE: 2,
    "answered": 3,
    "cancelled": 4,
    "superseded": 4,
}
_DELIVERY_RANK = {
    "": 0,
    "awaiting_ack": 1,
    "queued": 2,
    "running": 3,
    "waiting_user": 3,
    "done": 4,
    "failed": 4,
    "cancelled": 4,
    "interrupted": 4,
    "delivered": 4,
}


def _disk_record_newer(record: Mapping, disk: Mapping) -> bool:
    """Return True when the lock-free disk question record has advanced past ``record``."""
    if not disk or (record.get("token") and disk.get("token") and disk.get("token") != record.get("token")):
        return False
    rec_rev, disk_rev = record.get("revision"), disk.get("revision")
    if (isinstance(rec_rev, int) and not isinstance(rec_rev, bool)
            and isinstance(disk_rev, int) and not isinstance(disk_rev, bool)):
        if disk_rev != rec_rev:
            return disk_rev > rec_rev
    rec_rank = _STATUS_RANK.get(str(record.get("status") or ""), -1)
    disk_rank = _STATUS_RANK.get(str(disk.get("status") or ""), -1)
    if disk_rank != rec_rank:
        return disk_rank > rec_rank
    if disk.get("status") == "answered":
        rec_deliv = _DELIVERY_RANK.get(str(record.get("delivery_state") or ""), -1)
        disk_deliv = _DELIVERY_RANK.get(str(disk.get("delivery_state") or ""), -1)
        if disk_deliv != rec_deliv:
            return disk_deliv > rec_deliv
        if disk.get("continuation_job_id") and not record.get("continuation_job_id"):
            return True
    return False


class QuestionDisplay:
    """A Harness's question cards. Questions methods it uses are called through ``questions`` (the
    facade), so an override on the Questions instance still intercepts them."""

    def __init__(self, harness, *, runtime, messenger, cards, questions, artifacts=None) -> None:
        self.harness = harness
        self.runtime = runtime
        self.messenger = messenger
        self.voice = harness.voice
        self.cards = cards
        self.questions = questions
        self.artifacts = artifacts

    def commit_display(self, ctx, path, shown, **fields):
        """Record whether the form went out. A question cancelled or answered while it was being
        sent skipped its repaint (the form was not shown yet), so it is repainted now. A card 夜间自动推进 may answer that went
        out well after it was asked gets its whole wait from now (core/night_auto_advance.py on_show): repainted to say so."""
        now, moved = time.time(), False

        def committed(current):
            nonlocal moved
            after = {**current, "display_pending": not shown, **(fields if shown else {})}
            if not shown:
                return after
            told = night_auto_advance.on_show(after, now)
            moved = told is not after
            return told
        record = update_question(path, committed)
        if shown and (record.get("status") != "pending" or moved):
            self.questions.paint_question_state(ctx, record)
        return record

    def shown_on_page(self, ctx, record) -> bool:
        """The question shown on the web workbench alone: no Feishu card goes to its chat or to the owner (a deployment without
        Feishu, a 直答话题 opened in another channel's chat whose reply stays on the page). Its record says so (core/waiting.py
        WEB_ONLY), read as a card's message id is: without it the question waited for no one and held the topic's queue. True."""
        record[waiting.WEB_ONLY] = True
        path = ctx.state_dir / "questions" / (record["token"] + ".json")
        if _path_exists(path):
            update_question(path, lambda current: {**current, waiting.WEB_ONLY: True})
        return True

    def with_others(self, ctx, record):
        """``record`` with what else waits for the owner (``OTHERS``, never saved) once he has settled it himself (an
        answer, a 补充说明 alone, a message of the topic taken as one, 不处理; a feedback or a cancel is not one): the 看板's
        count (app/panels/overview.py waiting_count), in the chat that has a 看板 card (the private chat, a personal group)
        only; the record as it was when nothing else waits or the count cannot be read."""
        if record.get("status") not in ("answered", SET_ASIDE) or record.get("response_kind") == "feedback":
            return record
        chat, access = record.get("chat_id") or "", self.runtime.access
        if not chat or chat != access.notify_chat() and chat not in getattr(access, "agent_groups", ()):
            return record
        try:
            from covey.app.panels.overview import waiting_count  # Not at start: a task runner never needs 手上的事 until it paints.

            # The private chat's 等你 has 整理专项's proposals too, as its 看板 counts them; a group's has none.
            waiting = waiting_count(ctx.state_dir, chat, time.time(), proposals=chat not in getattr(access, "agent_groups", ()))
        except Exception as exc:  # noqa: BLE001 - the card without its line
            self.runtime.log(f"waiting count unreadable: {type(exc).__name__}")
            return record
        return {**record, OTHERS: {"n": waiting, "board": True}} if waiting else record

    def paint(self, ctx, record):
        if record.get("status") != "pending":
            router = getattr(self.runtime, "text_router", None)
            tok = str(record.get("token") or "")
            if router is not None and tok:
                router.mark_question_closed_everywhere(tok)
        if is_external_channel(record, ctx) and not record.get("delivery_chat_id"):
            return
        record = self.with_others(ctx, record)
        if record.get("display_pending") or (record.get("body_delivery_required")
                and not self.questions.checkpoints.result_delivered(ctx, record)):
            return
        # The card clicked first (an answer on the top-level copy): the owner sees it change a CardKit write (~0.3 s) sooner.
        mirror_first = bool(record.get("mirror_message_id")) and clicked_message() == record["mirror_message_id"]
        try:
            if mirror_first:
                self.paint_mirror(ctx, record)
            if record.get("question_message_id"):
                self.questions.paint_standalone_question(ctx, record)
                if not mirror_first:
                    self.paint_mirror(ctx, record)
                return
            with self.runtime.jobs.lock:
                job = self.runtime.jobs.by_id.get(int(record["job_id"]))
                if job and (job.topic_id != ctx.topic_id or job.chat_id != record["chat_id"]):
                    job = None
            if job:
                self.cards.set_task_element(ctx, job, question_element(owner_view(ctx, record)))
            elif record.get("card_id"):
                original = self.harness.topic_record(ctx, record["chat_id"], record["job_id"])
                if original:
                    self.cards.update_record_panel(ctx, record["chat_id"], "answer-state-" + str(time.time_ns()),
                        {"message_id": original.get("card_message_id", "")}, original, question_element(owner_view(ctx, record)))
            if not mirror_first:
                self.paint_mirror(ctx, record)
        except Exception as exc:  # noqa: BLE001 - answer delivery is independent from UI
            self.runtime.log(f"Answer state display failed: {exc}")

    def paint_task_card(self, ctx, record):
        """The question's element on its task's card, drawn as the record says now (the task's live card, or the record's card
        when the task is gone): what a question the lead held shows once it is the owner's (app/project/triage.py). Raises on a card
        that cannot be written; the caller says so in the log."""
        with self.runtime.jobs.lock:
            job = self.runtime.jobs.by_id.get(int(record["job_id"]))
            if job and (job.topic_id != ctx.topic_id or job.chat_id != record["chat_id"]):
                job = None
        drawn = owner_view(ctx, record)
        element = triage_element(drawn) if triage.state(record) == triage.ESCALATED and record.get("status") == "pending" else question_element(drawn)
        if job:
            self.cards.set_task_element(ctx, job, element)
        elif record.get("card_id"):
            original = self.harness.topic_record(ctx, record["chat_id"], record["job_id"])
            if original:
                self.cards.update_record_panel(ctx, record["chat_id"], "answer-state-" + str(time.time_ns()),
                    {"message_id": original.get("card_message_id", "")}, original, element)

    @staticmethod
    def _asked_target(ctx, job, target):
        """Whose words and link the copy's "你问" block has: those of the request the butler started or handed
        ``job`` on with (app/butler/relay_targets.py relay_target), as its relay's block has, the second topic of one message
        linking to its own root (S6); else the latest request on the topic (``target``, kind "follow": a turn the
        owner started there, its own words)."""
        from covey.app.butler.relay_targets import relay_target

        try:
            return relay_target(ctx.state_dir, job) or target
        except Exception:  # noqa: BLE001 - the block as for a turn the owner started
            return target

    def member_speaker(self, ctx, record, job=None):
        """The speaker line atop a project topic's question copy at the top level for work its lead handed it: the topic
        asks (cards/answer_card.py ask_block, ``doing`` member) and quotes nothing, the words would be the lead's. The
        line opens the topic's thread at the question (its card, else the asking turn's card, app/turns/answer_cards.py
        ask_url), as an ordinary topic's copy does; None when the topic cannot be named."""
        from covey.app.turns.answer_cards import ask_url, avatar, speaker
        from covey.cards.answer_card import ask_block

        topic, chat = str(record.get("topic_id") or ""), str(record.get("chat_id") or "")
        who = speaker(ctx.state_dir, topic, chat, self.runtime.log)
        if not who:
            return None
        picture = avatar(ctx.state_dir, topic, chat, getattr(ctx, "profile", None), self.runtime.log)
        turn = job if job is not None else {"chat_id": chat, "topic_id": topic, "job_id": record.get("job_id")}
        try:
            url = ask_url(ctx.state_dir, turn, topic_id=topic, at=[m for m in (str(record.get("question_message_id") or ""),) if m],
                          profile=getattr(ctx, "profile", None), log=self.runtime.log)
        except Exception as exc:  # noqa: BLE001 - the line without its link, said
            self.runtime.log(f"question copy link failed token={str(record.get('token') or '')[:10]}: {type(exc).__name__}")
            url = ""
        return ask_block("", who=who, doing="member", avatar=picture, url=url)

    def member_ask(self, ctx, record, job=None):
        """The row atop a project topic's question copy (T658: it could not be clicked, and a turn the owner started there
        lost his words): a turn of the owner's own in that topic (``owner_started``: his message there or his answer to its
        question) quotes him as an ordinary topic's copy does (relay_targets.ask_for: 你问 / 你答, the line that opens, the
        link into the thread at the question); a turn the lead handed it says so (``member_speaker``)."""
        from covey.app.butler.relay_targets import ask_for

        topic = str(record.get("topic_id") or "")
        if job is not None and owner_started(ctx.state_dir, job):
            ask = ask_for(ctx.state_dir, job, {"kind": "follow", "topic_id": topic}, ctx.profile,
                          at=str(record.get("question_message_id") or ""), log=self.runtime.log, doing="waiting")
            if ask:
                return ask
        return self.member_speaker(ctx, record, job)

    @staticmethod
    def _answer_at_top(ctx, record, place, job=None) -> bool:
        """Whether this turn's reply was already sent straight to the chat's top level (``row.answer`` TOP):
        the top-level question copy then leaves out ``mirror_output`` and skips ``output_apart`` so the reply
        is not posted twice. Live and paused native questions whose body did not go to the top level keep it."""
        if place.row.answer != placement.TOP:
            return False
        if record.get("native_live_question") is True or record.get("native_paused_question") is True:
            return False
        key = str(record.get("job_key") or "")
        if not key and job is not None:
            mid = str(job_field(job, "message_id") or "")
            key = job_key(mid, job_field(job, "job_id")) if mid else ""
        saved = find_job_record(ctx.state_dir, key) if key else None
        if not saved and isinstance(job, Mapping):
            saved = job
        if not saved or saved.get("paused_question_delivery") is not None:
            return False
        if is_feishu_message_id(saved.get("answer_message_id")):
            return True
        return saved.get("delivery_ok") is True and saved.get("verified_reply_authorized") is True

    # The top-level copy of a 话题区's question.
    def mirror(self, ctx, record, output="", job=None, *, quiet=False):
        """Show the pending question ``record`` at the top level too, once, when its topic is a 话题区, or the butler's
        , whose card is in the owner's message's thread (core/placement.py question_copy); its message id,
        '' when it is not shown there (another topic, no butler request it came from, already tried). Threaded,
        it is a message of its own with a "你问" block (``job``: the turn that asks), quoting no card. Each try is one
        log line ``main relay state=… outcome=question``, as a relay's (app/butler/relay_send.py send_once). A copy that could
        not be shown gets one line in its place, saying why and where to answer (``answer_where``), unless ``quiet``: the
        caller's 等你 relay follows and says that (app/butler/butler_relay.py after_turn). When the turn's reply already
        went straight to the chat's top level (``_answer_at_top``), the copy omits ``mirror_output`` and skips
        ``output_apart``."""
        from covey.app.butler.relay_targets import area_target, ask_for

        if is_external_channel(record, ctx) and not record.get("delivery_chat_id"):
            return ""
        chat, token = record.get("chat_id") or "", record.get("token") or ""
        from covey.app.access import topic_feishu_deliverable
        if not topic_feishu_deliverable(
            getattr(self.runtime, "access", None), ctx.state_dir, chat, str(record.get("topic_id") or ""),
        ):
            return ""  # No Feishu here (the page shows the question), or a quiet branch / outside 直答话题.
        place = placement.plan(ctx.state_dir, {"topic_id": record.get("topic_id"), "chat_id": chat})
        if (not place.row.question_copy or record.get("status") != "pending" or record.get("display_pending")):
            return ""
        target = (area_target(ctx.state_dir, record["topic_id"], chat) if place.traits.relays
                  else {"chat_id": chat, "reply_to": "", "label": "", "kind": "main"})
        if not target and place.role == placement.MEMBER_ROLE:
            # A project's topic was opened by its lead, never by a request of the butler, so it has no 话题区 target:
            # its question goes to the top level all the same (core/placement.py: only a question that reaches the
            # owner is copied there).
            target = {"chat_id": chat, "reply_to": "", "label": "", "kind": "member", "topic_id": record["topic_id"]}
        if not target:
            return ""
        # A member's turn the lead asked for quotes no words of the owner's (they would be the lead's), only who asks,
        # "T46 标题 办负责人派的事，要你定" (cards/answer_card.py says, docs/ui.md 5.3); one the owner started in the topic
        # quotes him (``member_ask``). Either row opens the topic's thread.
        if target["kind"] == "member":
            ask = self.member_ask(ctx, record, job)
        else:
            ask = (ask_for(ctx.state_dir, job, self._asked_target(ctx, job, target) if place.traits.relays else target,
                           ctx.profile, at=str(record.get("question_message_id") or ""), log=self.runtime.log,
                           doing="waiting")
                   if place.row.ask_block and job is not None else None)
        reply_to = "" if place.row.question_copy == placement.TOP else target["reply_to"]
        path = ctx.state_dir / "questions" / (token + ".json")
        text = "" if self._answer_at_top(ctx, record, place, job) else str(output or "").strip()
        apart = len(text.encode("utf-8")) > MIRROR_OUTPUT_BYTES
        # Precompute owner_view once outside question_card_lock so mirror sizing and card publishing never double-scan.
        base_view = owner_view(ctx, record)
        with question_card_lock(path):
            files, drawn = self.copy_files(ctx, record)
            fit = None
            if text and not apart:
                # The copy with the output on it past a card's room (the owner's words, many long questions, samples,
                # 产物): the output goes apart first, before a sample is left out (mirror_fit ``whole``), so the copy
                # itself is never refused and shows what it can.
                fit = _top_fit_from_view(ctx, {**base_view, "mirror_output": text, **({"mirror_ask": ask} if ask else {})}, files)
                apart = not (fit.whole and fits(fit.card, cardkit=True))
            before_unchanged = False

            def _mark_creating(r):
                nonlocal before_unchanged
                if r.get("mirror_state"):
                    return None
                before_unchanged = (
                    r.get("revision") == record.get("revision")
                    and r.get("status") == base_view.get("status")
                    and bool(r.get("display_pending")) == bool(record.get("display_pending"))
                )
                return {**r, "mirror_state": "creating", "mirror_output": "" if apart else text,
                        **({"mirror_ask": ask} if ask else {})}

            current = update_question(path, _mark_creating)
            if current is None:
                return ""
            top = dataclasses.replace(ctx, reply_to_message_id=reply_to)
            if apart:
                self.output_apart(ctx, current, text, ask, reply_to)
            sent = []

            def remember(mid):
                sent.append(mid)
                mapping = ctx.state_dir / "browse-cards" / (self.voice.safe_key(mid) + ".json")
                saved = read_json(mapping)
                saved["question_token"] = token
                write_private_text(mapping, json.dumps(saved))
                update_question(path, lambda r: {**r, "mirror_message_id": mid, "mirror_card_id": saved["card_id"]})
                # A quote of it goes to the topic; a reply to it stays where the topic's replies go.
                route_message(ctx.state_dir, chat, mid, record["topic_id"], holder=record["topic_id"])

            about = CardAbout(QUESTION_COPY, quiet=quiet, where=lambda: answer_where(
                ctx, record, copy=True, link=lambda words: self.linked(ctx, chat, words)))
            if before_unchanged and not apart and fit is not None:
                card = fit.card
            elif before_unchanged:
                synced_view = {
                    **base_view,
                    **{k: current[k] for k in ("mirror_state", "mirror_output", "mirror_ask") if k in current},
                }
                card = _top_fit_from_view(ctx, synced_view, files).card
            else:
                card = top_card(ctx, current, files)
            try:
                self.messenger.publish_card(top, chat, "question-top-" + token, card,
                                            on_sent=remember, voice=self.voice, about=about)
            except Exception as exc:  # noqa: BLE001 - as unconfirmed: never sent again
                self.runtime.log(f"question top-level copy failed token={token[:10]}: {type(exc).__name__}")
            latest = update_question(path, lambda r: {**r, "mirror_state": "sent" if sent else "uncertain"})
            if sent and files is not None:
                self.listed_copy(ctx, latest or current, drawn)
        self.runtime.log(f"main relay state={'sent' if sent else 'uncertain'} outcome=question job=#{record.get('job_id')}"
                         f" kind={target.get('kind')} token={token[:10]} message={(sent[0] if sent else '')[-8:]}")
        return sent[0] if sent else ""

    @staticmethod
    def linked(ctx, chat, words):
        """``words`` with their T numbers links to their topics (app/topic_links.py linkify); never raises."""
        from covey.app.topic_links import linkify

        return linkify(words, ctx.state_dir, chat, profile=ctx.profile)

    def output_apart(self, ctx, record, text, ask, reply_to):
        """What the turn wrote before it asked (``text``), above the top-level copy of the question ``record`` when the
        copy cannot hold it too (``mirror``): on cards of its own sent before it (cards/question_cards.py output_pages:
        the copy's row on each, "1/2" in it, the owner's words that open under the first), its T numbers links
        (app/butler/relay_send.py linked; the topic's own plain, the row opens it), each card the topic's message, a quote of it
        going to the topic as a quote of the copy does (app/butler/relay_send.py remember_sent). Sent once, with the copy (its
        mirror_state); never raises: the copy goes all the same."""
        from covey.app.butler.relay_send import linked, remember_sent
        from covey.feishu.message_request import optimize_markdown

        chat, token, topic = str(record.get("chat_id") or ""), str(record.get("token") or ""), str(record.get("topic_id") or "")
        skip, sent = (topic,), []
        try:
            text = memory_words.for_chat(text, ctx.state_dir, chat)  # Display only, as Markdown before it is a card.
            label = topic_label(ctx.state_dir, topic)
            link_fn = lambda words: linked(ctx.state_dir, chat, None, words, ctx.profile, skip=skip)[1]
            finish_fn = lambda built: linked(ctx.state_dir, chat, built, "", ctx.profile, skip=skip)[0]
            cut = output_pages(optimize_markdown(text, step_headings=False), label, ask, link=link_fn, finish=finish_fn)
            if len(cut.pages) > card_limits.MAX_PAGES:
                # Past MAX_PAGES cards: send the full output as a file first so the
                # capped conclusion card never leaves a dangling file pointer.
                artifacts = self.artifacts or (self.questions.artifacts if self.questions is not None else None)
                file_ctx = (dataclasses.replace(ctx, reply_to_message_id=reply_to)
                            if dataclasses.is_dataclass(ctx)
                            else SimpleNamespace(state_dir=ctx.state_dir, profile=getattr(ctx, "profile", None),
                                                 workdir=getattr(ctx, "workdir", ctx.state_dir),
                                                 reply_to_message_id=reply_to))
                file_job = SimpleNamespace(message_id=f"question-output-{token}",
                                           job_id=int(record.get("job_id") or 0),
                                           chat_id=chat, reply_to_message_id=reply_to)
                overflow = over_page_fallback(cut.pages, text, send_file=True, artifacts=artifacts,
                                              ctx=file_ctx, job=file_job)
                cut = output_pages(optimize_markdown(overflow.body, step_headings=False), label, ask,
                                   link=link_fn, finish=finish_fn)
            pages = cut.pages[:card_limits.MAX_PAGES]
            for n, page in enumerate(pages, 1):
                key = self.voice.key("question-top-output", token if n == 1 else f"{token}-p{n}")
                if not self.messenger.send_message(ctx.profile, chat, page.text, key, reply_to_message_id=reply_to,
                                                   voice=self.voice, card=page.card, on_sent=sent.append):
                    self.runtime.log(f"question top-level output not confirmed token={token[:10]} card={n}/{len(pages)}")
                    break
        except Exception as exc:  # noqa: BLE001 - the copy goes all the same
            self.runtime.log(f"question top-level output failed token={token[:10]}: {type(exc).__name__}")
        remember_sent(ctx.state_dir, chat, topic, sent, skip_errors=True)

    def paint_mirror(self, ctx, record):
        """Repaint the top-level copy of ``record``'s card as the card in the topic is: answering either folds both.
        Its 产物 as the upload stands now (``copy_files``); whether it was written."""
        mid = record.get("mirror_message_id")
        if not mid:
            return False
        path = ctx.state_dir / "browse-cards" / (self.voice.safe_key(mid) + ".json")
        qpath = ctx.state_dir / "questions" / (str(record.get("token") or "") + ".json")
        files = drawn = None
        active = record
        try:
            # Build owner_view and initial card outside the cross-process card lock so heavy lookups never block card writes.
            view = owner_view(ctx, active)
            files, drawn = self.copy_files(ctx, active)
            card = _top_fit_from_view(ctx, view, files).card
            with resource_lock("card", record.get("mirror_card_id") or mid):
                # Lock-free disk re-read prevents a slower cross-process repaint from overwriting a newer revision.
                disk = read_object(qpath) if record.get("token") else {}
                record_changed = _disk_record_newer(active, disk)
                if record_changed:
                    if OTHERS in active and disk.get("status") in ("answered", SET_ASIDE) and disk.get("response_kind") != "feedback":
                        disk = {**disk, OTHERS: active[OTHERS]}
                    active = disk
                    view = owner_view(ctx, active)
                # Re-check upload ledger under the card lock: a repaint racing upload completion still draws the final state.
                latest_files, latest_drawn = self.copy_files(ctx, active)
                if record_changed or latest_drawn != drawn or latest_files != files:
                    files, drawn = latest_files, latest_drawn
                    card = _top_fit_from_view(ctx, view, files).card
                saved = read_json(path)
                if saved.get("question_token") != record.get("token"):
                    raise ValueError("问题卡片归属不一致")
                sequence = reserve(file_card(path, saved))
                result = deliver_card(self.messenger, CardWriteOp.PUT, ctx.profile, card_id=saved["card_id"],
                                      card=card, sequence=sequence,
                                      key=f"question-top-{record['token']}-{sequence}")
            if not result.ok:
                raise RuntimeError("顶层问题卡更新未确认")
        except Exception as exc:  # noqa: BLE001 - the card in the topic is the record's
            self.runtime.log(f"question top-level copy repaint failed: {type(exc).__name__}: {exc}")
            return False
        if files is not None:
            self.listed_copy(ctx, active, drawn, check=False)
        return True

    def copy_card(self, ctx, record):
        """``record``'s top-level copy as it is drawn everywhere (a send, a repaint, a click redrawing it): with its
        turn's 产物 (``copy_files``)."""
        return top_card(ctx, record, self.copy_files(ctx, record)[0])

    def copy_files(self, ctx, record):
        """(the 产物 panel, the upload's status it shows) for ``record``'s top-level copy: the asking turn's
        (``job_key``), as its answer card in the topic shows them (app/artifacts.py answer_files), only when that
        card shows them (app/turns/answer_cards.py holds_files: not a turn still running, whose question asks mid-turn;
        a native question asked mid-turn gets them on a repaint once its turn's answer card is out); (None, None)
        otherwise, for a question at the top level itself (``at_top``: its answer card has them) and for the butler's
         own (its answer card is at the top level already)."""
        key = str(record.get("job_key") or "")
        if not key or record.get("at_top") or butler.is_butler_topic(record.get("topic_id"), record.get("chat_id")):
            return None, None
        from covey.app.turns import answer_cards
        from covey.app.artifacts import answer_files
        try:
            if not answer_cards.holds_files(ctx.state_dir, key):
                return None, None
            job = find_job_record(ctx.state_dir, key)
            panel = answer_files(ctx.state_dir, job, str(record.get("topic_id") or ""), self.voice) if job else None
            ledger = answer_cards.ledger_of(ctx.state_dir, job, self.voice) if panel is not None else None
            return panel, (ledger or {}).get("status")
        except Exception as exc:  # noqa: BLE001 - the copy without them
            self.runtime.log(f"question top-level copy 产物 unavailable: {type(exc).__name__}")
            return None, None

    def listed_copy(self, ctx, record, drawn, *, check=True):
        """The copy of ``record`` drawn with its turn's 产物 at the upload's status ``drawn``, listed with that turn's
        answer cards (app/turns/answer_cards.py register_copy). ``check``: just sent, so an upload that ended in between
        (its refresh did not know the copy yet) is painted now, once, not left at 上传中."""
        from covey.app.turns import answer_cards
        try:
            answer_cards.register_copy(ctx.state_dir, record["job_key"], record["mirror_message_id"], record["token"],
                                       drawn)
            if check and self.copy_files(ctx, record)[1] != drawn:
                self.paint_mirror(ctx, record)
        except Exception as exc:  # noqa: BLE001 - the copy is out; its 产物 may lag
            self.runtime.log(f"question top-level copy 产物 not listed: {type(exc).__name__}")

    def repaint_copy(self, ctx, token):
        """Repaint the top-level copy of the question ``token`` from its record as it is now (app/artifacts.py,
        once the upload of its turn's 产物 ended or after a 重新上传); never raises."""
        path = ctx.state_dir / "questions" / (str(token) + ".json")
        try:
            with question_card_lock(path):
                if not _path_exists(path):
                    return False
                return self.paint_mirror(ctx, read_json(path))
        except Exception as exc:  # noqa: BLE001 - the copy keeps its 重新上传
            self.runtime.log(f"question top-level copy repaint failed: {type(exc).__name__}")
            return False

    def show_answer_notice(self, ctx, chat, token, text, mid):
        """An answer that cannot be submitted yet is reported on one small card; when the answer
        goes through, that card says so instead of leaving a stale error behind."""
        path = ctx.state_dir / "questions" / (token + ".json")
        card = answer_notice_card(f"**回答还没提交**：{text}。改好后在问题卡上再点“提交回答”。")
        source = read_json(path).get("answer_notice_message_id")
        if source and self.cards.repaint_browse_card(ctx, chat, mid, source, card):
            return

        def remember(message_id):
            update_question(path, lambda current: {**current, "answer_notice_message_id": message_id})
        if not self.messenger.publish_card(ctx, chat, mid, card, on_sent=remember, voice=self.voice,
                                           about=CardAbout("回答提示", quiet=True)):  # The line below says it.
            self.messenger.reply(ctx, chat, f"回答还没提交：{text}", self.voice.key("answer-incomplete", mid), voice=self.voice)

    @staticmethod
    def ask_block_for(ctx, record, log=None):
        """The "你问" block ({} without one) when ``record``'s standalone card goes to the chat's top level itself, a
        message of its own drawn as the top-level copy (``top_card``): the question of a quiet butler turn whose
        card has not gone out (core/placement.py Row.quiet, ``aside``), so asking opens no thread and needs no copy
        (``mirror``); None for any other question (a 直答话题's asks in its thread)."""
        key = str(record.get("job_key") or "")
        job = find_job_record(ctx.state_dir, key) if key else None
        if (not job or not placement.aside(ctx.state_dir, job)
                or (not placement.cardless(ctx.state_dir, job) and is_feishu_message_id(job.get("card_message_id")))):
            return None
        from covey.app.turns.answer_cards import asked
        try:
            return asked(ctx.state_dir, job, profile=ctx.profile, log=log, doing="waiting") or {}
        except Exception:  # noqa: BLE001 - the card without it
            return {}

    # The standalone question card: its address survives task completion and restart.
    def publish(self, ctx, record, *, visible=None):
        top = None if record.get("at_top") else self.ask_block_for(ctx, record, self.runtime.log)
        moved = {}
        if top is not None:
            moved = {"at_top": True, "mirror_state": "at_top", **({"mirror_ask": top} if top else {})}
            record.update(moved)
            visible = {**visible, **moved} if visible else None
        if record.get("at_top"):
            ctx = dataclasses.replace(ctx, reply_to_message_id="")

        def remember(mid):
            mapping = ctx.state_dir / 'browse-cards' / (self.voice.safe_key(mid) + '.json')
            saved = read_json(mapping)
            saved['question_token'] = record['token']
            write_private_text(mapping, json.dumps(saved))
            address = {'question_message_id': mid, 'card_id': saved['card_id'], **moved}
            record.update(address)
            # Persist the address before the publishing caller marks the form visible. Only the
            # address: an answer submitted while the card was being sent must not be written over.
            path = ctx.state_dir / 'questions' / (record['token'] + '.json')
            with resource_lock('question', path):
                if _path_exists(path):
                    update_question(path, lambda current: {**current, **address})
                else:
                    write_private_text(path, json.dumps(record, ensure_ascii=False))

        return self.messenger.publish_card(ctx, record['chat_id'], 'question-' + record['token'],
                                           standalone_card(ctx, visible or record), on_sent=remember, voice=self.voice,
                                           about=CardAbout(QUESTION_CARD, where=answer_where(ctx, record)))

    def _private_draft_text(self, ctx, record, job=None) -> str:
        """Read the best available draft text (preferring persisted polished text) for a private owner card."""
        job_rec = find_job_record(ctx.state_dir, str(record.get("job_key") or "")) or {}
        raw_draft = (
            str(getattr(job, "polished_final_text", "") or "").strip()
            or str(job_rec.get("polished_final_text") or "").strip()
            or str(job_rec.get("final_text") or "").strip()
        )
        if not raw_draft or raw_draft == QUESTION_ONLY_REPLY:
            return ""
        cp_path = str(getattr(job, "checkpoint_path", "") or job_rec.get("checkpoint_path") or "").strip()
        q_summary = str(read_checkpoint(Path(cp_path)).get("question") or "") if cp_path else ""
        cleaned = checkpoint_reply_display(raw_draft, q_summary, True).strip()
        return "" if cleaned == QUESTION_ONLY_REPLY else cleaned

    def publish_private_external(self, ctx, record, *, visible=None, job=None) -> bool:
        """Deliver an isolated external session's question privately to the owner's Feishu DM (or web workbench).

        Never posts anything back to the originating external conversation. In pure-web mode (no deliverable
        official Feishu DM), returns True so the question stays available in the web workbench.
        """
        owner_chat = private_owner_chat(self.runtime)
        if not owner_chat:
            return self.shown_on_page(ctx, record)
        heading = external_source_heading(ctx.state_dir, str(record.get("topic_id") or ""))
        lead = f"来源：{heading}（仅私密发给你本人确认，不会发到原外部会话）"
        draft = self._private_draft_text(ctx, record, job=job)
        full_output = f"{lead}\n\n{draft}" if draft else lead
        top_ctx = dataclasses.replace(ctx, reply_to_message_id="")
        label = topic_label(ctx.state_dir, str(record.get("topic_id") or "")) or "话题"
        card_output = full_output
        probe = {**(visible or record), "at_top": True, "delivery_chat_id": owner_chat,
                 "mirror_state": "at_top", "mirror_output": full_output}
        if draft and (len(full_output.encode("utf-8")) > MIRROR_OUTPUT_BYTES or not top_fit(top_ctx, probe).whole):
            paged = output_pages(full_output, label)
            for idx, page in enumerate(paged.pages):
                self.messenger.publish_card(
                    top_ctx, owner_chat, f"ext-question-out-{record['token']}-{idx}", page.card,
                    voice=self.voice, about=CardAbout("外部话题草稿", quiet=True),
                )
            card_output = lead
        moved = {
            "at_top": True,
            "delivery_chat_id": owner_chat,
            "mirror_state": "at_top",
            "mirror_output": card_output,
        }
        record.update(moved)
        drawn = {**(visible or record), **moved}

        def remember(mid):
            mapping = ctx.state_dir / 'browse-cards' / (self.voice.safe_key(mid) + '.json')
            saved = read_json(mapping)
            saved['question_token'] = record['token']
            saved['delivery_chat_id'] = owner_chat
            write_private_text(mapping, json.dumps(saved))
            remember_topic_message(ctx.state_dir, record['topic_id'], owner_chat, mid)
            address = {'question_message_id': mid, 'card_id': saved['card_id'], **moved}
            record.update(address)
            path = ctx.state_dir / 'questions' / (record['token'] + '.json')
            with resource_lock('question', path):
                if _path_exists(path):
                    update_question(path, lambda current: {**current, **address})
                else:
                    write_private_text(path, json.dumps(record, ensure_ascii=False))

        return bool(self.messenger.publish_card(
            top_ctx, owner_chat, 'question-' + record['token'],
            standalone_card(top_ctx, drawn), on_sent=remember, voice=self.voice,
            about=CardAbout(QUESTION_CARD, where=answer_where(top_ctx, record)),
        ))

    def publish_plain(self, ctx, record, visible=None) -> bool:
        """Deliver question 1 of N as numbered plain text and register it with ``TextInteractionRouter``."""
        source = record
        route = resolve_plain_channel(self.runtime, source, ctx)
        if route is None and record.get("job_key"):
            job_rec = find_job_record(ctx.state_dir, str(record["job_key"]))
            if job_rec:
                route = resolve_plain_channel(self.runtime, job_rec, ctx)
        if route is None:
            return False
        adapter, target = route
        drawn = visible or record
        questions = [q for q in (drawn.get("questions") or ()) if isinstance(q, Mapping)]
        if not questions:
            return True
        token = str(record.get("token") or "")
        approval_code = str(record.get("approval_code") or "").strip()
        has_high_risk = any(ask_kinds.question_kind(q) in ask_kinds.HIGH_RISK for q in questions)
        if has_high_risk and not approval_code:
            approval_code = f"A{token[:4].upper()}"
            path = ctx.state_dir / "questions" / (token + ".json")
            with resource_lock("question", path):
                if _path_exists(path):
                    update_question(path, lambda current: {**current, "approval_code": approval_code})
        label = topic_label(ctx.state_dir, record.get("topic_id") or "")
        prompt_text = render_question_prompt(
            questions[0],
            index=1,
            total=len(questions),
            topic_label=label,
            approval_code=approval_code,
        )
        presenter = getattr(self.runtime, "plain_presenter", None) or PlainPresenter()
        report = presenter.deliver_text(
            adapter,
            target,
            delivery_key=f"ask:{token}:q0",
            text=prompt_text,
            kind="ask",
        )
        if not report.ok:
            return False
        # Said in that chat, with no card's message id to say so: the question waits for the owner there and on the page as a
        # card's does (core/waiting.py PLAIN_SHOWN). Not ``WEB_ONLY``: the words of that chat answer it.
        record[waiting.PLAIN_SHOWN] = True
        path = ctx.state_dir / "questions" / (token + ".json")
        with resource_lock("question", path):
            if _path_exists(path):
                update_question(path, lambda current: {**current, waiting.PLAIN_SHOWN: True})
        router = getattr(self.runtime, "text_router", None)
        if router is not None:
            router.register_pending_question(
                adapter.channel_id,
                target.chat_id,
                question_token=token,
                question=questions[0],
                topic_id=str(record.get("topic_id") or ""),
                topic_label=label,
                approval_code=approval_code,
                questions=questions,
                question_index=0,
                chat_scope_id=str(record.get("chat_id") or ""),
            )
        return True

    def paint_standalone(self, ctx, record):
        mid = record['question_message_id']
        path = ctx.state_dir / 'browse-cards' / (self.voice.safe_key(mid) + '.json')
        qpath = ctx.state_dir / 'questions' / (str(record.get('token') or '') + '.json')
        allowed_chats = {record['chat_id']}
        if record.get('delivery_chat_id'):
            allowed_chats.add(record['delivery_chat_id'])
        # Build the card outside the cross-process card lock so card construction never blocks sequence reservation/delivery.
        card = standalone_card(ctx, record)
        with resource_lock('card', record['card_id']):
            # Lock-free disk re-read prevents a slower cross-process repaint from overwriting a newer revision.
            disk = read_object(qpath) if record.get('token') else {}
            if _disk_record_newer(record, disk):
                if OTHERS in record and disk.get('status') in ('answered', SET_ASIDE) and disk.get('response_kind') != 'feedback':
                    disk = {**disk, OTHERS: record[OTHERS]}
                card = standalone_card(ctx, disk)
            saved = read_json(path)
            if (saved.get('card_id') != record['card_id'] or saved.get('topic_id') != ctx.topic_id
                    or saved.get('chat_id') not in allowed_chats or saved.get('question_token') != record['token']):
                raise ValueError('问题卡片归属不一致')
            # Reserve even a failed update's sequence: its network outcome may be unknown.
            sequence = reserve(file_card(path, saved))
            result = deliver_card(self.messenger, CardWriteOp.PUT, ctx.profile, card_id=saved['card_id'],
                                  card=card, sequence=sequence,
                                  key=f"question-{record['token']}-{sequence}")
            if not result.ok:
                raise RuntimeError('问题卡片更新未确认')

    def update_continuation(self, ctx, job, status):
        if not job.message_id.startswith('answer-') or status not in {'running', 'done', 'failed', 'cancelled', 'waiting_user', 'interrupted'}:
            return
        token = job.message_id.removeprefix('answer-')
        path = ctx.state_dir / 'questions' / (token + '.json')

        def moved_on(record):
            if (record.get('topic_id') != ctx.topic_id or record.get('chat_id') != job.chat_id
                    or record.get('continuation_job_id') != job.job_id or record.get('delivery_state') == status):
                return None
            return {**record, 'delivery_state': status}
        # Persist the continuation state transition under the short record lock first so card repaints never stall it.
        with resource_lock('question', path):
            if not _path_exists(path):
                return
            record = update_question(path, moved_on, expected={'answered'})
        if record:
            self.questions.paint_later(ctx, path)
