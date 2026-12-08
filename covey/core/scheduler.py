"""Bounded concurrency across topics; FIFO within each topic.

How many tasks run at once is ``worker_limit``: COVEY_MAX_WORKERS, DEFAULT_WORKERS when it is unset or not a whole number
above 0, at most WORKERS_CEILING. Of those slots RESERVED are kept for the butler's and the projects' leads' turns
(``keeps_slot``): ordinary topics filling the rest never leave the owner's private chat or a project waiting behind them.
2026-11-24 T744: the limit was 10, written in, and a new topic waited with "排队中 · 并发已满（最多 10 个任务）" while the
machine had room for many more; app/submission.py says the same limit as this scheduler (``room_for``)."""

from __future__ import annotations

import queue
import threading
import time
from pathlib import Path
from covey.core import env as cenv, storage_watch, turn_source, waiting
from covey.core.metrics import mark
from covey.core.store import directory_store

ANSWER_PREFIX = "answer-"  # An answer continuation's message_id prefix (app/questions/questions.py).
DEFERRED = object()  # Returned by a worker when a pre-start recheck finds the topic blocked again.

WORKERS_ENV = "COVEY_MAX_WORKERS"
DEFAULT_WORKERS = 32
WORKERS_CEILING = 512  # A value with a few zeros too many is not a run of thousands of processes.
RESERVED = 2  # Of the limit, the slots only the butler's and the leads' turns take.


def worker_limit() -> int:
    """How many tasks may run at once: COVEY_MAX_WORKERS when it is a whole number above 0 (at most WORKERS_CEILING),
    else DEFAULT_WORKERS. Read when the Bridge starts its scheduler and when a message is queued."""
    raw = str(cenv.get(WORKERS_ENV, "") or "").strip()
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_WORKERS
    return min(WORKERS_CEILING, value) if value > 0 else DEFAULT_WORKERS


def topic_limit(limit) -> int:
    """Of ``limit`` slots, how many an ordinary topic's tasks may take together: all but RESERVED, at least one."""
    return max(1, limit - RESERVED)


def keeps_slot(job) -> bool:
    """Whether ``job`` is a turn of the butler or of a project's lead (core/butler.py traits, its row's ``keeps_slot``), which
    may take the reserved slots; False for anything else, and for a job its row cannot be read of."""
    from covey.core.butler import traits_of
    try:
        return traits_of(job).keeps_slot
    except Exception:  # noqa: BLE001 - a job the rows cannot place is an ordinary one.
        return False


def room_for(job, running_topics, limit) -> bool:
    """Whether ``job`` may start while ``running_topics`` (the topics of the tasks running: a count, or how many of them are
    ordinary topics' with ``(all, ordinary)``) take slots of ``limit``: any slot for the butler's and the leads' turns, all
    but the reserved ones for an ordinary topic's."""
    total, ordinary = running_topics if isinstance(running_topics, tuple) else (running_topics, running_topics)
    if total >= limit:
        return False
    return ordinary < topic_limit(limit) or keeps_slot(job)  # Its row read only when the topics' share is full.


def topic_key(job):
    return (job.chat_id, job.topic_id)


def is_answer_continuation(job) -> bool:
    """Whether ``job`` (a job object or job record dict) continues a turn after an answered question card."""
    message_id = job.get("message_id") if isinstance(job, dict) else getattr(job, "message_id", "")
    if str(message_id or "").startswith(ANSWER_PREFIX):
        return True
    source = turn_source.of(job)
    return source is not None and turn_source.kind(source) in (turn_source.ANSWER, turn_source.ANSWER_FOR)


def question_blocks_queue(questions, waiting_jobs=(), jobs_by_key=None) -> bool:
    """Whether an ordinary topic's open blocking questions or ``waiting_user`` turns hold back queued follow-ups.

    Delegates to ``core/waiting.py`` ``waiting_on()`` so queue blocking shares one read model with all other readers.
    """
    return waiting.waiting_on(waiting_jobs, questions, jobs_by_key=jobs_by_key).blocks_queue


def topic_waiting_for_question(state_dir, chat_id, topic_id) -> bool:
    """Whether ``topic_id`` in ``chat_id`` waits on an open blocking question (or an answer in flight).

    Top-level roles (the butler and project leads) accept independent turns while a question waits, so their queues
    are not held back here.
    """
    if not state_dir or not topic_id or not chat_id:
        return False
    from covey.core import projects
    from covey.core.butler import traits
    state = Path(state_dir)
    top = traits(topic_id, chat_id).top_level or projects.is_lead_topic(state, topic_id, chat_id)
    if top:
        return False
    all_questions = [row for _, row in directory_store(state / "questions").query(topic_id=topic_id, chat_id=chat_id)]
    cache = {}

    def lookup():
        if "jobs" not in cache:
            cache["jobs"] = {
                r.get("key"): r
                for _, r in directory_store(state / "jobs").query(topic_id=topic_id, chat_id=chat_id)
                if r.get("key")
            }
        return cache["jobs"]

    if waiting.waiting_on((), all_questions, jobs_by_key=lookup, top_level=False).blocks_queue:
        return True
    waiting_jobs = [r for _, r in directory_store(state / "jobs").query(topic_id=topic_id, chat_id=chat_id, status="waiting_user")]
    return waiting.waiting_on(waiting_jobs, all_questions, jobs_by_key=lookup, top_level=False).blocks_queue


