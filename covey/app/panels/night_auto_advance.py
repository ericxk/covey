"""托管's watcher at the Bridge (docs/usage.md 夜间自动推进, core/night_auto_advance.py): one thread that answers the topics' question
cards stamped to go on by themselves, once their wait is over, with their recommended options, as the Bridge (party ``bridge``,
channel ``auto``): the same answer path as the web page's (app/web/web_ops.py answer), never the owner's word.

Every TICK seconds it first ends what is over (``expire``: 忙碌托管 of an older file back to the mode it was turned on from; the
temporary window and 全部暂停 of a file with ``autonomy_v2``; the page's 设置 follows the file's stat, app/web/web_sync.py
``settings_items``), then reads the pending question records that carry a stamp, and while a window is open with
``retroactive_stamp`` on, those a window could stamp. Each is judged for its topic's 范围 (core/autonomy_scope.py ``reach``,
read once a look for each topic): 停托 or out of 只托勾选, its stamp is dropped; a level of its own is the most it goes on at.
A change of a topic's or a project's setting looks at once at that topic's cards, or the project's (``look_again``), without
answering any: that is left to the next look. For each stamped one, the settings decide (``verdict``): its time come, it
is answered, unless its topic's cards went on ``cap`` times in the window or 信任's hours ran out (``limit``); not yet, it waits;
its window goes on otherwise (another level or wait: MOVED), it is stamped again with its whole wait from now, or loses its stamp
when the new level does not allow it; else (paused, out of 范围, its window over, the topic no longer one a card can answer) its
stamp is dropped. A card already waiting for the owner when a window opens is stamped with its whole wait from now. Either way
its card is painted again. A card its topic's cap or 信任's hours stop when its time comes (or when its window moves) is marked
FUSED as its stamp is dropped: its card says why it waits, and 托管小结 (app/panels/autonomy_recap.py) tells the owner. An
answer that fails is tried again at the next look, MAX_TRIES times, then the stamp is dropped and the card marked
(``FAILED``): it waits for the owner as any, never stamped again.
"""
from __future__ import annotations

import dataclasses
import time
from pathlib import Path
from types import SimpleNamespace

from covey.app.answers import AUTO, AnswerBy
from covey.app.questions.question_display import question_card_lock
from covey.app.runner_ipc import Unconfirmed
from covey.core import autonomy_scope, butler_settings, night_auto_advance, turn_source, waiting
from covey.core.loops import every
from covey.core.state import read_object
from covey.core.store import directory_store, update_question

TICK = 30  # Seconds between looks: a card goes on at most this late, and a change of the settings shows on its card as late.
START_WAIT = 30  # Seconds after the Bridge starts before the first.
MAX_TRIES = 3
EVENT_PREFIX = "night-auto-"  # The answer's event id: its question's token after it.


