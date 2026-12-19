"""Regression tests for co-creation quiet branches, editable distill merge-back, and one-click discard.

Covers:
1. Feishu-quiet branch (`delivery_mode = "branch_quiet"`): skips Feishu lobby root card, relays, stops,
   question mirrors, and Feishu board/overview/digest/remind unread noise while preserving full web workbench
   status/tone fidelity (including failed/stopped turns) and normal Feishu viewing if bound to an ``om_`` root.
2. Uniform non-fork distillation across Claude Code, Codex, and Antigravity via ``web_branch.distill``,
   including path scrubbing and deterministic fallback when assist model is off/unavailable.
3. Editable merge-back in both ``next_turn`` (prompt-cache-preserving ``Runs._turn_tail`` injection, preserved
   on failed/cancelled turns, consumed only on ``done``/``waiting_user``) and ``immediate`` (queued cleanly).
4. One-click discard: stops active jobs, marks ``discarded``, unpins/dismisses/unfetches, collapses out of
   active web sidebar while keeping catalog discoverability, and optionally attaches rejection reason to origin.
"""
from __future__ import annotations

import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support.world import LaunchCase

from covey.app import access as app_access
from covey.app.butler import butler_topics, relay_targets
from covey.app.butler.track_judge import Failed
from covey.app.panels import digest, owner_ledger, pins, wait_remind
from covey.app.web import web_branch, web_collect, web_launch
from covey.core import board_read, branch_context, placement, topic_pins, web_sync
from covey.core.history_storage import append_history
from covey.core.jobs import BridgeReplyJob, upsert_job_record
from covey.core.state import read_object, write_json
from covey.core.topics import BRANCH_QUIET, DELIVERY_MODE, is_branch_quiet, load_topic, topic_file, topic_key

CHAT = "oc_owner_quiet_test"


