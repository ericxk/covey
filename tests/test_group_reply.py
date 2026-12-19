"""Group reply boundary, pure-@ thinning, incremental thread catch-up, async GROUP_GATE pre-gate and
two-layer quiet skip (core/group_reply.py, app/panels/group_gate.py, app/access.py, app/turns/*)."""
from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import make_context
from support.final_delivery import FinalDeliveryHarness, make_reply_job
from support.world import UnifiedCase
from covey.app import assist, prompts
from covey.app.butler.track_judge import Failed
from covey.app.clicks import cards as cards_mod, interaction as interaction_mod
from covey.app.clicks.task_card import StreamingReply
from covey.app.memory import knowledge_collect, memory_collect, memory_learn, memory_observe
from covey.app.panels import group_context, group_gate
from covey.app.submission import follow_up
from covey.app.turns import detached, runs as runs_mod
from covey.core import backup, group_reply, maintenance, spaces
from covey.core.group_reply import GateLogEntry
from covey.core.groups import activated, save_group
from covey.core.harness import RunResult
from covey.core.jobs import BridgeReplyJob, find_job_record, record_bridge_job_state, upsert_job_record
from covey.core.result import ExecutionOutcome, VerifiedRootReply
from covey.core.state import read_json, write_json
from covey.core.topic_seen import read_seen, record_reads
from covey.feishu import app_config, message_read
from covey.feishu.media import enrich_incoming_event
from covey.feishu.messenger import Messenger

BOT = {"id": "ou_bot", "key": "@_user_1", "name": "Covey"}
ZS = {"id": "ou_zs", "key": "@_user_2", "name": "张三"}
MEMBER = "ou_member0012345678"
OTHER = "ou_other000abcd9876"


def _envelope(payload: dict) -> str:
    return json.dumps({"type": "result", "result": json.dumps(payload, ensure_ascii=False)}, ensure_ascii=False)


def _group_event(mid, content, sender="owner", *, mentions=(BOT,), chat="oc_team01", **fields):
    return {
        "chat_id": chat,
        "chat_type": "group",
        "sender_type": "user",
        "sender_id": sender,
        "message_id": mid,
        "content": content,
        "mentions": list(mentions),
        "create_time": "5000",
        **fields,
    }


def _container_item(mid, text, sender=MEMBER, *, at=1000, kind="text", sender_type="user"):
    body = json.dumps({"text": text}, ensure_ascii=False) if kind == "text" else json.dumps({})
    return {
        "message_id": mid,
        "msg_type": kind,
        "create_time": str(at),
        "body": {"content": body},
        "sender": {"id": sender, "id_type": "open_id", "sender_type": sender_type},
    }


