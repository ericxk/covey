"""The 状态服务 (covey/state, docs/state-service.md): its frames, its database, its process as a real one (started, killed
with SIGKILL and started again, replaced by another, leaving with the reasons it writes down itself), its client (one
connection a thread, a timeout that ends the connection, no lock touched: a client in a sandbox connects) and
``covey state``.

Every service a test starts runs in a session of its own and is ended with its whole process group when the test ends;
the module fails when one is left (``leftover_check``)."""
from __future__ import annotations

import contextlib
import errno
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import signal
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from support import REPO
from support.processes import leftover_check
from support.state_service import Home, end_group

from covey.state import cli, client, db, fs, lease, place, recover, schema, server, version, wal_ship, wire

setUpModule, tearDownModule = leftover_check(timeout=5)


class WireTest(unittest.TestCase):
    def test_a_frame_goes_through_and_its_ends_are_told_apart(self):
        left, right = socket.socketpair()
        with left, right:
            wire.send(left, {"id": 1, "op": "ping", "args": {"文字": "好"}})
            self.assertEqual(wire.receive(right), {"id": 1, "op": "ping", "args": {"文字": "好"}})
            left.sendall(wire.HEADER.pack(10) + b"{}")
            left.shutdown(socket.SHUT_WR)
            with self.assertRaises(ConnectionError):
                wire.receive(right)
        left, right = socket.socketpair()
        with left, right:
            left.close()
            self.assertIsNone(wire.receive(right), "the end of a connection between frames is no error")

    def test_a_frame_over_the_limit_is_refused_unread_and_not_sent(self):
        left, right = socket.socketpair()
        with left, right:
            left.sendall(wire.HEADER.pack(wire.MAX_FRAME + 1))
            with self.assertRaises(wire.TooLarge):
                wire.receive(right)
            left.sendall(wire.HEADER.pack(2) + b"[]")
            with self.assertRaises(ValueError):
                wire.receive(right)
        with mock.patch.object(wire, "MAX_FRAME", 10), self.assertRaises(wire.TooLarge):
            wire.encode({"text": "x" * 20})

    def test_a_page_is_cut_by_rows_and_by_bytes_and_says_so(self):
        rows = [{"n": number} for number in range(10)]
        self.assertEqual(wire.page(rows, 3), (rows[:3], True))
        self.assertEqual(wire.page(rows), (rows, False))
        with mock.patch.object(wire, "PAGE_BYTES", 20):
            self.assertEqual(wire.page(rows), (rows[:2], True))
            big = [{"text": "x" * 100}, {"n": 1}]
            self.assertEqual(wire.page(big), (big[:1], True), "the first row always: alone it fits a frame or is too_large")


class PlaceTest(unittest.TestCase):
    def test_the_key_is_the_one_the_manager_names_the_manifest_by(self):
        from covey.core.process import service_key
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(place.service_key(tmp), service_key(Path(tmp)))

    def test_a_socket_path_longer_than_an_address_takes_is_refused(self):
        with self.assertRaises(ValueError):
            place.socket_path("/" + "d" * 80, "k" * 24)
        self.assertEqual(place.socket_path(None, "k"), Path(f"/tmp/covey-state-{os.getuid()}/state-k.sock"))

    def test_the_local_directory_is_this_users_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            made = place.private(Path(tmp) / "mine")
            self.assertEqual(stat.S_IMODE(made.stat().st_mode), 0o700)
            loose = Path(tmp) / "loose"
            loose.mkdir(mode=0o755)
            os.chmod(loose, 0o755)
            with self.assertRaises(ValueError):
                place.private(loose)
            (Path(tmp) / "link").symlink_to(made)
            with self.assertRaises(ValueError):
                place.private(Path(tmp) / "link")

    def test_one_instance_on_linux_by_an_abstract_socket_and_elsewhere_by_a_flock(self):
        with tempfile.TemporaryDirectory() as tmp:
            key = place.service_key(tmp)
            first = place.instance_lock(key, Path(tmp), 0)
            try:
                self.assertIsNotNone(first)
                self.assertIsNone(place.instance_lock(key, Path(tmp), 0.1))
                self.assertEqual(list(Path(tmp).iterdir()), [], "an abstract socket leaves no file")
            finally:
                first.close()
            with mock.patch.object(place.sys, "platform", "darwin"):
                first = place.instance_lock(key, Path(tmp), 0)
                try:
                    self.assertIsNone(place.instance_lock(key, Path(tmp), 0.1))
                    self.assertTrue((Path(tmp) / f"state-{key}.instance").is_file())
                finally:
                    first.close()
                again = place.instance_lock(key, Path(tmp), 0)
                self.assertIsNotNone(again, "the flock goes with the file's close")
                again.close()

    def test_a_file_written_whole_and_marks_that_cannot_be_read_are_said(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            place.folder(state).mkdir(parents=True)
            place.save(place.folder(state) / place.STOPPED, {"at": 1})
            self.assertEqual(stat.S_IMODE((place.folder(state) / place.STOPPED).stat().st_mode), 0o600)
            (place.folder(state) / place.CORRUPT).write_text("{cut", encoding="utf-8")
            marks = place.marks(state, tmp)
            self.assertEqual(marks["stopped"], {"at": 1})
            self.assertIn("unreadable", marks["corrupt"])
            self.assertEqual(marks["exits"], [])
            self.assertEqual(sorted(path.name for path in place.folder(state).iterdir()), [place.CORRUPT, place.STOPPED])


class DatabaseTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)

    def open(self, **kwargs) -> db.Database:
        database = db.open_database(self.folder, **kwargs)
        self.addCleanup(database.conn.close)
        return database

    def test_it_is_opened_exclusive_in_wal_with_full_sync_and_counts_its_starts(self):
        database = self.open()
        pragma = lambda name: database.conn.execute(f"PRAGMA {name}").fetchone()[0]  # noqa: E731
        self.assertEqual((pragma("locking_mode"), pragma("journal_mode"), pragma("synchronous"),
                          pragma("wal_autocheckpoint")), ("exclusive", "wal", 2, 0))
        self.assertFalse(Path(f"{database.path}-shm").exists(), "the WAL's index stays in memory: no -shm on the disk")
        self.assertEqual((database.epoch, database.meta["schema_version"]), (1, str(version.SCHEMA_VERSION)))
        generation = database.generation
        database.close()
        again = self.open()
        self.assertEqual((again.epoch, again.generation), (2, generation))

    def test_a_second_connection_finds_it_locked(self):
        self.open()
        other = sqlite3.connect(str(self.folder / place.DATABASE), timeout=0)
        self.addCleanup(other.close)
        with self.assertRaises(sqlite3.OperationalError) as caught:
            other.execute("SELECT * FROM meta").fetchall()
        self.assertEqual(db.kind_of(caught.exception), "locked")
        with self.assertRaises(db.Locked):
            db.open_database(self.folder, wait=0.2)

    def test_tables_newer_than_the_code_are_left_alone(self):
        conn = sqlite3.connect(str(self.folder / place.DATABASE))
        conn.execute("CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT NOT NULL)")
        conn.execute("INSERT INTO meta VALUES ('schema_version', '99'), ('epoch', '4')")
        conn.commit()
        conn.close()
        with self.assertRaises(db.Fatal) as caught:
            db.open_database(self.folder)
        self.assertEqual((caught.exception.kind, caught.exception.code), ("newer", 77))
        conn = sqlite3.connect(str(self.folder / place.DATABASE))
        self.addCleanup(conn.close)
        self.assertEqual(conn.execute("SELECT v FROM meta WHERE k = 'epoch'").fetchone(), ("4",))

    def test_a_damaged_file_is_fatal(self):
        (self.folder / place.DATABASE).write_bytes(b"not a database at all " * 300)
        with self.assertRaises(db.Fatal) as caught:
            db.open_database(self.folder)
        self.assertEqual((caught.exception.kind, caught.exception.code), ("corrupt", 76))

    def test_errors_are_told_apart_by_their_code_and_without_one_by_their_words(self):
        coded = sqlite3.OperationalError("whatever")
        coded.sqlite_errorcode = 10 | (13 << 8)  # SQLITE_IOERR_FSYNC: the primary code is the low byte.
        self.assertEqual(db.kind_of(coded), "lost")
        for message, kind in (("disk I/O error", "lost"), ("database disk image is malformed", "corrupt"),
                              ("database or disk is full", "full"), ("database is locked", "locked"),
                              ("no such table: x", None)):
            self.assertEqual(db.kind_of(sqlite3.OperationalError(message)), kind, message)
        self.assertEqual(db.kind_of(OSError(errno.ESTALE, "stale")), "lost")
        self.assertEqual(db.kind_of(OSError(errno.ENOSPC, "full")), "full")
        self.assertIsNone(db.fatal(OSError(errno.ENOENT, "gone")))
        self.assertEqual(db.fatal(OSError(errno.EIO, "io")).code, 75)

    def test_a_checkpoint_is_a_small_step_when_due_and_none_otherwise(self):
        database = self.open()
        self.assertIsNone(database.checkpoint(0), "the migration's writes wait for CHECKPOINT_SECONDS")
        with mock.patch.object(db, "CHECKPOINT_SECONDS", 0):
            self.assertEqual(database.checkpoint(0), "passive")
            self.assertIsNone(database.checkpoint(0), "nothing written since")
        database.wal_seen = db.TRUNCATE_BYTES
        with mock.patch.object(db, "TRUNCATE_BYTES", 0):
            self.assertEqual(database.checkpoint(db.TRUNCATE_IDLE), "truncate")
        self.assertEqual(database.sizes()["wal_bytes"], 0)
        # When PRAGMA wal_checkpoint reports busy != 0, dirty and wal_seen stay set for the next retry.
        database.dirty, database.wal_seen = True, db.TRUNCATE_BYTES + 1
        fake_conn = mock.Mock()
        fake_conn.execute.return_value.fetchone.return_value = (1, 10, 5)
        with mock.patch.object(database, "conn", fake_conn), mock.patch.object(database, "sizes", return_value={"wal_bytes": db.TRUNCATE_BYTES + 1}):
            self.assertEqual(database.checkpoint(db.TRUNCATE_IDLE), "truncate")
        self.assertTrue(database.dirty)
        self.assertGreaterEqual(database.wal_seen, db.TRUNCATE_BYTES)


