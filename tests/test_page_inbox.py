"""Covey 2.0 Package 4 (主进程取件) unit tests and 5 real-process E2E suites (appendix A5, B-包 4, G #1)."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock
import urllib.request

from support.checkout import local_checkout
from support.records import write_job, write_topic
from support.state_service import ENTRY as STATE_ENTRY, end_group, local_temp_root

from covey.app import card_lanes
from covey.app.turns import auto_retry, detached
from covey.app.unified import UnifiedBridgeApp
from covey.app.web import page_inbox, web_ops
from covey.cards.question_cards import SET_ASIDE
from covey.core import (
    butler as core_butler,
    night_auto_advance,
    owner_identity,
    projects,
    revisits,
    web_sync as core_web,
)
from covey.core.file_lock import LOCK_ROOT_ENV
from covey.core.harness import HarnessCapabilities
from covey.core.jobs import BridgeReplyJob, find_job_record, topic_job_records
from covey.core.result import ExecutionOutcome
from covey.core.serving import LoopbackServer
from covey.core.state import read_object, write_json
from covey.core.topics import remember_topic_message
from covey.state import client as state_client, place

CHAT = "oc_page_inbox_owner"
OWNER = "ou_page_inbox_owner"
TOPIC = "a" * 32
TOPIC2 = "b" * 32


def _tok(seed: str) -> str:
    """Deterministic 16-hex question token matching ``questions.question_path`` validation."""
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16]


def _put_op(
    cli: state_client.Client,
    op_id: str,
    topic_id: str,
    kind: str,
    payload: dict,
    *,
    created_at: float | None = None,
) -> dict:
    raw = json.dumps({"kind": kind, "topic_id": topic_id, "payload": payload}, sort_keys=True, ensure_ascii=False)
    req_hash = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return cli.call(
        "page_op.put",
        {
            "op_id": op_id,
            "topic_id": topic_id,
            "kind": kind,
            "req_hash": req_hash,
            "payload": payload,
            "created_at": time.time() if created_at is None else float(created_at),
        },
    )


def _get_op(cli: state_client.Client, op_id: str) -> dict | None:
    res = cli.call("table.get", {"table": "workflows", "key": {"kind": "page_op", "wf_id": op_id}})
    row = res.get("row")
    return row if isinstance(row, dict) else None


def _op_message(row: dict | None) -> str:
    if not row:
        return ""
    doc = json.loads(row.get("payload_json") or "{}")
    return str(doc.get("message") or "")


def _wait_op_terminal(cli: state_client.Client, op_id: str, timeout: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        row = _get_op(cli, op_id)
        if row is not None and row.get("state") in page_inbox.TERMINAL_STATES:
            return row
        time.sleep(0.01)
    raise AssertionError(f"page_op {op_id} did not reach terminal state within {timeout}s; last={_get_op(cli, op_id)}")


def _make_question(
    state: Path,
    token: str,
    *,
    topic_id: str = TOPIC,
    chat_id: str = CHAT,
    job_id: int = 10,
    job_key: str = "job-ask-10",
    status: str = "pending",
    extra: dict | None = None,
) -> Path:
    if find_job_record(state, job_key) is None:
        write_job(
            state,
            job_key,
            job_id=job_id,
            topic_id=topic_id,
            chat_id=chat_id,
            status="waiting_user",
            backend="claude",
            model="claude-fable-5",
            effort="xhigh",
            model_settings_snapshot=True,
        )
    path = state / "questions" / f"{token}.json"
    record = {
        "token": token,
        "job_id": job_id,
        "job_key": job_key,
        "topic_id": topic_id,
        "chat_id": chat_id,
        "question_message_id": f"om_q_{token}",
        "request_id": f"req-{token}",
        "questions": [
            {
                "id": "q1",
                "question": "请选择方案",
                "options": [{"label": "方案 A"}, {"label": "方案 B"}],
                "recommended": 0,
            }
        ],
        "blocking": True,
        "status": status,
        "display_pending": False,
        "body_delivery_required": False,
        "created_at": time.time() - 5.0,
        "shown_at": time.time() - 4.0,
        "schema_version": 1,
        "revision": 1,
    }
    if extra:
        record.update(extra)
    write_json(path, record, ensure_ascii=False, indent=2)
    return path


class _PageDBHarness:
    """Real ``bin/covey_state.py serve`` subprocess hosting the bot's local page DB."""

    def __init__(self, test: unittest.TestCase) -> None:
        self.test = test
        tmp = tempfile.TemporaryDirectory(prefix="covey-pg4-", dir=local_temp_root())
        test.addCleanup(tmp.cleanup)
        locks = tempfile.TemporaryDirectory(prefix="covey-lk4-", dir="/dev/shm" if os.path.isdir("/dev/shm") else None)
        test.addCleanup(locks.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / "state"
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.workdir = self.root / "work"
        self.workdir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.locks = Path(locks.name)
        self.page_state = place.page_state_dir(self.state)
        self.page_state.mkdir(mode=0o700, parents=True, exist_ok=True)
        test.addCleanup(shutil.rmtree, self.page_state, True)
        self.folder = place.folder(self.page_state)
        self.folder.mkdir(mode=0o700, exist_ok=True)
        self.socket = place.page_socket_path(self.state, str(self.locks))
        env_patch = mock.patch.dict(os.environ, {LOCK_ROOT_ENV: str(self.locks)})
        env_patch.start()
        test.addCleanup(env_patch.stop)
        self.proc = self._start_state_service()
        self.client = state_client.Client(self.socket, role="test", proto_min=3, proto_max=3)
        test.addCleanup(self.client.close)

    def _start_state_service(self) -> subprocess.Popen:
        with open(self.folder / place.LOG, "ab") as logf:
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-B",
                    str(local_checkout() / STATE_ENTRY),
                    "serve",
                    "--state-dir",
                    str(self.page_state),
                    "--lock-root",
                    str(self.locks),
                ],
                stdin=subprocess.DEVNULL,
                stdout=logf,
                stderr=logf,
                start_new_session=True,
            )
        self.test.addCleanup(end_group, proc.pid, proc)
        deadline = time.monotonic() + 60.0
        while time.monotonic() < deadline:
            try:
                state_client.ping(self.socket)
                return proc
            except (state_client.Unreachable, state_client.Refused):
                time.sleep(0.05)
        self.test.fail("page state service failed to answer ping within 60s")

    def build_bridge(self, feishu_enabled: bool = False):
        write_json(self.state / owner_identity.FILE_NAME, {"owner_id": OWNER, "primary_space": CHAT}, ensure_ascii=False)
        if feishu_enabled:
            write_json(self.state / "owner-chat.json", {"chat_id": CHAT, "owner": OWNER}, ensure_ascii=False)
        app = UnifiedBridgeApp(script_path=local_checkout() / "bin/covey_bridge.py")
        app.runtime.log = lambda _msg: None
        app.runtime.feishu_enabled = feishu_enabled
        args = ["--state-dir", str(self.state), "--workdir", str(self.workdir)]
        if feishu_enabled:
            args.extend(["--profile", "test-feishu"])
        ctx = app.build_context(app.build_parser().parse_args(args))
        app.runtime.access.owner = OWNER
        app.runtime.access.chat = CHAT
        app.runtime.owner_open_id = OWNER
        app.runtime.owner_chat_id = CHAT
        app.runtime.feishu_enabled = feishu_enabled
        app.runtime.access.files.pop(owner_identity.FILE_NAME, None)
        core_butler.configure_state(self.state)
        self.test.addCleanup(app.runtime.shutdown.set)
        for sub in app.apps.values():
            sub.cards.create_streaming_reply = lambda *a, **kw: None
            sub.cards.update_record_elements = lambda *a, **kw: True
            sub.cards.repaint_browse_card = lambda *a, **kw: True
            sub.messenger.reply = lambda *a, **kw: "om_reply"
            sub.messenger.send_card = lambda *a, **kw: "om_card"
            sub.submission.precheck = lambda *a, **kw: ""
        write_topic(
            self.state,
            topic_id=TOPIC,
            chat_id=CHAT,
            harness_id="claude",
            workdir=str(self.workdir),
            workspace_name="work",
            workspace_locked=True,
        )
        return app, ctx

    def start_watcher(self, app: UnifiedBridgeApp, ctx) -> threading.Thread:
        app.page_inbox.recover_startup(ctx)
        watcher = threading.Thread(target=app.page_inbox.run, args=(ctx,), daemon=True, name="test-page-inbox")
        watcher.start()

        def _stop() -> None:
            app.runtime.shutdown.set()
            watcher.join(timeout=5.0)

        self.test.addCleanup(_stop)
        return watcher


