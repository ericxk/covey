"""网页写操作的回执与同步不等无关的事 (2026-12-01 T1083, app/web_sync.py): what an operation changed rides on its ack when the page
writes it there (K5), each operation pushes before its ack only what the page reads with its done, a post holds the reads of its own
topics and no other thread's posting, the touch builds only the topics the page acted on, and the quick look reads a project or a
live turn's trace again only when its file changed."""
from __future__ import annotations

import threading
import time
from unittest import mock

from covey.app import web_collect as app_collect
from covey.app import web_sync as app_web
from covey.app.web_collect import Collector, Shared
from covey.app.web_push_client import WebError
from covey.core import projects, web_sync
from covey.core.state import write_json

from test_web_sync import CHAT, OTHER, T0, TOPIC, WebCase


class ContractTest(WebCase):
    def test_skip_names_the_lowest_seqs_and_nothing_else(self):
        self.assertEqual(web_sync.skip_param([]), "")
        self.assertEqual(web_sync.skip_param([3, 1, 2, 2, True, -1, "4"]), "&skip=1,2,3")
        many = web_sync.skip_param(range(1, 200))
        self.assertEqual(len(many.split("=")[1].split(",")), web_sync.SKIP_MOST)

    def test_an_ack_carries_ten_items_and_256_kib_at_most(self):
        small = [web_sync.item("settings", str(n), {"a": n}) for n in range(10)]
        self.assertTrue(web_sync.ack_fits(small))
        self.assertFalse(web_sync.ack_fits(small + small[:1]))
        self.assertFalse(web_sync.ack_fits([web_sync.item("settings", "x", {"a": "y" * (300 * 1024)})]))
        self.assertTrue(web_sync.ack_took({"ok": True, "updated": 1, "items_upserted": 0}))
        self.assertFalse(web_sync.ack_took({"ok": True, "updated": 1}))  # An older page.
        self.assertFalse(web_sync.ack_knows({"ok": True, "updated": 1}))
        self.assertFalse(web_sync.ack_took({"items_upserted": True}))
        failed = {"ok": True, "updated": 1, "items_error": "items 最多 10 条"}  # It knows them, wrote none: the ack itself is kept.
        self.assertEqual((web_sync.ack_took(failed), web_sync.ack_knows(failed)), (False, True))


