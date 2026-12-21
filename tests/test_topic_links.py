"""T numbers on the butler's cards link to their topics (app/topic_links.py)."""
import json
import os
import time
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from covey.app import topic_links
from covey.app.butler.relay_send import linked
from covey.core import butler
from covey.core.jobs import upsert_job_record

CHAT = "oc_chat"


def detail(message_id, thread="", position="7", thread_position=None):
    item = {"message_id": message_id, "thread_id": thread, "message_position": position}
    if thread_position is not None:
        item["thread_message_position"] = thread_position
    return {"data": {"items": [item]}}


THREAD = "https://applink.feishu.cn/client/thread/open?open_chat_id=oc_chat&open_thread_id=omt_1"


class Case(unittest.TestCase):
    def setUp(self):
        from covey.core import topics as core_topics

        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name)
        self.calls = []
        topic_links._index_cache.clear()
        core_topics.clear_topic_number_index(self.state)
        self.addCleanup(core_topics.clear_topic_number_index, self.state)
        self.addCleanup(self.tmp.cleanup)
        previous = butler.configure_state(self.state)
        self.addCleanup(butler.configure_state, previous)

    def topic(self, topic_id, number, root="", chat=CHAT):
        folder = self.state / "topics" / topic_id
        folder.mkdir(parents=True)
        (folder / "topic.json").write_text(json.dumps({"topic_id": topic_id, "chat_id": chat, "topic_number": number,
                                                       "root_id": root}))

    def fetch(self, replies):
        def fetch(message_id, profile=None):
            self.calls.append(message_id)
            reply = replies.get(message_id)
            if isinstance(reply, Exception):
                raise reply
            return reply or {}
        return fetch


class LinkTest(Case):
    def test_a_threaded_topic_opens_its_thread_and_is_read_once(self):
        self.topic("a" * 32, 404, root="om_root")
        fetch = self.fetch({"om_root": detail("om_root", thread="omt_1", position="715")})
        link = topic_links.link_for(self.state, "a" * 32, fetch=fetch)
        self.assertEqual("https://applink.feishu.cn/client/thread/open?open_chat_id=oc_chat&open_thread_id=omt_1", link)
        self.assertEqual(link, topic_links.link_for(self.state, "a" * 32, fetch=fetch))
        self.assertEqual(["om_root"], self.calls)

    def test_a_threaded_topic_opens_at_its_newest_card(self):
        # The owner, 2026-11-08: 点 T439 只能到话题上，到不了那张答案卡。
        self.topic("a" * 32, 439, root="om_root")
        upsert_job_record(self.state, "om_ask1", topic_id="a" * 32, chat_id=CHAT, job_id=7, card_message_id="om_card7")
        upsert_job_record(self.state, "om_ask2", topic_id="a" * 32, chat_id=CHAT, job_id=9, card_message_id="om_card9")
        fetch = self.fetch({"om_card9": detail("om_card9", thread="omt_1", position="-3", thread_position="5"),
                            "om_card7": detail("om_card7", thread="omt_1", position="-3", thread_position=0)})
        self.assertEqual(THREAD + "&thread_position=5", topic_links.link_for(self.state, "a" * 32, fetch=fetch))
        self.assertEqual(THREAD + "&thread_position=5", topic_links.link_for(self.state, "a" * 32, fetch=fetch))
        self.assertEqual(THREAD + "&thread_position=0",
                         topic_links.link_for(self.state, "a" * 32, card="om_card7", fetch=fetch))
        self.assertEqual(["om_card9", "om_card7"], self.calls)

    def test_a_card_that_cannot_be_read_opens_the_thread(self):
        self.topic("a" * 32, 439, root="om_root")
        upsert_job_record(self.state, "om_ask1", topic_id="a" * 32, chat_id=CHAT, job_id=7, card_message_id="om_card7")
        fetch = self.fetch({"om_card7": OSError("x"), "om_root": detail("om_root", thread="omt_1", position="715")})
        self.assertEqual(THREAD, topic_links.link_for(self.state, "a" * 32, fetch=fetch))

    def test_an_entry_from_before_cards_still_answers_and_reads_are_capped(self):
        self.topic("a" * 32, 404, root="om_root")
        (self.state / topic_links.LINKS).write_text(json.dumps(
            {"a" * 32: {"message_id": "om_root", "thread_id": "omt_1", "position": "715", "at": 1}}))
        self.assertEqual(THREAD, topic_links.link_for(self.state, "a" * 32, fetch=self.fetch({})))
        self.assertEqual([], self.calls)
        replies = {f"om_c{n}": detail(f"om_c{n}", thread="omt_1", thread_position=str(n)) for n in range(12)}
        for n in range(12):
            topic_links.link_for(self.state, "a" * 32, card=f"om_c{n}", fetch=self.fetch(replies))
        kept = json.loads((self.state / topic_links.LINKS).read_text())["a" * 32]
        self.assertEqual(topic_links.KEPT, len(kept["messages"]))
        self.assertIn("om_c11", kept["messages"])
        self.assertEqual("om_root", kept["message_id"])

    def test_no_link_when_the_message_cannot_be_read(self):
        self.topic("c" * 32, 403, root="om_gone")
        self.assertEqual("", topic_links.link_for(self.state, "c" * 32, fetch=self.fetch({"om_gone": OSError("x")})))
        self.assertEqual("", topic_links.link_for(self.state, "c" * 32, fetch=self.fetch({})))


