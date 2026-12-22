"""网页发来的附件：几张小截图一起取、取到一张存一张、有一片取不到其余不再取（app/web/web_files.py fetch）；取附件的几秒里目标那一轮结束了，
用户的话照“上一轮已结束”另开一轮，不并进别的轮（app/web/web_ops.py say）；取的线程一多，同步客户端的配置读取互不踩（web_push_client.py
Client.settings）。"""

from __future__ import annotations

import base64
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support.records import write_topic
from test_project_lead import CHAT, LEAD, PID
from test_web_queue_send import QueueOpsCase, make_live_job
from test_web_sync import T0, TOPIC, Ctx

from covey.app.steer.steering import SteerUncertain
from covey.app.web import web_files, web_push_client
from covey.core import project_library, projects, web_sync
from covey.core.deliveries import delivery_path
from covey.core.state import read_object, write_json


class Page:
    """The page's uploads, and what is asked of them at once. ``part(id, n)`` runs before each part's answer."""

    def __init__(self, **files):
        self.files, self.asked, self.lock = files, [], threading.Lock()  # {name: [part bytes]}
        self.now = self.most = 0
        self.part = lambda name, n: None

    def listed(self):
        return [{"id": name, "name": name + ".bin", "mime": "application/octet-stream", "size": sum(map(len, parts))}
                for name, parts in self.files.items()]

    def request(self, method, path):
        query = dict(each.split("=", 1) for each in path.split("?", 1)[1].split("&"))
        parts = self.files[query["id"]]
        if not path.startswith("/sync/upload/part"):
            return {"name": query["id"] + ".bin", "mime": "application/octet-stream", "size": sum(map(len, parts)), "parts": len(parts),
                    "done": True}
        n = int(query["n"])
        with self.lock:
            self.asked.append((query["id"], n))
            self.now += 1
            self.most = max(self.most, self.now)
        try:
            self.part(query["id"], n)
            return {"n": n, "data": base64.b64encode(parts[n]).decode()}
        finally:
            with self.lock:
                self.now -= 1


class FetchTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.media = Path(tmp.name) / "incoming_media"

    def saved(self):
        return sorted(path.name for path in self.media.iterdir()) if self.media.is_dir() else []

    def test_small_pictures_come_side_by_side_and_stay_in_order(self):
        """手机上一次发几张截图，每张只有一片：旧写法一张取完才取下一张。"""
        page = Page(**{f"p{n}": [bytes([n]) * 40] for n in range(6)})
        together = threading.Barrier(web_files.FETCH_WORKERS, timeout=10)
        page.part = lambda name, n: together.wait()  # Passes only when three are asked for at once.
        found = web_files.fetch(page.request, self.media, page.listed())
        self.assertEqual([Path(each.path).read_bytes()[0] for each in found], [0, 1, 2, 3, 4, 5])
        self.assertEqual(page.most, web_files.FETCH_WORKERS)  # Never more: the page's gateway counts requests a second.

    def test_the_parts_of_one_file_are_put_together_in_order_however_they_come(self):
        page = Page(big=[bytes([n]) * 10 for n in range(7)])
        page.part = lambda name, n: time.sleep(0.03 if n % 3 == 0 else 0)
        found, = web_files.fetch(page.request, self.media, page.listed())
        self.assertEqual(Path(found.path).read_bytes(), b"".join(bytes([n]) * 10 for n in range(7)))

    def test_a_first_part_that_cannot_be_had_drops_the_rest(self):
        """第一片就 404（过期了）：还没开始取的片全部作罢，不把一个已经失败的附件取完，也不留下半截文件。"""
        page = Page(big=[b"x" * 10] * 40, small=[b"y" * 10])

        def gone(name, n):
            if (name, n) == ("big", 0):
                raise web_push_client.WebError("HTTP 404", status=404)
            time.sleep(0.05)
        page.part = gone
        with self.assertRaisesRegex(ValueError, "附件 big.bin 取不到：已过期或没传完"):
            web_files.fetch(page.request, self.media, page.listed())
        self.assertLessEqual(len(page.asked), 2 * web_files.FETCH_WORKERS)
        asked = len(page.asked)
        time.sleep(0.2)
        self.assertEqual((len(page.asked), self.saved()), (asked, []))  # Nothing still runs behind the refusal.

    def test_a_file_is_saved_as_its_last_part_comes(self):
        """取完一个就存盘、放掉内存，不等同一批里别的文件。"""
        page = Page(first=[b"a" * 10] * 2, second=[b"b" * 10] * 2)
        seen = []

        def look(name, n):
            if (name, n) == ("second", 1):
                deadline = time.monotonic() + 10
                while not self.saved() and time.monotonic() < deadline:
                    time.sleep(0.01)
                seen.append(len(self.saved()))
        page.part = look
        self.assertEqual(len(web_files.fetch(page.request, self.media, page.listed())), 2)
        self.assertEqual(seen, [1])

    def test_large_files_are_not_held_in_memory_together(self):
        page = Page(one=[b"a" * 30] * 2, two=[b"b" * 30] * 2, three=[b"c" * 10])
        saved = {}
        page.part = lambda name, n: saved.setdefault(name, len(self.saved()))
        web_files.fetch(page.request, self.media, page.listed(), max_bytes=80)
        self.assertEqual((saved["one"], saved["two"]), (0, 1))  # 60 + 60 > 80: the second begins once the first is on the disk.
        self.assertEqual(len(self.saved()), 3)

    def test_a_failure_removes_what_it_saved_and_leaves_what_was_there(self):
        page = Page(here=[b"a" * 10], new=[b"b" * 10], bad=[b"c" * 10])
        web_files.fetch(page.request, self.media, page.listed()[:1])
        before = self.saved()

        def slow_bad(name, n):
            if name == "bad":
                deadline = time.monotonic() + 5
                while len(self.saved()) < 2 and time.monotonic() < deadline:
                    time.sleep(0.01)
                raise web_push_client.WebError("HTTP 500", status=500)
        page.part = slow_bad
        with self.assertRaisesRegex(ValueError, "附件 bad.bin 取不到"):
            web_files.fetch(page.request, self.media, page.listed())
        self.assertEqual(self.saved(), before)

    def test_one_shorter_or_longer_than_it_said_is_refused(self):
        for size, why in ((25, "不完整"), (15, "实际大小与声明不符")):
            page = Page(odd=[b"a" * 10] * 2)
            meta = page.request("GET", "/sync/upload?id=odd")
            with self.subTest(why), self.assertRaisesRegex(ValueError, "附件 odd.bin " + why):
                web_files.fetch(lambda method, path, page=page, meta=meta, size=size: (
                    page.request(method, path) if "part" in path else {**meta, "size": size}), self.media, page.listed())
            self.assertEqual(self.saved(), [])