class AckItemsTest(WebCase):
    """K5: 看过 on a topic whose result was not seen: the topic item the page has, unseen no more, goes with the ack."""

    def seen(self, seq):
        self.web.op("seen", seq, f"op-s{seq}", TOPIC)
        self.assertEqual(self.sync.inbox_once(), 1)
        self.assertEqual(self.web.acks[-1]["state"], "done")

    def unseen_again(self):
        """The page has the topic as a result not seen (its item kept as posted), whatever the board says now."""
        kept = self.sync.topic_items[TOPIC]
        made = web_sync.item("topic", TOPIC, {**kept["data"], "unseen": True, "tone": "result"})
        self.sync.topic_items[TOPIC] = made
        self.sync.sent[("topic", TOPIC)] = made["rev"]

    def test_a_page_that_writes_what_an_ack_carries_gets_it_there_alone_once_known(self):
        self.topic(lines=())
        self.sync.push_once(T0)
        self.assertTrue(self.web.items("topic")[-1]["data"]["unseen"])
        self.web.writes_acks = True
        before = len(self.web.upserts)
        self.seen(1)  # Not known yet: the item goes by /sync/upsert as before, a copy on the ack, whose answer says the page wrote it.
        direct = [each for batch in self.web.upserts[before:] if not batch.get("ack") for each in batch["items"]]
        self.assertEqual([(each["key"], each["data"]["unseen"], each["data"]["tone"]) for each in direct], [(TOPIC, False, "done")])
        self.assertEqual([each["key"] for each in self.web.ack_items[-1]], [TOPIC])
        self.assertIs(self.sync.ack_items, True)
        self.unseen_again()
        before = len(self.web.upserts)
        self.seen(2)
        direct = [batch for batch in self.web.upserts[before:] if not batch.get("ack")]
        self.assertEqual(direct, [])  # On the ack alone.
        carried, = self.web.ack_items[-1]
        self.assertEqual((carried["key"], carried["data"]["unseen"]), (TOPIC, False))
        self.assertTrue(any(line.startswith("web op seen seq=2 ") and line.endswith("items=1") for line in self.logs))
        self.assertEqual(self.sync.sent[("topic", TOPIC)], carried["rev"])
        self.assertEqual(self.sync.posting, {})  # Nothing left held.

    def test_an_older_page_gets_them_by_upsert_and_is_asked_again_only_later(self):
        self.topic(lines=())
        self.sync.push_once(T0)
        self.seen(1)
        self.assertIs(self.sync.ack_items, False)
        self.assertTrue(self.web.items("topic")[-1]["data"]["unseen"] is False)
        self.unseen_again()
        self.seen(2)
        self.assertEqual(len(self.web.ack_items), 1)  # Not asked again before ACK_PROBE_SECONDS.
        self.assertFalse(self.web.items("topic")[-1]["data"]["unseen"])

    def test_items_an_ack_did_not_get_there_with_go_up_after_it(self):
        self.topic(lines=())
        self.sync.push_once(T0)
        self.sync.ack_items = True
        real = self.sync.client.request

        def request(method, path, body=None):
            if path.startswith("/sync/ack") and body.get("items"):
                raise WebError("http 502", 502)
            return real(method, path, body)
        with mock.patch.object(self.sync.client, "request", side_effect=request):
            self.web.op("seen", 1, "op-s1", TOPIC)
            self.sync.inbox_once()
        self.assertFalse(self.web.items("topic")[-1]["data"]["unseen"])  # Posted on its own once the ack failed.
        self.assertTrue(any("ack failed" in line for line in self.logs))

    def test_a_page_that_could_not_write_them_gets_them_by_upsert_after_the_ack(self):
        self.topic(lines=())
        self.sync.push_once(T0)
        self.sync.ack_items = True
        real = self.sync.client.request

        def request(method, path, body=None):
            answer = real(method, path, body)
            return {**answer, "items_error": "写条目出错"} if path.startswith("/sync/ack") else answer
        with mock.patch.object(self.sync.client, "request", side_effect=request):
            self.web.op("seen", 1, "op-s1", TOPIC)
            self.sync.inbox_once()
        self.assertFalse(self.web.items("topic")[-1]["data"]["unseen"])  # Posted on its own after the ack.
        self.assertIs(self.sync.ack_items, True)  # It knows them: the next ones ride on the ack again.
        self.assertTrue(any("ack items not written" in line for line in self.logs))

    def test_the_inbox_says_once_whether_the_page_skips(self):
        release = threading.Event()
        self.web.waited, self.web.skips = True, True
        self.web.op("say", 1, "op-k1", TOPIC, text="a")
        with mock.patch.object(app_web, "OP_WAIT", 0), mock.patch.object(self.sync.ops, "run",
                                                                          side_effect=lambda row: release.wait(5) and ("done", "ok")):
            self.sync.inbox_once()
            self.sync.inbox_once()
            self.sync.inbox_once()
            release.set()
        self.assertEqual([line for line in self.logs if line.startswith("web sync inbox:")],
                         ["web sync inbox: the page skips what is still being done"])

    def test_one_that_never_got_there_is_the_pages_no_more(self):
        each = web_sync.item("settings", web_sync.TIDY_KEY, {"a": 1})
        self.sync.sent[("settings", web_sync.TIDY_KEY)] = each["rev"]
        self.sync.tidy_stamps = ("x",)
        self.sync.unbundle([each])
        self.assertNotIn(("settings", web_sync.TIDY_KEY), self.sync.sent)
        self.assertIsNone(self.sync.tidy_stamps)
        self.assertTrue(self.sync.settings_due)

    def test_a_settings_item_on_an_ack_holds_a_newer_build_back_until_the_ack_went(self):
        self.sync.ack_items = True
        bundle = app_web.AckBundle("ack")
        self.sync.bundle_local.bundle = bundle
        try:
            older = web_sync.item("settings", web_sync.TIDY_KEY, {"a": 1})
            self.assertTrue(self.sync.upsert({"items": [older], "deleted": []}).get("bundled"))
        finally:
            self.sync.bundle_local.bundle = None
        newer = web_sync.item("settings", web_sync.TIDY_KEY, {"a": 2})
        done = threading.Event()
        threading.Thread(target=lambda: (self.sync.upsert({"items": [newer], "deleted": []}), done.set()), daemon=True).start()
        self.assertFalse(done.wait(0.3))  # Held while the ack that carries the older one has not gone.
        self.sync.release(bundle.whoses)
        self.assertTrue(done.wait(3))
        self.assertEqual(self.web.items("settings")[-1]["data"], {"a": 2})