class LinkifyTest(Case):
    def setUp(self):
        super().setUp()
        self.topic("a" * 32, 404, root="om_root")
        self.topic("d" * 32, 405, root="om_other", chat="oc_elsewhere")
        self.fetch_root = self.fetch({"om_root": detail("om_root", thread="omt_1")})
        self.url = "https://applink.feishu.cn/client/thread/open?open_chat_id=oc_chat&open_thread_id=omt_1"

    def link(self, text, **kwargs):
        return topic_links.linkify(text, self.state, CHAT, fetch=self.fetch_root, **kwargs)

    def test_bold_and_plain_t_numbers_become_links(self):
        self.assertEqual(f"↪ 转给 [**T404**]({self.url})「迁移」", self.link("↪ 转给 **T404**「迁移」"))
        self.assertEqual(f"已转给 [T404]({self.url})。", self.link("已转给 T404。"))
        self.assertEqual(f"**[T404]({self.url}) 需要你回答**", self.link("**T404 需要你回答**"))

    def test_a_topic_idle_for_weeks_does_not_link(self):
        self.topic("e" * 32, 13, root="om_old")
        old = time.time() - topic_links.RECENT - 60
        os.utime(self.state / "topics" / ("e" * 32) / "topic.json", (old, old))
        topic_links._index_cache.clear()
        self.assertEqual("T13 · #115", self.link("T13 · #115"))

    def test_code_links_other_chats_unknown_numbers_and_skipped_topics_stay(self):
        for text in ("`T404`", "```\nT404\n```", "[T404](https://x)", "T405 在别的聊天", "T999 没有", "AT404X"):
            self.assertEqual(text, self.link(text))
        self.assertEqual("T404 本身", self.link("T404 本身", skip=("a" * 32,)))
        self.assertEqual([], [c for c in self.calls if c != "om_root"])

    def test_only_a_t_number_on_its_own_links(self):
        """ACCEPT-330 #2: a relay's "T444·330 验收结束" opened T444. A T number continued by a dot or dash and a
        letter or digit, or inside a longer word or number, is not one; the usual ways of writing it still are."""
        self.topic("b" * 32, 4040, root="om_far")  # A topic T4040 that is no link here: its message is not read.
        link = f"[T404]({self.url})"
        for text, want in (("T404", link), ("T404「迁移」", link + "「迁移」"), ("（T404）", f"（{link}）"),
                           ("T404。", link + "。"), ("T404.", link + "."), ("T404 · 01:27", link + " · 01:27"),
                           ("T404·验收", link + "·验收"), ("**T404**·验收", f"[**T404**]({self.url})·验收"),
                           ("T404、T404", f"{link}、{link}"), ("T404：做完了", link + "：做完了")):
            with self.subTest(text=text):
                self.assertEqual(want, self.link(text))
        for text in ("T404·330 验收结束", "T404・330", "**T404**·330", "T404a", "T404A 版", "T404.md", "T404.5",
                     "T404-2", "T40400", "aT404", "#T404", "T4040"):
            with self.subTest(text=text):
                self.assertEqual(text, self.link(text))

    def test_a_relay_opens_its_own_turn_and_other_topics_their_newest_card(self):
        self.topic("f" * 32, 406, root="om_root6")
        for topic, job, card in (("a" * 32, 3, "om_old"), ("a" * 32, 4, "om_new"), ("f" * 32, 5, "om_six")):
            upsert_job_record(self.state, f"om_ask{job}", topic_id=topic, chat_id=CHAT, job_id=job,
                              card_message_id=card)
        fetch = self.fetch({"om_old": detail("om_old", thread="omt_1", thread_position="2"),
                            "om_six": detail("om_six", thread="omt_6", thread_position="0")})
        text = topic_links.linkify("T404 · 01:27，详情见 T406", self.state, CHAT, fetch=fetch,
                                   cards={"a" * 32: "om_old"})
        self.assertEqual(f"[T404]({THREAD}&thread_position=2) · 01:27，详情见 [T406]("
                         "https://applink.feishu.cn/client/thread/open?open_chat_id=oc_chat&open_thread_id=omt_6"
                         "&thread_position=0)", text)
        self.assertNotIn("om_new", self.calls)

    def test_a_relay_card_links_its_label(self):
        card = {"body": {"elements": [{"tag": "markdown", "content": "**T404 需要你回答**"},
                                      {"tag": "markdown", "content": "<font color='grey'>在 T404 的问题卡里答</font>"}]}}
        with mock.patch.object(topic_links, "link_for", return_value=self.url):
            built, text = linked(self.state, CHAT, card, "**T404 需要你回答**")
        self.assertEqual(f"**[T404]({self.url}) 需要你回答**", built["body"]["elements"][0]["content"])
        self.assertIn(f"[T404]({self.url})", built["body"]["elements"][1]["content"])
        self.assertEqual(f"**[T404]({self.url}) 需要你回答**", text)

    def test_topic_links_json_uses_stat_cache_and_reloads_on_external_write(self):
        self.topic("b" * 32, 407, root="om_root7")
        links_path = self.state / topic_links.LINKS
        links_path.write_text(json.dumps({
            "a" * 32: {"messages": {"om_root": {"thread_id": "omt_1", "position": "7", "at": 1.0}}},
            "b" * 32: {"messages": {"om_root7": {"thread_id": "omt_7", "position": "8", "at": 2.0}}},
        }))
        real_open = open
        opens = []

        def spy_open(path, *args, **kwargs):
            if str(path).endswith(topic_links.LINKS):
                opens.append(str(path))
            return real_open(path, *args, **kwargs)

        with mock.patch.object(topic_links, "open", side_effect=spy_open, create=True):
            self.assertEqual(self.url, topic_links.link_for(self.state, "a" * 32, fetch=self.fetch({})))
            self.assertIn("omt_7", topic_links.link_for(self.state, "b" * 32, fetch=self.fetch({})))
            self.assertEqual(self.url, topic_links.link_for(self.state, "a" * 32, fetch=self.fetch({})))
            self.assertEqual(len(opens), 1)

            # External write changing size/mtime invalidates cache and reloads cleanly.
            links_path.write_text(json.dumps({
                "a" * 32: {"messages": {"om_root": {"thread_id": "omt_new", "position": "7", "at": 3.0}}},
            }))
            reloaded = topic_links.link_for(self.state, "a" * 32, fetch=self.fetch({}))
            self.assertIn("omt_new", reloaded)
            self.assertEqual(len(opens), 2)

    def test_linkify_many_batches_multiple_fields_into_single_fetch_pass(self):
        self.topic("b" * 32, 408, root="om_root8")
        fetch = self.fetch({
            "om_root": detail("om_root", thread="omt_1"),
            "om_root8": detail("om_root8", thread="omt_8"),
        })
        texts = ["背景 T404", "实测 T408", "复盘 T404 与 T408", "无编号文本"]
        with mock.patch.object(topic_links, "_links", wraps=topic_links._links) as links_spy:
            out = topic_links.linkify_many(texts, self.state, CHAT, fetch=fetch)
        self.assertEqual(links_spy.call_count, 1)
        self.assertIn(f"[T404]({self.url})", out[0])
        self.assertIn("omt_8", out[1])
        self.assertIn("omt_1", out[2])
        self.assertIn("omt_8", out[2])
        self.assertEqual(out[3], "无编号文本")

    def test_unified_topic_number_index_shared_and_incremental_across_callers(self):
        from covey.app.butler import butler_topics
        from covey.app.collab import collab_checks
        from covey.core import topics as core_topics

        core_topics.clear_topic_number_index(self.state)
        topics_dir = self.state / "topics"
        old = time.time() - 10.0
        os.utime(topics_dir, (old, old))

        # First lookup populates the unified index in core/topics.py.
        found = core_topics.find_topic_by_number(self.state, "T404")
        self.assertIsNotNone(found)
        self.assertEqual(found["topic_id"], "a" * 32)

        # Steady-state lookups across callers do zero scandir and zero reads on misses.
        with (
            mock.patch.object(core_topics.os, "scandir", side_effect=AssertionError("should hit unified cache")),
            mock.patch.object(core_topics, "read_object", wraps=core_topics.read_object) as read_spy,
        ):
            self.assertEqual(butler_topics.numbered_topic(self.state, CHAT, 404), "a" * 32)
            self.assertEqual(butler_topics.numbered_topic(self.state, CHAT, 99999), "")
            self.assertIsNone(core_topics.find_topic_by_number(self.state, "T99999"))
            self.assertEqual(read_spy.call_count, 0)
            self.assertEqual(collab_checks.resolve(self.state, CHAT, "T404"), "a" * 32)
            self.assertEqual(read_spy.call_count, 1)

        # Adding one new topic incrementally reads only the new topic.json, never existing ones.
        self.topic("f" * 32, 499, root="om_root499")
        with mock.patch.object(core_topics, "read_object", wraps=core_topics.read_object) as inc_spy:
            idx = core_topics.topic_number_index(self.state)
        self.assertEqual(idx.by_chat_num.get((CHAT, 499)), "f" * 32)
        self.assertEqual(inc_spy.call_count, 1)

    def test_topic_number_index_survives_transient_estale_and_vanishing_tmp_entries(self):
        import contextlib
        import errno
        from covey.core import topics as core_topics

        core_topics.clear_topic_number_index(self.state)
        real_stat = os.stat
        stat_calls = {"n": 0}

        def flaky_stat(path, *args, **kwargs):
            if str(path).endswith("/topics") and stat_calls["n"] == 0:
                stat_calls["n"] += 1
                raise OSError(errno.ESTALE, "Stale file handle")
            return real_stat(path, *args, **kwargs)

        class FakeEntry:
            def __init__(self, name, is_dir_ok=True, err=None):
                self.name = name
                self._ok = is_dir_ok
                self._err = err

            def is_dir(self, follow_symlinks=True):
                if self._err is not None:
                    raise self._err
                return self._ok

        @contextlib.contextmanager
        def fake_scandir(_base):
            yield [
                FakeEntry(".tmp_atomic_write", err=AssertionError("dot-prefixed temp entry must be skipped")),
                FakeEntry("vanished_dir", err=FileNotFoundError("vanished mid-scan")),
                FakeEntry("a" * 32, is_dir_ok=True),
            ]

        with (
            mock.patch.object(core_topics.os, "stat", side_effect=flaky_stat),
            mock.patch.object(core_topics.os, "scandir", side_effect=fake_scandir),
        ):
            idx = core_topics.topic_number_index(self.state)
        self.assertEqual(stat_calls["n"], 1)
        self.assertEqual(idx.by_chat_num.get((CHAT, 404)), "a" * 32)

    def test_topic_number_index_generation_prevents_stale_scan_from_overwriting_fresh_cache(self):
        import threading
        from covey.core import topics as core_topics

        core_topics.clear_topic_number_index(self.state)
        topics_dir = self.state / "topics"
        new_folder = topics_dir / ("e" * 32)
        new_folder.mkdir(parents=True, exist_ok=True)
        # Folder exists with settled mtime before its topic.json is written.
        old = time.time() - 10.0
        os.utime(topics_dir, (old, old))

        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        real_read = core_topics.read_object
        slow_tid = []

        def gated_read(path):
            res = real_read(path)
            if str(path).endswith("e" * 32 + "/topic.json") and not slow_tid:
                slow_tid.append(threading.get_ident())
                entered.set()
                release.wait(5)
            return res

        slow_result = []
        with mock.patch.object(core_topics, "read_object", side_effect=gated_read):
            slow = threading.Thread(target=lambda: slow_result.append(core_topics.topic_number_index(self.state)))
            slow.start()
            self.assertTrue(entered.wait(5))
            # While slow scan holds pre-write empty result, topic.json lands, cache clears and repopulates fresh.
            (new_folder / "topic.json").write_text(json.dumps({
                "topic_id": "e" * 32, "chat_id": CHAT, "topic_number": 409, "root_id": "om_root409",
            }))
            core_topics.clear_topic_number_index(self.state)
            fresh = core_topics.topic_number_index(self.state)
            self.assertEqual(fresh.by_chat_num.get((CHAT, 409)), "e" * 32)
            release.set()
            slow.join(5)

        self.assertEqual(len(slow_result), 1)
        self.assertEqual(slow_result[0].by_chat_num.get((CHAT, 409)), "e" * 32)
        after = core_topics.topic_number_index(self.state)
        self.assertEqual(after.by_chat_num.get((CHAT, 409)), "e" * 32)

    def test_links_cache_estale_retry_copy_safety_thread_safety_and_topic_id_override(self):
        import errno
        import threading
        from covey.core import topics as core_topics

        # 1. find_topic_by_number keeps canonical topic_id even when topic.json has empty/stale topic_id.
        folder = self.state / "topics" / ("c" * 32)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "topic.json").write_text(json.dumps({"topic_id": "", "chat_id": CHAT, "topic_number": 410}))
        core_topics.clear_topic_number_index(self.state)
        found = core_topics.find_topic_by_number(self.state, "T410", chat_id=CHAT)
        self.assertIsNotNone(found)
        self.assertEqual(found["topic_id"], "c" * 32)

        # 1b. batch_switch.numbered skips index scan when no T-number names are given; collab_checks.resolve rejects empty chat.
        from covey.app.butler import batch_switch
        from covey.app.collab import collab_checks

        with mock.patch.object(batch_switch, "topic_number_index", side_effect=AssertionError("must not scan")):
            self.assertEqual(batch_switch.numbered(self.state, CHAT, ["not-a-number", "foo"]), {})
        self.assertEqual(collab_checks.resolve(self.state, "", "T404"), "")

        # 2. _read_links_data retries ESTALE and _where returns a defensive dict copy.
        links_path = self.state / topic_links.LINKS
        links_path.write_text(json.dumps({
            "a" * 32: {"messages": {"om_root": {"thread_id": "omt_1", "position": "7", "at": 1.0}}},
        }))
        real_stat = os.stat
        estale_once = {"n": 0}

        def flaky_links_stat(path, *args, **kwargs):
            if str(path) == str(links_path) and estale_once["n"] == 0:
                estale_once["n"] += 1
                raise OSError(errno.ESTALE, "Stale file handle")
            return real_stat(path, *args, **kwargs)

        with mock.patch.object(topic_links.os, "stat", side_effect=flaky_links_stat):
            place = topic_links.place_of(self.state, "a" * 32, "om_root", fetch=self.fetch({}))
        self.assertEqual(estale_once["n"], 1)
        self.assertEqual(place.get("thread_id"), "omt_1")
        place["thread_id"] = "mutated"
        place2 = topic_links.place_of(self.state, "a" * 32, "om_root", fetch=self.fetch({}))
        self.assertEqual(place2.get("thread_id"), "omt_1")

        # 3. Concurrent topic_numbers calls + cache clears remain thread-safe.
        errors: list[Exception] = []

        def worker(i: int):
            try:
                for step in range(15):
                    nums = topic_links.topic_numbers(self.state, CHAT)
                    self.assertEqual(nums.get(404), "a" * 32)
                    if i == 0 and step % 5 == 0:
                        with topic_links._INDEX_LOCK:
                            topic_links._index_cache.clear()
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
