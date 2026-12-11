"""夜间自动推进 at the Bridge (docs/usage.md 夜间自动推进, core/night_auto_advance.py): one thread that answers the topics' question
cards stamped when they were asked, once their wait is over, with their recommended options, as the Bridge (party ``bridge``,
channel ``auto``): the same answer path as the web page's (app/web/web_ops.py answer), never the owner's word.

Every TICK seconds it reads the pending question records that carry a stamp (none: nothing else is read). For each, the
settings decide (``verdict``): its time come, it is answered; not yet, it waits; else (the setting turned off, the quiet hours
over, the topic no longer one a card can answer) its stamp is dropped and its card painted again without the line. An answer
that fails is tried again at the next look, MAX_TRIES times, then the stamp is dropped: the card waits for the owner as any.
"""
from __future__ import annotations

import dataclasses
import time
from pathlib import Path

from covey.app.answers import AUTO, AnswerBy
from covey.core import butler_settings, night_auto_advance, quiet_hours, turn_source
from covey.core.loops import every
from covey.core.store import directory_store, update_question

TICK = 30  # Seconds between looks: a card goes on at most this late.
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

    def tick(self, ctx, now=None) -> list:
        """One look at ``now``: the tokens answered."""
        state = Path(ctx.state_dir)
        rows = directory_store(state / "questions").query(
            lambda record: night_auto_advance.plan(record) is not None, status="pending")
        self.tries = {token: n for token, n in self.tries.items() if any(row.get("token") == token for _, row in rows)}
        if not rows:
            return []
        settings = butler_settings.load(state)
        now = time.time() if now is None else now
        active = quiet_hours.bounds(now, settings=settings)
        store = directory_store(state / "questions")
        topic_counts: dict[str, int] = {}
        answered = []
        for path, record in sorted(rows, key=lambda row: night_auto_advance.plan(row[1])["at"]):
            if self.runtime.shutdown.is_set():
                break
            said = night_auto_advance.verdict(record, settings, now)
            if said == night_auto_advance.WAIT:
                continue
            target = self.target(state, record)
            if target is None:
                said = "话题已结束或不能在卡上作答"
            if said == night_auto_advance.DUE and active is not None:
                topic_id = str(record.get("topic_id") or "")
                if topic_id not in topic_counts:
                    past = [row for _, row in store.query(topic_id=topic_id, status="answered", readonly=True)]
                    topic_counts[topic_id] = night_auto_advance.topic_window_count(past, topic_id, active[0], active[1])
                if topic_counts[topic_id] >= night_auto_advance.MAX_PER_TOPIC_PER_WINDOW:
                    said = f"本晚已自动推进 {night_auto_advance.MAX_PER_TOPIC_PER_WINDOW} 次"
            if said != night_auto_advance.DUE:
                self.drop(path, record, target, said)
            elif self.answer(path, record, target):
                topic_id = str(record.get("topic_id") or "")
                if topic_id:
                    topic_counts[topic_id] = topic_counts.get(topic_id, 0) + 1
                answered.append(record["token"])
        return answered

    def target(self, state, record):
        """(app, ctx) of the ordinary topic ``record`` asks in, as a click on its card reaches it (app/topics.py ``target``:
        none for the butler's, a lead's, a retired or a 代答 topic's); None for none."""
        topic, chat = str(record.get("topic_id") or ""), str(record.get("chat_id") or "")
        found = self.topics.target(state, topic, chat)
        if found is None or found[2].get("proxy"):
            return None
        app, ctx, _ = found
        return app, dataclasses.replace(ctx, topic_id=topic)

    def drop(self, path, record, target, why) -> None:
        """``record``'s stamp dropped (it waits for the owner as any card) and its card painted again without the line."""
        token = str(record.get("token") or "")
        self.tries.pop(token, None)
        dropped = update_question(path, lambda current: night_auto_advance.dropped(current)
                                  if night_auto_advance.plan(current) is not None else None, expected={"pending"})
        self.runtime.log(f"night auto-advance dropped token={token[:10]}: {why}")
        if dropped is not None and target is not None:
            app, ctx = target
            app.questions.paint_question_state(ctx, dropped)

    def answer(self, path, record, target) -> bool:
        """``record`` answered with its recommended options (app/answers.py submitted_answer, FIELD); whether it was."""
        app, ctx = target
        token = str(record["token"])
        fields = {**night_auto_advance.picks(record), night_auto_advance.FIELD: True}
        try:
            app.questions.submit_answer(ctx, str(record["chat_id"]), token, fields, EVENT_PREFIX + token,
                                        by=AnswerBy(party=turn_source.PARTY_BRIDGE, channel=AUTO))
        except Exception as exc:  # noqa: BLE001 - one card's failure is logged and tried again; the others go on
            tries = self.tries.get(token, 0) + 1
            self.tries[token] = tries
            self.runtime.log(f"night auto-advance failed token={token[:10]} try={tries}: {type(exc).__name__}: {exc}")
            if tries >= MAX_TRIES:
                self.drop(path, record, target, f"试了 {tries} 次没答上")
            return False
        self.tries.pop(token, None)
        self.runtime.log(f"night auto-advance answered token={token[:10]} topic={str(record.get('topic_id'))[:12]} "
                         f"job=#{record.get('job_id')}")
        return True
