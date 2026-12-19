"""侧栏偏好 (core/sidebar_store.py, docs/web.md 数据约定 v112): the page changes it by what the owner meant, under the file's
cross-process lock and read again for the write, ``revision`` on by one per write and none for a change that changes
nothing, a sparse hand order merged so two devices' moves both stay, the listeners told once the lock is let go, and the
file in the backup."""
from __future__ import annotations

import json
import threading
import unittest
from unittest import mock

from support.records import state_dir

from covey.core import backup, sidebar_store
from covey.core import state as cstate
from covey.core.locks import holding_shared_file_lock, shared_file_lock

A, B, C, D, E = (f"{letter}{n}" * 8 for n, letter in enumerate("abcde"))


def change(**payload):
    return sidebar_store.parse(payload)


class MergeTest(unittest.TestCase):
    def test_the_keys_named_go_where_the_first_of_them_stood_and_the_rest_keep_their_places(self):
        self.assertEqual(sidebar_store.merge([A, B, C, D], [D, B]), [A, D, B, C])
        self.assertEqual(sidebar_store.merge([A, B, C], [E, B]), [A, E, B, C])
        self.assertEqual(sidebar_store.merge([A, B], [D, C]), [D, C, A, B], "none of them there: at the front")
        self.assertEqual(sidebar_store.merge([], [B, A, B]), [B, A])

    def test_two_devices_each_moving_one_row_keep_both_moves(self):
        start = [A, B, C, D, E]
        one = sidebar_store.merge(start, [B, A])  # The first device drags B above A.
        both = sidebar_store.merge(one, [E, D])  # The second, which saw the old order, drags E above D.
        self.assertEqual(both, [B, A, C, E, D])

    def test_an_order_past_its_most_keeps_its_head_and_says_so(self):
        order = [f"{n:08x}" for n in range(sidebar_store.ORDER_MAX)]
        with self.assertLogs(sidebar_store.logger, "WARNING") as said:
            merged = sidebar_store.merge(order, ["ffffffff0"])
        self.assertEqual(len(merged), sidebar_store.ORDER_MAX)
        self.assertEqual(merged[0], "ffffffff0")
        self.assertIn("dropped", said.output[0])


class ParseTest(unittest.TestCase):
    def test_each_op_takes_its_own_fields(self):
        self.assertEqual(change(op="set_sort", sort="recent"), sidebar_store.Change("set_sort", sort="recent"))
        self.assertEqual(change(op="reorder_pins", keys=[A, B, A]).keys, (A, B))
        self.assertEqual(change(op="reorder_bucket", bucket=C, keys=[A]).bucket, C)
        self.assertEqual(change(op="clear_order", scope="bucket", bucket=C), sidebar_store.Change("clear_order", bucket=C, scope="bucket"))
        self.assertEqual(change(op="clear_order", scope="all", bucket=C).bucket, "", "a bucket is only read for one bucket")

    def test_a_wrong_one_is_refused_in_words(self):
        for payload in ({}, {"op": "rename"}, {"op": "set_sort", "sort": "alpha"}, {"op": "reorder_groups", "keys": []},
                        {"op": "reorder_groups", "keys": ["Not A Key"]}, {"op": "reorder_pins", "keys": [A] * (sidebar_store.KEYS_MAX + 1)},
                        {"op": "reorder_bucket", "keys": [A]}, {"op": "clear_order", "scope": "some"},
                        {"op": "clear_order", "scope": "bucket"}, "set_sort"):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                sidebar_store.parse(payload)


