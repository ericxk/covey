"""The Bridge's copy of the files its web page reads (core/file_cache.py): inside reading() with it enabled no read reaches the
disk once a file was read, this process's writes show at once, a look stuck behind holds up no reader; otherwise as before."""
from __future__ import annotations

import builtins
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from covey.core import file_cache, web_sync
from covey.core.state import read_json, read_object, write_json


def no_disk():
    """Every way to the disk the copy uses, refused: a read that gets past the copy fails the test."""
    broken = OSError("the disk hangs")
    return [mock.patch.object(file_cache.os, "stat", side_effect=broken),
            mock.patch.object(file_cache.os, "scandir", side_effect=broken),
            mock.patch.object(builtins, "open", side_effect=broken),
            mock.patch.object(Path, "stat", side_effect=broken),
            mock.patch.object(Path, "read_text", side_effect=broken),
            mock.patch.object(Path, "read_bytes", side_effect=broken),
            mock.patch.object(Path, "glob", side_effect=broken),
            mock.patch.object(Path, "is_symlink", side_effect=broken)]


class CacheCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.addCleanup(file_cache.reset)
        self.folder = self.root / "projects"
        self.folder.mkdir()
        write_json(self.folder / "a.json", {"id": "a", "n": 1})
        (self.folder / ".hidden.json").write_text("{}")

    def everything(self):
        with file_cache.reading():
            return (read_object(self.folder / "a.json"), file_cache.stamp(self.folder / "a.json"),
                    [p.name for p in file_cache.paths(self.folder)], file_cache.names(self.folder, dots=False),
                    sorted(file_cache.stamps(self.folder)), file_cache.is_symlink(self.folder / "a.json"))

    def blind(self):
        patches = no_disk()
        for patch in patches:
            patch.start()
        for patch in reversed(patches):
            self.addCleanup(patch.stop)
        return patches


class OffTest(CacheCase):
    def test_not_enabled_the_scope_reads_the_disk_as_before(self):
        first = self.everything()
        self.assertEqual(first[0], {"id": "a", "n": 1})
        self.assertEqual(first[2], sorted(p.name for p in self.folder.glob("*.json")))
        (self.folder / "a.json").write_text(json.dumps({"id": "a", "n": 2}))
        self.assertEqual(self.everything()[0]["n"], 2)
        self.assertIsNone(file_cache.state())
        self.assertFalse([t for t in threading.enumerate() if t.name == "file-cache"])

    def test_enabled_but_outside_the_scope_the_disk_is_read(self):
        file_cache.enable()
        self.everything()
        (self.folder / "a.json").write_text(json.dumps({"id": "a", "n": 3}))
        self.assertEqual(read_object(self.folder / "a.json")["n"], 3)
        self.blind()
        with self.assertRaises(OSError):
            read_json(self.folder / "a.json")


class HotPathTest(CacheCase):
    def test_once_read_nothing_reaches_the_disk(self):
        file_cache.enable()
        first = self.everything()
        self.blind()
        self.assertEqual(self.everything(), first)
        self.assertEqual(first[2], [".hidden.json", "a.json"])  # As Path.glob('*.json') names them.
        self.assertEqual(first[3], ["a.json"])

    def test_this_processs_write_shows_at_once(self):
        file_cache.enable()
        self.everything()
        before = self.everything()[1]
        write_json(self.folder / "a.json", {"id": "a", "n": 9})
        write_json(self.folder / "c.json", {"id": "c"})
        self.blind()
        found = self.everything()
        self.assertEqual(found[0]["n"], 9)
        self.assertNotEqual(found[1], before)  # A reader that compares stamps reads it again.
        self.assertIn("c.json", found[2])

    def test_another_processs_write_shows_after_a_look(self):
        cache = file_cache.enable()
        self.everything()
        for name, value in (("a.json", {"id": "a", "n": 5}), ("d.json", {})):  # As another process writes: a new file renamed in.
            (self.folder / "new.tmp").write_text(json.dumps(value))
            os.replace(self.folder / "new.tmp", self.folder / name)
        os.utime(self.folder, ns=(time.time_ns(), time.time_ns() + 10**9))
        with cache.lock:
            for entry in cache.entries.values():
                entry.checked_at = 0.0
        cache.round()
        found = self.everything()
        self.assertEqual(found[0]["n"], 5)
        self.assertIn("d.json", found[2])

    def test_a_look_stuck_on_the_disk_holds_up_no_reader(self):
        cache = file_cache.enable()
        self.everything()
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def hang(path):
            entered.set()
            release.wait(10)
            return None
        with cache.lock:
            for entry in cache.entries.values():
                entry.checked_at = 0.0
        with mock.patch.object(file_cache, "_stamp_of", side_effect=hang):
            thread = threading.Thread(target=cache.round, daemon=True)
            thread.start()
            self.assertTrue(entered.wait(5))
            begun = time.monotonic()
            self.assertEqual(self.everything()[0]["n"], 1)
            self.assertLess(time.monotonic() - begun, 0.5)
            self.assertGreater(cache.state()["busy"], -1)
            release.set()
            thread.join(5)

    def test_a_large_file_is_not_kept(self):
        file_cache.enable()
        with mock.patch.object(file_cache, "MAX_BYTES", 10):
            with file_cache.reading():
                read_json(self.folder / "a.json")
            self.blind()
            with file_cache.reading(), self.assertRaises(OSError):
                read_json(self.folder / "a.json")

    def test_unused_files_are_forgotten(self):
        cache = file_cache.enable()
        self.everything()
        with cache.lock:
            for entry in cache.entries.values():
                entry.used_at -= file_cache.EVICT + 1
        cache.round()
        self.assertEqual(cache.state()["files"], 0)
        self.assertEqual(cache.state()["bytes"], 0)