class PageInboxUnitTest(unittest.TestCase):
    """Focused unit tests for A5 CAS/expiry/restart branches and Appendix G #1."""

    def test_never_expire_rules(self) -> None:
        tok = _tok("never_expire")
        self.assertTrue(page_inbox.is_never_expire("stop", {"target_job_id": "12"}))
        self.assertTrue(page_inbox.is_never_expire("stop", {"job_id": "13"}))
        self.assertTrue(page_inbox.is_never_expire("answer", {"token": tok, "hold_auto": True}))
        self.assertTrue(page_inbox.is_never_expire("answer", {"token": tok, "stop_auto": True}))
        self.assertFalse(page_inbox.is_never_expire("say", {"text": "hi"}))
        self.assertFalse(page_inbox.is_never_expire("recover", {"job_id": "12", "action": "retry"}))
        self.assertFalse(page_inbox.is_never_expire("answer", {"token": tok, "answers": {"q1": "方案 A"}}))
        self.assertFalse(page_inbox.is_never_expire("answer", {"token": tok, "override_auto": True}))
        self.assertFalse(page_inbox.is_never_expire("answer", {"token": tok, "aside": True}))
        self.assertFalse(page_inbox.is_never_expire("answer", {"token": tok, "restore": True}))

    def test_cas_conflict_skips_ops_run(self) -> None:
        env = _PageDBHarness(self)
        app, _ctx = env.build_bridge()
        called = []
        app.web_sync.ops.run = lambda row: (called.append(row), ("done", "ok"))[1]
        put = _put_op(env.client, "op_cas_conflict_1", TOPIC, "say", {"text": "hello", "delivery": "queue"})
        item = page_inbox.parse_workflow_row(put["row"])
        # Simulate another writer advancing revision before CAS runs.
        env.client.call(
            "table.upsert",
            {
                "table": "workflows",
                "row": {
                    "kind": "page_op",
                    "wf_id": "op_cas_conflict_1",
                    "topic_id": TOPIC,
                    "job_key": "",
                    "state": "running",
                    "payload_json": put["row"]["payload_json"],
                    "created_at": item["created_at"],
                    "updated_at": time.time(),
                },
                "expect_rev": item["revision"],
            },
        )
        got = app.page_inbox._cas_to_running(env.client, item, time.time())
        self.assertIsNone(got)
        self.assertEqual(called, [])

    def test_isolated_from_legacy_web_ledger(self) -> None:
        env = _PageDBHarness(self)
        app, ctx = env.build_bridge()
        env.start_watcher(app, ctx)
        _put_op(env.client, "op_no_legacy_ledger1", TOPIC, "say", {"text": "hi from v2", "delivery": "queue"})
        row = _wait_op_terminal(env.client, "op_no_legacy_ledger1")
        self.assertEqual(row["state"], "done", _op_message(row))
        self.assertFalse((env.state / "web_ops").exists())

    def test_auto_retry_g1_stop_mark_blocks_plan_and_cap(self) -> None:
        env = _PageDBHarness(self)
        app, ctx = env.build_bridge()
        harness = app.apps["claude"].harness
        harness.backend.capabilities = lambda _c: HarnessCapabilities(rate_limit_retry=True, incomplete_retry=True)
        write_job(
            env.state,
            "msg-g1-stopped",
            job_id=201,
            topic_id=TOPIC,
            chat_id=CHAT,
            status="running",
            backend="claude",
            cancel_requested_by="web",
        )
        job = BridgeReplyJob(
            job_id=201,
            user_text="hi",
            chat_id=CHAT,
            message_id="msg-g1-stopped",
            timeout=0,
            topic_id=TOPIC,
            workdir=ctx.workdir,
            history_path=ctx.history_path,
            session_path=ctx.session_path,
            sessions_dir=ctx.sessions_dir,
        )
        turn = SimpleNamespace(outcome=ExecutionOutcome("failed", "rate_limited"), verified_delivery=None, limit=None)
        planned, capped = auto_retry.plan_and_cap(harness, ctx, job, turn, now=time.time())
        self.assertIsNone(planned)
        self.assertEqual(capped, 0)
        rec = find_job_record(env.state, "msg-g1-stopped")
        self.assertEqual(auto_retry.blocker(app, rec, [rec], {"chat_id": CHAT, "harness_id": "claude"}), "stopped")

    def test_stop_ended_target_clears_auto_retry_revisit_and_question(self) -> None:
        env = _PageDBHarness(self)
        app, ctx = env.build_bridge()
        tok = _tok("ended_301")
        write_job(
            env.state,
            "msg-ended-301",
            job_id=301,
            topic_id=TOPIC,
            chat_id=CHAT,
            status="failed",
            backend="claude",
            auto_retry_state="pending",
            auto_retry_at=time.time() + 120.0,
            auto_retry_attempt=1,
            auto_retry_kind="rate_limited",
        )
        _make_question(env.state, tok, topic_id=TOPIC, job_id=301, job_key="msg-ended-301")
        revisits.change(
            env.state,
            TOPIC,
            lambda _cur: revisits.armed(TOPIC, CHAT, {"minutes": 5, "look": "看进展"}, by="agent", round_=1),
        )
        self.assertEqual(revisits.read(env.state, TOPIC).get("state"), revisits.PENDING)
        with mock.patch.dict(os.environ, {"COVEY_REVISIT": "1"}):
            env.start_watcher(app, ctx)
            _put_op(env.client, "op_stop_ended_301", TOPIC, "stop", {"target_job_id": "301"})
            row = _wait_op_terminal(env.client, "op_stop_ended_301")
            self.assertEqual(row["state"], "done", _op_message(row))
        q_after = read_object(env.state / "questions" / f"{tok}.json")
        self.assertEqual(q_after.get("status"), "cancelled")
        j_after = find_job_record(env.state, "msg-ended-301")
        self.assertEqual(j_after.get("auto_retry_state"), "cancelled")
        self.assertNotEqual(revisits.read(env.state, TOPIC).get("state"), revisits.PENDING)

    def test_submitting_recovery_live_runner_timeout_and_settle(self) -> None:
        env = _PageDBHarness(self)
        app, ctx = env.build_bridge()
        tok1, tok2, tok3 = _tok("sub_live_1"), _tok("sub_timeout_2"), _tok("sub_dead_3")
        # Case 1: Live runner still alive -> waits and transitions to done once question settles to answered.
        op1 = "op_sub_live_ok_01"
        q1_path = _make_question(
            env.state,
            tok1,
            job_id=401,
            job_key="job-live-401",
            status="submitting",
            extra={"answer_event": core_web.PREFIX + op1},
        )
        put1 = _put_op(env.client, op1, TOPIC, "answer", {"token": tok1, "answers": {"q1": "方案 A"}})
        env.client.call(
            "table.upsert",
            {
                "table": "workflows",
                "row": {**put1["row"], "state": "running", "updated_at": time.time()},
                "expect_rev": put1["row"]["revision"],
            },
        )
        # Case 2: Live runner alive but already >60s stuck in submitting -> transitions to uncertain (never stuck).
        op2 = "op_sub_timeout_02"
        _make_question(
            env.state,
            tok2,
            job_id=402,
            job_key="job-live-402",
            status="submitting",
            extra={"answer_event": core_web.PREFIX + op2},
        )
        old_ts = time.time() - 65.0
        put2 = _put_op(env.client, op2, TOPIC, "answer", {"token": tok2, "answers": {"q1": "方案 A"}}, created_at=old_ts)
        env.client.call(
            "table.upsert",
            {
                "table": "workflows",
                "row": {**put2["row"], "state": "running", "updated_at": old_ts},
                "expect_rev": put2["row"]["revision"],
            },
        )
        # Case 3: Asking job dead (not in live_keys) and no continuation job -> immediate uncertain.
        op3 = "op_sub_dead_03"
        _make_question(
            env.state,
            tok3,
            job_id=403,
            job_key="job-dead-403",
            status="submitting",
            extra={"answer_event": core_web.PREFIX + op3},
        )
        put3 = _put_op(env.client, op3, TOPIC, "answer", {"token": tok3, "answers": {"q1": "方案 A"}})
        env.client.call(
            "table.upsert",
            {
                "table": "workflows",
                "row": {**put3["row"], "state": "running", "updated_at": time.time()},
                "expect_rev": put3["row"]["revision"],
            },
        )
        with mock.patch.object(detached, "live_keys", return_value={"job-live-401", "job-live-402"}):
            env.start_watcher(app, ctx)
            self.assertEqual(_wait_op_terminal(env.client, op2)["state"], "uncertain")
            self.assertEqual(_wait_op_terminal(env.client, op3)["state"], "uncertain")
            self.assertEqual(_get_op(env.client, op1)["state"], "running")
            # Now live runner commits the question to answered -> watcher settles op1 to done.
            rec1 = read_object(q1_path)
            rec1["status"] = "answered"
            write_json(q1_path, rec1, ensure_ascii=False, indent=2)
            self.assertEqual(_wait_op_terminal(env.client, op1)["state"], "done")

    def test_startup_sequence_and_multi_stop_put_front_order(self) -> None:
        env = _PageDBHarness(self)
        app, _ctx = env.build_bridge()
        order: list[str] = []
        gate = threading.Event()
        released = threading.Event()

        def blocker():
            gate.set()
            released.wait(5.0)
            order.append("blocker")

        lane = app.web_sync.lane_of({"kind": "say", "topic_key": TOPIC}, CHAT)
        app.web_sync.op_lanes.put(lane, blocker)
        self.assertTrue(gate.wait(3.0))
        d_say = app.web_sync.op_lanes.put(lane, lambda: order.append("say_1"))
        d_stop2 = app.web_sync.op_lanes.put_front(lane, lambda: order.append("stop_2"))
        d_stop1 = app.web_sync.op_lanes.put_front(lane, lambda: order.append("stop_1"))
        released.set()
        for ev in (d_say, d_stop1, d_stop2):
            self.assertTrue(ev.wait(5.0))
        self.assertEqual(order, ["blocker", "stop_1", "stop_2", "say_1"])

    def test_regression_poison_n_isolated_at_startup_and_live(self) -> None:
        """Bad non-integer n (startup & live) and broken JSON fail singly without blocking valid ops."""
        env = _PageDBHarness(self)
        app, ctx = env.build_bridge()
        write_topic(
            env.state,
            topic_id=TOPIC2,
            chat_id=CHAT,
            harness_id="claude",
            workdir=str(env.workdir),
            workspace_name="work",
            workspace_locked=True,
        )
        ran: list[str] = []
        app.web_sync.ops.say = lambda _s, _c, row, _p: (ran.append(str(row["op_id"])), "ok")[1]
        write_job(env.state, "msg-r2-901", job_id=901, topic_id=TOPIC, chat_id=CHAT, status="running", backend="claude")
        job = BridgeReplyJob(
            job_id=901, user_text="run", chat_id=CHAT, message_id="msg-r2-901", timeout=0, topic_id=TOPIC,
            workdir=ctx.workdir, history_path=ctx.history_path, session_path=ctx.session_path, sessions_dir=ctx.sessions_dir,
        )
        job.execution_started = True
        app.runtime.jobs.register(job)

        # Startup batch: one poisoned row with string n alongside good stop & good say.
        env.client.call(
            "table.upsert",
            {
                "table": "workflows",
                "row": {
                    "kind": "page_op",
                    "wf_id": "op_poison_start1",
                    "topic_id": TOPIC,
                    "job_key": "",
                    "state": "accepted",
                    "payload_json": json.dumps({"n": "abc", "kind": "say", "payload": {"text": "bad"}}),
                    "created_at": time.time(),
                    "updated_at": time.time(),
                },
            },
        )
        _put_op(env.client, "op_good_start_say", TOPIC2, "say", {"text": "hi", "delivery": "queue"})
        _put_op(env.client, "op_good_start_stp", TOPIC, "stop", {"target_job_id": "901"})
        watcher = env.start_watcher(app, ctx)

        self.assertEqual(_wait_op_terminal(env.client, "op_poison_start1")["state"], "failed")
        self.assertEqual(_wait_op_terminal(env.client, "op_good_start_say")["state"], "done")
        self.assertEqual(_wait_op_terminal(env.client, "op_good_start_stp")["state"], "done")
        self.assertTrue(job.cancel_event.is_set())

        # Live batch: dict n and broken JSON never kill the watcher or block subsequent good ops.
        env.client.call(
            "table.upsert",
            {
                "table": "workflows",
                "row": {
                    "kind": "page_op",
                    "wf_id": "op_poison_live_1",
                    "topic_id": TOPIC2,
                    "job_key": "",
                    "state": "accepted",
                    "payload_json": json.dumps({"n": {"bad": 1}, "kind": "say", "payload": {"text": "x"}}),
                    "created_at": time.time(),
                    "updated_at": time.time(),
                },
            },
        )
        env.client.call(
            "table.upsert",
            {
                "table": "workflows",
                "row": {
                    "kind": "page_op",
                    "wf_id": "op_poison_json_1",
                    "topic_id": TOPIC2,
                    "job_key": "",
                    "state": "accepted",
                    "payload_json": "{broken",
                    "created_at": time.time(),
                    "updated_at": time.time(),
                },
            },
        )
        _put_op(env.client, "op_good_live_say", TOPIC2, "say", {"text": "still alive", "delivery": "queue"})
        self.assertEqual(_wait_op_terminal(env.client, "op_poison_live_1")["state"], "failed")
        self.assertEqual(_wait_op_terminal(env.client, "op_poison_json_1")["state"], "failed")
        self.assertEqual(_wait_op_terminal(env.client, "op_good_live_say")["state"], "done")
        self.assertTrue(watcher.is_alive())
        self.assertEqual(ran, ["op_good_start_say", "op_good_live_say"])

    def test_regression_db_pause_6s_resyncs_stop(self) -> None:
        """Pausing the real page DB for 6 s (SIGSTOP/SIGCONT) never drops a stop op."""
        env = _PageDBHarness(self)
        app, ctx = env.build_bridge()
        write_topic(
            env.state,
            topic_id=TOPIC2,
            chat_id=CHAT,
            harness_id="claude",
            workdir=str(env.workdir),
            workspace_name="work",
            workspace_locked=True,
        )
        app.web_sync.ops.say = lambda _s, _c, _r, _p: "ok"
        write_job(env.state, "msg-r1-902", job_id=902, topic_id=TOPIC, chat_id=CHAT, status="running", backend="claude")
        job = BridgeReplyJob(
            job_id=902, user_text="run", chat_id=CHAT, message_id="msg-r1-902", timeout=0, topic_id=TOPIC,
            workdir=ctx.workdir, history_path=ctx.history_path, session_path=ctx.session_path, sessions_dir=ctx.sessions_dir,
        )
        job.execution_started = True
        app.runtime.jobs.register(job)
        env.start_watcher(app, ctx)

        lane = app.web_sync.lane_of({"kind": "stop", "topic_key": TOPIC}, CHAT)
        gate, hold = threading.Event(), threading.Event()
        self.addCleanup(hold.set)
        app.web_sync.op_lanes.put(lane, lambda: (gate.set(), hold.wait(20.0)))
        self.assertTrue(gate.wait(3.0))

        _put_op(env.client, "op_pause_stop_01", TOPIC, "stop", {"target_job_id": "902"})
        time.sleep(0.5)
        os.kill(env.proc.pid, signal.SIGSTOP)
        self.addCleanup(lambda: os.kill(env.proc.pid, signal.SIGCONT) if env.proc.poll() is None else None)
        hold.set()
        time.sleep(6.0)
        os.kill(env.proc.pid, signal.SIGCONT)

        _put_op(env.client, "op_pause_later01", TOPIC2, "say", {"text": "after resume", "delivery": "queue"})
        self.assertEqual(_wait_op_terminal(env.client, "op_pause_later01", timeout=20.0)["state"], "done")
        self.assertEqual(_wait_op_terminal(env.client, "op_pause_stop_01", timeout=20.0)["state"], "done")
        self.assertTrue(job.cancel_event.is_set())

    def test_regression_busy_refused_and_finish_failure_resync(self) -> None:
        """Transient Refused('busy') in consume or failed _finish_op triggers resync without losing ops."""
        env = _PageDBHarness(self)
        app, ctx = env.build_bridge()
        write_topic(
            env.state,
            topic_id=TOPIC2,
            chat_id=CHAT,
            harness_id="claude",
            workdir=str(env.workdir),
            workspace_name="work",
            workspace_locked=True,
        )
        ran: list[str] = []
        app.web_sync.ops.say = lambda _s, _c, row, _p: (ran.append(str(row["op_id"])), "ok")[1]
        env.start_watcher(app, ctx)

        # Part A: page DB answers Refused('busy') once during _consume_changes.
        orig_fetch = app.page_inbox._fetch_row
        busy_hit: list[int] = []

        def _busy_once(cli, op_id, timeout=state_client.TIMEOUT):
            if op_id == "op_busy_say_0001" and not busy_hit:
                busy_hit.append(1)
                raise state_client.Refused("busy", "the service is draining")
            return orig_fetch(cli, op_id, timeout)

        app.page_inbox._fetch_row = _busy_once
        _put_op(env.client, "op_busy_say_0001", TOPIC, "say", {"text": "must not drop", "delivery": "queue"})
        _put_op(env.client, "op_busy_say_0002", TOPIC2, "say", {"text": "next op", "delivery": "queue"})
        self.assertEqual(_wait_op_terminal(env.client, "op_busy_say_0001", timeout=15.0)["state"], "done")
        self.assertEqual(_wait_op_terminal(env.client, "op_busy_say_0002", timeout=15.0)["state"], "done")
        self.assertEqual(len(busy_hit), 1)
        self.assertIn("op_busy_say_0001", ran)

        # Part B: Real _finish_op hits transient Unreachable once -> sets _resync itself and recovers the row.
        orig_call = state_client.Client.call
        finish_hit: list[int] = []

        def _fail_finish_upsert_once(cli_self, op, args=None, *a, **kw):
            row_arg = (args or {}).get("row") if isinstance(args, dict) else None
            if (
                op == "table.upsert"
                and isinstance(row_arg, dict)
                and row_arg.get("wf_id") == "op_fin_fail_0001"
                and row_arg.get("state") in page_inbox.TERMINAL_STATES
                and not finish_hit
            ):
                finish_hit.append(1)
                raise state_client.Unreachable("simulated transient page DB drop on finish")
            return orig_call(cli_self, op, args, *a, **kw)

        with mock.patch.object(state_client.Client, "call", _fail_finish_upsert_once):
            _put_op(env.client, "op_fin_fail_0001", TOPIC, "say", {"text": "finish retry", "delivery": "queue"})
            row_fin = _wait_op_terminal(env.client, "op_fin_fail_0001", timeout=20.0)
        self.assertEqual(row_fin["state"], "uncertain")
        self.assertEqual(len(finish_hit), 1)

    def test_regression_startup_catch_up_bounded_when_op_hangs(self) -> None:
        """A hung op during startup recovery cannot stall Bridge startup past CATCH_UP_WAIT_SECONDS."""
        env = _PageDBHarness(self)
        app, ctx = env.build_bridge()
        hold = threading.Event()
        self.addCleanup(hold.set)
        app.web_sync.ops.say = lambda *_a: (hold.wait(30.0), "ok")[1]
        _put_op(env.client, "op_slow_start_01", TOPIC, "say", {"text": "slow", "delivery": "queue"})

        with mock.patch.object(page_inbox, "CATCH_UP_WAIT_SECONDS", 1.0):
            t0 = time.monotonic()
            app.page_inbox.recover_startup(ctx)
            elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 4.0, f"recover_startup stalled for {elapsed:.2f}s despite 1.0s batch cap")
        hold.set()
        self.assertEqual(_wait_op_terminal(env.client, "op_slow_start_01", timeout=10.0)["state"], "done")

    def test_regression_socket_path_error_isolated_in_startup_and_watcher(self) -> None:
        """OSError or ValueError from page_socket_path never aborts Bridge startup or crashes run()."""
        env = _PageDBHarness(self)
        app, ctx = env.build_bridge()
        for exc in (OSError("no writable local directory available"), ValueError("socket path is over 100 bytes")):
            app.page_inbox._clients.clear()
            with mock.patch.object(place, "page_socket_path", side_effect=exc):
                app.page_inbox.recover_startup(ctx)
                self.assertFalse(app.page_inbox._startup_synced)
                t = threading.Thread(target=app.page_inbox.run, args=(ctx,), daemon=True)
                t.start()
                time.sleep(0.15)
                self.assertTrue(t.is_alive())
                app.runtime.shutdown.set()
                t.join(timeout=3.0)
                self.assertFalse(t.is_alive())
                app.runtime.shutdown.clear()


