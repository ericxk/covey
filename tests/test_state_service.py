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
from support.state_service import end_group, local_home, local_temp_root

from covey.state import cli, client, db, lease, ops, place, recover, schema, server, version, wal_ship, wire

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

    def test_ensure_private_dir_tightens_tmp_owned_subdir_and_checks_parent_owner(self):
        # Under /tmp/<owned 0700 dir>/<owned 0755 dir>, allow_unsticky_parent applies ONLY to /tmp itself,
        # so the user-owned 0755 subdir is tightened to 0700 rather than rejected as a shared parent.
        tmp_td = tempfile.TemporaryDirectory(prefix="covey-priv-", dir="/tmp")
        self.addCleanup(tmp_td.cleanup)
        tmp_parent = Path(tmp_td.name)
        os.chmod(tmp_parent, 0o700)
        sub = tmp_parent / "existing_0755"
        sub.mkdir(mode=0o755)
        os.chmod(sub, 0o755)
        self.assertEqual(place.ensure_private_dir(sub, allow_unsticky_parent=True), sub)
        self.assertEqual(stat.S_IMODE(os.lstat(sub).st_mode), 0o700)

        # A deeper unsticky 0777 directory under /tmp must still be rejected even when allow_unsticky_parent=True.
        unsticky_sub = tmp_parent / "unsticky_0777"
        unsticky_sub.mkdir()
        os.chmod(unsticky_sub, 0o777)
        if (stat.S_IMODE(os.stat(unsticky_sub).st_mode) & 0o022) and not (os.stat(unsticky_sub).st_mode & stat.S_ISVTX):
            with self.assertRaises(ValueError):
                place.ensure_private_dir(unsticky_sub / "child", allow_unsticky_parent=True)

        # A parent owned by another non-root user must be rejected.
        orig_stat = os.stat
        fake_st = os.stat_result((stat.S_IFDIR | 0o755, 0, 0, 1, 99999, 0, 0, 0, 0, 0))
        with mock.patch.object(os, "stat", side_effect=lambda p, *a, **kw: fake_st if Path(p) == tmp_parent else orig_stat(p, *a, **kw)):
            with self.assertRaises(ValueError):
                place.ensure_private_dir(tmp_parent / "other_owner_child")

    def test_one_instance_on_linux_by_an_abstract_socket_and_elsewhere_by_a_flock(self):
        with tempfile.TemporaryDirectory(dir=local_temp_root()) as tmp:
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
        tmp = tempfile.TemporaryDirectory(dir=local_temp_root())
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
        self.home = local_home(self)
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

    def test_two_backups_to_one_place_at_once_both_finish(self):
        dest = self.home.folder.parent / "backups" / "state.sqlite"
        real_seal, started, second = db.seal_backup, [], []

        def seal(tmp, target):
            if not started:  # A second backup to the same place runs while the first one's copy waits to be sealed.
                started.append(tmp)
                second.append(self.service.op_backup_create({"dest": str(target)}))
            return real_seal(tmp, target)

        with mock.patch.object(db, "seal_backup", side_effect=seal):
            first = self.service.op_backup_create({"dest": str(dest)})
        self.assertEqual((first["path"], second[0]["path"]), (str(dest), str(dest)))
        # The first one sealed its own copy: not an empty database made where the second one's copy had been moved away.
        self.assertEqual((first["bytes"], first["sha256"]), (second[0]["bytes"], second[0]["sha256"]))
        with contextlib.closing(sqlite3.connect(str(dest))) as kept:
            self.assertTrue(kept.execute("SELECT count(*) FROM sqlite_master WHERE name = 'meta'").fetchone()[0])
        self.assertEqual([path.name for path in dest.parent.iterdir()], [dest.name], "no copy left beside it")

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
        self.home = local_home(self)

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
            self.assertEqual(client.introduce(sock, "test", "", 5)["proto"], version.CLIENT_PROTO)
            self.assertEqual(
                client.introduce(sock, "test", "", 5, proto_min=3, proto_max=3)["proto"],
                version.PROTO_MAX,
            )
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
        self.home = local_home(self)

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
        self.home = local_home(self)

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
        with tempfile.TemporaryDirectory(dir=local_temp_root()) as tmp:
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
        home = local_home(self)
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

        # Sub-case A: leaving degraded_ro claims ep-<E+1>.claim into non-writable recovering until manifest is written.
        prev_epoch = svc.lease_mgr.epoch
        self.assertEqual(svc.lease_mgr.try_reclaim_from_ro(), "reclaimed")
        self.assertEqual(svc.lease_mgr.epoch, prev_epoch + 1)
        self.assertEqual(svc.lease_state, "recovering")
        self.assertTrue(lease.claim_path(place.epochs_dir(state_dir), prev_epoch + 1).is_file())
        with self.assertRaises(client.Refused) as before_manifest:
            client.request(svc.socket, "kv.put", {"namespace": "core", "key": "too_early", "value": "no"})
        self.assertEqual(before_manifest.exception.code, "busy")
        self.assertTrue(svc.shipper.retarget_epoch(svc.lease_mgr.epoch, svc.database.generation))
        self.assertTrue(svc.lease_mgr.promote_writable(svc.lease_mgr.epoch, "catching_up"))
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

        def spy_integrity(path, *args, **kwargs):
            pin_during_integrity.append(shipper.snapshot_pin)
            return orig_integrity(path, *args, **kwargs)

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

    def test_unclaimed_ro_retry_observes_ttl_against_live_writer(self):
        state_dir, _, _, _ = self._make_tiered_env()
        epochs = place.epochs_dir(state_dir)
        epochs.mkdir(mode=0o700, parents=True)

        id_b = lease.OwnerIdentity("boot-B", "pid:[200]", "net:[200]", 500, 1000, "host-B", "svc-B")
        mgr_b = lease.LeaseManager(epochs, id_b, mock.Mock(), ttl=60.0, hb_interval=60.0)
        self.addCleanup(mgr_b.close)
        self.assertEqual(mgr_b.observe_and_claim(threading.Event()), (True, 1))
        self.assertTrue(mgr_b.promote_writable(1, "healthy"))
        self.assertTrue(mgr_b.beat_once())

        id_a = lease.OwnerIdentity("boot-A", "pid:[100]", "net:[100]", 400, 900, "host-A", "svc-A")
        mgr_a = lease.LeaseManager(epochs, id_a, mock.Mock(), ttl=0.1, hb_interval=60.0)
        self.addCleanup(mgr_a.close)
        mgr_a.lease_state = "unclaimed_ro"

        # First attempt starts observation window and must NOT split-brain against live writer B.
        self.assertEqual(mgr_a.try_reclaim_from_ro(), "retry")
        self.assertEqual(mgr_a.lease_state, "unclaimed_ro")
        self.assertEqual(mgr_a.check_write_gate(), "reject_unclaimed_ro")
        self.assertEqual(mgr_b.check_write_gate(), "allow")

        # While B keeps advancing hb_seq, A must keep resetting its observation window.
        time.sleep(0.06)
        self.assertTrue(mgr_b.beat_once())
        self.assertEqual(mgr_a.try_reclaim_from_ro(), "retry")
        self.assertEqual(mgr_a.epoch, 0)

        # Once B goes silent for full ttl, A legally takes over ep-2 into non-writable recovering.
        time.sleep(0.12)
        self.assertEqual(mgr_a.try_reclaim_from_ro(), "claimed")
        self.assertEqual(mgr_a.epoch, 2)
        self.assertEqual(mgr_a.lease_state, "recovering")

    def test_cas_prevents_overwriting_ro_states_to_writable(self):
        state_dir, _, _, _ = self._make_tiered_env()
        epochs = place.epochs_dir(state_dir)
        epochs.mkdir(mode=0o700, parents=True)
        mgr = lease.LeaseManager(epochs, lease.current_identity("svc-cas"), mock.Mock(), hb_interval=60.0)
        self.addCleanup(mgr.close)
        self.assertEqual(mgr.observe_and_claim(threading.Event()), (True, 1))
        self.assertTrue(mgr.promote_writable(1, "degraded_io"))

        # 45s unrenewed window pushes lease into degraded_ro.
        mgr.last_hb_lease_start_mono = time.monotonic() - (lease.ISOLATION_RO_SECONDS + 5.0)
        self.assertEqual(mgr.check_write_gate(), "enter_ro")
        self.assertEqual(mgr.lease_state, "degraded_ro")

        # Neither set_state nor transition_if may overwrite degraded_ro back to any writable state or old epoch.
        for target in ("healthy", "degraded_quota", "degraded_io", "catching_up", "recovering"):
            self.assertFalse(mgr.set_state(target), target)
            self.assertFalse(mgr.transition_if(lease.WRITABLE_LEASE_STATES, target, expected_epoch=1), target)
        self.assertEqual(mgr.lease_state, "degraded_ro")
        self.assertFalse(mgr.beat_once())
        self.assertEqual(mgr.check_write_gate(), "reject_degraded_ro")

        # Same invariant holds for unclaimed_ro and fenced.
        self.assertTrue(mgr.set_state("unclaimed_ro"))
        self.assertFalse(mgr.set_state("healthy"))
        self.assertEqual(mgr.lease_state, "unclaimed_ro")
        mgr._mark_fenced("test")
        self.assertFalse(mgr.set_state("degraded_ro"))
        self.assertFalse(mgr.set_state("healthy"))
        self.assertEqual(mgr.lease_state, "fenced")

    def test_mode_flip_enforces_45s_write_gate(self):
        state_dir, local_dir, log_dir, locks = self._make_tiered_env()
        svc, _, _ = self._start_tiered_service(state_dir, local_dir, log_dir, locks)
        svc.lease_mgr.last_hb_lease_start_mono = time.monotonic() - (lease.ISOLATION_RO_SECONDS + 5.0)

        with self.assertRaises(client.Refused) as ro_flip:
            client.request(svc.socket, "mode.flip", {"to": "db"})
        self.assertEqual(ro_flip.exception.code, "busy")
        self.assertIn("replica_isolated", ro_flip.exception.message)
        self.assertEqual(place.load(place.folder(state_dir) / place.MODE)["mode"], "file")

        self.assertTrue(svc.lease_mgr.set_state("unclaimed_ro"))
        with self.assertRaises(client.Refused) as unclaimed_flip:
            client.request(svc.socket, "mode.flip", {"to": "db"})
        self.assertEqual(unclaimed_flip.exception.code, "busy")
        self.assertIn("replica_unclaimed_ro", unclaimed_flip.exception.message)
        self.assertEqual(place.load(place.folder(state_dir) / place.MODE)["mode"], "file")

    def test_beat_once_refcounted_handle_prevents_fd_reuse_corruption(self):
        state_dir, _, _, _ = self._make_tiered_env()
        epochs = place.epochs_dir(state_dir)
        epochs.mkdir(mode=0o700, parents=True)
        mgr = lease.LeaseManager(epochs, lease.current_identity("svc-fd"), mock.Mock(), hb_interval=60.0)
        self.addCleanup(mgr.close)
        victim = state_dir.parent / "victim_db.bin"
        victim_payload = b"SQLite format 3\x00" + b"V" * 4080
        victim.write_bytes(victim_payload)

        entered = threading.Event()
        release = threading.Event()

        def paused_has_newer(_ed, _ep):
            entered.set()
            release.wait(5.0)
            return False

        self.assertEqual(mgr.observe_and_claim(threading.Event()), (True, 1))
        self.assertTrue(mgr.promote_writable(1, "healthy"))
        old_fd0, _ = mgr.hb_fds
        with mock.patch.object(lease, "has_newer_claim", side_effect=paused_has_newer):
            t_beat = threading.Thread(target=mgr.beat_once, daemon=True)
            t_beat.start()
            self.assertTrue(entered.wait(3.0))

            # Concurrent reclaim retires old handle, but old_fd0 stays pinned until beat_once releases its ref.
            mgr.enter_read_only("stall")
            self.assertEqual(mgr.try_reclaim_from_ro(), "reclaimed")
            vfd = os.open(victim, os.O_RDWR)
            try:
                self.assertNotEqual(vfd, old_fd0, "old_fd0 must stay open while beat_once holds ref")
                release.set()
                t_beat.join(3.0)
            finally:
                os.close(vfd)

        self.assertFalse(t_beat.is_alive())
        self.assertEqual(victim.read_bytes(), victim_payload)

    def test_concurrent_ship_once_and_flush_sync_serialized_no_dup_segments(self):
        state_dir, local_dir, _, locks = self._make_tiered_env()
        epochs = place.epochs_dir(state_dir)
        log = mock.Mock()
        mgr = lease.LeaseManager(epochs, lease.current_identity("svc-ship"), log, hb_interval=60.0)
        self.addCleanup(mgr.close)
        self.assertEqual(mgr.observe_and_claim(threading.Event()), (True, 1))
        out = recover.recover_network_db(state_dir, local_dir, str(locks), place.service_key(state_dir), True, 1, log)
        self.addCleanup(out.database.close)
        shipper = wal_ship.WalShipper(local_dir, epochs, 1, out.database.generation, log, wal_cycle=out.wal_cycle)
        self.assertIsNotNone(
            shipper.take_snapshot(lambda: shipper.try_truncate_wal(out.database.conn, 0.0, force=True, pin_for_snapshot=True))
        )

        out.database.conn.execute("BEGIN IMMEDIATE")
        out.database.conn.execute(
            "INSERT INTO kv_settings(namespace, key, value_json, schema_version, revision, updated_at) "
            "VALUES ('core', 'tx1', '1', 1, 1, 1.0)"
        )
        out.database.conn.execute("COMMIT")

        entered_save = threading.Event()
        allow_save = threading.Event()
        orig_save = place.save_atomic_bytes
        calls = 0

        def slow_first(path, raw, mode=0o600):
            nonlocal calls
            calls += 1
            if calls == 1:
                entered_save.set()
                allow_save.wait(5.0)
            return orig_save(path, raw, mode)

        with mock.patch.object(place, "save_atomic_bytes", side_effect=slow_first):
            t1 = threading.Thread(target=shipper.ship_once, daemon=True)
            t1.start()
            self.assertTrue(entered_save.wait(3.0))
            out.database.conn.execute("BEGIN IMMEDIATE")
            out.database.conn.execute(
                "INSERT INTO kv_settings(namespace, key, value_json, schema_version, revision, updated_at) "
                "VALUES ('core', 'tx2', '2', 1, 1, 2.0)"
            )
            out.database.conn.execute("COMMIT")
            t2 = threading.Thread(target=lambda: shipper.flush_sync(close_shipping=True), daemon=True)
            t2.start()
            time.sleep(0.08)
            allow_save.set()
            t1.join(5.0)
            t2.join(5.0)

        manifest = place.load(lease.epoch_dir(epochs, 1) / "manifest.json")
        self.assertTrue(manifest["clean_shutdown"])
        seg_seqs = [seg["seg_seq"] for seg in manifest["wal_segments"]]
        self.assertEqual(seg_seqs, [1, 2])

        cold = recover.recover_network_db(
            state_dir, local_dir.parent / "cold_ship", str(locks), place.service_key(state_dir), True, 2, log
        )
        self.addCleanup(cold.database.close)
        self.assertFalse(cold.truncated)
        rows = dict(cold.database.conn.execute("SELECT key, value_json FROM kv_settings WHERE namespace='core'").fetchall())
        self.assertEqual(rows, {"tx1": "1", "tx2": "2"})

    def test_legacy_v1_kept_until_baseline_snapshot_publishes(self):
        state_dir, local_dir, log_dir, locks = self._make_tiered_env()
        folder = place.folder(state_dir)
        folder.mkdir(mode=0o700, parents=True)
        legacy_db = folder / place.DATABASE
        conn = sqlite3.connect(str(legacy_db), timeout=0, isolation_level=None)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT NOT NULL)")
        conn.execute("INSERT INTO meta VALUES ('schema_version','1'),('epoch','3'),('generation','v1-gen'),('keep','MUST_KEEP')")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        conn.close()

        with mock.patch.object(wal_ship.WalShipper, "take_snapshot", side_effect=OSError(errno.EDQUOT, "Disk quota exceeded")):
            svc, thread, _ = self._start_tiered_service(state_dir, local_dir, log_dir, locks)
            self.assertTrue(legacy_db.is_file(), "legacy v1 db must NOT be archived before baseline snapshot succeeds")
            self.assertFalse((folder / f"{place.DATABASE}.v1-archived").exists())
            self.assertTrue(svc.meta_sync_pending)
            svc.drain("stop before rebuild")
            thread.join(10.0)

        # Simulated container rebuild (empty local_dir) recovers full v1 data intact.
        rebuilt = recover.recover_network_db(
            state_dir, local_dir.parent / "rebuilt_local", str(locks), place.service_key(state_dir), True, 2, mock.Mock()
        )
        self.addCleanup(rebuilt.database.close)
        self.assertEqual(rebuilt.source, "legacy_v1")
        self.assertEqual(rebuilt.database.meta.get("keep"), "MUST_KEEP")

    def test_reclaim_from_degraded_ro_writes_manifest_before_opening_writes(self):
        state_dir, local_dir, log_dir, locks = self._make_tiered_env()
        svc, _, _ = self._start_tiered_service(state_dir, local_dir, log_dir, locks)
        svc.lease_mgr.enter_read_only("simulated_stall")
        self.assertEqual(svc.lease_mgr.try_reclaim_from_ro(), "reclaimed")
        new_ep = svc.lease_mgr.epoch
        self.assertEqual(svc.lease_state, "recovering")
        self.assertEqual(svc.lease_mgr.check_write_gate(), "reject_not_ready")
        self.assertFalse((lease.epoch_dir(place.epochs_dir(state_dir), new_ep) / "manifest.json").exists())

        # If writing ep-<E+1>/manifest.json fails, retarget_epoch returns False and writes stay blocked.
        with mock.patch.object(place, "save", side_effect=OSError(errno.EDQUOT, "quota")):
            self.assertFalse(svc.shipper.retarget_epoch(new_ep, svc.database.generation))
        self.assertEqual(svc.lease_state, "recovering")
        with self.assertRaises(client.Refused) as blocked:
            client.request(svc.socket, "kv.put", {"namespace": "core", "key": "blocked_manifest", "value": 1})
        self.assertEqual(blocked.exception.code, "busy")

        # Once manifest writes durably, promote_writable opens catching_up and writes proceed.
        self.assertTrue(svc.shipper.retarget_epoch(new_ep, svc.database.generation))
        self.assertTrue((lease.epoch_dir(place.epochs_dir(state_dir), new_ep) / "manifest.json").is_file())
        self.assertTrue(svc.lease_mgr.promote_writable(new_ep, "catching_up"))
        ok = client.request(svc.socket, "kv.put", {"namespace": "core", "key": "after_manifest", "value": 1})
        self.assertEqual(ok["revision"], 1)

    def test_torn_hb_slot_fallback_snap_nfs_edquot_isolation_and_local_resume(self):
        # 1. Single torn .hb.0 with intact .hb.1 must not livelock cross-host takeover.
        state_dir, local_dir, log_dir, locks = self._make_tiered_env()
        epochs = place.epochs_dir(state_dir)
        epochs.mkdir(mode=0o700, parents=True)
        dead_id = lease.OwnerIdentity("boot-dead", "pid:[111]", "net:[111]", 123, 456, "dead-host", "svc-dead")
        self.assertTrue(lease.try_acquire_claim(epochs, 1, dead_id))
        fds = lease.preallocate_hb_slots(epochs, 1)
        lease.write_hb_slot(fds, 1, {"epoch": 1, "service_id": "svc-dead", "pid": 123, "state": "healthy"})
        for fd in fds:
            os.close(fd)
        slot0, _ = lease.hb_slot_paths(epochs, 1)
        slot0.write_bytes(b"\xde\xad\xbe\xef" * 100)
        hb = lease.read_heartbeat(epochs, 1)
        self.assertEqual((hb.hb_seq, hb.slot, hb.read_error), (1, 1, False))
        new_id = lease.OwnerIdentity("boot-new", "pid:[222]", "net:[222]", 789, 1000, "new-host", "svc-new")
        mgr = lease.LeaseManager(epochs, new_id, mock.Mock(), ttl=0.06, observe_poll=0.01)
        self.addCleanup(mgr.close)
        self.assertEqual(mgr.observe_and_claim(threading.Event()), (True, 2))

        # 2. decision == "self" initializes epoch, hb_fds and heartbeat thread cleanly.
        mgr_self = lease.LeaseManager(epochs, new_id, mock.Mock(), ttl=0.06, observe_poll=0.01)
        self.addCleanup(mgr_self.close)
        self.assertEqual(mgr_self.observe_and_claim(threading.Event()), (True, 2))
        self.assertEqual(mgr_self.epoch, 2)
        self.assertIsNotNone(mgr_self.hb_fds)
        mgr_self.close()
        mgr.close()

        # 3. Tiered mode.flip & backup.create EDQUOT do NOT kill service; degraded_ro stop skips flush_sync; same-host restart preserves unshipped local writes.
        state2, local2, log2, locks2 = self._make_tiered_env()
        svc, thread, _ = self._start_tiered_service(state2, local2, log2, locks2)
        client.request(svc.socket, "kv.put", {"namespace": "core", "key": "on_nfs", "value": 1})
        svc.shipper.ship_once()
        with mock.patch.object(place, "save", side_effect=OSError(errno.EDQUOT, "quota")):
            with self.assertRaises(client.Refused) as mf_err:
                client.request(svc.socket, "mode.flip", {"to": "db"})
            self.assertEqual(mf_err.exception.code, "busy")
        with mock.patch.object(svc.database, "copy_to", side_effect=OSError(errno.EDQUOT, "quota")):
            with self.assertRaises(client.Refused) as bk_err:
                client.request(svc.socket, "backup.create", {"dest": str(state2 / "bak.sqlite")})
            self.assertEqual(bk_err.exception.code, "busy")
        self.assertTrue(thread.is_alive())

        # Write local-only key under quota outage, then stop in degraded_ro (flush_sync must NOT be called).
        with mock.patch.object(place, "save_atomic_bytes", side_effect=OSError(errno.EDQUOT, "quota")):
            client.request(svc.socket, "kv.put", {"namespace": "core", "key": "local_only", "value": 2})
        svc.lease_mgr.enter_read_only("simulated_outage")
        flush_calls: list[str] = []
        with mock.patch.object(svc.shipper, "flush_sync", side_effect=lambda *a, **kw: flush_calls.append("called") or False):
            svc.drain("stop while isolated")
            thread.join(10.0)
        self.assertEqual(flush_calls, [])

        # Same-host restart on the same local2 preserves BOTH on_nfs and local_only.
        with mock.patch.object(lease, "LEASE_TTL", 0.05), mock.patch.object(lease, "OBSERVE_POLL", 0.01):
            svc2, thread2, _ = self._start_tiered_service(state2, local2, log2, locks2)
            rows = dict(svc2.database.conn.execute("SELECT key, value_json FROM kv_settings WHERE namespace='core'").fetchall())
            self.assertEqual(rows, {"on_nfs": "1", "local_only": "2"})

            # 4. Heartbeat detecting newer claim wakes idle DB thread immediately (< 2s vs 10s TICK) and exits 78.
            peer = lease.OwnerIdentity("boot-peer", "pid:[999]", "net:[999]", 55, 1, "peer", "svc-peer")
            self.assertTrue(lease.try_acquire_claim(place.epochs_dir(state2), svc2.lease_mgr.epoch + 1, peer))
            t0 = time.monotonic()
            self.assertFalse(svc2.lease_mgr.beat_once())
            thread2.join(3.0)
            self.assertFalse(thread2.is_alive())
            self.assertLess(time.monotonic() - t0, 3.0)
            self.assertEqual(svc2._done_codes, [db.FENCED])

        # 5. Fallback to older snapshot parses base_cycle and drops mismatched wal_segments; static integrity check leaves no -shm.
        state3, local3, _, locks3 = self._make_tiered_env()
        epochs3 = place.epochs_dir(state3)
        mgr3 = lease.LeaseManager(epochs3, lease.current_identity("svc-fb"), mock.Mock(), hb_interval=60.0)
        self.addCleanup(mgr3.close)
        self.assertEqual(mgr3.observe_and_claim(threading.Event()), (True, 1))
        out1 = recover.recover_network_db(state3, local3, str(locks3), place.service_key(state3), True, 1, mock.Mock())
        ship1 = wal_ship.WalShipper(local3, epochs3, 1, out1.database.generation, mock.Mock(), wal_cycle=out1.wal_cycle)
        snap1 = ship1.take_snapshot(lambda: ship1.try_truncate_wal(out1.database.conn, 0.0, force=True, pin_for_snapshot=True))
        self.assertIsNotNone(snap1)
        self.assertFalse((local3 / "snap.tmp.sqlite-shm").exists())
        out1.database.conn.execute("BEGIN IMMEDIATE")
        out1.database.conn.execute("INSERT INTO kv_settings VALUES ('core','k1','1',1,1,1.0)")
        out1.database.conn.execute("COMMIT")
        self.assertEqual(ship1.ship_once(), "shipped")
        self.assertTrue(ship1.try_truncate_wal(out1.database.conn, 0.0, force=True)[0])
        snap2 = ship1.take_snapshot(lambda: ship1.try_truncate_wal(out1.database.conn, 0.0, force=True, pin_for_snapshot=True))
        out1.database.conn.execute("BEGIN IMMEDIATE")
        out1.database.conn.execute("INSERT INTO kv_settings VALUES ('core','k2','2',1,1,2.0)")
        out1.database.conn.execute("COMMIT")
        self.assertEqual(ship1.ship_once(), "shipped")
        out1.database.close()
        recover.resolve_epoch_artifact(epochs3, snap2["path"]).write_bytes(b"corrupt")
        out2 = recover.recover_network_db(
            state3, local3.parent / "cold_fb", str(locks3), place.service_key(state3), True, 2, mock.Mock()
        )
        self.addCleanup(out2.database.close)
        self.assertEqual(out2.base_snapshot["path"], snap1["path"])
        self.assertEqual(out2.wal_cycle, 2)
        self.assertEqual(out2.inherited_wal_segments, ())

    def test_stale_beat_once_ignores_own_newer_epoch_claim_no_self_fence(self):
        state_dir, local_dir, log_dir, locks = self._make_tiered_env()
        svc, thread, _ = self._start_tiered_service(state_dir, local_dir, log_dir, locks)
        self.assertEqual(svc.lease_mgr.epoch, 1)

        entered = threading.Event()
        release = threading.Event()
        orig_has_newer = lease.has_newer_claim

        def paused_has_newer(ed, ep):
            if ep == 1 and not entered.is_set():
                entered.set()
                release.wait(5.0)
            return orig_has_newer(ed, ep)

        with mock.patch.object(lease, "has_newer_claim", side_effect=paused_has_newer):
            t_stale = threading.Thread(target=svc.lease_mgr.beat_once, daemon=True)
            t_stale.start()
            self.assertTrue(entered.wait(3.0))

            # Service enters degraded_ro and legally reclaims ep-2 while stale ep-1 beat_once is still in flight.
            svc.lease_mgr.enter_read_only("simulated_nfs_stall")
            self.assertEqual(svc.lease_mgr.try_reclaim_from_ro(), "reclaimed")
            self.assertEqual(svc.lease_mgr.epoch, 2)
            self.assertTrue(svc.shipper.retarget_epoch(2, svc.database.generation))
            self.assertTrue(svc.lease_mgr.promote_writable(2, "catching_up"))

            # Releasing stale ep-1 beat_once sees own ep-2.claim and must ignore it without self-fencing.
            release.set()
            t_stale.join(3.0)

        self.assertFalse(t_stale.is_alive())
        self.assertTrue(thread.is_alive())
        self.assertFalse(svc.lease_mgr.fenced_event.is_set())
        self.assertEqual(svc.lease_mgr.epoch, 2)
        self.assertEqual(svc.lease_state, "catching_up")
        self.assertEqual(svc._done_codes, [])
        res = client.request(svc.socket, "kv.put", {"namespace": "core", "key": "after_stale_hb", "value": "alive"})
        self.assertEqual(res["revision"], 1)

        # A real peer claiming ep-3 while this service is at ep-2 still fences immediately and exits 78.
        peer = lease.OwnerIdentity("boot-peer", "pid:[888]", "net:[888]", 88, 1, "peer", "svc-peer")
        self.assertTrue(lease.try_acquire_claim(place.epochs_dir(state_dir), 3, peer))
        self.assertFalse(svc.lease_mgr.beat_once())
        thread.join(5.0)
        self.assertFalse(thread.is_alive())
        self.assertEqual(svc._done_codes, [db.FENCED])

    def test_unclaimed_ro_local_resume_promotion_publishes_valid_snapshot_manifest(self):
        state_dir, local_dir, log_dir, locks = self._make_tiered_env()
        svc1, thread1, _ = self._start_tiered_service(state_dir, local_dir, log_dir, locks)
        client.request(svc1.socket, "kv.put", {"namespace": "core", "key": "synced", "value": 1})
        self.assertEqual(svc1.shipper.ship_once(), "shipped")
        with mock.patch.object(place, "save_atomic_bytes", side_effect=OSError(errno.EDQUOT, "quota")):
            client.request(svc1.socket, "kv.put", {"namespace": "core", "key": "unshipped", "value": 2})
        svc1.lease_mgr.enter_read_only("quota_crash")
        svc1.drain("quota_crash")
        thread1.join(10.0)

        # Restart under thorough EDQUOT -> unclaimed_ro hitting local_resume (base_snapshot=None).
        locks2_td = tempfile.TemporaryDirectory(prefix="covey-e6-", dir="/dev/shm" if os.path.isdir("/dev/shm") else None)
        self.addCleanup(locks2_td.cleanup)
        locks2 = Path(locks2_td.name)
        with mock.patch.object(lease, "LEASE_TTL", 0.05), mock.patch.object(lease, "OBSERVE_POLL", 0.01), \
                mock.patch.object(lease, "try_acquire_claim", side_effect=OSError(errno.EDQUOT, "quota")):
            svc2, _, _ = self._start_tiered_service(state_dir, local_dir, log_dir, locks2)
            self.assertEqual(svc2.lease_state, "unclaimed_ro")
            self.assertIsNone(svc2.shipper.base_snapshot)
            time.sleep(0.08)

        # Once quota clears, promotion publishes a valid baseline snapshot manifest before switching to healthy.
        self.assertEqual(svc2.lease_mgr.try_reclaim_from_ro(), "claimed")
        svc2._promote_from_unclaimed_ro()
        ep2 = svc2.lease_mgr.epoch
        m2 = place.load(lease.epoch_dir(place.epochs_dir(state_dir), ep2) / "manifest.json")
        self.assertTrue(recover.is_valid_manifest(m2, ep2))
        self.assertIsNotNone(m2["base_snapshot"])
        self.assertEqual(svc2.lease_state, "healthy")

        # Cold recovery on a fresh directory restores both synced and unshipped keys from ep-2's snapshot.
        cold = recover.recover_network_db(
            state_dir, local_dir.parent / "cold_e6", str(locks2), place.service_key(state_dir), True, ep2 + 1, mock.Mock()
        )
        self.addCleanup(cold.database.close)
        rows = dict(cold.database.conn.execute("SELECT key, value_json FROM kv_settings WHERE namespace='core'").fetchall())
        self.assertEqual(rows, {"synced": "1", "unshipped": "2"})

        # Also verify that if baseline snapshot hits EDQUOT during promotion, it degrades instead of writing a null manifest.
        state_b, local_b, log_b, locks_b = self._make_tiered_env()
        with mock.patch.object(lease, "LEASE_TTL", 0.05), mock.patch.object(lease, "OBSERVE_POLL", 0.01), \
                mock.patch.object(lease, "try_acquire_claim", side_effect=OSError(errno.EDQUOT, "quota")):
            svc_b, _, _ = self._start_tiered_service(state_b, local_b, log_b, locks_b)
            self.assertEqual(svc_b.lease_state, "unclaimed_ro")
        self.assertEqual(svc_b.lease_mgr.try_reclaim_from_ro(), "claimed")
        with mock.patch.object(svc_b.shipper, "take_snapshot", side_effect=OSError(errno.EDQUOT, "quota")):
            svc_b._promote_from_unclaimed_ro()
        ep_b = svc_b.lease_mgr.epoch
        self.assertEqual(svc_b.lease_state, "degraded_quota")
        self.assertFalse((lease.epoch_dir(place.epochs_dir(state_b), ep_b) / "manifest.json").exists())


