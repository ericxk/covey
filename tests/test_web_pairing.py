"""排队消息在对话里的位置 (app/web/web_pairing.py order_queued_users): a user row queued behind an earlier task goes right after that
task's reply, past the supplements, as the step-by-step version did, row for row; and 500 turns with 10 queued ones take well under
50 ms (the step-by-step version took 2.9 s, scanning from the top again after each row it moved)."""
from __future__ import annotations

import random
import time
import unittest

from covey.app.web import web_pairing
from covey.app.web.web_pairing import _job_id_of, _ran_before, order_queued_users


def step_by_step(paired) -> list:
    """The version before: move the first user row that has an earlier reply after it, then scan from the top again."""
    out = list(paired)
    moved = True
    while moved:
        moved = False
        for idx, entry in enumerate(out):
            row, own, _ = entry
            if row.get("role") != "user" or _job_id_of(own) <= 0:
                continue
            last_earlier = -1
            for pos in range(idx + 1, len(out)):
                other_row, other_job, _ = out[pos]
                if other_row.get("role") != "user" and _ran_before(other_job, own):
                    last_earlier = pos
            if last_earlier < 0:
                continue
            target = last_earlier + 1
            while target < len(out) and out[target][0].get("role") == "user" and _ran_before(out[target][1], own):
                target += 1
            out.pop(idx)
            out.insert(target - 1, entry)
            moved = True
            break
    return out


T0 = 1_700_000_000


def record(job_id, start=None, status="done"):
    return {"job_id": job_id, "message_id": f"m{job_id}", "status": status,
            "timings": {} if start is None else {"dispatched": start}}


def history(turns, queued):
    """``turns`` turns one after the other, then ``queued`` groups of two: the second message came while the first ran, so its
    line is before the first one's reply and it started after."""
    paired = []
    for n in range(1, turns + 1):
        job = record(n, T0 + n * 10)
        paired += [({"role": "user", "message_id": f"m{n}"}, job, None), ({"role": "assistant", "job_id": n}, job, None)]
    for k in range(queued):
        a, b = turns + 2 * k + 1, turns + 2 * k + 2
        first, second = record(a, T0 + a * 10), record(b, T0 + a * 10 + 5)
        paired += [({"role": "user", "message_id": f"m{a}"}, first, None), ({"role": "user", "message_id": f"m{b}"}, second, None),
                   ({"role": "assistant", "job_id": a}, first, None), ({"role": "assistant", "job_id": b}, second, None)]
    return paired


def shuffled(rng, size):
    """A history of ``size`` rows of every kind order_queued_users meets: tasks with and without a start, queued and running ones,
    the same start twice, a job id written as a string, two records of one job id, rows with no task."""
    jobs = []
    for n in range(1, rng.randint(2, 8) + 1):
        start = rng.choice([None, T0 + rng.randint(0, 6)])
        status = rng.choice(["done", "done", "queued", "running", "failed"])
        jid = str(n) if rng.random() < 0.1 else n
        jobs.append({"job_id": jid, "status": status, "timings": {} if start is None else {"dispatched": start}})
        if rng.random() < 0.15:  # Another record of the same job id.
            jobs.append({"job_id": jid, "status": status, "timings": {"backend_started": T0 + rng.randint(0, 6)}})
    rows = []
    for n in range(size):
        role = rng.choice(["user", "user", "assistant", "assistant", "event"])
        job = rng.choice(jobs + [None, {"job_id": 0}])
        rows.append(({"role": role, "n": n}, job, None))
    return rows


class OrderQueuedUsersTest(unittest.TestCase):
    def test_the_queued_message_goes_after_the_reply_it_waited_for(self):
        paired = history(1, 1)
        got = [row.get("message_id") or f"a{row['job_id']}" for row, _, _ in order_queued_users(paired)]
        self.assertEqual(got, ["m1", "a1", "m2", "a2", "m3", "a3"])

    def test_a_supplement_after_the_reply_stays_after_the_moved_row(self):
        first, second = record(1, T0), record(2, T0 + 5)
        paired = [({"role": "user", "message_id": "m1"}, first, None), ({"role": "user", "message_id": "m2"}, second, None),
                  ({"role": "assistant", "job_id": 1}, first, None), ({"role": "user", "message_id": "m3"}, None, None),
                  ({"role": "assistant", "job_id": 2}, second, None)]
        got = [row.get("message_id") or f"a{row['job_id']}" for row, _, _ in order_queued_users(paired)]
        self.assertEqual(got, ["m1", "a1", "m2", "m3", "a2"])

    def test_same_order_as_moving_one_row_at_a_time(self):
        rng = random.Random(20261205)
        for case in range(3000):
            paired = shuffled(rng, rng.randint(0, 24))
            want = [id(entry) for entry in step_by_step(paired)]
            got = [id(entry) for entry in order_queued_users(paired)]
            self.assertEqual(got, want, f"case {case}")

    def test_same_order_on_the_long_histories(self):
        for turns, queued in ((0, 3), (40, 0), (40, 10), (120, 30)):
            paired = history(turns, queued)
            self.assertEqual([id(e) for e in order_queued_users(paired)], [id(e) for e in step_by_step(paired)], (turns, queued))

    def test_500_turns_with_10_queued_take_well_under_50_ms(self):
        paired = history(500, 10)
        order_queued_users(paired)
        took = min(self._took(paired) for _ in range(3))
        self.assertLess(took, 0.05, f"{took * 1000:.1f} ms")

    @staticmethod
    def _took(paired) -> float:
        began = time.perf_counter()
        web_pairing.order_queued_users(paired)
        return time.perf_counter() - began


if __name__ == "__main__":
    unittest.main()