class WorkspaceScheduler:
    def __init__(self, shutdown, incoming, process, log, max_workers=None, state_dir=None):
        self.shutdown, self.incoming = shutdown, incoming
        self.process, self.log = process, log
        self.max_workers = max(1, worker_limit() if max_workers is None else int(max_workers))
        self.state_dir = Path(state_dir) if state_dir is not None else None
        self.active = {}
        self.reserved = set()  # The message ids of the active jobs that are the butler's or a lead's (``keeps_slot``).
        self.roles = {}  # message id -> keeps_slot of a pending or active job, read once: the loop asks every 0.1 s.
        self.lock = threading.Lock()
        self.pending = []

    def keeps(self, job):
        """``keeps_slot`` of ``job``, read once while it waits or runs."""
        if job.message_id not in self.roles:
            self.roles[job.message_id] = keeps_slot(job)
        return self.roles[job.message_id]

    def room(self, job):
        """Whether a slot is free for ``job`` now (``room_for``, its role read once); the caller holds ``lock``."""
        total, ordinary = len(self.active), len(self.active) - len(self.reserved)
        if total >= self.max_workers:
            return False
        return ordinary < topic_limit(self.max_workers) or self.keeps(job)

    def _drain_incoming(self):
        """Move every already-queued item from ``incoming`` into ``pending`` without blocking, dropping cancelled ones."""
        if self.incoming is None:
            return
        while True:
            try:
                queued = self.incoming.get_nowait()
            except queue.Empty:
                break
            if getattr(queued, "cancelled_before_start", False):
                self.roles.pop(queued.message_id, None)
                self.incoming.task_done()
            else:
                self.pending.append(queued)

    def _requeue_deferred(self, job):
        """Put a deferred job back into ``pending`` ahead of later jobs of its topic to preserve FIFO order."""
        key = topic_key(job)
        pos = next((i for i, other in enumerate(self.pending) if topic_key(other) == key), 0)
        self.pending.insert(pos, job)

    def eligible(self, index):
        self._drain_incoming()
        job = self.pending[index]
        key = topic_key(job)
        if key in self.active.values():
            return False
        if getattr(job, "detached_run_dir", None):
            # Adopted runners are already executing in their own process; open questions (including ones
            # the runner just created before restart), start holds, or queued follow-ups must not block watching them.
            return not any(topic_key(j) == key and getattr(j, "detached_run_dir", None) for j in self.pending[:index])
        if any(topic_key(j) == key and getattr(j, "detached_run_dir", None) for j in self.pending):
            return False
        if (getattr(job, "start_held_until", 0) or 0) > time.time():
            return False  # Held for the owner's words (app/butler/butler.py); its topic's later jobs wait behind it.
        if is_answer_continuation(job):
            # Answer continuations take priority over ordinary queued follow-ups paused on a question card.
            return not any(topic_key(j) == key and is_answer_continuation(j) for j in self.pending[:index])
        if any(topic_key(j) == key for j in self.pending[:index]):
            return False
        if any(topic_key(j) == key and is_answer_continuation(j) for j in self.pending[index + 1:]):
            return False
        if self.state_dir is not None and topic_waiting_for_question(self.state_dir, job.chat_id, job.topic_id):
            return False
        return True

    def execute(self, job):
        deferred = False
        try:
            mark(job, 'dispatched')
            deferred = self.process(job) is DEFERRED
        except Exception as exc:  # noqa: BLE001 - keep other workspaces running.
            storage_watch.note_failure(exc, "workspace job")
            self.log(f"workspace job failed: {exc}")
        finally:
            requeued = False
            with self.lock:
                self.active.pop(job.message_id, None)
                self.reserved.discard(job.message_id)
                if (deferred and not getattr(job, "cancelled_before_start", False)
                        and (self.shutdown is None or not self.shutdown.is_set())):
                    self._requeue_deferred(job)
                    requeued = True
                else:
                    self.roles.pop(job.message_id, None)
            if not requeued and self.incoming is not None:
                self.incoming.task_done()

    def run(self):
        threads = []
        while not self.shutdown.is_set():
            try:
                job = self.incoming.get(timeout=0.1)
                self.pending.append(job)
                self._drain_incoming()
            except queue.Empty:
                pass
            cancelled = [job for job in self.pending if getattr(job, "cancelled_before_start", False)]
            for job in cancelled:
                self.pending.remove(job)
                self.roles.pop(job.message_id, None)
                self.incoming.task_done()
            with self.lock:
                self._drain_incoming()
                for index in range(len(self.pending)):
                    if len(self.active) >= self.max_workers:
                        break
                    if self.eligible(index) and self.room(self.pending[index]):
                        job = self.pending.pop(index)
                        self.active[job.message_id] = topic_key(job)
                        if self.keeps(job):
                            self.reserved.add(job.message_id)
                        thread = threading.Thread(target=self.execute, args=(job,), daemon=True)
                        threads = [t for t in threads if t.is_alive()]
                        threads.append(thread)
                        thread.start()
                        break
        for job in self.pending:
            job.cancel_event.set()
        for thread in threads:
            thread.join(timeout=12)