class BadArgumentsTest(unittest.TestCase):
    """An argument the service cannot take is answered bad_request, on a connection that goes on; nothing of it is kept to
    fail the requests after it."""

    def setUp(self):
        self.folder, self.service, _ = ChangesWatchAndDetailTest._start_local_service(self)
        self.sock = client.connect(self.service.socket, 5.0)
        self.addCleanup(self.sock.close)
        client.introduce(self.sock, "bridge", "", 5.0)
        self.asked = 0

    def answer(self, op: str, args: dict) -> client.Answer:
        self.asked += 1
        return client.exchange(self.sock, self.asked, op, args, 5.0)

    def ask(self, op: str, args: dict) -> dict:
        answer = self.answer(op, args)
        self.assertTrue(answer.ok, f"{op}: {answer.code} {answer.message}")
        return answer.result

    def refused(self, op: str, args: dict, what: str = "") -> None:
        """``op`` is a bad request, and the same connection's next one is served."""
        with self.subTest(op=op, what=what or place.clip(repr(args), 80)):
            try:
                answer = self.answer(op, args)
            except client.Unreachable as exc:
                self.sock = client.connect(self.service.socket, 5.0)  # For the cases after this one.
                self.addCleanup(self.sock.close)
                client.introduce(self.sock, "bridge", "", 5.0)
                self.fail(f"the connection ended: {exc}")
            self.assertFalse(answer.ok, f"taken: {place.clip(str(answer.result), 200)}")
            self.assertEqual(answer.code, "bad_request", answer.message)
            self.assertEqual(self.ask("meta.get", {"keys": ["schema_version"]}),
                             {"entries": {"schema_version": str(version.SCHEMA_VERSION)}})

    def test_a_batch_step_whose_op_is_no_name(self):
        for op in (["upsert"], {"op": "upsert"}, None, 1):
            self.refused("tx.batch", {"ops": [{"op": op, "args": {}}]})
        self.assertEqual(self.ask("tx.batch", {"ops": [{"op": "meta_put", "args": {"entries": {"a": "1"}}}]})["seq"], 0)

    def test_next_seq_of_a_key_that_is_no_name(self):
        for key in (["next_job_id"], {"next_job_id": 1}, None):
            self.refused("meta.next_seq", {"key": key})
        self.assertEqual(self.ask("meta.next_seq", {"key": "next_job_id"})["value"], 1, "no number was handed out")

    def test_raise_seq_of_a_key_that_is_no_name(self):
        for key in (["next_job_id"], {"next_job_id": 1}, None):
            self.refused("meta.raise_seq", {"key": key, "at_least": 9})
        self.assertEqual(self.ask("meta.raise_seq", {"key": "next_job_id", "at_least": 9})["next"], 9)

    def test_a_ledger_row_whose_scope_is_no_name(self):
        for scope in (["web_op"], {"web_op": 1}, None):
            self.refused("client_op.put", {"scope": scope, "op_id": "o", "result_json": "{}"})
        self.assertEqual(self.ask("client_op.put", {"scope": "web_op", "op_id": "o", "result_json": "{}"}),
                         {"scope": "web_op", "op_id": "o"})

    def test_a_revision_the_writes_after_it_would_run_past(self):
        def row(key: str, **more) -> dict:
            return {"table": "kv_settings",
                    "row": {"namespace": "n", "key": key, "value_json": "{}", "schema_version": 1, **more}}

        # INT64 - 1 is storable: it was kept, and every later write of the row failed on its revision.
        for revision in (ops.INT64 - 1, ops.INT64 - 2, ops.SEQ_LIMIT, float(ops.SEQ_LIMIT)):
            self.refused("table.upsert", row("k", revision=revision))
        self.assertEqual(self.ask("kv.put", {"namespace": "n", "key": "k", "value": 1})["revision"], 1)
        self.assertEqual(self.ask("table.upsert", row("high", revision=ops.SEQ_LIMIT - 1))["revision"], ops.SEQ_LIMIT - 1)
        self.assertEqual(self.ask("table.upsert", row("high"))["revision"], ops.SEQ_LIMIT, "a row at the top still takes writes")

    def test_more_values_than_one_statement_binds(self):
        many = ["x"] * (ops.PARAMS_MAX + 1)
        where = {"job_key": {"in": many}}
        self.refused("table.count", {"table": "turns", "where": where}, "in")
        self.refused("table.list", {"table": "turns", "where": where}, "in")
        self.refused("table.delete", {"table": "turns", "where": where}, "in")
        half = many[:len(many) // 2 + 1]
        self.refused("table.count", {"table": "turns", "where": {"job_key": {"in": half}, "topic_id": {"in": half}}}, "two in")
        self.refused("meta.get", {"keys": many}, "keys")
        self.refused("client_op.delete", {"scope": "s", "op_ids": many}, "op_ids")
        most = self.ask("table.list", {"table": "turns", "where": {"job_key": {"in": many[1:]}}})
        self.assertEqual(most, {"rows": [], "more": False, "next_offset": 0})

    def test_a_row_without_its_key(self):
        # SQLite keeps a NULL in a TEXT PRIMARY KEY, and another beside it.
        self.refused("table.upsert", {"table": "memory_codes", "row": {"short_code": None, "ref": "a"}})
        self.refused("table.upsert", {"table": "memory_aliases", "row": {"old_ref": None, "ref": "a"}})
        self.refused("tx.batch", {"ops": [{"op": "upsert", "args": {"table": "memory_codes",
                                                                   "row": {"short_code": None, "ref": "a"}}}]})
        self.assertEqual(self.ask("table.count", {"table": "memory_codes"})["count"], 0)
        self.assertEqual(self.ask("table.upsert", {"table": "memory_codes", "row": {"short_code": "c", "ref": "a"}})["table"],
                         "memory_codes")

    def test_a_backup_to_no_file_of_its_own(self):
        root = self.folder.parent
        elsewhere = root / "link"
        elsewhere.symlink_to(self.folder)
        live = self.service.database.path
        before = os.stat(live).st_ino
        for dest in ("/", ".", "..", str(root / ".."), "a\0b", str(root / "a\0b"), "backup.sqlite", str(root), None, 1, [str(root / "b")],
                     str(live), f"{live}-wal", str(self.folder / place.MODE), str(elsewhere / live.name),
                     str(place.epochs_dir(root) / "b.sqlite")):
            self.refused("backup.create", {"dest": dest})
        self.assertEqual(os.stat(live).st_ino, before, "the service still writes to the file at its path")
        dest = root / "backups" / "state.sqlite"
        self.assertEqual(self.ask("backup.create", {"dest": str(dest)})["path"], str(dest))
        self.assertTrue(wal_ship.verify_sqlite_integrity(dest))

    def test_a_backup_over_what_the_service_listens_and_logs_on(self):
        """Its socket replaced by a database file, a service answers nobody and hears no drain, yet keeps its lock."""
        root, sock = self.folder.parent, self.service.socket
        self.service.log_dir, self.service.local_dir = root / "logs", root / "local"  # Apart, as on a network disk.
        (root / "logs").mkdir()
        (root / "logs" / place.LOG).write_text("kept")
        (root / "folder").symlink_to(self.folder)
        locks = place.lock_dir(self.service.lock_root)
        for dest in (sock, place.exit_path(self.service.lock_root, self.service.key), locks / "state-x.locks" / "a.lock",
                     locks, root / "logs" / place.LOG, root / "logs" / "b.sqlite", root / "logs", root / "local" / "b.sqlite",
                     root / "local", self.folder / "b.sqlite", self.folder, root / "folder", root / "folder" / "b.sqlite"):
            self.refused("backup.create", {"dest": str(dest)})
        self.assertTrue(stat.S_ISSOCK(os.lstat(sock).st_mode))
        self.assertEqual(client.ping(sock)["pid"], os.getpid(), "a new client still reaches it")
        self.assertEqual((root / "logs" / place.LOG).read_text(), "kept")
        self.assertTrue((root / "folder").is_symlink())
        self.assertFalse((root / "local").exists())

    def test_a_backup_dest_that_is_not_the_path_it_reads_as(self):
        root, live = self.folder.parent, self.service.database.path
        out = root / "out"
        for dest in (f"{self.folder}/phantom/../../out/b.sqlite", f"{live}/../../out/b.sqlite", f"{root}/x/../out/b.sqlite",
                     f"{out}/b/", f"{out}/b//", f"{out}/b/.", f"{out}/b/./"):
            self.refused("backup.create", {"dest": dest})
        self.assertFalse((self.folder / "phantom").exists(), "no folder made in the service's own")
        self.assertFalse(out.exists())
        self.assertEqual(self.ask("backup.create", {"dest": f"{out}//./b.sqlite"})["path"], str(out / "b.sqlite"))

    def test_a_backup_dest_no_disk_can_name(self):
        """A lone surrogate, which only an escaped frame carries (this client's own frames cannot)."""
        self.asked += 1
        body = json.dumps({"id": self.asked, "op": "backup.create", "args": {"dest": "/x/\ud800"}}).encode()
        self.sock.sendall(wire.HEADER.pack(len(body)) + body)
        self.assertEqual(wire.receive(self.sock)["error"]["code"], "bad_request")
        # A name too long is the disk's to refuse; the connection goes on.
        self.assertEqual(self.answer("backup.create", {"dest": "/" + "d" * 300}).code, "internal")
        self.assertEqual(self.ask("meta.get", {"keys": []}), {"entries": {}})

    def test_a_flip_hold_that_would_never_end(self):
        for hold in ({"expires_at": 10**400}, {"expires_at": float("nan")}, {"expires_at": float("inf")},
                     {"expires_at": "soon"}, {"expires_at": True}, "yes", 5, [1]):
            self.refused("mode.flip", {"to": "file", "flip_hold": hold})
        self.assertFalse(place.flip_hold_active(place.load(self.folder / place.MODE)))
        for hold in (True, {"by": "test"}, {"expires_at": None}, {"expires_at": time.time() + 60}):
            self.assertEqual(self.ask("mode.flip", {"to": "file", "flip_hold": hold})["mode_doc"]["flip_hold"], hold)
            self.assertTrue(place.flip_hold_active(place.load(self.folder / place.MODE)))
        self.assertFalse(self.ask("mode.flip", {"to": "file", "flip_hold": None})["mode_doc"]["flip_hold"])

    def test_a_card_sequence_the_next_number_would_run_past(self):
        card = {"channel_id": "feishu", "card_id": "c"}
        for field in ("seq", "config_seq"):
            self.refused("table.upsert", {"table": "card_sequences", "row": {**card, field: ops.INT64 - 1}})
        self.assertEqual(self.ask("channel.reserve_card_seq", card)["seq"], 1)
        now = int(time.time())  # Where a card's numbers start (core/card_sequence.py).
        self.ask("table.upsert", {"table": "card_sequences", "row": {**card, "seq": now, "config_seq": now}})
        self.assertEqual(self.ask("channel.reserve_card_seq", card)["seq"], now + 1)


class ChangesWatchAndDetailTest(unittest.TestCase):
    """Protocol v3 handshake, structured error.detail, changes.watch dispatch, WATCHERS_MAX=16 and shutdown wakeups."""

    def _start_local_service(self) -> tuple[Path, server.Service, threading.Thread]:
        tmp = tempfile.TemporaryDirectory(dir=local_temp_root())
        self.addCleanup(tmp.cleanup)
        state_dir = Path(tmp.name) / "state"
        state_dir.mkdir(mode=0o700)
        folder = place.folder(state_dir)
        folder.mkdir(mode=0o700, exist_ok=True)
        locks_td = tempfile.TemporaryDirectory(prefix="covey-watch-", dir="/dev/shm" if os.path.isdir("/dev/shm") else None)
        self.addCleanup(locks_td.cleanup)
        logs: list[str] = []
        log = mock.Mock(side_effect=logs.append)
        log.path = folder / place.LOG
        log.tidy = mock.Mock()
        svc = server.Service(state_dir, locks_td.name, log, tiered=False)
        thread = threading.Thread(target=svc.run, daemon=True)
        thread.start()

        def cleanup() -> None:
            if thread.is_alive():
                svc.drain("test_cleanup")
                thread.join(5.0)

        self.addCleanup(cleanup)
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if svc.socket is not None and svc.warm:
                with contextlib.suppress(client.Unreachable, client.Refused):
                    client.ping(svc.socket, timeout=0.5)
                    break
            time.sleep(0.02)
        self.assertIsNotNone(svc.socket, f"local in-process state service failed to bind socket: {logs}")
        return folder, svc, thread

    def test_protocol_versions_and_v3_handshake_compatibility(self):
        self.assertEqual(version.SERVICE_VERSION, 7)
        self.assertEqual(version.PROTO_MIN, 1)
        self.assertEqual(version.PROTO_MAX, 3)
        self.assertEqual(version.SCHEMA_VERSION, 3)
        self.assertEqual(version.CLIENT_PROTO, 2)
        self.assertEqual(server.WATCHERS_MAX, 16)
        self.assertNotIn("changes.watch", server.DATABASE_OPS)
        self.assertNotIn("database.load_staged", server.DATABASE_OPS)

        _, svc, _ = self._start_local_service()
        info = client.ping(svc.socket)
        self.assertEqual((info["service_version"], info["proto_min"], info["proto_max"]), (7, 1, 3))
        with self.assertRaises(client.Refused) as removed_err:
            client.request(svc.socket, "database.load_staged", {"staging_path": "/nope", "expected_sha256": "0" * 64})
        self.assertEqual(removed_err.exception.code, "unknown_op")

        with client.connect(svc.socket, 5.0) as sock:
            default_hello = client.introduce(sock, "bridge", "", 5.0)
            self.assertEqual(default_hello["proto"], 2)
            v3_hello = client.introduce(sock, "hub", "", 5.0, proto_min=3, proto_max=3)
            self.assertEqual(v3_hello["proto"], 3)

        # Against a v2-only service, default Client(CLIENT_PROTO=2) succeeds while explicit v3 hello is refused.
        with mock.patch.object(version, "PROTO_MAX", 2):
            with client.connect(svc.socket, 5.0) as sock:
                self.assertEqual(client.introduce(sock, "bridge", "", 5.0)["proto"], 2)
                with self.assertRaises(client.Refused) as err:
                    client.introduce(sock, "hub", "", 5.0, proto_min=3, proto_max=3)
                self.assertEqual(err.exception.code, "proto_unsupported")
            with self.assertRaises(client.Refused) as watch_err:
                client.changes_watch(svc.socket, info["generation"], after_seq=0, wait_ms=0)
            self.assertEqual(watch_err.exception.code, "proto_unsupported")

    def test_error_detail_structure_and_two_field_backward_compatibility(self):
        _, svc, _ = self._start_local_service()
        gen = svc.database.generation
        put1 = client.request(svc.socket, "kv.put", {"namespace": "core", "key": "k1", "value": 1})
        put2 = client.request(svc.socket, "kv.put", {"namespace": "core", "key": "k2", "value": 2})
        self.assertEqual((put1["seq"], put2["seq"]), (1, 2))

        # Errors with detail=None preserve the original two-field wire shape {"code", "message"}.
        plain_reply = svc.reply(7, error=("not_found", "missing"))
        self.assertEqual(plain_reply["error"], {"code": "not_found", "message": "missing"})
        with self.assertRaises(client.Refused) as nf_err:
            client.request(svc.socket, "kv.get", {"namespace": "core", "key": "absent"})
        self.assertEqual(nf_err.exception.code, "not_found")
        self.assertIsNone(nf_err.exception.detail)
        with client.connect(svc.socket, 5.0) as sock:
            client.introduce(sock, "probe", "", 5.0)
            wire.send(sock, {"id": 11, "op": "kv.get", "args": {"namespace": "core", "key": "absent"}})
            raw_nf = wire.receive(sock)
        self.assertEqual(sorted(raw_nf["error"].keys()), ["code", "message"])

        # generation_changed carries structured detail on both changes.since and changes.watch.
        expected_gen_detail = {
            "reason": "generation_changed",
            "generation": gen,
            "min_seq": 1,
            "head_seq": 2,
        }
        for op, args in (
            ("changes.since", {"generation": "stale-gen", "after_seq": 0}),
            ("changes.watch", {"generation": "stale-gen", "after_seq": 0, "wait_ms": 5000}),
        ):
            with self.assertRaises(client.Refused) as caught:
                client.request(svc.socket, op, args, proto_min=3, proto_max=3)
            self.assertEqual(caught.exception.code, "generation_changed")
            self.assertEqual(caught.exception.detail, expected_gen_detail)

        # cursor_expired carries reason="trimmed" with generation, min_seq and head_seq.
        svc.on_database("set_min_seq", lambda: svc.database.meta.__setitem__("min_changes_seq", "10") or {})
        expected_trim_detail = {
            "reason": "trimmed",
            "generation": gen,
            "min_seq": 10,
            "head_seq": 2,
        }
        for op, args in (
            ("changes.since", {"generation": gen, "after_seq": 8}),
            ("changes.watch", {"generation": gen, "after_seq": 8, "wait_ms": 5000}),
        ):
            with self.assertRaises(client.Refused) as caught:
                client.request(svc.socket, op, args, proto_min=3, proto_max=3)
            self.assertEqual(caught.exception.code, "cursor_expired")
            self.assertEqual(caught.exception.detail, expected_trim_detail)

    def test_changes_watch_independent_dispatch_wakes_on_commit_and_clamps_args(self):
        _, svc, _ = self._start_local_service()
        gen = svc.database.generation
        watcher = client.Client(svc.socket, "hub", proto_min=3, proto_max=3)
        self.addCleanup(watcher.close)

        # Must say hello before changes.watch.
        with client.connect(svc.socket, 5.0) as sock:
            ans = client.exchange(sock, 1, "changes.watch", {"generation": gen, "after_seq": 0, "wait_ms": 0}, 5.0)
            self.assertEqual(ans.code, "bad_request")

        # wait_ms <= 0 clamps to 0 and returns immediately without rows.
        started = time.monotonic()
        empty = watcher.changes_watch(gen, after_seq=0, wait_ms=-50)
        self.assertLess(time.monotonic() - started, 0.5)
        self.assertEqual(empty["rows"], [])
        self.assertFalse(empty["more"])

        # Blocking watch runs on connection thread: does NOT occupy DB thread and does NOT count as SLOW.
        woken: dict = {}

        def do_watch() -> None:
            try:
                woken["started"] = time.monotonic()
                woken["res"] = watcher.changes_watch(gen, after_seq=0, wait_ms=5000)
                woken["elapsed"] = time.monotonic() - woken["started"]
            finally:
                watcher.close()

        with mock.patch.object(server, "SLOW", 0.08):
            t = threading.Thread(target=do_watch)
            t.start()
            deadline = time.monotonic() + 2.0
            while svc._watchers < 1 and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(svc._watchers, 1)
            time.sleep(0.15)  # Exceeds patched SLOW=0.08s while waiting on connection thread.
            # DB thread stays responsive during active watch wait.
            probe_start = time.monotonic()
            st_mid = client.request(svc.socket, "status")
            self.assertLess(time.monotonic() - probe_start, 0.5)
            self.assertEqual(st_mid["slow_requests"], 0)
            put = client.request(svc.socket, "kv.put", {"namespace": "core", "key": "live", "value": {"ok": True}})
            t.join(3.0)
        self.assertFalse(t.is_alive())
        self.assertLess(woken["elapsed"], 2.0)
        self.assertEqual([r["seq"] for r in woken["res"]["rows"]], [put["seq"]])
        self.assertEqual(client.request(svc.socket, "status")["slow_requests"], 0)

        # Already-available rows return immediately without waiting; limit clamps to [1, 500].
        client.request(svc.socket, "kv.put", {"namespace": "core", "key": "live2", "value": 2})
        t0 = time.monotonic()
        clamped_low = client.changes_watch(svc.socket, gen, after_seq=0, limit=0, wait_ms=10000)
        self.assertLess(time.monotonic() - t0, 0.5)
        self.assertEqual(len(clamped_low["rows"]), 1)
        self.assertTrue(clamped_low["more"])
        clamped_high = client.changes_watch(svc.socket, gen, after_seq=0, limit=9999, wait_ms=0)
        self.assertEqual(len(clamped_high["rows"]), 2)
        self.assertFalse(clamped_high["more"])

        # wire.page() byte cap is respected by changes.watch.
        client.request(svc.socket, "kv.put", {"namespace": "core", "key": "big", "value": "x" * 200})
        with mock.patch.object(wire, "PAGE_BYTES", 200):
            paged = client.changes_watch(svc.socket, gen, after_seq=0, limit=500, wait_ms=0)
        self.assertEqual(len(paged["rows"]), 1)
        self.assertTrue(paged["more"])

        # wait_ms > 30000 is clamped to 30.0s when passed to change_cond.wait_for.
        seen_timeouts: list[float | None] = []
        orig_wait_for = svc.change_cond.wait_for

        def spy_wait_for(predicate, timeout=None):
            seen_timeouts.append(timeout)
            return orig_wait_for(predicate, timeout=0.01)

        with mock.patch.object(svc.change_cond, "wait_for", side_effect=spy_wait_for):
            clamped_wait = watcher.changes_watch(gen, after_seq=put["seq"] + 10, wait_ms=99999)
        self.assertEqual(clamped_wait["rows"], [])
        self.assertEqual(seen_timeouts, [30.0])

        # Bad argument types return bad_request.
        for bad_args in (
            {"generation": "", "after_seq": 0, "wait_ms": 0},
            {"generation": gen, "after_seq": True, "wait_ms": 0},
            {"generation": gen, "after_seq": 0, "limit": "5", "wait_ms": 0},
            {"generation": gen, "after_seq": 0, "wait_ms": False},
        ):
            with self.assertRaises(client.Refused) as bad:
                client.request(svc.socket, "changes.watch", bad_args, proto_min=3, proto_max=3)
            self.assertEqual(bad.exception.code, "bad_request")

    def test_values_the_database_cannot_keep_are_bad_requests(self):
        """An integer past 64 bits, an object, a NaN or an infinity in an argument: refused as a bad request, never an
        internal error from the SQLite bind and never written (NaN went through max() as 0.0)."""
        _, svc, _ = self._start_local_service()
        gen = svc.database.generation
        binding = {"channel_id": "feishu", "binding_kind": "k", "entity_type": "e", "entity_id": "1"}
        cases = [
            ("client_op.put", {"scope": "web_op", "op_id": "o1", "result_json": "{}", "result_seq": 2**63}),
            ("topic.mark_seen", {"topic_id": "t1", "seen_at": 10**400}),
            ("topic.mark_seen", {"topic_id": "t1", "seen_at": float("nan")}),
            ("topic.mark_seen", {"topic_id": "t1", "seen_at": float("inf")}),
            ("topic.mark_seen", {"topic_id": "t1", "seen_at": 1.0, "now": float("nan")}),
            ("channel.upsert", {"row": {**binding, "chat_id": {"bad": 1}}}),
            ("channel.upsert", {"row": {**binding, "id": 2**63}}),
            ("changes.since", {"generation": gen, "after_seq": 2**63}),
            ("table.list", {"table": "turns", "where": {"job_id": {"gt": 2**80}}}),
            ("table.list", {"table": "turns", "where": {"job_id": {"in": [2**63]}}}),
            ("table.count", {"table": "turns", "where": {"job_key": {"eq": {"x": 1}}}}),
            ("table.get", {"table": "turns", "key": {"job_key": {"is_null": False}}}),
            ("table.delete", {"table": "turns", "key": {"job_key": 2**63}}),
            ("table.upsert", {"table": "kv_settings", "row": {"namespace": "n", "key": "k", "value_json": "{}",
                                                             "schema_version": 1, "revision": 1e19,
                                                             "updated_at": 1.0}}),
            ("client_op.claim", {"scope": "web_op", "op_id": "o2", "req_hash": "h", "expires_at": 10**400}),
            ("tx.batch", {"ops": [{"op": "topic_mark_seen", "args": {"topic_id": "t1", "seen_at": float("nan")}}]}),
        ]
        for op, args in cases:
            with self.subTest(op=op, args=args), self.assertRaises(client.Refused) as bad:
                client.request(svc.socket, op, args)
            self.assertEqual(bad.exception.code, "bad_request", f"{op}: {bad.exception.message}")
        self.assertEqual(client.request(svc.socket, "table.count", {"table": "topic_desk"})["count"], 0)

    def test_changes_watch_cursor_boundaries_and_generation_wake(self):
        _, svc, _ = self._start_local_service()
        gen = svc.database.generation

        # Insert rows at seq=10, 11 and set min_changes_seq=10 to test the exact min_changes_seq - 1 boundary.
        def seed_trimmed() -> dict:
            conn = svc.database.conn
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT INTO changes(seq, entity_type, entity_id, op, revision, quiet, payload_json, ts) "
                "VALUES (10, 'kv_settings', 'core:a', 'upsert', 1, 0, '{}', ?)",
                (time.time(),),
            )
            conn.execute(
                "INSERT INTO changes(seq, entity_type, entity_id, op, revision, quiet, payload_json, ts) "
                "VALUES (11, 'kv_settings', 'core:b', 'upsert', 1, 0, '{}', ?)",
                (time.time(),),
            )
            conn.execute("INSERT OR REPLACE INTO meta(k, v) VALUES ('min_changes_seq', '10')")
            conn.execute("COMMIT")
            svc.database.meta["min_changes_seq"] = "10"
            svc.notify_change(11)
            return {}

        svc.on_database("seed_trimmed", seed_trimmed)

        # after_seq == min_changes_seq - 1 (9) is a valid seamless cursor boundary.
        joined = client.changes_watch(svc.socket, gen, after_seq=9, wait_ms=0)
        self.assertEqual([r["seq"] for r in joined["rows"]], [10, 11])
        self.assertEqual(joined["min_changes_seq"], 10)
        self.assertEqual(joined["latest_seq"], 11)
        self.assertEqual(joined["last_delta_seq"], 0)

        # after_seq == min_changes_seq - 2 (8) fails with cursor_expired + structured detail.
        with self.assertRaises(client.Refused) as expired:
            client.changes_watch(svc.socket, gen, after_seq=8, wait_ms=5000)
        self.assertEqual(expired.exception.code, "cursor_expired")
        self.assertEqual(
            expired.exception.detail,
            {"reason": "trimmed", "generation": gen, "min_seq": 10, "head_seq": 11},
        )

        # A blocked changes.watch wakes immediately with generation_changed + detail when generation changes.
        caught_box: list[Exception] = []

        def watch_until_gen_change() -> None:
            try:
                client.changes_watch(svc.socket, gen, after_seq=11, wait_ms=10000)
            except Exception as exc:  # noqa: BLE001
                caught_box.append(exc)

        wt = threading.Thread(target=watch_until_gen_change)
        wt.start()
        deadline = time.monotonic() + 2.0
        while svc._watchers < 1 and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(svc._watchers, 1)

        new_gen = "gen-rotated-for-watch"

        def rotate_generation() -> dict:
            conn = svc.database.conn
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("INSERT OR REPLACE INTO meta(k, v) VALUES ('generation', ?)", (new_gen,))
            conn.execute("COMMIT")
            svc.database.meta["generation"] = new_gen
            svc._notify_watchers()
            return {}

        svc.on_database("rotate_gen", rotate_generation)
        wt.join(3.0)
        self.assertFalse(wt.is_alive())
        self.assertEqual(len(caught_box), 1)
        exc = caught_box[0]
        self.assertIsInstance(exc, client.Refused)
        self.assertEqual(exc.code, "generation_changed")
        self.assertEqual(
            exc.detail,
            {
                "reason": "generation_changed",
                "generation": new_gen,
                "min_seq": 10,
                "head_seq": 11,
            },
        )

    def test_watchers_max_16_overflow_busy_without_starving_clients_max(self):
        _, svc, _ = self._start_local_service()
        gen = svc.database.generation
        results: list[dict | Exception] = [None] * server.WATCHERS_MAX

        def run_watcher(idx: int) -> None:
            try:
                results[idx] = client.changes_watch(svc.socket, gen, after_seq=0, wait_ms=10000)
            except Exception as exc:  # noqa: BLE001
                results[idx] = exc

        threads = [threading.Thread(target=run_watcher, args=(i,)) for i in range(server.WATCHERS_MAX)]
        for t in threads:
            t.start()
        deadline = time.monotonic() + 3.0
        while svc._watchers < server.WATCHERS_MAX and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(svc._watchers, server.WATCHERS_MAX)

        # 17th watcher is immediately refused with busy.
        t0 = time.monotonic()
        with self.assertRaises(client.Refused) as overflow:
            client.changes_watch(svc.socket, gen, after_seq=0, wait_ms=10000)
        self.assertLess(time.monotonic() - t0, 0.5)
        self.assertEqual(overflow.exception.code, "busy")

        # Regular short-lived RPCs stay unaffected (CLIENTS_MAX=256 is not starved).
        st = client.request(svc.socket, "status")
        self.assertGreaterEqual(st["clients"], server.WATCHERS_MAX)
        put = client.request(svc.socket, "kv.put", {"namespace": "core", "key": "wake_all", "value": 42})

        for t in threads:
            t.join(3.0)
            self.assertFalse(t.is_alive())
        for item in results:
            self.assertIsInstance(item, dict)
            self.assertEqual([r["seq"] for r in item["rows"]], [put["seq"]])

        # Watcher slots are released cleanly and new watches succeed.
        deadline = time.monotonic() + 1.0
        while svc._watchers > 0 and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(svc._watchers, 0)
        again = client.changes_watch(svc.socket, gen, after_seq=put["seq"], wait_ms=0)
        self.assertEqual(again["rows"], [])

    def test_drain_fail_and_sigterm_wake_watchers_within_one_second_signal_safe(self):
        # 1. Async-signal-safety regression: SIGTERM while holding BOTH change_cond and log.lock must never deadlock.
        home = local_home(self)
        script = (
            "import os, signal, sys\nfrom pathlib import Path\nfrom covey.state import place, server\n"
            "state_dir, locks = Path(sys.argv[1]), sys.argv[2]\n"
            "folder = place.folder(state_dir); folder.mkdir(mode=0o700, exist_ok=True)\n"
            "log = server.Log(folder / place.LOG)\n"
            "svc = server.Service(state_dir, locks, log)\n"
            "signal.signal(signal.SIGTERM, svc.handle_signal)\n"
            "with svc.change_cond:\n"
            "    with log.lock:\n"
            "        os.kill(os.getpid(), signal.SIGTERM)\n"
            "assert svc.signaled == 'SIGTERM', svc.signaled\n"
            "print('OK')\n"
        )
        done = subprocess.run(
            [sys.executable, "-B", "-c", script, str(home.state), str(home.locks)],
            cwd=REPO,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "OK"), done.stderr)

        # 2. Service.fail() wakes blocked watcher immediately with busy.
        _, svc, thread = self._start_local_service()
        gen = svc.database.generation
        fail_caught: list[Exception] = []

        def watch_for_fail() -> None:
            try:
                client.changes_watch(svc.socket, gen, after_seq=0, wait_ms=30000)
            except Exception as exc:  # noqa: BLE001
                fail_caught.append(exc)

        ft = threading.Thread(target=watch_for_fail)
        ft.start()
        deadline = time.monotonic() + 2.0
        while svc._watchers < 1 and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(svc._watchers, 1)
        t_fail = time.monotonic()
        svc.fail(db.Fatal("lost", "simulated disk loss"))
        ft.join(2.0)
        thread.join(2.0)
        self.assertLess(time.monotonic() - t_fail, 1.0)
        self.assertEqual(len(fail_caught), 1)
        self.assertIsInstance(fail_caught[0], (client.Refused, client.Unreachable))
        if isinstance(fail_caught[0], client.Refused):
            self.assertEqual(fail_caught[0].code, "busy")

        # 3. Real subprocess drain() wakes 30s watchers and exits within 1s.
        home_drain = local_home(self)
        child_drain = home_drain.serve()
        gen_d = home_drain.ping(child_drain.pid)["generation"]
        drain_results: list[Exception] = []

        def watch_proc(sock_path: Path, g: str, sink: list[Exception]) -> None:
            try:
                client.changes_watch(sock_path, g, after_seq=0, wait_ms=30000)
            except Exception as exc:  # noqa: BLE001
                sink.append(exc)

        wts_d = [threading.Thread(target=watch_proc, args=(home_drain.socket, gen_d, drain_results)) for _ in range(3)]
        for t in wts_d:
            t.start()
        deadline = time.monotonic() + 2.0
        while client.request(home_drain.socket, "status")["clients"] < 4 and time.monotonic() < deadline:
            time.sleep(0.01)
        time.sleep(0.05)  # Ensure all 3 watchers have completed their initial short query and are sleeping on change_cond.
        t_drain = time.monotonic()
        self.assertEqual(client.request(home_drain.socket, "drain", {"by": "watch-test"}), {"draining": True})
        rc_drain = child_drain.wait(5.0)
        drain_elapsed = time.monotonic() - t_drain
        for t in wts_d:
            t.join(2.0)
            self.assertFalse(t.is_alive())
        self.assertEqual(rc_drain, 0)
        self.assertLess(drain_elapsed, 1.0)
        self.assertEqual(len(drain_results), 3)
        for err in drain_results:
            self.assertIsInstance(err, (client.Refused, client.Unreachable))
            if isinstance(err, client.Refused):
                self.assertEqual(err.code, "busy")

        # 4. Real subprocess SIGTERM wakes 30s watchers and exits cleanly within 1s.
        home_sig = local_home(self)
        child_sig = home_sig.serve()
        gen_s = home_sig.ping(child_sig.pid)["generation"]
        sig_results: list[Exception] = []
        wts_s = [threading.Thread(target=watch_proc, args=(home_sig.socket, gen_s, sig_results)) for _ in range(3)]
        for t in wts_s:
            t.start()
        deadline = time.monotonic() + 2.0
        while client.request(home_sig.socket, "status")["clients"] < 4 and time.monotonic() < deadline:
            time.sleep(0.01)
        time.sleep(0.05)  # Ensure all 3 watchers have completed their initial short query and are sleeping on change_cond.
        t_sig = time.monotonic()
        os.kill(child_sig.pid, signal.SIGTERM)
        rc_sig = child_sig.wait(5.0)
        sig_elapsed = time.monotonic() - t_sig
        for t in wts_s:
            t.join(2.0)
            self.assertFalse(t.is_alive())
        self.assertEqual(rc_sig, 0)
        self.assertLess(sig_elapsed, 1.0)
        self.assertIn("draining: SIGTERM", home_sig.log())
        self.assertEqual(len(sig_results), 3)
        for err in sig_results:
            self.assertIsInstance(err, (client.Refused, client.Unreachable))
            if isinstance(err, client.Refused):
                self.assertEqual(err.code, "busy")


