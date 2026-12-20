"""Unit and integration tests for covey/service/state_import.py, state_verify.py and bin/covey_state_migrate.py."""
from __future__ import annotations

import gzip
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import uuid

from support import REPO

from covey.app.questions.native_questions import NativeQuestions
from covey.core import saved_results
from covey.core.result import ExecutionOutcome, VerifiedRootReply
from covey.service import state_import, state_verify


def _write_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _make_authorized_fixture(root: Path, now: float) -> tuple[str, str, dict]:
    """Create a real cryptographically valid authorized verified_results pair + matching job record."""
    run_id = str(uuid.uuid4())
    job_key = "om_auth_job_001"
    abs_workdir = "/abs/project/workspace"
    scope = {
        "backend": "claude",
        "run_id": run_id,
        "job_key": job_key,
        "job_id": 42,
        "chat_id": "oc_test_chat",
        "topic_id": "topic_alpha",
        "workdir": abs_workdir,
    }
    reply = VerifiedRootReply(
        backend="claude",
        run_id=run_id,
        session_id="sess-auth-1",
        boundary=("turn_end",),
        message_ids=("msg-1",),
        text="最终授权结论正文",
        generation=1,
    )
    outcome = ExecutionOutcome(
        status="completed",
        error_code="",
        identity_confirmed=True,
        cleanup_confirmed=True,
        protection_confirmed=True,
        resume_allowed=True,
        reply_fingerprint=reply.fingerprint,
        policy_event=None,
    )
    delivery_kind = saved_results.saved_delivery_kind(reply, outcome)
    saved = {
        "version": 1,
        "scope": scope,
        "state": "authorized",
        "reply": reply.to_dict(),
        "fingerprint": reply.fingerprint,
        "generation": 1,
        "outcome": outcome.to_dict(),
        "delivery_kind": delivery_kind,
    }
    saved["authorization"] = saved_results._authorization(saved)
    result_key = hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()
    index_key = hashlib.sha256(job_key.encode()).hexdigest()

    _write_json(root / "verified-results" / f"{result_key}.json", saved)
    _write_json(
        root / "verified-results" / f"index-{index_key}.json",
        {"result_key": result_key, "generation": 1, "run_id": run_id},
    )
    job_doc = {
        "schema_version": 1,
        "revision": 3,
        "key": job_key,
        "job_id": 42,
        "topic_id": "topic_alpha",
        "chat_id": "oc_test_chat",
        "status": "done",
        "execution_status": "done",
        "backend": "claude",
        "model": "claude-test",
        "final_text": reply.text,
        "tool_step_count": 7,
        "delivery_ok": True,
        "verified_result_key": result_key,
        "verified_reply_state": "authorized",
        "verified_reply_authorized": True,
        "verified_reply_generation": 1,
        "verified_reply_fingerprint": reply.fingerprint,
        "verified_authorization": saved["authorization"],
        "verified_outcome": outcome.to_dict(),
        "verified_delivery_kind": delivery_kind,
        "result_run_id": run_id,
        "result_retry_policy": saved_results.RETRY_POLICY,
        "native_resume_allowed": True,
        "created_at": now - 60,
        "updated_at": now - 30,
    }
    _write_json(root / "jobs" / f"{job_key}.json", job_doc)
    return job_key, result_key, saved


def _make_paused_question_fixture(root: Path, now: float) -> tuple[str, str]:
    """Create a paused native question turn + matching question with integer request_id (123)."""
    run_id = str(uuid.uuid4())
    job_key = "om_paused_job_002"
    text = "需要你决定是否继续"
    text_sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    proof = {
        "version": 1,
        "backend": "codex",
        "run_id": run_id,
        "generation": 1,
        "session_id": "codex-sess-1",
        "turn_id": "turn-001",
        "request_ids": [123],
        "terminal_status": "interrupted",
        "pause_confirmed": True,
        "input_closed": True,
        "cleanup_confirmed": True,
    }
    job_doc = {
        "key": job_key,
        "job_id": 43,
        "topic_id": "topic_alpha",
        "chat_id": "oc_test_chat",
        "status": "waiting_user",
        "execution_status": "waiting_user",
        "backend": "codex",
        "session_id": "codex-sess-1",
        "final_text": text,
        "paused_question_delivery": proof,
        "paused_question_text_sha256": text_sha,
        "native_resume_allowed": False,
        "native_question_answer_allowed": True,
        "checkpoint_question_deferred": True,
        "result_run_id": run_id,
        "created_at": now - 50,
        "updated_at": now - 10,
    }
    _write_json(root / "jobs" / f"{job_key}.json", job_doc)

    q_token = "a1b2c3d4e5f60708"
    q_doc = {
        "token": q_token,
        "topic_id": "topic_alpha",
        "chat_id": "oc_test_chat",
        "job_id": 43,
        "job_key": job_key,
        "request_id": 123,  # Strict Python int (must NOT become str "123")
        "status": "pending",
        "kind": "decision",
        "blocking": True,
        "native_paused_question": True,
        "body_delivery_required": True,
        "result_run_id": run_id,
        "result_generation": 1,
        "backend_session_id": "codex-sess-1",
        "backend_turn_id": "turn-001",
        "questions": [{"id": "q1", "question": "继续吗？", "options": [{"label": "是（推荐）"}]}],
        "summary": "背景摘要",
        "source_topics": ["T10"],
        "auto_linked": True,
        "created_at": now - 40,
        "updated_at": now - 10,
    }
    _write_json(root / "questions" / f"{q_token}.json", q_doc)
    return job_key, q_token