class ApplyTest(unittest.TestCase):
    def setUp(self):
        self.state = state_dir(self)
        self.told = []
        sidebar_store.add_listener(self.told.append)
        self.addCleanup(sidebar_store._listeners.remove, self.told.append)

    def test_without_a_file_it_is_the_default_and_revision_0(self):
        self.assertEqual(sidebar_store.read(self.state), sidebar_store.empty())

    def test_each_change_moves_revision_on_by_one_and_one_that_changes_nothing_writes_nothing(self):
        first, wrote = sidebar_store.apply(self.state, change(op="set_sort", sort="number_desc"))
        self.assertEqual((first["topic_sort"], first["revision"], wrote), ("number_desc", 1, True))
        second, wrote = sidebar_store.apply(self.state, change(op="reorder_groups", keys=[B, A]))
        self.assertEqual((second["group_order"], second["revision"], wrote), ([B, A], 2, True))
        stamp = sidebar_store.path(self.state).stat().st_mtime_ns
        same, wrote = sidebar_store.apply(self.state, change(op="reorder_groups", keys=[B, A]))
        self.assertEqual((same["revision"], wrote), (2, False))
        self.assertEqual(sidebar_store.path(self.state).stat().st_mtime_ns, stamp)
        self.assertEqual([told["revision"] for told in self.told], [1, 2])
        self.assertEqual(sidebar_store.read(self.state), second)

    def test_clear_takes_away_the_hand_orders_it_names_and_keeps_the_sort(self):
        for payload in ({"op": "set_sort", "sort": "recent"}, {"op": "reorder_groups", "keys": [A, B]},
                        {"op": "reorder_pins", "keys": [C]}, {"op": "reorder_bucket", "bucket": A, "keys": [D, E]},
                        {"op": "reorder_bucket", "bucket": B, "keys": [E]}):
            sidebar_store.apply(self.state, change(**payload))
        one, _ = sidebar_store.apply(self.state, change(op="clear_order", scope="bucket", bucket=A))
        self.assertEqual(one["bucket_orders"], {B: [E]})
        groups, _ = sidebar_store.apply(self.state, change(op="clear_order", scope="groups"))
        self.assertEqual((groups["group_order"], groups["pin_order"]), ([], [C]))
        every, _ = sidebar_store.apply(self.state, change(op="clear_order", scope="all"))
        self.assertEqual((every["pin_order"], every["bucket_orders"], every["topic_sort"]), ([], {}, "recent"))

    def test_a_file_that_cannot_be_read_now_is_never_written_over(self):
        sidebar_store.apply(self.state, change(op="reorder_pins", keys=[A]))
        with mock.patch.object(cstate, "read_for_write", side_effect=cstate.Unreadable("busy")):
            with self.assertRaisesRegex(ValueError, "读不出来"):
                sidebar_store.apply(self.state, change(op="reorder_pins", keys=[B]))
        self.assertEqual(json.loads(sidebar_store.path(self.state).read_text())["pin_order"], [A])

    def test_a_hand_edited_file_is_read_as_far_as_it_makes_sense(self):
        sidebar_store.path(self.state).write_text(json.dumps({"topic_sort": "alpha", "group_order": [A, "No!", A, 3],
                                                              "bucket_orders": {B: [C], "No!": [C], D: "x"}, "revision": True}))
        self.assertEqual(sidebar_store.read(self.state), {**sidebar_store.empty(), "group_order": [A], "bucket_orders": {B: [C]}})
        after, _ = sidebar_store.apply(self.state, change(op="reorder_pins", keys=[E]))
        self.assertEqual((after["revision"], after["group_order"]), (1, [A]))

    def test_the_listeners_hear_once_the_lock_is_let_go_and_one_that_fails_stops_no_other(self):
        held = []

        def fail(data):
            raise RuntimeError("down")

        sidebar_store.add_listener(fail)
        sidebar_store.add_listener(lambda data: held.append(holding_shared_file_lock()))
        self.addCleanup(sidebar_store._listeners.remove, fail)
        self.addCleanup(lambda: sidebar_store._listeners.pop())
        with self.assertLogs(sidebar_store.logger, "WARNING") as said:
            with shared_file_lock(self.state / "outer.json"):  # One the caller holds: the listeners wait for it too.
                sidebar_store.apply(self.state, change(op="set_sort", sort="recent"))
                self.assertEqual((held, self.told), ([], []))
        self.assertEqual(held, [False])
        self.assertEqual(len(self.told), 1)
        self.assertIn("RuntimeError", said.output[0])

    def test_writers_in_parallel_lose_no_change(self):
        keys = [f"{n:02d}" * 4 for n in range(12)]
        threads = [threading.Thread(target=sidebar_store.apply, args=(self.state, change(op="reorder_bucket", bucket=key, keys=[A])))
                   for key in keys]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        data = sidebar_store.read(self.state)
        self.assertEqual((sorted(data["bucket_orders"]), data["revision"]), (sorted(keys), len(keys)))

    def test_it_goes_into_the_backup(self):
        self.assertIn(sidebar_store.FILE, backup.BACKUP_FILES)


if __name__ == "__main__":
    unittest.main()