def _run_sigkill_worker(
    state: Path,
    workdir: Path,
    locks: Path,
    op_id: str,
    setup_code: str,
) -> int:
    """Spawn a real child Bridge process that executes ``page_inbox`` up to a crash hook, then kill it with SIGKILL."""
    ready = state.parent / f"kill-ready-{op_id}.flag"
    script = state.parent / f"kill-driver-{op_id}.py"
    checkout = local_checkout()
    driver_src = f"""
import os, sys, time, threading
from pathlib import Path
sys.path.insert(0, {str(checkout)!r})
sys.path.insert(0, {str(checkout / 'tests')!r})
os.environ[{LOCK_ROOT_ENV!r}] = {str(locks)!r}
from covey.app.unified import UnifiedBridgeApp
from covey.core import butler as core_butler, inbound_ledger, night_auto_advance, owner_identity
from covey.core.state import read_object, write_json

state = Path({str(state)!r})
workdir = Path({str(workdir)!r})
ready = Path({str(ready)!r})
write_json(state / owner_identity.FILE_NAME, {{"owner_id": {OWNER!r}, "primary_space": {CHAT!r}}}, ensure_ascii=False)
app = UnifiedBridgeApp(script_path=Path({str(checkout / 'bin/covey_bridge.py')!r}))
app.runtime.log = lambda m: print(m, flush=True)
app.runtime.feishu_enabled = False
ctx = app.build_context(app.build_parser().parse_args(["--state-dir", str(state), "--workdir", str(workdir)]))
app.runtime.access.owner = {OWNER!r}
app.runtime.access.chat = {CHAT!r}
app.runtime.owner_open_id = {OWNER!r}
app.runtime.owner_chat_id = {CHAT!r}
app.runtime.access.files.pop(owner_identity.FILE_NAME, None)
core_butler.configure_state(state)
for sub in app.apps.values():
    sub.cards.create_streaming_reply = lambda *a, **kw: None
    sub.cards.update_record_elements = lambda *a, **kw: True
    sub.messenger.reply = lambda *a, **kw: "om_r"
    sub.messenger.send_card = lambda *a, **kw: "om_c"
    sub.submission.precheck = lambda *a, **kw: ""

def crash_here():
    ready.write_text("ready", encoding="utf-8")
    time.sleep(60.0)

{setup_code}

app.page_inbox.recover_startup(ctx)
t = threading.Thread(target=app.page_inbox.run, args=(ctx,), daemon=True)
t.start()
time.sleep(60.0)
"""
    script.write_text(driver_src, encoding="utf-8")
    log_path = state.parent / f"kill-driver-{op_id}.log"
    with open(log_path, "wb") as logf:
        proc = subprocess.Popen(
            [sys.executable, "-B", str(script)],
            stdin=subprocess.DEVNULL,
            stdout=logf,
            stderr=logf,
            start_new_session=True,
        )
    try:
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            if ready.exists():
                break
            if proc.poll() is not None:
                body = log_path.read_text(encoding="utf-8", errors="replace")
                raise AssertionError(f"crash child exited early rc={proc.returncode}\nlog={body}")
            time.sleep(0.02)
        if not ready.exists():
            end_group(proc.pid, proc)
            body = log_path.read_text(encoding="utf-8", errors="replace")
            raise AssertionError(f"crash child never reached crash point for op={op_id}\nlog={body}")
        os.kill(proc.pid, signal.SIGKILL)
        return proc.wait(timeout=10.0)
    finally:
        if proc.poll() is None:
            end_group(proc.pid, proc)