def _make_live_question_fixture(root: Path, now: float) -> str:
    """Create a live native question with string request_id ('123') and exact questions_sha256."""
    q_token = "1122334455667788"
    questions = [{"id": "q_live", "question": "选方案", "decision_pack": {"recommended": "A"}}]
    q_sha = hashlib.sha256(json.dumps(questions, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    proof = {
        "version": 1,
        "backend": "claude",
        "run_id": str(uuid.uuid4()),
        "generation": 1,
        "session_id": "claude-live-1",
        "request_id": "123",  # String "123", distinct from int 123
        "request_session_id": "req-sess-1",
        "message_id": "msg-live-1",
        "call_id": "call-live-1",
        "questions_sha256": q_sha,
    }
    q_doc = {
        "token": q_token,
        "topic_id": "topic_alpha",
        "chat_id": "oc_test_chat",
        "job_id": 44,
        "job_key": "om_live_job_003",
        "request_id": "123",
        "backend_session_id": "claude-live-1",
        "status": "pending",
        "blocking": True,
        "native_live_question": True,
        "live_question_proof": proof,
        "questions": questions,
        "summary": "实时问题背景",
        "source_topics": ["T10"],
        "created_at": now - 20,
        "updated_at": now - 5,
    }
    _write_json(root / "questions" / f"{q_token}.json", q_doc)
    return q_token


def _build_full_fixture(root: Path) -> float:
    now = time.time()
    # 1. Topics, aliases, counter, branch 7-key, delivery_mode, corrupt branch context, gist, group-context.
    _write_json(root / "topics" / "counter.json", {"next": 12})
    _write_json(
        root / "topics" / "topic_alpha" / "topic.json",
        {
            "topic_id": "topic_alpha",
            "topic_number": 10,
            "chat_id": "oc_test_chat",
            "root_id": "om_root_alpha",
            "thread_id": "omt_alpha",
            "workspace_name": "default",
            "workdir": "/abs/project/workspace",
            "harness_id": "claude",
            "binding_revision": 2,
            "delivery_mode": "branch_quiet",
            "branch": {
                "state": "merged",
                "updated_at": now - 100,
                "mode": "next_turn",
                "discard_reason": "",
                "origin_key": "topic_origin",
                "last_merge_hash": "abcdef12",
                "last_merge_at": now - 90,
            },
            "retired": "",
            "home_start": True,
            "started_at": now - 3600,
            "updated_at": now - 5,
        },
    )
    _write_json(root / "topics" / "topic_alpha" / "gist.json", {"essence": "核心话题", "goal": "验证迁移"})
    _write_json(root / "topics" / "topic_alpha" / "group-context.json", {"recent": ["hi"]})
    _write_json(root / "topics" / "topic_alpha" / "rules-sent.json", {"sent": True})
    _write_json(root / "topics" / "topic_alpha" / "pending-branch-context.json", {"schema_version": 1, "items": []})
    _write_text(root / "topics" / "topic_alpha" / "pending-branch-context.corrupt.1700000000.abcdef.json", "{broken")
    _write_json(
        root / "topics" / "topic_alpha" / "memory.json",
        {"schema_version": 1, "entries": [{"id": "tm0001", "text": "话题记忆一", "kind": "note", "source": "owner", "at": now - 200, "deleted": 0}]},
    )
    alias_hash = hashlib.sha256(b"oc_test_chat\x00om_root_alpha").hexdigest()
    _write_json(root / "topics" / "aliases" / f"{alias_hash}.json", {"topic_id": "topic_alpha"})

    # 2. Turns: hot + archive duplicate (hot wins) + archive-only + queued + authorized + paused.
    _make_authorized_fixture(root, now)
    _make_paused_question_fixture(root, now)
    _make_live_question_fixture(root, now)
    # Archive copy of om_auth_job_001 (must be shadowed by hot job record).
    _write_json(
        root / "jobs" / "archive" / "2026-11" / "om_auth_job_001.json",
        {"key": "om_auth_job_001", "job_id": 42, "topic_id": "topic_alpha", "status": "done", "final_text": "stale archive"},
    )
    # Archive-only job with higher job_id to verify next_job_id calculation.
    _write_json(
        root / "jobs" / "archive" / "2026-11" / "om_arch_only.json",
        {"key": "om_arch_only", "job_id": 88, "topic_id": "topic_alpha", "status": "done", "updated_at": now - 120 * 86400},
    )
    # Queued job (status='queued').
    _write_json(
        root / "queued" / "om_queued_004.json",
        {
            "schema_version": 1,
            "harness": "claude",
            "job": {"fields": {"key": "om_queued_004", "job_id": 89, "topic_id": "topic_alpha", "chat_id": "oc_test_chat", "status": "queued"}},
        },
    )

    # 3. Checkpoints (plain json + gzip json.gz).
    _write_json(
        root / "checkpoints" / "om_auth_job_001.json",
        {"phase": "完成", "next_step": "结束", "requires_user": False, "summary": "检查点摘要", "source_topics": ["T10"], "source_topics_auto": True},
    )
    gz_path = root / "checkpoints" / "om_arch_only.json.gz"
    gz_path.parent.mkdir(parents=True, exist_ok=True)
    gz_path.write_bytes(gzip.compress(json.dumps({"phase": "归档", "topic_id": "topic_alpha"}).encode("utf-8")))

    # 4. Desk state + topic-seen + topic-pins + owner-ledger + pinned-topics.
    _write_json(
        root / "desk-state.json",
        {
            "schema_version": 1,
            "topics": {
                "topic_alpha": {
                    "desk_state": "open",
                    "closed_at": None,
                    "reopened_at": now - 1000,
                    "unseen_mark": {"at": now - 50, "job_id": 42},
                    "unseen_cleared_at": 0.0,
                    "custody": "owner_driven",
                    "custody_by": "owner_open",
                    "custody_at": now - 1000,
                    "updated_at": now - 50,
                }
            },
        },
    )
    _write_json(root / "topic-seen.json", {"topic_alpha": now - 120, "topic_beta": now - 300})
    _write_json(root / "topic-pins.json", {"schema_version": 1, "chats": {"oc_test_chat": {"topic_alpha": now - 500, "topic_beta": now - 400}}})
    _write_json(root / "owner-ledger.json", {"v": 1, "chats": {"oc_test_chat": {"at": now - 30, "counts": {"waiting": 2, "stopped": 0, "stuck": 0, "result": 0}, "missing": []}}, "resends": {}, "totals": {"tries": 0, "ok": 0, "failed": 0}})
    _write_json(
        root / "pinned-topics.json",
        {
            "schema_version": 1,
            "chat_id": "oc_test_chat",
            "since": now - 500,
            "pins": [{"message_id": "om_pin_1", "topic_id": "topic_alpha", "group": "waiting", "at": now - 100}],
            "dismissed": {},
        },
    )

    # 5. Projects (including kind='style' row and library/ binary file that must NOT be touched).
    _write_json(
        root / "projects" / "proj0001.json",
        {
            "schema_version": 1,
            "id": "proj0001",
            "mode": "project",
            "chat_id": "oc_test_chat",
            "name": "测试专项",
            "state": "active",
            "lead_topic_id": "topic_alpha",
            "threads": ["topic_alpha"],
            "joined": {"topic_alpha": now - 1000},
            "checklist": {"items": [{"id": "c1", "criterion": "完成验收", "state": "open", "at": now - 200}]},
            "revision": 2,
            "created_at": now - 2000,
            "updated_at": now - 100,
        },
    )
    _write_json(
        root / "projects" / "proj0001" / "memory.json",
        {
            "schema_version": 1,
            "entries": [
                {"id": "st0001", "text": "用短列表回报", "kind": "style", "source": "lead", "at": now - 300, "deleted": 0},
                {"id": "pm0001", "text": "专项规矩一", "kind": "constraint", "source": "owner", "at": now - 250, "deleted": 0},
            ],
        },
    )
    _write_json(root / "projects" / "proj0001" / "library.json", {"schema_version": 1, "entries": [{"id": "lib001", "name": "spec.md", "kind": "file", "ref": "spec.md", "at": now - 100, "purged": 0}]})
    _write_text(root / "projects" / "proj0001" / "library" / "spec.md", "BINARY_SECRET_LIBRARY_NEVER_IMPORT")
    _write_json(root / "projects" / "proj0001" / "inbox" / "rcpt-1.json", {"id": "rcpt-1", "kind": "done", "thread": "topic_alpha", "text": "ok", "at": now - 80})

    # 6. Memory global, codes (with tombstone + alias), usage (v1 + v2), review, log.jsonl (batch undo_token + undid).
    _write_json(
        root / "memory" / "global.json",
        {
            "version": 1,
            "entries": [
                {"id": "g000001", "code": "R1234", "kind": "rule", "title": "大白话", "text": "回复用大白话", "status": "active", "by": "owner", "at": now - 1000},
                {"id": "g000002", "code": "N5678", "kind": "note", "title": "已归档", "text": "旧笔记", "status": "archived", "by": "learn", "at": now - 900},
            ],
        },
    )
    _write_json(
        root / "memory" / "codes.json",
        {
            "version": 1,
            "codes": {"R1234": "global:g000001", "N5678": "global:g000002", "R9999": ""},
            "aliases": {"principle:p000001": "global:g000001"},
        },
    )
    _write_json(root / "memory-usage.json", {"refs": {"principle:p000001": {"n": 3, "last": now - 500}}})
    _write_json(root / "memory" / "usage.json", {"version": 1, "refs": {"global:g000001": {"e": 2.0, "t": 1.0, "h": 1.0, "last": now - 100}}})
    _write_json(root / "memory" / "review.json", {"version": 1, "items": [{"key": "review:learn:abc123", "type": "learn", "title": "建议", "state": "open", "created_at": now - 50}]})
    _write_text(
        root / "memory" / "log.jsonl",
        "\n".join([
            json.dumps({"at": now - 80, "who": "owner", "action": "add", "refs": ["global:g000001"], "undo_token": "u-batch000001"}),
            json.dumps({"at": now - 79, "who": "owner", "action": "add", "refs": ["global:g000002"], "undo_token": "u-batch000001"}),
            json.dumps({"at": now - 70, "who": "owner", "action": "undo", "refs": ["global:g000002"], "undid": "u-batch000001"}),
        ]) + "\n",
    )

    # 7. Workflows, client_ops, web, kv_settings (legacy model-settings.json + unknown main-thread.json keys), timers, allowlisted proxy/agy/nodes/devices.
    _write_json(root / "delivery-receipts" / "rcpt_001.json", {"status": "done", "created_at": now - 10})
    _write_json(root / "web" / "inbox.json", {"base_url": "https://example.invalid", "wal_gen": 1, "ops": {"op_1": {"seq": 1, "state": "done", "acked": False}}})
    _write_text(root / "web" / "inbox.jsonl", json.dumps({"gen": 1, "base_url": "https://example.invalid", "op": "ack", "ids": ["op_1"]}) + "\n")
    _write_json(root / "main-thread.json", {"schema_version": 1, "harness": "claude", "desk_topics": ["legacy"], "unknown_custom_key": 99})
    _write_json(root / "model-settings.json", {"model": "legacy-model"})
    _write_json(root / "migrations.json", {"memory_v2": {"done": True, "at": int(now)}})
    _write_json(root / "turn-ends" / "om_auth_job_001.json", {"job_key": "om_auth_job_001", "state": "done"})
    _write_json(root / "import" / "card.json", {"card_id": "c_imp", "state": "done"})
    _write_json(root / "import" / "imp-20261220-010203.json", {"batch": "imp-20261220-010203", "state": "done"})
    _write_json(root / "proxy" / "batches" / "b1.json", {"id": "b1", "status": "sent"})
    _write_json(root / "proxy" / "resend" / "r1.json", {"id": "r1", "status": "pending"})
    _write_json(root / "proxy" / "panels" / "p1.json", {"id": "p1", "status": "open"})
    _write_json(root / "agy-accounts" / "state.json", {"active": {"default": "acc1"}})
    _write_json(root / "agy-accounts" / "sessions.json", {"sessions": {"s1": {"account": "acc1", "at": now}}})
    _write_text(root / "agy-accounts" / "turns.jsonl", json.dumps({"at": int(now), "account": "acc1"}) + "\n")
    _write_json(root / "nodes" / "registry.json", {"schema": 1, "nodes": {"node1": {"title": "N1"}}})
    _write_json(root / "nodes" / "node1" / "latest.json", {"got": now, "cpu": 12.5})
    _write_json(root / "devices" / "dev1" / "hello.json", {"at": now, "hello": {"ok": True}})

    # 8. Strictly excluded / secret paths that must NEVER enter SQLite.
    secret_files = (
        ("proxy/settings.json", "SECRET_PROXY_SETTINGS"),
        ("proxy/contacts/c1.json", "SECRET_PROXY_CONTACT"),
        ("proxy/setup-abc.json", "SECRET_PROXY_SETUP"),
        ("proxy/send_login.json", "SECRET_PROXY_LOGIN"),
        ("proxy/reply-checks.json", "SECRET_PROXY_REPLY_CHECKS"),
        ("proxy/web/cookie.json", "SECRET_PROXY_WEB"),
        ("proxy/send-as-user/token.json", "SECRET_SEND_AS_USER"),
        ("proxy/shots/shot.json", "SECRET_PROXY_SHOT"),
        ("agy-accounts/secret-cred.json", "SECRET_AGY_CRED"),
        ("agy-accounts/accounts.log", "SECRET_AGY_LOG"),
        ("nodes/tls/hub.key", "SECRET_NODE_TLS_KEY"),
        ("nodes/node1/raw/20261220.jsonl", "SECRET_NODE_RAW"),
        ("nodes/node1/minutes/20261220.jsonl", "SECRET_NODE_MINUTES"),
        ("agent-anywhere/settings.json", "SECRET_AGENT_ANYWHERE"),
        ("devices/dev1/tasks/t1.json", "SECRET_DEVICE_TASK"),
        ("devices/dev1/codex-home/auth.json", "SECRET_DEVICE_CODEX_AUTH"),
        ("main-thread/requests/req1.json", "SECRET_MAIN_THREAD_REQ"),
        ("main-thread/compacting/c1.json", "SECRET_MAIN_THREAD_COMPACT"),
        ("usage-report/png/chart.json", "SECRET_USAGE_PNG"),
        ("daily-briefings/ui-patrol/img.json", "SECRET_UI_PATROL"),
        ("upgrade/run.json", "SECRET_UPGRADE_RUN"),
    )
    for rel, marker in secret_files:
        _write_json(root / rel, {"marker": marker})

    # 9. Corrupt / temp / symlink edge cases.
    _write_text(root / "questions" / "badcorrupt000001.json", "{not valid json")
    _write_text(root / "questions" / "tempignored.json.tmp", '{"token": "temp"}')
    bad_gz = root / "checkpoints" / "bad_gz.json.gz"
    bad_gz.write_bytes(b"\x1f\x8bnot-real-gzip")
    target_outside = root / "outside_target.json"
    _write_json(target_outside, {"token": "symlinked"})
    os.symlink(target_outside, root / "questions" / "symlinked0000001.json")
    return now


class StateImporterAndVerifierTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "state"
        self.root.mkdir(parents=True)
        self.staging = Path(self.tmp.name) / "staging" / "covey.sqlite"

    def test_full_two_round_import_and_four_layer_verify(self) -> None:
        _build_full_fixture(self.root)
        r1 = state_import.run_round1(self.root, self.staging, workers=4)
        self.assertFalse(r1.finalized)
        self.assertGreaterEqual(r1.warnings_count, 4)

        r2 = state_import.run_round2(self.root, self.staging, workers=4, finalize=True)
        self.assertTrue(r2.finalized)
        self.assertEqual(r2.processed_units, 0)
        self.assertFalse(Path(f"{self.staging}-wal").exists())
        self.assertFalse(Path(f"{self.staging}-shm").exists())

        ver = state_verify.verify_all(self.root, self.staging, workers=4)
        self.assertTrue(ver.ok, f"verify failed: {ver.errors}")
        self.assertTrue(ver.layer1_ok)
        self.assertTrue(ver.layer2_ok)
        self.assertTrue(ver.layer3_ok)
        self.assertTrue(ver.layer4_ok)
        self.assertGreaterEqual(ver.signatures_checked, 3)
        self.assertEqual(ver.signatures_failed, 0)
        self.assertTrue(ver.integrity_ok)

        conn = sqlite3.connect(str(self.staging))
        try:
            # Verify tracking tables dropped after finalize=True.
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            self.assertNotIn("import_watermarks", tables)
            self.assertNotIn("import_unit_rows", tables)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM changes").fetchone()[0], 0)

            # Verify topic 7-key branch_json, delivery_mode, and alias reverse backfill.
            trow = conn.execute(
                "SELECT delivery_mode, branch_json, extra_json FROM topics WHERE topic_id = 'topic_alpha'"
            ).fetchone()
            self.assertEqual(trow[0], "branch_quiet")
            branch = json.loads(trow[1])
            self.assertEqual(branch["origin_key"], "topic_origin")
            self.assertEqual(branch["last_merge_hash"], "abcdef12")
            self.assertEqual(json.loads(trow[2])["group_context"], {"recent": ["hi"]})

            alias_row = conn.execute("SELECT chat_id, identifier, topic_id FROM topic_aliases").fetchone()
            self.assertEqual(alias_row, ("oc_test_chat", "om_root_alpha", "topic_alpha"))

            # Verify hot job shadowed archived duplicate and counters advanced cleanly.
            jrow = conn.execute("SELECT final_text, tool_step_count, archived_month FROM turns WHERE job_key = 'om_auth_job_001'").fetchone()
            self.assertEqual(jrow, ("最终授权结论正文", 7, ""))
            meta = dict(conn.execute("SELECT k, v FROM meta").fetchall())
            self.assertEqual(meta["next_topic_number"], "12")
            self.assertEqual(meta["next_job_id"], "90")
            self.assertEqual(meta["min_changes_seq"], "1")

            # Verify questions.request_id_json distinguishes Python int 123 vs str "123".
            q_int = conn.execute("SELECT request_id_json FROM questions WHERE token = 'a1b2c3d4e5f60708'").fetchone()[0]
            q_str = conn.execute("SELECT request_id_json FROM questions WHERE token = '1122334455667788'").fetchone()[0]
            self.assertIs(type(json.loads(q_int)), int)
            self.assertEqual(json.loads(q_int), 123)
            self.assertIs(type(json.loads(q_str)), str)
            self.assertEqual(json.loads(q_str), "123")

            # Verify project style row extracted into projects.config_json["style_rows"].
            p_cfg = json.loads(conn.execute("SELECT config_json FROM projects WHERE project_id = 'proj0001'").fetchone()[0])
            self.assertEqual(len(p_cfg["style_rows"]), 1)
            self.assertEqual(p_cfg["style_rows"][0]["kind"], "style")

            # Verify memory_codes tombstone, memory_aliases, merged usage, and memory_log monotonic wf_id + state.
            self.assertEqual(conn.execute("SELECT ref FROM memory_codes WHERE short_code = 'R9999'").fetchone()[0], "")
            self.assertEqual(conn.execute("SELECT ref FROM memory_aliases WHERE old_ref = 'principle:p000001'").fetchone()[0], "global:g000001")
            usage_cnt = conn.execute("SELECT usage_count FROM memories WHERE entry_id = 'global:g000001'").fetchone()[0]
            self.assertEqual(usage_cnt, 7)  # 3 (v1 via alias) + (2+1+1) (v2)
            mlogs = conn.execute("SELECT wf_id, state FROM workflows WHERE kind = 'memory_log' ORDER BY wf_id").fetchall()
            self.assertEqual(mlogs, [("imp-000000001", "u-batch000001"), ("imp-000000002", "u-batch000001"), ("imp-000000003", "u-batch000001")])

            # Verify main-thread.json preserved unknown & historical KEPT keys, and pinned-topics meta went to kv_settings.
            mt = json.loads(conn.execute("SELECT value_json FROM kv_settings WHERE namespace='core' AND key='main-thread'").fetchone()[0])
            self.assertEqual(mt["unknown_custom_key"], 99)
            self.assertEqual(mt["desk_topics"], ["legacy"])
            pt_meta = conn.execute("SELECT value_json FROM kv_settings WHERE namespace='core' AND key='pinned-topics-meta:oc_test_chat'").fetchone()
            self.assertIsNotNone(pt_meta)

            # Verify ZERO excluded / secret data entered ANY table in SQLite.
            all_text_dump = "\n".join(conn.iterdump())
            for forbidden in (
                "SECRET_PROXY_SETTINGS",
                "SECRET_PROXY_CONTACT",
                "SECRET_PROXY_SETUP",
                "SECRET_PROXY_LOGIN",
                "SECRET_PROXY_REPLY_CHECKS",
                "SECRET_PROXY_WEB",
                "SECRET_SEND_AS_USER",
                "SECRET_PROXY_SHOT",
                "SECRET_AGY_CRED",
                "SECRET_AGY_LOG",
                "SECRET_NODE_TLS_KEY",
                "SECRET_NODE_RAW",
                "SECRET_NODE_MINUTES",
                "SECRET_AGENT_ANYWHERE",
                "SECRET_DEVICE_TASK",
                "SECRET_DEVICE_CODEX_AUTH",
                "SECRET_MAIN_THREAD_REQ",
                "SECRET_MAIN_THREAD_COMPACT",
                "SECRET_USAGE_PNG",
                "SECRET_UI_PATROL",
                "SECRET_UPGRADE_RUN",
                "BINARY_SECRET_LIBRARY_NEVER_IMPORT",
            ):
                self.assertNotIn(forbidden, all_text_dump)
        finally:
            conn.close()

    def test_round2_unit_reverse_mapping_handles_edits_deletes_and_hot_archive_moves(self) -> None:
        now = _build_full_fixture(self.root)
        state_import.run_round1(self.root, self.staging, workers=4)

        # Simulate Round 2 mutations across 1-to-many, aggregated and cross-directory entities:
        # 1. Remove one topic pin from topic-pins.json.
        _write_json(self.root / "topic-pins.json", {"schema_version": 1, "chats": {"oc_test_chat": {"topic_alpha": now - 500}}})
        # 2. Move queued job into hot jobs/ and mark it done.
        (self.root / "queued" / "om_queued_004.json").unlink()
        _write_json(self.root / "jobs" / "om_queued_004.json", {"key": "om_queued_004", "job_id": 89, "topic_id": "topic_alpha", "chat_id": "oc_test_chat", "status": "done", "updated_at": now})
        # 3. Delete archived-only job completely.
        (self.root / "jobs" / "archive" / "2026-11" / "om_arch_only.json").unlink()
        # 4. Update topic-seen.json (aggregated desk unit) and remove one checklist item from project.
        _write_json(self.root / "topic-seen.json", {"topic_alpha": now})
        proj_path = self.root / "projects" / "proj0001.json"
        proj_doc = json.loads(proj_path.read_text(encoding="utf-8"))
        proj_doc["checklist"] = {"items": []}
        _write_json(proj_path, proj_doc)
        # 5. Add a brand-new workflow file and delete an existing proxy panel.
        _write_json(self.root / "proxy" / "batches" / "b2.json", {"id": "b2", "status": "received"})
        (self.root / "proxy" / "panels" / "p1.json").unlink()

        r2 = state_import.run_round2(self.root, self.staging, workers=4, finalize=True)
        self.assertGreaterEqual(r2.processed_units, 5)
        self.assertEqual(r2.deleted_units, 2)  # om_arch_only + proxy/panels/p1

        ver = state_verify.verify_all(self.root, self.staging, workers=4)
        self.assertTrue(ver.ok, f"verify after Round 2 mutations failed: {ver.errors}")

        conn = sqlite3.connect(str(self.staging))
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM topic_pins").fetchone()[0], 1)
            self.assertIsNone(conn.execute("SELECT 1 FROM turns WHERE job_key = 'om_arch_only'").fetchone())
            self.assertEqual(conn.execute("SELECT status FROM turns WHERE job_key = 'om_queued_004'").fetchone()[0], "done")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM project_items WHERE project_id='proj0001' AND kind='checklist'").fetchone()[0], 0)
            self.assertIsNone(conn.execute("SELECT 1 FROM topic_desk WHERE topic_id = 'topic_beta'").fetchone())
            self.assertIsNone(conn.execute("SELECT 1 FROM workflows WHERE kind='proxy_panel' AND wf_id='p1'").fetchone())
            self.assertIsNotNone(conn.execute("SELECT 1 FROM workflows WHERE kind='proxy_batch' AND wf_id='b2'").fetchone())
        finally:
            conn.close()

    def test_verify_rejects_tampered_signatures_and_type_corruption(self) -> None:
        _build_full_fixture(self.root)
        state_import.run_round1(self.root, self.staging, workers=4)
        state_import.run_round2(self.root, self.staging, workers=4, finalize=True)

        # Case A: coerce int request_id 123 into string "123" -> Layer 3 + Layer 4 must reject.
        conn = sqlite3.connect(str(self.staging))
        conn.execute("UPDATE questions SET request_id_json = '\"123\"' WHERE token = 'a1b2c3d4e5f60708'")
        conn.commit()
        conn.close()
        ver_a = state_verify.verify_all(self.root, self.staging, workers=2)
        self.assertFalse(ver_a.ok)
        self.assertFalse(ver_a.layer3_ok)
        self.assertGreaterEqual(ver_a.signatures_failed, 1)

        # Restore cleanly then Case B: rewrite scope.workdir to relative path -> Layer 3 must reject.
        state_import.run_round1(self.root, self.staging, workers=4)
        state_import.run_round2(self.root, self.staging, workers=4, finalize=True)
        conn = sqlite3.connect(str(self.staging))
        row = conn.execute("SELECT lookup_key, raw_json FROM verified_results WHERE record_kind = 'result'").fetchone()
        tampered = json.loads(row[1])
        tampered["scope"]["workdir"] = "relative/path"
        conn.execute(
            "UPDATE verified_results SET raw_json = ? WHERE record_kind = 'result' AND lookup_key = ?",
            (json.dumps(tampered, ensure_ascii=False), row[0]),
        )
        conn.commit()
        conn.close()
        ver_b = state_verify.verify_all(self.root, self.staging, workers=2)
        self.assertFalse(ver_b.ok)
        self.assertFalse(ver_b.layer3_ok)

    def test_cli_import_and_verify_subcommands(self) -> None:
        _build_full_fixture(self.root)
        entry = REPO / "bin" / "covey_state_migrate.py"
        help_res = subprocess.run([sys.executable, "-B", str(entry), "--help"], capture_output=True, text=True, timeout=30)
        self.assertEqual(help_res.returncode, 0, help_res.stderr)
        self.assertTrue(help_res.stdout.startswith("usage: covey_state_migrate.py"))

        imp_res = subprocess.run(
            [sys.executable, "-B", str(entry), "import", str(self.root), str(self.staging), "both", "-w", "4", "-j"],
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(imp_res.returncode, 0, imp_res.stderr)
        imp_payload = json.loads(imp_res.stdout)
        self.assertEqual(len(imp_payload), 2)
        self.assertTrue(imp_payload[1]["finalized"])

        ver_res = subprocess.run(
            [sys.executable, "-B", str(entry), "verify", str(self.root), str(self.staging), "-w", "4", "-j"],
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(ver_res.returncode, 0, ver_res.stderr)
        ver_payload = json.loads(ver_res.stdout)
        self.assertTrue(ver_payload["ok"], ver_payload)

    def test_project_decision_memory_ref_and_mirror_skip(self) -> None:
        now = _build_full_fixture(self.root)
        # Add an owner_answer decision + a mirrored entry into projects/proj0001/memory.json + memory-v2.json.
        _write_json(
            self.root / "projects" / "proj0001" / "memory.json",
            {
                "schema_version": 1,
                "entries": [
                    {"id": "st0001", "text": "用短列表回报", "kind": "style", "source": "lead", "at": now - 300, "deleted": 0},
                    {"id": "pm0001", "text": "专项规矩一", "kind": "constraint", "source": "owner", "at": now - 250, "deleted": 0},
                    {"id": "dec001", "text": "选择方案 A", "kind": "decision", "source": "owner_answer", "at": now - 200, "deleted": 0},
                    {"id": "mir001", "text": "镜像副本", "kind": "rule", "source": "owner", "at": now - 150, "deleted": 0},
                ],
            },
        )
        _write_json(
            self.root / "projects" / "proj0001" / "memory-v2.json",
            {"version": 1, "entries": {"mir001": {"mirror_of": "global:g000001"}}},
        )
        _write_json(
            self.root / "projects" / "proj0001" / "memory-archive.json",
            {
                "schema_version": 1,
                "entries": [
                    {
                        "id": "archdec001",
                        "text": "归档的决策记录",
                        "kind": "decision",
                        "source": "owner_answer",
                        "at": now - 500,
                        "deleted": 0,
                        "archived": now - 100,
                    }
                ],
            },
        )
        _write_json(
            self.root / "memory" / "codes.json",
            {
                "version": 1,
                "codes": {
                    "R1234": "global:g000001",
                    "N5678": "global:g000002",
                    "D0001": "decision:proj0001:dec001",
                    "D0002": "decision:proj0001:archdec001",
                    "R9999": "",
                },
                "aliases": {"principle:p000001": "global:g000001"},
            },
        )

        state_import.run_round1(self.root, self.staging, workers=4)
        state_import.run_round2(self.root, self.staging, workers=4, finalize=True)
        ver = state_verify.verify_all(self.root, self.staging, workers=4)
        self.assertTrue(ver.ok, f"verify failed: {ver.errors}")

        conn = sqlite3.connect(str(self.staging))
        try:
            dec_row = conn.execute(
                "SELECT short_code, kind, body FROM memories WHERE entry_id = 'decision:proj0001:dec001'"
            ).fetchone()
            self.assertEqual(dec_row, ("D0001", "decision", "选择方案 A"))
            arch_row = conn.execute(
                "SELECT short_code, kind, status, body FROM memories WHERE entry_id = 'decision:proj0001:archdec001'"
            ).fetchone()
            self.assertEqual(arch_row, ("D0002", "decision", "done", "归档的决策记录"))
            self.assertIsNone(conn.execute("SELECT 1 FROM memories WHERE entry_id = 'project:proj0001:mir001'").fetchone())
        finally:
            conn.close()

    def test_extension_backend_verified_result_and_direct_runtime_verifiers(self) -> None:
        _build_full_fixture(self.root)
        # Add an authorized verified_results row for an optional/retired extension backend not in HARNESSES.
        ext_run = str(uuid.uuid4())
        ext_scope = {
            "backend": "maso",
            "run_id": ext_run,
            "job_key": "om_ext_job_009",
            "job_id": 99,
            "chat_id": "oc_test_chat",
            "topic_id": "topic_alpha",
            "workdir": "/abs/project/workspace",
        }
        ext_reply = {
            "backend": "maso",
            "run_id": ext_run,
            "session_id": "maso-sess-1",
            "boundary": ["turn_end"],
            "message_ids": ["m1"],
            "text": "扩展后端授权结论",
            "generation": 1,
        }
        ext_fp = hashlib.sha256(
            json.dumps(ext_reply, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        ext_outcome = ExecutionOutcome(
            status="completed",
            error_code="",
            identity_confirmed=True,
            cleanup_confirmed=True,
            protection_confirmed=True,
            resume_allowed=True,
            reply_fingerprint=ext_fp,
            policy_event=None,
        )
        ext_saved = {
            "version": 1,
            "scope": ext_scope,
            "state": "authorized",
            "reply": ext_reply,
            "fingerprint": ext_fp,
            "generation": 1,
            "outcome": ext_outcome.to_dict(),
            "delivery_kind": "message",
        }
        ext_saved["authorization"] = saved_results._authorization(ext_saved)
        ext_key = hashlib.sha256(json.dumps(ext_scope, sort_keys=True).encode()).hexdigest()
        _write_json(self.root / "verified-results" / f"{ext_key}.json", ext_saved)
        _write_json(
            self.root / "verified-results" / f"index-{hashlib.sha256(b'om_ext_job_009').hexdigest()}.json",
            {"result_key": ext_key, "generation": 1, "run_id": ext_run},
        )

        state_import.run_round1(self.root, self.staging, workers=4)
        state_import.run_round2(self.root, self.staging, workers=4, finalize=True)
        ver = state_verify.verify_all(self.root, self.staging, workers=4)
        self.assertTrue(ver.ok, f"verify failed: {ver.errors}")

        # Reconstruct records directly from SQLite and pass them into production verifiers:
        # 1) saved_results.load_authorized_reply, 2) NativeQuestions.live_control.
        conn = sqlite3.connect(str(self.staging))
        conn.row_factory = sqlite3.Row
        try:
            freelist = int(conn.execute("PRAGMA freelist_count").fetchone()[0])
            self.assertEqual(freelist, 0)

            trow = conn.execute("SELECT * FROM turns WHERE job_key = 'om_auth_job_001'").fetchone()
            rebuilt_job = json.loads(str(trow["payload_json"]))
            rebuilt_job["final_text"] = str(trow["final_text"])
            rebuilt_job["timings"] = json.loads(str(trow["timings_json"]))
            ctx = types.SimpleNamespace(state_dir=self.root, topic_id="topic_alpha", workdir="/abs/project/workspace")
            reply, outcome = saved_results.load_authorized_reply(ctx, rebuilt_job, "claude", "oc_test_chat")
            self.assertEqual(reply.text, "最终授权结论正文")
            self.assertTrue(outcome.delivery_authorized)

            qrow = conn.execute("SELECT * FROM questions WHERE token = '1122334455667788'").fetchone()
            rebuilt_q = json.loads(str(qrow["payload_json"]))
            rebuilt_q["questions"] = json.loads(str(qrow["questions_json"]))
            rebuilt_q["request_id"] = json.loads(str(qrow["request_id_json"]))
            rebuilt_q["live_question_proof"] = json.loads(str(qrow["live_question_proof_raw_json"]))
            proof = rebuilt_q["live_question_proof"]
            ctrl = types.SimpleNamespace(
                native_blocking_questions=True,
                verify_question_request=lambda p: p == proof,
            )
            fake_job = types.SimpleNamespace(
                job_id=44,
                topic_id="topic_alpha",
                chat_id="oc_test_chat",
                bridge_run_id=proof["run_id"],
                cancel_event=threading.Event(),
                backend_control=ctrl,
            )
            fake_rt = types.SimpleNamespace(jobs=types.SimpleNamespace(by_id={44: fake_job}))
            fake_harness = types.SimpleNamespace(spec=types.SimpleNamespace(name="claude"))
            nq = NativeQuestions(fake_harness, runtime=fake_rt, cards=None, questions=None)
            self.assertIs(nq.live_control(ctx, fake_job, rebuilt_q), ctrl)
        finally:
            conn.close()

        # Tampering extension backend's authorization hash in SQLite MUST fail Layer 3.
        conn = sqlite3.connect(str(self.staging))
        try:
            tampered = dict(ext_saved, authorization="0" * 64)
            conn.execute(
                "UPDATE verified_results SET raw_json = ? WHERE record_kind = 'result' AND lookup_key = ?",
                (json.dumps(tampered, ensure_ascii=False), ext_key),
            )
            conn.commit()
        finally:
            conn.close()
        ver_bad = state_verify.verify_all(self.root, self.staging, workers=2)
        self.assertFalse(ver_bad.ok)
        self.assertFalse(ver_bad.layer3_ok)

    def test_round2_atomic_dir_watermarks_detect_add_delete_and_archive_move(self) -> None:
        now = _build_full_fixture(self.root)
        state_import.run_round1(self.root, self.staging, workers=4)

        # Wait slightly so filesystem dir mtime_ns ticks cleanly on coarse-grained filesystems.
        time.sleep(0.02)
        # Add a new topic alias inside ATOMIC_SKIP_DIRS ('topics/aliases').
        new_alias_hash = hashlib.sha256(b"oc_test_chat\x00om_extra_root").hexdigest()
        _write_json(self.root / "topics" / "aliases" / f"{new_alias_hash}.json", {"topic_id": "topic_alpha"})
        # Add a brand-new archived job in jobs/archive/2026-11/ (an atomic-skip archive month).
        _write_json(
            self.root / "jobs" / "archive" / "2026-11" / "om_arch_new.json",
            {"key": "om_arch_new", "job_id": 91, "topic_id": "topic_alpha", "status": "done", "updated_at": now - 100 * 86400},
        )
        # Delete an existing delivery receipt inside ATOMIC_SKIP_DIRS ('delivery-receipts').
        (self.root / "delivery-receipts" / "rcpt_001.json").unlink()

        r2 = state_import.run_round2(self.root, self.staging, workers=4, finalize=True)
        self.assertEqual(r2.processed_units, 2)
        self.assertEqual(r2.deleted_units, 1)
        ver = state_verify.verify_all(self.root, self.staging, workers=4)
        self.assertTrue(ver.ok, f"verify after atomic dir mutations failed: {ver.errors}")


if __name__ == "__main__":
    unittest.main()
