"""The 状态服务 (covey/state, docs/state-service.md): its frames, its database, its process as a real one (started, killed
with SIGKILL and started again, replaced by another, leaving with the reasons it writes down itself), its client (one
connection a thread, a timeout that ends the connection, no lock touched: a client in a sandbox connects) and
``covey state``.

Every service a test starts runs in a session of its own and is ended with its whole process group when the test ends;
the module fails when one is left (``leftover_check``)."""
from __future__ import annotations

import contextlib
import errno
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

from covey.state import cli, client, db, place, server, version, wire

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