class InProcess(unittest.TestCase):
    """A Service object on a real database, without its process: what it does on a failure and on its ticks."""

    def setUp(self):
        self.home = Home(self)
        self.home.folder.mkdir(mode=0o700)
        self.log = mock.Mock()
        self.log.path = self.home.folder / place.LOG
        self.service = server.Service(self.home.state, str(self.home.locks), self.log)
        self.service.database = db.open_database(self.home.folder)
        self.addCleanup(self.service.database.conn.close)

    def said(self) -> str:
        return "\n".join(str(call.args[0]) for call in self.log.call_args_list)

    def failing(self, exc: BaseException) -> server.Job:
        def run():
            raise exc
        job = server.Job(run)
        self.assertFalse(self.service.work(job))
        self.assertTrue(job.done.is_set() and self.service.stopping.is_set())
        return job

    def test_a_lost_lock_ends_it_with_75_written_down(self):
        job = self.failing(sqlite3.OperationalError("disk I/O error"))
        self.assertEqual(job.error[0], "internal")
        self.assertEqual(self.service.leave(self.service.code, self.service.why), 75)
        self.assertEqual([item["code"] for item in self.home.exits()], [75])
        self.assertFalse((self.home.folder / place.CORRUPT).exists())

    def test_a_damaged_database_leaves_its_mark_and_the_request_hears_corrupt(self):
        job = self.failing(sqlite3.DatabaseError("database disk image is malformed"))
        self.assertEqual(job.error[0], "corrupt")
        self.assertEqual(self.service.code, 76)
        record = place.load(self.home.folder / place.CORRUPT)
        self.assertIn("malformed", record["error"])
        self.assertEqual(record["epoch"], 1)

    def test_the_damaged_mark_goes_beside_the_exits_when_the_state_disk_takes_no_write(self):
        os.chmod(self.home.folder, 0o500)
        self.addCleanup(os.chmod, self.home.folder, 0o700)
        self.failing(sqlite3.DatabaseError("file is not a database"))
        self.assertFalse((self.home.folder / place.CORRUPT).exists())
        self.assertIn("not a database", place.load(place.corrupt_fallback(str(self.home.locks), self.home.key))["error"])
        self.assertIn("not a database", str(place.marks(self.home.state, str(self.home.locks))["corrupt"]))
        os.chmod(self.home.folder, 0o700)
        fresh = server.Service(self.home.state, str(self.home.locks), self.log)
        self.assertEqual(fresh.run(), 76, "no start past the mark in either place")

    def test_a_full_disk_ends_it_with_73_and_says_it_waits_for_room(self):
        self.failing(OSError(errno.ENOSPC, "No space left on device"))
        self.assertEqual(self.service.code, 73)
        self.assertIn("the disk is full", self.said())

    def test_an_error_of_a_request_alone_is_answered_and_it_goes_on(self):
        job = server.Job(lambda: {}["missing"])
        self.assertTrue(self.service.work(job))
        self.assertEqual(job.error[0], "internal")
        self.assertFalse(self.service.stopping.is_set())

    def test_a_tick_drains_it_once_stopped_or_once_its_state_directory_is_gone(self):
        self.service.tick()
        self.assertFalse(self.service.draining.is_set())
        place.save(self.home.folder / place.STOPPED, {"at": 1})
        self.service.tick()
        self.assertTrue(self.service.draining.is_set())
        self.assertIn("covey state stop", self.said())
        gone_away = server.Service(self.home.root / "removed", str(self.home.locks), self.log)
        gone_away.database = self.service.database
        gone_away.tick()
        self.assertTrue(gone_away.draining.is_set())

    def test_a_tick_reads_the_mode_again(self):
        self.service.mode = self.service.read_mode()
        self.assertEqual(self.service.mode_name, "file")
        place.save(self.home.folder / place.MODE, {"mode": "db", "flip_hold": False, "mode_epoch": 1})
        self.service.tick()
        self.assertEqual(self.service.mode_name, "db")
        (self.home.folder / place.MODE).write_text("[]", encoding="utf-8")
        self.service.tick()
        self.assertIsNone(self.service.mode_name, "one that cannot be read is reported as unknown")
        for code in (errno.EIO, errno.ESTALE):
            svc = server.Service(self.home.state, str(self.home.locks), self.log)
            svc.database = self.service.database
            with mock.patch.object(place, "load", side_effect=OSError(code, "disk io lost")):
                self.assertFalse(svc.work(None))
            self.assertEqual(svc.code, db.LOST)
            self.assertTrue(svc.stopping.is_set())

    def test_hello_and_drain_boundaries_in_process(self):
        self.assertIsNone(self.service.hello({"proto_min": True, "proto_max": 1}))
        self.assertIsNone(self.service.hello({"proto_min": 1, "proto_max": False}))
        self.service.drain("test")
        result, err = self.service.on_database("status", lambda: {"ok": 1})
        self.assertEqual((result, err), (None, ("busy", "the service is draining")))

    def test_real_log_with_full_disk_stderr_does_not_break_fail_corrupt_fallback_or_startup_exit(self):
        class FullStderr:
            def write(self, _text):
                raise OSError(errno.ENOSPC, "No space left on device")

            def flush(self):
                raise OSError(errno.ENOSPC, "No space left on device")

        real_log = server.Log(self.home.folder / place.LOG)
        svc = server.Service(self.home.state, str(self.home.locks), real_log)
        svc.database = self.service.database
        worker = threading.Thread(target=svc.database_loop, daemon=True)
        worker.start()

        def fail_enospc():
            raise OSError(errno.ENOSPC, "No space left on device")

        with mock.patch.object(sys, "stderr", FullStderr()):
            svc.jobs.put(server.Job(fail_enospc))
            worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertTrue(svc.closed.is_set())
        self.assertTrue(svc.stopping.is_set())
        self.assertEqual(svc.code, db.FULL)
        # Read-only state dir + ENOSPC stderr: mark_corrupt still writes local fallback without raising.
        os.chmod(self.home.folder, 0o500)
        self.addCleanup(os.chmod, self.home.folder, 0o700)
        with mock.patch.object(sys, "stderr", FullStderr()):
            svc.mark_corrupt("database disk image is malformed")
        fb = place.corrupt_fallback(str(self.home.locks), svc.key)
        self.assertTrue(fb.exists())
        os.unlink(fb)
        # run_held startup failure with read-only state dir + ENOSPC stderr still writes local corrupt fallback & exit.json.
        with mock.patch.object(db, "open_database", side_effect=db.Fatal("corrupt", "malformed")), \
                mock.patch.object(sys, "stderr", FullStderr()):
            code = server.Service(self.home.state, str(self.home.locks), real_log).run_held()
        self.assertEqual(code, db.CORRUPT)
        self.assertTrue(fb.exists())
        self.assertEqual([item["code"] for item in self.home.exits()], [db.CORRUPT])

    def test_requests_that_keep_coming_do_not_put_the_housekeeping_off(self):
        ticks = []
        with mock.patch.object(server, "TICK", 0.2), \
                mock.patch.object(self.service, "tick", side_effect=lambda: ticks.append(time.monotonic())):
            worker = threading.Thread(target=self.service.database_loop)
            worker.start()
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline:
                self.service.jobs.put(server.Job(lambda: time.sleep(0.01)))
                time.sleep(0.005)
            self.service.jobs.put(server.STOP)
            worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertGreaterEqual(len(ticks), 3)
        self.assertTrue(self.service.closed.is_set())

    def test_the_log_turns_over_past_its_size_keeping_three(self):
        script = ("import os, sys\nfrom pathlib import Path\nfrom covey.state import server\n"
                  "path = Path(sys.argv[1])\nfd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)\n"
                  "os.dup2(fd, 1); os.dup2(fd, 2)\nserver.LOG_BYTES = 200\nlog = server.Log(path)\n"
                  "for number in range(40): log('line %02d ' % number + 'x' * 20)\n")
        path = self.home.root / "rotating.log"
        done = subprocess.run([sys.executable, "-B", "-c", script, str(path)], cwd=REPO, capture_output=True, text=True,
                              timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(sorted(found.name for found in self.home.root.glob("rotating.log*")),
                         ["rotating.log", "rotating.log.1", "rotating.log.2", "rotating.log.3"])
        self.assertLess(path.stat().st_size, 200)
        self.assertIn("line 39", path.read_text(encoding="utf-8") + Path(f"{path}.1").read_text(encoding="utf-8"))


class ServiceTest(unittest.TestCase):
    """The service as a real process."""

    def setUp(self):
        self.home = Home(self)

    def test_it_answers_on_a_private_socket_after_a_handshake_and_writes_down_where_it_is(self):
        child = self.home.serve()
        answer = self.home.ping(child.pid)
        self.assertEqual((answer["service_version"], answer["epoch"], answer["mode"], answer["busy"]),
                         (version.SERVICE_VERSION, 1, "file", False))
        self.assertEqual(stat.S_IMODE(os.stat(self.home.socket).st_mode), 0o600)
        self.assertEqual(sorted(path.name for path in self.home.locks.iterdir()), [self.home.socket.name])
        self.assertEqual(place.load(self.home.folder / place.MODE), {"mode": "file", "flip_hold": False, "mode_epoch": 0})
        self.assertEqual(place.load(self.home.folder / place.META),
                         {"schema_version": version.SCHEMA_VERSION, "generation": answer["generation"]})
        self.assertEqual(place.load(self.home.folder / place.SERVICE)["socket"], str(self.home.socket))
        self.assertFalse((self.home.folder / f"{place.DATABASE}-shm").exists())
        with socket.socket(socket.AF_UNIX) as sock:
            sock.connect(str(self.home.socket))
            self.assertEqual(client.exchange(sock, 1, "status", {}, 5).code, "bad_request", "hello first")
            said = client.exchange(sock, 2, "hello", {"proto_min": 9, "proto_max": 9}, 5)
            self.assertEqual(said.code, "proto_unsupported")
            self.assertEqual(client.introduce(sock, "test", "", 5)["proto"], version.PROTO_MAX)
            self.assertEqual(client.exchange(sock, 3, "nonsense", {}, 5).code, "unknown_op")
            status = client.exchange(sock, 4, "status", {}, 5).result
            self.assertEqual(status["lock_root"], str(self.home.locks))
            self.assertIn({"k": "epoch", "v": "1"}, status["meta"])
            sock.sendall(wire.HEADER.pack(wire.MAX_FRAME + 1))
            self.assertEqual(wire.receive(sock)["error"]["code"], "too_large")
            self.assertIsNone(wire.receive(sock), "a frame announced too large ends the connection")
        self.assertEqual(client.ping(self.home.socket)["pid"], child.pid, "and the service goes on")

    def test_the_mode_is_mode_json_s(self):
        self.home.folder.mkdir(mode=0o700)
        place.save(self.home.folder / place.MODE, {"mode": "db", "flip_hold": False, "mode_epoch": 3})
        child = self.home.serve()
        self.assertEqual(self.home.ping(child.pid)["mode"], "db")
        answer = client.request(self.home.socket, "status")
        self.assertEqual(answer["mode"], "db")

    def test_a_drained_service_leaves_its_socket_path_and_writes_no_exit(self):
        child = self.home.serve()
        self.home.ping(child.pid)
        self.assertEqual(client.request(self.home.socket, "drain", {"by": "a test"}), {"draining": True})
        self.assertEqual(child.wait(10), 0)
        self.assertTrue(self.home.socket.exists(), "the path is never removed: the next service may own it already")
        self.assertEqual(self.home.exits(), [])
        with self.assertRaises(client.Unreachable):
            client.ping(self.home.socket)
        self.assertIn("draining: asked by a test", self.home.log())

    def test_killed_with_sigkill_the_next_one_opens_the_same_database_and_counts_one_more_start(self):
        first = self.home.serve()
        before = self.home.ping(first.pid)
        os.killpg(first.pid, signal.SIGKILL)
        self.assertEqual(first.wait(10), -signal.SIGKILL)
        with self.assertRaises(client.Unreachable):
            client.ping(self.home.socket)
        second = self.home.serve()
        after = self.home.ping(second.pid)
        self.assertEqual((after["epoch"], after["generation"]), (before["epoch"] + 1, before["generation"]))
        client.request(self.home.socket, "drain")
        self.assertEqual(second.wait(10), 0)
        conn = sqlite3.connect(str(self.home.folder / place.DATABASE))
        self.addCleanup(conn.close)
        self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone(), ("ok",))

    def test_a_handover_keeps_a_socket_at_the_path_throughout(self):
        """The next service waits for the single instance, the old one drains and lets it go, the next one opens the
        database and renames its socket over the path: a client finds one or the other, never no file."""
        first = self.home.serve()
        before = self.home.ping(first.pid)
        missing, watching = [], threading.Event()

        def watch():
            while not watching.is_set():
                if not self.home.socket.exists():
                    missing.append(time.monotonic())
                time.sleep(0.002)

        watcher = threading.Thread(target=watch)
        watcher.start()
        try:
            second = self.home.serve()
            time.sleep(0.3)  # Waiting for the single instance by now.
            client.request(self.home.socket, "drain", {"by": "the next one"})
            after = self.home.ping(second.pid)
        finally:
            watching.set()
            watcher.join()
        self.assertEqual(first.wait(10), 0)
        self.assertEqual(missing, [])
        self.assertEqual((after["epoch"], after["generation"]), (2, before["generation"]))
        self.assertEqual(self.home.exits(), [])

    def test_a_damaged_database_ends_it_with_76_written_down_and_it_is_not_started_again(self):
        self.home.folder.mkdir(mode=0o700)
        (self.home.folder / place.DATABASE).write_bytes(b"not a database at all " * 300)
        self.assertEqual(self.home.serve().wait(10), 76)
        self.assertIn("not a database", place.load(self.home.folder / place.CORRUPT)["error"])
        self.assertEqual([item["code"] for item in self.home.exits()], [76])
        self.assertEqual(self.home.serve().wait(10), 76)
        self.assertIn("not started: its database was found damaged", self.home.log())

    def test_newer_tables_end_it_with_77_written_down(self):
        self.home.folder.mkdir(mode=0o700)
        conn = sqlite3.connect(str(self.home.folder / place.DATABASE))
        conn.execute("CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT NOT NULL)")
        conn.execute("INSERT INTO meta VALUES ('schema_version', '99')")
        conn.commit()
        conn.close()
        self.assertEqual(self.home.serve().wait(10), 77)
        self.assertEqual([item["code"] for item in self.home.exits()], [77])
        self.assertFalse((self.home.folder / place.CORRUPT).exists())

    def test_a_stopped_service_is_not_started(self):
        self.home.folder.mkdir(mode=0o700)
        place.save(self.home.folder / place.STOPPED, {"at": 1})
        self.assertEqual(self.home.serve().wait(10), 0)
        self.assertFalse(self.home.socket.exists())
        self.assertEqual(self.home.exits(), [])

    def test_sigterm_while_holding_log_lock_does_not_deadlock_and_real_service_drains_on_sigterm(self):
        script = (
            "import os, signal, sys\nfrom pathlib import Path\nfrom covey.state import place, server\n"
            "state_dir, locks = Path(sys.argv[1]), sys.argv[2]\n"
            "folder = place.folder(state_dir); folder.mkdir(mode=0o700, exist_ok=True)\n"
            "log = server.Log(folder / place.LOG)\n"
            "svc = server.Service(state_dir, locks, log)\n"
            "signal.signal(signal.SIGTERM, svc.handle_signal)\n"
            "with log.lock:\n"
            "    os.kill(os.getpid(), signal.SIGTERM)\n"
            "assert svc.signaled == 'SIGTERM', svc.signaled\n"
            "print('OK')\n"
        )
        done = subprocess.run([sys.executable, "-B", "-c", script, str(self.home.state), str(self.home.locks)],
                              cwd=REPO, capture_output=True, text=True, timeout=10)
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "OK"), done.stderr)
        child = self.home.serve()
        self.home.ping(child.pid)
        os.kill(child.pid, signal.SIGTERM)
        self.assertEqual(child.wait(10), 0)
        self.assertIn("draining: SIGTERM", self.home.log())

    def test_drain_refuses_new_requests_on_open_connections_and_slow_close_still_hands_over(self):
        self.assertGreater(server.INSTANCE_WAIT, server.DRAIN_WAIT + 2)
        child = self.home.serve()
        self.home.ping(child.pid)
        with client.connect(self.home.socket, 5) as sock_b:
            client.introduce(sock_b, "probe-b", "", 5)
            self.assertEqual(client.request(self.home.socket, "drain", {"by": "probe-a"}), {"draining": True})
            try:
                ans = client.exchange(sock_b, 99, "status", {}, 5)
            except client.Unreachable:
                pass  # Listener/client loop already closed the connection immediately on wake.
            else:
                self.assertFalse(ans.ok)
                self.assertEqual(ans.code, "busy")
        self.assertEqual(child.wait(10), 0)
        # Slow close (6s, past the old 5s INSTANCE_WAIT) during handover: new service waits up to INSTANCE_WAIT (15s).
        slow_script = (
            "import sys, time\nfrom pathlib import Path\nfrom covey.state import db, server\n"
            "orig_close = db.Database.close\n"
            "def slow_close(self):\n"
            "    time.sleep(6.0)\n"
            "    orig_close(self)\n"
            "db.Database.close = slow_close\n"
            "sys.exit(server.serve(Path(sys.argv[1]), sys.argv[2]))\n"
        )
        self.home.folder.mkdir(mode=0o700, exist_ok=True)
        with open(self.home.folder / place.LOG, "ab") as log_file:
            first = subprocess.Popen([sys.executable, "-B", "-c", slow_script, str(self.home.state),
                                      str(self.home.locks)], cwd=REPO, stdin=subprocess.DEVNULL,
                                     stdout=log_file, stderr=log_file, start_new_session=True)
        self.addCleanup(end_group, first.pid, first)
        first_info = self.home.ping(first.pid)
        client.request(self.home.socket, "drain", {"by": "slow-handover"})
        second = self.home.serve()
        after = self.home.ping(second.pid, wait=25)
        self.assertEqual(first.wait(15), 0)
        self.assertEqual((after["epoch"], after["generation"]), (first_info["epoch"] + 1, first_info["generation"]))


