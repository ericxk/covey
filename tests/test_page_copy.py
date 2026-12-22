"""Unit and real-process end-to-end tests for async replica push into the host-local page database."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock

from covey.app.turns import detached
from covey.app.web import web_sync as app_web_sync
from covey.core import page_copy, state as core_state, store as core_store, trace_store
from covey.state import client, place
from support.checkout import local_checkout

OWNER_CHAT = "oc_owner_page_copy"
GROUP_CHAT = "oc_group_page_copy"


def _seed_owner(state_dir: Path, chat_id: str = OWNER_CHAT) -> None:
    (state_dir / "jobs").mkdir(parents=True, exist_ok=True)
    (state_dir / "questions").mkdir(parents=True, exist_ok=True)
    (state_dir / "traces").mkdir(parents=True, exist_ok=True)
    (state_dir / "owner-chat.json").write_text(
        json.dumps({"chat_id": chat_id}, ensure_ascii=False),
        encoding="utf-8",
    )


def _start_page_db(state_dir: Path, lock_root: str) -> tuple[subprocess.Popen, Path, Path]:
    page_dir = place.page_state_dir(state_dir)
    place.ensure_private_dir(page_dir, allow_unsticky_parent=page_dir.parts[:2] == ("/", "tmp"))
    place.ensure_private_dir(place.folder(page_dir), allow_unsticky_parent=page_dir.parts[:2] == ("/", "tmp"))
    sock = place.page_socket_path(state_dir, lock_root)
    checkout = local_checkout()
    env = {**os.environ, "PYTHONPATH": str(checkout), "COVEY_LOCK_ROOT": lock_root}
    proc = subprocess.Popen(
        [
            sys.executable,
            "-B",
            str(checkout / "bin" / "covey_state.py"),
            "serve",
            "--state-dir",
            str(page_dir),
            "--lock-root",
            lock_root,
        ],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )
    deadline = time.monotonic() + 30.0
    while time.monotonic() < deadline:
        if sock.exists():
            try:
                client.ping(sock, timeout=1.0)
                return proc, page_dir, sock
            except (client.Unreachable, client.Refused, OSError):
                pass
        if proc.poll() is not None:
            err = proc.stderr.read() if proc.stderr else ""
            raise RuntimeError(f"page DB exited early rc={proc.returncode}: {err}")
        time.sleep(0.05)
    proc.terminate()
    raise TimeoutError("page DB failed to become ready in 30s")


def _stop_proc(proc: subprocess.Popen | None) -> None:
    if proc is None:
        return
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5.0)
    if proc.stderr:
        proc.stderr.close()


def _wait_until(predicate, timeout: float = 5.0, interval: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


class PageCopyUnitTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="covey-pc-unit-", dir="/var/tmp"))
        self.state_dir = self.base / "state"
        self.state_dir.mkdir(mode=0o700)
        _seed_owner(self.state_dir)

    def tearDown(self):
        page_copy.stop(0.2)
        shutil.rmtree(self.base, ignore_errors=True)

    def test_encode_turn_row_normalization_and_single_domain(self):
        rec = {
            "key": "om_turn_1",
            "job_id": 42,
            "topic_id": "topic_a",
            "chat_id": OWNER_CHAT,
            "status": "cancel_requested",
            "execution_status": "cancelled",
            "cancel_requested_by": "owner",
            "model": "claude-opus-4-6",
            "revision": 7,
            "user_text": "请检查",
            "final_text": "这是最终回复",
            "created_at": "2026-12-22T10:00:00Z",
            "updated_at": "2026-12-22T10:05:30Z",
        }
        row, src = page_copy.encode_turn_row("om_turn_1", rec)
        self.assertEqual(src, 7)
        self.assertEqual(row["status"], "cancelled")
        self.assertIsInstance(row["updated_at"], float)
        self.assertGreater(row["updated_at"], row["created_at"])
        self.assertEqual(row["final_text"], "这是最终回复")
        # Single write domain: turns never writes checkpoint/step/live_state columns.
        for forbidden in ("phase", "plan", "next_step", "steps_rev", "live_state_json"):
            self.assertNotIn(forbidden, row)
        payload = json.loads(row["payload_json"])
        self.assertEqual(payload["src"], 7)
        self.assertEqual(payload["user_text"], "请检查")
        self.assertTrue(payload["status_message"])

        running_row, _ = page_copy.encode_turn_row("om_turn_2", {**rec, "status": "running", "execution_status": ""})
        self.assertEqual(running_row["final_text"], "")

    def test_encode_checkpoint_row_and_dedup_sig(self):
        cp = {
            "phase": "跑全量检查",
            "next_step": "提交分支",
            "requires_user": False,
            "steps": [{"title": "第一步", "state": "done"}, {"title": "第二步", "state": "doing"}],
            "updated_at": "2026-12-22T10:10:00Z",
        }
        row1, sig1 = page_copy.encode_checkpoint_row("om_turn_1", "topic_a", cp, now=1000.0)
        row2, sig2 = page_copy.encode_checkpoint_row(
            "om_turn_1", "topic_a", {**cp, "updated_at": "2026-12-22T10:12:00Z"}, now=1120.0,
        )
        self.assertEqual(sig1, sig2)
        self.assertEqual(row1["phase"], "跑全量检查")
        self.assertEqual(row1["next_step"], "提交分支")
        self.assertEqual(row1["requires_user"], 0)
        self.assertEqual(json.loads(row1["payload_json"])["plan"], [
            {"title": "第一步", "status": "done"},
            {"title": "第二步", "status": "doing"},
        ])

    def test_encode_question_row_rehold_precedence_and_scrubbing(self):
        base_q = {
            "token": "qtok_1",
            "topic_id": "topic_a",
            "chat_id": OWNER_CHAT,
            "job_id": 11,
            "job_key": "om_turn_1",
            "status": "pending",
            "revision": 3,
            "created_at": 1700000000.0,
            "question_message_id": "om_card_1",
            "card_id": "card_secret",
            "mirror_message_id": "om_mirror",
            "live_question_proof": {"raw": "secret"},
            "backend_request_id": "req_99",
            "dedup": {"x": 1},
            "summary": "见 /home/tiger/incoming_media/pic.png 说明",
            "questions": [{
                "id": "q1",
                "question": "选哪个？参见 /Users/alice/work/secret/file.py",
                "context": "附 /tmp/work/incoming_media/a.png",
                "options": [
                    {"label": "方案 A（推荐）", "description": "看 /home/user/foo.txt", "cost_if_not": "慢"},
                    {"label": "方案 B", "description": "备选"},
                ],
            }],
        }
        # 1. display_pending=True and not held -> skipped.
        row, _ = page_copy.encode_question_row(
            self.state_dir, "qtok_1", {**base_q, "display_pending": True}, exists_in_db=False,
        )
        self.assertIsNone(row)

        # 2. triage.held and NOT in DB -> skipped.
        held_q = {**base_q, "display_pending": True, "triage": {"state": "held", "project": "p1"}}
        row, _ = page_copy.encode_question_row(self.state_dir, "qtok_1", held_q, exists_in_db=False)
        self.assertIsNone(row)

        # 3. custody._rehold: BOTH display_pending=True AND triage.held, already in DB -> page_status='held' in place!
        row, src = page_copy.encode_question_row(self.state_dir, "qtok_1", held_q, exists_in_db=True)
        self.assertIsNotNone(row)
        self.assertEqual(src, 3)
        payload = json.loads(row["payload_json"])
        self.assertEqual(payload["page_status"], "held")
        self.assertIsNone(row["live_question_proof_raw_json"])
        for forbidden in ("card_id", "mirror_message_id", "live_question_proof", "backend_request_id", "dedup"):
            self.assertNotIn(forbidden, payload)
        self.assertNotIn("/Users/alice/", payload["questions"][0]["question"])
        self.assertNotIn("/home/tiger/incoming_media/", payload["summary"])
        self.assertNotIn("/tmp/work/incoming_media/", payload["questions"][0]["context"])
        self.assertNotIn("/home/user/foo.txt", payload["questions"][0]["options"][0]["description"])

        # 4. Normal open question.
        open_row, _ = page_copy.encode_question_row(self.state_dir, "qtok_1", base_q, exists_in_db=False)
        self.assertIsNotNone(open_row)
        self.assertEqual(json.loads(open_row["payload_json"])["page_status"], "open")

    def test_write_hook_zero_disk_io_and_zero_json_decode_on_writer_thread(self):
        copier = page_copy.PageCopier(self.state_dir, role="bridge", lock_root=str(self.base / "locks"))
        jobs_dir = self.state_dir / "jobs"
        q_dir = self.state_dir / "questions"
        raw_job = json.dumps({"chat_id": OWNER_CHAT, "status": "running", "revision": 2}).encode("utf-8")
        raw_q = json.dumps({"chat_id": OWNER_CHAT, "status": "pending", "revision": 1}).encode("utf-8")

        with mock.patch("json.loads", side_effect=AssertionError("writer thread must not decode JSON")), \
                mock.patch("os.stat", side_effect=AssertionError("writer thread must not stat")), \
                mock.patch("pathlib.Path.read_text", side_effect=AssertionError("writer thread must not read disk")), \
                mock.patch("pathlib.Path.exists", side_effect=AssertionError("writer thread must not check disk")):
            t0 = time.perf_counter()
            # Case A: live_channel off -> carried_record only has {"revision": ...} (no chat_id)
            copier.on_state_write(jobs_dir, "om_a.json", raw_job, {"revision": 2})
            # Case B: write_private_text -> carried_record is None
            copier.on_state_write(q_dir, "qtok_a.json", raw_q, None)
            # Case C: group chat with full carried_record -> dropped immediately on writer thread
            copier.on_state_write(jobs_dir, "om_grp.json", b"{}", {"chat_id": GROUP_CHAT, "revision": 1})
            # Case D: unrelated folder -> ignored immediately
            copier.on_state_write(self.state_dir / "topics", "x.json", b"{}", {"chat_id": OWNER_CHAT})
            elapsed_ms = (time.perf_counter() - t0) * 1000.0

        self.assertIn("om_a.json", copier._pending_turns)
        self.assertNotIn("om_grp.json", copier._pending_turns)
        self.assertIn("qtok_a.json", copier._pending_questions)
        self.assertLess(elapsed_ms, 5.0)

    def test_web_sync_mark_sent_enqueues_private_topic_async_without_uds(self):
        copier = page_copy.PageCopier(self.state_dir, role="bridge", lock_root=str(self.base / "locks"))
        with mock.patch.object(page_copy, "_ACTIVE", copier):
            runtime = SimpleNamespace(log=lambda *a, **kw: None, shutdown=threading.Event())
            env = SimpleNamespace(state_dir=self.state_dir, topics=None, runtime=runtime)
            sync = app_web_sync.WebSync(runtime, env, lambda *a, **kw: None)
            items = [
                {
                    "type": "topic",
                    "key": "topic_priv",
                    "rev": "r1",
                    "ver": 1,
                    "data": {
                        "number": 88,
                        "title": "私聊话题标题",
                        "kind": "topic",
                        "project_key": "proj_1",
                        "custody": "delegated",
                        "caps": {"readonly_reason": "archived"},
                        "updated_at": 1700001000.0,
                    },
                },
                {
                    "type": "topic",
                    "key": "topic_grp",
                    "rev": "r2",
                    "ver": 2,
                    "data": {
                        "number": 89,
                        "title": "群聊话题",
                        "kind": "topic",
                        "chat": {"id": GROUP_CHAT},
                        "updated_at": 1700001001.0,
                    },
                },
            ]
            with mock.patch.object(copier._client, "call", side_effect=AssertionError("mark_sent must never call UDS")):
                with sync.backlog_lock:
                    sync.mark_sent(items)

        self.assertIn("topic_priv", copier._pending_topics)
        self.assertNotIn("topic_grp", copier._pending_topics)
        self.assertEqual(copier._pending_topics["topic_priv"]["topic_number"], 88)
        self.assertEqual(copier._pending_topics["topic_priv"]["retired"], "archived")
        self.assertEqual(copier._pending_topics["topic_priv"]["custody"], "delegated")

    def test_pending_queue_coalescing_keeps_higher_revision_and_ignores_empty_note(self):
        copier = page_copy.PageCopier(self.state_dir, role="bridge", lock_root=str(self.base / "locks"))
        jobs_dir = self.state_dir / "jobs"
        q_dir = self.state_dir / "questions"
        newer_job = {"chat_id": OWNER_CHAT, "status": "done", "revision": 12}
        older_job = {"chat_id": OWNER_CHAT, "status": "running", "revision": 3}
        copier.on_state_write(jobs_dir, "om_rev.json", json.dumps(newer_job).encode("utf-8"), newer_job)
        copier.on_state_write(jobs_dir, "om_rev.json", json.dumps(older_job).encode("utf-8"), older_job)
        copier.note_record("jobs", "om_rev.json")  # empty (None, None) must not erase newer payload
        self.assertEqual(copier._pending_turns["om_rev.json"][0]["revision"], 12)
        self.assertEqual(copier._pending_turns["om_rev.json"][0]["status"], "done")

        newer_q = {"chat_id": OWNER_CHAT, "status": "answered", "revision": 7}
        older_q = {"chat_id": OWNER_CHAT, "status": "pending", "revision": 2}
        copier.on_state_write(q_dir, "qtok_rev.json", json.dumps(newer_q).encode("utf-8"), newer_q)
        copier.on_state_write(q_dir, "qtok_rev.json", json.dumps(older_q).encode("utf-8"), older_q)
        copier.on_store_listen("questions", "qtok_rev.json")
        self.assertEqual(copier._pending_questions["qtok_rev.json"][0]["revision"], 7)

    def test_start_catches_bad_lock_root_and_runner_skips_version_probe(self):
        logged: list[str] = []
        too_long_lock_root = "/var/tmp/" + ("x" * 120)
        res = page_copy.start(self.state_dir, role="runner", log=logged.append, lock_root=too_long_lock_root)
        self.assertIsNone(res)
        self.assertTrue(any("page_copy start failed" in line for line in logged))

        with mock.patch.object(page_copy, "_detect_bridge_version", side_effect=AssertionError("runner must skip version probe")):
            runner_copier = page_copy.PageCopier(self.state_dir, role="runner", lock_root=str(self.base / "locks"))
        self.assertEqual(runner_copier._version, "")

    def test_incremental_reconcile_requires_two_consecutive_slow_runs_before_backoff(self):
        copier = page_copy.PageCopier(self.state_dir, role="bridge", lock_root=str(self.base / "locks"))
        now_box = [100.0]
        step_box = [0.3]  # 2 _call() invocations per reconcile -> 0.6s total (>0.5s)

        def _fake_call(*_args, **_kwargs):
            now_box[0] += step_box[0]
            return {"rows": []}

        with mock.patch.object(copier, "_call", side_effect=_fake_call), \
                mock.patch.object(page_copy.time, "monotonic", side_effect=lambda: now_box[0]):
            first = copier.run_incremental_reconcile_once()
            now_box[0] = 200.0
            step_box[0] = 0.35
            second = copier.run_incremental_reconcile_once()
            now_box[0] = 300.0
            step_box[0] = 0.05
            third = copier.run_incremental_reconcile_once()
        self.assertFalse(first["degraded"])
        self.assertTrue(second["degraded"])
        self.assertFalse(third["degraded"])

    def test_retry_reenqueue_preserves_newer_queued_bytes_when_revisions_unknown(self):
        """R2 cleanup #3: retry re-enqueue keeps newer bytes in queue when parsed record objects are absent."""
        copier = page_copy.PageCopier(self.state_dir, role="bridge", lock_root=str(self.base / "locks"))
        old_raw = json.dumps({"chat_id": OWNER_CHAT, "status": "running", "revision": 5}).encode("utf-8")
        new_raw = json.dumps({"chat_id": OWNER_CHAT, "status": "done", "revision": 6}).encode("utf-8")

        def _fail_and_enqueue_newer(name, _rec, _raw, _owner, **_kw):
            copier.on_state_write(self.state_dir / "jobs", name, new_raw, None)
            return False

        copier._push_turn_item = _fail_and_enqueue_newer
        copier.on_state_write(self.state_dir / "jobs", "om_bytes.json", old_raw, None)
        copier._drain_pending(time.monotonic())
        _, queued_raw = copier._pending_turns["om_bytes.json"]
        self.assertEqual(json.loads(queued_raw)["revision"], 6)

    def test_fill_topics_yields_after_chunk_time_budget(self):
        """R3 suggestion: _fill_topics stops once TOPIC_CHUNK_SECONDS elapses and leaves remaining topics for the next chunk."""
        copier = page_copy.PageCopier(self.state_dir, role="bridge", lock_root=str(self.base / "locks"))
        tids = [f"t_budget_{i}" for i in range(10)]
        for tid in tids:
            (self.state_dir / "topics" / tid).mkdir(parents=True, exist_ok=True)
            (self.state_dir / "topics" / tid / "topic.json").write_text(
                json.dumps({"topic_id": tid, "chat_id": OWNER_CHAT, "topic_number": 1, "custom_title": tid}),
                encoding="utf-8",
            )
        now_box = [100.0]
        orig_meta = copier._disk_topic_meta

        def _slow_meta(tid, owner, desk_entries):
            now_box[0] += 0.08  # 2 topics = 0.16s > TOPIC_CHUNK_SECONDS (0.15s)
            return orig_meta(tid, owner, desk_entries)

        with mock.patch.object(copier, "_list_by_keys", return_value={}), \
                mock.patch.object(copier, "_disk_topic_meta", side_effect=_slow_meta), \
                mock.patch.object(copier, "_tx_batch_chunked") as batch_mock, \
                mock.patch.object(page_copy.time, "monotonic", side_effect=lambda: now_box[0]):
            looked, pushed = copier._fill_topics(tids, OWNER_CHAT)

        self.assertEqual(looked, 2)
        self.assertEqual(pushed, 2)
        batch_mock.assert_called_once()
        self.assertEqual(len(batch_mock.call_args[0][0]), 2)