class PageDbFoundationTest(unittest.TestCase):
    """Local page-DB path derivation, v3 additive indexes, meta.last_delta_seq, page_op.put and 24h cleanup."""

    def test_page_state_dir_and_socket_path_are_local_zero_env_and_isolated_from_main(self):
        from covey.state import fs

        with tempfile.TemporaryDirectory(dir=local_temp_root()) as tmp:
            state_dir = Path(tmp) / "bot_state"
            state_dir.mkdir(mode=0o700)
            key = place.service_key(state_dir)
            base_dir = place.page_state_dir(state_dir)
            base_sock = place.page_socket_path(state_dir, lock_root="/dev/shm/covey-test-lck")
            self.assertEqual(base_dir.parent.name, "page")
            self.assertEqual(base_dir.name, key)
            self.assertNotEqual(base_dir, state_dir)
            self.assertEqual(
                base_sock,
                place.socket_path("/dev/shm/covey-test-lck", place.service_key(base_dir)),
            )
            # Polluted HOME / XDG_STATE_HOME never change page_state_dir or page_socket_path.
            with mock.patch.dict(os.environ, {"HOME": "/sandbox/fake", "XDG_STATE_HOME": "/sandbox/xdg"}):
                self.assertEqual(place.page_state_dir(state_dir), base_dir)
                self.assertEqual(place.page_socket_path(state_dir, lock_root="/dev/shm/covey-test-lck"), base_sock)

            # Network state_dir still lands under <local_state_root>/page/<key> without probing the network path.
            mountinfo = Path(tmp) / "mountinfo"
            mountinfo.write_text(
                "1 0 0:1 / / rw - ext4 /dev/sda1 rw\n"
                "2 1 0:2 / /mnt/net rw - nfs4 server:/share rw\n",
                encoding="utf-8",
            )
            net_state = Path("/mnt/net/data/bot-a")
            inspected: list[str] = []
            orig_inspect = fs.inspect

            def spy_inspect(path, *a, **kw):
                inspected.append(str(path))
                return orig_inspect(path, *a, **kw)

            with mock.patch.object(fs, "inspect", side_effect=spy_inspect):
                net_page = place.page_state_dir(net_state, mountinfo=mountinfo, platform="linux")
            self.assertFalse(any(p.startswith("/mnt/net") for p in inspected), inspected)
            self.assertEqual(net_page.parent.name, "page")
            self.assertEqual(net_page.name, place.service_key(net_state, mountinfo=mountinfo))

            # Darwin selects ~/Library/Application Support/Covey/page/<key> when local writable, and falls back when not.
            fake_pw = mock.Mock(pw_dir="/Users/user")

            def fake_inspect_darwin(path, mountinfo=None):
                p = str(path)
                if p.startswith("/Users/user"):
                    return fs.FsInfo(p, "/", "apfs", "local", False, False, False, True, 10 << 30)
                return fs.FsInfo(p, "/", "apfs", "local", False, False, False, True, 2 << 30)

            with mock.patch.object(place.pwd, "getpwuid", return_value=fake_pw), \
                    mock.patch.object(fs, "inspect", side_effect=fake_inspect_darwin):
                darwin_dir = place.page_state_dir(net_state, mountinfo=mountinfo, platform="darwin")
            self.assertEqual(
                darwin_dir,
                Path("/Users/user/Library/Application Support/Covey/page") / place.service_key(net_state, mountinfo=mountinfo),
            )

            # Linux fallback to /var/tmp when pw_dir is on network, then /tmp when /var/tmp is full/unwritable.
            def fake_inspect_fallback(path, mountinfo=None):
                p = str(path)
                if p.startswith("/home/"):
                    return fs.FsInfo(p, "/home", "nfs4", "network", False, False, False, True, 10 << 30)
                if p.startswith("/var/tmp"):
                    return fs.FsInfo(p, "/var/tmp", "ext4", "local", True, False, False, False, 0)
                return fs.FsInfo(p, "/tmp", "tmpfs", "memory", False, False, True, True, 1 << 30)

            with mock.patch.object(place.pwd, "getpwuid", return_value=mock.Mock(pw_dir="/home/user")), \
                    mock.patch.object(fs, "inspect", side_effect=fake_inspect_fallback):
                fb_dir = place.page_state_dir(net_state, mountinfo=mountinfo, platform="linux")
            self.assertEqual(
                fb_dir,
                Path(f"/tmp/covey-state-u{os.getuid()}/page") / place.service_key(net_state, mountinfo=mountinfo),
            )

    def test_v3_ensure_indexes_are_idempotent_and_used_by_query_plans(self):
        expected = {
            "idx_turns_updated",
            "idx_changes_entity_seq",
            "idx_questions_updated",
            "idx_workflows_kind_updated",
        }
        # 1. Offline create_tables() includes all 4 additive indexes.
        with contextlib.closing(sqlite3.connect(":memory:")) as mem:
            schema.create_tables(mem)
            made = {r[0] for r in mem.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
            self.assertTrue(expected.issubset(made), expected - made)

        # 2. Existing v3 DB created without the 4 indexes gets them on migrate() without bumping SCHEMA_VERSION.
        with tempfile.TemporaryDirectory(dir=local_temp_root()) as tmp:
            folder = Path(tmp)
            db_path = folder / place.DATABASE
            conn = sqlite3.connect(str(db_path), isolation_level=None)
            try:
                for _num, stmts in schema.MIGRATIONS:
                    for sql in stmts:
                        conn.execute(sql)
                conn.execute("BEGIN IMMEDIATE")
                conn.executemany(
                    "INSERT OR REPLACE INTO meta(k, v) VALUES (?, ?)",
                    [("schema_version", "3"), ("epoch", "2"), ("generation", "old-v3-gen"), ("min_changes_seq", "1")],
                )
                conn.executemany(
                    "INSERT INTO changes(seq, entity_type, entity_id, op, revision, quiet, payload_json, ts) "
                    "VALUES (?, ?, ?, 'upsert', 1, 0, '{}', ?)",
                    [
                        (7, "turns", "jk_1", time.time()),
                        (8, "workflows", "page_op:op_real", time.time()),
                        (9, "workflows", "pageXop:op_fake", time.time()),
                    ],
                )
                conn.execute("COMMIT")
            finally:
                conn.close()

            opened = db.open_database(folder)
            try:
                self.assertEqual(opened.meta["schema_version"], "3")
                self.assertEqual(opened.epoch, 3)
                self.assertEqual(opened.last_delta_seq, 8)
                self.assertEqual(opened.meta["next_page_op"], "1")
                idx_names = {r[0] for r in opened.conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
                self.assertTrue(expected.issubset(idx_names), expected - idx_names)
                for sql, idx_name in (
                    ("EXPLAIN QUERY PLAN SELECT job_key FROM turns WHERE updated_at >= 1 ORDER BY updated_at DESC LIMIT 10", "idx_turns_updated"),
                    ("EXPLAIN QUERY PLAN SELECT seq FROM changes WHERE entity_type = 'turns' AND seq > 0 ORDER BY seq ASC LIMIT 10", "idx_changes_entity_seq"),
                    ("EXPLAIN QUERY PLAN SELECT token FROM questions WHERE updated_at >= 1 ORDER BY updated_at DESC LIMIT 10", "idx_questions_updated"),
                    ("EXPLAIN QUERY PLAN SELECT wf_id FROM workflows WHERE kind = 'page_op' AND updated_at >= 1 ORDER BY updated_at DESC LIMIT 10", "idx_workflows_kind_updated"),
                ):
                    plan_text = " ".join(r[3] for r in opened.conn.execute(sql).fetchall())
                    self.assertIn(idx_name, plan_text)
            finally:
                opened.close()

            # Reopening again is cleanly idempotent.
            reopened = db.open_database(folder)
            self.addCleanup(reopened.close)
            self.assertEqual(reopened.meta["schema_version"], "3")
            self.assertEqual(reopened.epoch, 4)

    def test_last_delta_seq_tracks_only_non_quiet_pushable_entities_and_rolls_back_on_error(self):
        _, svc, _ = ChangesWatchAndDetailTest._start_local_service(self)
        gen = svc.database.generation
        st0 = client.request(svc.socket, "status")
        self.assertEqual(st0["last_delta_seq"], 0)
        self.assertEqual(
            client.request(svc.socket, "changes.since", {"generation": gen, "after_seq": 0})["last_delta_seq"],
            0,
        )

        # Protected system meta key cannot be overwritten via meta.put or table.upsert.
        for op, args in (
            ("meta.put", {"entries": {"last_delta_seq": "99"}}),
            ("table.upsert", {"table": "meta", "row": {"k": "last_delta_seq", "v": "99"}}),
        ):
            with self.assertRaises(client.Refused) as err:
                client.request(svc.socket, op, args)
            self.assertEqual(err.exception.code, "bad_request")

        # Non-pushable writes (kv_settings, turn_steps, non-page_op workflows) and quiet writes do NOT advance last_delta_seq.
        now = time.time()
        client.request(svc.socket, "kv.put", {"namespace": "page", "key": "bridge", "value": {"ts": now}})
        client.request(
            svc.socket,
            "table.upsert",
            {"table": "turn_steps", "row": {"job_key": "j1", "step_seq": 1, "kind": "tool", "payload_json": "{}", "ts": now}},
        )
        client.request(
            svc.socket,
            "table.upsert",
            {"table": "workflows", "row": {"kind": "other", "wf_id": "w1", "state": "open", "payload_json": "{}"}},
        )
        client.request(
            svc.socket,
            "table.upsert",
            {"table": "turns", "quiet": True, "row": {"job_key": "j_quiet", "topic_id": "t1", "status": "done"}},
        )
        self.assertEqual(client.request(svc.socket, "status")["last_delta_seq"], 0)

        # Pushable non-quiet writes (turns, checkpoints, topics, questions, workflows page_op) advance last_delta_seq.
        for table, row in (
            ("turns", {"job_key": "j_live", "topic_id": "t1", "status": "running"}),
            ("checkpoints", {"job_key": "j_live", "topic_id": "t1", "phase": "p", "payload_json": "{}"}),
            ("topics", {"topic_id": "t1", "title": "Topic 1"}),
            ("questions", {"token": "q1", "topic_id": "t1", "status": "pending"}),
        ):
            res = client.request(svc.socket, "table.upsert", {"table": table, "row": row})
            self.assertGreater(res["seq"], 0)
            self.assertEqual(client.request(svc.socket, "status")["last_delta_seq"], res["seq"])

        op_res = client.request(
            svc.socket,
            "page_op.put",
            {"op_id": "op_delta_1", "topic_id": "t1", "kind": "say", "req_hash": "h1", "payload": {"text": "hi"}},
        )
        delta_seq = op_res["seq"]
        self.assertEqual(client.request(svc.socket, "status")["last_delta_seq"], delta_seq)
        since = client.request(svc.socket, "changes.since", {"generation": gen, "after_seq": 0})
        self.assertEqual(since["last_delta_seq"], delta_seq)
        watched = client.changes_watch(svc.socket, gen, after_seq=delta_seq - 1, wait_ms=0)
        self.assertEqual(watched["last_delta_seq"], delta_seq)

        # Trailing heartbeat/step does NOT move last_delta_seq past delta_seq.
        hb = client.request(svc.socket, "kv.put", {"namespace": "page", "key": "bridge", "value": {"ts": now + 10}})
        self.assertGreater(hb["seq"], delta_seq)
        self.assertEqual(client.request(svc.socket, "status")["last_delta_seq"], delta_seq)

        # Rolled-back tx.batch restores in-memory and on-disk last_delta_seq.
        with self.assertRaises(client.Refused) as rolled:
            client.request(
                svc.socket,
                "tx.batch",
                {
                    "ops": [
                        {"op": "upsert", "args": {"table": "topics", "row": {"topic_id": "t_rb", "title": "RB"}}},
                        {"op": "upsert", "args": {"table": "turns", "expect_rev": 999, "row": {"job_key": "j_live", "topic_id": "t1", "status": "done"}}},
                    ]
                },
            )
        self.assertEqual(rolled.exception.code, "conflict")
        self.assertEqual(client.request(svc.socket, "status")["last_delta_seq"], delta_seq)
        self.assertEqual(
            client.request(svc.socket, "meta.get", {"keys": ["last_delta_seq"]})["entries"]["last_delta_seq"],
            str(delta_seq),
        )

    def test_page_op_put_atomic_concurrency_conflict_validation_and_restart_persistence(self):
        home = local_home(self)
        proc = home.serve()
        home.ping(proc.pid)

        # 20 concurrent threads racing on the exact same op_id allocate only 1 monotonic n.
        barrier = threading.Barrier(20)
        results: list[dict] = []
        errors: list[Exception] = []
        lock = threading.Lock()

        def worker() -> None:
            cli = client.Client(home.socket, "race")
            try:
                barrier.wait(timeout=10.0)
                ans = cli.call(
                    "page_op.put",
                    {
                        "op_id": "op_race_shared_001",
                        "topic_id": "t_race",
                        "kind": "say",
                        "req_hash": "hash-race-1",
                        "payload": {"text": "hello"},
                        "created_at": 1700000000.5,
                    },
                    timeout=10.0,
                )
                with lock:
                    results.append(ans)
            except Exception as exc:  # noqa: BLE001
                with lock:
                    errors.append(exc)
            finally:
                cli.close()

        threads = [threading.Thread(target=worker) for _ in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(15.0)
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 20)
        fresh = [r for r in results if not r["duplicate"]]
        dups = [r for r in results if r["duplicate"]]
        self.assertEqual((len(fresh), len(dups)), (1, 19))
        self.assertGreater(fresh[0]["seq"], 0)
        self.assertTrue(all(r["seq"] == 0 for r in dups))
        ns = {json.loads(r["row"]["payload_json"])["n"] for r in results}
        self.assertEqual(ns, {1})
        stored_doc = json.loads(fresh[0]["row"]["payload_json"])
        self.assertEqual(
            stored_doc,
            {"n": 1, "kind": "say", "req_hash": "hash-race-1", "payload": {"text": "hello"}, "message": None},
        )
        self.assertEqual(fresh[0]["row"]["state"], "accepted")

        # Same op_id with different req_hash raises conflict without consuming next_page_op.
        with self.assertRaises(client.Refused) as conflict_err:
            client.request(
                home.socket,
                "page_op.put",
                {"op_id": "op_race_shared_001", "topic_id": "t_race", "kind": "say", "req_hash": "hash-diff", "payload": {"text": "other"}},
            )
        self.assertEqual(conflict_err.exception.code, "conflict")

        # Bad arguments are rejected with bad_request and do not consume next_page_op.
        for bad in (
            {"op_id": "", "topic_id": "t", "kind": "say", "req_hash": "h", "payload": {}},
            {"op_id": "op_bad_1", "topic_id": "", "kind": "say", "req_hash": "h", "payload": {}},
            {"op_id": "op_bad_2", "topic_id": "t", "kind": "", "req_hash": "h", "payload": {}},
            {"op_id": "op_bad_3", "topic_id": "t", "kind": "say", "req_hash": "", "payload": {}},
            {"op_id": "op_bad_4", "topic_id": "t", "kind": "say", "req_hash": "h", "payload": ["not-dict"]},
            {"op_id": "op_bad_5", "topic_id": "t", "kind": "say", "req_hash": "h", "payload": {"x": float("nan")}},
            {"op_id": "op_bad_6", "topic_id": "t", "kind": "say", "req_hash": "h", "payload": {}, "created_at": float("inf")},
        ):
            with self.assertRaises(client.Refused) as bad_err:
                client.request(home.socket, "page_op.put", bad)
            self.assertEqual(bad_err.exception.code, "bad_request")

        # Restart service and verify next_page_op continues monotonically from 2 (never resets to 1).
        client.request(home.socket, "drain", {"by": "restart-test"})
        self.assertEqual(proc.wait(10), 0)
        proc2 = home.serve()
        home.ping(proc2.pid)
        second = client.request(
            home.socket,
            "page_op.put",
            {"op_id": "op_after_restart_002", "topic_id": "t_race", "kind": "stop", "req_hash": "hash-2", "payload": {"target_job_id": "42"}},
        )
        self.assertFalse(second["duplicate"])
        self.assertEqual(json.loads(second["row"]["payload_json"])["n"], 2)
        self.assertEqual(
            client.request(home.socket, "meta.get", {"keys": ["next_page_op"]})["entries"]["next_page_op"],
            "3",
        )

    def test_24h_cleanup_trims_changes_steps_and_terminal_page_ops_without_touching_live_ops_or_appending_changes(self):
        _, svc, _ = ChangesWatchAndDetailTest._start_local_service(self)
        now = time.time()
        old = now - 25 * 3600.0
        fresh = now - 60.0

        # Seed old and fresh rows across turn_steps, page_op workflows (all 6 states), non-page_op workflows, and turns.
        for state_name in ("accepted", "running", "done", "failed", "expired", "uncertain"):
            client.request(
                svc.socket,
                "table.upsert",
                {
                    "table": "workflows",
                    "row": {
                        "kind": "page_op",
                        "wf_id": f"old_{state_name}",
                        "topic_id": "t1",
                        "state": state_name,
                        "payload_json": json.dumps({"n": 1, "kind": "say", "req_hash": state_name, "payload": {}, "message": None}),
                        "created_at": old,
                        "updated_at": old,
                    },
                },
            )
            client.request(
                svc.socket,
                "table.upsert",
                {
                    "table": "workflows",
                    "row": {
                        "kind": "page_op",
                        "wf_id": f"fresh_{state_name}",
                        "topic_id": "t1",
                        "state": state_name,
                        "payload_json": json.dumps({"n": 2, "kind": "say", "req_hash": state_name, "payload": {}, "message": None}),
                        "created_at": fresh,
                        "updated_at": fresh,
                    },
                },
            )
        # Non-page_op workflow with old updated_at must NEVER be deleted.
        client.request(
            svc.socket,
            "table.upsert",
            {
                "table": "workflows",
                "row": {"kind": "memory_log", "wf_id": "old_other", "topic_id": "t1", "state": "done", "payload_json": "{}", "updated_at": old},
            },
        )
        # Old and fresh turn_steps.
        client.request(
            svc.socket,
            "table.upsert",
            {"table": "turn_steps", "row": {"job_key": "jk_old", "step_seq": 1, "kind": "tool", "payload_json": "{}", "ts": old}},
        )
        client.request(
            svc.socket,
            "table.upsert",
            {"table": "turn_steps", "row": {"job_key": "jk_fresh", "step_seq": 1, "kind": "tool", "payload_json": "{}", "ts": fresh}},
        )

        # Backdate first 5 changes rows to old; record seq ceiling and last_delta_seq before cleanup.
        def backdate_changes() -> dict:
            svc.database.conn.execute("BEGIN IMMEDIATE")
            svc.database.conn.execute("UPDATE changes SET ts = ? WHERE seq <= 5", (old,))
            svc.database.conn.execute("COMMIT")
            return {
                "latest": svc.database.latest_change_seq(),
                "last_delta": svc.database.last_delta_seq,
                "total": svc.database.conn.execute("SELECT COUNT(*) FROM changes").fetchone()[0],
            }

        before = svc.on_database("backdate", backdate_changes)[0]

        # Run tick() with CLEANUP_INTERVAL=0 to trigger cleanup.
        with mock.patch.object(server, "CLEANUP_INTERVAL", 0.0):
            svc.on_database("tick_cleanup", lambda: svc.tick() or {})

        after_status = client.request(svc.socket, "status")
        # 1. min_changes_seq advanced to 6; latest_seq did NOT grow (zero changes rows written for deleted steps/ops!).
        self.assertEqual(
            client.request(svc.socket, "meta.get", {"keys": ["min_changes_seq"]})["entries"]["min_changes_seq"],
            "6",
        )
        since_after = client.request(svc.socket, "changes.since", {"generation": svc.database.generation, "after_seq": 5})
        self.assertEqual(since_after["latest_seq"], before["latest"])
        self.assertEqual(len(since_after["rows"]), before["total"] - 5)
        self.assertEqual(after_status["last_delta_seq"], before["last_delta"])
        with self.assertRaises(client.Refused) as trimmed:
            client.request(svc.socket, "changes.since", {"generation": svc.database.generation, "after_seq": 4})
        self.assertEqual(trimmed.exception.code, "cursor_expired")

        # 2. Expired turn_steps deleted; fresh turn_steps kept.
        steps = client.request(svc.socket, "table.list", {"table": "turn_steps"})["rows"]
        self.assertEqual([s["job_key"] for s in steps], ["jk_fresh"])

        # 3. Only old terminal page_op rows deleted; accepted/running, fresh terminal rows, and other workflow kinds survive.
        wfs = client.request(svc.socket, "table.list", {"table": "workflows"})["rows"]
        remaining = {(w["kind"], w["wf_id"]) for w in wfs}
        for state_name in ("done", "failed", "expired", "uncertain"):
            self.assertNotIn(("page_op", f"old_{state_name}"), remaining)
            self.assertIn(("page_op", f"fresh_{state_name}"), remaining)
        for live_state in ("accepted", "running"):
            self.assertIn(("page_op", f"old_{live_state}"), remaining)
            self.assertIn(("page_op", f"fresh_{live_state}"), remaining)
        self.assertIn(("memory_log", "old_other"), remaining)

        # 4. Deleting ALL remaining changes rows advances min_changes_seq to latest + 1 seamlessly.
        def backdate_all() -> dict:
            svc.database.conn.execute("BEGIN IMMEDIATE")
            svc.database.conn.execute("UPDATE changes SET ts = ?", (old,))
            svc.database.conn.execute("COMMIT")
            return {}

        svc.on_database("backdate_all", backdate_all)
        with mock.patch.object(server, "CLEANUP_INTERVAL", 0.0):
            svc.on_database("tick_cleanup_all", lambda: svc.tick() or {})
        self.assertEqual(
            client.request(svc.socket, "meta.get", {"keys": ["min_changes_seq"]})["entries"]["min_changes_seq"],
            str(before["latest"] + 1),
        )
        empty_ok = client.request(svc.socket, "changes.since", {"generation": svc.database.generation, "after_seq": before["latest"]})
        self.assertEqual(empty_ok["rows"], [])

    def test_cleanup_watermark_handles_ts_seq_inversion_without_false_cursor_expiry(self):
        _, svc, _ = ChangesWatchAndDetailTest._start_local_service(self)
        gen = svc.database.generation
        now = time.time()
        old = now - 25 * 3600.0
        fresh = now - 60.0

        for idx in (1, 2, 3):
            res = client.request(
                svc.socket,
                "table.upsert",
                {"table": "topics", "row": {"topic_id": f"t_inv_{idx}", "title": f"Topic {idx}"}},
            )
            self.assertEqual(res["seq"], idx)

        # Case A: high seq has old ts while lower seqs have fresh ts (clock rollback or out-of-order import).
        def invert_tail() -> dict:
            svc.database.conn.execute("BEGIN IMMEDIATE")
            svc.database.conn.execute("UPDATE changes SET ts = ? WHERE seq IN (1, 2)", (fresh,))
            svc.database.conn.execute("UPDATE changes SET ts = ? WHERE seq = 3", (old,))
            svc.database.conn.execute("COMMIT")
            return {}

        svc.on_database("invert_tail", invert_tail)
        with mock.patch.object(server, "CLEANUP_INTERVAL", 0.0):
            svc.on_database("tick_cleanup_inv_a", lambda: svc.tick() or {})

        live_a = svc.on_database(
            "live_a",
            lambda: {"seqs": [int(r[0]) for r in svc.database.conn.execute("SELECT seq FROM changes ORDER BY seq")]},
        )[0]["seqs"]
        self.assertEqual(live_a, [1, 2])
        min_a = int(client.request(svc.socket, "meta.get", {"keys": ["min_changes_seq"]})["entries"]["min_changes_seq"])
        self.assertLessEqual(min_a, live_a[0])
        self.assertEqual(min_a, 1)
        since_a0 = client.request(svc.socket, "changes.since", {"generation": gen, "after_seq": 0})
        self.assertEqual([r["seq"] for r in since_a0["rows"]], [1, 2])
        since_a1 = client.request(svc.socket, "changes.since", {"generation": gen, "after_seq": 1})
        self.assertEqual([r["seq"] for r in since_a1["rows"]], [2])

        # Case B: both prefix low seq and tail high seq are expired while middle seq stays fresh.
        r4 = client.request(
            svc.socket,
            "table.upsert",
            {"table": "topics", "row": {"topic_id": "t_inv_4", "title": "Topic 4"}},
        )
        self.assertEqual(r4["seq"], 4)

        def invert_prefix_and_tail() -> dict:
            svc.database.conn.execute("BEGIN IMMEDIATE")
            svc.database.conn.execute("UPDATE changes SET ts = ? WHERE seq IN (1, 4)", (old,))
            svc.database.conn.execute("UPDATE changes SET ts = ? WHERE seq = 2", (fresh,))
            svc.database.conn.execute("COMMIT")
            return {}

        svc.on_database("invert_prefix_and_tail", invert_prefix_and_tail)
        with mock.patch.object(server, "CLEANUP_INTERVAL", 0.0):
            svc.on_database("tick_cleanup_inv_b", lambda: svc.tick() or {})

        live_b = svc.on_database(
            "live_b",
            lambda: {"seqs": [int(r[0]) for r in svc.database.conn.execute("SELECT seq FROM changes ORDER BY seq")]},
        )[0]["seqs"]
        self.assertEqual(live_b, [2])
        min_b = int(client.request(svc.socket, "meta.get", {"keys": ["min_changes_seq"]})["entries"]["min_changes_seq"])
        self.assertEqual(min_b, 2)
        since_b1 = client.request(svc.socket, "changes.since", {"generation": gen, "after_seq": 1})
        self.assertEqual([r["seq"] for r in since_b1["rows"]], [2])
        with self.assertRaises(client.Refused) as expired_b0:
            client.request(svc.socket, "changes.since", {"generation": gen, "after_seq": 0})
        self.assertEqual(expired_b0.exception.code, "cursor_expired")

        # Case C: emptying the entire changes table still advances min_changes_seq to latest + 1.
        r5 = client.request(
            svc.socket,
            "table.upsert",
            {"table": "topics", "row": {"topic_id": "t_inv_5", "title": "Topic 5"}},
        )
        latest = r5["seq"]
        self.assertEqual(latest, 5)

        def expire_all() -> dict:
            svc.database.conn.execute("BEGIN IMMEDIATE")
            svc.database.conn.execute("UPDATE changes SET ts = ?", (old,))
            svc.database.conn.execute("COMMIT")
            return {}

        svc.on_database("expire_all", expire_all)
        with mock.patch.object(server, "CLEANUP_INTERVAL", 0.0):
            svc.on_database("tick_cleanup_inv_c", lambda: svc.tick() or {})

        remaining_c = svc.on_database(
            "remaining_c",
            lambda: {"count": int(svc.database.conn.execute("SELECT COUNT(*) FROM changes").fetchone()[0])},
        )[0]["count"]
        self.assertEqual(remaining_c, 0)
        min_c = int(client.request(svc.socket, "meta.get", {"keys": ["min_changes_seq"]})["entries"]["min_changes_seq"])
        self.assertEqual(min_c, latest + 1)
        since_c = client.request(svc.socket, "changes.since", {"generation": gen, "after_seq": latest})
        self.assertEqual(since_c["rows"], [])
        with self.assertRaises(client.Refused) as expired_c:
            client.request(svc.socket, "changes.since", {"generation": gen, "after_seq": latest - 1})
        self.assertEqual(expired_c.exception.code, "cursor_expired")


if __name__ == "__main__":
    unittest.main()
