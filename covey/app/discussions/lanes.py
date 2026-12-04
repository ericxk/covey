"""The 讨论组's lanes: a call of the 认领路由 takes seconds (a process of the 辅助模型 starts each time), so it never runs on
the thread that takes Feishu's messages in. Each discussion has a lane: its messages are judged one after another, in
the order they came; other discussions' run beside it on the WORKERS threads. The threads start with the first piece of
work (none while 讨论组 is off) and end with the Bridge's shutdown; work left in a lane then is dropped with a log line,
and a restart's replay of the message asks again (core/discussion_claim.py keeps the first decision)."""
from __future__ import annotations

import threading
from collections import deque

from covey.core.text import cut

WORKERS = 2
LIMIT = 64  # Messages waiting in one lane at most; beyond it the newest is dropped with a log line.


class Lanes:
    def __init__(self, log, shutdown, workers=WORKERS) -> None:
        self.log, self.shutdown, self.workers = log, shutdown, workers
        self.lock = threading.Condition()
        self.waiting: dict = {}  # key -> deque of work
        self.ready: deque = deque()  # keys with work and no thread on them
        self.busy: set = set()
        self.threads: list = []

    def submit(self, key, work) -> bool:
        """``work()`` queued in lane ``key``; False when the lane is full (the work is not run)."""
        with self.lock:
            lane = self.waiting.setdefault(key, deque())
            if len(lane) >= LIMIT:
                self.log(f"discussion lane full key={str(key)[:8]}: a message is not judged")
                return False
            lane.append(work)
            if key not in self.busy and key not in self.ready:
                self.ready.append(key)
            self._spawn()
            self.lock.notify()
        return True

    def _spawn(self) -> None:
        self.threads = [thread for thread in self.threads if thread.is_alive()]
        while len(self.threads) < self.workers:
            thread = threading.Thread(target=self._work, name=f"discussion-lane-{len(self.threads)}", daemon=True)
            self.threads.append(thread)
            thread.start()

    def _take(self):
        with self.lock:
            while not self.ready:
                if self.shutdown.is_set():
                    return None, None
                self.lock.wait(1.0)
            key = self.ready.popleft()
            self.busy.add(key)
            return key, self.waiting[key].popleft()

    def _done(self, key) -> None:
        with self.lock:
            self.busy.discard(key)
            if self.waiting.get(key):
                self.ready.append(key)
            else:
                self.waiting.pop(key, None)
            self.lock.notify_all()  # A worker for the lane's next piece, and ``idle``.

    def _work(self) -> None:
        while not self.shutdown.is_set():
            key, work = self._take()
            if key is None:
                return
            try:
                work()
            except Exception as exc:  # noqa: BLE001 - one message's failure never holds its lane
                self.log(f"discussion lane work failed key={str(key)[:8]}: {type(exc).__name__}: {cut(str(exc), 160)}")
            finally:
                self._done(key)

    def idle(self, timeout=5.0) -> bool:
        """Whether every lane emptied within ``timeout`` seconds (tests, a clean stop)."""
        with self.lock:
            return self.lock.wait_for(lambda: not self.ready and not self.busy, timeout)