class PageCopyE2ETest(unittest.TestCase):
    """Real-process end-to-end verification covering all 5 scenarios from Covey 2.0 Package 1."""

    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="covey-pc-e2e-", dir="/var/tmp"))
        self.state_dir = self.base / "state"
        self.state_dir.mkdir(mode=0o700)
        self.lock_root = str(self.base / "locks")
        os.makedirs(self.lock_root, mode=0o700, exist_ok=True)
        _seed_owner(self.state_dir)
        self._old_lock_root = os.environ.get("COVEY_LOCK_ROOT")
        os.environ["COVEY_LOCK_ROOT"] = self.lock_root
        self.db_proc: subprocess.Popen | None = None
        self.page_dir: Path | None = None
        self.sock: Path | None = None

    def tearDown(self):
        page_copy.stop(0.3)
        _stop_proc(self.db_proc)
        if self._old_lock_root is None:
            os.environ.pop("COVEY_LOCK_ROOT", None)
        else:
            os.environ["COVEY_LOCK_ROOT"] = self._old_lock_root
        if self.page_dir is not None:
            shutil.rmtree(self.page_dir, ignore_errors=True)
        shutil.rmtree(self.base, ignore_errors=True)

    def _boot_db(self) -> client.Client:
        self.db_proc, self.page_dir, self.sock = _start_page_db(self.state_dir, self.lock_root)
        cli = client.Client(self.sock, "e2e-verify")
        self.addCleanup(cli.close)
        return cli

    def test_e2e_1_ten_runners_visible_without_bridge(self):
        """E2E-1: 10 real runner subprocesses push turns, checkpoints, steps, and native questions while Bridge is dead."""
        verify = self._boot_db()
        worker_script = self.base / "sim_runner.py"
        worker_script.write_text(
            "\n".join([
                "import json, sys, time",
                "from pathlib import Path",
                "from types import SimpleNamespace",
                "from covey.app.turns import live",
                "from covey.core import page_copy, state as core_state, trace_store",
                "state_dir = Path(sys.argv[1])",
                "idx = int(sys.argv[2])",
                "owner_chat = sys.argv[3]",
                "key = f'om_e2e1_{idx:02d}'",
                "topic_id = f'topic_e2e1_{idx:02d}'",
                "cp_path = state_dir / 'runs' / key / 'checkpoint.json'",
                "cp_path.parent.mkdir(parents=True, exist_ok=True)",
                "page_copy.start(state_dir, role='runner')",
                "page_copy.remember_job_chat(key, owner_chat)",
                "ctx = SimpleNamespace(state_dir=state_dir, topic_id=topic_id, chat_id=owner_chat)",
                "job = SimpleNamespace(message_id=key, job_id=idx + 1, topic_id=topic_id, chat_id=owner_chat, checkpoint_path=str(cp_path))",
                "watch = live.watch_checkpoint(ctx, job)",
                "assert watch is not None",
                "try:",
                "    now = time.time()",
                "    core_state.write_json(state_dir / 'jobs' / f'{key}.json', {",
                "        'key': key, 'job_id': idx + 1, 'topic_id': topic_id, 'chat_id': owner_chat,",
                "        'status': 'running', 'revision': 1, 'user_text': f'任务 {idx}',",
                "        'created_at': '2026-12-22T10:00:00Z', 'updated_at': '2026-12-22T10:00:01Z',",
                "    }, ensure_ascii=False)",
                "    cp_path.write_text(json.dumps({",
                "        'phase': f'执行中-{idx}', 'next_step': '收尾', 'requires_user': False,",
                "        'steps': [{'title': '步骤 1', 'state': 'done'}, {'title': '步骤 2', 'state': 'doing'}],",
                "    }, ensure_ascii=False), encoding='utf-8')",
                "    watch.look()",
                "    trace_store.save_trace(state_dir, key, {",
                "        'schema_version': 1,",
                "        'steps': {'s1': {'title': '执行命令', 'detail': f'cmd {idx}', 'status': 'done', 'started': now, 'ended': now + 0.1}},",
                "        'step_order': ['s1'], 'started_at': now, 'ended_at': now + 0.1,",
                "    })",
                "    tok = f'qtok_e2e1_{idx:02d}'",
                "    core_state.write_json(state_dir / 'questions' / f'{tok}.json', {",
                "        'token': tok, 'topic_id': topic_id, 'chat_id': owner_chat, 'job_id': idx + 1, 'job_key': key,",
                "        'status': 'pending', 'question_message_id': f'om_qm_{idx}', 'revision': 1, 'created_at': now,",
                "        'questions': [{'id': 'q1', 'question': f'确认 {idx}？', 'options': [{'label': '同意（推荐）'}]}],",
                "    }, ensure_ascii=False)",
                "    core_state.write_json(state_dir / 'jobs' / f'{key}.json', {",
                "        'key': key, 'job_id': idx + 1, 'topic_id': topic_id, 'chat_id': owner_chat,",
                "        'status': 'done', 'revision': 2, 'user_text': f'任务 {idx}', 'final_text': f'完成 {idx}',",
                "        'created_at': '2026-12-22T10:00:00Z', 'updated_at': '2026-12-22T10:00:05Z',",
                "    }, ensure_ascii=False)",
                "finally:",
                "    watch.stop()",
                "    page_copy.stop(timeout=page_copy.RUNNER_FLUSH_SECONDS)",
            ]),
            encoding="utf-8",
        )

        env = {**os.environ, "PYTHONPATH": str(local_checkout()), "COVEY_LOCK_ROOT": self.lock_root}
        procs = [
            subprocess.Popen(
                [sys.executable, "-B", str(worker_script), str(self.state_dir), str(i), OWNER_CHAT],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            for i in range(10)
        ]
        try:
            for proc in procs:
                out, err = proc.communicate(timeout=60.0)
                self.assertEqual(proc.returncode, 0, f"runner failed: stdout={out} stderr={err}")
        finally:
            for proc in procs:
                _stop_proc(proc)
                if proc.stdout:
                    proc.stdout.close()

        # Verify all 10 turns, checkpoints, steps, and questions visible within 1 second (no Bridge running!).
        t0 = time.monotonic()
        ok = _wait_until(
            lambda: (
                verify.call("table.count", {"table": "turns", "where": {"status": "done"}})["count"] == 10
                and verify.call("table.count", {"table": "checkpoints"})["count"] == 10
                and verify.call("table.count", {"table": "turn_steps"})["count"] == 10
                and verify.call("table.count", {"table": "questions"})["count"] == 10
            ),
            timeout=1.0,
        )
        self.assertTrue(ok, f"expected all 10 runner artifacts in page DB within 1s (elapsed={time.monotonic() - t0:.2f}s)")
        sample_q = verify.call("table.get", {"table": "questions", "key": {"token": "qtok_e2e1_00"}})["row"]
        self.assertEqual(json.loads(sample_q["payload_json"])["page_status"], "open")

    def test_e2e_2_runner_gives_up_during_db_restart_and_finish_detached_catches_up(self):
        """E2E-2: runner gives up within ~1s when page DB is restarting; Bridge finish_detached pushes terminal turn within 2s."""
        verify = self._boot_db()
        key = "om_e2e2_01"
        job_path = self.state_dir / "jobs" / f"{key}.json"
        running_doc = {
            "key": key, "job_id": 91, "topic_id": "topic_e2e2", "chat_id": OWNER_CHAT,
            "status": "running", "revision": 2, "user_text": "长任务",
            "created_at": "2026-12-22T10:00:00Z", "updated_at": "2026-12-22T10:00:02Z",
        }
        core_state.write_json(job_path, running_doc, ensure_ascii=False)
        copier_init = page_copy.start(self.state_dir, role="runner")
        copier_init.note_record("jobs", f"{key}.json", record=running_doc)
        self.assertTrue(copier_init.flush(2.0))
        page_copy.stop(0.2)
        self.assertEqual(verify.call("table.get", {"table": "turns", "key": {"job_key": key}})["row"]["status"], "running")

        # Stop page DB to simulate a restart lasting >1s while runner finishes and writes terminal state.
        _stop_proc(self.db_proc)
        self.db_proc = None
        verify.close()

        runner_script = self.base / "sim_runner_down.py"
        runner_script.write_text(
            "\n".join([
                "import sys, time",
                "from pathlib import Path",
                "from covey.core import page_copy, state as core_state",
                "state_dir = Path(sys.argv[1])",
                "key = sys.argv[2]",
                "owner_chat = sys.argv[3]",
                "page_copy.start(state_dir, role='runner')",
                "core_state.write_json(state_dir / 'jobs' / f'{key}.json', {",
                "    'key': key, 'job_id': 91, 'topic_id': 'topic_e2e2', 'chat_id': owner_chat,",
                "    'status': 'done', 'revision': 5, 'user_text': '长任务', 'final_text': '终态补推成功',",
                "    'created_at': '2026-12-22T10:00:00Z', 'updated_at': '2026-12-22T10:00:30Z',",
                "}, ensure_ascii=False)",
                "t0 = time.monotonic()",
                "page_copy.stop(timeout=page_copy.RUNNER_FLUSH_SECONDS)",
                "print(f'stop_elapsed={time.monotonic() - t0:.3f}')",
            ]),
            encoding="utf-8",
        )
        env = {**os.environ, "PYTHONPATH": str(local_checkout()), "COVEY_LOCK_ROOT": self.lock_root}
        done = subprocess.run(
            [sys.executable, "-B", str(runner_script), str(self.state_dir), key, OWNER_CHAT],
            env=env,
            capture_output=True,
            text=True,
            timeout=20.0,
            check=False,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        # Runner must give up within its 1.0s flush budget (measuring page_copy.stop itself, independent of python import time).
        marker = next((ln for ln in done.stdout.splitlines() if ln.startswith("stop_elapsed=")), "")
        self.assertTrue(marker, f"missing stop_elapsed in stdout={done.stdout!r}")
        stop_elapsed = float(marker.split("=", 1)[1])
        self.assertLess(stop_elapsed, 1.8)

        # Restart page DB on same directory: still holds stale 'running' row at revision 2.
        verify = self._boot_db()
        before = verify.call("table.get", {"table": "turns", "key": {"job_key": key}})["row"]
        self.assertEqual(before["status"], "running")

        # Bridge page_copy is running and detached._sync_turn_records fires on runner exit.
        bridge_copier = page_copy.start(self.state_dir, role="bridge")
        bridge_copier.reconcile_interval = 600.0  # Prove catch-up comes from detached hook, not 10-min reconcile.
        job_stub = SimpleNamespace(message_id=key, job_id=91)
        t_sync = time.monotonic()
        detached._sync_turn_records(self.state_dir, job_stub, lambda *a: None)

        ok = _wait_until(
            lambda: verify.call("table.get", {"table": "turns", "key": {"job_key": key}})["row"]["status"] == "done",
            timeout=2.0,
        )
        self.assertTrue(ok, f"finish_detached catch-up took >2s ({time.monotonic() - t_sync:.2f}s)")
        after = verify.call("table.get", {"table": "turns", "key": {"job_key": key}})["row"]
        self.assertEqual(after["final_text"], "终态补推成功")
        self.assertEqual(json.loads(after["payload_json"])["src"], 5)

    def test_e2e_3_concurrent_domain_isolation_rehold_and_generation_rebuild(self):
        """E2E-3: 200 concurrent turn/checkpoint/step writes never clobber; _rehold sets held in place; DB wipe triggers full reconcile."""
        verify = self._boot_db()
        copier = page_copy.start(self.state_dir, role="bridge")
        copier.heartbeat_interval = 0.2
        copier.full_chunk_pause = 0.01
        copier.step_min_interval = 0.05

        key = "om_e2e3_conc"
        topic_id = "topic_e2e3"
        job_path = self.state_dir / "jobs" / f"{key}.json"
        now = time.time()

        def _write_jobs():
            for i in range(1, 201):
                core_state.write_json(job_path, {
                    "key": key, "job_id": 501, "topic_id": topic_id, "chat_id": OWNER_CHAT,
                    "status": "done" if i == 200 else "running", "revision": i,
                    "user_text": "并发测试", "final_text": "最终答案-200" if i == 200 else "",
                    "created_at": "2026-12-22T10:00:00Z", "updated_at": "2026-12-22T10:01:00Z",
                }, ensure_ascii=False)

        def _write_cps():
            for i in range(1, 201):
                page_copy.note_checkpoint(
                    key, topic_id=topic_id, chat_id=OWNER_CHAT,
                    checkpoint={"phase": f"阶段-{i}", "next_step": f"下一步-{i}", "steps": [{"title": f"S{i}", "state": "doing"}]},
                    state_dir=self.state_dir,
                )

        def _write_steps():
            for i in range(1, 201):
                trace_store.save_trace(self.state_dir, key, {
                    "schema_version": 1,
                    "steps": {
                        "s1": {"title": "执行命令", "detail": f"iter-{i}", "status": "done" if i == 200 else "running", "started": now},
                    },
                    "step_order": ["s1"],
                    "started_at": now,
                    "ended_at": (now + 1.0) if i == 200 else None,
                })

        threads = [threading.Thread(target=fn) for fn in (_write_jobs, _write_cps, _write_steps)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=20.0)
        self.assertTrue(copier.flush(5.0))

        # Monotonicity: a late stale revision must NOT roll back the DB row.
        copier.note_record("jobs", f"{key}.json", record={
            "key": key, "job_id": 501, "topic_id": topic_id, "chat_id": OWNER_CHAT,
            "status": "running", "revision": 50, "user_text": "旧版本",
            "created_at": "2026-12-22T10:00:00Z", "updated_at": "2026-12-22T10:00:10Z",
        })
        self.assertTrue(copier.flush(2.0))

        turn_row = verify.call("table.get", {"table": "turns", "key": {"job_key": key}})["row"]
        cp_row = verify.call("table.get", {"table": "checkpoints", "key": {"job_key": key}})["row"]
        step_rows = verify.call("table.list", {"table": "turn_steps", "where": {"job_key": key}})["rows"]
        self.assertEqual(turn_row["status"], "done")
        self.assertEqual(turn_row["final_text"], "最终答案-200")
        self.assertEqual(json.loads(turn_row["payload_json"])["src"], 200)
        self.assertEqual(cp_row["phase"], "阶段-200")
        self.assertEqual(cp_row["next_step"], "下一步-200")
        self.assertTrue(step_rows)

        # Open question -> custody._rehold (display_pending=True + triage.state='held') -> in-place 'held', never deleted!
        tok = "qtok_rehold_1"
        q_path = self.state_dir / "questions" / f"{tok}.json"
        open_q = {
            "token": tok, "topic_id": topic_id, "chat_id": OWNER_CHAT, "job_id": 501, "job_key": key,
            "status": "pending", "question_message_id": "om_card_rh", "revision": 2, "created_at": now,
            "questions": [{"id": "q1", "question": "要合并吗？", "options": [{"label": "是（推荐）"}]}],
        }
        core_state.write_json(q_path, open_q, ensure_ascii=False)
        self.assertTrue(copier.flush(2.0))
        q_before = verify.call("table.get", {"table": "questions", "key": {"token": tok}})["row"]
        self.assertEqual(json.loads(q_before["payload_json"])["page_status"], "open")

        reheld_q = {**open_q, "revision": 3, "display_pending": True, "triage": {"state": "held", "project": "p1"}}
        # Write via write_private_text (carried_record=None) to exercise bytes-decoding on background thread too.
        core_state.write_private_text(q_path, json.dumps(reheld_q, ensure_ascii=False))
        self.assertTrue(copier.flush(2.0))
        q_after = verify.call("table.get", {"table": "questions", "key": {"token": tok}})["row"]
        self.assertEqual(json.loads(q_after["payload_json"])["page_status"], "held")
        self.assertEqual(json.loads(q_after["payload_json"])["src"], 3)
        self.assertEqual(verify.call("table.count", {"table": "questions"})["count"], 1)

        # Hydrate stores so Bridge memory has all records (as after warm_records).
        core_store.directory_store(self.state_dir / "jobs").query()
        core_store.directory_store(self.state_dir / "questions").query()

        # Runtime DB wipe & rebuild (new generation UUID) -> Bridge automatically triggers chunked full reconcile!
        old_gen = verify.call("status", {})["generation"]
        _stop_proc(self.db_proc)
        self.db_proc = None
        verify.close()
        shutil.rmtree(self.page_dir, ignore_errors=True)
        verify = self._boot_db()
        new_gen = verify.call("status", {})["generation"]
        self.assertNotEqual(old_gen, new_gen)

        rebuilt = _wait_until(
            lambda: (
                verify.call("table.count", {"table": "turns"})["count"] == 1
                and verify.call("table.get", {"table": "turns", "key": {"job_key": key}})["row"]["status"] == "done"
            ),
            timeout=5.0,
        )
        self.assertTrue(rebuilt, "generation change did not automatically trigger full reconcile rebuild")

    def test_e2e_4_group_chat_zero_rows(self):
        """E2E-4: group-chat jobs, questions, checkpoints, steps, and topics produce 0 rows in page DB."""
        verify = self._boot_db()
        copier = page_copy.start(self.state_dir, role="bridge")
        copier.full_chunk_pause = 0.01
        now = time.time()

        # Group-chat artifacts
        core_state.write_json(self.state_dir / "jobs" / "om_grp_1.json", {
            "key": "om_grp_1", "job_id": 10, "topic_id": "t_grp", "chat_id": GROUP_CHAT,
            "status": "done", "revision": 3, "user_text": "群消息", "final_text": "群回复",
            "created_at": "2026-12-22T10:00:00Z", "updated_at": "2026-12-22T10:00:05Z",
        }, ensure_ascii=False)
        core_state.write_json(self.state_dir / "questions" / "qtok_grp_1.json", {
            "token": "qtok_grp_1", "topic_id": "t_grp", "chat_id": GROUP_CHAT, "job_id": 10, "job_key": "om_grp_1",
            "status": "pending", "question_message_id": "om_gq", "revision": 1, "created_at": now,
            "questions": [{"id": "q1", "question": "群问题？", "options": [{"label": "A"}]}],
        }, ensure_ascii=False)
        page_copy.note_checkpoint(
            "om_grp_1", topic_id="t_grp", chat_id=GROUP_CHAT,
            checkpoint={"phase": "群阶段", "next_step": "群下一步"}, state_dir=self.state_dir,
        )
        trace_store.save_trace(self.state_dir, "om_grp_1", {
            "schema_version": 1,
            "steps": {"s1": {"title": "执行命令", "detail": "group", "status": "done", "started": now, "ended": now}},
            "step_order": ["s1"], "started_at": now, "ended_at": now,
        })
        (self.state_dir / "topics" / "t_grp").mkdir(parents=True, exist_ok=True)
        (self.state_dir / "topics" / "t_grp" / "topic.json").write_text(
            json.dumps({"chat_id": GROUP_CHAT}), encoding="utf-8",
        )
        page_copy.note_topic(self.state_dir, "t_grp", topic_number=1, title="群话题")

        # Private owner artifacts
        core_state.write_json(self.state_dir / "jobs" / "om_own_1.json", {
            "key": "om_own_1", "job_id": 11, "topic_id": "t_own", "chat_id": OWNER_CHAT,
            "status": "done", "revision": 2, "user_text": "私聊消息", "final_text": "私聊回复",
            "created_at": "2026-12-22T10:00:00Z", "updated_at": "2026-12-22T10:00:05Z",
        }, ensure_ascii=False)
        core_state.write_json(self.state_dir / "questions" / "qtok_own_1.json", {
            "token": "qtok_own_1", "topic_id": "t_own", "chat_id": OWNER_CHAT, "job_id": 11, "job_key": "om_own_1",
            "status": "pending", "question_message_id": "om_oq", "revision": 1, "created_at": now,
            "questions": [{"id": "q1", "question": "私聊问题？", "options": [{"label": "A"}]}],
        }, ensure_ascii=False)
        (self.state_dir / "topics" / "t_own").mkdir(parents=True, exist_ok=True)
        (self.state_dir / "topics" / "t_own" / "topic.json").write_text(
            json.dumps({"chat_id": OWNER_CHAT}), encoding="utf-8",
        )
        page_copy.note_topic(self.state_dir, "t_own", topic_number=2, title="私聊话题")
        # Missing/unreadable topic.json must also be rejected strictly (0 rows).
        page_copy.note_topic(self.state_dir, "t_missing_meta", topic_number=3, title="缺元信息话题")
        self.assertTrue(copier.flush(3.0))

        # Also exercise incremental & full reconcile with group records in stores.
        core_store.directory_store(self.state_dir / "jobs").query()
        core_store.directory_store(self.state_dir / "questions").query()
        copier.run_incremental_reconcile_once()
        copier.run_full_reconcile_blocking(timeout=10.0)

        self.assertEqual(verify.call("table.count", {"table": "turns"})["count"], 1)
        self.assertEqual(verify.call("table.count", {"table": "questions"})["count"], 1)
        self.assertEqual(verify.call("table.count", {"table": "checkpoints"})["count"], 0)
        self.assertEqual(verify.call("table.count", {"table": "turn_steps"})["count"], 0)
        self.assertEqual(verify.call("table.count", {"table": "topics"})["count"], 1)
        self.assertFalse(verify.call("table.get", {"table": "turns", "key": {"job_key": "om_grp_1"}})["found"])
        self.assertFalse(verify.call("table.get", {"table": "questions", "key": {"token": "qtok_grp_1"}})["found"])

    def test_e2e_5_reverse_reconcile_and_heartbeat_stall_reporting(self):
        """E2E-5: reverse active-row check unsticks stale DB rows; page.bridge heartbeat truthfully reports live & stalled states."""
        verify = self._boot_db()
        copier = page_copy.start(self.state_dir, role="bridge")
        copier.heartbeat_interval = 0.25

        def _get_hb():
            try:
                return verify.call("kv.get", {"namespace": "page", "key": "bridge"}).get("value")
            except client.Refused as exc:
                if exc.code == "not_found":
                    return None
                raise

        # Wait for initial page.bridge heartbeat.
        ok = _wait_until(lambda: _get_hb() is not None, timeout=3.0)
        self.assertTrue(ok)
        hb1 = _get_hb()
        for field in ("ts", "version", "copy_ok_at", "reconcile_ok_at", "reconcile_ms", "reconcile_degraded"):
            self.assertIn(field, hb1)
        self.assertFalse(hb1["reconcile_degraded"])

        # Inject a stuck active turn & stuck pending question in DB whose disk files ended hours ago (outside 15-min lookback).
        old_iso = "2026-12-20T01:00:00Z"
        done_job = {
            "key": "om_stuck_1", "job_id": 77, "topic_id": "t_stuck", "chat_id": OWNER_CHAT,
            "status": "done", "revision": 9, "user_text": "旧任务", "final_text": "早已完成",
            "created_at": old_iso, "updated_at": old_iso,
        }
        (self.state_dir / "jobs" / "om_stuck_1.json").write_text(json.dumps(done_job), encoding="utf-8")
        stale_turn_row, _ = page_copy.encode_turn_row("om_stuck_1", {**done_job, "status": "running", "revision": 4})
        verify.call("table.upsert", {"table": "turns", "row": stale_turn_row})

        ans_q = {
            "token": "qtok_stuck_1", "topic_id": "t_stuck", "chat_id": OWNER_CHAT, "job_id": 77, "job_key": "om_stuck_1",
            "status": "answered", "question_message_id": "om_sq", "revision": 6,
            "created_at": 1700000000.0, "answered_at": 1700000050.0,
            "questions": [{"id": "q1", "question": "旧题？", "options": [{"label": "是"}]}],
            "answers": {"q1": {"answers": ["是"]}},
        }
        (self.state_dir / "questions" / "qtok_stuck_1.json").write_text(json.dumps(ans_q), encoding="utf-8")
        stale_q_row, _ = page_copy.encode_question_row(
            self.state_dir, "qtok_stuck_1", {**ans_q, "status": "pending", "revision": 2, "answers": {}}, exists_in_db=False,
        )
        verify.call("table.upsert", {"table": "questions", "row": stale_q_row})

        # Hydrate stores and run incremental reconcile -> reverse check must find & repair both stuck rows!
        core_store.directory_store(self.state_dir / "jobs").query()
        core_store.directory_store(self.state_dir / "questions").query()
        stats = copier.run_incremental_reconcile_once()
        self.assertTrue(stats["ok"])
        self.assertFalse(stats["degraded"])
        self.assertEqual(verify.call("table.get", {"table": "turns", "key": {"job_key": "om_stuck_1"}})["row"]["status"], "done")
        self.assertEqual(verify.call("table.get", {"table": "questions", "key": {"token": "qtok_stuck_1"}})["row"]["status"], "answered")

        # Verify page.bridge heartbeat stops advancing when page_copy thread is stalled.
        time.sleep(0.35)
        hb_live = verify.call("kv.get", {"namespace": "page", "key": "bridge"})["value"]
        self.assertIsNotNone(hb_live["reconcile_ok_at"])
        self.assertIsNotNone(hb_live["reconcile_ms"])

        stall = threading.Event()
        entered = threading.Event()
        orig_write_hb = copier._write_heartbeat

        def _stalled_hb(had_failure: bool) -> bool:
            entered.set()
            stall.wait(timeout=5.0)
            return orig_write_hb(had_failure)

        copier._write_heartbeat = _stalled_hb
        self.assertTrue(entered.wait(timeout=2.0))
        frozen_ts = verify.call("kv.get", {"namespace": "page", "key": "bridge"})["value"]["ts"]
        time.sleep(1.2)
        during_stall = verify.call("kv.get", {"namespace": "page", "key": "bridge"})["value"]
        self.assertEqual(during_stall["ts"], frozen_ts)
        self.assertGreaterEqual(time.time() - during_stall["ts"], 1.0)
        stall.set()
        self.assertTrue(_wait_until(
            lambda: verify.call("kv.get", {"namespace": "page", "key": "bridge"})["value"]["ts"] > frozen_ts,
            timeout=2.0,
        ))

    def test_e2e_6_worker_survives_malformed_oversized_and_permanent_refused(self):
        """Regression #1: lone surrogate, >8 MiB payload, and permanent bad_request are dropped without killing worker or stalling copy_ok_at."""
        verify = self._boot_db()
        logs: list[str] = []
        copier = page_copy.start(self.state_dir, role="bridge", log=logs.append)
        copier.heartbeat_interval = 0.25

        # 1. Lone surrogate + >8 MiB payload must be caught, logged, and skipped.
        bad_surrogate = {
            "key": "om_bad_sur", "job_id": 201, "topic_id": "t_bad", "chat_id": OWNER_CHAT,
            "status": "done", "revision": 1, "user_text": "bad\ud83dtext", "final_text": "ok",
            "created_at": "2026-12-22T10:00:00Z", "updated_at": "2026-12-22T10:00:01Z",
        }
        bad_huge = {
            "key": "om_bad_huge", "job_id": 202, "topic_id": "t_bad", "chat_id": OWNER_CHAT,
            "status": "done", "revision": 1, "user_text": "huge", "final_text": "x" * (9 * 1024 * 1024),
            "created_at": "2026-12-22T10:00:00Z", "updated_at": "2026-12-22T10:00:01Z",
        }
        copier.note_record("jobs", "om_bad_sur.json", record=bad_surrogate)
        copier.note_record("jobs", "om_bad_huge.json", record=bad_huge)

        # 2. Permanent Refused (bad_request via oversized int64 job_id) must be dropped after 1 attempt, never stalling copy_ok_at.
        bad_int = {
            "key": "om_bad_int", "job_id": 10**20, "topic_id": "t_bad", "chat_id": OWNER_CHAT,
            "status": "done", "revision": 1, "user_text": "big int", "final_text": "ok",
            "created_at": "2026-12-22T10:00:00Z", "updated_at": "2026-12-22T10:00:01Z",
        }
        copier.note_record("jobs", "om_bad_int.json", record=bad_int)

        # 3. Healthy turn right after must still land in DB, worker stays alive, and copy_ok_at advances.
        good = {
            "key": "om_good_after_bad", "job_id": 203, "topic_id": "t_good", "chat_id": OWNER_CHAT,
            "status": "done", "revision": 1, "user_text": "正常任务", "final_text": "正常回复",
            "created_at": "2026-12-22T10:00:00Z", "updated_at": "2026-12-22T10:00:01Z",
        }
        core_state.write_json(self.state_dir / "jobs" / "om_good_after_bad.json", good, ensure_ascii=False)
        self.assertTrue(copier.flush(5.0))
        self.assertTrue(copier._thread is not None and copier._thread.is_alive())
        self.assertTrue(verify.call("table.get", {"table": "turns", "key": {"job_key": "om_good_after_bad"}})["found"])
        self.assertEqual(len(copier._pending_turns), 0)

        hb1 = _wait_until(
            lambda: self._try_get_hb(verify) is not None and self._try_get_hb(verify).get("copy_ok_at") is not None,
            timeout=2.0,
        )
        self.assertTrue(hb1)
        copy_ok_1 = self._try_get_hb(verify)["copy_ok_at"]
        self.assertTrue(_wait_until(
            lambda: (self._try_get_hb(verify) or {}).get("copy_ok_at", 0) > copy_ok_1,
            timeout=2.0,
        ))
        self.assertTrue(logs)

    @staticmethod
    def _try_get_hb(cli: client.Client):
        try:
            return cli.call("kv.get", {"namespace": "page", "key": "bridge"}).get("value")
        except client.Refused as exc:
            if exc.code == "not_found":
                return None
            raise

    def test_e2e_7_full_reconcile_late_db_mid_restart_and_changes_on_existing_rows(self):
        """Regression #2 & #3: full reconcile survives late DB start & mid-pass restart, and emits changes when updating existing stale rows."""
        # Seed 500 done jobs on disk before DB starts.
        for i in range(500):
            rec = {
                "key": f"om_full_{i:04d}", "job_id": 1000 + i, "topic_id": "t_full", "chat_id": OWNER_CHAT,
                "status": "done", "revision": 3, "user_text": f"任务 {i}", "final_text": f"结果 {i}",
                "created_at": "2026-12-22T09:00:00Z", "updated_at": "2026-12-22T09:01:00Z",
            }
            (self.state_dir / "jobs" / f"om_full_{i:04d}.json").write_text(json.dumps(rec), encoding="utf-8")
        core_store.directory_store(self.state_dir / "jobs").query()

        # Start Bridge copier BEFORE page DB exists, trigger full reconcile immediately.
        copier = page_copy.start(self.state_dir, role="bridge")
        copier.heartbeat_interval = 0.25
        copier.full_chunk_size = 100
        copier.full_chunk_pause = 0.02
        copier.trigger_full_reconcile()
        time.sleep(0.4)

        # Now start DB late -> copier must resume and finish all 500 turns!
        verify = self._boot_db()
        self.assertTrue(_wait_until(
            lambda: verify.call("table.count", {"table": "turns"})["count"] == 500,
            timeout=10.0,
        ))

        # Regression #3: inject stale existing rows (running turn + pending question) in DB, update disk to terminal,
        # run full reconcile, and verify changes.since records BOTH updates!
        stale_turn, _ = page_copy.encode_turn_row("om_stale_full", {
            "key": "om_stale_full", "job_id": 5001, "topic_id": "t_full", "chat_id": OWNER_CHAT,
            "status": "running", "revision": 1, "user_text": "旧进行中", "final_text": "",
            "created_at": "2026-12-22T09:00:00Z", "updated_at": "2026-12-22T09:00:05Z",
        })
        verify.call("table.upsert", {"table": "turns", "row": stale_turn})
        stale_q_doc = {
            "token": "qtok_stale_full", "topic_id": "t_full", "chat_id": OWNER_CHAT, "job_id": 5001, "job_key": "om_stale_full",
            "status": "pending", "question_message_id": "om_sqf", "revision": 1, "created_at": 1700000000.0,
            "questions": [{"id": "q1", "question": "继续？", "options": [{"label": "是"}]}],
        }
        stale_q, _ = page_copy.encode_question_row(self.state_dir, "qtok_stale_full", stale_q_doc, exists_in_db=False)
        verify.call("table.upsert", {"table": "questions", "row": stale_q})

        # Also add one brand-new historical terminal turn (not in DB yet) -> should NOT append a change row.
        hist_doc = {
            "key": "om_hist_new", "job_id": 5002, "topic_id": "t_full", "chat_id": OWNER_CHAT,
            "status": "done", "revision": 2, "user_text": "历史已完", "final_text": "历史结果",
            "created_at": "2026-12-22T08:00:00Z", "updated_at": "2026-12-22T08:01:00Z",
        }
        (self.state_dir / "jobs" / "om_hist_new.json").write_text(json.dumps(hist_doc), encoding="utf-8")
        (self.state_dir / "jobs" / "om_stale_full.json").write_text(json.dumps({
            "key": "om_stale_full", "job_id": 5001, "topic_id": "t_full", "chat_id": OWNER_CHAT,
            "status": "done", "revision": 5, "user_text": "旧进行中", "final_text": "已修复",
            "created_at": "2026-12-22T09:00:00Z", "updated_at": "2026-12-22T09:02:00Z",
        }), encoding="utf-8")
        (self.state_dir / "questions" / "qtok_stale_full.json").write_text(json.dumps({
            **stale_q_doc, "status": "answered", "revision": 4, "answered_at": 1700000099.0,
            "answers": {"q1": {"answers": ["是"]}},
        }), encoding="utf-8")
        core_store.invalidate_directory(self.state_dir / "jobs", "om_stale_full.json")
        core_store.invalidate_directory(self.state_dir / "jobs", "om_hist_new.json")
        core_store.invalidate_directory(self.state_dir / "questions", "qtok_stale_full.json")
        core_store.directory_store(self.state_dir / "jobs").query()
        core_store.directory_store(self.state_dir / "questions").query()

        gen = verify.call("status", {})["generation"]
        seq_before = verify.call("changes.since", {"generation": gen, "after_seq": 0, "limit": 100})["latest_seq"]
        copier.run_full_reconcile_blocking(timeout=15.0)
        after_changes = verify.call("changes.since", {"generation": gen, "after_seq": seq_before, "limit": 100})["rows"]
        changed_pairs = {(row["entity_type"], row["entity_id"]) for row in after_changes}
        self.assertIn(("turns", "om_stale_full"), changed_pairs)
        self.assertIn(("questions", "qtok_stale_full"), changed_pairs)
        self.assertNotIn(("turns", "om_hist_new"), changed_pairs)

        # Mid-pass DB restart (same DB file / same generation) must resume cursor and finish remaining chunks!
        for i in range(500, 900):
            rec = {
                "key": f"om_full_{i:04d}", "job_id": 1000 + i, "topic_id": "t_full", "chat_id": OWNER_CHAT,
                "status": "done", "revision": 2, "user_text": f"任务 {i}", "final_text": f"结果 {i}",
                "created_at": "2026-12-22T09:00:00Z", "updated_at": "2026-12-22T09:01:00Z",
            }
            (self.state_dir / "jobs" / f"om_full_{i:04d}.json").write_text(json.dumps(rec), encoding="utf-8")
        core_store.directory_store(self.state_dir / "jobs").query()
        copier.full_chunk_pause = 0.08
        copier.trigger_full_reconcile()
        self.assertTrue(_wait_until(
            lambda: verify.call("table.count", {"table": "turns"})["count"] > 502,
            timeout=5.0,
        ))
        old_gen = verify.call("status", {})["generation"]
        _stop_proc(self.db_proc)
        self.db_proc = None
        time.sleep(0.3)
        verify2 = self._boot_db()
        self.assertEqual(verify2.call("status", {})["generation"], old_gen)
        self.assertTrue(_wait_until(
            lambda: verify2.call("table.count", {"table": "turns"})["count"] == 902,
            timeout=15.0,
        ))

    def test_e2e_8_topic_custody_rebuild_reconcile_detached_tail_and_reverse_statuses(self):
        """Regression #4, #6 & Sec 4: topic custody + rebuild reconcile, detached step/checkpoint catch-up, and cancel_requested/waiting_workspace reverse check."""
        verify = self._boot_db()
        copier = page_copy.start(self.state_dir, role="bridge")
        copier.heartbeat_interval = 0.25
        copier.full_chunk_pause = 0.01

        # 1. Topic custody + custody-only toggle + rebuild full reconcile.
        (self.state_dir / "topics" / "t_custody").mkdir(parents=True, exist_ok=True)
        (self.state_dir / "topics" / "t_custody" / "topic.json").write_text(
            json.dumps({"chat_id": OWNER_CHAT, "title": "托管话题", "topic_number": 77}),
            encoding="utf-8",
        )
        page_copy.note_topic(self.state_dir, "t_custody", topic_number=77, title="托管话题", custody="delegated")
        self.assertTrue(copier.flush(3.0))
        row1 = verify.call("table.get", {"table": "topics", "key": {"topic_id": "t_custody"}})["row"]
        self.assertEqual(json.loads(row1["extra_json"]).get("custody"), "delegated")

        # Toggle ONLY custody -> must bypass dedup and update DB!
        page_copy.note_topic(self.state_dir, "t_custody", topic_number=77, title="托管话题", custody="owner_driven")
        self.assertTrue(copier.flush(3.0))
        row2 = verify.call("table.get", {"table": "topics", "key": {"topic_id": "t_custody"}})["row"]
        self.assertEqual(json.loads(row2["extra_json"]).get("custody"), "owner_driven")

        # Delete & rebuild page DB -> generation change must re-populate topics with custody preserved!
        _stop_proc(self.db_proc)
        self.db_proc = None
        shutil.rmtree(self.page_dir, ignore_errors=True)
        verify = self._boot_db()
        self.assertTrue(_wait_until(
            lambda: verify.call("table.get", {"table": "topics", "key": {"topic_id": "t_custody"}})["found"],
            timeout=5.0,
        ))
        rebuilt_topic = verify.call("table.get", {"table": "topics", "key": {"topic_id": "t_custody"}})["row"]
        self.assertEqual(json.loads(rebuilt_topic["extra_json"]).get("custody"), "owner_driven")

        # 2. Regression #6: detached._sync_turn_records catches up trace steps and checkpoint alongside terminal turn.
        tail_key = "om_tail_catchup"
        now = time.time()
        (self.state_dir / "jobs" / f"{tail_key}.json").write_text(json.dumps({
            "key": tail_key, "job_id": 601, "topic_id": "t_custody", "chat_id": OWNER_CHAT,
            "status": "done", "revision": 4, "user_text": "收尾补推", "final_text": "已结束",
            "created_at": "2026-12-22T10:00:00Z", "updated_at": "2026-12-22T10:00:10Z",
        }), encoding="utf-8")
        # Save trace file via real trace_store while page_copy hook is detached (simulating a runner whose DB push failed).
        with mock.patch.object(page_copy, "_ACTIVE", None):
            trace_store.remove_save_hook(copier.on_trace_save)
            try:
                trace_store.save_trace(self.state_dir, tail_key, {
                    "schema_version": 1,
                    "steps": {"s1": {"title": "执行测试", "detail": "done", "status": "done", "started": now - 5, "ended": now}},
                    "step_order": ["s1"], "started_at": now - 5, "ended_at": now,
                })
            finally:
                trace_store.add_save_hook(copier.on_trace_save)
        (self.state_dir / "checkpoints").mkdir(parents=True, exist_ok=True)
        (self.state_dir / "checkpoints" / f"{tail_key}.json").write_text(json.dumps({
            "phase": "最终检查完成", "next_step": "等待复审", "requires_user": False,
            "steps": [{"title": "跑回归", "state": "done"}],
        }), encoding="utf-8")
        detached._sync_turn_records(
            self.state_dir,
            SimpleNamespace(job_id=601, message_id=tail_key),
            lambda *a, **kw: None,
        )
        self.assertTrue(_wait_until(
            lambda: (
                verify.call("table.get", {"table": "turns", "key": {"job_key": tail_key}})["found"]
                and verify.call("table.get", {"table": "checkpoints", "key": {"job_key": tail_key}})["found"]
                and len(verify.call("table.list", {"table": "turn_steps", "where": {"job_key": tail_key}})["rows"]) == 1
            ),
            timeout=5.0,
        ))
        self.assertEqual(
            verify.call("table.get", {"table": "checkpoints", "key": {"job_key": tail_key}})["row"]["phase"],
            "最终检查完成",
        )
        self.assertEqual(
            verify.call("table.list", {"table": "turn_steps", "where": {"job_key": tail_key}})["rows"][0]["status"],
            "done",
        )

        # 3. Section 4: reverse check unsticks cancel_requested and waiting_workspace turns too.
        old_iso = "2026-12-20T01:00:00Z"
        for idx, stuck_status in enumerate(("cancel_requested", "waiting_workspace"), start=1):
            k = f"om_rev_stuck_{idx}"
            done_doc = {
                "key": k, "job_id": 700 + idx, "topic_id": "t_custody", "chat_id": OWNER_CHAT,
                "status": "done", "revision": 8, "user_text": stuck_status, "final_text": "已收尾",
                "created_at": old_iso, "updated_at": old_iso,
            }
            (self.state_dir / "jobs" / f"{k}.json").write_text(json.dumps(done_doc), encoding="utf-8")
            stale_row, _ = page_copy.encode_turn_row(k, {**done_doc, "status": stuck_status, "revision": 2})
            verify.call("table.upsert", {"table": "turns", "row": stale_row})
        core_store.directory_store(self.state_dir / "jobs").query()
        copier.run_incremental_reconcile_once()
        for idx in (1, 2):
            self.assertEqual(
                verify.call("table.get", {"table": "turns", "key": {"job_key": f"om_rev_stuck_{idx}"}})["row"]["status"],
                "done",
            )

    def test_e2e_9_restart_preserves_topic_title_and_time_and_backfill_uses_label_and_job_time(self):
        """R2 must-fix #1: restart full reconcile never overwrites existing DB topics; missing topics backfill title & time accurately."""
        verify = self._boot_db()
        # Realistic topic.json without title/updated_at (matches real deployments).
        (self.state_dir / "topics" / "t_keep").mkdir(parents=True, exist_ok=True)
        (self.state_dir / "topics" / "t_keep" / "topic.json").write_text(
            json.dumps({"topic_id": "t_keep", "chat_id": OWNER_CHAT, "topic_number": 11}),
            encoding="utf-8",
        )
        # Missing topic with jobs -> should backfill title via board_read.topic_label and updated_at from latest job.
        (self.state_dir / "topics" / "t_miss_job").mkdir(parents=True, exist_ok=True)
        (self.state_dir / "topics" / "t_miss_job" / "topic.json").write_text(
            json.dumps({"topic_id": "t_miss_job", "chat_id": OWNER_CHAT, "topic_number": 12, "custom_title": "有任务的话题"}),
            encoding="utf-8",
        )
        (self.state_dir / "jobs" / "om_mj_1.json").write_text(json.dumps({
            "key": "om_mj_1", "job_id": 801, "topic_id": "t_miss_job", "chat_id": OWNER_CHAT,
            "status": "done", "revision": 2, "user_text": "u", "final_text": "f",
            "created_at": "2026-12-20T01:00:00Z", "updated_at": "2026-12-20T05:00:00Z",
        }), encoding="utf-8")
        # Missing topic without jobs -> should fall back to topic.json mtime (not current wall clock).
        (self.state_dir / "topics" / "t_miss_mtime").mkdir(parents=True, exist_ok=True)
        mt_file = self.state_dir / "topics" / "t_miss_mtime" / "topic.json"
        mt_file.write_text(
            json.dumps({"topic_id": "t_miss_mtime", "chat_id": OWNER_CHAT, "topic_number": 13, "custom_title": "无任务话题"}),
            encoding="utf-8",
        )
        old_mtime = 1700001234.0
        os.utime(mt_file, (old_mtime, old_mtime))

        core_store.directory_store(self.state_dir / "jobs").query()
        copier = page_copy.start(self.state_dir, role="bridge")
        runtime = SimpleNamespace(log=lambda *a, **kw: None, shutdown=threading.Event())
        sync = app_web_sync.WebSync(runtime, SimpleNamespace(state_dir=self.state_dir, topics=None, runtime=runtime), lambda *a, **kw: None)
        with sync.backlog_lock:
            sync.mark_sent([{
                "type": "topic", "key": "t_keep", "rev": "r1", "ver": 1,
                "data": {"number": 11, "title": "排查登录失败", "kind": "topic", "project_key": "", "updated_at": 1700000000.0},
            }])
        self.assertTrue(copier.flush(3.0))
        before = verify.call("table.get", {"table": "topics", "key": {"topic_id": "t_keep"}})["row"]
        self.assertEqual(before["title"], "排查登录失败")
        self.assertEqual(before["updated_at"], 1700000000.0)

        # Simulate Bridge restart: fresh PageCopier (empty _known_topics) runs startup full reconcile.
        page_copy.stop(0.5)
        copier2 = page_copy.start(self.state_dir, role="bridge")
        copier2.full_chunk_pause = 0.01
        copier2.run_full_reconcile_blocking(timeout=15.0)

        after = verify.call("table.get", {"table": "topics", "key": {"topic_id": "t_keep"}})["row"]
        self.assertEqual(after["title"], "排查登录失败")
        self.assertEqual(after["updated_at"], 1700000000.0)

        miss_job = verify.call("table.get", {"table": "topics", "key": {"topic_id": "t_miss_job"}})["row"]
        self.assertEqual(miss_job["title"], "有任务的话题")
        self.assertAlmostEqual(miss_job["updated_at"], core_state.epoch_seconds("2026-12-20T05:00:00Z"), delta=1.0)

        miss_mt = verify.call("table.get", {"table": "topics", "key": {"topic_id": "t_miss_mtime"}})["row"]
        self.assertEqual(miss_mt["title"], "无任务话题")
        self.assertAlmostEqual(miss_mt["updated_at"], old_mtime, delta=2.0)

    def test_e2e_10_rename_during_full_reconcile_and_single_startup_pass(self):
        """R2 must-fix #2 & #3: mid-full rename/custody switch never rolls back, and startup only runs full reconcile once."""
        verify = self._boot_db()
        (self.state_dir / "topics" / "t_ren").mkdir(parents=True, exist_ok=True)
        (self.state_dir / "topics" / "t_ren" / "topic.json").write_text(
            json.dumps({"topic_id": "t_ren", "chat_id": OWNER_CHAT, "topic_number": 21, "custom_title": "旧名字"}),
            encoding="utf-8",
        )
        for i in range(400):
            (self.state_dir / "jobs" / f"om_ren_{i:04d}.json").write_text(json.dumps({
                "key": f"om_ren_{i:04d}", "job_id": 2000 + i, "topic_id": "t_ren", "chat_id": OWNER_CHAT,
                "status": "done", "revision": 2, "user_text": "u", "final_text": "f",
                "created_at": "2026-12-22T09:00:00Z", "updated_at": "2026-12-22T09:01:00Z",
            }), encoding="utf-8")
        core_store.directory_store(self.state_dir / "jobs").query()

        begin_count = [0]
        orig_begin = page_copy.PageCopier._begin_full_reconcile

        def _counting_begin(self_cp, evs):
            begin_count[0] += 1
            return orig_begin(self_cp, evs)

        with mock.patch.object(page_copy.PageCopier, "_begin_full_reconcile", _counting_begin):
            copier = page_copy.start(self.state_dir, role="bridge")
            copier.heartbeat_interval = 0.2
            copier.full_chunk_pause = 0.05
            # Before warm_records calls trigger_full_reconcile, first connection must NOT trigger an extra full pass.
            time.sleep(0.45)
            self.assertEqual(begin_count[0], 0)

            runtime = SimpleNamespace(log=lambda *a, **kw: None, shutdown=threading.Event())
            sync = app_web_sync.WebSync(runtime, SimpleNamespace(state_dir=self.state_dir, topics=None, runtime=runtime), lambda *a, **kw: None)
            with sync.backlog_lock:
                sync.mark_sent([{
                    "type": "topic", "key": "t_ren", "rev": "r1", "ver": 1,
                    "data": {"number": 21, "title": "旧名字", "kind": "topic", "project_key": "p1", "custody": "delegated", "updated_at": 1700000001.0},
                }])
            self.assertTrue(copier.flush(3.0))

            # Trigger the single startup full reconcile; rename & switch custody while it is mid-pass.
            copier.trigger_full_reconcile()
            self.assertTrue(_wait_until(lambda: copier._full_state is not None, timeout=3.0))
            (self.state_dir / "topics" / "t_ren" / "topic.json").write_text(
                json.dumps({"topic_id": "t_ren", "chat_id": OWNER_CHAT, "topic_number": 21, "custom_title": "新名字"}),
                encoding="utf-8",
            )
            with sync.backlog_lock:
                sync.mark_sent([{
                    "type": "topic", "key": "t_ren", "rev": "r2", "ver": 2,
                    "data": {"number": 21, "title": "新名字", "kind": "topic", "project_key": "p1", "custody": "owner_driven", "updated_at": 1700000002.0},
                }])
            self.assertTrue(_wait_until(lambda: not copier._full_requested and copier._full_state is None, timeout=15.0))
            self.assertEqual(begin_count[0], 1)

        after1 = verify.call("table.get", {"table": "topics", "key": {"topic_id": "t_ren"}})["row"]
        self.assertEqual(after1["title"], "新名字")
        self.assertEqual(json.loads(after1["extra_json"]).get("custody"), "owner_driven")

        copier.run_full_reconcile_blocking(timeout=15.0)
        after2 = verify.call("table.get", {"table": "topics", "key": {"topic_id": "t_ren"}})["row"]
        self.assertEqual(after2["title"], "新名字")
        self.assertEqual(json.loads(after2["extra_json"]).get("custody"), "owner_driven")

    def test_e2e_11_topic_scan_nonblocking_bad_topic_isolation_and_step_seq_cache_cleanup(self):
        """R2 must-fix #3 & cleanups #1/#2/#4: topic chunks yield to live pushes, isolate bad titles, keep step_seq stable, and evict caches."""
        verify = self._boot_db()
        # 80 missing private topics with 1 bad surrogate title (index 10).
        for i in range(80):
            (self.state_dir / "topics" / f"t_sc_{i:03d}").mkdir(parents=True, exist_ok=True)
            title = "坏标题 \ud83d" if i == 10 else f"话题 {i}"
            (self.state_dir / "topics" / f"t_sc_{i:03d}" / "topic.json").write_text(
                json.dumps({"topic_id": f"t_sc_{i:03d}", "chat_id": OWNER_CHAT, "topic_number": 300 + i, "custom_title": title}),
                encoding="utf-8",
            )
        copier = page_copy.start(self.state_dir, role="bridge")
        copier.full_chunk_pause = 0.05

        real_read = core_state.read_object

        def _slow_topic_read(path, *a, **kw):
            if str(path).endswith("topic.json"):
                time.sleep(0.01)
            return real_read(path, *a, **kw)

        with mock.patch.object(page_copy.core_state, "read_object", side_effect=_slow_topic_read):
            copier.trigger_full_reconcile()
            self.assertTrue(_wait_until(lambda: copier._full_state is not None, timeout=3.0))
            t0 = time.monotonic()
            core_state.write_json(self.state_dir / "jobs" / "om_live_fast.json", {
                "key": "om_live_fast", "job_id": 901, "topic_id": "t_sc_000", "chat_id": OWNER_CHAT,
                "status": "running", "revision": 1, "user_text": "实时任务", "final_text": "",
                "created_at": "2026-12-22T10:00:00Z", "updated_at": "2026-12-22T10:00:01Z",
            }, ensure_ascii=False)
            self.assertTrue(_wait_until(
                lambda: verify.call("table.get", {"table": "turns", "key": {"job_key": "om_live_fast"}})["found"],
                timeout=2.0,
            ))
            live_wait = time.monotonic() - t0
            self.assertLess(live_wait, 1.0, f"live push waited too long ({live_wait:.2f}s) behind topic scan")
            self.assertTrue(_wait_until(lambda: not copier._full_requested and copier._full_state is None, timeout=20.0))

        # 79 valid topics landed, 1 bad surrogate isolated without breaking the remaining chunk.
        self.assertEqual(verify.call("table.count", {"table": "topics"})["count"], 79)

        # Cleanups #1 & #4: cross-process step_seq preservation across runner & Bridge tail catch-up + cache eviction.
        step_key = "om_step_stable"
        now = time.time()
        runner_cp = page_copy.PageCopier(self.state_dir, role="runner", lock_root=self.lock_root).start()
        self.addCleanup(lambda: runner_cp.stop(0.3))
        runner_cp.step_min_interval = 0.01
        runner_cp.remember_job_chat(step_key, OWNER_CHAT)

        def _mk_step(title, status="done"):
            return {"title": title, "status": status, "started": now, **({"ended": now + 1} if status == "done" else {})}

        def _mk_snap(top_steps, child_steps, ended=None):
            return {
                "schema_version": 1,
                "steps": dict(top_steps),
                "step_order": [k for k, _ in top_steps],
                "children": {"x": {"steps": dict(child_steps), "step_order": [k for k, _ in child_steps]}},
                "started_at": now,
                "ended_at": ended,
            }

        snap1 = _mk_snap([("s1", _mk_step("一")), ("agent-x", _mk_step("子任务", "running"))], [("c1", _mk_step("子一"))])
        runner_cp.on_trace_save(self.state_dir, step_key, snap1)
        self.assertTrue(runner_cp.flush(3.0))

        snap2 = _mk_snap(
            [("s1", _mk_step("一")), ("agent-x", _mk_step("子任务")), ("s3", _mk_step("三", "running"))],
            [("c1", _mk_step("子一")), ("c2", _mk_step("子二"))],
        )
        with mock.patch.object(page_copy, "_ACTIVE", None):
            trace_store.remove_save_hook(copier.on_trace_save)
            trace_store.remove_save_hook(runner_cp.on_trace_save)
            try:
                trace_store.save_trace(self.state_dir, step_key, snap2)
            finally:
                trace_store.add_save_hook(copier.on_trace_save)
                trace_store.add_save_hook(runner_cp.on_trace_save)
        runner_cp.on_trace_save(self.state_dir, step_key, snap2)
        self.assertTrue(runner_cp.flush(3.0))

        done_doc = {
            "key": step_key, "job_id": 902, "topic_id": "t_sc_000", "chat_id": OWNER_CHAT,
            "status": "done", "revision": 5, "user_text": "u", "final_text": "f",
            "created_at": "2026-12-22T10:00:00Z", "updated_at": "2026-12-22T10:00:05Z",
        }
        (self.state_dir / "jobs" / f"{step_key}.json").write_text(json.dumps(done_doc), encoding="utf-8")
        copier.note_turn_tail(step_key, done_doc)
        self.assertTrue(copier.flush(3.0))
        # Cleanup #4: Bridge evicts finished job's step/checkpoint dedup caches right after tail catch-up succeeds.
        self.assertNotIn(step_key, copier._step_seq_map)
        self.assertNotIn(step_key, copier._step_sent)

        # Late runner flush with final step status must preserve exact step_seq without duplicating or dropping steps.
        snap3 = _mk_snap(
            [("s1", _mk_step("一")), ("agent-x", _mk_step("子任务")), ("s3", _mk_step("三"))],
            [("c1", _mk_step("子一")), ("c2", _mk_step("子二"))],
            ended=now + 2,
        )
        runner_cp.on_trace_save(self.state_dir, step_key, snap3)
        self.assertTrue(runner_cp.flush(3.0))
        rows = verify.call("table.list", {"table": "turn_steps", "where": {"job_key": step_key}, "order_by": ["step_seq"]})["rows"]
        self.assertEqual(
            [(r["step_seq"], json.loads(r["payload_json"])["title"], r["status"]) for r in rows],
            [(1, "一", "done"), (2, "子任务", "done"), (3, "子一", "done"), (4, "三", "done"), (5, "子二", "done")],
        )


if __name__ == "__main__":
    unittest.main()