class NightAutoAdvance:
    """The feature object (app/unified.py): its thread."""
    name = "night-auto-advance"

    def __init__(self, runtime, topics) -> None:
        self.runtime, self.topics = runtime, topics
        self.tries: dict[str, int] = {}  # Failed answers by token, for MAX_TRIES.

    def threads(self):
        return ((self.name, self.run),)

    def run(self, ctx) -> None:
        if self.runtime.shutdown.wait(START_WAIT):
            return
        every(self.runtime, TICK, self.tick, args=(ctx,), isolate=self.name)

    def tick(self, ctx, now=None, topics=None) -> list:
        """One look at ``now``: the tokens answered. ``topics``: only the cards of these, none answered (``look_again``)."""
        state = Path(ctx.state_dir)
        now = time.time() if now is None else now
        settings = self.expire(state, now)
        autonomy = night_auto_advance.autonomy_of(settings, now)
        retro = autonomy.retroactive_stamp and night_auto_advance.timed(autonomy, now)
        store = directory_store(state / "questions")
        rows = store.query(lambda record: (topics is None or record.get("topic_id") in topics) and (
            night_auto_advance.plan(record) is not None or (retro and night_auto_advance.stampable(record))), status="pending")
        if topics is None:
            tokens = {row.get("token") for _, row in rows}
            self.tries = {token: n for token, n in self.tries.items() if token in tokens}
        pasts: dict[str, list] = {}  # A topic's answered cards, read once a look; dropped once one of its cards is answered.
        scopes: dict[str, autonomy_scope.Reach] = {}  # A topic's 范围, read once a look.
        unsure: set[str] = set()  # Topics a card of which a task runner may have taken unconfirmed: the rest wait a look.
        answered = []
        for path, record in sorted(rows, key=lambda row: (night_auto_advance.plan(row[1]) or {"at": now})["at"]):
            if self.runtime.shutdown.is_set():
                break
            found, topic = night_auto_advance.plan(record), str(record.get("topic_id") or "")
            if topic not in scopes:
                scopes[topic] = autonomy_scope.reach(state, topic, autonomy)
            scope = scopes[topic]
            if found is None:
                opened = night_auto_advance.window(settings, now, scope)
                if opened is not None:
                    self.stamp_waiting(state, store, pasts, path, record, opened, now)
                continue
            said = night_auto_advance.verdict(record, settings, now, scope)
            if said == night_auto_advance.WAIT or (said == night_auto_advance.DUE and topics is not None):
                continue
            target = self.target(state, record)
            if target is None:
                self.drop(path, record, None, "话题已结束或不能在卡上作答")
                continue
            current = night_auto_advance.holding(found, settings, now, scope)
            if said == night_auto_advance.MOVED:
                past = self.past(store, pasts, topic)
                why = night_auto_advance.admission(record, current, now, past)
                if why:  # Only its topic's cap or 信任's hours: the card says so (FUSED).
                    self.drop(path, record, target, why,
                              fused=night_auto_advance.placed(record, current, now, past).get(night_auto_advance.FUSED))
                else:
                    self.restamp(path, record, target, current, now, "托管设置变了，从现在重新起算等待")
                continue
            if said != night_auto_advance.DUE:
                self.drop(path, record, target, said)
                continue
            if topic in unsure:
                continue
            stopped = night_auto_advance.limit(record, current, now, self.past(store, pasts, topic))
            if stopped:
                self.drop(path, record, target, stopped, fused=night_auto_advance.fuse(stopped, now))
            elif self.answer(path, record, target, now, unsure):
                pasts.pop(topic, None)
                answered.append(record["token"])
        return answered

    def look_again(self, state_dir, topics) -> None:
        """A look now at the pending cards of ``topics`` (a topic's or a project's 托管 setting just changed): stamps dropped,
        moved or added and the cards painted again, as the next look would, never answered here (the watcher's own look does).
        Never raises: the next look does it anyway."""
        try:
            self.tick(SimpleNamespace(state_dir=state_dir), topics=frozenset(topics))
        except Exception as exc:  # noqa: BLE001 - a setting is written already; the look every TICK seconds catches up
            self.runtime.log(f"night auto-advance look after a scope change failed: {type(exc).__name__}: {exc}")

    def past(self, store, pasts, topic) -> list:
        """``topic``'s cards that went on (core/night_auto_advance.py COUNTED: answers on their way too), read once a look
        (``pasts``)."""
        if topic not in pasts:
            pasts[topic] = ([row for _, row in store.query(topic_id=topic, status=night_auto_advance.COUNTED, readonly=True)]
                            if topic else [])
        return pasts[topic]

    def stamp_waiting(self, state, store, pasts, path, record, opened, now) -> None:
        """``record``, a card already waiting for the owner when the window ``opened`` is open (``retroactive_stamp``), stamped
        with its whole wait from ``now`` when it may go on in it (``admission``) and its topic is one a card can answer."""
        if (night_auto_advance.refusal(record, opened) or not waiting.classify_question(record).asks_owner
                or night_auto_advance.admission(record, opened, now,
                                                self.past(store, pasts, str(record.get("topic_id") or "")))):
            return
        target = self.target(state, record)
        if target is not None:
            self.restamp(path, record, target, opened, now, "开窗时已在等你，从现在起算等待")

    def expire(self, state, now):
        """The butler's settings at ``now``, what is over ended first (core/night_auto_advance.py ``expired``, written under the
        settings' lock only while the file still says it, core/butler_settings.py ``revise``)."""
        settings = butler_settings.load(state)
        if not night_auto_advance.expired(settings, now):
            return settings
        after = butler_settings.revise(state, lambda current: night_auto_advance.expired(current, now))
        if after is None:
            return butler_settings.load(state)
        self.runtime.log(f"autonomy over: temporary window or pause ended, or a window's end brought back, "
                         f"mode {after.autonomy_mode}")
        return after

    def target(self, state, record):
        """(app, ctx) of the ordinary topic ``record`` asks in, as a click on its card reaches it (app/topics.py ``target``:
        none for the butler's, a lead's, a retired or a 代答 topic's); None for none."""
        topic, chat = str(record.get("topic_id") or ""), str(record.get("chat_id") or "")
        found = self.topics.target(state, topic, chat)
        if found is None or found[2].get("proxy"):
            return None
        app, ctx, _ = found
        return app, dataclasses.replace(ctx, topic_id=topic)

    def restamp(self, path, record, target, found, now, why) -> None:
        """``record`` stamped to go on in the window ``found`` with its whole wait from ``now``, under its lock only while
        its stamp is still the one this look read and the owner did not hold it; its card painted again."""
        seen = night_auto_advance.plan(record)
        stamp = {night_auto_advance.RECORD: night_auto_advance.planned(found, now)}

        def change(current):
            if (night_auto_advance.plan(current) != seen or current.get(night_auto_advance.HELD) is True
                    or current.get(night_auto_advance.FAILED) is True):
                return None
            return {**{key: value for key, value in current.items() if key != night_auto_advance.FUSED}, **stamp}
        stamped = update_question(path, change, expected={"pending"})
        if stamped is None:
            return
        self.runtime.log(f"night auto-advance stamped token={str(record.get('token') or '')[:10]} "
                         f"level={found.level} at=+{found.wait}s: {why}")
        app, ctx = target
        with question_card_lock(path):
            latest = read_object(path) or stamped
            app.questions.paint_question_state(ctx, latest)

    def drop(self, path, record, target, why, failed=False, fused=None) -> None:
        """``record``'s stamp dropped (it waits for the owner as any card; ``failed``: marked never to be stamped again;
        ``fused``: its FUSED, its topic's cap or 信任's hours stopped it, which its card says instead) and its card painted
        again without the line."""
        token = str(record.get("token") or "")
        self.tries.pop(token, None)

        def change(current):
            left = night_auto_advance.withdrawn(current, fused)
            return {**left, night_auto_advance.FAILED: True} if failed and left is not None else left
        dropped = update_question(path, change, expected={"pending"})
        self.runtime.log(f"night auto-advance dropped token={token[:10]}: {why}")
        if dropped is not None and target is not None:
            app, ctx = target
            with question_card_lock(path):
                latest = read_object(path) or dropped
                app.questions.paint_question_state(ctx, latest)

    def answer(self, path, record, target, now, unsure) -> bool:
        """``record`` answered with its recommended options (app/answers.py submitted_answer, FIELD) as the look at ``now``
        chose it; whether it was. Its last check is made as the answer is written, at the time then (app/questions/
        questions.py ``_last_word``, in the Bridge or the task runner it is handed to): a card it refuses (its window ended
        meanwhile, its cap lowered, 停托 since) is left as that check left it, never counted as a failed answer. One handed to
        a task runner that did not confirm it (app/runner_ipc.py Unconfirmed) may have gone: its topic goes into ``unsure``,
        and its other cards wait for the next look, when its count reads what that runner wrote."""
        app, ctx = target
        token = str(record["token"])
        fields = {**night_auto_advance.picks(record), night_auto_advance.FIELD: True, night_auto_advance.AT: now}
        try:
            app.questions.submit_answer(ctx, str(record["chat_id"]), token, fields, EVENT_PREFIX + token,
                                        by=AnswerBy(party=turn_source.PARTY_BRIDGE, channel=AUTO))
        except night_auto_advance.Withdrawn as refused:
            self.tries.pop(token, None)
            self.runtime.log(f"night auto-advance withdrawn at its last check token={token[:10]}: {refused.why}")
            return False
        except Exception as exc:  # noqa: BLE001 - one card's failure is logged and tried again; the others go on
            if isinstance(exc, Unconfirmed):
                unsure.add(str(record.get("topic_id") or ""))
            tries = self.tries.get(token, 0) + 1
            self.tries[token] = tries
            self.runtime.log(f"night auto-advance failed token={token[:10]} try={tries}: {type(exc).__name__}: {exc}")
            if tries >= MAX_TRIES:
                self.drop(path, record, target, f"试了 {tries} 次没答上", failed=True)
            return False
        self.tries.pop(token, None)
        self.runtime.log(f"night auto-advance answered token={token[:10]} topic={str(record.get('topic_id'))[:12]} "
                         f"job=#{record.get('job_id')}")
        return True