class FakeService:
    """A socket that says hello, then answers each other request with the next of ``answers`` (None: no answer, the
    connection kept open), then ``{"ok": true}``; it counts its connections."""

    def __init__(self, path: Path, answers: list):
        self.answers, self.accepted, self.connections = list(answers), 0, []
        self.listener = socket.socket(socket.AF_UNIX)
        self.listener.bind(str(path))
        self.listener.listen(8)
        self.listener.settimeout(0.05)
        self.closing = threading.Event()
        self.threads = [threading.Thread(target=self.serve)]
        self.threads[0].start()

    def serve(self):
        while not self.closing.is_set():
            try:
                conn, _ = self.listener.accept()
            except TimeoutError:
                continue
            self.accepted += 1
            self.connections.append(conn)
            talker = threading.Thread(target=self.talk, args=(conn,))
            self.threads.append(talker)
            talker.start()

    def talk(self, conn):
        with contextlib.suppress(OSError, ValueError):
            while (request := wire.receive(conn)) is not None:
                if request["op"] == "hello":
                    wire.send(conn, {"id": request["id"], "ok": True, "result": {"proto": 1}, "epoch": 1})
                    continue
                answer = self.answers.pop(0) if self.answers else {"ok": True, "result": {}}
                if isinstance(answer, bytes):
                    conn.sendall(answer)
                elif answer is not None:
                    wire.send(conn, {"id": request["id"], "epoch": 1, **answer})

    def close(self):
        self.closing.set()
        self.threads[0].join()
        self.listener.close()
        for conn in self.connections:
            with contextlib.suppress(OSError):
                conn.shutdown(socket.SHUT_RDWR)
        for thread in self.threads:
            thread.join(5)
        for conn in self.connections:
            conn.close()