class BeforeAckTest(WebCase):
    """Each operation pushes before its ack what the page reads with its done, and nothing else (T1083: a setting pushed the
    settings, the tidy list and the memory one after the other, 3.5-6.6 s at p90)."""

    def pushes(self, kind, row=None):
        names = ("push_settings", "push_tidy", "push_memory", "push_memory_center", "push_home_files", "push_upgrade",
                 "push_quota", "push_schedules")
        mocks = {name: mock.patch.object(self.sync, name, return_value=0) for name in names}
        started = {name: patch.start() for name, patch in mocks.items()}
        try:
            self.sync.before_ack(kind, row)
        finally:
            for patch in mocks.values():
                patch.stop()
        return sorted(name for name, made in started.items() if made.called)

    def test_each_kind_pushes_its_own(self):
        self.assertEqual(self.pushes("settings", {"payload": {"what": "proxy"}}), ["push_settings"])
        self.assertEqual(self.pushes("settings", {"payload": {"what": "home_file_save"}}), ["push_home_files", "push_settings"])
        self.assertEqual(self.pushes("tidy_decide"), ["push_tidy"])
        self.assertEqual(self.pushes("memory_edit"), ["push_memory_center"])
        self.assertEqual(self.pushes("launch"), [])
        self.assertEqual(self.pushes("upgrade"), ["push_upgrade"])
        self.assertEqual(self.pushes("quota_refresh"), ["push_quota"])
        self.assertEqual(self.pushes("schedule_save"), ["push_schedules"])

    def test_what_is_left_to_the_pass_is_due_there(self):
        self.sync.settings_due, self.sync.tidy_stamps, self.sync.memory_stamps = False, ("t",), ("m",)
        self.pushes("launch")
        self.assertTrue(self.sync.settings_due)  # What the next launch preselects.
        self.pushes("memory_edit")
        self.assertIsNone(self.sync.memory_stamps)  # The 记忆 tab of v37, the pass's next step.
        self.sync.tidy_stamps, self.sync.memory_stamps = ("t",), ("m",)
        self.pushes("settings", {"payload": {"what": "proxy"}})
        self.assertEqual((self.sync.tidy_stamps, self.sync.memory_stamps), (("t",), ("m",)))
        self.pushes("settings", {"payload": {"what": "row"}})  # A row of 配置 may move them: the pass looks again.
        self.assertEqual((self.sync.tidy_stamps, self.sync.memory_stamps), (None, None))