class CoreGroupReplyTests(unittest.TestCase):
    def test_boundary_copy_and_no_reply_parsing(self):
        self.assertIn("群聊回复边界", group_reply.BOUNDARY_TEXT)
        self.assertIn(group_reply.NO_REPLY_MARK, group_reply.MAIN_MODEL_QUIET_RULE)
        self.assertIn(group_reply.MAIN_MODEL_QUIET_RULE, prompts.GROUP_RULES)

        parsed = group_reply.parse_no_reply("[无需回复] 同事之间在确认进度")
        self.assertTrue(parsed.skip)
        self.assertEqual(parsed.reason, "同事之间在确认进度")

        bare = group_reply.parse_no_reply("  [无需回复]  ")
        self.assertTrue(bare.skip)
        self.assertTrue(bare.reason)

        normal = group_reply.parse_no_reply("这个问题是因为配置没加载，建议这样修。")
        self.assertFalse(normal.skip)

        cp_only = group_reply.parse_no_reply("同事已自行解决", {"no_reply": True})
        self.assertTrue(cp_only.skip)
        self.assertEqual(cp_only.reason, "同事已自行解决")

        asking = group_reply.parse_no_reply(
            "[无需回复] 随便写",
            {"no_reply": True, "requires_user": True, "question": "要上线吗？"},
        )
        self.assertFalse(asking.skip)

        self.assertFalse(group_reply.is_substantive_stream(""))
        self.assertFalse(group_reply.is_substantive_stream("[无"))
        self.assertFalse(group_reply.is_substantive_stream("[无需回复] 同事闲聊"))
        self.assertFalse(group_reply.is_substantive_stream("短字"))
        self.assertTrue(group_reply.is_substantive_stream("我刚核对了日志，问题出在参数缺失。"))

    def test_parse_gate_verdict_strict_json_and_fences(self):
        ok = group_reply.parse_gate_verdict('{"reply": true, "reason": "首帖有报错", "intent": "排查报错"}')
        self.assertTrue((ok.valid, ok.reply) == (True, True))
        self.assertEqual((ok.reason, ok.intent), ("首帖有报错", "排查报错"))

        fenced = group_reply.parse_gate_verdict('```json\n{"reply": false, "reason": "纯礼貌词", "intent": ""}\n```')
        self.assertTrue(fenced.valid)
        self.assertFalse(fenced.reply)

        for bad in ("", "not json", '{"reply": "yes"}', "{}"):
            verdict = group_reply.parse_gate_verdict(bad)
            self.assertFalse(verdict.valid, bad)

    def test_unmentioned_rate_limits_and_release_and_reset(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            t0 = 1_700_000_000.0
            self.assertEqual(group_reply.claim_unmentioned_slot(state, "oc_g1", "omt_1", now=t0), "")
            self.assertEqual(group_reply.claim_unmentioned_slot(state, "oc_g1", "omt_1", now=t0 + 10), "")
            self.assertEqual(group_reply.check_unmentioned_rate(state, "oc_g1", "omt_1", now=t0 + 20), "thread_cooldown")
            self.assertEqual(group_reply.claim_unmentioned_slot(state, "oc_g1", "omt_1", now=t0 + 20), "thread_cooldown")

            # Releasing a slot clears cooldown and restores streak.
            group_reply.release_unmentioned_slot(state, "oc_g1", "omt_1", now=t0 + 25)
            self.assertEqual(group_reply.check_unmentioned_rate(state, "oc_g1", "omt_1", now=t0 + 30), "")
            self.assertEqual(group_reply.claim_unmentioned_slot(state, "oc_g1", "omt_1", now=t0 + 30), "")
            self.assertEqual(group_reply.check_unmentioned_rate(state, "oc_g1", "omt_1", now=t0 + 35), "thread_cooldown")

            # Explicit @ resets thread cooldown immediately.
            group_reply.reset_thread_streak(state, "oc_g1", "omt_1", now=t0 + 40)
            self.assertEqual(group_reply.check_unmentioned_rate(state, "oc_g1", "omt_1", now=t0 + 45), "")

            # Group 10-minute sliding window limit (4 per 600s across threads).
            self.assertEqual(group_reply.claim_unmentioned_slot(state, "oc_g1", "omt_2", now=t0 + 50), "")
            self.assertEqual(group_reply.claim_unmentioned_slot(state, "oc_g1", "omt_3", now=t0 + 60), "")
            self.assertEqual(group_reply.check_unmentioned_rate(state, "oc_g1", "omt_4", now=t0 + 70), "group_10m_limit")

            # Group 1-hour sliding window limit (10 per 3600s across 10m windows).
            for window in range(1, 3):
                base = t0 + window * 700
                for idx in range(3):
                    self.assertEqual(
                        group_reply.claim_unmentioned_slot(state, "oc_g1", f"omt_w{window}_{idx}", now=base + idx),
                        "",
                    )
            self.assertEqual(group_reply.check_unmentioned_rate(state, "oc_g1", "omt_last", now=t0 + 2200), "group_1h_limit")

    def test_desensitized_gate_log_maintenance_and_backup_exclusion(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            now = 1_700_000_000.0
            old = now - 8 * 86400
            line = group_reply.append_gate_log(
                state,
                GateLogEntry(
                    chat_id="oc_demo_chat_90abcdef",
                    thread_id="omt_demo_10fedcba",
                    message_id="om_demo_aabbbbcccc",
                    mentioned=True,
                    decision="skip",
                    via="assist",
                    reason="纯礼貌词",
                    ms=123,
                ),
                now=old,
            )
            self.assertIn("group_gate chat=90abcdef thread=10fedcba msg=aabbbbcccc", line)
            self.assertNotIn("oc_demo_chat_90abcdef", line)
            group_reply.append_gate_log(
                state,
                GateLogEntry(
                    chat_id="oc_demo_chat_90abcdef",
                    thread_id="omt_demo_10fedcba",
                    message_id="om_demo_west123456",
                    mentioned=False,
                    decision="reply",
                    via="assist",
                    reason="追问方案",
                    ms=88,
                ),
                now=now - 60,
            )
            group_reply.claim_unmentioned_slot(state, "oc_demo_chat_90abcdef", "omt_old", now=old)

            # Neither audit log nor rate state goes into daily backups.
            kept_names = {p.name for p in backup.backup_paths(state)}
            self.assertNotIn(group_reply.GATE_LOG_FILE, kept_names)
            self.assertNotIn(group_reply.GATE_STATE_FILE, kept_names)

            # Daily maintenance trims >7d lines and stale state.
            maintenance.maintain(state, apply=True, now=now, days=7, backup=False)
            rows = [json.loads(r) for r in (state / group_reply.GATE_LOG_FILE).read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["msg"], "west123456")
            self.assertFalse((state / group_reply.GATE_STATE_FILE).exists())


class GroupGateRoutingTests(UnifiedCase):
    def setUp(self):
        super().setUp()
        self.access = self.app.runtime.access
        self.access.identify(app_id="cli_app", bot_open_id="ou_bot")
        self.access.lookup = lambda profile, chat_id: {"external": False}
        self.access.members = lambda profile, chat_id: []
        save_group(self.ctx.state_dir, "oc_team01", lambda rec: activated(rec, "owner", False))
        group_context.forget()
        message_read.forget_denied()
        env = mock.patch.dict(os.environ, {group_context.SWITCH: "1"})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(group_context.forget)
        self.addCleanup(message_read.forget_denied)
        self.addCleanup(self.app.group_gate.close)

    def _send(self, event, container_items=(), replied_detail=None):
        real_enrich = enrich_incoming_event
        detail_reply = replied_detail if replied_detail is not None else {"ok": False, "error": "none"}
        with (
            mock.patch(
                "covey.app.app.enrich_incoming_event",
                side_effect=lambda *a, **k: real_enrich(*a, **{**k, "fetch_message_details": False}),
            ),
            mock.patch.object(message_read, "list_container_messages", return_value=(list(container_items), "")),
            mock.patch.object(message_read, "fetch_message_detail", return_value=detail_reply),
        ):
            self.app.handle_event(event, self.ctx)
            self.app.group_gate.drain(timeout=5.0)

    def _topic_dirs(self):
        return [p for p in (self.ctx.state_dir / "topics").glob("*") if p.is_dir() and len(p.name) == 64]

    def test_normal_at_with_body_and_at_with_attachment_take_fast_path(self):
        with mock.patch.object(assist, "ask", side_effect=AssertionError("fast path must not call assist.ask")):
            self._send(_group_event("m_fast1", "@Covey 帮我看一下这个报错", MEMBER))
            self._send(_group_event("m_fast2", json.dumps({"image_key": "img_1"}), MEMBER, message_type="image"))
        self.assertIsNotNone(find_job_record(self.ctx.state_dir, "m_fast1"))
        self.assertIsNotNone(find_job_record(self.ctx.state_dir, "m_fast2"))
        self.assertFalse(find_job_record(self.ctx.state_dir, "m_fast1").get("group_card_hold", False))

    def test_pure_at_in_thread_passes_gate_and_defers_card(self):
        detail = {
            "data": {
                "items": [{
                    "message_id": "om_root1",
                    "msg_type": "text",
                    "body": {"content": json.dumps({"text": "看板已读消失怎么回事"}, ensure_ascii=False)},
                    "sender": {"id": MEMBER, "sender_type": "user"},
                }]
            }
        }
        items = [_container_item("om_prev", "我也复现了这个问题", OTHER, at=2000)]
        with mock.patch.object(
            assist,
            "ask",
            return_value=_envelope({"reply": True, "reason": "首帖有待排查问题", "intent": "排查看板问题"}),
        ) as asked:
            self._send(
                _group_event("om_pure1", "@Covey", MEMBER, thread_id="omt_1", root_id="om_root1", parent_id="om_root1"),
                container_items=items,
                replied_detail=detail,
            )
        asked.assert_called_once()
        self.assertEqual(asked.call_args.args[0], assist.GROUP_GATE)
        payload = json.loads(asked.call_args.args[2])
        self.assertTrue(payload["mentioned"])
        self.assertTrue(payload["pure_at"])
        self.assertIn("看板已读消失", payload["replied"])
        self.assertIn("我也复现了这个问题", payload["context"])

        rec = find_job_record(self.ctx.state_dir, "om_pure1")
        self.assertIsNotNone(rec)
        self.assertTrue(rec.get("group_card_hold"))
        self.assertIn(group_reply.PURE_AT_PLACEHOLDER, rec["prompt_text"])
        self.assertIn("我也复现了这个问题", rec["prompt_text"])
        for app in self.app.apps.values():
            app.cards.create_streaming_reply.assert_not_called()

    def test_flat_pure_at_with_group_context_passes_gate(self):
        items = [_container_item("om_ctx1", "线上服务刚报 502 了", MEMBER, at=3000)]
        with mock.patch.object(
            assist,
            "ask",
            return_value=_envelope({"reply": True, "reason": "前文有线上报错", "intent": "查 502"}),
        ):
            self._send(_group_event("om_flat1", "@Covey", MEMBER), container_items=items)
        rec = find_job_record(self.ctx.state_dir, "om_flat1")
        self.assertIsNotNone(rec)
        self.assertTrue(rec.get("group_card_hold"))
        self.assertIn("线上服务刚报 502 了", rec["prompt_text"])

    def test_isolated_pure_at_and_gate_skip_leave_zero_side_effects(self):
        with mock.patch.object(assist, "ask", side_effect=AssertionError("isolated pure-@ should skip by rule")):
            self._send(_group_event("om_iso1", "@Covey", MEMBER), container_items=())
        self.assertEqual(self._topic_dirs(), [])
        self.assertFalse((self.ctx.state_dir / "topics" / "counter.json").exists())
        self.assertIsNone(find_job_record(self.ctx.state_dir, "om_iso1"))

        with mock.patch.object(
            assist,
            "ask",
            return_value=_envelope({"reply": False, "reason": "同事闲聊无需插话", "intent": ""}),
        ):
            self._send(
                _group_event("om_skip1", "@Covey", MEMBER, thread_id="omt_idle", root_id="om_r2", parent_id="om_r2"),
                container_items=[_container_item("om_r2", "哈哈哈今天吃啥", OTHER, at=2000)],
            )
        self.assertEqual(self._topic_dirs(), [])
        self.assertFalse((self.ctx.state_dir / "topics" / "counter.json").exists())
        self.assertIsNone(find_job_record(self.ctx.state_dir, "om_skip1"))
        log_rows = [json.loads(line) for line in (self.ctx.state_dir / group_reply.GATE_LOG_FILE).read_text().splitlines()]
        self.assertEqual([row["reason"] for row in log_rows], ["isolated_pure_at", "同事闲聊无需插话"])

    def test_pure_at_assist_unavailable_falls_back_to_pass_through(self):
        with mock.patch.object(assist, "ask", side_effect=Failed("none")):
            self._send(
                _group_event("om_fb1", "@Covey", MEMBER, thread_id="omt_fb", root_id="om_rfb", parent_id="om_rfb"),
                container_items=[_container_item("om_rfb", "报错了看一眼", OTHER, at=2000)],
            )
        rec = find_job_record(self.ctx.state_dir, "om_fb1")
        self.assertIsNotNone(rec)
        self.assertTrue(rec.get("group_card_hold"))

    def test_unmentioned_participated_thread_auto_detect_debounce_cooldown_and_baselines(self):
        # Seed a participated thread topic via explicit @ first.
        self._send(_group_event("om_t1", "@Covey 先帮我看下这个串", MEMBER, thread_id="omt_p1", root_id="om_t1"))
        self.assertIsNotNone(find_job_record(self.ctx.state_dir, "om_t1"))

        # Without im:message.group_msg capability, unmentioned message in that thread is still ignored.
        write_json(self.ctx.state_dir / "app-setup" / "state.json", {"group_msg_scope": False})
        self._send(_group_event("om_u0", "补充一个细节", MEMBER, mentions=(), thread_id="omt_p1", root_id="om_t1"))
        self.assertIsNone(find_job_record(self.ctx.state_dir, "om_u0"))

        # Auto-detect checks live bot read -> app-setup/state.json -> cached online_config (zero env switch).
        with mock.patch.object(app_config, "online_config", return_value={"scopes": ["im:message.group_msg"]}) as probe:
            (self.ctx.state_dir / "app-setup" / "state.json").unlink()
            self.assertTrue(self.access.has_group_msg(self.ctx))
            self.assertTrue(self.access.has_group_msg(self.ctx))
            probe.assert_called_once()
        message_read.forget_denied()
        self.access._group_msg_probe.clear()
        with mock.patch.object(message_read, "bot_group_msg_status", return_value=True):
            self.assertTrue(self.access.has_group_msg(self.ctx))

        # Auto-unlock once app-setup observes im:message.group_msg (zero env switch).
        write_json(self.ctx.state_dir / "app-setup" / "state.json", {"group_msg_scope": True})
        self.assertTrue(self.access.has_group_msg(self.ctx))

        # Safety baselines remain enforced: bot_sender, unparticipated thread, external group, deactivated group, dedup.
        self._send({**_group_event("om_bot", "hi", "ou_otherbot", mentions=(), thread_id="omt_p1", root_id="om_t1"),
                    "sender_type": "bot"})
        self._send(_group_event("om_other_thread", "闲聊", MEMBER, mentions=(), thread_id="omt_new", root_id="om_x"))
        save_group(self.ctx.state_dir, "oc_ext01", lambda rec: {**rec, "active": False, "external": True})
        self._send(_group_event("om_ext", "外部群未@", MEMBER, mentions=(), chat="oc_ext01", thread_id="omt_e", root_id="om_e"))
        save_group(self.ctx.state_dir, "oc_off01", lambda rec: {**rec, "active": False, "deactivated_at": "2026-12-01T00:00:00Z"})
        self._send(_group_event("om_off", "@Covey 看看", MEMBER, chat="oc_off01"))
        for mid in ("om_bot", "om_other_thread", "om_ext", "om_off"):
            self.assertIsNone(find_job_record(self.ctx.state_dir, mid), mid)

        # Debounce coalesces consecutive unmentioned messages into one assist call, and assist failure skips safely.
        with (
            mock.patch.object(group_gate, "DEBOUNCE_SECONDS", 0.5),
            mock.patch.object(assist, "ask", side_effect=Failed("none")) as asked,
        ):
            real_enrich = enrich_incoming_event
            with (
                mock.patch(
                    "covey.app.app.enrich_incoming_event",
                    side_effect=lambda *a, **k: real_enrich(*a, **{**k, "fetch_message_details": False}),
                ),
                mock.patch.object(message_read, "list_container_messages", return_value=([], "")),
                mock.patch.object(message_read, "fetch_message_detail", return_value={"ok": False}),
            ):
                self.app.handle_event(_group_event("om_b1", "第一句", MEMBER, mentions=(), thread_id="omt_p1", root_id="om_t1"), self.ctx)
                self.app.handle_event(_group_event("om_b2", "第二句", OTHER, mentions=(), thread_id="omt_p1", root_id="om_t1"), self.ctx)
                self.app.handle_event(_group_event("om_b3", "@张三 你看看", MEMBER, mentions=(ZS,), thread_id="omt_p1", root_id="om_t1"), self.ctx)
                self.app.group_gate.drain(timeout=5.0)
        self.assertEqual(asked.call_count, 1)
        batch_payload = json.loads(asked.call_args.args[2])
        self.assertEqual(batch_payload["batched_count"], 3)
        self.assertTrue(batch_payload["mentions_others"])
        self.assertIsNone(find_job_record(self.ctx.state_dir, "om_b3"))

        # Two consecutive unmentioned approvals succeed; third hits thread_cooldown without calling assist;
        # explicit @ resets the streak.
        with (
            mock.patch.object(group_gate, "DEBOUNCE_SECONDS", 0.01),
            mock.patch.object(
                assist,
                "ask",
                return_value=_envelope({"reply": True, "reason": "直接追问机器人结果", "intent": "补充排查"}),
            ) as asked,
        ):
            self._send(_group_event("om_c1", "刚才那个结果能再细看吗", MEMBER, mentions=(), thread_id="omt_p1", root_id="om_t1"))
            self._send(_group_event("om_c2", "顺便查下超时原因", MEMBER, mentions=(), thread_id="omt_p1", root_id="om_t1"))
            self._send(_group_event("om_c3", "第三句应进冷却", MEMBER, mentions=(), thread_id="omt_p1", root_id="om_t1"))
            self.assertEqual(asked.call_count, 2)
            self.assertIsNotNone(find_job_record(self.ctx.state_dir, "om_c1"))
            self.assertIsNotNone(find_job_record(self.ctx.state_dir, "om_c2"))
            self.assertIsNone(find_job_record(self.ctx.state_dir, "om_c3"))
            self._send(_group_event("om_at_reset", "@Covey 再核对一次", MEMBER, thread_id="omt_p1", root_id="om_t1"))
            self._send(_group_event("om_c4", "重置后可再判", MEMBER, mentions=(), thread_id="omt_p1", root_id="om_t1"))
            self.assertEqual(asked.call_count, 3)
            self.assertIsNotNone(find_job_record(self.ctx.state_dir, "om_c4"))
            # Two-layer dedup: re-delivering the exact same message_id never calls assist again.
            self._send(_group_event("om_c4", "重置后可再判", MEMBER, mentions=(), thread_id="omt_p1", root_id="om_t1"))
            self.assertEqual(asked.call_count, 3)

    def test_incremental_thread_catch_up_respects_cursor_and_10_message_2500_char_bounds(self):
        # Turn 1 opens the thread and records cursor at t=1000.
        self._send(
            _group_event("om_inc1", "@Covey 先记一下问题", MEMBER, thread_id="omt_inc", root_id="om_inc1", create_time="1000"),
            container_items=[_container_item("om_inc1", "@Covey 先记一下问题", MEMBER, at=1000)],
        )
        # Turn 2 arrives after 15 intermediate messages (>10 count & >2500 chars): only newest bounded messages carried.
        mid_items = [
            _container_item("om_inc1", "@Covey 先记一下问题", MEMBER, at=1000),
            *[_container_item(f"om_mid_{i:02d}", f"中间消息{i:02d} " + ("x" * 240), OTHER, at=2000 + i * 100) for i in range(15)],
            _container_item("om_inc2", "@Covey 汇总一下上面", MEMBER, at=5000),
        ]
        self._send(
            _group_event("om_inc2", "@Covey 汇总一下上面", MEMBER, thread_id="omt_inc", root_id="om_inc1", create_time="5000"),
            container_items=mid_items,
        )
        p2 = find_job_record(self.ctx.state_dir, "om_inc2")["prompt_text"]
        self.assertIn("中间消息14", p2)
        self.assertNotIn("中间消息00", p2)
        self.assertNotIn("先记一下问题", p2)
        carried_lines = [ln for ln in p2.splitlines() if ln.startswith("- 群成员 ")]
        self.assertLessEqual(len(carried_lines), group_context.MAX_MESSAGES)
        self.assertLessEqual(sum(len(ln) for ln in carried_lines), group_context.TOTAL)
        # Turn 3 with only one brand-new message carries strictly that message, not turn 2's messages again.
        turn3_items = [
            *mid_items,
            _container_item("om_new_only", "补充一条最新日志", OTHER, at=6000),
            _container_item("om_inc3", "@Covey 再看这条", MEMBER, at=7000),
        ]
        self._send(
            _group_event("om_inc3", "@Covey 再看这条", MEMBER, thread_id="omt_inc", root_id="om_inc1", create_time="7000"),
            container_items=turn3_items,
        )
        p3 = find_job_record(self.ctx.state_dir, "om_inc3")["prompt_text"]
        self.assertIn("补充一条最新日志", p3)
        self.assertNotIn("中间消息14", p3)


class MainModelQuietSkipAndCardHoldTests(unittest.TestCase):
    def _make_group_harness(self, root: Path, *, with_progress: bool = False, recall_ok: bool = True,
                            reply_text: str = "[无需回复] 同事已经答完", empty_cp_no_reply: bool = False):
        harness = FinalDeliveryHarness(root, card_update_ok=True, overflow=False)
        access = SimpleNamespace(
            active=lambda chat_id: chat_id == "oc_team01",
            group=lambda chat_id: {"chat_id": chat_id, "active": True, "external": False} if chat_id == "oc_team01" else {},
            proxy_chat=lambda _chat_id: False,
            spaces=spaces.DEFAULT,
            feishu_deliverable=lambda _chat_id="": True,
            owner_turn=lambda _chat_id, sender_id: sender_id == "owner",
        )
        harness.app.runtime.access = access
        harness.recalls: list[str] = []
        messenger = Messenger(lambda _msg: None)
        messenger.reply = harness.app.messenger.reply
        messenger.recall = lambda _profile, mid: (harness.recalls.append(mid), recall_ok)[1]
        harness.app.messenger = messenger
        harness.app.cards.messenger = messenger
        harness.app.cards.reveal_group_held = mock.Mock(return_value=False)

        job = make_reply_job("chat", root=root, with_progress=with_progress)
        job.chat_id = "oc_team01"
        job.topic_id = "a" * 64
        job.sender_id = "owner"
        job.user_text = "以后记住这个规律，哈哈好了"
        job.group_card_hold = not with_progress
        job.card_deferred = not with_progress
        job.group_listen = True
        if with_progress:
            job.progress = StreamingReply(card_id="card-1", message_id="om_card_1", sequence=1)
        topic_dir = harness.ctx.state_dir / "topics" / job.topic_id
        topic_dir.mkdir(parents=True, exist_ok=True)
        write_json(topic_dir / "topic.json", {
            "topic_id": job.topic_id,
            "chat_id": job.chat_id,
            "root_id": "om_root",
            "thread_id": "omt_q1",
            "workspace_name": "default",
            "workdir": str(root),
            "harness_id": "claude",
            "topic_number": 99,
        })
        job.history_path = topic_dir / "history.jsonl"
        harness.ctx = make_context(root, profile=None, state_dir=harness.ctx.state_dir)
        harness.ctx = harness.ctx.__class__(**{**vars(harness.ctx), "topic_id": job.topic_id, "history_path": job.history_path})
        harness.app.record_job_state = lambda ctx, j, status, status_message="", **fields: record_bridge_job_state(
            state_dir=ctx.state_dir, backend="claude", job=j, status=status, status_message=status_message,
            workspace_name="default", workdir=root, history_path=j.history_path, session_path=j.session_path,
            sessions_dir=j.sessions_dir, **fields,
        )

        def gen(ctx, j, _sid, _progress):
            if empty_cp_no_reply:
                write_json(Path(j.checkpoint_path), {"phase": "done", "no_reply": True, "requires_user": False})
                return RunResult(
                    "", "sid-1",
                    outcome=ExecutionOutcome(
                        "completed", "",
                        identity_confirmed=True, cleanup_confirmed=True, protection_confirmed=True,
                        resume_allowed=False,
                    ),
                )
            verified = VerifiedRootReply(
                backend="claude", run_id=j.bridge_run_id or "run-1", session_id="sid-1",
                boundary=("result",), message_ids=("m1",), text=reply_text,
            )
            outcome = ExecutionOutcome(
                "completed", "",
                identity_confirmed=True, cleanup_confirmed=True, protection_confirmed=True,
                resume_allowed=True, reply_fingerprint=verified.fingerprint,
            )
            return RunResult(reply_text, "sid-1", public_reply=verified, outcome=outcome)

        harness.app.runs.generate_reply_for_worker = gen
        return harness, job

    def test_group_card_hold_suppresses_timeout_and_step_flip_until_substantive_stream_or_question(self):
        with tempfile.TemporaryDirectory() as tmp:
            job = make_reply_job("chat", root=Path(tmp), with_progress=False)
            job.card_deferred = True
            job.card_after = 10
            job.group_card_hold = True
            job.timings = {"backend_requested": time.time() - 600}
            job.tool_trace = SimpleNamespace(steps=[{"id": "s1"}], children=[])
            self.assertFalse(cards_mod.held_due(job))

            cards_stub = SimpleNamespace(
                reveal_group_held=mock.Mock(return_value=True),
                trace_updates=lambda _j: SimpleNamespace(submit=lambda _k, fn: fn()),
                update_streaming_reply=mock.Mock(),
            )
            ctx = SimpleNamespace()
            interaction_mod._show_answer_snapshot(cards_stub, ctx, job, {"text": "[无需回复] 同事在聊天"})
            cards_stub.reveal_group_held.assert_not_called()

            interaction_mod._show_answer_snapshot(cards_stub, ctx, job, {"text": "我查了配置和日志，定位到根因如下："})
            cards_stub.reveal_group_held.assert_called_once_with(ctx, job, "reply")

    def test_main_model_quiet_skip_zero_trace_no_unread_no_memory_and_releases_slot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            harness, job = self._make_group_harness(root, with_progress=False)
            # Mark an earlier turn as already read so keep_seen keeps the topic read after quiet skip.
            upsert_job_record(
                harness.ctx.state_dir, "om_earlier", job_id=1, status="done", chat_id=job.chat_id,
                topic_id=job.topic_id, backend="claude", updated_at="2026-12-19T00:00:00Z",
                timings={"backend_requested": 1000.0, "delivered": 1005.0},
            )
            record_reads(harness.ctx.state_dir, {job.topic_id: 1005.0})
            self.assertEqual(group_reply.claim_unmentioned_slot(harness.ctx.state_dir, job.chat_id, "omt_q1"), "")
            self.assertEqual(group_reply.claim_unmentioned_slot(harness.ctx.state_dir, job.chat_id, "omt_q1"), "")
            self.assertEqual(group_reply.check_unmentioned_rate(harness.ctx.state_dir, job.chat_id, "omt_q1"), "thread_cooldown")

            harness.run(job)

            rec = find_job_record(harness.ctx.state_dir, job.message_id)
            self.assertEqual(rec["status"], "done")
            self.assertTrue(rec.get("delivery_ok"))
            self.assertTrue(rec.get("quiet_skip"))
            self.assertEqual(rec.get("quiet_skip_reason"), "同事已经答完")
            self.assertEqual(harness.sent, [])
            self.assertEqual(harness.card_events, [])
            harness.app.cards.reveal_group_held.assert_not_called()

            # History keeps quiet_skip flag and follow_up ignores quiet-skipped turns.
            hist_rows = [json.loads(line) for line in job.history_path.read_text(encoding="utf-8").splitlines()]
            self.assertTrue(hist_rows[-1].get("quiet_skip"))
            self.assertFalse(follow_up(SimpleNamespace(history_snapshot=hist_rows)))

            # Audit log records model-layer skip.
            log_rows = [json.loads(r) for r in (harness.ctx.state_dir / group_reply.GATE_LOG_FILE).read_text().splitlines()]
            self.assertEqual((log_rows[-1]["decision"], log_rows[-1]["via"]), ("skip", "model"))

            # Memory and knowledge collectors all refuse quiet-skipped turns.
            self.assertEqual(memory_learn.reason_to_skip(harness.app.runtime, harness.ctx, job, rec, {}), "quiet-skip")
            self.assertEqual(memory_collect.reason_to_ignore(harness.app.runtime, harness.ctx, job, rec), "quiet-skip")
            self.assertEqual(knowledge_collect.reason_to_ignore(harness.app.runtime, harness.ctx, job, rec), "quiet-skip")
            memory_observe.observe(harness.ctx, job, None)
            self.assertFalse(find_job_record(harness.ctx.state_dir, job.message_id).get("memory_observed", False))

            # Bridge after_job keeps topic seen (no unread badge) and releases unmentioned rate slot.
            gateway = SimpleNamespace(runtime=SimpleNamespace(in_runner=False, access=harness.app.runtime.access, log=lambda _: None))
            with (
                mock.patch.object(detached, "settle_plain_turn"),
                mock.patch.object(detached.owner_send, "collect"),
                mock.patch.object(detached.member_asks, "collect"),
                mock.patch.object(detached.butler_asks, "collect"),
                mock.patch.object(detached.butler_asks, "answered"),
                mock.patch.object(detached.member_asks, "answered"),
                mock.patch.object(detached, "collab_after"),
                mock.patch.object(detached.scheduler_failover, "after_turn"),
                mock.patch.object(detached.worker_failover, "after_turn"),
                mock.patch.object(detached.butler_relay, "after_runner"),
                mock.patch.object(detached.path_notes, "collect") as path_mock,
                mock.patch.object(detached, "promote_after") as promote_mock,
            ):
                detached.after_job(gateway, harness.app, job, harness.ctx)
            path_mock.assert_not_called()
            promote_mock.assert_not_called()
            self.assertGreater(read_seen(harness.ctx.state_dir).get(job.topic_id, 0.0), 1005.0)
            self.assertEqual(group_reply.check_unmentioned_rate(harness.ctx.state_dir, job.chat_id, "omt_q1"), "")

    def test_quiet_skip_with_existing_card_recalls_or_grey_finishes(self):
        with tempfile.TemporaryDirectory() as tmp:
            harness, job = self._make_group_harness(Path(tmp), with_progress=True, recall_ok=True)
            harness.run(job)
            self.assertEqual(harness.recalls, ["om_card_1"])
            self.assertEqual(harness.sent, [])
            self.assertTrue(job.progress.disabled)

        with tempfile.TemporaryDirectory() as tmp:
            harness, job = self._make_group_harness(Path(tmp), with_progress=True, recall_ok=False)
            harness.run(job)
            self.assertEqual(harness.recalls, ["om_card_1"])
            self.assertEqual(harness.sent, [])
            self.assertTrue(any("已查看，无需回复" in body for body in harness.card_updates))
            self.assertTrue(any(kind == "outcome" and "已查看，无需回复" in val for kind, val in harness.card_events))

    def test_checkpoint_no_reply_without_public_reply_still_settles_quiet_skip(self):
        with tempfile.TemporaryDirectory() as tmp:
            harness, job = self._make_group_harness(Path(tmp), with_progress=False, empty_cp_no_reply=True)
            harness.run(job)
            rec = find_job_record(harness.ctx.state_dir, job.message_id)
            self.assertEqual(rec["status"], "done")
            self.assertTrue(rec.get("quiet_skip"))
            self.assertEqual(harness.sent, [])

    def test_private_dm_is_never_silenced_by_group_no_reply_mark(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            harness, job = self._make_group_harness(root, with_progress=False, reply_text="[无需回复] 这个标记用来演示")
            job.chat_id = "oc_private_dm"
            job.group_card_hold = False
            job.card_deferred = False
            job.group_listen = False
            harness.run(job)
            rec = find_job_record(harness.ctx.state_dir, job.message_id)
            self.assertEqual(rec["status"], "done")
            self.assertFalse(rec.get("quiet_skip", False))
            self.assertEqual(len(harness.sent), 1)

    def test_runs_skips_ask_from_reply_when_group_turn_outputs_no_reply(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cp_path = root / "cp.json"
            write_json(cp_path, {"phase": "done", "requires_user": False})
            runs_obj = runs_mod.Runs.__new__(runs_mod.Runs)
            runs_obj.runtime = SimpleNamespace(
                access=SimpleNamespace(
                    active=lambda chat_id: chat_id == "oc_team01",
                    group=lambda _c: {},
                    proxy_chat=lambda _c: False,
                    spaces=spaces.DEFAULT,
                ),
                log=lambda _m: None,
            )
            runs_obj.questions = SimpleNamespace(has_open_native_questions=lambda _c, _j: False)
            ctx = make_context(root, profile=None, state_dir=root)
            job = BridgeReplyJob(
                job_id=5, user_text="hi", chat_id="oc_team01", message_id="om_q",
                timeout=60, topic_id="t" * 64, checkpoint_path=str(cp_path),
            )
            result = RunResult(
                "[无需回复] 群友说你定了再做，不用机器人插嘴",
                "sid-1",
                outcome=ExecutionOutcome(
                    "completed", "",
                    identity_confirmed=True, cleanup_confirmed=True, protection_confirmed=True,
                    resume_allowed=True,
                ),
            )
            runs_obj._leave_checkpoint_question(ctx, job, result)
            self.assertFalse(read_json(cp_path).get("requires_user", False))


if __name__ == "__main__":
    unittest.main()