class ClientTest(unittest.TestCase):
    def setUp(self):
        self.home = Home(self)

    def fake(self, answers: list) -> FakeService:
        fake = FakeService(self.home.socket, answers)
        self.addCleanup(fake.close)
        return fake

    def test_a_timeout_ends_the_connection_and_the_next_request_opens_another(self):
        fake = self.fake([None, {"ok": True, "result": {"n": 2}}])
        talker = client.Client(self.home.socket, "test")
        self.addCleanup(talker.close)
        with self.assertRaises(client.Unreachable):
            talker.call("status", timeout=0.2)
        self.assertIsNone(talker.local.sock, "an answer arriving late is never read as the next one's")
        self.assertEqual(talker.call("status", timeout=2), {"n": 2})
        self.assertEqual(fake.accepted, 2)

    def test_each_thread_has_its_own_connection(self):
        fake = self.fake([])
        talker = client.Client(self.home.socket, "test")
        socks = []

        def ask():
            talker.call("status")
            socks.append(talker.local.sock)
            talker.close()

        threads = [threading.Thread(target=ask) for _ in range(3)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        self.assertEqual(len({id(sock) for sock in socks}), 3)
        self.assertEqual(fake.accepted, 3)

    def test_a_busy_service_is_asked_again_while_the_caller_waits_and_another_error_is_raised_at_once(self):
        self.fake([{"ok": False, "error": {"code": "busy", "message": "stopping"}}, {"ok": True, "result": {"n": 1}},
                   {"ok": False, "error": {"code": "not_found", "message": "none"}}])
        talker = client.Client(self.home.socket, "test")
        self.addCleanup(talker.close)
        self.assertEqual(talker.call("status", wait=2), {"n": 1})
        with self.assertRaises(client.Refused) as caught:
            talker.call("status", wait=2)
        self.assertEqual(caught.exception.code, "not_found")
        with self.assertRaises(client.Unreachable):
            client.Client(self.home.locks / "none.sock", "test").call("status", wait=0.2)

    def test_a_client_in_a_sandbox_connects_without_touching_a_lock(self):
        """In a Harness's sandbox the lock directory's parents show no owner and core/file_lock.py refuses it: the
        client only connects to the path it is given."""
        child = self.home.serve()
        self.home.ping(child.pid)
        refuse = mock.Mock(side_effect=AssertionError("a client touched a lock"))
        with mock.patch("covey.core.file_lock._open_root", refuse), mock.patch("fcntl.flock", refuse), \
                mock.patch("fcntl.lockf", refuse):
            talker = client.Client(self.home.socket, "sandbox")
            self.assertEqual(talker.call("status")["pid"], child.pid)
            talker.close()
            self.assertEqual(client.request(self.home.socket, "status")["pid"], child.pid)
        refuse.assert_not_called()
        self.assertFalse(talker.epoch_changed)
        self.assertIsNone(client.parse({"id": 1, "ok": True, "result": {}, "epoch": True}, 1).epoch)

    def test_too_large_fails_fast_without_retrying_and_keeps_healthy_connection_on_send(self):
        fake = self.fake([{"ok": True, "result": {"n": 1}}, {"ok": True, "result": {"n": 2}},
                          wire.HEADER.pack(wire.MAX_FRAME + 1), {"ok": True, "result": {"n": 3}}])
        talker = client.Client(self.home.socket, "test")
        self.addCleanup(talker.close)
        self.assertEqual(talker.call("status"), {"n": 1})
        sock_before = talker.local.sock
        with mock.patch.object(wire, "MAX_FRAME", 200):
            started = time.monotonic()
            with self.assertRaises(wire.TooLarge):
                talker.call("status", {"pad": "x" * 500}, wait=0.5)
            self.assertLess(time.monotonic() - started, 0.2, "TooLarge must not enter retry backoff")
        self.assertIs(talker.local.sock, sock_before, "oversized request fails before sending and keeps connection")
        self.assertEqual(talker.call("status"), {"n": 2})
        self.assertEqual(fake.accepted, 1)
        # Oversized response: fails fast with TooLarge AND closes the desynchronized socket.
        started = time.monotonic()
        with self.assertRaises(wire.TooLarge):
            talker.call("status", wait=0.5)
        self.assertLess(time.monotonic() - started, 0.2)
        self.assertIsNone(talker.local.sock, "oversized response leaves unread bytes so connection is closed")
        self.assertEqual(talker.call("status"), {"n": 3})
        self.assertEqual(fake.accepted, 2)

    def test_epoch_changed_is_isolated_per_thread(self):
        self.fake([{"ok": True, "result": {"n": 1}, "epoch": 1},
                   {"ok": True, "result": {"n": 2}, "epoch": 1},
                   {"ok": True, "result": {"n": 3}, "epoch": 2},
                   {"ok": True, "result": {"n": 4}, "epoch": 2},
                   {"ok": True, "result": {"n": 5}, "epoch": 2}])
        talker = client.Client(self.home.socket, "test")
        a_ready, b_ready, a_saw_two, b_done = (threading.Event() for _ in range(4))
        seen = {}

        def worker_a():
            try:
                talker.call("status")  # epoch 1
                a_ready.set()
                b_ready.wait(5)
                talker.call("status")  # epoch 2 -> epoch_changed True on A
                seen["a_before_b"] = (talker.epoch, talker.epoch_changed)
                a_saw_two.set()
                b_done.wait(5)
                seen["a_after_b"] = (talker.epoch, talker.epoch_changed)
            finally:
                talker.close()

        def worker_b():
            try:
                a_ready.wait(5)
                talker.call("status")  # epoch 1
                b_ready.set()
                a_saw_two.wait(5)
                talker.call("status")  # epoch 2 -> True on B
                talker.call("status")  # epoch 2 -> False on B
                seen["b_final"] = (talker.epoch, talker.epoch_changed)
                b_done.set()
            finally:
                talker.close()

        ta, tb = threading.Thread(target=worker_a), threading.Thread(target=worker_b)
        ta.start()
        tb.start()
        ta.join(10)
        tb.join(10)
        self.assertEqual(seen["a_before_b"], (2, True))
        self.assertEqual(seen["b_final"], (2, False))
        self.assertEqual(seen["a_after_b"], (2, True))


class CommandTest(unittest.TestCase):
    """``covey state start|status|stop`` on a real service."""

    def setUp(self):
        self.home = Home(self)

    def run_cli(self, *args: str, lock_root: bool = True) -> tuple[int, str]:
        out = io.StringIO()
        extra = ("--lock-root", str(self.home.locks)) if lock_root else ()
        with contextlib.redirect_stdout(out):
            code = cli.main([args[0], "--state-dir", str(self.home.state), *extra, *args[1:]])
        return code, out.getvalue()

    def test_start_status_stop_and_start_again(self):
        self.assertEqual(self.run_cli("status")[0], 1)
        code, out = self.run_cli("start")
        self.assertEqual(code, 0, out + self.home.log())
        self.assertIn("状态服务已拉起", out)
        self.assertEqual(self.run_cli("start")[1].strip(), f"状态服务已在运行（socket {self.home.socket}）")
        code, out = self.run_cli("status", "--json", lock_root=False)  # By the lock directory service.json names.
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["status"]["epoch"], 1)
        code, out = self.run_cli("stop")
        self.assertEqual(code, 0, out)
        self.assertTrue((self.home.folder / place.STOPPED).exists())
        code, out = self.run_cli("status")
        self.assertEqual(code, 1)
        self.assertIn("已用 covey state stop 停用", out)
        code, out = self.run_cli("start")
        self.assertEqual(code, 0, out)
        self.assertFalse((self.home.folder / place.STOPPED).exists())
        self.assertEqual(client.ping(self.home.socket)["epoch"], 2)
        self.assertEqual(self.run_cli("stop")[0], 0)

    def test_start_refuses_a_damaged_database_and_status_says_the_last_exits(self):
        self.home.folder.mkdir(mode=0o700)
        (self.home.folder / place.DATABASE).write_bytes(b"not a database at all " * 300)
        code, out = self.run_cli("start")
        self.assertEqual(code, 1)
        self.assertIn("没拉起来（退出码 76）", out)
        code, out = self.run_cli("start")
        self.assertEqual(code, 1)
        self.assertIn("库损坏过，不拉起", out)
        code, out = self.run_cli("status", "--json")
        report = json.loads(out)
        self.assertEqual((code, report["running"], [item["code"] for item in report["exits"]]), (1, False, [76]))
        self.assertIn("not a database", report["corrupt"]["error"])


if __name__ == "__main__":
    unittest.main()


