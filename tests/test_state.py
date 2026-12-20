"""The small shared state helpers of core/state.py: JSON reads, record times and line logs."""
from __future__ import annotations

import contextlib
import datetime as dt
import errno
import os
from pathlib import Path
import re
import stat
import tempfile
import threading
import unittest

from unittest import mock

from covey.core import logs, state, storage_watch
from covey.core.state import epoch_seconds, read_json, read_object
from covey.core.logs import line_log

LINE = re.compile(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d (.*)\n")


class ReadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)

    def file(self, name, body):
        path = self.folder / name
        path.write_bytes(body)
        return path

    def test_read_json_gives_the_default_only_for_a_missing_file(self):
        missing = self.folder / "missing.json"
        with self.assertRaises(FileNotFoundError):
            read_json(missing)
        self.assertIsNone(read_json(missing, None))
        self.assertEqual(read_json(missing, {}), {})
        self.assertEqual(read_json(self.file("list.json", b"[1]"), {}), [1])
        with self.assertRaises(ValueError):
            read_json(self.file("bad.json", b"{"), {})
        with self.assertRaises(IsADirectoryError):
            read_json(self.folder, {})

    def test_read_object_is_empty_for_anything_but_an_object(self):
        self.assertEqual(read_object(self.file("ok.json", b'{"a": 1}')), {"a": 1})
        for name, body in [("list", b"[]"), ("number", b"1"), ("null", b"null"), ("text", b'"s"'),
                           ("bad", b"{"), ("empty", b""), ("bytes", b'{"a": "\xff"}')]:
            with self.subTest(name):
                self.assertEqual(read_object(self.file(name + ".json", body)), {})
        self.assertEqual(read_object(self.folder / "missing.json"), {})
        self.assertEqual(read_object(self.folder), {})


