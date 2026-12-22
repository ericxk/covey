"""The page told that a task stopped or ended, from memory (docs/web.md 停下和做完先推).

A stop used to reach the page with the whole topic, built again from the disk: 3.3 s at the median and 14 s at p90 on the network
disk (2026-12-21), behind whatever else was being built, and not at all while no Bridge ran. ``TurnEnds`` keeps the turn items the
page shows as running (what WebSync posted last) and, when a task's record says it is stopping, stopped or ended, posts that turn
and its topic again with only that changed. Nothing is read from the disk, no other push is waited for. The topic built whole
follows (WebSync.touch_topics) and takes their place by its later ``ver``.

- ``end_of`` is the news itself, {topic_key, job_id, status, ended_at, body}: what a page that talks to this machine directly would be
  sent as it is; ``turn_with`` and ``topic_with`` say it in the items of today's page.
- Its thread runs from before the Bridge reads its records to after its last task runner was let go (app/unified.py main): ``start``
  loads the page's sent ledger and image index first, then takes up what the Bridge before left running on the page (``save``), so
  what stopped between the two is the first thing sent; ``close`` sends what is known by then and saves both ``sent.json`` and
  ``running-turns.json``."""
from __future__ import annotations

import threading
import time
from pathlib import Path

from covey.app.web import web_turns
from covey.app.web.web_collect import STATE_BY_TONE, Collector, owner_turn, topic_view
from covey.core import butler_tracks, look, rich_md, store, web_sync
from covey.core.butler import is_butler_root_or_track
from covey.core.failure import is_owner_cancel
from covey.core.jobs import as_shown, jobs_dir
from covey.core.state import epoch_seconds, read_object, write_json
from covey.core.statuses import RUNNING
from covey.core.store import directory_store

SAVED = "running-turns.json"  # <state>/web/: the running turns and their topics as the page had them when this process ended.
SAVED_KEEP = 3600.0  # An older one is not taken up: the page has them from someone else, or not at all, by then.
LOOK_SECONDS = 1.0  # A look without news, for a record no listener heard of (no 本机实时通道, a store still catching up).
GAP = 0.05  # Between two looks: one task writes its record several times as it ends.
BACKOFF_MOST = 30.0
CLOSE_SECONDS = 2.0
STOPPING_SECONDS = 3.0  # How much longer a Bridge that goes waits for a stop under way, which the next would tell 10 s later.
ENDED_HERE = frozenset({"done", "failed", "cancelled"})  # An interrupted one's card and turn are the recovery's to word.
ACTIVE_STOPPING = frozenset({"running", "cancel_requested"})  # States where ``stops_sent`` still means a stop is on its way.


def end_of(record, now=None) -> dict | None:
    """What is new of the task ``record`` for a page that shows it running: {topic_key, job_id, status, ended_at, body}, ``status``
    "stopping" (asked to), "stopped", "done" or "failed"; None while it just runs, and for an end that is not told so."""
    record = as_shown(record)
    status = str(record.get("status") or "")
    news = {"topic_key": str(record.get("topic_id") or ""), "job_id": str(record.get("job_id") or ""), "ended_at": 0, "body": ""}
    if status == "cancel_requested":
        return {**news, "status": "stopping"}
    if status not in ENDED_HERE or record.get("quiet_skip") is True:
        return None
    said = record.get("final_text") or (record.get("status_message") if status == "cancelled" else "")
    return {**news, "ended_at": int(epoch_seconds(record.get("updated_at")) or now or time.time()), "body": str(said or ""),
            "status": status if status != "cancelled" else "stopped" if is_owner_cancel(record) else "failed"}


def turn_with(data, news, failure=None) -> dict:
    """The running turn ``data`` with ``news`` (``end_of``) in it; an answer replaces its progress notes, a stop keeps them when it
    says nothing itself."""
    if news["status"] == "stopping":
        return {**data, "stopping": True}
    out = {key: value for key, value in data.items() if key != "stopping"}
    out.update(status=news["status"], ended_at=news["ended_at"], body=news["body"] or data.get("body") or "")
    if failure:
        out.update(failure=failure, status="failed")
    return out