class ClaimTest(WebCase):
    """A post holds the reads of its own topics (WebSync.claim), not every other thread's posting (the old post_lock)."""

    def row(self, topic, seq, body="x"):
        return (web_sync.item("topic", topic, {"title": body}), topic, seq)

    def test_another_topics_batch_going_up_holds_nothing_up(self):
        self.sync.posting[OTHER] = 1
        try:
            with self.sync.backlog_lock:
                rows = self.sync.fresh_rows([(TOPIC, 5, [self.row(TOPIC, 5)[0]])])
            self.assertEqual(self.sync.post_rows(rows, timeout=0.5), 1)
        finally:
            self.sync.release({OTHER})
        self.assertEqual(self.web.items("topic")[-1]["key"], TOPIC)

    def test_a_read_of_the_same_topic_waits_and_an_older_one_is_left_out(self):
        self.sync.posting[TOPIC] = 1
        with self.sync.backlog_lock:
            old = self.sync.fresh_rows([(TOPIC, 5, [self.row(TOPIC, 5, "old")[0]])])
            self.sync.fresh[TOPIC] = 6  # A newer read was chosen meanwhile by another thread.
        self.assertEqual(self.sync.post_rows(old, timeout=0.1), 0)  # It waited for the one going up, then gave up.
        self.sync.release({TOPIC})
        self.assertEqual(self.sync.post_rows(old, timeout=0.5), 0)  # Free now, and older than the newest chosen: left out.
        self.assertEqual(self.web.items("topic"), [])
        self.assertEqual(self.sync.posting, {})

    def test_a_batch_goes_without_a_topic_held_too_long_and_that_one_is_built_again(self):
        self.sync.posting[TOPIC] = 1
        try:
            with self.sync.backlog_lock:
                rows = self.sync.fresh_rows([(TOPIC, 5, [self.row(TOPIC, 5)[0]]), (OTHER, 5, [self.row(OTHER, 5)[0]])])
            self.assertEqual(self.sync.post_rows(rows, timeout=0.1), 1)
        finally:
            self.sync.release({TOPIC})
        self.assertEqual([each["key"] for each in self.web.items("topic")], [OTHER])
        self.assertIn(TOPIC, self.sync.collector.dirty)  # The next quick look builds it.

    def test_the_touch_goes_up_beside_a_quick_looks_long_batch(self):
        self.topic()
        self.sync.load_sent()
        gate, real = threading.Event(), self.sync.client.request

        def slow(method, path, body=None):
            if path.startswith("/sync/upsert") and any(each["key"] == "slow-batch" for each in body.get("items") or ()):
                gate.wait(5)
            return real(method, path, body)
        batch = [(web_sync.item("topic", "slow-batch", {"title": "x"}), OTHER, 1)]
        with mock.patch.object(self.sync.client, "request", side_effect=slow):
            worker = threading.Thread(target=self.sync.post_rows, args=(batch,), daemon=True)
            worker.start()
            time.sleep(0.1)
            self.sync.touch_soon([TOPIC])
            began = time.monotonic()
            self.assertGreater(self.sync.touch_once(T0 + 1), 0)
            self.assertLess(time.monotonic() - began, 3)  # Not behind the other topic's batch.
            gate.set()
            worker.join(5)


class TouchTest(WebCase):
    def test_the_touch_logs_from_the_operation_done_to_its_topic_on_the_page(self):
        self.topic()
        self.sync.load_sent()
        self.web.op("seen", 1, "op-t1", TOPIC)
        self.sync.inbox_once()
        self.sync.touch_once(T0 + 2)
        line = next(line for line in self.logs if line.startswith("web op seen seq=1 touch="))
        self.assertTrue(line.endswith("ms"))
        self.assertEqual(self.sync.touch_marks, {})

    def test_a_touch_takes_the_projects_the_quick_look_just_read(self):
        self.topic()
        self.sync.push_once(T0)
        reads = []
        real = Shared.project_records

        def counted(shared, state, chat=None):
            reads.append(chat)
            return real(shared, state, chat)
        with mock.patch.object(Shared, "project_records", counted):
            self.sync.touch_soon([TOPIC])
            self.sync.touch_once(T0 + 1)
            self.assertEqual(reads, [])  # The quick look's, a moment old.
            with self.sync.shared.lock:
                self.sync.shared.generation += 1  # An operation on a project since.
            self.sync.touch_soon([TOPIC])
            self.sync.touch_once(T0 + 2)
            self.assertEqual(reads, [CHAT])
            with mock.patch.object(app_collect, "TOUCH_REUSE_SECONDS", -1):  # Too old.
                self.sync.touch_soon([TOPIC])
                self.sync.touch_once(T0 + 3)
            self.assertEqual(reads, [CHAT, CHAT])

    def test_an_operation_on_a_project_has_the_touch_read_them_again(self):
        self.sync.ledger = web_sync.Ledger(self.state)
        with mock.patch.object(self.sync.ops, "run", return_value=("done", "ok")):
            self.sync.do_op({"op_id": "op-p1", "seq": 1, "kind": "project_stop", "project_key": "p" * 12}, time.time())
            self.assertEqual(self.sync.shared.generation, 1)
            self.sync.do_op({"op_id": "op-p2", "seq": 2, "kind": "seen", "topic_key": TOPIC}, time.time())
        self.assertEqual(self.sync.shared.generation, 1)  # 看过 changes no project.