class SchemaAndPureFunctionsTest(unittest.TestCase):
    """23+1 schema DDL, summary projection whitelist, 5 frozen pure decision functions and wire/cursor primitives."""

    def test_schema_creates_24_tables_41_indexes_and_partial_unique_channel_bindings(self):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        for sql in (*schema.SCHEMA_V1_DDL, *schema.SCHEMA_V2_DDL):
            conn.execute(sql)
        tables = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        ]
        indexes = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        ]
        unique_indexes = sorted(
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND sql LIKE 'CREATE UNIQUE%'"
            ).fetchall()
        )
        self.assertEqual(len(tables), 24)
        self.assertEqual(set(tables), set(schema.TABLES))
        self.assertEqual(len(indexes), 41)
        self.assertEqual(unique_indexes, ["idx_cb_entity_msg", "idx_memories_short_code", "idx_topics_number"])
        self.assertEqual(conn.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
        # Pre-send browse-cards carry empty message_id and must not collide; non-empty duplicates still fail.
        for _ in range(2):
            conn.execute(
                "INSERT INTO channel_bindings(channel_id, binding_kind, entity_type, entity_id, message_id) "
                "VALUES ('feishu', 'browse_card', 'topic', 't1', '')"
            )
        conn.execute(
            "INSERT INTO channel_bindings(channel_id, binding_kind, entity_type, entity_id, message_id) "
            "VALUES ('feishu', 'browse_card', 'topic', 't1', 'om_1')"
        )
        with self.assertRaises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO channel_bindings(channel_id, binding_kind, entity_type, entity_id, message_id) "
                "VALUES ('feishu', 'browse_card', 'topic', 't1', 'om_1')"
            )

    def test_summary_projection_preserves_provenance_keys_and_wire_codes_include_cursor_and_generation(self):
        self.assertIn("cursor_expired", wire.CODES)
        self.assertIn("generation_changed", wire.CODES)
        q_row = {
            "token": "q1",
            "topic_id": "t1",
            "status": "pending",
            "questions_json": "[huge]",
            "payload_json": json.dumps(
                {"summary": "why", "source_topics": ["t0"], "auto_linked": True, "heavy": "x" * 500}
            ),
        }
        summary = schema.project_row("questions", q_row, columns="summary")
        self.assertNotIn("questions_json", summary)
        self.assertEqual(json.loads(summary["payload_json"]), {"summary": "why", "source_topics": ["t0"], "auto_linked": True})
        self.assertEqual(schema.project_row("questions", q_row, columns="full")["questions_json"], "[huge]")

        cp_row = {
            "job_key": "k1",
            "topic_id": "t1",
            "phase": "p",
            "payload_json": json.dumps(
                {"summary": "bg", "source_topics": ["t2"], "source_topics_auto": ["t3"], "extra": 1}
            ),
        }
        cp_summary = schema.project_row("checkpoints", cp_row, columns="summary")
        self.assertEqual(
            json.loads(cp_summary["payload_json"]),
            {"summary": "bg", "source_topics": ["t2"], "source_topics_auto": ["t3"]},
        )

    def test_five_frozen_pure_decision_functions(self):
        # 1. lease.decide_takeover
        me = lease.OwnerIdentity("boot-a", "pid:[1]", "net:[1]", 100, 500, "host-a", "svc-me")
        dead_same = lease.ClaimInfo(1, None, True, "boot-a", "pid:[1]", "net:[1]", 99, 400, "svc-old", holder_alive=False)
        live_same = lease.ClaimInfo(1, None, True, "boot-a", "pid:[1]", "net:[1]", 99, 400, "svc-old", holder_alive=True)
        diff_pidns = lease.ClaimInfo(1, None, True, "boot-a", "pid:[2]", "net:[1]", 99, 400, "svc-other", holder_alive=False)
        malformed = lease.ClaimInfo(1, None, False)
        hb_ok = lease.HeartbeatState(hb_seq=3, state="healthy", epoch=1, slot=1, read_error=False)
        hb_none = lease.HeartbeatState(hb_seq=None, state="", epoch=1, slot=None, read_error=False)
        hb_err = lease.HeartbeatState(hb_seq=3, state="healthy", epoch=1, slot=1, read_error=True)

        self.assertEqual(lease.decide_takeover(None, None, me, 0.0, 60.0), "takeover")
        self.assertEqual(lease.decide_takeover(dead_same, hb_ok, me, 0.0, 60.0), "takeover")
        self.assertEqual(lease.decide_takeover(live_same, hb_ok, me, 10.0, 60.0), "observe")
        self.assertEqual(lease.decide_takeover(diff_pidns, hb_ok, me, 10.0, 60.0), "observe")
        self.assertEqual(lease.decide_takeover(diff_pidns, hb_ok, me, 60.0, 60.0), "takeover")
        self.assertEqual(lease.decide_takeover(malformed, hb_none, me, 59.0, 60.0), "observe")
        self.assertEqual(lease.decide_takeover(malformed, hb_none, me, 60.0, 60.0), "takeover")
        self.assertEqual(lease.decide_takeover(diff_pidns, hb_err, me, 120.0, 60.0), "reset")

        # 2. lease.write_gate
        self.assertEqual(lease.write_gate(140.0, 100.0, 45.0, "healthy"), "allow")
        self.assertEqual(lease.write_gate(144.9, 100.0, 45.0, "degraded_quota"), "allow")
        self.assertEqual(lease.write_gate(145.0, 100.0, 45.0, "healthy"), "enter_ro")
        self.assertEqual(lease.write_gate(145.0, 100.0, 45.0, "degraded_io"), "enter_ro")
        self.assertEqual(lease.write_gate(101.0, 100.0, 45.0, "degraded_ro"), "reject_degraded_ro")
        self.assertEqual(lease.write_gate(101.0, 100.0, 45.0, "unclaimed_ro"), "reject_unclaimed_ro")
        self.assertEqual(lease.write_gate(101.0, 100.0, 45.0, "fenced"), "fenced")
        self.assertEqual(lease.write_gate(101.0, 100.0, 45.0, "observing"), "reject_not_ready")

        # 3. wal_ship.decide_checkpoint
        self.assertEqual(wal_ship.decide_checkpoint(100, 100, wal_ship.TRUNCATE_BYTES, 0.0, True), "none")
        self.assertEqual(wal_ship.decide_checkpoint(99, 100, wal_ship.TRUNCATE_BYTES, 120.0, False), "none")
        self.assertEqual(wal_ship.decide_checkpoint(0, 0, 0, 120.0, False), "none")
        self.assertEqual(wal_ship.decide_checkpoint(100, 100, 4096, 1.0, False), "none")
        self.assertEqual(wal_ship.decide_checkpoint(100, 100, wal_ship.TRUNCATE_BYTES, 0.0, False), "truncate")
        self.assertEqual(wal_ship.decide_checkpoint(100, 100, 4096, wal_ship.TRUNCATE_IDLE, False), "truncate")

        # 4. recover.pick_authority
        good2 = {
            "epoch": 2,
            "generation": "g2",
            "base_snapshot": {"path": "ep-00000002/snapshots/s.sqlite.gz"},
            "wal_segments": [],
            "inherited_wal_segments": [],
        }
        good1 = {
            "epoch": 1,
            "generation": "g1",
            "base_snapshot": {"path": "ep-00000001/snapshots/s.sqlite.gz"},
            "wal_segments": [],
            "inherited_wal_segments": [],
        }
        bad3 = {"epoch": 3, "generation": "g3", "base_snapshot": None}
        self.assertEqual(recover.pick_authority([3, 2, 1], {3: bad3, 2: good2, 1: good1}), (2, good2))
        self.assertEqual(recover.pick_authority([3], {3: bad3}), (None, None))

        # 5. db.check_cursor
        self.assertEqual(db.check_cursor("g1", "g1", 0, 1), "ok")
        self.assertEqual(db.check_cursor("g1", "g1", 99, 100), "ok")
        self.assertEqual(db.check_cursor("g1", "g1", 98, 100), "cursor_expired")
        self.assertEqual(db.check_cursor("g0", "g1", 100, 100), "generation_changed")

    def test_tiered_pragmas_no_ckpt_on_close_change_cond_and_cli_adaptive_wait(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            database = db.open_database(folder, tiered=True)
            pragma = lambda name: database.conn.execute(f"PRAGMA {name}").fetchone()[0]  # noqa: E731
            self.assertEqual(
                (pragma("locking_mode"), pragma("journal_mode"), pragma("synchronous"), pragma("wal_autocheckpoint"),
                 pragma("mmap_size")),
                ("exclusive", "wal", 1, 0, 0),
            )
            self.assertGreaterEqual(pragma("cache_size"), -128 * 1024)
            database.conn.execute("BEGIN IMMEDIATE")
            database.append_change("kv_settings", "core:k", "upsert", 1, 0)
            database.conn.execute("COMMIT")
            wal_path = Path(f"{database.path}-wal")
            self.assertGreater(wal_path.stat().st_size, 0)
            database.close()
            if hasattr(sqlite3, "SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE"):
                self.assertTrue(wal_path.exists() and wal_path.stat().st_size > 0, "NO_CKPT_ON_CLOSE preserves WAL")

        # Verify change_cond notifies waiting subscriber on commit and changes.since validates cursors.
        home = Home(self)
        home.folder.mkdir(mode=0o700)
        log = mock.Mock()
        log.path = home.folder / place.LOG
        svc = server.Service(home.state, str(home.locks), log, tiered=False)
        svc.database = db.open_database(home.folder)
        self.addCleanup(svc.database.conn.close)
        woken = []

        def waiter():
            with svc.change_cond:
                svc.change_cond.wait_for(lambda: svc.last_change_seq >= 1, timeout=2.0)
                woken.append(svc.last_change_seq)

        t = threading.Thread(target=waiter)
        t.start()
        time.sleep(0.05)
        put = svc.op_kv_put({"namespace": "core", "key": "a", "value": {"x": 1}})
        t.join(2.0)
        self.assertEqual(woken, [put["seq"]])
        since = svc.op_changes_since({"generation": svc.database.generation, "after_seq": 0})
        self.assertEqual(len(since["rows"]), 1)
        with self.assertRaises(server.RpcError) as wrong_gen:
            svc.op_changes_since({"generation": "other-gen", "after_seq": 0})
        self.assertEqual(wrong_gen.exception.code, "generation_changed")
        svc.database.meta["min_changes_seq"] = "10"
        with self.assertRaises(server.RpcError) as expired:
            svc.op_changes_since({"generation": svc.database.generation, "after_seq": 5})
        self.assertEqual(expired.exception.code, "cursor_expired")

        # Verify cli.resolve_dirs uses pure stdlib place.default_local_dirs without local_paths.
        local_dir, log_dir = cli.resolve_dirs(home.state)
        self.assertEqual((local_dir, log_dir), (home.folder, home.folder))

        # Verify channel.reserve_card_seq, backup.create and volatile unclean WAL validation.
        seq1 = svc.op_reserve_card_seq({"channel_id": "feishu", "card_id": "c1", "field": "seq"})
        seq2 = svc.op_reserve_card_seq({"channel_id": "feishu", "card_id": "c1", "field": "config_seq"})
        self.assertEqual((seq1["seq"], seq1["config_seq"]), (1, 0))
        self.assertEqual((seq2["seq"], seq2["config_seq"]), (1, 1))
        backup_dest = home.root / "backup.sqlite"
        binfo = svc.op_backup_create({"dest": str(backup_dest)})
        self.assertTrue(backup_dest.is_file())
        self.assertTrue(wal_ship.verify_sqlite_integrity(backup_dest))
        self.assertEqual(binfo["sha256"], wal_ship.sha256_file(backup_dest))

        # Volatile unclean restart rejects corrupted -wal bytes.
        bad_wal_db = home.root / "volatile.sqlite"
        bad_wal_db.write_bytes(backup_dest.read_bytes())
        Path(f"{bad_wal_db}-wal").write_bytes(b"corrupt-wal-header" * 10)
        self.assertFalse(recover.validate_local_db(bad_wal_db, volatile=True, was_clean=False))

        # Verify cli.start widens wait window when ping reports observing/recovering before turning warm.
        pings = [
            {"warm": False, "recovering": True, "lease_state": "observing", "pid": 123},
            {"warm": True, "recovering": False, "lease_state": "healthy", "pid": 123},
        ]
        fake_child = mock.Mock(pid=123, poll=mock.Mock(return_value=None), wait=mock.Mock(return_value=0))
        with mock.patch.object(cli, "answering", return_value=False), \
                mock.patch.object(cli.subprocess, "Popen", return_value=fake_child), \
                mock.patch.object(cli.client, "ping", side_effect=pings), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.start(home.state, str(home.locks)), 0)