class EndedWhileFetchingTest(QueueOpsCase):
    """取附件要几秒，目标那一轮就在这几秒里结束。"""

    def setUp(self):
        super().setUp()
        self.topic(status="running")
        self.job = make_live_job(4, "om_run", started=True)
        self.jobs[TOPIC] = [self.job]
        self.web.uploads["a" * 32] = ({"name": "截图.png", "mime": "image/png", "size": 9, "done": True}, [b"png-bytes"])
        self.files = [{"id": "a" * 32, "name": "截图.png", "mime": "image/png", "size": 9}]
        self.watched = []
        self.app.steering.watch_steer = lambda ctx, path: self.watched.append(path)

    def while_fetching(self, what):
        fetch = self.sync.ops.fetch

        def slow(method, path, body=None):
            if "/part" in path:
                what()
            return fetch(method, path, body)
        self.sync.ops.fetch = slow

    def ends(self, *others):
        self.job.answer_finalized = True
        self.jobs[TOPIC] = list(others)

    def say(self, op_id="op-slow", topic=TOPIC, **fields):
        self.web.op("say", len(self.web.outbox) + 1, op_id, topic, text="看这张图", files=self.files, **fields)
        self.assertEqual(self.sync.inbox_once(), 1)
        return self.web.acks[-1]

    def test_the_bound_turn_ended_a_turn_of_its_own_with_the_picture(self):
        """旧版：取附件之前判一次就算数，几秒后照样往已经结束的那一轮里送，图和话一起没了。"""
        self.while_fetching(self.ends)
        ack = self.say(target_job_id="4")
        self.assertEqual((ack["state"], ack["message"]), ("done", "上一轮已结束，已为你开启新一轮"))
        self.assertEqual(self.app.steered, [])
        (topic, message, content), = self.app.queued
        self.assertEqual((topic, message), (TOPIC, "web-op-slow"))
        self.assertIn("截图.png", content)

    def test_never_put_into_the_turn_that_came_after_it(self):
        self.while_fetching(lambda: self.ends(make_live_job(5, "om_next", started=True)))
        ack = self.say(target_job_id="4")
        self.assertEqual((ack["state"], self.app.steered, len(self.app.queued)), ("done", [], 1))

    def test_words_of_an_older_page_that_names_no_turn_find_the_turn_there_now(self):
        self.while_fetching(self.ends)
        self.assertEqual(self.say()["state"], "done")
        self.assertEqual((self.app.steered, len(self.app.queued)), ([], 1))

    def test_a_turn_still_there_takes_them(self):
        self.assertEqual(self.say(target_job_id="4")["state"], "done")
        self.assertEqual([each[:2] for each in self.app.steered], [(4, "web-op-slow")])
        self.assertEqual(self.app.queued, [])

    def test_unconfirmed_words_are_watched(self):
        """没确认就回了“没有重发”，以前再没人看结果：现在盯着，没送到的另排一轮；绑定页面那一轮的只说一声。"""
        def unsure(*args, **kwargs):
            raise SteerUncertain("暂未确认送达")
        self.app.steering.deliver_steer = unsure
        ack = self.say("op-bound", target_job_id="4")
        self.assertEqual((ack["state"], ack["message"]), ("done", "补充可能已经送到，没有重发；请到任务里看一眼"))
        ack = self.say("op-any")
        self.assertEqual((ack["state"], ack["message"]), ("done", "补充可能已经送到，没有重发；确认没送到时会自动另排一轮"))
        self.assertEqual(self.watched, [delivery_path(self.state, TOPIC, "web-" + op) for op in ("op-bound", "op-any")])
        self.assertEqual(self.app.queued, [])

    def lead(self):
        memory_on = mock.patch.dict(os.environ, {projects.MEMORY_ENV: "1"})
        memory_on.start()
        self.addCleanup(memory_on.stop)
        write_json(self.state / "projects" / f"{PID}.json", {
            "id": PID, "name": "体验专项", "chat_id": CHAT, "state": projects.ACTIVE, "lead_topic_id": LEAD, "members": [], "threads": [],
            "created_at": T0, "updated_at": T0})
        write_topic(self.state, topic_id=LEAD, chat_id=CHAT, harness_id="claude", workspace_name="ws1",
                    project=projects.project_field(PID, projects.LEAD))
        self.env.topics.apps = {"claude": self.app}
        self.env.topics.target = lambda state, topic, chat: (self.app, Ctx(topic, state), {}) if topic == LEAD else None
        self.job = make_live_job(4, "lead-run", topic_id=LEAD, started=True)
        self.jobs[LEAD] = [self.job]

    def library(self):
        return [each["name"] for each in project_library.entries(self.state, PID)]

    def test_a_leads_turn_that_finished_its_project_meanwhile_opens_it_again(self):
        self.lead()

        def finishes():
            self.job.answer_finalized = True
            self.jobs[LEAD] = []
            projects.update(self.state, PID, lambda record: {**record, "state": projects.DONE})
        self.while_fetching(finishes)
        ack = self.say(topic=LEAD, target_job_id="4")
        self.assertEqual((ack["state"], ack["message"]), ("done", "上一轮已结束，已为你开启新一轮"))
        self.assertEqual(projects.read_record(self.state, PID)["state"], projects.ACTIVE)
        self.assertEqual(len(self.library()), 1)  # Kept once.
        self.assertEqual(self.say("op-next", topic=LEAD, delivery="queue")["state"], "done")  # Sent as the next turn: the same.
        self.assertEqual(projects.read_record(self.state, PID)["state"], projects.ACTIVE)

    def test_a_refused_say_leaves_no_file_in_the_leads_project(self):
        self.lead()

        def ends():
            self.job.answer_finalized = True
            self.jobs[LEAD] = []
            self.app.submission.precheck = lambda *args, **kwargs: "这个模型现在不能用"
        self.while_fetching(ends)
        ack = self.say(topic=LEAD, target_job_id="4")
        self.assertEqual((ack["state"], ack["message"]), ("failed", "这个模型现在不能用"))
        self.assertEqual((self.library(), self.app.queued, self.app.steered), ([], [], []))


class ClientSettingsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.config = Path(tmp.name) / "web.json"
        (Path(tmp.name) / "key.txt").write_text("k\n", encoding="utf-8")
        write_json(self.config, {"base_url": "http://127.0.0.1:9", "key_file": str(Path(tmp.name) / "key.txt"), "push_seconds": 3})
        patcher = mock.patch.dict(os.environ, {web_sync.CONFIG_ENV: str(self.config)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = web_push_client.Client()

    def test_a_read_begun_before_a_refusal_does_not_count_for_it(self):
        """几个线程一起取附件：一个线程正读配置，另一个被页面拒了要求重读；旧写法里先开始的那次读完把“要重读”盖掉，修好的钥匙要等下一个检查周期才生效。"""
        self.client.settings()
        write_json(self.config, {**read_object(self.config), "push_seconds": 5})
        self.client.loaded = 0.0  # Its check is due, and the file changed.
        real, reading, refused = web_sync.load_config, threading.Event(), threading.Event()
        reader = threading.Thread(target=self.client.settings)

        def load():
            config = real()
            if threading.current_thread() is reader:
                reading.set()
                refused.wait(10)
            return config
        with mock.patch.object(web_sync, "load_config", load):
            reader.start()
            self.assertTrue(reading.wait(10))
            answer = SimpleNamespace(read=lambda: b"{}", headers={})
            with mock.patch.object(web_push_client.http_upstream, "send", return_value=(401, answer)), \
                    self.assertRaises(web_push_client.WebError):
                self.client.request("GET", "/sync/upload?id=x")
            write_json(self.config, {**read_object(self.config), "push_seconds": 9})  # Set right after it.
            refused.set()
            reader.join(10)
        self.assertEqual(self.client.settings().push_seconds, 9.0)

    def test_many_threads_at_once_read_one_config(self):
        self.client.settings()
        write_json(self.config, {**read_object(self.config), "push_seconds": 5})
        self.client.loaded = 0.0
        found = []
        threads = [threading.Thread(target=lambda: found.append(self.client.settings().push_seconds)) for _ in range(8)]
        for each in threads:
            each.start()
        for each in threads:
            each.join(10)
        self.assertEqual(found, [5.0] * 8)


if __name__ == "__main__":
    unittest.main()