class ReadCacheTest(WebCase):
    def test_a_project_is_read_again_only_when_its_file_changed(self):
        pid = "a1b2c3d4e5f6"
        path = projects.folder(self.state) / f"{pid}.json"
        write_json(path, {"id": pid, "chat_id": CHAT, "title": "一", "created_at": 1})
        shared = Shared()
        with mock.patch.object(app_collect, "read_object", wraps=app_collect.read_object) as read:
            self.assertEqual([r["title"] for r in shared.project_records(self.state, CHAT)], ["一"])
            self.assertEqual([r["title"] for r in shared.project_records(self.state, CHAT)], ["一"])
            self.assertEqual(read.call_count, 1)
            write_json(path, {"id": pid, "chat_id": CHAT, "title": "二", "created_at": 1})
            self.assertEqual([r["title"] for r in shared.project_records(self.state, CHAT)], ["二"])
            self.assertEqual(read.call_count, 2)
            with mock.patch.object(app_collect, "PROJECTS_SECONDS", -1):  # Every record read again at least this often.
                shared.project_records(self.state, CHAT)
            self.assertEqual(read.call_count, 3)
        self.assertEqual(shared.project_records(self.state, "oc_other"), [])
        with mock.patch.object(app_collect, "read_object", return_value={}) as broken:  # Read as nothing a moment: read again.
            write_json(path, {"id": pid, "chat_id": CHAT, "title": "三", "created_at": 1})
            self.assertEqual(shared.project_records(self.state, CHAT), [])
        self.assertEqual([r["title"] for r in shared.project_records(self.state, CHAT)], ["三"])
        self.assertEqual(broken.call_count, 1)
        self.assertEqual([r["id"] for r in shared.project_records(self.state)], [pid])

    def test_a_live_turns_trace_is_read_again_only_when_it_moved(self):
        from covey.core.trace_store import trace_path
        job = {"key": "k-live", "job_id": 3, "status": "running", "topic_id": TOPIC, "chat_id": CHAT}
        path = trace_path(self.state, "k-live")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}\n")
        collector = Collector(self.env, None, self.logs.append)
        with mock.patch.object(app_collect, "load_trace", return_value={"steps": {}}) as load:
            collector.trace_of(self.state, job)
            collector.trace_of(self.state, job)
            self.assertEqual(load.call_count, 1)
            with path.open("a") as handle:
                handle.write("{}\n")  # A step appended.
            collector.trace_of(self.state, job)
            self.assertEqual(load.call_count, 2)
            collector.trace_of(self.state, {**job, "key": "k-none"})  # No file: read as before.
            self.assertEqual(load.call_count, 3)
            load.return_value = None  # A read that came back with nothing (the network disk a moment): not kept.
            with path.open("a") as handle:
                handle.write("{}\n")
            collector.trace_of(self.state, job)
            collector.trace_of(self.state, job)
            self.assertEqual(load.call_count, 5)
