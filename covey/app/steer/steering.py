"""Supplements (补充) to a task of this topic: which task takes one, and how it gets there.

``steer_stage`` is the one reading of a task's flags, and each stage decides what a supplement
does: a queued task takes it into its request, a starting one keeps it until its backend can
take it, a running one is sent it now, and a task waiting for an answer or ended takes none.
What became of each supplement is its delivery record (core/deliveries.py). The 补充 forms are in
app/steer/steer_forms.py and the receipt cards and their buttons in app/steer/steer_receipts_flow.py, both parts of
Steering. A topic's message sent while the topic's task runs goes into it as it arrives (``steer_on_arrival``,
COVEY_TOPIC_STEER), the way a 补充 click on its queued card sends it; once it is in, DONE goes on his message too
(``acknowledge_arrival``), beside the receipt card.
"""

from __future__ import annotations

import dataclasses
import functools
import threading
import time

from covey.cards.steer_receipts import CHECK_KIND, INTERRUPT_KIND, REQUEUE_KIND, WITHDRAW_KIND
from covey.core.deliveries import (QUEUED_STEER, REQUEUE, bound, delivery_path, delivery_token, end_unread, handed, in_topic,
                                   internal, job_has_active_delivery, lost, marked, offers, on_arrival, read_delivery,
                                   reconcile, save_delivery, shown_preview, shown_text, update_delivery)
from covey.cards.steer_form import closed_card, latest_request
from covey.core.jobs import find_job_record, stamp_source_op, upsert_job_record
from covey.core import agent_command, background, desk_state, projects, state_adapter, timing, web_sync
from covey.core.butler import traits_of
from covey.core import gates
from covey.core.harness import backend_capabilities
from covey.core.locks import resource_lock
from covey.core.history_storage import append_history, append_user_once, maybe_save_full_text
from covey.core.message_ref import feishu_message_id, is_feishu_message_id, normalize_reply_target
from covey.core.spoken import latest as last_said, of as spoken_of, said
from covey.core.text import literal
from covey.core.topics import load_topic, message_topic, remember_topic_message
from covey.core.steer import SteerNotReady, SteerRefused, SteerUncertain
from covey.app.nodes import device_files
from covey.app import butler_reactions
from covey.app.butler_reactions import DONE
from covey.app.runtime import job_stage
from covey.app.submission import HarnessChanged, queue_hint, queued_line, queued_status
from covey.app.turns.detached import update_queued
from covey.app.steer import lost_notice
from covey.app.steer.steer_forms import SteerForms
from covey.app.steer.steer_receipts_flow import SteerReceiptFlow
from covey.app.steer.steer_interrupt import SteerInterrupt


STEER_WATCH_SECONDS = 120
UNSETTLED = ("submitting", "uncertain")  # Whether the supplement arrived is not known yet.
STEER_KINDS = frozenset({"bridge_steer", CHECK_KIND, REQUEUE_KIND, WITHDRAW_KIND, INTERRUPT_KIND})


def refusal_reason(text) -> str:
    """What a refusal (SteerRefused) says of the task, without its advice ("；请在本轮结束后发送下一轮要求", "，请先回答"):
    a message that stays queued is the next round already."""
    reason = str(text or "").split("；", 1)[0]
    return reason.split("，请", 1)[0] or "任务现在不能接收补充"


def told_to_stop(job) -> bool:
    """Whether someone stopped ``job``: its stop flag is up, and not by the Bridge itself (a turn that hung or went round in a
    loop, a process that was told to end), whose supplements are still queued as turns of their own."""
    return job.cancel_event.is_set() and not (getattr(job, "hung_stop", None) or getattr(job, "loop_stop", None)
                                              or getattr(job, "interrupted", False))