class HotTest(CacheCase):
    def test_only_a_file_read_look_after_look_is_looked_at_every_second(self):
        now = [100.0]
        cache = file_cache.Cache(clock=lambda: now[0])
        path = self.folder / "a.json"
        cache.stamp(path)
        cache.stamp(path)  # The same look again: not hot.
        entry = cache.entries[str(path)]
        self.assertFalse(entry.hot(now[0]))
        now[0] += 60  # The full pass, a minute later: still not.
        cache.stamp(path)
        self.assertFalse(entry.hot(now[0]))
        now[0] += 1  # The quick look, every second: hot.
        cache.stamp(path)
        self.assertTrue(entry.hot(now[0]))
        now[0] += file_cache.HOT_FOR
        self.assertFalse(entry.hot(now[0]))


class MoreReadersTest(CacheCase):
    def test_a_topics_project_is_asked_of_the_copy(self):
        from covey.core import projects
        state = self.root / "state"
        topic = state / "topics" / "t1"
        topic.mkdir(parents=True)
        write_json(topic / "topic.json", {"project": {"id": projects.new_id(), "role": projects.MEMBER}, "chat_id": "c"})
        file_cache.enable()
        with file_cache.reading():
            first = projects.topic_project(state, "t1")
        self.assertIsNotNone(first)
        self.blind()
        with file_cache.reading():
            self.assertEqual(projects.topic_project(state, "t1"), first)

    def test_a_file_renamed_in_changes_its_stamp_in_the_kept_listing(self):
        cache = file_cache.enable()
        with file_cache.reading():
            before = file_cache.stamps(self.folder)["a.json"]
        (self.folder / "new.tmp").write_text("{}")
        os.replace(self.folder / "new.tmp", self.folder / "a.json")
        os.utime(self.folder, ns=(time.time_ns(), time.time_ns() + 10**9))
        with cache.lock:
            for entry in cache.entries.values():
                entry.checked_at = 0.0
        cache.round()
        with file_cache.reading():
            self.assertNotEqual(file_cache.stamps(self.folder)["a.json"], before)


class WriteReadsTheDiskTest(CacheCase):
    def test_a_write_inside_the_scope_reads_the_disk_not_the_copy(self):
        from covey.core.state import update_json
        cache = file_cache.enable()
        self.everything()
        (self.folder / "new.tmp").write_text(json.dumps({"id": "a", "n": 7}))  # Another process's write, not looked at yet.
        os.replace(self.folder / "new.tmp", self.folder / "a.json")
        with file_cache.reading():
            self.assertEqual(read_object(self.folder / "a.json")["n"], 1)  # The copy, until the next look.
            update_json(self.folder / "a.json", lambda value: value.update(m=1))
            self.assertEqual(read_object(self.folder / "a.json"), {"id": "a", "n": 7, "m": 1})
        self.assertEqual(json.loads((self.folder / "a.json").read_text()), {"id": "a", "n": 7, "m": 1})
        self.assertTrue(cache.entries)


class PageUrlTest(CacheCase):
    def test_the_page_url_is_read_once_and_then_from_memory_on_any_thread(self):
        config = self.root / "web.json"
        write_json(config, {"page_url": "https://example.invalid/page"})
        with mock.patch.object(web_sync, "enabled", return_value=True):
            self.assertEqual(web_sync.page_url(config), "https://example.invalid/page")  # Not enabled: from the disk.
            file_cache.enable()
            self.assertEqual(web_sync.page_url(config), "https://example.invalid/page")
            self.blind()
            self.assertEqual(web_sync.page_url(config), "https://example.invalid/page")  # Outside reading() too.
            self.assertEqual(web_sync.page_url(self.root / "missing.json"), "")


if __name__ == "__main__":
    unittest.main()