class TieredChaosTest(unittest.TestCase):
    """Seven chaos tests covering dual-slot lease fencing, chained WAL shipping, cold recovery and staged load."""

    def _make_tiered_env(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        state_dir = root / "nfs_state"
        local_dir = root / "local_db"
        log_dir = root / "local_log"
        locks = tempfile.TemporaryDirectory(prefix="covey-chaos-", dir="/dev/shm" if os.path.isdir("/dev/shm") else None)
        self.addCleanup(locks.cleanup)
        state_dir.mkdir(mode=0o700)
        local_dir.mkdir(mode=0o700)
        log_dir.mkdir(mode=0o700)
        return state_dir, local_dir, log_dir, Path(locks.name)

    def _start_tiered_service(self, state_dir: Path, local_dir: Path, log_dir: Path, locks: Path) -> tuple[server.Service, threading.Thread, list[str]]:
        logs: list[str] = []
        log = mock.Mock(side_effect=logs.append)
        log.path = log_dir / place.LOG
        log.tidy = mock.Mock()
        svc = server.Service(state_dir, str(locks), log, local_dir=local_dir, log_dir=log_dir, tiered=True)
        done: list[int] = []

        def run_svc():
            done.append(svc.run())

        thread = threading.Thread(target=run_svc, daemon=True)
        thread.start()

        def stop_svc():
            if thread.is_alive():
                svc.drain("test cleanup")
                thread.join(10)

        self.addCleanup(stop_svc)
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if svc.warm and svc.socket is not None:
                break
            if not thread.is_alive():
                self.fail(f"tiered service exited early (code={done}): {logs}")
            time.sleep(0.02)
        self.assertTrue(svc.warm, f"service did not warm up: {logs}")
        svc._done_codes = done
        return svc, thread, logs

    def test_chaos_1_quota_full_dual_slot_hb_stays_writable_and_catches_up(self):
        state_dir, local_dir, log_dir, locks = self._make_tiered_env()
        epochs = place.epochs_dir(state_dir)
        log = mock.Mock()
        mgr = lease.LeaseManager(epochs, lease.current_identity(), log, hb_interval=0.05)
        self.addCleanup(mgr.close)
        claimed, ep = mgr.observe_and_claim(threading.Event())
        self.assertTrue(claimed)
        self.assertEqual(ep, 1)

        # Dual slots are preallocated as real 4096-byte files; in-place pwrite preserves both inodes.
        slot0, slot1 = lease.hb_slot_paths(epochs, ep)
        self.assertEqual((slot0.stat().st_size, slot1.stat().st_size), (4096, 4096))
        inodes_before = (slot0.stat().st_ino, slot1.stat().st_ino)

        outcome = recover.recover_network_db(state_dir, local_dir, str(locks), place.service_key(state_dir), True, ep, log)
        self.addCleanup(outcome.database.close)
        shipper = wal_ship.WalShipper(local_dir, epochs, ep, outcome.database.generation, log, wal_cycle=outcome.wal_cycle)
        snap = shipper.take_snapshot(
            lambda: shipper.try_truncate_wal(outcome.database.conn, 0.0, force=True, pin_for_snapshot=True)
        )
        self.assertIsNotNone(snap)
        mgr.set_state("healthy")

        # Write under simulated EDQUOT on WAL segment creation while dual-slot pwrite heartbeats keep succeeding.
        outcome.database.conn.execute("BEGIN IMMEDIATE")
        outcome.database.conn.execute(
            "INSERT INTO kv_settings(namespace, key, value_json, schema_version, revision, updated_at) "
            "VALUES ('core', 'quota_k', '{\"v\":42}', 1, 1, 1.0)"
        )
        outcome.database.conn.execute("COMMIT")

        with mock.patch.object(place, "save_atomic_bytes", side_effect=OSError(errno.EDQUOT, "Disk quota exceeded")):
            self.assertEqual(shipper.ship_once(), "quota")
        mgr.set_state("degraded_quota")
        self.assertTrue(mgr.beat_once())
        self.assertTrue(mgr.beat_once())
        self.assertEqual((slot0.stat().st_ino, slot1.stat().st_ino), inodes_before, "in-place pwrite keeps inodes")
        self.assertGreaterEqual(lease.read_heartbeat(epochs, ep).hb_seq, 3)

        # Still writable while hb advances, and TRUNCATE stays locked while unshipped bytes remain.
        self.assertEqual(mgr.check_write_gate(), "allow")
        self.assertGreater(shipper.unshipped_bytes(), 0)
        truncated, _ = shipper.try_truncate_wal(outcome.database.conn, wal_ship.TRUNCATE_IDLE + 10.0)
        self.assertFalse(truncated, "must not TRUNCATE while unshipped WAL frames remain")

        # Quota lifts: WAL shipper catches up within capped retry window and cold recovery restores 100% of writes.
        self.assertEqual(shipper.ship_once(), "shipped")
        self.assertEqual(shipper.unshipped_bytes(), 0)
        self.assertTrue(shipper.flush_sync())
        mgr.set_state("healthy")

        cold_local = local_dir.parent / "cold_recover_1"
        cold = recover.recover_network_db(state_dir, cold_local, str(locks), place.service_key(state_dir), True, 2, log)
        self.addCleanup(cold.database.close)
        row = cold.database.conn.execute(
            "SELECT value_json FROM kv_settings WHERE namespace='core' AND key='quota_k'"
        ).fetchone()
        self.assertEqual(row, ('{"v":42}',))

    def test_chaos_2_hb_failure_45s_enters_ro_and_reclaim_collision_dumps_orphan_exits_78(self):
        state_dir, local_dir, log_dir, locks = self._make_tiered_env()
        svc, thread, _ = self._start_tiered_service(state_dir, local_dir, log_dir, locks)
        self.assertIsNotNone(svc.lease_mgr)

        # Initial write succeeds while lease renewal is fresh.
        res = client.request(svc.socket, "kv.put", {"namespace": "core", "key": "before_iso", "value": "ok"})
        self.assertEqual(res["revision"], 1)

        # Simulate 45s without successful heartbeat renewal -> pure-memory DB write_gate immediately enters degraded_ro.
        svc.lease_mgr.last_hb_lease_start_mono = time.monotonic() - (lease.ISOLATION_RO_SECONDS + 1.0)
        with self.assertRaises(client.Refused) as caught:
            client.request(svc.socket, "kv.put", {"namespace": "core", "key": "blocked", "value": "no"})
        self.assertEqual(caught.exception.code, "busy")
        self.assertIn("replica_isolated", caught.exception.message)
        self.assertEqual(svc.lease_state, "degraded_ro")
        # Reads remain served while in degraded_ro.
        got = client.request(svc.socket, "kv.get", {"namespace": "core", "key": "before_iso"})
        self.assertEqual(got["value"], "ok")

        # Sub-case A: leaving degraded_ro succeeds ONLY by atomically claiming ep-<E+1>.claim.
        prev_epoch = svc.lease_mgr.epoch
        self.assertEqual(svc.lease_mgr.try_reclaim_from_ro(), "reclaimed")
        self.assertEqual(svc.lease_mgr.epoch, prev_epoch + 1)
        self.assertTrue(lease.claim_path(place.epochs_dir(state_dir), prev_epoch + 1).is_file())
        svc.shipper.retarget_epoch(svc.lease_mgr.epoch, svc.database.generation)
        res2 = client.request(svc.socket, "kv.put", {"namespace": "core", "key": "after_reclaim", "value": "yes"})
        self.assertEqual(res2["revision"], 1)

        # Sub-case B: enter degraded_ro again while a peer legally took ep-<E+1>.claim -> EEXIST dumps orphan DB & exits 78.
        svc.lease_mgr.enter_read_only("simulated_partition")
        competitor = lease.OwnerIdentity("boot-other", "pid:[999]", "net:[999]", 77, 1, "peer", "svc-peer")
        self.assertTrue(lease.try_acquire_claim(place.epochs_dir(state_dir), svc.lease_mgr.epoch + 1, competitor))
        self.assertEqual(svc.lease_mgr.try_reclaim_from_ro(), "fenced")
        svc.jobs.put(server.Job(svc._handle_fenced_on_db_thread))
        thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(svc._done_codes, [db.FENCED])

        orphans = sorted((local_dir / place.ORPHANED).glob("ep-*.sqlite"))
        self.assertEqual(len(orphans), 1)
        conn = sqlite3.connect(str(orphans[0]))
        self.addCleanup(conn.close)
        self.assertEqual(conn.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
        self.assertEqual(
            conn.execute("SELECT value_json FROM kv_settings WHERE namespace='core' AND key='after_reclaim'").fetchone(),
            ('"yes"',),
        )
        changes_logs = sorted((local_dir / place.ORPHANED).glob("ep-*.changes.jsonl"))
        self.assertEqual(len(changes_logs), 1)
        self.assertIn("after_reclaim", changes_logs[0].read_text(encoding="utf-8"))
        exits = place.marks(state_dir, str(locks))["exits"]
        self.assertEqual([item["code"] for item in exits], [db.FENCED])

    def test_chaos_3_same_uts_diff_pid_ns_samestat_retry_and_malformed_claims(self):
        state_dir, _, _, _ = self._make_tiered_env()
        epochs = place.epochs_dir(state_dir)
        epochs.mkdir(mode=0o700, parents=True)

        # 3a: Same UTS host + boot_id + net_ns, DIFFERENT pid_ns -> never fast-kill live peer container.
        id_a = lease.OwnerIdentity("boot-shared", "pid:[100]", "net:[42]", 999999, 123, "shared-uts", "svc-a")
        id_b = lease.OwnerIdentity("boot-shared", "pid:[200]", "net:[42]", 10, 456, "shared-uts", "svc-b")
        self.assertTrue(lease.try_acquire_claim(epochs, 1, id_a))
        claim_a = lease.read_claim(lease.claim_path(epochs, 1), 1)
        self.assertFalse(lease.same_container(claim_a, id_b))
        self.assertEqual(lease.decide_takeover(claim_a, None, id_b, observed_mono=5.0, ttl=60.0), "observe")

        # 3b: NFS retransmission false EEXIST on os.link recognized via samestat BEFORE unlink(tmp).
        real_link = os.link

        def flaky_retransmit_link(src, dst):
            real_link(src, dst)
            raise FileExistsError(errno.EEXIST, "simulated NFS retry")

        with mock.patch.object(os, "link", side_effect=flaky_retransmit_link):
            self.assertTrue(lease.try_acquire_claim(epochs, 2, id_b))
        self.assertEqual(list(epochs.glob(".claim.*.tmp")), [], "no leftover temp claim file")
        # Real competitor inode collision still returns False.
        self.assertFalse(lease.try_acquire_claim(epochs, 2, id_a))

        # 3c: 0-byte and malformed .claim files are never deleted or modified; missing .hb uses None sentinel; CRC error resets.
        zero_claim = lease.claim_path(epochs, 3)
        bad_claim = lease.claim_path(epochs, 4)
        zero_claim.write_bytes(b"")
        bad_claim.write_text("{corrupt", encoding="utf-8")
        self.assertFalse(lease.read_claim(zero_claim, 3).valid)
        self.assertFalse(lease.read_claim(bad_claim, 4).valid)
        self.assertIsNone(lease.read_heartbeat(epochs, 4).hb_seq)
        # Corrupt heartbeat slot causes read_error=True -> decide_takeover returns "reset".
        slot0, _ = lease.hb_slot_paths(epochs, 4)
        slot0.write_bytes(b"\xff" * lease.HB_SLOT_SIZE)
        bad_hb = lease.read_heartbeat(epochs, 4)
        self.assertTrue(bad_hb.read_error)
        self.assertEqual(lease.decide_takeover(lease.read_claim(bad_claim, 4), bad_hb, id_b, 999.0, 60.0), "reset")
        slot0.unlink()

        mgr = lease.LeaseManager(epochs, id_b, mock.Mock(), ttl=0.05, observe_poll=0.01)
        self.addCleanup(mgr.close)
        claimed, ep = mgr.observe_and_claim(threading.Event())
        self.assertTrue(claimed)
        self.assertEqual(ep, 5)
        self.assertEqual(zero_claim.read_bytes(), b"", "0B claim must never be deleted or modified")
        self.assertEqual(bad_claim.read_text(encoding="utf-8"), "{corrupt", "malformed claim must never be deleted")

    def test_chaos_4_short_snapshot_pin_finally_and_shutdown_cancel_snapshot_rpo_zero(self):
        state_dir, local_dir, _, locks = self._make_tiered_env()
        epochs = place.epochs_dir(state_dir)
        log = mock.Mock()
        mgr = lease.LeaseManager(epochs, lease.current_identity(), log)
        self.addCleanup(mgr.close)
        claimed, ep = mgr.observe_and_claim(threading.Event())
        self.assertTrue(claimed)
        outcome = recover.recover_network_db(state_dir, local_dir, str(locks), place.service_key(state_dir), True, ep, log)
        self.addCleanup(outcome.database.close)
        shipper = wal_ship.WalShipper(local_dir, epochs, ep, outcome.database.generation, log, wal_cycle=outcome.wal_cycle)

        # 4a: Exception during local static copy MUST release snapshot_pin and snapshot_in_flight in finally.
        real_open = open

        def fail_on_snap_tmp(path, mode="r", *args, **kwargs):
            if str(path).endswith("snap.tmp.sqlite") and "w" in mode:
                raise OSError(errno.EIO, "copy failed")
            return real_open(path, mode, *args, **kwargs)

        with mock.patch("builtins.open", side_effect=fail_on_snap_tmp):
            with self.assertRaises(OSError):
                shipper.take_snapshot(
                    lambda: shipper.try_truncate_wal(outcome.database.conn, 0.0, force=True, pin_for_snapshot=True)
                )
        self.assertFalse(shipper.snapshot_pin, "snapshot_pin must release in finally on error")
        self.assertFalse(shipper.snapshot_in_flight, "snapshot_in_flight must clear in finally on error")

        # Normal snapshot releases snapshot_pin BEFORE integrity_check / gzip / NFS upload.
        pin_during_integrity = []
        orig_integrity = wal_ship.verify_sqlite_integrity

        def spy_integrity(path):
            pin_during_integrity.append(shipper.snapshot_pin)
            return orig_integrity(path)

        with mock.patch.object(wal_ship, "verify_sqlite_integrity", side_effect=spy_integrity):
            snap = shipper.take_snapshot(
                lambda: shipper.try_truncate_wal(outcome.database.conn, 0.0, force=True, pin_for_snapshot=True)
            )
        self.assertIsNotNone(snap)
        self.assertEqual(pin_during_integrity, [False], "snapshot_pin must be released before integrity_check/gzip/upload")
        self.assertTrue(lease.claim_path(epochs, ep).is_file(), "GC must never delete .claim files")

        # 4b: Graceful shutdown sets cancel_snapshot preempting slow snapshot and flushes WAL with RPO=0.
        outcome.database.conn.execute("BEGIN IMMEDIATE")
        outcome.database.conn.execute(
            "INSERT INTO kv_settings(namespace, key, value_json, schema_version, revision, updated_at) "
            "VALUES ('core', 'rpo_zero', '{\"saved\":true}', 1, 1, 1.0)"
        )
        outcome.database.conn.execute("COMMIT")

        entered_gzip = threading.Event()
        orig_gzip_write = gzip.GzipFile.write

        def slow_gzip_write(gz_self, data):
            entered_gzip.set()
            time.sleep(0.05)
            return orig_gzip_write(gz_self, data)

        snap_result: list = []
        with mock.patch.object(wal_ship, "SNAP_CHUNK_BYTES", 4096), \
                mock.patch.object(gzip.GzipFile, "write", slow_gzip_write):
            bg = threading.Thread(
                target=lambda: snap_result.append(
                    shipper.take_snapshot(
                        lambda: shipper.try_truncate_wal(outcome.database.conn, 0.0, force=True, pin_for_snapshot=True)
                    )
                )
            )
            bg.start()
            self.assertTrue(entered_gzip.wait(5.0))
            # Write one more transaction while snapshot is unpinned in gzip, then preempt via flush_sync!
            outcome.database.conn.execute("BEGIN IMMEDIATE")
            outcome.database.conn.execute(
                "INSERT INTO kv_settings(namespace, key, value_json, schema_version, revision, updated_at) "
                "VALUES ('core', 'tail_write', '{\"tail\":99}', 1, 1, 2.0)"
            )
            outcome.database.conn.execute("COMMIT")
            self.assertTrue(shipper.flush_sync(budget=wal_ship.FLUSH_BUDGET))
            bg.join(5.0)
            self.assertFalse(bg.is_alive())

        self.assertEqual(snap_result, [None], "in-flight snapshot must abort on cancel_snapshot")
        self.assertFalse((local_dir / "snap.tmp.sqlite").exists())
        self.assertFalse((local_dir / "snap.tmp.sqlite.gz").exists())
        manifest = place.load(lease.epoch_dir(epochs, ep) / "manifest.json")
        self.assertTrue(manifest["clean_shutdown"])

        cold_local = local_dir.parent / "cold_rpo"
        cold = recover.recover_network_db(state_dir, cold_local, str(locks), place.service_key(state_dir), True, 2, log)
        self.addCleanup(cold.database.close)
        rows = dict(cold.database.conn.execute("SELECT key, value_json FROM kv_settings WHERE namespace='core'").fetchall())
        self.assertEqual(rows["rpo_zero"], '{"saved":true}')
        self.assertEqual(rows["tail_write"], '{"tail":99}')
        self.assertEqual(cold.database.generation, outcome.database.generation, "clean_shutdown keeps generation")

    def test_chaos_5_two_tier_full_disk_cold_recovery_and_inherited_manifest(self):
        state_dir, local_dir, log_dir, locks = self._make_tiered_env()
        epochs = place.epochs_dir(state_dir)
        log = mock.Mock()

        # Epoch 1 creates baseline snapshot + 3 distinct WAL cycles (verifying close+unlink per-cycle replay).
        mgr1 = lease.LeaseManager(epochs, lease.current_identity("svc-1"), log)
        self.addCleanup(mgr1.close)
        self.assertEqual(mgr1.observe_and_claim(threading.Event()), (True, 1))
        out1 = recover.recover_network_db(state_dir, local_dir, str(locks), place.service_key(state_dir), True, 1, log)
        ship1 = wal_ship.WalShipper(local_dir, epochs, 1, out1.database.generation, log, wal_cycle=out1.wal_cycle)
        self.assertIsNotNone(
            ship1.take_snapshot(lambda: ship1.try_truncate_wal(out1.database.conn, 0.0, force=True, pin_for_snapshot=True))
        )
        for cycle_idx in (1, 2, 3):
            out1.database.conn.execute("BEGIN IMMEDIATE")
            out1.database.conn.execute(
                "INSERT INTO kv_settings(namespace, key, value_json, schema_version, revision, updated_at) "
                "VALUES ('core', ?, ?, 1, 1, ?)",
                (f"c{cycle_idx}", json.dumps({"cycle": cycle_idx}), float(cycle_idx)),
            )
            out1.database.conn.execute("COMMIT")
            self.assertEqual(ship1.ship_once(), "shipped")
            ok_trunc, _ = ship1.try_truncate_wal(out1.database.conn, 0.0, force=True)
            self.assertTrue(ok_trunc)
        self.assertTrue(ship1.flush_sync())
        out1.database.close()
        mgr1.close()

        # Tier-1 tight quota: Epoch 2 can claim ep-2 + .hb and write inherited manifest (no own snapshot yet),
        # stays writable, writes new data, drains gracefully -> Epoch 3 recovers BOTH ep-1 and ep-2 data (RPO=0).
        local2 = local_dir.parent / "local_ep2"
        mgr2 = lease.LeaseManager(epochs, lease.current_identity("svc-2"), log, ttl=0.05, observe_poll=0.01)
        self.addCleanup(mgr2.close)
        self.assertEqual(mgr2.observe_and_claim(threading.Event()), (True, 2))
        out2 = recover.recover_network_db(state_dir, local2, str(locks), place.service_key(state_dir), True, 2, log)
        ship2 = wal_ship.WalShipper(
            local2,
            epochs,
            2,
            out2.database.generation,
            log,
            wal_cycle=out2.wal_cycle,
            base_snapshot=out2.base_snapshot,
            inherited_wal_segments=list(out2.inherited_wal_segments),
            own_snapshot_published=False,
        )
        m2 = ship2.write_manifest(clean_shutdown=False)
        self.assertTrue(m2["base_snapshot"]["path"].startswith("ep-00000001/"))
        self.assertEqual(len(m2["inherited_wal_segments"]), 3)
        self.assertFalse(m2["own_snapshot_published"])
        out2.database.conn.execute("BEGIN IMMEDIATE")
        out2.database.conn.execute(
            "INSERT INTO kv_settings(namespace, key, value_json, schema_version, revision, updated_at) "
            "VALUES ('core', 'ep2_write', '{\"from\":2}', 1, 1, 4.0)"
        )
        out2.database.conn.execute("COMMIT")
        self.assertTrue(ship2.flush_sync())
        out2.database.close()
        mgr2.close()

        # Tier-2 thoroughly full disk: even ep-3.claim raises EDQUOT -> service starts in unclaimed_ro (reads ok, writes busy).
        local3 = local_dir.parent / "local_ep3"
        with mock.patch.object(lease, "LEASE_TTL", 0.05), \
                mock.patch.object(lease, "OBSERVE_POLL", 0.01), \
                mock.patch.object(lease, "try_acquire_claim", side_effect=OSError(errno.EDQUOT, "Disk quota exceeded")):
            svc3, _, _ = self._start_tiered_service(state_dir, local3, log_dir, locks)
            self.assertEqual(svc3.lease_state, "unclaimed_ro")
            self.assertEqual(client.request(svc3.socket, "kv.get", {"namespace": "core", "key": "c3"})["value"], {"cycle": 3})
            self.assertEqual(client.request(svc3.socket, "kv.get", {"namespace": "core", "key": "ep2_write"})["value"], {"from": 2})
            with self.assertRaises(client.Refused) as ro_err:
                client.request(svc3.socket, "kv.put", {"namespace": "core", "key": "blocked_ro", "value": 1})
            self.assertEqual(ro_err.exception.code, "busy")
            self.assertIn("replica_unclaimed_ro", ro_err.exception.message)

        # Quota clears: claiming from unclaimed_ro promotes service to writable healthy state.
        self.assertEqual(svc3.lease_mgr.try_reclaim_from_ro(), "claimed")
        svc3._promote_from_unclaimed_ro()
        self.assertEqual(svc3.lease_state, "healthy")
        wrote = client.request(svc3.socket, "kv.put", {"namespace": "core", "key": "after_promote", "value": "ok"})
        self.assertEqual(wrote["revision"], 1)

    def test_chaos_6_legacy_v1_adoption_interrupt_self_heal_wal_merge_and_meta_sync(self):
        state_dir, local_dir, _, locks = self._make_tiered_env()
        folder = place.folder(state_dir)
        folder.mkdir(mode=0o700, exist_ok=True)
        epochs = place.epochs_dir(state_dir)
        epochs.mkdir(mode=0o700, parents=True, exist_ok=True)
        log = mock.Mock()

        # Build a real v1 database with an uncheckpointed -wal carrying a committed meta key.
        legacy_db = folder / place.DATABASE
        conn = sqlite3.connect(str(legacy_db), timeout=0, isolation_level=None)
        no_ckpt = getattr(sqlite3, "SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE", None)
        if no_ckpt is not None and hasattr(conn, "setconfig"):
            conn.setconfig(no_ckpt, True)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA wal_autocheckpoint=0")
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT NOT NULL)")
        conn.execute("INSERT INTO meta VALUES ('schema_version', '1'), ('epoch', '5'), ('generation', 'legacy-gen-1')")
        conn.execute("COMMIT")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("INSERT INTO meta VALUES ('wal_only_key', 'from-legacy-wal')")
        conn.execute("COMMIT")
        self.assertGreater(Path(f"{legacy_db}-wal").stat().st_size, 0)
        conn.close()
        place.save(folder / place.META, {"schema_version": 1, "generation": "legacy-gen-1"})

        # Simulate interrupted previous adoption: ep-1.claim + corrupt/incomplete ep-1/manifest.json (no valid manifest).
        lease.try_acquire_claim(epochs, 1, lease.OwnerIdentity("b", "p", "n", 1, 1, "h", "dead-adopt"))
        ep1_dir = lease.epoch_dir(epochs, 1)
        ep1_dir.mkdir(mode=0o700, exist_ok=True)
        (ep1_dir / "manifest.json").write_text("{truncated", encoding="utf-8")

        # Start v2 adoption into ep-2 (never overwriting ep-1), merging -wal and upgrading to 24 tables.
        mgr = lease.LeaseManager(epochs, lease.current_identity("v2-adopt"), log, ttl=0.05, observe_poll=0.01)
        self.addCleanup(mgr.close)
        self.assertEqual(mgr.observe_and_claim(threading.Event()), (True, 2))
        outcome = recover.recover_network_db(state_dir, local_dir, str(locks), place.service_key(state_dir), True, 2, log)
        self.addCleanup(outcome.database.close)
        self.assertEqual(outcome.source, "legacy_v1")
        self.assertEqual(outcome.database.meta["schema_version"], str(version.SCHEMA_VERSION))
        self.assertEqual(outcome.database.meta["wal_only_key"], "from-legacy-wal")
        tables = [
            r[0]
            for r in outcome.database.conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        ]
        self.assertEqual(len(tables), 24)

        # Verify best-effort meta.json sync under EDQUOT does not crash/exit 73, then succeeds once quota clears.
        with mock.patch.object(place, "save", side_effect=OSError(errno.EDQUOT, "Disk quota exceeded")):
            self.assertFalse(recover.finalize_legacy_state(folder, outcome.database.generation, log))
        self.assertTrue(recover.finalize_legacy_state(folder, outcome.database.generation, log))
        self.assertEqual(place.load(folder / place.META)["schema_version"], version.SCHEMA_VERSION)
        self.assertFalse((folder / place.DATABASE).exists())
        self.assertTrue((folder / f"{place.DATABASE}.v1-archived").is_file())
        self.assertTrue((folder / f"{place.DATABASE}-wal.v1-archived").is_file())

        # Verify heal counter isolation (<lock_dir>/state-<key>.heal.json allows 2 per 10m, 3rd escalates).
        key = place.service_key(state_dir)
        self.assertEqual(recover.record_heal_attempt(str(locks), key, now=1000.0), (True, 1))
        self.assertEqual(recover.record_heal_attempt(str(locks), key, now=1010.0), (True, 2))
        self.assertEqual(recover.record_heal_attempt(str(locks), key, now=1020.0), (False, 3))
        self.assertTrue(place.heal_path(str(locks), key).is_file())
        self.assertFalse((folder / place.CORRUPT).exists(), "network local heal counter must not write NFS corrupt.json")

    def test_chaos_7_database_load_staged_atomic_swap_and_sync_baseline_snapshot(self):
        state_dir, local_dir, log_dir, locks = self._make_tiered_env()
        svc, _, _ = self._start_tiered_service(state_dir, local_dir, log_dir, locks)
        old_gen = svc.database.generation
        old_epoch = svc.database.epoch

        # Build a valid v2 staging database on the same filesystem as local_dir.
        def build_staging(name: str, corrupt: bool = False, schema_ver: int = version.SCHEMA_VERSION) -> tuple[Path, str]:
            path = local_dir / name
            if corrupt:
                path.write_bytes(b"corrupted staging payload" * 100)
                return path, wal_ship.sha256_file(path)
            c = sqlite3.connect(str(path), timeout=0, isolation_level=None)
            c.execute("PRAGMA journal_mode=WAL")
            for sql in (*schema.SCHEMA_V1_DDL, *schema.SCHEMA_V2_DDL):
                c.execute(sql)
            c.execute("BEGIN IMMEDIATE")
            c.executemany(
                "INSERT OR REPLACE INTO meta(k, v) VALUES (?, ?)",
                [("schema_version", str(schema_ver)), ("epoch", "1"), ("generation", "stage-gen"), ("min_changes_seq", "1")],
            )
            c.execute(
                "INSERT INTO kv_settings(namespace, key, value_json, schema_version, revision, updated_at) "
                "VALUES ('core', 'staged_item', '{\"imported\":true}', 1, 1, 10.0)"
            )
            # Pre-send browse-card placeholders with empty message_id must coexist cleanly.
            c.execute(
                "INSERT INTO channel_bindings(channel_id, binding_kind, entity_type, entity_id, message_id) "
                "VALUES ('feishu', 'browse_card', 'topic', 't1', ''), ('feishu', 'browse_card', 'topic', 't1', '')"
            )
            c.execute("COMMIT")
            c.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            c.close()
            for suffix in ("-wal", "-shm"):
                with contextlib.suppress(FileNotFoundError):
                    Path(f"{path}{suffix}").unlink()
            return path, wal_ship.sha256_file(path)

        staging, sha = build_staging("staging.sqlite")

        # Gate 1: refused without active flip_hold.
        with self.assertRaises(client.Refused) as no_hold:
            client.request(svc.socket, "database.load_staged", {"staging_path": str(staging), "expected_sha256": sha})
        self.assertEqual(no_hold.exception.code, "conflict")

        # Gate 2: refused with expired flip_hold.
        client.request(svc.socket, "mode.flip", {"flip_hold": {"holder_pid": os.getpid(), "expires_at": time.time() - 10}})
        with self.assertRaises(client.Refused) as exp_hold:
            client.request(svc.socket, "database.load_staged", {"staging_path": str(staging), "expected_sha256": sha})
        self.assertEqual(exp_hold.exception.code, "conflict")

        # Gate 3: refused when mode == 'db'.
        client.request(svc.socket, "mode.flip", {"to": "db", "flip_hold": {"holder_pid": os.getpid(), "expires_at": time.time() + 300}})
        with self.assertRaises(client.Refused) as wrong_mode:
            client.request(svc.socket, "database.load_staged", {"staging_path": str(staging), "expected_sha256": sha})
        self.assertEqual(wrong_mode.exception.code, "mode_changed")

        # Activate valid mode='file' + unexpired flip_hold.
        client.request(svc.socket, "mode.flip", {"to": "file", "flip_hold": {"holder_pid": os.getpid(), "expires_at": time.time() + 300}})

        # Gate 4: refused on SHA-256 mismatch, sidecar -wal, corrupt DB, wrong schema_version and degraded_ro.
        with self.assertRaises(client.Refused) as bad_sha:
            client.request(svc.socket, "database.load_staged", {"staging_path": str(staging), "expected_sha256": "0" * 64})
        self.assertEqual(bad_sha.exception.code, "conflict")

        Path(f"{staging}-wal").write_bytes(b"sidecar")
        with self.assertRaises(client.Refused) as has_wal:
            client.request(svc.socket, "database.load_staged", {"staging_path": str(staging), "expected_sha256": sha})
        self.assertEqual(has_wal.exception.code, "bad_request")
        Path(f"{staging}-wal").unlink()

        bad_db, bad_db_sha = build_staging("corrupt.sqlite", corrupt=True)
        with self.assertRaises(client.Refused) as corrupt_err:
            client.request(svc.socket, "database.load_staged", {"staging_path": str(bad_db), "expected_sha256": bad_db_sha})
        self.assertEqual(corrupt_err.exception.code, "corrupt")

        old_schema_db, old_schema_sha = build_staging("old_schema.sqlite", schema_ver=1)
        with self.assertRaises(client.Refused) as schema_err:
            client.request(svc.socket, "database.load_staged", {"staging_path": str(old_schema_db), "expected_sha256": old_schema_sha})
        self.assertEqual(schema_err.exception.code, "bad_request")

        # Gate 5: refused when staging_path lives on a different filesystem (e.g. /dev/shm tmpfs vs /var/tmp overlay).
        if os.path.isdir("/dev/shm") and os.stat("/dev/shm").st_dev != os.stat(local_dir).st_dev:
            other_fs = locks / "cross_fs.sqlite"
            other_fs.write_bytes(staging.read_bytes())
            with self.assertRaises(client.Refused) as xdev_err:
                client.request(svc.socket, "database.load_staged", {"staging_path": str(other_fs), "expected_sha256": sha})
            self.assertEqual(xdev_err.exception.code, "bad_request")
            other_fs.unlink()

        # Gate 6: refused while in degraded_ro isolation.
        svc.lease_mgr.enter_read_only("test_gate")
        with self.assertRaises(client.Refused) as ro_load:
            client.request(svc.socket, "database.load_staged", {"staging_path": str(staging), "expected_sha256": sha})
        self.assertEqual(ro_load.exception.code, "busy")
        self.assertEqual(svc.lease_mgr.try_reclaim_from_ro(), "reclaimed")
        svc.shipper.retarget_epoch(svc.lease_mgr.epoch, svc.database.generation)
        svc.lease_mgr.set_state("healthy")

        # Happy path: atomic swap, epoch+1, new generation, synchronous baseline snapshot into ep-<E>/manifest.json.
        loaded = client.request(svc.socket, "database.load_staged", {"staging_path": str(staging), "expected_sha256": sha})
        self.assertTrue(loaded["loaded"])
        self.assertEqual(loaded["epoch"], old_epoch + 1)
        self.assertNotEqual(loaded["generation"], old_gen)
        self.assertIsNotNone(loaded["snapshot"])
        self.assertFalse(staging.exists(), "staging file was atomically replaced into live covey.sqlite")

        # Live queries immediately serve staged data; old generation cursor returns generation_changed.
        got = client.request(svc.socket, "kv.get", {"namespace": "core", "key": "staged_item"})
        self.assertEqual(got["value"], {"imported": True})
        with self.assertRaises(client.Refused) as gen_err:
            client.request(svc.socket, "changes.since", {"generation": old_gen, "after_seq": 0})
        self.assertEqual(gen_err.exception.code, "generation_changed")

        # Cold recovery on a brand-new local directory restores 100% of staged rows from the synchronously published snapshot.
        fresh_local = local_dir.parent / "cold_after_staged"
        cold = recover.recover_network_db(state_dir, fresh_local, str(locks), place.service_key(state_dir), True, svc.lease_mgr.epoch + 1, mock.Mock())
        self.addCleanup(cold.database.close)
        self.assertEqual(
            cold.database.conn.execute("SELECT value_json FROM kv_settings WHERE namespace='core' AND key='staged_item'").fetchone(),
            ('{"imported":true}',),
        )
        self.assertEqual(
            cold.database.conn.execute("SELECT COUNT(*) FROM channel_bindings WHERE message_id = ''").fetchone(),
            (2,),
        )