class ReadForWriteTests(unittest.TestCase):
    """W1-F (C10): a write reads the file it is about to change with read_for_write, which refuses one that is there but cannot
    be read rather than handing back {} for the write to put over it whole."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)

    def test_a_missing_file_is_the_expected_kind_empty(self):
        self.assertEqual(state.read_for_write(self.folder / "missing.json"), {})
        self.assertEqual(state.read_for_write(self.folder / "missing.json", expect=list), [])

    def test_a_torn_file_or_another_kind_is_unreadable_and_an_os_error(self):
        path = self.folder / "settings.json"
        for body, words in (('{"mode": "agent", ', "读不出来"), ("[1, 2]", "不是一个对象"), ("null", "不是一个对象")):
            with self.subTest(body=body):
                path.write_text(body)
                with self.assertRaises(state.Unreadable) as raised:
                    state.read_for_write(path)
                self.assertIsInstance(raised.exception, OSError)
                self.assertIn(words, str(raised.exception))
                self.assertIn("settings.json", str(raised.exception))
        path.write_text("{}")
        with self.assertRaises(state.Unreadable):
            state.read_for_write(path, expect=list)

    def test_a_passing_io_error_is_unreadable_not_empty(self):
        path = self.folder / "settings.json"
        path.write_text('{"mode": "agent"}')
        with mock.patch.object(Path, "read_text", side_effect=OSError(5, "Input/output error")):
            with self.assertRaises(state.Unreadable):
                state.read_for_write(path)
        self.assertEqual(state.read_for_write(path), {"mode": "agent"})

    def test_a_file_gone_between_the_read_and_the_look_is_missing(self):
        path = self.folder / "settings.json"
        with mock.patch.object(state, "read_json", side_effect=OSError(116, "Stale file handle")):
            self.assertEqual(state.read_for_write(path), {})

    def test_update_json_writes_what_change_gives_or_edits_and_leaves_an_unreadable_file(self):
        path = self.folder / "ledger.json"
        self.assertEqual(state.update_json(path, lambda data: data.update(a=1)), {"a": 1})
        self.assertEqual(state.update_json(path, lambda data: {**data, "b": 2}, ensure_ascii=False, indent=1), {"a": 1, "b": 2})
        self.assertEqual(read_json(path), {"a": 1, "b": 2})
        self.assertIn("\n", path.read_text())  # dumps reach write_json.
        path.write_text('{"a": 1, "b"')
        with self.assertRaises(state.Unreadable):
            state.update_json(path, lambda data: data.update(c=3))
        self.assertEqual(path.read_text(), '{"a": 1, "b"')
        self.assertEqual(state.update_json(self.folder / "rows.json", lambda rows: rows.append(1), default=list), [1])


class EpochSecondsTests(unittest.TestCase):
    def test_utc_with_z_or_an_offset_and_local_time_without_one(self):
        utc = dt.datetime(2026, 11, 5, 12, tzinfo=dt.timezone.utc).timestamp()
        self.assertEqual(epoch_seconds("2026-11-05T12:00:00Z"), utc)
        self.assertEqual(epoch_seconds("2026-11-05T20:00:00+08:00"), utc)
        self.assertEqual(epoch_seconds("2026-11-05T12:00:00"), dt.datetime(2026, 11, 5, 12).timestamp())
        self.assertEqual(epoch_seconds("1970-01-01T00:00:00Z"), 0.0)

    def test_aware_wants_a_time_zone(self):
        self.assertEqual(epoch_seconds("2026-11-05T12:00:00Z", aware=True), 1793880000.0)
        self.assertIsNone(epoch_seconds("2026-11-05T12:00:00", aware=True))

    def test_none_for_what_is_not_a_time_string(self):
        for value in (None, 0, 1.5, 20261105, True, [], {}, b"2026-11-05", "", "soon", "2026-13-01",
                      "0001-01-01T00:00:00"):  # The last is out of range as local time.
            with self.subTest(value=value):
                self.assertIsNone(epoch_seconds(value))


class LineLogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "gateway" / "gateway.log"

    def lines(self, path):
        return [LINE.fullmatch(line).group(1) for line in path.read_text().splitlines(keepends=True)]

    def test_lines_go_after_the_local_time_in_a_private_file(self):
        log = line_log(self.path, max_bytes=1000)
        log("first")
        log("second")
        self.assertEqual(self.lines(self.path), ["first", "second"])
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.path.parent.stat().st_mode), 0o700)

    def test_a_file_larger_than_max_bytes_is_renamed_before_the_next_line(self):
        log = line_log(self.path, max_bytes=41, keep=2)
        log("a" * 20)  # 41 bytes with the time and the newline: as large as max_bytes, not larger.
        log("b")
        log("c")
        self.assertEqual((self.lines(self.path), self.lines(Path(f"{self.path}.1"))), (["c"], ["a" * 20, "b"]))
        log("d" * 30)
        log("e")
        self.assertEqual([self.lines(Path(f"{self.path}{suffix}")) for suffix in ("", ".1", ".2")],
                         [["e"], ["c", "d" * 30], ["a" * 20, "b"]])

    def test_one_older_file_by_default(self):
        log = line_log(self.path, max_bytes=10)
        for text in "abc":
            log(text * 20)
        self.assertEqual((self.lines(self.path), self.lines(Path(f"{self.path}.1"))), (["c" * 20], ["b" * 20]))
        self.assertFalse(Path(f"{self.path}.2").exists())

    def test_live_rotation_keeps_the_file_another_process_holds(self):
        log = line_log(self.path, max_bytes=41, keep=2, live=True)
        log("a" * 20)  # 41 bytes: as large as max_bytes, so it rotates before the next line.
        inode = self.path.stat().st_ino
        log("b")
        self.assertEqual(self.path.stat().st_ino, inode)
        self.assertEqual((self.lines(self.path), self.lines(Path(f"{self.path}.1"))), (["b"], ["a" * 20]))
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)

    def test_an_os_error_is_dropped(self):
        blocker = Path(self.tmp.name) / "file"
        blocker.write_text("")
        for live in (False, True):
            with self.subTest(live=live):
                line_log(blocker / "x.log", max_bytes=10, live=live)("lost")
        if os.geteuid():  # root writes anyway
            folder = self.path.parent
            folder.mkdir(mode=0o500)
            self.addCleanup(folder.chmod, 0o700)
            line_log(self.path, max_bytes=10)("lost")
            self.assertFalse(self.path.exists())

    @contextlib.contextmanager
    def _inject_inode_faults(self, target: Path, fail_write=None, fail_close=None):
        """Inject per-inode write/close OSErrors for ``target`` across both raw os I/O and os.fdopen."""
        fail_write = fail_write or (lambda _ino: None)
        fail_close = fail_close or (lambda _ino: None)
        target_str = str(target)
        real_open = os.open
        real_write = os.write
        real_close = os.close
        real_fdopen = os.fdopen
        guard = threading.Lock()
        fd_inos: dict[int, int] = {}
        closed_target_fds: set[int] = set()
        double_closes: list[int] = []

        class _FaultyHandle:
            def __init__(self, handle, ino):
                self._handle = handle
                self._ino = ino

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                self.close()
                return False

            def write(self, text):
                err = fail_write(self._ino)
                if err is not None:
                    raise err
                return self._handle.write(text)

            def close(self):
                self._handle.close()
                err = fail_close(self._ino)
                if err is not None:
                    raise err

        def tracked_open(path, *args, **kwargs):
            fd = real_open(path, *args, **kwargs)
            with guard:
                closed_target_fds.discard(fd)
                if os.fsdecode(path) == target_str:
                    fd_inos[fd] = os.fstat(fd).st_ino
            return fd

        def tracked_write(fd, data):
            with guard:
                ino = fd_inos.get(fd)
            if ino is not None:
                err = fail_write(ino)
                if err is not None:
                    raise err
            return real_write(fd, data)

        def tracked_close(fd):
            with guard:
                if fd in closed_target_fds:
                    double_closes.append(fd)
                ino = fd_inos.pop(fd, None)
                if ino is not None:
                    closed_target_fds.add(fd)
            if ino is not None:
                real_close(fd)
                err = fail_close(ino)
                if err is not None:
                    raise err
                return None
            return real_close(fd)

        def tracked_fdopen(fd, *args, **kwargs):
            with guard:
                ino = fd_inos.pop(fd, None)
            handle = real_fdopen(fd, *args, **kwargs)
            return handle if ino is None else _FaultyHandle(handle, ino)

        with mock.patch.object(logs.os, "open", side_effect=tracked_open), \
                mock.patch.object(logs.os, "write", side_effect=tracked_write), \
                mock.patch.object(logs.os, "close", side_effect=tracked_close), \
                mock.patch.object(logs.os, "fdopen", side_effect=tracked_fdopen):
            yield double_closes

    def test_poisoned_inode_quota_error_heals_without_storage_watch_alert(self):
        cases = (
            ("live_close_edquot", True, False, errno.EDQUOT, "Disk quota exceeded"),
            ("plain_write_enospc", False, True, errno.ENOSPC, "No space left on device"),
        )
        for label, live, fail_on_write, code, text in cases:
            with self.subTest(case=label):
                storage_watch.reset()
                self.addCleanup(storage_watch.reset)
                target = Path(self.tmp.name) / label / "accounts.log"
                log = line_log(target, max_bytes=1024 * 1024, keep=2, live=live)
                log("before-poison")
                poisoned_ino = target.stat().st_ino

                # Non-quota I/O errors never rename the file or alert storage_watch.
                eio = lambda ino: OSError(errno.EIO, "Input/output error") if ino == poisoned_ino else None
                with self._inject_inode_faults(target, fail_write=eio if fail_on_write else None,
                                               fail_close=None if fail_on_write else eio):
                    log("dropped-eio")
                self.assertEqual(target.stat().st_ino, poisoned_ino)
                self.assertEqual(list(target.parent.glob("accounts.log.quota-*")), [])
                self.assertEqual(storage_watch.snapshot(), {})

                # Quota/space fault on only the poisoned inode rotates to a fresh inode and clears without alerting.
                quota_fault = lambda ino, c=code, t=text: OSError(c, t) if ino == poisoned_ino else None
                with self._inject_inode_faults(target, fail_write=quota_fault if fail_on_write else None,
                                               fail_close=None if fail_on_write else quota_fault) as double_closes:
                    log("healed-first")
                    log("healed-second")

                self.assertEqual(double_closes, [])
                self.assertEqual(storage_watch.snapshot(), {})
                self.assertNotEqual(target.stat().st_ino, poisoned_ino)
                self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
                self.assertEqual(self.lines(target), ["healed-first", "healed-second"])
                archives = sorted(target.parent.glob("accounts.log.quota-*"))
                self.assertEqual(len(archives), 1)
                self.assertEqual(archives[0].stat().st_ino, poisoned_ino)
                self.assertIn("before-poison", archives[0].read_text(encoding="utf-8"))

    def test_truly_full_disk_reports_to_storage_watch_and_cooldown_limits_archives(self):
        cooldown = getattr(logs, "HEAL_COOLDOWN_SECONDS", 300.0)
        cases = (
            ("live_close_edquot", True, False, errno.EDQUOT, "Disk quota exceeded"),
            ("plain_write_enospc", False, True, errno.ENOSPC, "No space left on device"),
        )
        for label, live, fail_on_write, code, text in cases:
            with self.subTest(case=label):
                storage_watch.reset()
                self.addCleanup(storage_watch.reset)
                target = Path(self.tmp.name) / label / "accounts.log"
                log = line_log(target, max_bytes=1024 * 1024, keep=2, live=live)
                log("existing")

                clock = [1000.0]
                replace_calls = []
                real_replace = os.replace

                def counted_replace(src, dst):
                    if os.fsdecode(src) == str(target):
                        replace_calls.append((src, dst))
                    return real_replace(src, dst)

                always_full = lambda _ino, c=code, t=text: OSError(c, t)
                with mock.patch.object(logs.time, "monotonic", side_effect=lambda: clock[0]), \
                        mock.patch.object(logs.os, "replace", side_effect=counted_replace), \
                        self._inject_inode_faults(target, fail_write=always_full if fail_on_write else None,
                                                  fail_close=None if fail_on_write else always_full) as double_closes:
                    log("still-full-0")
                    for offset in (1.0, 2.0, 60.0):
                        clock[0] = 1000.0 + offset
                        log(f"still-full-{offset}")
                    # Another line_log instance targeting the same file shares the per-path cooldown.
                    clock[0] = 1000.0 + cooldown - 1.0
                    line_log(target, max_bytes=1024 * 1024, keep=2, live=live)("still-full-second-handle")

                    self.assertEqual(double_closes, [])
                    self.assertEqual(len(replace_calls), 1)
                    self.assertEqual(len(list(target.parent.glob("accounts.log.quota-*"))), 1)
                    full = storage_watch.snapshot()["full"]
                    self.assertEqual((full["error"], full["where"], full["directory"], full["count"]),
                                     (text, "line_log accounts.log", str(target.parent), 5))

                    # Once cooldown elapses, one more heal attempt is allowed without overwriting earlier archives.
                    clock[0] = 1000.0 + cooldown + 1.0
                    log("after-cooldown-still-full")
                    self.assertEqual(len(replace_calls), 2)
                    self.assertEqual(len(list(target.parent.glob("accounts.log.quota-*"))), 2)
                    self.assertEqual(storage_watch.snapshot()["full"]["count"], 6)

                # After the disk recovers and cooldown elapses, a poisoned inode heals cleanly without adding alerts.
                recovered_ino = target.stat().st_ino
                clock[0] = 1000.0 + 2 * cooldown + 2.0
                only_old = lambda ino, c=code, t=text: OSError(c, t) if ino == recovered_ino else None
                with mock.patch.object(logs.time, "monotonic", side_effect=lambda: clock[0]), \
                        self._inject_inode_faults(target, fail_write=only_old if fail_on_write else None,
                                                  fail_close=None if fail_on_write else only_old):
                    log("healed-after-recovery")
                self.assertEqual(storage_watch.snapshot()["full"]["count"], 6)
                self.assertNotEqual(target.stat().st_ino, recovered_ino)
                self.assertEqual(self.lines(target), ["healed-after-recovery"])

    def test_concurrent_writes_on_same_poisoned_inode_heal_once_without_alert(self):
        storage_watch.reset()
        self.addCleanup(storage_watch.reset)
        target = Path(self.tmp.name) / "concurrent" / "accounts.log"
        log = line_log(target, max_bytes=1024 * 1024, keep=2, live=True)
        log("seed")
        poisoned_ino = target.stat().st_ino
        barrier = threading.Barrier(2)

        def close_fault(ino):
            if ino == poisoned_ino:
                barrier.wait(timeout=5)
                return OSError(errno.EDQUOT, "Disk quota exceeded")
            return None

        errors = []

        def worker(msg):
            try:
                log(msg)
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        with self._inject_inode_faults(target, fail_close=close_fault) as double_closes:
            threads = [threading.Thread(target=worker, args=(f"line-{i}",)) for i in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10)

        self.assertEqual(errors, [])
        self.assertEqual(double_closes, [])
        self.assertEqual(storage_watch.snapshot(), {})
        self.assertNotEqual(target.stat().st_ino, poisoned_ino)
        self.assertEqual(sorted(self.lines(target)), ["line-0", "line-1"])
        archives = list(target.parent.glob("accounts.log.quota-*"))
        self.assertEqual(len(archives), 1)
        self.assertEqual(archives[0].stat().st_ino, poisoned_ino)


class ClaimOnceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)

    def test_nfs_retransmit_eexist_for_same_inode_returns_true(self):
        real_link = os.link

        def link_then_eexist(src, dst):
            real_link(src, dst)
            raise FileExistsError("simulated NFS LINK RPC retransmission")

        with mock.patch("covey.core.state.os.link", side_effect=link_then_eexist):
            self.assertTrue(state.claim_once(self.folder, "retransmit", '{"ok":true}'))
        self.assertEqual((self.folder / "retransmit").read_text(encoding="utf-8"), '{"ok":true}')
        self.assertEqual(list(self.folder.glob("*.claim")), [])

    def test_eexist_for_different_file_or_stat_error_returns_false(self):
        self.assertTrue(state.claim_once(self.folder, "dup", '{"first":1}'))
        self.assertFalse(state.claim_once(self.folder, "dup", '{"second":2}'))
        self.assertEqual((self.folder / "dup").read_text(encoding="utf-8"), '{"first":1}')
        real_stat = os.stat
        target = self.folder / "dup"

        def fail_target_stat(path, *args, **kwargs):
            if os.fspath(path) == str(target):
                raise OSError("stale handle")
            return real_stat(path, *args, **kwargs)

        with mock.patch("covey.core.state.os.stat", side_effect=fail_target_stat):
            self.assertFalse(state.claim_once(self.folder, "dup", '{"third":3}'))


class DeferredPostWriteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)

    def test_post_write_hooks_run_after_shared_file_lock_and_carry_in_memory_record(self):
        from covey.core import file_cache, live_channel, locks, store as store_module
        from covey.core.jobs import upsert_job_record

        jobs_dir = self.state / "jobs"
        store = store_module.directory_store(jobs_dir)
        store.query()
        file_cache.enable()
        self.addCleanup(file_cache.reset)
        applied = []

        def on_local(folder, name, payload, mono):
            if isinstance(payload, dict):
                applied.append((folder, name, payload))
                store.apply(name, payload, origin="local")

        live_channel.serve_local(self.state, on_local)
        self.addCleanup(live_channel.reset)

        lock_states = {}
        real_fc_wrote = file_cache.wrote
        real_lc_wrote = live_channel.wrote
        real_note = store_module.note_change

        def wrap_fc(path, data):
            lock_states["file_cache"] = locks.holding_shared_file_lock()
            return real_fc_wrote(path, data)

        def wrap_lc(folder, name, data, **kwargs):
            lock_states["live_channel"] = locks.holding_shared_file_lock()
            return real_lc_wrote(folder, name, data, **kwargs)

        def wrap_note(folder, name):
            if Path(folder).name == "jobs":
                lock_states["note_change"] = locks.holding_shared_file_lock()
            return real_note(folder, name)

        with mock.patch.object(file_cache, "wrote", side_effect=wrap_fc), \
                mock.patch.object(live_channel, "wrote", side_effect=wrap_lc), \
                mock.patch.object(store_module, "note_change", side_effect=wrap_note), \
                mock.patch("covey.core.store.json.loads", side_effect=AssertionError("second json.loads")), \
                mock.patch("covey.core.live_channel.json.loads", side_effect=AssertionError("second json.loads")):
            written = upsert_job_record(self.state, "k1", topic_id="t1", chat_id="c1", job_id=1, status="running",
                                        tags=["a"])

        self.assertEqual(lock_states, {"file_cache": False, "live_channel": False, "note_change": False})
        self.assertTrue(store_module.flush_notes())  # Appended by this process's journal thread.
        self.assertEqual((jobs_dir / ".journal").read_text().splitlines(), ["k1.json"])
        self.assertEqual(len(applied), 1)
        written["tags"].append("mutated_after")
        self.assertEqual(store.records["k1.json"]["tags"], ["a"])

    def test_concurrent_locked_writes_never_leave_stale_bytes_in_file_cache(self):
        import threading
        import time
        from covey.core import file_cache, locks
        from covey.core.locks import shared_file_lock

        file_cache.enable()
        self.addCleanup(file_cache.reset)
        path = self.state / "jobs" / "counter.json"
        state.write_json(path, {"count": 0})
        with file_cache.reading():
            self.assertEqual(read_json(path)["count"], 0)

        real_wrote = file_cache.wrote
        held_states = []

        def jittered_wrote(target, data):
            if Path(target).name == "counter.json":
                held_states.append(locks.holding_shared_file_lock())
                time.sleep(0.001)
            return real_wrote(target, data)

        errors = []

        def worker():
            try:
                for _ in range(15):
                    with shared_file_lock(path):
                        cur = state.read_for_write(path)
                        cur["count"] = cur.get("count", 0) + 1
                        state.write_json(path, cur)
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        with mock.patch.object(file_cache, "wrote", side_effect=jittered_wrote):
            threads = [threading.Thread(target=worker) for _ in range(6)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(10)

        self.assertEqual(errors, [])
        self.assertTrue(held_states)
        self.assertTrue(all(held is False for held in held_states))
        self.assertEqual(read_json(path)["count"], 90)
        with file_cache.reading():
            self.assertEqual(read_json(path)["count"], 90)

    def test_update_question_carries_memory_dict_without_second_json_loads(self):
        from covey.core import live_channel, store as store_module

        qdir = self.state / "questions"
        qpath = qdir / "tok1.json"
        state.write_json(qpath, {"token": "tok1", "topic_id": "t1", "status": "pending"})
        store = store_module.directory_store(qdir)
        store.query()
        received = []
        live_channel.serve_local(self.state, lambda folder, name, payload, mono: (
            received.append(payload), store.apply(name, payload, origin="local")))
        self.addCleanup(live_channel.reset)

        import json as _json
        loads_count = 0
        real_loads = _json.loads

        def count_loads(*args, **kwargs):
            nonlocal loads_count
            loads_count += 1
            return real_loads(*args, **kwargs)

        with mock.patch("json.loads", side_effect=count_loads):
            store_module.update_question(qpath, lambda r: {**r, "status": "submitting"})

        self.assertEqual(len(received), 1)
        self.assertIsInstance(received[0], dict)
        self.assertEqual(received[0]["status"], "submitting")
        self.assertEqual(loads_count, 1)  # Only update_question's read; 0 second loads in live_channel/store.apply.


if __name__ == "__main__":
    unittest.main()