class PageInboxE2ETest(unittest.TestCase):
    """All 5 real-process end-to-end test suites specified in appendix B-包 4."""

    def test_e2e_1_kill_recovery_idempotent_all_five_ops(self) -> None:
        """E2E #1: Kill before/during/after across say, stop, recover, answer variants, project inline & autonomy."""
        env = _PageDBHarness(self)
        write_topic(
            env.state,
            topic_id=TOPIC,
            chat_id=CHAT,
            harness_id="claude",
            workdir=str(env.workdir),
            workspace_name="work",
            workspace_locked=True,
        )
        # 1) say: killed DURING running BEFORE job written -> uncertain; AFTER job written -> done (no duplicate).
        op_say_uncertain = "op_e2e1_say_unc"
        op_say_written = "op_e2e1_say_done"
        _put_op(env.client, op_say_uncertain, TOPIC, "say", {"text": "never double send", "delivery": "queue"})
        rc = _run_sigkill_worker(
            env.state,
            env.workdir,
            env.locks,
            op_say_uncertain,
            """
app.web_sync.ops.say = lambda _s, _c, row, _p: crash_here() if row["op_id"] == "op_e2e1_say_unc" else "ok"
""",
        )
        self.assertEqual(rc, -signal.SIGKILL)
        self.assertEqual(_get_op(env.client, op_say_uncertain)["state"], "running")

        _put_op(env.client, op_say_written, TOPIC, "say", {"text": "already wrote job", "delivery": "queue"})
        rc = _run_sigkill_worker(
            env.state,
            env.workdir,
            env.locks,
            op_say_written,
            """
orig_say = app.web_sync.ops.say
def _say_then_crash(s, c, row, p):
    res = orig_say(s, c, row, p)
    if row["op_id"] == "op_e2e1_say_done":
        crash_here()
    return res
app.web_sync.ops.say = _say_then_crash
""",
        )
        self.assertEqual(rc, -signal.SIGKILL)
        self.assertEqual(_get_op(env.client, op_say_written)["state"], "running")

        # 2) recover: killed DURING running BEFORE retry job -> uncertain; AFTER retry job -> done.
        write_job(env.state, "msg-fail-11", job_id=11, topic_id=TOPIC, chat_id=CHAT, status="failed", backend="claude")
        op_rec_unc = "op_e2e1_rec_unc"
        _put_op(env.client, op_rec_unc, TOPIC, "recover", {"job_id": "11", "action": "retry"})
        rc = _run_sigkill_worker(
            env.state,
            env.workdir,
            env.locks,
            op_rec_unc,
            """
app.web_sync.ops.recover = lambda _s, _c, row, _p: crash_here() if row["op_id"] == "op_e2e1_rec_unc" else "ok"
""",
        )
        self.assertEqual(rc, -signal.SIGKILL)

        op_rec_done = "op_e2e1_rec_done"
        _put_op(env.client, op_rec_done, TOPIC, "recover", {"job_id": "11", "action": "retry"})
        write_job(
            env.state,
            web_ops.RECOVER_PREFIX + op_rec_done,
            job_id=12,
            topic_id=TOPIC,
            chat_id=CHAT,
            status="queued",
            backend="claude",
        )
        put_rec_done = _get_op(env.client, op_rec_done)
        env.client.call(
            "table.upsert",
            {
                "table": "workflows",
                "row": {**put_rec_done, "state": "running", "updated_at": time.time()},
                "expect_rev": put_rec_done["revision"],
            },
        )

        # 3) answer aside killed mid-running, then Feishu restores (restored_at > created_at) -> failed (never re-aside).
        tok_aside = _tok("e2e1_aside")
        op_aside_race = "op_e2e1_aside_race"
        q_aside_path = _make_question(env.state, tok_aside, job_id=21, job_key="job-21")
        _put_op(env.client, op_aside_race, TOPIC, "answer", {"token": tok_aside, "aside": True})
        rc = _run_sigkill_worker(
            env.state,
            env.workdir,
            env.locks,
            op_aside_race,
            """
orig_aside = app.web_sync.ops.aside
def _aside_then_crash(s, c, row, rec, *, restore=False):
    res = orig_aside(s, c, row, rec, restore=restore)
    if row["op_id"] == "op_e2e1_aside_race":
        crash_here()
    return res
app.web_sync.ops.aside = _aside_then_crash
""",
        )
        self.assertEqual(rc, -signal.SIGKILL)
        # Simulate Feishu owner restoring the question after op_aside_race was created.
        q_aside = read_object(q_aside_path)
        q_aside["status"] = "pending"
        q_aside["set_aside_event"] = ""
        q_aside["restored_at"] = time.time() + 10.0
        write_json(q_aside_path, q_aside, ensure_ascii=False, indent=2)

        # 4) override_auto killed right after stamping overridden_at (missing new card + continuation still running).
        tok_ov = _tok("e2e1_ov")
        new_tok = _tok("e2e1_override_new")
        op_override = "op_e2e1_override_mid"
        write_job(env.state, f"answer-{tok_ov}", job_id=32, topic_id=TOPIC, chat_id=CHAT, status="running", backend="claude")
        _make_question(
            env.state,
            tok_ov,
            job_id=31,
            job_key="job-31",
            status="answered",
            extra={
                "response_kind": night_auto_advance.KIND,
                "continuation_job_id": 32,
                night_auto_advance.CONTROL: {
                    "overridden_at": time.time(),
                    "override_token": new_tok,
                },
            },
        )
        put_ov = _put_op(env.client, op_override, TOPIC, "answer", {"token": tok_ov, "override_auto": True})
        env.client.call(
            "table.upsert",
            {
                "table": "workflows",
                "row": {**put_ov["row"], "state": "running", "updated_at": time.time()},
                "expect_rev": put_ov["row"]["revision"],
            },
        )

        # 5) Accepted (killed BEFORE execution) ops covering normal answer, skip, delegate, from_project_inline,
        #    restore, hold_auto, stop_auto.
        tok_norm = _tok("e2e1_norm")
        tok_skip = _tok("e2e1_skip")
        tok_delg = _tok("e2e1_delg")
        tok_proj = _tok("e2e1_proj")
        tok_rest = _tok("e2e1_rest")
        tok_hold = _tok("e2e1_hold")
        tok_stpa = _tok("e2e1_stpa")
        _make_question(env.state, tok_norm, job_id=41, job_key="job-41")
        _make_question(env.state, tok_skip, job_id=42, job_key="job-42")
        _make_question(env.state, tok_delg, job_id=43, job_key="job-43")
        _make_question(env.state, tok_proj, job_id=44, job_key="job-44")
        write_topic(
            env.state,
            topic_id=TOPIC2,
            chat_id=CHAT,
            harness_id="claude",
            workdir=str(env.workdir),
            workspace_name="work",
            workspace_locked=True,
        )
        _make_question(env.state, tok_rest, topic_id=TOPIC2, job_id=45, job_key="job-45", status=SET_ASIDE)
        _make_question(env.state, tok_hold, topic_id=TOPIC2, job_id=46, job_key="job-46")
        write_job(env.state, f"answer-{tok_stpa}", job_id=48, topic_id=TOPIC, chat_id=CHAT, status="running", backend="claude")
        _make_question(
            env.state,
            tok_stpa,
            job_id=47,
            job_key="job-47",
            status="answered",
            extra={"response_kind": night_auto_advance.KIND, "continuation_job_id": 48},
        )
        _put_op(env.client, "op_e2e1_ans_norm", TOPIC, "answer", {"token": tok_norm, "answers": {"q1": "方案 A"}})
        _put_op(env.client, "op_e2e1_ans_skip", TOPIC, "answer", {"token": tok_skip, "skip": True, "note": "先按我说的补充"})
        _put_op(env.client, "op_e2e1_ans_delg", TOPIC, "answer", {"token": tok_delg, "delegate": True})
        _put_op(
            env.client,
            "op_e2e1_ans_proj",
            TOPIC,
            "answer",
            {"token": tok_proj, "from_project_inline": True, "answers": {"q1": "方案 B"}},
        )
        _put_op(env.client, "op_e2e1_ans_rest", TOPIC2, "answer", {"token": tok_rest, "restore": True})
        _put_op(env.client, "op_e2e1_ans_hold", TOPIC2, "answer", {"token": tok_hold, "hold_auto": True})
        _put_op(env.client, "op_e2e1_ans_stpa", TOPIC, "answer", {"token": tok_stpa, "stop_auto": True})

        # Fresh Bridge restarts and recovers every interrupted + accepted op.
        app, ctx = env.build_bridge()
        cont32 = BridgeReplyJob(
            job_id=32,
            user_text="auto cont",
            chat_id=CHAT,
            message_id=f"answer-{tok_ov}",
            timeout=0,
            topic_id=TOPIC,
            workdir=ctx.workdir,
            history_path=ctx.history_path,
            session_path=ctx.session_path,
            sessions_dir=ctx.sessions_dir,
        )
        app.runtime.jobs.register(cont32)
        env.start_watcher(app, ctx)

        self.assertEqual(_wait_op_terminal(env.client, op_say_uncertain)["state"], "uncertain")
        self.assertIsNone(find_job_record(env.state, core_web.PREFIX + op_say_uncertain))
        self.assertEqual(_wait_op_terminal(env.client, op_say_written)["state"], "done")
        say_done_jobs = [r for r in topic_job_records(env.state, TOPIC) if r.get("message_id") == core_web.PREFIX + op_say_written]
        self.assertEqual(len(say_done_jobs), 1)

        self.assertEqual(_wait_op_terminal(env.client, op_rec_unc)["state"], "uncertain")
        self.assertEqual(_wait_op_terminal(env.client, op_rec_done)["state"], "done")

        self.assertEqual(_wait_op_terminal(env.client, op_aside_race)["state"], "failed")
        self.assertEqual(read_object(q_aside_path).get("status"), "pending")

        self.assertEqual(_wait_op_terminal(env.client, op_override)["state"], "done")
        self.assertEqual(read_object(env.state / "questions" / f"{new_tok}.json").get("status"), "pending")
        self.assertTrue(cont32.cancel_event.is_set())

        for oid in (
            "op_e2e1_ans_norm",
            "op_e2e1_ans_skip",
            "op_e2e1_ans_delg",
            "op_e2e1_ans_proj",
            "op_e2e1_ans_rest",
            "op_e2e1_ans_hold",
            "op_e2e1_ans_stpa",
        ):
            res = _wait_op_terminal(env.client, oid)
            self.assertEqual(res["state"], "done", f"{oid}: {_op_message(res)}")

        self.assertEqual(read_object(env.state / "questions" / f"{tok_norm}.json").get("status"), "answered")
        skip_rec = read_object(env.state / "questions" / f"{tok_skip}.json")
        self.assertEqual(skip_rec.get("status"), "answered")
        self.assertIn("先按我说的补充", str(skip_rec.get("supplement", "")))
        self.assertEqual(read_object(env.state / "questions" / f"{tok_delg}.json").get("response_kind"), "delegate")
        self.assertEqual(read_object(env.state / "questions" / f"{tok_proj}.json").get("status"), "answered")
        self.assertEqual(read_object(env.state / "questions" / f"{tok_rest}.json").get("status"), "pending")
        self.assertTrue(read_object(env.state / "questions" / f"{tok_hold}.json").get(night_auto_advance.HELD))
        self.assertTrue(night_auto_advance.control(read_object(env.state / "questions" / f"{tok_stpa}.json")).get("stopped_at"))

        # Restart a second time AFTER done: already-terminal rows remain untouched (at-most-once).
        app2, ctx2 = env.build_bridge()
        app2.page_inbox.recover_startup(ctx2)
        self.assertEqual(_get_op(env.client, "op_e2e1_ans_norm")["state"], "done")
        self.assertFalse((env.state / "web_ops").exists())

    def test_e2e_2_butler_inbound_ledger_kill_recovery(self) -> None:
        """E2E #2: Butler say merged / stop_word killed mid-running -> recovers via inbound_ledger as done (re-stops)."""
        env = _PageDBHarness(self)
        butler_tid = core_butler.butler_topic_id(CHAT)
        write_topic(
            env.state,
            topic_id=butler_tid,
            chat_id=CHAT,
            harness_id="claude",
            workdir=str(env.workdir),
            workspace_name="work",
            workspace_locked=True,
            is_butler=True,
        )
        # Case A: Butler say merged into an existing job (recorded in inbound_ledger as supplement, NO own job record).
        op_merge = "op_e2e2_butler_merge"
        _put_op(env.client, op_merge, butler_tid, "say", {"text": "补充给管家的内容"})
        rc = _run_sigkill_worker(
            env.state,
            env.workdir,
            env.locks,
            op_merge,
            f"""
def _merge_then_crash(s, c, row, p):
    if row["op_id"] == {op_merge!r}:
        inbound_ledger.note(s, "web-" + row["op_id"], fate="supplement", job_id=77, topic_id={butler_tid!r})
        crash_here()
    return "ok"
app.web_sync.ops.say = _merge_then_crash
""",
        )
        self.assertEqual(rc, -signal.SIGKILL)
        self.assertEqual(_get_op(env.client, op_merge)["state"], "running")

        # Case B: Butler say was a stop-word (inbound_ledger fate='stop_word') killed before job #88 actually stopped.
        op_stopword = "op_e2e2_butler_stopw"
        _put_op(env.client, op_stopword, butler_tid, "say", {"text": "停"})
        rc = _run_sigkill_worker(
            env.state,
            env.workdir,
            env.locks,
            op_stopword,
            f"""
def _stopword_then_crash(s, c, row, p):
    if row["op_id"] == {op_stopword!r}:
        inbound_ledger.note(s, "web-" + row["op_id"], fate="stop_word", job_id=88, topic_id={butler_tid!r})
        crash_here()
    return "ok"
app.web_sync.ops.say = _stopword_then_crash
""",
        )
        self.assertEqual(rc, -signal.SIGKILL)
        self.assertEqual(_get_op(env.client, op_stopword)["state"], "running")

        # Fresh Bridge restarts with butler job #88 still running in runtime.jobs.
        app, ctx = env.build_bridge()
        write_job(env.state, "msg-butler-88", job_id=88, topic_id=butler_tid, chat_id=CHAT, status="running", backend="claude")
        butler_job = BridgeReplyJob(
            job_id=88,
            user_text="long butler run",
            chat_id=CHAT,
            message_id="msg-butler-88",
            timeout=0,
            topic_id=butler_tid,
            workdir=ctx.workdir,
            history_path=ctx.history_path,
            session_path=ctx.session_path,
            sessions_dir=ctx.sessions_dir,
        )
        app.runtime.jobs.register(butler_job)
        env.start_watcher(app, ctx)

        row_merge = _wait_op_terminal(env.client, op_merge)
        row_stopw = _wait_op_terminal(env.client, op_stopword)
        self.assertEqual(row_merge["state"], "done", _op_message(row_merge))
        self.assertEqual(row_stopw["state"], "done", _op_message(row_stopw))
        self.assertTrue(butler_job.cancel_event.is_set(), "stop_word recovery must finish stopping active butler job")
        self.assertIsNone(find_job_record(env.state, core_web.PREFIX + op_merge))

    def test_e2e_3_downtime_15m_expiry_and_stop_priority(self) -> None:
        """E2E #3: After 15 min downtime, say/recover/normal answer expire; stop/hold_auto/stop_auto run with stop first."""
        env = _PageDBHarness(self)
        app, ctx = env.build_bridge()
        old = time.time() - 950.0  # > 15 minutes ago

        write_job(env.state, "msg-run-501", job_id=501, topic_id=TOPIC, chat_id=CHAT, status="running", backend="claude")
        write_job(env.state, "msg-q-502", job_id=502, topic_id=TOPIC, chat_id=CHAT, status="queued", backend="claude")
        write_job(env.state, "msg-fail-500", job_id=500, topic_id=TOPIC, chat_id=CHAT, status="failed", backend="claude")
        run_job = BridgeReplyJob(
            job_id=501, user_text="run", chat_id=CHAT, message_id="msg-run-501", timeout=0, topic_id=TOPIC,
            workdir=ctx.workdir, history_path=ctx.history_path, session_path=ctx.session_path, sessions_dir=ctx.sessions_dir,
        )
        run_job.execution_started = True
        q_job = BridgeReplyJob(
            job_id=502, user_text="queued", chat_id=CHAT, message_id="msg-q-502", timeout=0, topic_id=TOPIC,
            workdir=ctx.workdir, history_path=ctx.history_path, session_path=ctx.session_path, sessions_dir=ctx.sessions_dir,
        )
        app.runtime.jobs.register(run_job)
        app.runtime.jobs.register(q_job)

        write_topic(
            env.state,
            topic_id=TOPIC2,
            chat_id=CHAT,
            harness_id="claude",
            workdir=str(env.workdir),
            workspace_name="work",
            workspace_locked=True,
        )
        tok_norm = _tok("exp_norm")
        tok_hold = _tok("exp_hold")
        tok_stpa = _tok("exp_stpa")
        tok_over = _tok("exp_over")
        _make_question(env.state, tok_norm, topic_id=TOPIC2, job_id=510, job_key="job-510")
        _make_question(env.state, tok_hold, topic_id=TOPIC2, job_id=511, job_key="job-511")
        _make_question(
            env.state,
            tok_stpa,
            topic_id=TOPIC2,
            job_id=512,
            job_key="job-512",
            status="answered",
            extra={"response_kind": night_auto_advance.KIND, "continuation_job_id": 501},
        )
        _make_question(
            env.state,
            tok_over,
            topic_id=TOPIC2,
            job_id=513,
            job_key="job-513",
            status="answered",
            extra={"response_kind": night_auto_advance.KIND, "continuation_job_id": 501},
        )

        # Enqueue while Bridge is down (note stops have LARGER n than hold_auto/stop_auto!).
        _put_op(env.client, "op_e3_say", TOPIC2, "say", {"text": "too old"}, created_at=old)
        _put_op(env.client, "op_e3_rec", TOPIC, "recover", {"job_id": "500", "action": "retry"}, created_at=old)
        _put_op(env.client, "op_e3_ans", TOPIC2, "answer", {"token": tok_norm, "answers": {"q1": "方案 A"}}, created_at=old)
        _put_op(env.client, "op_e3_over", TOPIC2, "answer", {"token": tok_over, "override_auto": True}, created_at=old)
        _put_op(env.client, "op_e3_hold", TOPIC2, "answer", {"token": tok_hold, "hold_auto": True}, created_at=old)
        _put_op(env.client, "op_e3_stpa", TOPIC2, "answer", {"token": tok_stpa, "stop_auto": True}, created_at=old)
        _put_op(env.client, "op_e3_stop_run", TOPIC, "stop", {"target_job_id": "501"}, created_at=old)
        _put_op(env.client, "op_e3_stop_q", TOPIC, "stop", {"job_id": "502"}, created_at=old)

        ran_order: list[str] = []
        orig_run = app.web_sync.ops.run

        def _track_run(row):
            ran_order.append(str(row.get("op_id")))
            return orig_run(row)

        app.web_sync.ops.run = _track_run
        env.start_watcher(app, ctx)

        for exp_id in ("op_e3_say", "op_e3_rec", "op_e3_ans", "op_e3_over"):
            self.assertEqual(_wait_op_terminal(env.client, exp_id)["state"], "expired")
            self.assertNotIn(exp_id, ran_order)

        for keep_id in ("op_e3_stop_run", "op_e3_stop_q", "op_e3_hold", "op_e3_stpa"):
            res = _wait_op_terminal(env.client, keep_id)
            self.assertEqual(res["state"], "done", f"{keep_id}: {_op_message(res)}")

        # Both stops MUST run before hold_auto & stop_auto, and in ascending n order between themselves.
        self.assertEqual(ran_order[:2], ["op_e3_stop_run", "op_e3_stop_q"])
        self.assertEqual(ran_order[2:], ["op_e3_hold", "op_e3_stpa"])
        self.assertTrue(run_job.cancel_event.is_set())
        self.assertTrue(q_job.cancelled_before_start)

    def test_e2e_4_concurrent_answer_race_10_rounds_same_and_diff(self) -> None:
        """E2E #4: 10 rounds same-answer + 10 rounds diff-answer races between new page & Feishu/legacy web."""
        env = _PageDBHarness(self)
        app, ctx = env.build_bridge(feishu_enabled=True)
        claude_app = app.apps["claude"]

        # Track Feishu 3-place sync: (1) question card paint, (2) answered task card repaint, (3) answer notice card.
        sync_events: dict[str, set[str]] = {}
        sync_lock = threading.Lock()
        orig_paint = claude_app.questions.paint_question_state
        orig_repaint_browse = claude_app.cards.repaint_browse_card

        def _rec_paint(c, record):
            tok = str(record.get("token") or "")
            with sync_lock:
                sync_events.setdefault(tok, set()).add("question_card")
            return orig_paint(c, record)

        def _rec_paint_answered(_c, _ch, _jid, previous):
            key = str((previous or {}).get("key") or "")
            rec = find_job_record(env.state, key) if key else None
            resumed = str((rec or {}).get("resumed_by") or "")
            if resumed.startswith("answer-"):
                with sync_lock:
                    sync_events.setdefault(resumed[len("answer-"):], set()).add("task_card")

        def _rec_browse(c, ch, key, mid, card):
            if str(key).startswith("answer-notice-done-"):
                with sync_lock:
                    sync_events.setdefault(str(key)[len("answer-notice-done-"):], set()).add("notice_card")
            return orig_repaint_browse(c, ch, key, mid, card)

        claude_app.questions.paint_question_state = _rec_paint
        claude_app.controls.paint_answered = _rec_paint_answered
        claude_app.cards.repaint_browse_card = _rec_browse
        env.start_watcher(app, ctx)

        for mode in ("same", "diff"):
            for r in range(10):
                tok = _tok(f"race_{mode}_{r:02d}")
                ask_jid = 600 + (0 if mode == "same" else 100) + r
                ask_key = f"msg-race-{mode}-{r:02d}"
                write_job(
                    env.state,
                    ask_key,
                    job_id=ask_jid,
                    topic_id=TOPIC,
                    chat_id=CHAT,
                    status="waiting_user",
                    backend="claude",
                    model="claude-fable-5",
                    effort="xhigh",
                    model_settings_snapshot=True,
                    card_id=f"card-{ask_jid}",
                    message_id=ask_key,
                )
                _make_question(
                    env.state,
                    tok,
                    job_id=ask_jid,
                    job_key=ask_key,
                    extra={"message_id": f"om_q_{tok}", "answer_notice_message_id": f"om_notice_{tok}"},
                )
                new_choice = "方案 A"
                other_choice = "方案 A" if mode == "same" else "方案 B"
                op_new = f"op_race_{mode}_new_{r:02d}"
                barrier = threading.Barrier(2)
                other_result: list[tuple[str, str]] = []

                def _other_side(use_legacy_web: bool, token=tok, choice=other_choice, idx=r):
                    barrier.wait(timeout=5.0)
                    if use_legacy_web:
                        with card_lanes.collecting() as later:
                            st, msg = app.web_sync.ops.run({
                                "op_id": f"legacy_{mode}_{idx:02d}",
                                "seq": idx + 1,
                                "kind": "answer",
                                "topic_key": TOPIC,
                                "payload": {"token": token, "answers": {"q1": choice}},
                            })
                        for fn, _, _ in later:
                            fn()
                        other_result.append((st, msg))
                    else:
                        try:
                            with card_lanes.collecting() as later:
                                q_ctx = app.web_sync.ops.topic(env.state, CHAT, TOPIC)[1]
                                claude_app.questions.submit_answer(
                                    q_ctx,
                                    CHAT,
                                    token,
                                    {"option_0": "0" if choice == "方案 A" else "1"},
                                    f"feishu-evt-{mode}-{idx:02d}",
                                )
                            for fn, _, _ in later:
                                fn()
                            other_result.append(("done", "feishu_ok"))
                        except ValueError as exc:
                            other_result.append(("failed", str(exc)))

                t_other = threading.Thread(target=_other_side, args=(r % 2 == 1,), daemon=True)
                t_other.start()
                barrier.wait(timeout=5.0)
                _put_op(env.client, op_new, TOPIC, "answer", {"token": tok, "answers": {"q1": new_choice}})
                t_other.join(timeout=10.0)
                row_new = _wait_op_terminal(env.client, op_new)
                msg_new = _op_message(row_new)
                st_other, msg_other = other_result[0]

                # Exactly ONE continuation job created for this token.
                cont_jobs = [rec for rec in topic_job_records(env.state, TOPIC) if rec.get("message_id") == f"answer-{tok}"]
                self.assertEqual(len(cont_jobs), 1, f"round {mode}#{r} created {len(cont_jobs)} continuations; new={row_new['state']}/{msg_new} other={st_other}/{msg_other}")

                # Wait briefly for async beside Feishu repaints to land.
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    with sync_lock:
                        seen = set(sync_events.get(tok, set()))
                    if {"question_card", "task_card", "notice_card"}.issubset(seen):
                        break
                    time.sleep(0.01)
                with sync_lock:
                    seen = set(sync_events.get(tok, set()))
                self.assertTrue(
                    {"question_card", "task_card", "notice_card"}.issubset(seen),
                    f"round {mode}#{r} missing Feishu 3-place sync: {seen}",
                )

                if mode == "same":
                    self.assertEqual(row_new["state"], "done", f"same#{r}: {msg_new}")
                    self.assertTrue("答案" in msg_new or "没有重复发送" in msg_new, f"same#{r}: {msg_new}")
                else:
                    states = {row_new["state"], st_other}
                    self.assertEqual(states, {"done", "failed"}, f"diff#{r}: new={row_new['state']}/{msg_new} other={st_other}/{msg_other}")
                    if row_new["state"] == "failed":
                        self.assertTrue(msg_new, "new page loser must receive convergence hint")
                    saved_q = read_object(env.state / "questions" / f"{tok}.json")
                    self.assertEqual(saved_q.get("status"), "answered")
                    winner_ans = (saved_q.get("answers") or {}).get("q1")
                    self.assertIn(winner_ans, ({"answers": ["方案 A"]}, {"answers": ["方案 B"]}))

    def test_e2e_5_ordinary_say_blocked_butler_lead_allowed_and_slow_feishu_nonblocking_stop(self) -> None:
        """E2E #5: Ordinary topic blocks non-queued say; butler & lead allow say; 10s slow Feishu never blocks answer/stop."""
        proj_patch = mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_BUTLER": "1"})
        proj_patch.start()
        self.addCleanup(proj_patch.stop)
        env = _PageDBHarness(self)
        app, ctx = env.build_bridge()

        tok_ord = _tok("e5_ord")
        tok_but = _tok("e5_butler")
        tok_lead = _tok("e5_lead")
        tok_slow = _tok("e5_slow")

        # Part A: Ordinary topic with open pending question -> non-queued say rejected, question stays open.
        _make_question(env.state, tok_ord, topic_id=TOPIC, job_id=701, job_key="job-701")

        # Part B: Butler & project lead each have an open pending question -> non-queued say STILL allowed!
        butler_tid = core_butler.butler_topic_id(CHAT)
        write_topic(
            env.state,
            topic_id=butler_tid,
            chat_id=CHAT,
            harness_id="claude",
            workdir=str(env.workdir),
            workspace_name="work",
            workspace_locked=True,
            is_butler=True,
        )
        _make_question(env.state, tok_but, topic_id=butler_tid, job_id=702, job_key="job-702")

        pid = "proje5test01"
        lead_tid = projects.lead_topic_id(CHAT, pid)
        proj_rec = projects.new_record(chat_id=CHAT, name="测试专项", goal="验证负责人放行", project_id=pid, now=time.time())
        proj_rec["lead_topic_id"] = lead_tid
        projects.create(env.state, proj_rec)
        write_topic(
            env.state,
            topic_id=lead_tid,
            chat_id=CHAT,
            harness_id="claude",
            workdir=str(env.workdir),
            workspace_name="work",
            workspace_locked=True,
            project=projects.project_field(pid, projects.LEAD),
        )
        remember_topic_message(env.state, lead_tid, CHAT, projects.LEAD_ALIAS_PREFIX + pid)
        _make_question(env.state, tok_lead, topic_id=lead_tid, job_id=703, job_key="job-703")

        butler_heard: list[str] = []
        app.web_sync.ops.hear = lambda event: (butler_heard.append(json.loads(event["content"])["text"]), "")[1]

        # Part C: Fake Feishu HTTP server that sleeps 10 seconds on card repaint.
        feishu_entered = threading.Event()
        feishu_finished = threading.Event()
        slow_release = threading.Event()

        def _fake_feishu(_handler, _body):
            feishu_entered.set()
            slow_release.wait(10.0)
            feishu_finished.set()
            return 200, {"code": 0}

        with LoopbackServer(_fake_feishu, "fake-feishu-slow") as feishu_srv:
            self.addCleanup(slow_release.set)
            claude_app = app.apps["claude"]
            orig_paint = claude_app.questions.paint_question_state

            def _slow_paint(c, record):
                if record.get("token") == tok_slow:
                    req = urllib.request.Request(
                        feishu_srv.base_url + "/open-apis/im/v1/messages/om_slow/patch",
                        data=b"{}",
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=15.0) as resp:
                        resp.read()
                return orig_paint(c, record)

            claude_app.questions.paint_question_state = _slow_paint
            env.start_watcher(app, ctx)

            # A1: Ordinary topic non-queued say -> failed, question remains open (pending).
            _put_op(env.client, "op_e5_ord_say", TOPIC, "say", {"text": "casual msg"})
            r_ord = _wait_op_terminal(env.client, "op_e5_ord_say")
            self.assertEqual(r_ord["state"], "failed")
            self.assertIn("问题卡", _op_message(r_ord))
            self.assertEqual(read_object(env.state / "questions" / f"{tok_ord}.json").get("status"), "pending")

            # A2: Ordinary topic queued say -> allowed (done), question still open.
            _put_op(env.client, "op_e5_ord_qsay", TOPIC, "say", {"text": "queued msg", "delivery": "queue"})
            self.assertEqual(_wait_op_terminal(env.client, "op_e5_ord_qsay")["state"], "done")
            self.assertEqual(read_object(env.state / "questions" / f"{tok_ord}.json").get("status"), "pending")

            # B1: Butler non-queued say with open question -> allowed (done), question remains open.
            _put_op(env.client, "op_e5_butler_say", butler_tid, "say", {"text": "hello butler"})
            r_but = _wait_op_terminal(env.client, "op_e5_butler_say")
            self.assertEqual(r_but["state"], "done", _op_message(r_but))
            self.assertEqual(butler_heard, ["hello butler"])
            self.assertEqual(read_object(env.state / "questions" / f"{tok_but}.json").get("status"), "pending")

            # B2: Project lead non-queued say with open question -> allowed (done), question remains open.
            _put_op(env.client, "op_e5_lead_say", lead_tid, "say", {"text": "hello lead"})
            r_lead = _wait_op_terminal(env.client, "op_e5_lead_say")
            self.assertEqual(r_lead["state"], "done", _op_message(r_lead))
            self.assertEqual(read_object(env.state / "questions" / f"{tok_lead}.json").get("status"), "pending")

            # C: Slow 10s Feishu repaint on TOPIC2 -> answer completes fast AND immediate stop completes fast!
            write_topic(
                env.state,
                topic_id=TOPIC2,
                chat_id=CHAT,
                harness_id="claude",
                workdir=str(env.workdir),
                workspace_name="work",
                workspace_locked=True,
            )
            write_job(
                env.state,
                "msg-slow-801",
                job_id=801,
                topic_id=TOPIC2,
                chat_id=CHAT,
                status="waiting_user",
                backend="claude",
                model="claude-fable-5",
                effort="xhigh",
                model_settings_snapshot=True,
            )
            _make_question(env.state, tok_slow, topic_id=TOPIC2, job_id=801, job_key="msg-slow-801")

            t0 = time.monotonic()
            _put_op(env.client, "op_e5_slow_ans", TOPIC2, "answer", {"token": tok_slow, "answers": {"q1": "方案 A"}})
            r_ans = _wait_op_terminal(env.client, "op_e5_slow_ans", timeout=5.0)
            ans_elapsed = time.monotonic() - t0
            self.assertEqual(r_ans["state"], "done", _op_message(r_ans))
            self.assertLess(ans_elapsed, 2.0, f"answer blocked by slow Feishu: {ans_elapsed:.2f}s")

            # Confirm fake Feishu repaint has started asynchronously on beside: and is STILL blocked in its 10s sleep.
            self.assertTrue(feishu_entered.wait(3.0), "expected async beside Feishu repaint to invoke fake server")
            self.assertFalse(feishu_finished.is_set(), "fake Feishu should still be sleeping inside 10s delay")

            # Find the continuation job queued by answer and immediately send stop on the SAME topic.
            cont = find_job_record(env.state, f"answer-{tok_slow}")
            self.assertIsNotNone(cont)
            t1 = time.monotonic()
            _put_op(env.client, "op_e5_slow_stop", TOPIC2, "stop", {"target_job_id": str(cont["job_id"])})
            r_stop = _wait_op_terminal(env.client, "op_e5_slow_stop", timeout=5.0)
            stop_elapsed = time.monotonic() - t1
            self.assertEqual(r_stop["state"], "done", _op_message(r_stop))
            self.assertLess(stop_elapsed, 2.0, f"stop blocked by slow Feishu repaint: {stop_elapsed:.2f}s")
            # Even after stop finished, fake Feishu is STILL sitting inside its 10s slow delay!
            self.assertFalse(feishu_finished.is_set())
            slow_release.set()
            self.assertTrue(feishu_finished.wait(3.0))


if __name__ == "__main__":
    unittest.main()