def topic_with(body, news, chosen, others) -> dict | None:
    """The topic item ``body`` with ``news`` in it: 正在停 on the task its progress is of, or 已停止 once that one stopped by someone's
    choice (``chosen``) and nothing else of the topic is open (``others``). None to leave it to the whole build: a topic that asks
    or waits, a result (its unread mark is the board's to say), a stop nobody chose."""
    progress = body.get("progress") if isinstance(body.get("progress"), dict) else {}
    if str(progress.get("job_id") or "") != news["job_id"] or body.get("tone") not in ("running", "stuck"):
        return None
    if news["status"] == "stopping":
        return {**body, "progress": {**progress, "stopping": True}}
    if not chosen or others or body.get("queued_jobs"):
        return None
    out = {key: value for key, value in body.items() if key != "progress"}
    kind = str(body.get("kind") or "topic")
    view = topic_view("cancelled", kind=kind, board=body.get("board"), unseen=bool(body.get("unseen")),
                      by_member=(body.get("started_by") or {}).get("by") == "member")
    return {**out, "tone": "cancelled", "state": STATE_BY_TONE["cancelled"], "view": view}


class TurnEnds:
    """``sync``: the WebSync whose items, clock and client it posts with."""

    def __init__(self, sync) -> None:
        self.sync = sync
        # (topic, the butler's track) -> the item last posted of the turn the page shows running there. Under ``sync.backlog_lock``.
        self.turns = {}
        self.news, self.closing = threading.Event(), threading.Event()
        self.thread = None
        self.failed = 0

    # -- what the page shows -----------------------------------------------------------------------------------------------

    def posted(self, item) -> None:
        """A turn item the page took (WebSync.mark_sent, under ``backlog_lock``). One turn runs on a track at a time: the page drops the
        one before when the next comes."""
        data = item.get("data") or {}
        place = (data.get("topic_key"), data.get("track"))
        job_id = str(data.get("job_id") or "")
        if data.get("role") == "agent" and data.get("status") == "running" and job_id.isdigit():
            self.turns[place] = item
        elif (before := self.turns.get(place)) is not None and (
                before["key"] == item["key"] or before["data"]["job_id"] == job_id):
            del self.turns[place]
            self.sync.runtime.stops_sent.discard(job_id)

    def gone(self, topics) -> None:
        """Topics the page no longer has (WebSync.post_hot, _purge_discarded_topic, under ``backlog_lock``)."""
        for place in [place for place in self.turns if place[0] in topics]:
            job_id = str((self.turns[place].get("data") or {}).get("job_id") or "")
            del self.turns[place]
            if job_id:
                self.sync.runtime.stops_sent.discard(job_id)

    def drop_job(self, job_id: str) -> None:
        """Drop ended running turns of ``job_id`` left to the whole build (butler/lead wake-ups, rich figure/ui answers)."""
        with self.sync.backlog_lock:
            for place in [place for place, item in self.turns.items() if item["data"]["job_id"] == job_id]:
                del self.turns[place]
        self.sync.runtime.stops_sent.discard(job_id)

    # -- its thread --------------------------------------------------------------------------------------------------------

    def start(self) -> None:
        if self.thread is not None or not web_sync.enabled() or not self.sync.env.state_dir:
            return
        if not self.sync.sent_loaded:
            self.sync.load_sent()
        self.sync.images_ready()
        self.take_up()
        store.listen(self.heard)
        self.thread = threading.Thread(target=self.run, name="web-ends", daemon=True)
        self.thread.start()

    def heard(self, folder, _name) -> None:
        if folder == "jobs":
            self.news.set()

    def run(self) -> None:
        """Until ``close``, not until the Bridge's shutdown: a stop asked just before it still ends meanwhile."""
        wait = 0.0  # At once: what the Bridge before left running.
        while not self.closing.is_set():
            self.news.wait(wait)
            self.news.clear()
            wait = self.attempt()
            self.closing.wait(GAP)

    def attempt(self) -> float:
        """One ``step``; how long to wait for news before the next. A failing page is tried again, 2, 4 ... BACKOFF_MOST seconds apart."""
        try:
            self.step()
        except Exception as exc:  # noqa: BLE001 - the whole build says it too
            self.failed += 1
            if self.failed == 1 or self.failed % 10 == 0:
                self.sync.runtime.log(f"web sync ends failed ({self.failed}): {type(exc).__name__}: {self.sync.why(exc)}")
            self.closing.wait(min(BACKOFF_MOST, 2.0 ** min(self.failed, 5)))
            return 0.0
        self.failed = 0
        return LOOK_SECONDS

    def close(self, timeout=CLOSE_SECONDS) -> None:
        """What stopped or ended by now sent, waiting ``timeout`` at most, and what still runs kept for the next process. A stop under
        way is waited for first, STOPPING_SECONDS at most: a task mostly stops within a second or two."""
        running = self.thread
        if running is None:
            return
        stop_end = time.monotonic() + STOPPING_SECONDS
        deadline = stop_end + timeout

        def last() -> None:
            try:
                while time.monotonic() < stop_end and self.stopping():
                    time.sleep(GAP)
            except Exception as exc:  # noqa: BLE001 - only a wait: what is known by now is sent all the same
                self.sync.runtime.log(f"web sync ends does not wait for a stop: {type(exc).__name__}: {self.sync.why(exc)}")
            self.closing.set()
            self.news.set()
            # Join within the shared budget so the final attempt runs before close() saves, and never re-enter attempt()
            # concurrently if the worker thread is still stuck inside step().
            left = max(0.0, deadline - time.monotonic())
            running.join(min(timeout, left))
            if not running.is_alive():
                self.attempt()

        sender = threading.Thread(target=last, name="web-ends-last", daemon=True)
        sender.start()
        sender.join(max(0.0, deadline - time.monotonic()) + 0.5)
        store.unlisten(self.heard)
        self.closing.set()
        self.thread = None
        if not sender.is_alive() and self.sync.sent_changed:
            self.sync.save_sent()
        self.save()

    def stopping(self) -> bool:
        """Whether a stop is under way: one the page asked that this process still does (about a second), or a turn the page shows
        running that is still active and was asked to stop (by its record or, before its task runner wrote that, ``Runtime.stops_sent``)."""
        with self.sync.inflight_lock:
            if self.sync.stops:
                return True
        with self.sync.backlog_lock:
            shown = frozenset(int(item["data"]["job_id"]) for item in self.turns.values())
        if not shown:
            return False
        found = directory_store(jobs_dir(Path(self.sync.env.state_dir))).query(job_id=shown, readonly=True)
        stops_sent = self.sync.runtime.stops_sent
        for _, record in found:
            number = str(record.get("job_id") or "")
            if record.get("quiet_skip") is True:
                stops_sent.discard(number)
                continue
            status = str(as_shown(record).get("status") or "")
            if status == "cancel_requested":
                return True
            if status == "running":
                if number in stops_sent:
                    return True
            elif status not in ACTIVE_STOPPING:
                stops_sent.discard(number)
        return False

    # -- the news ----------------------------------------------------------------------------------------------------------

    def step(self) -> int:
        """The records of the turns the page shows running, from memory, and what is new of them posted: how many items."""
        if not self.turns:
            return 0
        ver = self.sync.ver_clock.next()  # Before the records are read, as every build's.
        return sum(self.tell(record, end, ver) for record, end in self.ending())

    def ending(self) -> list:
        """(record, ``end_of``) of the turns the page shows running that stop or ended."""
        with self.sync.backlog_lock:
            shown = frozenset(int(item["data"]["job_id"]) for item in self.turns.values())
        if not shown:
            return []
        found = directory_store(jobs_dir(Path(self.sync.env.state_dir))).query(job_id=shown, readonly=True)
        return [(record, end) for _, record in found if (end := end_of(record)) is not None]

    def tell(self, record, news, ver) -> int:
        """``news`` of the task ``record`` posted: its running turns and their topics, as one small batch."""
        sync = self.sync
        with sync.backlog_lock:
            turns = [item for item in self.turns.values() if item["data"]["job_id"] == news["job_id"]]
            topics = {item["data"]["topic_key"]: sync.topic_items.get(item["data"]["topic_key"]) for item in turns}
        if not turns:
            return 0
        if news["status"] in ("done", "failed"):
            # The butler's and a lead's own wake-ups end without a word on the page (web_collect.py lead_entries): the whole build tells.
            turns = [item for item in turns if ((topics[item["data"]["topic_key"]] or {}).get("data") or {}).get("kind") == "topic"]
            if not turns:
                self.drop_job(news["job_id"])
                sync.touch_topics(topics)
                return 0
        shown = as_shown(record)
        chosen = shown.get("status") == "cancelled" and look.record_tone(shown) == "cancelled"
        # Check failure_of on done too: a turn whose reply delivery failed (delivery_ok=False) must appear as failed, not done.
        failure = web_turns.failure_of(shown, sync.env.state_dir) if news["status"] in ("done", "failed") and turns else None
        if news["status"] == "done" and failure is None and turns:
            body = news["body"]
            low = body.lower()
            has_rich = (("figure" in low and bool(rich_md.figures(body)))
                        or ("ui" in low and any(block.kind == rich_md.UI for block in rich_md.blocks(body))))
            if has_rich:
                # Figures and UI blocks need page capability flags, canvas extraction and image hashing: leave them to the whole build
                # so web-ends never hashes on disk nor downgrades rich replies to "在飞书里看" during startup.
                self.drop_job(news["job_id"])
                sync.touch_topics(topics)
                return 0
            news = {**news, "body": self.answer(news, shown)}
        made = [web_sync.item("turn", item["key"], turn_with(item["data"], news, failure), ver=ver) for item in turns]
        for topic, item in topics.items():
            body = topic_with(item["data"], news, chosen, chosen and self.others_open(record)) if item else None
            if body is not None:
                made.append(web_sync.item("topic", topic, body, ver=ver))
        with sync.backlog_lock:
            fresh = [each for each in made if sync.sent.get((each["type"], each["key"])) != each["rev"]
                     and ver > sync.sent_ver.get((each["type"], each["key"]), 0)]
        if not fresh:
            return 0
        began = time.monotonic()
        with sync.client.urgent():
            count = sync.post_batch(fresh)
        sync.runtime.log(f"web sync told the page job=#{news['job_id']} {news['status']} items={count} "
                         f"ms={(time.monotonic() - began) * 1000:.0f}")
        if news["status"] != "stopping":
            sync.touch_topics(topics)
        return count

    def answer(self, news, record) -> str:
        """A plain-text answer's words as the page draws them (Collector.agent_entry + owner_turn memory/link cleanup)."""
        reader = Collector(self.sync.env, None, self.sync.runtime.log, self.sync.images, shared=self.sync.shared)
        reader.now = time.time()
        entry = reader.agent_entry({"content": news["body"]}, news["topic_key"], news["ended_at"])
        chat = str(record.get("chat_id") or "")
        return owner_turn(Path(self.sync.env.state_dir), chat, entry)["body"]

    def others_open(self, record) -> bool:
        """Whether another task of the topic (of any of the butler's tracks) is queued or runs."""
        chat, topic = str(record.get("chat_id") or ""), str(record.get("topic_id") or "")
        family = butler_tracks.family_ids(chat) if is_butler_root_or_track(topic, chat) else (topic,)
        rows = directory_store(jobs_dir(Path(self.sync.env.state_dir))).query(topic_id=frozenset(family), status=frozenset(RUNNING),
                                                                             readonly=True)
        return any(other.get("job_id") != record.get("job_id") and as_shown(other).get("status") in RUNNING for _, other in rows)

    # -- from one process to the next --------------------------------------------------------------------------------------

    def path(self) -> Path:
        return Path(self.sync.env.state_dir) / web_sync.FOLDER / SAVED

    def save(self) -> None:
        with self.sync.backlog_lock:
            turns = list(self.turns.values())
            topics = [item for topic in {place[0] for place in self.turns} if (item := self.sync.topic_items.get(topic))]
        try:
            self.path().parent.mkdir(parents=True, exist_ok=True)
            write_json(self.path(), {"base_url": self.sync.client.settings().base_url, "saved_at": time.time(),
                                     "turns": turns, "topics": topics}, ensure_ascii=False)
        except (OSError, ValueError) as exc:  # The next process builds these topics whole, as it did before.
            self.sync.runtime.log(f"web sync running turns not kept: {type(exc).__name__}")

    def take_up(self, now=None) -> None:
        saved, now = read_object(self.path()), time.time() if now is None else now
        try:
            same = bool(saved) and saved.get("base_url") == self.sync.client.settings().base_url
            if not same or not 0 <= now - float(saved.get("saved_at") or 0) < SAVED_KEEP:
                return
            with self.sync.backlog_lock:
                for item in saved["topics"]:
                    self.sync.topic_items.setdefault(item["key"], item)
                for item in saved["turns"]:
                    self.posted(item)
        except (ValueError, TypeError, KeyError) as exc:
            self.sync.runtime.log(f"web sync running turns not taken up: {type(exc).__name__}")