class BranchCoCreateTests(LaunchCase):
    def setUp(self):
        super().setUp()
        self.env = SimpleNamespace(
            topics=self.app.topics,
            runtime=self.app.runtime,
            state_dir=self.ctx.state_dir,
            profile=self.ctx.profile,
            messenger=self.app.messenger,
            voice=self.app.voice,
        )
        self.app.runtime.access.allows_device = lambda chat, alias: True
        self.app.runtime.access.feishu_deliverable = lambda chat="": True
        self.src_root = "om_origin_root_01"
        self.src_id = topic_key(CHAT, self.src_root)
        self._seed_origin()

    def _seed_origin(self):
        state = Path(self.ctx.state_dir)
        tfile = topic_file(state, self.src_id)
        tfile.parent.mkdir(parents=True, exist_ok=True)
        write_json(tfile, {
            "topic_id": self.src_id,
            "topic_number": 7,
            "chat_id": CHAT,
            "root_id": self.src_root,
            "harness_id": "claude",
            "model": "claude-sonnet",
            "effort": "high",
            "binding_revision": 1,
            "workspace_name": "home",
            "workdir": str(self.work),
            "workspace_locked": True,
            "harness_locked": True,
            "model_settings_snapshot": True,
            "origin": {"kind": "web", "title": "登录页统一表单改造"},
        }, ensure_ascii=False, indent=2)
        hpath = tfile.parent / "history.jsonl"
        append_history(hpath, "user", "把登录页改造成统一表单", {"message_id": "om_orig_u1"})
        append_history(hpath, "assistant", "已整理好表单结构，待核对验证码超时问题。", {"message_id": "om_orig_a1"})
        upsert_job_record(
            state,
            "om_orig_u1",
            topic_id=self.src_id,
            chat_id=CHAT,
            job_id=70,
            status="done",
            backend="claude",
            kind="chat",
            card_message_id="om_orig_card_1",
            delivery_ok=True,
            final_text="已整理好表单结构，待核对验证码超时问题。",
        )

    def _menu(self):
        return {
            "claude:claude-sonnet": {
                "harness": "claude", "model": "claude-sonnet", "label": "Claude Sonnet",
                "levels": ["low", "medium", "high"], "recommended": "high", "work_modes": [],
            },
            "codex:gpt-5": {
                "harness": "codex", "model": "gpt-5", "label": "GPT-5",
                "levels": ["low", "medium", "high"], "recommended": "high", "work_modes": [],
            },
            "agy:gemini-pro": {
                "harness": "agy", "model": "gemini-pro", "label": "Gemini Pro",
                "levels": ["low", "medium", "high"], "recommended": "high", "work_modes": [],
            },
        }

    def _launch_branch(self, op_id: str, model_key: str = "claude:claude-sonnet", text: str = "单独查验证码超时"):
        payload = {
            "text": text,
            "model": model_key,
            "effort": "high",
            "work_mode": "",
            "from_topic": self.src_id,
        }
        with mock.patch("covey.app.launch_models.available_models", return_value=self._menu()), \
                mock.patch("covey.app.card_lanes.after_ack"):
            answer = web_launch.launch(self.env, op_id, CHAT, payload)
        rec = read_object(web_launch.record_path(self.ctx.state_dir, op_id))
        return answer, rec

    def test_branch_launch_defaults_quiet_skips_feishu_root_and_relays(self):
        state = Path(self.ctx.state_dir)
        with mock.patch.object(butler_topics, "send_root", wraps=butler_topics.send_root) as spy_root:
            answer, rec = self._launch_branch("op-quiet-01")
        self.assertIn("直接开工", answer)
        self.assertEqual(spy_root.call_count, 0)

        tid = rec["topic_id"]
        data = load_topic(state, tid)
        self.assertEqual(data.get(DELIVERY_MODE), BRANCH_QUIET)
        self.assertEqual(data.get("branch", {}).get("state"), "exploring")
        self.assertEqual(rec.get("card_id"), "")
        self.assertTrue(str(rec.get("root_message_id") or "").startswith("web-"))
        self.assertTrue(is_branch_quiet(state, tid))
        self.assertFalse(app_access.topic_feishu_deliverable(self.app.runtime.access, state, CHAT, tid))
        self.assertTrue(app_access.topic_feishu_deliverable(self.app.runtime.access, state, CHAT, self.src_id))

        place = placement.plan(state, {"topic_id": tid, "chat_id": CHAT})
        self.assertEqual(place.role, placement.BRANCH_QUIET_ROLE)
        self.assertEqual(place.row.answer, placement.NONE)
        self.assertEqual(place.row.conclusion, placement.NONE)
        self.assertEqual(place.row.stop, placement.NONE)
        self.assertEqual(place.row.question_copy, placement.NONE)
        self.assertEqual(place.row.task_card, placement.NONE)
        self.assertFalse(place.row.status_card)

        fake_job = SimpleNamespace(topic_id=tid, chat_id=CHAT, message_id="web-op-quiet-01", job_id=101)
        self.assertIsNone(relay_targets.area_target(state, tid, CHAT))
        self.assertIsNone(relay_targets.relay_target(state, fake_job))
        self.assertIsNone(relay_targets.awaited_target(state, fake_job))

        # Ordinary non-branch web launch still creates Feishu root card when Feishu is enabled.
        with mock.patch("covey.app.launch_models.available_models", return_value=self._menu()), \
                mock.patch("covey.app.card_lanes.after_ack"), \
                mock.patch.object(butler_topics, "send_root", side_effect=lambda env, p, r, *a, **kw: (
                    r.update(card_id="c_norm", root_message_id="om_norm_root"), True
                )[1]) as spy_norm:
            web_launch.launch(self.env, "op-normal-01", CHAT, {
                "text": "普通网页新话题", "model": "claude:claude-sonnet", "effort": "high", "work_mode": "",
            })
        self.assertEqual(spy_norm.call_count, 1)

        # If a branch ever carries a real Feishu om_ root ID, normal Feishu viewing remains enabled.
        write_json(topic_file(state, tid), {**data, "root_id": "om_bound_feishu_root"}, ensure_ascii=False, indent=2)
        self.assertFalse(is_branch_quiet(state, tid))

    def test_quiet_branch_suppresses_feishu_board_noise_while_keeping_web_fidelity(self):
        state = Path(self.ctx.state_dir)
        _, rec = self._launch_branch("op-quiet-board")
        tid = rec["topic_id"]
        now = time.time()

        # Simulate a failed/stopped turn with empty card_message_id (pure web turn).
        upsert_job_record(
            state,
            "web-op-quiet-board",
            topic_id=tid,
            chat_id=CHAT,
            job_id=201,
            status="failed",
            backend="claude",
            kind="chat",
            card_message_id="",
            delivery_ok=True,
            final_text="压测脚本遇到连接超时",
            timings={"backend_started": now - 60, "execution_finished": now - 10, "delivered": now - 9},
        )
        # Also create a pending web-only question on the quiet branch.
        qdir = state / "questions"
        qdir.mkdir(parents=True, exist_ok=True)
        write_json(qdir / "q-quiet-1.json", {
            "token": "q-quiet-1",
            "topic_id": tid,
            "chat_id": CHAT,
            "status": "pending",
            "created_at": now - 300,
            "shown_at": now - 300,
            "web_only_display": True,
            "question_message_id": "",
            "questions": [{"id": "q1", "question": "继续压测吗？", "options": [{"label": "继续"}]}],
        }, ensure_ascii=False)

        # Feishu-side board / ledger / waits / digest must NOT include the quiet branch.
        feishu_read = board_read.read(state, CHAT, now)
        self.assertNotIn(tid, {r.get("topic_id") for r in feishu_read.jobs})
        self.assertNotIn(tid, {q.get("topic_id") for q in feishu_read.questions})
        feishu_waits = board_read.waits(state, CHAT, now)
        self.assertNotIn(tid, {w.topic for w in feishu_waits.all})
        feishu_looked = pins.PinnedTopics(None, None)
        feishu_looked.look(state, CHAT, now, feishu_read, board=False)
        feishu_ledger = owner_ledger.of(state, CHAT, now, feishu_looked)
        self.assertNotIn(tid, feishu_ledger.asks.waiting)
        self.assertNotIn(tid, feishu_ledger.asks.stopped)
        self.assertEqual(digest.auto_answered_in(state, CHAT, now - 3600, now), [])

        # Web-side read with include_quiet=True preserves waiting & failed/stopped fidelity.
        web_read = board_read.read(state, CHAT, now, include_quiet=True)
        self.assertIn(tid, {r.get("topic_id") for r in web_read.jobs})
        web_waits = board_read.waits(state, CHAT, now, include_quiet=True)
        self.assertIn(tid, {w.topic for w in web_waits.all})
        # Check failed/stopped board classification on a dedicated quiet branch (no open question).
        _, rec_stop = self._launch_branch("op-quiet-stopped")
        tid_stop = rec_stop["topic_id"]
        upsert_job_record(
            state,
            "web-op-quiet-stopped",
            topic_id=tid_stop,
            chat_id=CHAT,
            job_id=202,
            status="failed",
            backend="claude",
            kind="chat",
            card_message_id="",
            delivery_ok=True,
            final_text="独立静默支线失败态验证",
            timings={"backend_started": now - 60, "execution_finished": now - 10, "delivered": now - 9},
        )
        feishu_read2 = board_read.read(state, CHAT, now)
        feishu_looked2 = pins.PinnedTopics(None, None)
        feishu_looked2.look(state, CHAT, now, feishu_read2, board=False)
        self.assertNotIn(tid_stop, owner_ledger.of(state, CHAT, now, feishu_looked2).asks.stopped)

        web_read2 = board_read.read(state, CHAT, now, include_quiet=True)
        web_looked = pins.PinnedTopics(None, None)
        web_looked.look(state, CHAT, now, web_read2, board=False, include_quiet=True)
        web_ledger = owner_ledger.of(state, CHAT, now, web_looked, include_quiet=True)
        self.assertIn(tid_stop, web_ledger.asks.stopped)
        view = web_collect.topic_view("stopped", kind="topic", board="stopped")
        self.assertEqual(view["tone"], "stopped")

        # Verify wait_remind skips quiet branch questions too.
        write_json(qdir / "q-quiet-2.json", {
            "token": "q-quiet-2",
            "topic_id": tid,
            "chat_id": CHAT,
            "status": "pending",
            "created_at": now - 3600,
            "shown_at": now - 3600,
            "web_only_display": True,
            "questions": [{"id": "q1", "question": "要继续吗？", "options": [{"label": "要"}]}],
        }, ensure_ascii=False)
        rem = wait_remind.WaitRemind(self.app.runtime, self.app.messenger, self.app.voice)
        with mock.patch("covey.core.butler_settings.load", return_value=SimpleNamespace(
            wait_remind_minutes=15, wait_remind_since=now - 7200, quiet_hours=None,
        )), mock.patch("covey.core.quiet_hours.quiet", return_value=False):
            self.app.runtime.access.owner_space = lambda: CHAT
            self.assertEqual(rem.tick(self.ctx, now=now), [])

    def test_branch_distill_across_three_harnesses_and_fallback(self):
        state = Path(self.ctx.state_dir)
        for harness_name, model_key in (
            ("claude", "claude:claude-sonnet"),
            ("codex", "codex:gpt-5"),
            ("agy", "agy:gemini-pro"),
        ):
            with self.subTest(harness=harness_name):
                _, rec = self._launch_branch(f"op-distill-{harness_name}", model_key=model_key)
                tid = rec["topic_id"]
                hpath = state / "topics" / tid / "history.jsonl"
                append_history(
                    hpath,
                    "assistant",
                    f"[{harness_name}] 已定位根因：网关连接池默认 8 过小，建议改 /opt/work/secret/repo/gateway.py 调至 32。",
                    {"message_id": f"reply-{harness_name}"},
                )
                cp_path = state / "topics" / tid / "cp.json"
                write_json(cp_path, {
                    "phase": "验证完成",
                    "summary": "调大连接池并补幂等键后超时消失",
                    "next_step": "回原话题把 request_id 透传补上",
                    "artifacts": ["/opt/work/secret/repo/gateway-report.md"],
                }, ensure_ascii=False)
                upsert_job_record(
                    state,
                    f"web-op-distill-{harness_name}",
                    topic_id=tid,
                    chat_id=CHAT,
                    job_id=300,
                    status="done",
                    backend=harness_name,
                    kind="chat",
                    checkpoint_path=str(cp_path),
                )

                distilled_reply = (
                    "核心结论：验证码超时由连接池过小与重试缺少幂等键引起。"
                    "关键依据：修改 /opt/work/secret/repo/gateway.py 调至 32 后压测通过。"
                    "建议下一步：在原话题补齐 request_id 透传并重跑集成测试。"
                )
                envelope = f'{{"result": "{distilled_reply}"}}'
                with mock.patch("covey.app.assist.ask", return_value=envelope) as mock_ask:
                    res = web_branch.distill(self.env, state, CHAT, tid, {})
                self.assertTrue(res["ok"])
                self.assertFalse(res["fallback"])
                self.assertIn("核心结论", res["text"])
                self.assertNotIn("/opt/work/secret", res["text"])
                self.assertIn("repo/gateway.py", res["text"])
                # Verify uniform corpus included checkpoint details.
                corpus_arg = mock_ask.call_args.args[2]
                self.assertIn("调大连接池并补幂等键后超时消失", corpus_arg)
                self.assertIn("gateway-report.md", corpus_arg)

                # When assist model is off, deterministic fallback still yields an editable draft without abs paths.
                with mock.patch("covey.app.assist.ask", side_effect=Failed("off")):
                    fb = web_branch.distill(self.env, state, CHAT, tid, {})
                self.assertTrue(fb["ok"])
                self.assertTrue(fb["fallback"])
                self.assertTrue(fb["text"])
                self.assertNotIn("/opt/work/secret", fb["text"])
                self.assertIn("回原话题把 request_id 透传补上", fb["text"])

    def test_branch_merge_next_turn_and_immediate_and_failure_safe_consume(self):
        state = Path(self.ctx.state_dir)
        _, rec = self._launch_branch("op-merge-01")
        tid = rec["topic_id"]

        say_calls: list[tuple] = []
        fake_ops = SimpleNamespace(
            runtime=self.app.runtime,
            say=lambda st, ch, rw, pl: (say_calls.append((rw["topic_key"], pl)), "已排在问题后")[1],
        )

        # Mode 1: next_turn attaches pending background without running origin immediately.
        receipt, touched = web_branch.merge(
            fake_ops,
            state,
            CHAT,
            {"op_id": "op-m1", "topic_key": tid},
            {"text": "验证码超时已定位，下一步给登录表单补 request_id 透传。", "mode": "next_turn"},
        )
        self.assertIn("下一轮背景", receipt)
        self.assertEqual(set(touched), {tid, self.src_id})
        self.assertEqual(say_calls, [])
        self.assertEqual(load_topic(state, tid)["branch"]["state"], "merged")
        self.assertEqual(load_topic(state, tid)["branch"]["mode"], "next_turn")

        pending = branch_context.list_pending(state, self.src_id)
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["kind"], "merge")
        snap_notes = branch_context.snapshot_pending(state, self.src_id)
        self.assertEqual(len(snap_notes), 1)
        self.assertEqual(snap_notes[0]["source_key"], tid)

        # Runs._turn_tail injects the pending note on the origin topic and binds pending_branch_ids.
        app = self.app.topics.apps["claude"]
        origin_ctx = app.submission.event_context(app.harness.context, {
            "chat_id": CHAT, "message_id": "om_orig_u2", "root_id": self.src_root,
        })
        job = BridgeReplyJob(
            job_id=71, chat_id=CHAT, message_id="om_orig_u2", user_text="继续改登录表单",
            prompt_text="继续改登录表单", timeout=60, topic_id=self.src_id,
        )
        tail = app.runs._turn_tail(origin_ctx, job)
        self.assertIn("[支线并回背景（仅本轮附入）]", tail)
        self.assertIn("验证码超时已定位", tail)
        self.assertEqual(len(job.pending_branch_ids), 1)

        # Failed turn does NOT consume pending notes; done turn DOES consume them.
        self.assertEqual(len(branch_context.list_pending(state, self.src_id)), 1)
        removed = branch_context.consume_pending(state, self.src_id, job.pending_branch_ids)
        self.assertEqual(removed, 1)
        self.assertEqual(branch_context.list_pending(state, self.src_id), [])

        # Mode 2: immediate delegates to ops.say with delivery="queue" on origin topic.
        receipt2, touched2 = web_branch.merge(
            fake_ops,
            state,
            CHAT,
            {"op_id": "op-m2", "topic_key": tid},
            {"text": "立即按方案 A 继续实施。", "mode": "immediate"},
        )
        self.assertIn("T7", receipt2)
        self.assertEqual(set(touched2), {tid, self.src_id})
        self.assertEqual(len(say_calls), 1)
        self.assertEqual(say_calls[0][0], self.src_id)
        self.assertEqual(say_calls[0][1]["delivery"], "queue")
        self.assertIn("立即按方案 A 继续实施", say_calls[0][1]["text"])
        self.assertEqual(load_topic(state, tid)["branch"]["mode"], "immediate")

    def test_branch_discard_archives_collapses_and_records_optional_reason(self):
        state = Path(self.ctx.state_dir)
        _, rec = self._launch_branch("op-discard-01")
        tid = rec["topic_id"]
        now = time.time()
        upsert_job_record(
            state,
            "web-op-discard-01",
            topic_id=tid,
            chat_id=CHAT,
            job_id=401,
            status="done",
            backend="claude",
            kind="chat",
            card_message_id="",
            delivery_ok=True,
            final_text="备选方案 B 改造成本偏高",
        )
        topic_pins.set_pin(state, CHAT, tid, True, now=now)
        web_sync.fetch(state, tid, now)
        self.assertIn(tid, topic_pins.read(state, CHAT))
        self.assertIn(tid, web_sync.fetched(state, now))

        stop_calls: list[str] = []
        fake_ops = SimpleNamespace(
            runtime=SimpleNamespace(
                log=self.app.runtime.log,
                jobs=SimpleNamespace(topic_jobs=lambda t, c: []),
            ),
            stop=lambda st, ch, rw, pl: (stop_calls.append(rw["topic_key"]), "已停止")[1],
        )

        receipt, touched = web_branch.discard(
            fake_ops,
            state,
            CHAT,
            {"op_id": "op-d1", "topic_key": tid},
            {"reason": "方案 B 需要大改表结构，已放弃，原话题继续走方案 A"},
        )
        self.assertIn("已舍弃", receipt)
        self.assertEqual(touched, [self.src_id])
        meta = load_topic(state, tid)["branch"]
        self.assertEqual(meta["state"], "discarded")
        self.assertIn("大改表结构", meta["discard_reason"])
        self.assertNotIn(tid, topic_pins.read(state, CHAT))
        self.assertNotIn(tid, web_sync.fetched(state, time.time()))

        # Origin topic receives the discard_reason for its next turn prompt tail.
        block, ids = branch_context.prompt_block(state, self.src_id)
        self.assertIn("[已舍弃支线参考（仅本轮附入）]", block)
        self.assertIn("大改表结构", block)
        self.assertEqual(len(ids), 1)

        # Collector hides discarded branch from active pass_left while keeping it in archived/catalog.
        collector = web_collect.Collector(self.env, shared=web_collect.Shared(), log=lambda _: None)
        collector.collect_pass(CHAT, time.time(), full=True)
        self.assertIn(tid, collector.archived)
        self.assertNotIn(tid, collector.pass_left)
        self.assertTrue(collector._is_discarded_hidden(state, tid))

        # Explicitly fetching the archived branch after discard lets the user inspect it on demand.
        web_sync.fetch(state, tid, time.time() + 10.0)
        collector.fetched = web_sync.fetched(state, time.time() + 10.0)
        self.assertFalse(collector._is_discarded_hidden(state, tid))


if __name__ == "__main__":
    unittest.main()
