"""Regression tests for question-card speedup: Feishu multi-question recommend-all, strict tier-1 high-risk &
owner_asked exclusion, web_pairing must_owner projection, and owner_ledger waiting_keys sync."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import make_context, quiet
from support.world import harness_app
from covey.app import answers
from covey.app.card_actions import ACTIONS
from covey.app.web import web_collect, web_pairing, web_sync
from covey.backends.claude.bridge import CLAUDE_SPEC
from covey.cards import question_cards
from covey.core import triage


def _walk_buttons(node):
    if isinstance(node, dict):
        if node.get("tag") == "button":
            yield node
        for value in node.values():
            yield from _walk_buttons(value)
    elif isinstance(node, list):
        for item in node:
            yield from _walk_buttons(item)


def _button_kinds(card):
    out = []
    for btn in _walk_buttons(card):
        for behavior in btn.get("behaviors") or ():
            val = behavior.get("value")
            if isinstance(val, dict) and val.get("kind"):
                out.append(val["kind"])
    return out


def _safe_multi_record(**overrides):
    base = {
        "token": "0123456789abcdef",
        "status": "pending",
        "topic_id": "topic-speed",
        "chat_id": "oc_owner",
        "job_id": 101,
        "blocking": True,
        "created_at": 1700000000,
        "questions": [
            {
                "id": "q1",
                "kind": "other",
                "header": "格式",
                "question": "报告输出成什么格式？",
                "options": [
                    {"label": "Markdown 表格（推荐）", "description": "不选的话手机端可读性差"},
                    {"label": "纯文本列表", "description": ""},
                ],
            },
            {
                "id": "q2",
                "kind": "other",
                "header": "字段",
                "question": "附带哪些统计列？",
                "multiple": True,
                "options": [
                    {"label": "耗时（推荐）", "description": ""},
                    {"label": "缓存命中（推荐）", "description": ""},
                    {"label": "原始日志行数", "description": ""},
                ],
            },
        ],
    }
    base.update(overrides)
    return base


class QuestionRecommendAllCardTest(unittest.TestCase):
    def test_safe_multi_question_card_shows_recommend_all_button_even_on_first_page(self):
        record = _safe_multi_record()
        card = question_cards.question_card(record)
        self.assertIn(question_cards.RECOMMEND_ALL_KIND, _button_kinds(card))
        rec_btns = [b for b in _walk_buttons(card)
                    if (b.get("text") or {}).get("content") == question_cards.RECOMMEND_ALL_LABEL]
        self.assertEqual(len(rec_btns), 1)
        self.assertEqual((rec_btns[0].get("type"), rec_btns[0].get("width"), rec_btns[0].get("form_action_type")),
                         ("default", "fill", "submit"))
        # 超过 4 题分页卡：首页也直接给出“全部按推荐提交”
        paged = _safe_multi_record(questions=[
            {"id": f"q{i}", "kind": "other", "question": f"第 {i + 1} 题？",
             "options": [{"label": "A（推荐）"}, {"label": "B"}]}
            for i in range(6)
        ])
        paged_card = question_cards.question_card(paged)
        self.assertIn(question_cards.RECOMMEND_ALL_KIND, _button_kinds(paged_card))

    def test_tier1_high_risk_owner_asked_approval_and_secret_strictly_excluded(self):
        cases = [
            ("deploy", {"id": "q2", "kind": "deploy", "question": "继续发布吗？",
                        "options": [{"label": "发布（推荐）"}, {"label": "暂缓"}]}),
            ("delete", {"id": "q2", "kind": "delete", "question": "清理旧目录吗？",
                        "options": [{"label": "清理（推荐）"}, {"label": "保留"}]}),
            ("spend", {"id": "q2", "kind": "spend", "question": "升级付费档位吗？",
                       "options": [{"label": "升级（推荐）"}, {"label": "不升"}]}),
            ("send", {"id": "q2", "kind": "send", "question": "发给群里所有人吗？",
                      "options": [{"label": "发送（推荐）"}, {"label": "只留本地"}]}),
            ("occupy", {"id": "q2", "kind": "occupy", "question": "开 8 卡跑通宵吗？",
                        "options": [{"label": "开始（推荐）"}, {"label": "先不跑"}]}),
            ("owner_asked", {"id": "q2", "kind": "owner_asked", "question": "按你前面交代的先定方案？",
                             "options": [{"label": "方案 A（推荐）"}, {"label": "方案 B"}]}),
            ("implicit_deploy_text", {"id": "q2", "kind": "other", "question": "改完后直接部署上线吗？",
                                      "options": [{"label": "直接部署上线（推荐）"}, {"label": "只停分支"}]}),
            ("grants_approval_opt", {"id": "q2", "kind": "other", "question": "放行该命令吗？",
                                     "options": [{"label": "放行（推荐）", "grants_approval": True}, {"label": "拒绝"}]}),
            ("grants_approval_key_false", {"id": "q2", "kind": "other", "question": "普通题？",
                                           "options": [{"label": "A（推荐）", "grants_approval": False}, {"label": "B"}]}),
            ("approval_meta", {"id": "q2", "kind": "other", "approval": {"scope": "prod"}, "question": "确认？",
                               "options": [{"label": "是（推荐）"}, {"label": "否"}]}),
            ("is_secret", {"id": "q2", "kind": "other", "isSecret": True, "question": "输入口令？",
                           "options": [{"label": "默认（推荐）"}, {"label": "手输"}]}),
        ]
        for label, blocked_q in cases:
            with self.subTest(case=label):
                record = _safe_multi_record(questions=[_safe_multi_record()["questions"][0], blocked_q])
                self.assertFalse(question_cards.recommend_all_offered(record))
                card = question_cards.question_card(record)
                self.assertNotIn(question_cards.RECOMMEND_ALL_KIND, _button_kinds(card))
                with self.assertRaises(ValueError):
                    answers.recommend_all_fields(record)

    def test_single_missing_ambiguous_triage_and_extra_questions_guards(self):
        # 单题不显示
        single = _safe_multi_record(questions=[_safe_multi_record()["questions"][0]])
        self.assertFalse(question_cards.recommend_all_offered(single))
        # 单题 + extra_questions 经 with_dedup 后共 2 题，仍不得误判为多题卡
        single_with_extra = {
            **single,
            "extra_questions": [
                {"id": "extra_1", "question": "以后这类还要问你吗？",
                 "options": [{"label": "照样问（推荐）"}, {"label": "不用问"}]},
            ],
        }
        self.assertFalse(question_cards.recommend_all_offered(question_cards.with_dedup(single_with_extra)))
        # 有一题无推荐项或自由题或单选双推荐：禁止
        no_rec = _safe_multi_record(questions=[
            _safe_multi_record()["questions"][0],
            {"id": "q2", "kind": "other", "question": "选色？", "options": [{"label": "深"}, {"label": "浅"}]},
        ])
        self.assertFalse(question_cards.recommend_all_offered(no_rec))
        free_q = _safe_multi_record(questions=[
            _safe_multi_record()["questions"][0],
            {"id": "q2", "kind": "other", "question": "写标题？", "options": []},
        ])
        self.assertFalse(question_cards.recommend_all_offered(free_q))
        double_rec = _safe_multi_record(questions=[
            _safe_multi_record()["questions"][0],
            {"id": "q2", "kind": "other", "question": "选一个？",
             "options": [{"label": "A（推荐）"}, {"label": "B（推荐）"}]},
        ])
        self.assertFalse(question_cards.recommend_all_offered(double_rec))
        # 负责人分诊中：禁止
        held = _safe_multi_record(triage={"state": triage.HELD})
        self.assertFalse(question_cards.recommend_all_offered(held))

    def test_recommend_all_fields_preserves_supplement_and_ignores_extra_questions(self):
        record = _safe_multi_record(extra_questions=[
            {"id": "extra_1", "question": "以后还问吗？",
             "options": [{"label": "照样问（推荐）"}, {"label": "自动按推荐"}]},
        ])
        fields = answers.recommend_all_fields(record, {"supplement": "顺便补一行汇总"})
        self.assertEqual(fields, {
            "option_0": "0",
            "option_1": ["0", "1"],
            "supplement": "顺便补一行汇总",
        })
        self.assertNotIn("option_2", fields)
        parsed = answers.form_answers(record["questions"], fields)
        self.assertEqual(parsed["q1"]["answers"], ["Markdown 表格（推荐）"])
        self.assertEqual(parsed["q2"]["answers"], ["耗时（推荐）", "缓存命中（推荐）"])

    def test_recommend_all_preserves_manual_picks_typed_skips_and_paged_form_fields(self):
        # 飞书“全部按推荐提交”必须保留用户已手选、手写或勾选跳过的题，只给未答题填推荐项。
        record = _safe_multi_record(questions=[
            *_safe_multi_record()["questions"],
            {
                "id": "q3",
                "kind": "other",
                "header": "排序",
                "question": "按什么排序？",
                "options": [{"label": "时间倒序（推荐）"}, {"label": "耗时倒序"}],
            },
        ])
        fields = answers.recommend_all_fields(record, {
            "option_0": "1",
            "answer_1": "只要总耗时",
            "supplement": "前两题按我改的来",
        })
        self.assertEqual(fields, {
            "option_0": "1",
            "answer_1": "只要总耗时",
            "option_2": "0",
            "supplement": "前两题按我改的来",
        })
        parsed = answers.form_answers(record["questions"], fields)
        self.assertEqual(parsed["q1"]["answers"], ["纯文本列表"])
        self.assertEqual(parsed["q2"]["answers"], ["只要总耗时"])
        self.assertEqual(parsed["q3"]["answers"], ["时间倒序（推荐）"])

        skipped_fields = answers.recommend_all_fields(record, {"skip_0": True})
        self.assertEqual(skipped_fields, {"skip_0": True, "option_1": ["0", "1"], "option_2": "0"})
        parsed_skip = answers.form_answers(record["questions"], skipped_fields)
        self.assertEqual(parsed_skip["q1"]["answers"], [answers.SKIPPED])

        # 分页问题卡在第二页点“全部按推荐提交”：必须合并前面页存在 form_fields 里的手选/手写项
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            paged = _safe_multi_record(
                questions=[
                    {"id": f"q{i}", "kind": "other", "question": f"第 {i + 1} 题？",
                     "options": [{"label": "A（推荐）"}, {"label": "B"}]}
                    for i in range(6)
                ],
                form_page=1,
                form_fields={"option_0": "1", "answer_1": "第一页手写"},
            )
            qpath = state / "questions" / f"{paged['token']}.json"
            qpath.parent.mkdir(parents=True, exist_ok=True)
            qpath.write_text(json.dumps(paged, ensure_ascii=False), encoding="utf-8")
            app = harness_app(CLAUDE_SPEC, mock.Mock(), mock.Mock())
            quiet(app)
            ctx = make_context(state, topic_id=paged["topic_id"], state_dir=state)
            event = {
                "chat_id": "oc_owner",
                "event_id": "ev_rec_paged",
                "message_id": "om_card_paged",
                "operator_id": "ou_owner",
                "action_value": json.dumps({
                    "kind": question_cards.RECOMMEND_ALL_KIND,
                    "topic_id": paged["topic_id"],
                    "token": paged["token"],
                }),
                "form_value": {"option_4": "1"},
            }
            with mock.patch.object(app.runtime.access, "is_owner", return_value=True), \
                    mock.patch.object(app.questions, "submit_answer") as submit_mock:
                app.interaction.interaction_action(ctx, event)
            submit_mock.assert_called_once()
            sent_fields = submit_mock.call_args[0][3]
            self.assertEqual(sent_fields, {
                "option_0": "1",
                "answer_1": "第一页手写",
                "option_2": "0",
                "option_3": "0",
                "option_4": "1",
                "option_5": "0",
            })

    def test_recommend_all_refusal_avoids_privacy_denylist_wording(self):
        record = _safe_multi_record(questions=[
            _safe_multi_record()["questions"][0],
            {"id": "q2", "kind": "owner_asked", "question": "按你前面定的来？",
             "options": [{"label": "甲（推荐）"}, {"label": "乙"}]},
        ])
        reason = question_cards.recommend_all_refusal(record)
        self.assertEqual(reason, "这组题里有需要你本人确认的，不能按推荐提交，请逐题选择或回复")
        self.assertNotIn("题" + "包", reason)

    def test_interaction_action_recommend_all_submits_owner_answer(self):
        self.assertIn(question_cards.RECOMMEND_ALL_KIND, ACTIONS)
        self.assertTrue(ACTIONS[question_cards.RECOMMEND_ALL_KIND].bot_only)
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            record = _safe_multi_record()
            qpath = state / "questions" / f"{record['token']}.json"
            qpath.parent.mkdir(parents=True, exist_ok=True)
            qpath.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
            app = harness_app(CLAUDE_SPEC, mock.Mock(), mock.Mock())
            quiet(app)
            ctx = make_context(state, topic_id=record["topic_id"], state_dir=state)
            event = {
                "chat_id": "oc_owner",
                "event_id": "ev_rec_1",
                "message_id": "om_card_1",
                "operator_id": "ou_owner",
                "action_value": json.dumps({
                    "kind": question_cards.RECOMMEND_ALL_KIND,
                    "topic_id": record["topic_id"],
                    "token": record["token"],
                }),
                "form_value": {"supplement": "按推荐来"},
            }
            with mock.patch.object(app.runtime.access, "is_owner", return_value=True), \
                    mock.patch.object(app.questions, "submit_answer") as submit_mock:
                app.interaction.interaction_action(ctx, event)
            submit_mock.assert_called_once()
            args, kwargs = submit_mock.call_args
            self.assertEqual(args[3], {"option_0": "0", "option_1": ["0", "1"], "supplement": "按推荐来"})
            self.assertEqual(kwargs["by"].party, "owner")
            self.assertEqual(kwargs["by"].channel, answers.CARD)


class WebPairingAndLedgerSyncTest(unittest.TestCase):
    def test_web_pairing_question_emits_must_owner_per_item(self):
        row = _safe_multi_record(
            question_message_id="om_q1",
            questions=[
                {"id": "q1", "kind": "other", "question": "输出格式？",
                 "options": [{"label": "表格（推荐）"}, {"label": "列表"}]},
                {"id": "q2", "kind": "deploy", "question": "现在发布吗？",
                 "options": [{"label": "发布（推荐）"}, {"label": "暂缓"}]},
                {"id": "q3", "kind": "owner_asked", "question": "由你拍板命名？",
                 "options": [{"label": "短名（推荐）"}, {"label": "全名"}]},
                {"id": "q4", "kind": "other", "question": "普通确认",
                 "options": [{"label": "允许（推荐）", "grants_approval": True}, {"label": "拒绝"}]},
            ],
        )
        view = web_pairing.question(row, "topic-speed", 1)
        self.assertIsNotNone(view)
        self.assertEqual([item["must_owner"] for item in view["questions"]], [False, True, True, True])

    def test_web_collect_read_board_carries_owner_ledger_waiting_keys(self):
        shared = web_collect.Shared()
        collector = web_collect.Collector(SimpleNamespace(), shared=shared)
        fake_asks = SimpleNamespace(
            waiting=("topic-newest", "topic-older"),
            stopped=(),
            stuck=(),
            counts=lambda: {"waiting": 2, "stopped": 0, "stuck": 0},
        )
        with mock.patch("covey.app.web.web_collect.board_read.read", return_value=SimpleNamespace(cells={})), \
                mock.patch("covey.app.web.web_collect.pins.laid", return_value=False), \
                mock.patch("covey.app.web.web_collect.pins.PinnedTopics") as pinned_cls, \
                mock.patch.object(collector, "asked", return_value=fake_asks), \
                mock.patch.object(collector, "outside_waiting_keys", return_value=["topic-outside"]), \
                mock.patch.object(collector, "read_group_boards"):
            pinned = pinned_cls.return_value
            pinned.unseen = {}
            pinned.behind = []
            pinned.rows = []
            pinned.dismissed = {}
            collector.read_board(Path("/tmp/nonexistent-state"), "oc_owner", 1700000000.0)
        self.assertEqual(collector.asks["waiting"], 3)
        self.assertEqual(collector.asks["waiting_keys"], ["topic-newest", "topic-older", "topic-outside"])

    def test_web_sync_push_asks_merges_group_waiting_keys_in_order(self):
        sync = object.__new__(web_sync.WebSync)
        sync.sent = {}
        sync.asks_tried = ""
        sync.asks_failed = 0
        sync.sent_changed = False
        sync.backlog_lock = mock.MagicMock()
        sync.ver_clock = SimpleNamespace(next=lambda: 7)
        sync.runtime = SimpleNamespace(log=lambda *_: None)
        posted = []
        sync.upsert = lambda payload: posted.append(payload)
        sync.mark_sent = lambda items: None
        collector = SimpleNamespace(
            asks={"waiting": 2, "stopped": 0, "stuck": 0, "waiting_keys": ["t-priv-1", "t-shared"]},
            group_asks={"waiting": 2, "stopped": 0, "stuck": 0, "waiting_keys": ["t-shared", "t-group-1"]},
        )
        self.assertEqual(sync.push_asks(collector), 1)
        self.assertEqual(len(posted), 1)
        data = posted[0]["items"][0]["data"]
        self.assertEqual(data["waiting_keys"], ["t-priv-1", "t-shared", "t-group-1"])
        self.assertEqual(data["groups"], {"waiting": 2, "stopped": 0, "stuck": 0})


if __name__ == "__main__":
    unittest.main()