class Steering(SteerForms, SteerReceiptFlow, SteerInterrupt):
    """One Harness's supplements (补充): the forms on a task card, where each supplement goes
    for the task's stage, its delivery record and receipt card, and closing the forms when
    the task ends.

    - ``harness``: the voice of the forms, receipts and notices.
    - ``runtime``: the live and queued jobs a supplement goes to, and the log.
    - ``messenger``: forms, receipts and notices.
    - ``cards``: the task card a supplement is shown on.
    - ``record_job_state``: records a queued task that took a supplement into its request.
    - ``enqueue_chat_job``: queues a refused or withdrawn supplement again as its own task.
    - ``event_context``: the context a message starts a turn in (app/submission.py), for a butler
      supplement its turn never took, queued as a turn of its own (``queue_lost``), and a topic's
      message that went in as it arrived, in its topic (``requeue_context``).
    - ``hold``: words handed to a topic (``handed``) that its turn never took, before they are queued as its next turn:
      kept as a held note when the topic waits on a question (app/app.py workspace_command, ``note_only``), so a turn of
      their own never answers it (WAVE12 W2-B); truthy when they were. None: queued as they are.
    They are late-bound: they sit above Steering.
    """

    def __init__(self, harness, *, runtime, messenger, cards, record_job_state, enqueue_chat_job,
                 event_context=None, hold=None) -> None:
        self.harness = harness
        self.runtime = runtime
        self.messenger = messenger
        self.voice = harness.voice
        self.cards = cards
        self.record_job_state = record_job_state
        self.enqueue_chat_job = enqueue_chat_job
        self.event_context = event_context
        self.hold = hold
        self.requeuing = set()  # Supplements whose 重新排队执行 was acknowledged and is being queued.
        self.queuing_lost = threading.Lock()  # One ``queue_lost`` at a time: the lost messages queue in order.
        # The supplements a thread looks after (``watch_steer``), by token, and until when it looks.
        self.watching, self.watching_lock = {}, threading.Lock()

    def steer_stage(self, job):
        """Where a task is for a supplement: queued (registered, not started), starting (taken by a
        worker, no backend control yet), running, paused (waiting for an answer) or ended."""
        return job_stage(job)

    def steer_target(self, ctx, chat, job_id):
        """This topic's task #job_id and its stage; (None, "ended") once it is gone."""
        try:
            job = self.runtime.jobs.find(int(job_id))
        except (TypeError, ValueError):
            job = None
        if job is None or job.topic_id != ctx.topic_id or job.chat_id != chat:
            return None, "ended"
        stage = self.steer_stage(job)
        if stage == "queued" and self.runtime.in_runner:
            stage = "starting"  # A task runner's only job is its own, about to start: never a queued one.
        return (None, stage) if stage == "ended" else (job, stage)

    def queued_card_notice(self, ctx, chat, queued, notice, mid, *, arrival=False):
        """Say it on the queued message's own card: the card changes as the message moves on, where a
        separate text would stay behind. ``arrival``: the card of a message that did not go into the task before it as
        it arrived (``steer_on_arrival``) gets back its status line, where it said it was being sent
        (app/submission.py queued_status)."""
        line = queued_status(queued) if arrival else ""
        if arrival:
            self.note_unsent_request(ctx, queued, notice)  # The task it was for says so too (B7).
        with queued.execution_lock:
            if (arrival and not queued.progress and not (queued.execution_started or queued.cancelled_before_start
                                                          or queued.cancel_event.is_set())
                    and self._card_for_unsent(ctx, queued, notice, line)):
                return  # A message that arrived with no card of its own gets one now: it is the next round, and says why.
            if (queued.progress and not queued.execution_started and self.cards.update_job_streaming_reply(
                    ctx, queued, self.cards.render_stream_status(queued, "排队", [notice, queue_hint(queued)]),
                    force=True, idempotency_prefix=self.voice.key("queued-notice", mid), allow_replacement=False)):
                if line:
                    self.cards.update_card_activity(ctx, queued, line)
                return
        # No card to say it on: the line says where the message goes as well. None in a chat no Feishu message goes to (the web
        # page's alone, a 直答话题 opened outside, data contract v106): the queued job's record says it there.
        from covey.app.access import topic_feishu_deliverable
        if not topic_feishu_deliverable(getattr(self.runtime, "access", None), ctx.state_dir, chat, getattr(ctx, "topic_id", "")):
            return
        line = queued_line(queued) if arrival else ""
        self.messenger.reply(ctx, chat, notice + (f"；{line}" if line else "") + "。", self.voice.key("queued-notice", mid),
                             voice=self.voice)

    def _card_for_unsent(self, ctx, queued, notice, line) -> bool:
        """The queued card of a message that arrived with none (app/submission.py publish_submission sends none for one that
        goes into the task before it) once it did not go in: it stays queued as the next round, its status line and
        ``notice`` saying so. Whether the card went out; the caller holds the execution lock."""
        if getattr(queued, "group_card_hold", False) or getattr(queued, "card_deferred", False):
            return False
        progress = self.cards.create_streaming_reply(
            ctx, queued, self.cards.render_stream_status(queued, "排队", [notice, queue_hint(queued)]),
            **({"status": line} if line else {}))
        if not progress:
            return False
        queued.progress = progress
        try:
            self.record_job_state(ctx, queued, "queued", line or "已入队")  # Its record names the card now.
            update_queued(ctx.state_dir, queued)
        except Exception as exc:  # noqa: BLE001 - the card is out; the next state write saves its address
            self.runtime.log(f"unsent supplement's card not recorded job=#{queued.job_id}: {type(exc).__name__}")
        return True

    def steer_on_arrival(self, ctx, chat, queued, mid):
        """A topic's message, just queued behind the task it is bound to while that task runs (COVEY_TOPIC_STEER,
        app/submission.py steers_on_arrival), goes into it the way a click on its queued card's 补充 sends it
        (``steer_queued_job``): the message with its attachments and the topic's context, one delivery record, the card
        the receipt, marked ``auto`` (core/deliveries.py on_arrival). What sends nothing (that task waits for an answer,
        is closing or has ended, its backend refuses) leaves it queued as the next round, its card saying why in one
        line; it never runs as well once it may have gone in (rule 6). Whether it went in (or may have)."""
        try:
            taken = self.steer_queued_job(ctx, chat, queued, mid, auto=True)
        except Exception as exc:  # noqa: BLE001 - the message thread goes on; what did not go in stays queued
            # It started (the task before it ended) or was stopped meanwhile, or its record could not be read.
            self.runtime.log(f"topic message not steered on arrival job=#{queued.job_id}: {type(exc).__name__}: {exc}")
            with queued.execution_lock:
                waiting = not (queued.execution_started or queued.cancelled_before_start or queued.cancel_event.is_set())
            if waiting:
                why = f"：{exc}" if isinstance(exc, (ValueError, SteerUncertain)) and str(exc) else ""
                self.queued_card_notice(ctx, chat, queued, f"没有补充到 #{queued.steer_target_job_id}{why}", mid,
                                        arrival=True)
            return False
        if taken:
            timing.outcome("supplement")
            self.acknowledge_arrival(ctx, queued, mid)
        return taken

    def acknowledge_arrival(self, ctx, queued, mid) -> bool:
        """DONE on the owner's message once its supplement is in the running task (delivery sent or read), the whole of its
        receipt (a message that goes into the task before it gets no card of its own; the task's card says "已补充",
        ``note_latest_request``); OneSecond while a held one waits for its task; nothing for a refused or uncertain one,
        which gets its card (``_card_for_unsent``). Called with no lock held; a failure is a log
        line, the supplement is in either way."""
        if getattr(queued, "top_message", ""):
            return False  # A message quoted from outside the topic's thread: steer_queued_job said it (top_steered).
        saved = read_delivery(delivery_path(ctx.state_dir, queued.topic_id, QUEUED_STEER + mid)) or {}
        target = feishu_message_id(mid)
        if not target:
            return False
        if saved.get("status") == "held":  # The task is starting: the message waits, DONE comes once it is in (settle_steer).
            return butler_reactions.put(self.messenger, ctx.profile, target, butler_reactions.QUEUED, "supplement held",
                                        self.runtime.log)
        if saved.get("status") not in ("sent", "read"):
            return False
        try:
            if self.messenger.react(ctx.profile, target, DONE):
                return True
        except Exception as exc:  # noqa: BLE001 - the card is the receipt
            self.runtime.log(f"supplement reaction failed job=#{queued.job_id}: {type(exc).__name__}")
            return False
        self.runtime.log(f"supplement reaction not added job=#{queued.job_id} emoji={DONE}")
        return False

    def steer_queued_job(self, ctx, chat, queued, mid, *, text=None, form="", raw=None, auto=False, by=""):
        """Supplement the preceding task bound to this card, whether queued or already running, with the queued
        message, or ``text`` written for it in its 补充 form (``form``, the form's message: the receipt goes
        there, and a refusal) by ``by`` (his open_id). ``auto``: as it arrived, no click (``steer_on_arrival``). Whether it went in (or may
        have: it never runs then)."""
        target = self.merge_target(ctx, chat, queued, mid, form, arrival=auto)
        if target is None:
            return False
        # The message as written keeps its attachments' lines (prompt_text); changed, what the form says.
        sent = (queued.prompt_text or queued.user_text) if text is None or text == queued.user_text.strip() else text
        shown = queued.user_text if text is None else text
        spoken = said(text, by) if text is not None and text != queued.user_text.strip() else queued.spoken
        delivery_id = QUEUED_STEER + queued.message_id
        # Holding the lock keeps the worker from starting this message while it is
        # delivered. If nothing is sent, the message stays queued and runs in order.
        refused = ""
        with queued.execution_lock:
            if queued.execution_started or queued.cancelled_before_start or queued.cancel_event.is_set():
                raise ValueError(f"任务 #{queued.job_id} 已开始或已取消，未作为补充发送")
            # The message is already in the topic history from when it arrived.
            # One that went in as it arrived becomes a round of its own should its task never take it
            # (``requeue_lost``): queued as its sender's, as the message would have run.
            # A message quoted from outside the topic's thread (``top``) keeps its reactions on a turn of its own too.
            again = {"text": shown, "prompt": sent,
                     **({"sender_id": queued.sender_id} if getattr(queued, "sender_id", "") else {}),
                     **({"top": queued.top_message} if getattr(queued, "top_message", "") else {}),
                     # Its 轮次来源, should it run as a turn of its own again (WAVE12 C1; the requeue reads it from W2-B).
                     **({"source": dict(queued.turn_source)} if getattr(queued, "turn_source", None) else {}),
                     # Where its reply goes, a page's turn on a 直答话题 opened outside (data contract v106).
                     **({agent_command.WEB_REPLY: agent_command.web_reply(queued)} if agent_command.web_reply(queued) else {})}
            try:
                saved = self.deliver_steer(
                    ctx, target, sent, delivery_id, record_history=False,
                    receipt=({"kind": "browse", "source": form, "text": shown} if form else
                             {"kind": "job", "key": queued.message_id, "job_id": queued.job_id, "text": shown,
                              **({"auto": True} if auto else {})}),
                    requeue=again, spoken=spoken)
            except SteerRefused as exc:
                refused = str(exc)
            except SteerUncertain:
                # It may already be in the target task: running it again could repeat the work.
                saved = read_delivery(delivery_path(ctx.state_dir, target.topic_id, delivery_id))
                if saved is None:
                    raise
                self.watch_steer(ctx, delivery_path(ctx.state_dir, target.topic_id, delivery_id))
            if not refused:
                if saved.get("job_id") != target.job_id:
                    raise ValueError("本条补充已绑定其他任务，未重复发送；请检查送达记录")
                queued.cancelled_before_start = True
                queued.cancel_event.set()
        if refused:
            # Nothing was sent: the message stays queued, and its card says why; a form takes the text again.
            if auto:  # Its card's first line says it runs on its own; this one says why, in its own words.
                self.queued_card_notice(ctx, chat, queued, f"没有补充到 #{target.job_id}：{refusal_reason(refused)}", mid,
                                        arrival=True)
                return False
            notice = f"补充没有发出：{refused}；本条继续排队，按顺序执行"
            if not (form and self.cards.repaint_browse_card(ctx, chat, mid, form, self.steer_form_card(
                    target, raw, text=text or "", notice=f"{notice}。"))):
                self.queued_card_notice(ctx, chat, queued, notice, mid)
            return False
        note = {"sent": f"已作为补充交给在做的任务 #{target.job_id}，不再单独做",
                "read": f"已作为补充交给在做的任务 #{target.job_id}，不再单独做",
                "held": f"已转为任务 #{target.job_id} 的补充，任务准备好后自动送入；不再单独执行"}.get(
            saved.get("status"), f"已转为任务 #{target.job_id} 的补充，送达未确认；不再单独执行")
        if saved.get("merged"):
            note = f"已并入上一任务 #{target.job_id}，开始后会一并处理；本条不再单独执行"
        self.record_job_state(ctx, queued, "cancelled", note, merged_into_job_id=target.job_id)
        if queued.progress:
            self.cards.close_streaming_reply(ctx, queued.progress)  # Then the whole card becomes the receipt.
        self.runtime.unregister_reply_job(queued)
        if getattr(queued, "top_message", ""):
            # Its card is in the topic's thread: the message itself says it went in (or waits to).
            butler_reactions.top_steered(self.messenger, ctx.profile, queued.top_message, saved.get("status"),
                                         self.runtime.log, auto=auto)
        if auto and not queued.progress:
            # No card was sent for it (publish_submission): its message says it went in (DONE), the task's card too. One
            # that may have gone in or waits is said once, in a line (an unconfirmed one is not "没送到" on the task's card).
            if saved.get("status") == "uncertain":
                self.note_unsent_request(ctx, queued, "送达未确认", state="未确认")
                self.show_steer_receipt(ctx, saved)
            return True
        if form:
            # The receipt is on the form; the queued card says where its message went.
            record = find_job_record(ctx.state_dir, queued.message_id)
            if record and queued.progress:
                self.cards.replace_record_card(ctx, record, closed_card(
                    f"**#{queued.job_id} {note}**\n送没送到，看下面的补充卡。", f"#{queued.job_id} 已转为补充"))
            from covey.app.access import topic_feishu_deliverable
            if not self.show_steer_receipt(ctx, saved) and topic_feishu_deliverable(
                getattr(self.runtime, "access", None), ctx.state_dir, chat, getattr(ctx, "topic_id", ""),
            ):
                self.messenger.reply(ctx, chat, note + "。", self.voice.key("queued-steer-ack", mid), voice=self.voice)
            return True
        # Not in a chat or quiet branch no Feishu message goes to: the job's record says it there.
        from covey.app.access import topic_feishu_deliverable
        if not (queued.progress and self.show_steer_receipt(ctx, saved)) and topic_feishu_deliverable(
            getattr(self.runtime, "access", None), ctx.state_dir, chat, getattr(ctx, "topic_id", ""),
        ):
            self.messenger.reply(ctx, chat, note + "。", self.voice.key("queued-steer-ack", mid), voice=self.voice)
        return True

    def watch_steer(self, ctx, path, seconds=STEER_WATCH_SECONDS):
        """Keep reading a task runner's late acknowledgement and do what follows from it once the supplement settles
        (``_settled_late``), whoever settled it: a runner marks one read itself before the Bridge sees it was sent. One thread
        looks after a supplement: asked for again (the page's operation run again), it only looks for longer."""
        token = path.stem
        with self.watching_lock:
            watched, self.watching[token] = token in self.watching, time.monotonic() + seconds
        if watched:
            return

        def watch():
            try:
                record, settled_here = self._await_settled(ctx, path)
            except Exception:
                with self.watching_lock:
                    self.watching.pop(token, None)
                raise
            if record is not None:
                self._settled_late(ctx, path, record, settled_here=settled_here)
        background.start(background.CARD_UPDATES, watch)

    def _await_settled(self, ctx, path):
        """The record at ``path`` once it is settled, and whether it was settled here; (None, False) when it is gone or the
        time to look is up. The watch ends under the record's lock, which a supplement sent again needs first: whoever sends it
        again and asks for a watch gets one."""
        while not self.runtime.shutdown.wait(2):
            with resource_lock("question", path):
                record = read_delivery(path)
                settled_here = record is not None and record.get("status") in UNSETTLED
                if settled_here:
                    record = self._settle(ctx, path, record)
                settled = record is not None and record.get("status") not in UNSETTLED
                with self.watching_lock:
                    if settled or record is None or time.monotonic() >= self.watching[path.stem]:
                        del self.watching[path.stem]
                        return (record, settled_here) if settled else (None, False)
        return None, False

    def _settle(self, ctx, path, record):
        """``reconcile`` an unconfirmed supplement, its lock held; the record. A topic's words (``in_topic``) that turn out not to
        have arrived are marked for a turn of their own (``requeue_next``) in the same hold, so whoever reads the record finds
        both or neither, and only here: a mark taken off later (it could not be queued, it waits on a question) is not put back.
        Not after a stop, nor words the page bound to that one turn (``bound``)."""
        record = reconcile(path, record)
        if (record.get("status") == "refused" and in_topic(record) and not internal(record) and not bound(record)
                and not self._told_to_stop(ctx, record)):
            record = update_delivery(path, requeue_next=True) or record
        return record

    def _told_to_stop(self, ctx, record) -> bool:
        """Whether someone stopped the turn ``record`` was sent to: its record says so, or it does not yet (the stop went to its
        task runner, ``Runtime.stops_sent``, or is up on the job here)."""
        key, number = str(record.get("job_key") or ""), int(record.get("job_id") or 0)
        job, saved = self.runtime.jobs.find(number, key), find_job_record(ctx.state_dir, key) or {}
        return ((job is not None and told_to_stop(job)) or str(number) in self.runtime.stops_sent
                or bool(saved.get("cancel_requested_by")) or saved.get("status") in ("cancel_requested", "cancelled"))

    def _settled_late(self, ctx, path, record, *, settled_here):
        """What the sender of an unconfirmed supplement could not do as it was sent, once it is known to have arrived or
        not. ``settled_here``: by the watcher that calls, so its receipt is not painted yet and its turn of its own not queued.

        Arrived: words from the web page get the history line and the operation id the page finds its bubble by. Not: the
        owner was not in that turn after all (``_owner_not_in``), and words marked for a turn of their own (``_settle``) get it;
        other words handed to a topic are said to be lost."""
        arrived = record.get("status") in ("sent", "read")
        refused = record.get("status") == "refused" and not internal(record)
        if refused:
            self._owner_not_in(ctx, record)
        if settled_here:
            self.show_steer_receipt(ctx, record)
            top = butler_reactions.steered_top(record)
            if top and arrived:
                # Confirmed late: a message quoted from outside the topic's thread says it went in.
                butler_reactions.put(self.messenger, ctx.profile, top, DONE, "top confirmed", self.runtime.log)
        if arrived:
            self._web_words_in(ctx, record)
        elif refused and "requeue_next" in record:  # Marked once: by a task runner, its Bridge queues it once the runner is done.
            if settled_here and not self.runtime.in_runner:
                self._queue_marked(ctx, [(path, record)], str(record.get("chat_id") or ""), f"#{record.get('job_id')}")
        elif refused and handed(record) and not record.get("requeue_state"):  # Not one its receipt's 重新排队 already queued.
            self.tell_lost(ctx, record)

    def _owner_not_in(self, ctx, record):
        """Take back the owner's presence in the turn ``record`` was sent to, noted before that and kept while it was
        unconfirmed, unless other words of someone's went or may have gone into it."""
        key = str(record.get("job_key") or "")
        target = find_job_record(ctx.state_dir, key) or {}
        if target.get(projects.OWNER_PRESENT) is not True or job_has_active_delivery(
                ctx.state_dir, key, exclude_token=str(record.get("token") or ""), since=self._begun(target.get("timings"))):
            return
        job = self.runtime.jobs.find(int(target.get("job_id") or 0), key)
        self._owner_out(ctx, job if job is not None and job.message_id == key else target)

    def _web_words_in(self, ctx, record):
        """The web page's words of ``record``, found to have gone into their turn only after ``deliver_steer`` gave up waiting:
        the history line and the operation id it did not write then. Nothing for any other supplement."""
        mid = str(record.get("mid") or "")
        if not web_sync.is_web_message(mid):
            return
        again, op_id = record.get("requeue") or {}, mid.removeprefix(web_sync.PREFIX)
        try:
            stamp_source_op(ctx.state_dir, str(record.get("job_key") or ""), op_id, supplement=True)
            append_user_once(ctx.history_path, {mid}, shown_text(record), {
                "message_id": mid, "chat_id": record.get("chat_id"), "sender_id": again.get("sender_id"),
                "source_op": op_id, "panel_origin": again.get("panel_origin")})
        except (OSError, *state_adapter.UNAVAILABLE) as exc:
            self.runtime.log(f"late web supplement not in the history message={mid[-10:]}: {type(exc).__name__}")

    @staticmethod
    def _begun(timings) -> float:
        """When the turn with these ``timings`` began (its first mark), 0 when it has none: no supplement of it is older."""
        return min((value for value in (timings or {}).values() if isinstance(value, (int, float)) and value > 0), default=0)

    def mark_steer_read(self, ctx, job, event_id):
        if not event_id:
            return
        record = update_delivery(delivery_path(ctx.state_dir, job.topic_id, event_id),
                                 status="read", read_at=time.time(), error="")
        if record and record.get("receipt"):
            # Off the event thread: a card update must not hold back the task's next events.
            background.start(background.CARD_UPDATES, self.show_steer_receipt, ctx, record)

    def note_latest_request(self, ctx, job, text, mid="", *, after=""):
        """The task card names the newest supplement it received, above the original request, in the
        words of its delivery record: what the user wrote, not the background sent with it. ``after``: what became of
        it since (app/steer/steer_interrupt.py: the command it waited on was stopped)."""
        if not job.progress:
            return
        record = read_delivery(delivery_path(ctx.state_dir, job.topic_id, mid)) if mid else None
        preview = " ".join(shown_preview(record if record else text).split())
        preview = preview[:80] + ("…" if len(preview) > 80 else "")
        at = time.strftime('%H:%M', time.localtime(float((record or {}).get("sent_at") or time.time())))
        self.cards.set_task_element(ctx, job, latest_request(f"**最新补充** {at} · 已补充 · {literal(preview)}"
                                                             + (f" · {after}" if after else "")),
                                    before="current_question")

    def note_unsent_request(self, ctx, queued, why, state="没送到"):
        """The card of the task a message was meant to supplement says it did not get there (``state``, 没送到, with ``why``): the
        message stays queued as the next round, its own card says the same. A supplement that goes in later replaces the
        line (``note_latest_request``). Nothing when that task is gone or has no card; never raises."""
        try:
            target = self.runtime.jobs.find(int(queued.steer_target_job_id or 0))
            if target is None or not target.progress or target.topic_id != queued.topic_id:
                return
            preview = " ".join(str(queued.user_text or "").split())
            preview = preview[:80] + ("…" if len(preview) > 80 else "")
            at = time.strftime("%H:%M")
            self.cards.set_task_element(ctx, target, latest_request(
                f"**最新补充** {at} · {state} · {literal(preview)}：{literal(str(why))}"), before="current_question")
        except Exception as exc:  # noqa: BLE001 - the queued message's own card says it
            self.runtime.log(f"unsent supplement not shown on its task job=#{queued.job_id}: {type(exc).__name__}")

    def deliver_steer(self, ctx, job, text, mid, *, record_history=True, receipt=None, requeue=None, later=None,
                      shown="", asked="", internal=False, owner_steer=True, history_extra=None, spoken=None):
        """Send a supplement once. Returns its delivery record, "held" while the task is still starting
        (sent by itself once it can take it); SteerRefused means nothing was sent, SteerUncertain that it
        may have arrived (it is never sent again automatically). A list ``later`` gets the task card's
        note of it instead of the note being written now: the caller shows its receipt first. ``shown``: what the
        card and the topic's history say instead of ``text`` (the butler's hand-on, app/butler/butler_handoff.py). ``asked``:
        the owner's words of it, which a turn held for them notes for its "你问" block once it takes it in
        (``merge_before_start``); '' (a forward, an image, a link with no words) notes nothing. ``requeue``: what it is
        queued as should the turn never take it (``requeue_lost``): ``text``, ``prompt``, ``sender_id``, ``top`` and its
        轮次来源 ``source`` (WAVE12 C1: none for the owner's message). A supplement is the owner's
        words unless ``owner_steer=False`` (e.g. a plugin background supplement that must still support holding,
        merging and ``requeue_lost`` without marking ``owner_steered``): an owner supplement that went, or may have
        gone, into a project lead's wake-up turn makes it a turn he is in (app/project/project_loop.py owner_steered, W0-2). The
        mark is written before the supplement is sent (P1-8: a turn that took it and ended at once was judged without
        it, its reply held back) and taken back when it surely did not go (refused, not ready, or not taken: rule 6).
        ``history_extra``: more of what the topic's history line of it keeps (core/history_storage.py append_history's keys),
        e.g. the panel the owner confirmed the words in (``panel_origin``, app/web/web_ops.py say).
        ``spoken``: what people said themselves in it (core/spoken.py), from where it came in: kept on its record, for the
        turn that takes it and for the turn of its own it becomes when none does. None: nobody's words (an agent's, the
        Bridge's), so a quote of them proves nothing.
        ``internal``: the Bridge's own words to the model (app/clicks/interaction.py's tool reminder, W2-A), never the owner's:
        its record says ``internal``, it goes only into a running task (never held, merged or queued), the turn is not
        taken to have him in it (no mark), the task card does not name it, and it never becomes a turn of its own, a
        line under his message or a word the butler hands on (``requeue_lost``, ``tell_lost``,
        ``end_unread_steers``, app/butler/butler_handoff.py, app/butler/butler_reply.py)."""
        marked = False if (internal or not owner_steer) else self._owner_in(ctx, job)
        try:
            saved = self._deliver_steer(ctx, job, text, mid, record_history=record_history, receipt=receipt,
                                        requeue=requeue, later=later, shown=shown, asked=asked,
                                        internal=internal, owner_steer=owner_steer, history_extra=history_extra,
                                        spoken=spoken)
        except SteerUncertain:
            raise  # It may have gone: the mark stays.
        except (SteerRefused, SteerNotReady):
            if marked:
                self._owner_out(ctx, job)
            raise
        if marked and not (isinstance(saved, dict) and (saved.get("status") in ("sent", "read", "held") or saved.get("merged"))):
            self._owner_out(ctx, job)
        elif not internal and owner_steer and isinstance(saved, dict) and (
            saved.get("status") in ("sent", "read", "held") or saved.get("merged")
        ):
            desk_state.reopen_topic(ctx.state_dir, job.topic_id, job.chat_id, promote_ephemeral=True)
        return saved

    def _owner_in(self, ctx, job) -> bool:
        from covey.app.project import project_loop

        return project_loop.owner_steered(ctx.state_dir, job, self.runtime.log)

    def _owner_out(self, ctx, job) -> None:
        from covey.app.project import project_loop

        project_loop.owner_unsteered(ctx.state_dir, job, self.runtime.log)

    def _deliver_steer(self, ctx, job, text, mid, *, record_history=True, receipt=None, requeue=None, later=None,
                       shown="", asked="", internal=False, owner_steer=True, history_extra=None, spoken=None):
        stage = self.steer_stage(job)
        if stage == "ended":
            raise SteerRefused("任务已结束或已取消")
        if internal and stage != "running":
            raise SteerRefused("任务不在运行")  # The Bridge's own words are never held for later or merged into a request.
        if stage == "paused":
            # A paused Codex turn takes no input; sending one would fail the question it waits on.
            raise SteerRefused("任务正在等待回答问题，请先回答")
        control = job.backend_control
        if control is not None and not getattr(control, "supports_steer", True):
            raise SteerRefused("这个模型做着的时候收不了补充，等这一轮做完再发")
        path = delivery_path(ctx.state_dir, job.topic_id, mid)
        with resource_lock("question", path):
            saved = read_delivery(path)
            if saved is not None:
                saved = reconcile(path, saved)
                if saved.get("status") in {"sent", "read", "held"} or marked(saved) or saved.get("requeue_state"):
                    return saved  # The same message again: it went in, or is (to be) a turn of its own (requeue_lost).
                if saved.get("status") in {"submitting", "uncertain"}:
                    raise SteerUncertain("这条补充之前已提交，送达还没确认；不会重复发送，可点“查送达状态”核对")
            saved = {"status": "submitting", "text": text, "topic_id": job.topic_id, "chat_id": job.chat_id,
                     "job_id": job.job_id, "job_key": job.message_id, "token": delivery_token(job.topic_id, mid),
                     "mid": mid, "saved_at": time.time(), **({"receipt": receipt} if receipt else {}),
                     **({"requeue": requeue} if requeue else {}), **({"reads": True} if self.reports_reads(ctx) else {}),
                     **({"stops": True} if self.stops_commands(ctx) else {}),
                     **({"shown": shown} if shown else {}), **({"internal": True} if internal else {}),
                     "spoken": list(spoken or ())}
            save_delivery(path, saved)
        merged = None if internal else self.merge_before_start(ctx, job, text, mid, path, asked=asked, owner_steer=owner_steer,
                                                               spoken=spoken)
        steer_ref = ((requeue.get("handoff") or {}).get("handoff_ref")
                     if isinstance(requeue, dict) and isinstance(requeue.get("handoff"), dict) else None)
        full_path = maybe_save_full_text(ctx.history_path, mid, shown, text) if (record_history and shown) else ""
        history_meta = {
            **(history_extra or {}),
            "message_id": mid,
            **({"handoff_ref": dict(steer_ref)} if isinstance(steer_ref, dict) and steer_ref else {}),
            **({"full_text_path": full_path} if full_path else {}),
        }
        if merged is not None:
            if record_history:
                append_history(ctx.history_path, "user", shown or text, history_meta)
            return merged
        # A task on a device cannot read this machine's incoming_media: its files go there first, the text names the copies
        # (the delivery record and the history keep what was written). A queued task read none of it: its request does.
        sent = self.device_text(ctx, job, text, mid)
        try:
            if job.cancel_event.is_set() or job.answer_finalized:
                raise SteerRefused("任务已结束或已取消")
            if control is None:
                raise SteerNotReady("任务刚开始，后端还没准备好接收补充")
            outcome = control.steer(sent, mid)
            timing.mark("delivered")
        except SteerNotReady as exc:
            if internal:
                update_delivery(path, status="refused", error=str(exc))
                raise SteerRefused(str(exc)) from None
            outcome, reason = "held", str(exc)
            if not getattr(control, "remote", False):
                self.hold_steer(ctx, job, sent, mid, saved=lambda: self._mark_held(path, reason))
        except SteerRefused as exc:
            update_delivery(path, status="refused", error=str(exc))
            raise
        except Exception as exc:
            error = str(exc) if isinstance(exc, (ValueError, SteerUncertain)) else "后端没有确认收到"
            op, run_dir = getattr(exc, "op", ""), getattr(exc, "run_dir", "")
            update_delivery(path, status="uncertain", error=error, op=op, run_dir=run_dir)
            raise SteerUncertain(error, op=op, run_dir=run_dir) from exc
        else:
            reason = "任务刚开始，还没准备好接收补充"
        if outcome == "held":
            current = self._mark_held(path, reason)
            if record_history:
                append_history(ctx.history_path, "user", shown or text, history_meta)
            return current
        # Claude's replay may already have marked it read.
        current = update_delivery(path, status="sent", error="") or read_delivery(path) or saved
        if record_history:
            append_history(ctx.history_path, "user", shown or text, history_meta)
        if not getattr(control, "remote", False) and not internal:  # A task runner notes it on its own card, and watches it.
            note = functools.partial(self.note_latest_request, ctx, job, text, mid)
            if later is None:
                note()
            else:
                later.append(note)
            self.watch_unread_safely(ctx, job, mid)
        return current

    def device_text(self, ctx, job, text, mid):
        """``text`` for the running task of ``job``: for a task on a device, with the files it names put there
        (app/nodes/device_files.py ``stage_message``); the line about files left out is a reply in the topic."""
        if not (getattr(job, "device", "") or getattr(ctx, "device", "")):
            return text
        from covey.app.access import topic_feishu_deliverable
        tid = getattr(job, "topic_id", "") or getattr(ctx, "topic_id", "")
        can_reply = topic_feishu_deliverable(getattr(self.runtime, "access", None), ctx.state_dir, job.chat_id, tid)
        say = (
            (lambda line: self.messenger.reply(ctx, job.chat_id, line, self.voice.key("device-steer-files", mid), voice=self.voice))
            if can_reply
            else (lambda _line: None)
        )
        return device_files.stage_message(ctx, job, text, log=self.runtime.log, say=say)

    def merge_before_start(self, ctx, job, text, mid, path, *, asked="", owner_steer=True, spoken=None):
        """A task that has not started reads its request when it starts: the supplement joins the request, and what was said
        in it (``spoken``) the turn's own (a job of a release before the field has none to join).
        Returns the delivery record, or None once the task has started (it is sent the usual way). A turn held for
        the owner's words adds ``asked`` (his words of it, never its attachments block or quoted message) to its
        ``asked_text``."""
        lock = job.execution_lock
        if lock is None or self.steer_stage(job) != "queued":
            return None
        with lock:  # The worker or the hand-off to a task runner takes it before the request is read.
            if job.execution_started or job.cancelled_before_start or job.cancel_event.is_set():
                return None
            prefix = "\n\n用户在任务开始前补充：\n" if owner_steer else "\n\n任务开始前收到后台补充：\n"
            job.prompt_text = (job.prompt_text or job.user_text) + prefix + text
            fields = {}
            if asked.strip() and job.start_held_until:
                # A turn held for the owner's words (app/butler/butler.py hold_for): these are what he asked.
                job.asked_text = "\n".join(part for part in (job.asked_text, asked.strip()) if part)
                fields = {"asked_text": job.asked_text}
            if spoken and spoken_of(job) is not None:
                job.spoken = fields["spoken"] = last_said([*spoken_of(job), *spoken])
            upsert_job_record(ctx.state_dir, job.message_id, prompt_text=job.prompt_text, **fields)
            update_queued(ctx.state_dir, job)  # A restart before it starts queues the request with it.
            current = update_delivery(path, status="sent", merged=True, error="") or read_delivery(path) or {}
            try:
                self.note_latest_request(ctx, job, text, mid)  # Under the lock: the card is still this process's.
            except Exception as exc:  # noqa: BLE001 - the supplement is in the request
                self.runtime.log(f"latest supplement not shown: {type(exc).__name__}")
        return current

    @staticmethod
    def _mark_held(path, reason):
        """Saved, not sent yet; a sender that got there first (sent, read) is never overwritten."""
        return update_delivery(path, status="held", held_at=time.time(), error=reason) or read_delivery(path) or {}

    def hold_steer(self, ctx, job, text, mid, *, saved=None):
        """Keep a supplement the task cannot take yet and try it once a second until it can. Only a
        not-ready refusal (nothing sent) is tried again, so it is never sent twice."""
        with job.held_lock:
            job.held_steers[mid] = text
            if saved is not None:
                saved()  # Recorded as held before the sender can mark it sent.
            thread = job.held_thread
            if thread is None or not thread.is_alive():
                job.held_thread = threading.Thread(target=self._send_held, args=(ctx, job), name="steer-hold",
                                                   daemon=True)
                job.held_thread.start()

    def _send_held(self, ctx, job):
        while not self.runtime.shutdown.wait(1):
            with job.held_lock:
                if not job.held_steers:
                    return
                if self.runtime.jobs.find(job.job_id) is not job:
                    self.drop_held_steers(ctx, job)
                    return
                if self.steer_stage(job) != "running":
                    continue  # Still starting, or waiting for an answer: nothing is sent until it can take it.
                control = job.backend_control
                if not getattr(control, "supports_steer", True):
                    self.drop_held_steers(ctx, job, "这个模型做着的时候收不了补充，这条补充没有发出")
                    return
                for mid, text in list(job.held_steers.items()):
                    try:
                        outcome = control.steer(text, mid)
                    except SteerNotReady:
                        break  # Still starting: try again in a second.
                    except SteerRefused as exc:
                        job.held_steers.pop(mid)
                        self.settle_steer(ctx, job, mid, status="refused", error=str(exc))
                    except Exception:  # noqa: BLE001 - it may have arrived: never sent again
                        job.held_steers.pop(mid)
                        self.settle_steer(ctx, job, mid, status="uncertain", error="后端没有确认收到")
                    else:
                        job.held_steers.pop(mid)
                        if outcome == "held":
                            continue  # The task runner keeps it now and records what becomes of it.
                        self.settle_steer(ctx, job, mid, status="sent", error="")
                        try:
                            self.note_latest_request(ctx, job, text, mid)
                        except Exception as exc:  # noqa: BLE001 - the supplement is delivered
                            self.runtime.log(f"latest supplement not shown: {type(exc).__name__}")
                        self.watch_unread_safely(ctx, job, mid)

    def settle_steer(self, ctx, job, mid, **changes):
        record = update_delivery(delivery_path(ctx.state_dir, job.topic_id, mid), **changes)
        top = butler_reactions.steered_top(record)
        if top:
            # Held for its task (排队中 on the message): sent, or not (a turn of its own puts its reactions on after this).
            butler_reactions.top_settled(self.messenger, ctx.profile, top, record.get("status"), self.runtime.log)
        elif record and on_arrival(record) and is_feishu_message_id(record["receipt"].get("key")):
            # A topic's message that went in as it arrived has no card of its own (B7): its reactions are its receipt.
            butler_reactions.top_settled(self.messenger, ctx.profile, str(record["receipt"]["key"]),
                                         record.get("status"), self.runtime.log)
        if record and record.get("receipt"):
            if record.get("status") == "refused" and on_arrival(record):
                # Taken off the queue as it arrived, then never sent: a round of its own, marked before it is shown.
                self.requeue_lost(ctx, job, [record])
            background.start(background.CARD_UPDATES, self.show_steer_receipt, ctx, record)
        elif not record or internal(record):
            return  # The Bridge's own reminder: nobody's words, nothing to queue or say.
        elif record.get("status") in {"refused", "uncertain"}:
            # Refused was never sent: a turn of its own, as the turn's end has it (``end_unread_steers``). Uncertain may have
            # arrived (rule 6), and one with nothing to queue: only said.
            if not (record.get("status") == "refused" and self.requeue_lost(ctx, job, [record])):
                background.start(background.CARD_UPDATES, self.tell_lost, ctx, record, "", job.chat_id)

    def requeue_lost(self, ctx, job, records):
        """Butler supplements the turn ``job`` certainly never took (refused: never sent; or ended unread on a
        harness that reports reads) become turns of their own, as if the owner had just sent them: each is marked
        ``requeue_auto`` (core/deliveries.py marked) and queued by ``queue_lost``, here at once, from a task runner by
        its Bridge once the runner is done (app/turns/detached.py), or at the Bridge's next start when none was there to
        (``queue_stranded``). A topic's messages that went in as they arrived (``on_arrival``) the same, marked
        ``requeue_next``, each queued as its receipt's 重新排队 would queue it. Not after a stop (the owner stopped the turn and what
        came with it) or for a record from before its ``requeue`` was saved: those are said as before. Returns the
        records it marked."""
        if told_to_stop(job):
            return []
        found = []
        for record in records:
            if not record.get("requeue") or not record.get("mid") or internal(record):
                continue
            path = delivery_path(ctx.state_dir, record.get("topic_id") or job.topic_id, record["mid"])
            # A topic's message that went in as it arrived, and words handed to a topic, have a mark of their own
            # (core/deliveries.py marked): queued in the topic, never as the butler's.
            current = update_delivery(path, **{"requeue_next" if in_topic(record) else "requeue_auto": True})
            if current and REQUEUE in offers(current):
                found.append(current)
        if found and not self.runtime.in_runner:
            background.start(background.CARD_UPDATES, self.queue_lost, ctx, job)
        return found

    def queue_lost(self, ctx, job):
        """Queue the butler supplements of ``job`` marked ``requeue_auto`` as turns of their own, oldest first,
        each once: its message id is the new turn's, so its reactions, card and answer are a new message's. The
        Bridge's only (a task runner never queues a job). The intent is saved under the record's lock and queuing
        runs outside it (rule 1), the same ``requeue_state`` a 重新排队执行 click keeps: one that went is never
        queued again, after a restart neither. Returns the jobs queued."""
        if self.runtime.in_runner:
            return []
        found = lost(ctx.state_dir, job.message_id, self._begun(getattr(job, "timings", None)))
        return self._queue_marked(ctx, found, job.chat_id, f"#{job.job_id}")

    def queue_stranded(self, ctx, running, *, found=None, butler=True):
        """At the Bridge's start (app/turns/detached.py queue_stranded): the marked supplements whose turn ended while no
        Bridge watched it, its runner gone while the Bridge was down or the Bridge stopped before its own
        ``queue_lost`` ran, queued as ``queue_lost`` does, oldest first across turns. Those of a turn still
        ``running`` (an adopted or live runner's job key) or in the registry wait for its end. ``found``: the marked
        records (core/deliveries.py lost), read once for every Harness; this one takes the butler's when it is the
        butler's (``butler``) and those of the topics on its Harness that went in as they arrived (``on_arrival``).
        Returns the jobs queued."""
        if self.runtime.in_runner:
            return []
        found = [(path, record) for path, record in (lost(ctx.state_dir) if found is None else found)
                 if record.get("job_key") not in running and not self.runtime.jobs.settling(record.get("job_key"))
                 and (self.topic_harness(ctx, record) == self.harness.spec.name if in_topic(record) else butler)]
        return self._queue_marked(ctx, found, "", "the restart") if found else []

    @staticmethod
    def topic_harness(ctx, record) -> str:
        """The Harness the topic of ``record`` is bound to now (its topic.json); '' when it cannot be read."""
        try:
            return str(load_topic(ctx.state_dir, str(record.get("topic_id") or "")).get("harness_id") or "")
        except (OSError, ValueError, AttributeError):
            return ""

    def _requeue_target_state(self, ctx, record):
        """Resolve requeue target and distinguish transient disk/harness-move deferrals from permanent absence."""
        row = {"topic_id": "", "chat_id": "", "requeue": None, **record}
        topic_id = str(row["topic_id"] or "")
        try:
            topic = load_topic(ctx.state_dir, topic_id)
        except OSError:
            return None, "transient"
        except ValueError:
            return None, "missing"
        if topic.get("harness_id") != self.harness.spec.name:
            return None, "moved"
        requeue_info = row["requeue"] if isinstance(row["requeue"], dict) else {}
        address = str(requeue_info.get("address") or "") if handed(record) else ""
        address = address or str(topic.get("root_id") or "")
        if not address or self.event_context is None:
            return None, "missing"
        target = self.event_context(self.harness.context or ctx,
                                    {"chat_id": row["chat_id"], "message_id": address})
        return (target, "") if target.topic_id == topic_id else (None, "missing")

    def requeue_context(self, ctx, record):
        """The context a topic's message that went in as it arrived (``on_arrival``), or words handed to it (``handed``),
        is queued again in: its topic's, as a message in its thread (app/topics.py topic_target), on this Harness; None
        when the topic is gone or on another Harness now (换配置): then it is not queued, and its receipt offers 重新排队
        again. Handed words name the message that addresses their topic (``address``: a project's lead's alias, its
        topic.json having no root message), else its root."""
        return self._requeue_target_state(ctx, record)[0]

    def held_for_question(self, target, chat, path, record) -> bool:
        """Words handed to a topic (``handed``) whose turn never took them, while the topic waits on a question: kept as
        a held note for its answer (``hold``: app/clicks/interaction.py, the words are not the owner's answer, W0-1 and C2),
        never a turn of their own that would answer it (WAVE12 W2-B); its record says so (``requeue_state`` held).
        Whether they were."""
        if self.hold is None or not handed(record):
            return False
        again = record.get("requeue") or {}
        mid = "requeue-" + str(record.get("token") or "")[:24]
        from covey.core.attachments import attachment_block, listed_attachments

        carried = "\n".join(attachment_block(listed_attachments(str(again.get("prompt") or ""))))
        if not self.hold(target, again.get("text") or "", chat, mid, again.get("source"), carried, spoken_of(record)):
            return False
        update_delivery(path, requeue_state="held", requeue_next=False)
        return True

    def _queue_marked(self, ctx, found, chat, after):
        """Queue each (path, record) of ``found`` still marked and not tried, in order. An error may have queued it
        (``_requeue``: requeue_state uncertain): never queued again (rule 6), and said once (``tell_lost``), after the
        queuing. A topic's message that went in as it arrived (``on_arrival``) is queued as
        重新排队 queues it (a message id of its own, ``requeue-…``, the topic's thread), and its receipt says so."""
        queued, unqueued = [], []  # Job ids; (context, record, how it was lost).
        with self.queuing_lost:
            for path, _ in found:
                with resource_lock("question", path):
                    record = read_delivery(path)
                    if not record or not marked(record) or REQUEUE not in offers(record):
                        continue
                    record = update_delivery(path, requeue_state="submitting", requeue_at=time.time()) or record
                mid, chat_id = str(record.get("mid") or ""), str(record.get("chat_id") or chat)
                topic = in_topic(record)
                target = None
                try:
                    if topic:
                        target, why = self._requeue_target_state(ctx, record)
                        if why in ("transient", "moved"):
                            update_delivery(path, requeue_state="")
                            self.runtime.log(f"topic supplement requeue deferred ({why}) message={mid[-10:]}")
                            continue
                        if target is None:
                            raise ValueError("话题已不在这个 Harness 上或已失效")
                        if self.held_for_question(target, chat_id, path, record):
                            self.runtime.log(f"handed supplement held for a question message={mid[-10:]} after={after}")
                            continue
                        record = self._requeue(target, chat_id, path, record)
                    else:
                        if record.get("topic_id") and not message_topic(ctx.state_dir, chat_id, mid):
                            # Synthetic butler supplement IDs (e.g. edited/recalled messages) have no inbound alias yet;
                            # keep them routed to the butler topic instead of spawning a stray topic with a synthetic root.
                            remember_topic_message(ctx.state_dir, str(record["topic_id"]), chat_id, mid)
                        event = {"chat_id": chat_id, "message_id": mid}
                        target = (self.event_context(self.harness.context or ctx, event) if self.event_context is not None
                                  else dataclasses.replace(ctx, reply_to_message_id=normalize_reply_target(mid)))
                        record = self._requeue(target, chat_id, path, record, message_id=mid)
                except HarnessChanged:
                    update_delivery(path, requeue_state="")
                    self.runtime.log(f"topic supplement requeue deferred (harness changed) message={mid[-10:]}")
                    continue
                except ValueError as exc:  # Refused before it was queued, its reason sent: not tried again.
                    current = update_delivery(path, **{"requeue_next" if topic else "requeue_auto": False})
                    if (current or {}).get("requeue_state") == "submitting":
                        current = update_delivery(path, requeue_state="") or current
                    if topic:  # Its receipt offers 重新排队 again; cardless handed records notify the thread.
                        if (current or {}).get("receipt"):
                            self._show_safely(target or ctx, current)
                        else:
                            unqueued.append((target or ctx, current, lost_notice.NOT_QUEUED))
                    else:
                        unqueued.append((ctx, current, lost_notice.NOT_QUEUED))
                    self.runtime.log(f"{'topic' if topic else 'main thread'} supplement not queued "
                                     f"message={mid[-10:]}: {exc}")
                    continue
                except Exception as exc:  # noqa: BLE001 - it may be queued: requeue_state uncertain, never again
                    self.runtime.log(f"{'topic' if topic else 'main thread'} supplement queue unconfirmed "
                                     f"message={mid[-10:]}: {type(exc).__name__}")
                    if not record.get("receipt"):  # A receipt says it itself (``_requeue`` repainted it).
                        unqueued.append((target or ctx, record, lost_notice.MAYBE_QUEUED))
                    continue
                queued.append(record.get("requeued_job_id"))
                self.runtime.log(f"{'topic' if topic else 'main thread'} supplement queued as its own turn "
                                 f"message={mid[-10:]} job=#{record.get('requeued_job_id')} after={after}")
                if topic:
                    self._show_safely(target, record)
        for where, record, how in unqueued:
            self.tell_lost(where, record, how, chat)
        return queued

    def tell_lost(self, ctx, record, how="", chat=""):
        """Say once that the supplement ``record`` was lost, where and in what words app/steer/lost_notice.py has it (``how``:
        its NOT_QUEUED, MAYBE_QUEUED, or "" its turn did not take it). Never sent again by itself (rule 6). ``ctx``: of the
        topic, or of what lost it; ``chat``: for a record that does not name its own. The Bridge's own words (``internal``)
        are nobody's to hear of. Never raises: the record says it already."""
        if not record or internal(record):
            return
        mid, chat = str(record.get("mid") or ""), str(record.get("chat_id") or chat)
        topic_id = str(record.get("topic_id") or getattr(ctx, "topic_id", ""))
        try:
            where, why = lost_notice.place(getattr(self.runtime, "access", None), ctx, record, chat, topic_id)
            if where is None:
                self.runtime.log(f"lost supplement not said ({why}) message={mid[-10:]}")
                return
            # The topic is in the key: an edit passed on to two topics has one message id (app/steer/source_watch.py).
            key = f"{topic_id[:16]}-{mid}-{how or record.get('status') or ''}"
            self.messenger.reply(dataclasses.replace(ctx, topic_id=topic_id, reply_to_message_id=where.reply_to), chat,
                                 lost_notice.words(where, record, how), self.voice.key("supplement-lost", key),
                                 voice=self.voice)
        except Exception as exc:  # noqa: BLE001 - the delivery record says what became of it
            self.runtime.log(f"lost supplement notice not sent message={mid[-10:]}: {type(exc).__name__}")

    def _show_safely(self, ctx, record):
        """``show_steer_receipt`` that only logs what fails: the record says where the supplement is."""
        if not record:
            return
        try:
            self.show_steer_receipt(ctx, record)
        except Exception as exc:  # noqa: BLE001 - the next paint of the receipt shows it
            self.runtime.log(f"steer receipt not repainted: {type(exc).__name__}")

    def stops_commands(self, ctx):
        """Whether this Harness's tasks can have the command they wait on stopped for a supplement (its run handle's
        ``stop_command``, core/gates.py STOP_COMMANDS): Claude Code's and Antigravity's on this machine can
        (app/steer/steer_interrupt.py)."""
        return gates.allows(backend_capabilities(getattr(self.harness, "backend", None), ctx), gates.STOP_COMMANDS, ctx)

    def reports_reads(self, ctx):
        """Whether this Harness's tasks report a supplement read (steer_read): Claude, Codex and Antigravity do."""
        return getattr(backend_capabilities(getattr(self.harness, "backend", None), ctx), "steer_reads", False) is True

    def end_unread_steers(self, ctx, job, *, listed=False):
        """The task ended. On a harness that reports reads (Claude), a supplement still "sent" was never
        read: its receipt says so and offers 重新排队执行. Others never report reads: theirs stay as they are.
        The butler's have no receipt: they become turns of their own (``requeue_lost``), and so do a topic's
        messages that went in as they arrived (``on_arrival``), their receipts saying it. The fourth way (WAVE12
        W2-B): words handed to a topic (``handed``: the butler's, a lead's, an edit's) become its next turn with the
        轮次来源 they came with, held for a question it waits on instead (``held_for_question``); a topic's other
        supplements with no receipt are only said (``tell_lost``). The Bridge's own (``internal``)
        neither. ``listed``: a stopped or refused butler turn's card listed its supplements (app/butler/butler_reply.py), so
        they get neither a turn nor a line of their own under the owner's message."""
        since = (getattr(job, "timings", None) or {}).get("backend_requested", 0)
        main, arrived, passed, untold = [], [], [], []
        family = traits_of(job).lists_supplements
        for record in end_unread(ctx.state_dir, job.message_id, since):
            if internal(record):
                continue
            if on_arrival(record):
                arrived.append(record)
            elif record.get("receipt"):
                background.start(background.CARD_UPDATES, self.show_steer_receipt, ctx, record)
            elif family and listed:
                continue  # Its card listed them.
            elif handed(record):
                passed.append(record)
            elif family:
                main.append(record)
            else:
                untold.append(record)
        if arrived:
            # A topic's messages that went in as they arrived: rounds of their own, marked before they are shown.
            self.requeue_lost(ctx, job, arrived)
            for record in arrived:
                background.start(background.CARD_UPDATES, self.show_steer_receipt, ctx, record)
        requeued = {record.get("mid") for record in self.requeue_lost(ctx, job, main)} if main else set()
        for record in main:
            if record.get("mid") not in requeued:
                background.start(background.CARD_UPDATES, self.tell_lost, ctx, record, "", job.chat_id)
        requeued = {record.get("mid") for record in self.requeue_lost(ctx, job, passed)} if passed else set()
        for record in [*(record for record in passed if record.get("mid") not in requeued), *untold]:
            background.start(background.CARD_UPDATES, self.tell_lost, ctx, record, "", job.chat_id)

    def settle_held_at_end(self, ctx, job):
        """The task ``job`` left the registry (app/app.py process_reply_job; a task runner's end once more after its
        inbox stops, app/turns/runner.py): the supplements it still held were never sent (one that came after its result
        is held, the backend no longer taking any) and are settled at once (``drop_held_steers``: the butler's
         become turns of their own, marked for the Bridge in a task runner), not on the steer-hold
        thread's next tick, which a task runner's exit cut off: they stayed held and the owner heard nothing
        (ACCEPT-344-A). Never raises."""
        reason = "任务已经在收尾，这条补充没有发出" if job.execution_started else "任务在准备好之前就结束了，这条补充没有发出"
        try:
            self.drop_held_steers(ctx, job, reason, listed=job.supplements_listed)
        except Exception as exc:  # noqa: BLE001 - the job has ended all the same
            self.runtime.log(f"held supplements not settled job=#{job.job_id}: {type(exc).__name__}")

    def drop_held_steers(self, ctx, job, reason="任务在准备好之前就结束了，这条补充没有发出", *, listed=False):
        """The task ended before it could take them: they were never sent. ``listed``: a stopped or refused
        butler turn's card listed them (app/butler/butler_reply.py show_dropped): no turn and no line of their own,
        as ``end_unread_steers`` has it."""
        with job.held_lock:
            held, job.held_steers = dict(job.held_steers), {}
        for mid in held:  # In order: the butler's queue as turns of their own in the order they came.
            if listed and traits_of(job).lists_supplements:
                update_delivery(delivery_path(ctx.state_dir, job.topic_id, mid), status="refused", error=reason)
                continue
            self.settle_steer(ctx, job, mid, status="refused", error=reason)
