"""Tests for covey.app.turns.reply_polish and TurnDelivery outbound plain-language polishing."""
from __future__ import annotations

import json
import tempfile
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app import artifact_policy, assist
from covey.app.artifacts import write_result_file
from covey.app.butler import butler_handoff, butler_relay
from covey.app.butler.track_judge import Failed
from covey.app.turns import reply_polish, saved_send
from covey.app.turns.turn_delivery import TurnDelivery
from covey.app.turns.turn_settle import TurnResult
from covey.core import butler, checkpoint, projects, turn_source
from covey.core.harness import BridgeContext
from covey.core.jobs import BridgeReplyJob, find_job_record, job_key, record_bridge_job_state
from covey.core.result import ExecutionOutcome, VerifiedRootReply
from covey.core.saved_results import display_saved_reply, saved_delivery_key
from covey.core.state import write_json


def _dense_reply(extra_padding: int = 0) -> str:
    filler = "\n".join(f"- 第 {i} 条补充排查背景，交代数据来源与对比范围，方便继续追踪。" for i in range(1, 32))
    body = (
        "结论：本轮完成主干对比，整体通过率从 55.6% 提升到 60.0%（净增 +4.4 pp），"
        "核心对照批通过 14/18，提交 ea0e3433，代表题 case027、case036。\n\n"
        "| 维度 | 方案一 | 方案二 | 方案三 | 方案四 | 方向 |\n"
        "| --- | --- | --- | --- | --- | --- |\n"
        "| 指标 | 这格塞入超长说明文字用来触发宽表与长单元格分诊检测 | 55.6% | 60.0% | 14/18 | 高好 |\n\n"
        "这一轮先把现网日志落盘并对齐口径，压测期间 0 报错且 0 误杀，全程不走兜底。\n\n"
        + ("这是一段超过一百五十个字符的连续长段落用于模拟深度排障后一口气把背景和推理塞成整面文字墙导致手机端难以阅读的情况。" * 3)
        + "\n\n"
        + filler
    )
    if extra_padding > 0:
        body += "\n\n" + ("附表细账记录行内容。" * extra_padding)
    return body


def _clean_polished() -> str:
    return (
        "**结论：这次改动把通过率从 55.6% 提到了 60.0%（涨了 4.4 个百分点），核心对照批通过 14/18。**\n\n"
        "- 改动在提交 `ea0e3433` 里，压测没有报错也没有误杀。\n"
        "- 代表题里，case027（仿真缺行人）和 case036（配置缺失）都已经核对清楚。\n\n"
        "### 核心方案对比（共 18 题，高好）\n\n"
        "| 方案 | 通过率 | 对照批 |\n"
        "| --- | --- | --- |\n"
        "| 方案一 | 55.6% | 基线 |\n"
        "| 方案二 | 60.0% | 14/18 |\n"
    )


def _envelope(text: str) -> str:
    return json.dumps({"type": "result", "is_error": False, "result": text}, ensure_ascii=False)


def _route_ready() -> assist.Route:
    return assist.Route(first=assist.Choice(name="agy", follow="gemini-4-neon"))


class ExtractOwnerRequestTest(unittest.TestCase):
    def test_strips_verbose_lead_handoff_and_keeps_owner_quote(self):
        handoff_text = (
            f"{butler_handoff.NOTE} 你在话题 T99「排查」，负责人交给你直接做事。\n\n"
            "任务说明（负责人整理）：\n"
            "请跑 6 步闭环做 5-6 维大招对比表并精确落责，把类型 A/B/C/D 全部展开……\n\n"
            "负责人派活时用户在场，下面附上他这一轮的原话（引用）供参考。\n"
            "用户原话（22:40）：\n"
            "> 为什么这批题通过率掉得这么厉害？用大白话讲清原因。\n"
        )
        job = BridgeReplyJob(job_id=1, user_text=handoff_text, chat_id="oc_chat", message_id="main-1", timeout=60)
        extracted = reply_polish.extract_owner_request(job)
        self.assertIn("为什么这批题通过率掉得这么厉害", extracted)
        self.assertNotIn("6 步闭环", extracted)
        self.assertNotIn("5-6 维大招对比表", extracted)

    def test_prefers_asked_text_and_bounds_length(self):
        job = BridgeReplyJob(job_id=2, user_text="raw", chat_id="oc_chat", message_id="om_1", timeout=60)
        job.asked_text = "用户真实追问：" + ("细节" * 500)
        extracted = reply_polish.extract_owner_request(job)
        self.assertTrue(extracted.startswith("用户真实追问："))
        self.assertLessEqual(len(extracted), reply_polish.OWNER_REQUEST_MAX_CHARS + 20)


class PolishTextTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name)
        self.logs: list[str] = []
        self.topics = SimpleNamespace(apps={}, runtime=SimpleNamespace(state_dir=self.state, log=self.logs.append))

    def tearDown(self):
        self.tmp.cleanup()

    def test_skips_short_code_error_and_disabled_assist_with_zero_calls(self):
        with mock.patch("covey.app.assist.ask") as ask_mock, mock.patch("covey.app.assist.route") as route_mock:
            short = reply_polish.polish_text("结论：改好了。", owner_request="好了吗", topics=self.topics,
                                             state_dir=self.state, log=self.logs.append)
            self.assertFalse(short.applied)
            self.assertEqual(short.reason, "skipped:short")

            code_reply = "代码：\n```python\n" + ("x = 1\n" * 240) + "```"
            code = reply_polish.polish_text(code_reply, owner_request="给代码", topics=self.topics,
                                            state_dir=self.state, log=self.logs.append)
            self.assertFalse(code.applied)
            self.assertEqual(code.reason, "skipped:code_or_diff")

            err_reply = "⚠️ 任务失败：Traceback (most recent call last):\n" + ("  File 'a.py', line 1\n" * 80)
            err = reply_polish.polish_text(err_reply, owner_request="查错", topics=self.topics,
                                           state_dir=self.state, log=self.logs.append)
            self.assertFalse(err.applied)
            self.assertEqual(err.reason, "skipped:error_fallback")

            route_mock.assert_not_called()
            ask_mock.assert_not_called()

        with mock.patch("covey.app.assist.route", return_value=assist.Route(mode=assist.NONE, why="none")), \
                mock.patch("covey.app.assist.ask") as ask_mock:
            disabled = reply_polish.polish_text(_dense_reply(), owner_request="分析一下", topics=self.topics,
                                                state_dir=self.state, log=self.logs.append)
            self.assertFalse(disabled.applied)
            self.assertEqual(disabled.reason, "assist:none")
            ask_mock.assert_not_called()

    def test_timeout_and_fact_distortion_revert_to_raw_reply(self):
        raw = _dense_reply()
        with mock.patch("covey.app.assist.route", return_value=_route_ready()), \
                mock.patch("covey.app.assist.ask", side_effect=Failed("timeout")):
            out = reply_polish.polish_text(raw, owner_request="讲清楚", topics=self.topics,
                                           state_dir=self.state, log=self.logs.append)
            self.assertFalse(out.applied)
            self.assertEqual(out.text, raw)
            self.assertEqual(out.reason, "assist:timeout")
            self.assertTrue(any("reason=assist:timeout" in line for line in self.logs))

        bad_cand = _clean_polished().replace("55.6%", "58.9%")
        with mock.patch("covey.app.assist.route", return_value=_route_ready()), \
                mock.patch("covey.app.assist.ask", return_value=_envelope(bad_cand)) as ask_mock:
            out = reply_polish.polish_text(raw, owner_request="讲清楚", topics=self.topics,
                                           state_dir=self.state, log=self.logs.append)
            self.assertFalse(out.applied)
            self.assertEqual(out.text, raw)
            self.assertEqual(out.reason, "fact_check:mutated_numbers")
            self.assertEqual(ask_mock.call_count, 2)
            self.assertTrue(any("reply polish retry reason=mutated_numbers" in line for line in self.logs))
            self.assertTrue(any("reply polish reverted reason=mutated_numbers after_retry=1" in line for line in self.logs))

    def test_a_count_changed_at_the_end_or_a_link_sent_elsewhere_reverts_to_the_draft(self):
        """The digest that changes 队列积压 326 条 into 923 条 at its end, or keeps 查看报告 with another address, is sent back
        once with what it got wrong, then the draft goes out as it is; the faithful one is taken."""
        raw = _dense_reply() + "\n队列积压 326 条。\n[查看报告](https://example.org/old)"
        for wrong, reason, named in (("队列积压 923 条。", "mutated_quantities", "923 个"),
                                     ("[查看报告](https://example.org/elsewhere)", "mutated_links", "example.org/elsewhere")):
            calls: list[str] = []

            def fake_ask(_f, _s, data, **_kw):
                calls.append(data)
                return _envelope(_clean_polished() + "\n" + wrong)

            with self.subTest(reason=reason), mock.patch("covey.app.assist.route", return_value=_route_ready()), \
                    mock.patch("covey.app.assist.ask", side_effect=fake_ask):
                out = reply_polish.polish_text(raw, owner_request="请汇总", topics=self.topics,
                                               state_dir=self.state, log=self.logs.append)
                self.assertFalse(out.applied)
                self.assertEqual(out.text, raw)
                self.assertEqual(out.reason, f"fact_check:{reason}")
                self.assertEqual(len(calls), 2)
                self.assertIn(named, calls[1])
                self.assertTrue(any(f"reply polish reverted reason={reason} after_retry=1" in line for line in self.logs))

        kept = _clean_polished() + "\n队列积压 326 条，[查看报告](https://example.org/old)。"
        with mock.patch("covey.app.assist.route", return_value=_route_ready()), \
                mock.patch("covey.app.assist.ask", return_value=_envelope(kept)):
            out = reply_polish.polish_text(raw, owner_request="请汇总", topics=self.topics,
                                           state_dir=self.state, log=self.logs.append)
        self.assertTrue(out.applied)
        self.assertEqual(out.text, kept)

    def test_a_link_moved_after_its_parentheses_or_swapped_references_revert_to_the_draft(self):
        """A link whose path changes after ``(v1)`` and two references swapped are each sent back once, then the draft goes out
        as it is; the same links kept are taken."""
        links = "[报告](https://example.org/wiki/A(v1)/old)\n[甲][a] [乙][b]\n\n[a]: https://example.org/a\n[b]: https://example.org/b"
        raw = _dense_reply() + "\n" + links
        for wrong in (links.replace("/old)", "/new)"), links.replace("[甲][a] [乙][b]", "[甲][b] [乙][a]")):
            with self.subTest(wrong=wrong), mock.patch("covey.app.assist.route", return_value=_route_ready()), \
                    mock.patch("covey.app.assist.ask", return_value=_envelope(_clean_polished() + "\n" + wrong)) as ask:
                out = reply_polish.polish_text(raw, owner_request="请汇总", topics=self.topics,
                                               state_dir=self.state, log=self.logs.append)
                self.assertEqual((out.applied, out.text, out.reason, ask.call_count), (False, raw, "fact_check:mutated_links", 2))
        with mock.patch("covey.app.assist.route", return_value=_route_ready()), \
                mock.patch("covey.app.assist.ask", return_value=_envelope(_clean_polished() + "\n" + links)):
            out = reply_polish.polish_text(raw, owner_request="请汇总", topics=self.topics, state_dir=self.state,
                                           log=self.logs.append)
        self.assertTrue(out.applied)

    def test_a_quantity_turned_round_or_a_link_tail_changed_is_never_taken_first(self):
        """A digest that says the draft's +437 秒 as 减少了 437 秒, its -2013 行 as 删除后新增 2013 行, or adds a Chinese tail to an
        explicit link is sent back once, then the draft goes out as it is; the same said the draft's way is taken."""
        said = "延迟 +437 秒，改动 -2013 行，详见[周报](https://example.org/周报)。"
        raw = _dense_reply() + "\n" + said
        for wrong in ("延迟减少了 437 秒，删除后新增 2013 行，详见[周报](https://example.org/周报)。",
                      "延迟增加了 437 秒，删 2013 行，详见[周报](https://example.org/周报草稿)。"):
            with self.subTest(wrong=wrong), mock.patch("covey.app.assist.route", return_value=_route_ready()), \
                    mock.patch("covey.app.assist.ask", return_value=_envelope(_clean_polished() + "\n" + wrong)) as ask:
                out = reply_polish.polish_text(raw, owner_request="请汇总", topics=self.topics,
                                               state_dir=self.state, log=self.logs.append)
                self.assertEqual((out.applied, out.text, ask.call_count), (False, raw, 2))
                self.assertIn(out.reason, ("fact_check:mutated_quantities", "fact_check:mutated_links"))
        right = "延迟增加了 437 秒，删 2013 行，详见[周报](https://example.org/周报)。"
        with mock.patch("covey.app.assist.route", return_value=_route_ready()), \
                mock.patch("covey.app.assist.ask", return_value=_envelope(_clean_polished() + "\n" + right)) as ask:
            out = reply_polish.polish_text(raw, owner_request="请汇总", topics=self.topics, state_dir=self.state,
                                           log=self.logs.append)
        self.assertEqual((out.applied, ask.call_count), (True, 1))

    def test_code_named_links_swapped_or_a_count_in_words_turned_round_is_never_taken_first(self):
        """[`a.py`] and [`b.py`] swapping their targets, or the draft's 新增三条 said 删除 3 条, is sent back once, then the
        draft goes out as it is: code in a link's words is its words, a count in words keeps its way."""
        said = "新增三条规则，改动见 [`a.py`](https://example.org/a.py) 与 [`b.py`](https://example.org/b.py)。"
        raw = _dense_reply() + "\n" + said
        for wrong in ("新增三条规则，改动见 [`a.py`](https://example.org/b.py) 与 [`b.py`](https://example.org/a.py)。",
                      "删除 3 条规则，改动见 [`a.py`](https://example.org/a.py) 与 [`b.py`](https://example.org/b.py)。"):
            with self.subTest(wrong=wrong), mock.patch("covey.app.assist.route", return_value=_route_ready()), \
                    mock.patch("covey.app.assist.ask", return_value=_envelope(_clean_polished() + "\n" + wrong)) as ask:
                out = reply_polish.polish_text(raw, owner_request="请汇总", topics=self.topics,
                                               state_dir=self.state, log=self.logs.append)
                self.assertEqual((out.applied, out.text, ask.call_count), (False, raw, 2))
                self.assertIn(out.reason, ("fact_check:mutated_quantities", "fact_check:mutated_links"))

    def test_a_measures_minus_a_count_said_with_about_or_bold_link_words_swapped_are_never_taken_first(self):
        """The draft's P99 -45ms said +45ms, its 删了大约 3 条 said 新增了 3 条, its 新增两条 said 删除两条, or [`a.py`] and
        [`b.py`] swapping their targets in bold, is sent back once, then the draft goes out as it is."""
        said = ("延迟 P99 -45ms，删了大约 3 条旧规则，新增两条检查，改动见 [`a.py`](https://example.org/a.py) 与 "
                "[`b.py`](https://example.org/b.py)。")
        raw = _dense_reply() + "\n" + said
        for old, new in (("P99 -45ms", "P99 +45ms"), ("删了大约 3 条", "新增了 3 条"), ("新增两条", "删除两条"),
                         ("[`a.py`](https://example.org/a.py) 与 [`b.py`](https://example.org/b.py)",
                          "[**a.py**](https://example.org/b.py) 与 [**b.py**](https://example.org/a.py)")):
            wrong = said.replace(old, new)
            with self.subTest(wrong=new), mock.patch("covey.app.assist.route", return_value=_route_ready()), \
                    mock.patch("covey.app.assist.ask", return_value=_envelope(_clean_polished() + "\n" + wrong)) as ask:
                out = reply_polish.polish_text(raw, owner_request="请汇总", topics=self.topics,
                                               state_dir=self.state, log=self.logs.append)
                self.assertEqual((out.applied, out.text, ask.call_count), (False, raw, 2))
                self.assertIn(out.reason, ("fact_check:mutated_quantities", "fact_check:mutated_links"))
        with mock.patch("covey.app.assist.route", return_value=_route_ready()), \
                mock.patch("covey.app.assist.ask", return_value=_envelope(_clean_polished() + "\n" + said)) as ask:
            out = reply_polish.polish_text(raw, owner_request="请汇总", topics=self.topics, state_dir=self.state,
                                           log=self.logs.append)
        self.assertEqual((out.applied, ask.call_count), (True, 1))

    def test_retries_once_with_error_detail_even_after_slow_first_call_and_adopts_fix(self):
        raw = _dense_reply()
        bad_id = _clean_polished().replace("case027", "case250")
        calls: list[dict] = []

        def fake_ask(feature, system, data, **kw):
            calls.append({"feature": feature, "data": data, "limit": kw["limit"]})
            return _envelope(bad_id if len(calls) == 1 else _clean_polished())

        # First call takes 53.3 s (near the 60 s first-pass limit); retry must still get its full 45 s window.
        with mock.patch("covey.app.assist.route", return_value=_route_ready()), \
                mock.patch("covey.app.assist.ask", side_effect=fake_ask), \
                mock.patch("covey.app.turns.reply_polish.time.monotonic", side_effect=[0.0, 53.3, 53.3, 82.0]):
            out = reply_polish.polish_text(raw, owner_request="讲清楚", topics=self.topics,
                                           state_dir=self.state, log=self.logs.append)

        self.assertTrue(out.applied)
        self.assertEqual(out.reason, "polished")
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["limit"], reply_polish.POLISH_TIMEOUT_SECONDS)
        self.assertEqual(calls[1]["limit"], reply_polish.POLISH_RETRY_TIMEOUT_SECONDS)
        self.assertNotIn("本次重试请重点修正", calls[0]["data"])
        self.assertIn("本次重试请重点修正", calls[1]["data"])
        self.assertIn("case250", calls[1]["data"])
        self.assertTrue(any("reply polish retry reason=mutated_ids" in line for line in self.logs))
        self.assertTrue(any("reply polish retry_ok first_reason=mutated_ids" in line for line in self.logs))

    def test_retries_critical_loss_and_too_long_and_reverts_cleanly_on_retry_timeout_or_budget_exhausted(self):
        raw = _dense_reply()

        # 1. critical_loss retries with missing-figure detail and adopts on second pass.
        lost_numbers = (
            "**结论：本轮对比完成，整体表现有提升，代表案例和主干改动已经核对完毕。**\n\n"
            + "\n".join(f"- 第 {i} 条只讲方向与排查过程，不重复展开原始明细。" for i in range(1, 8))
        )
        calls_loss: list[str] = []

        def fake_loss(_f, _s, data, **_kw):
            calls_loss.append(data)
            return _envelope(lost_numbers if len(calls_loss) == 1 else _clean_polished())

        with mock.patch("covey.app.assist.route", return_value=_route_ready()), \
                mock.patch("covey.app.assist.ask", side_effect=fake_loss):
            out_loss = reply_polish.polish_text(raw, owner_request="讲清楚", topics=self.topics,
                                                state_dir=self.state, log=self.logs.append)
        self.assertTrue(out_loss.applied)
        self.assertEqual(len(calls_loss), 2)
        self.assertIn("核心实测数字/提交号丢失过多", calls_loss[1])

        # 2. too_long retries with length detail and reverts cleanly if retry times out.
        bloated = _clean_polished() + "\n\n" + ("重复展开的细账说明文字。" * 400)
        calls_long: list[str] = []

        def fake_long(_f, _s, data, **_kw):
            calls_long.append(data)
            if len(calls_long) == 1:
                return _envelope(bloated)
            raise Failed("timeout")

        self.logs.clear()
        with mock.patch("covey.app.assist.route", return_value=_route_ready()), \
                mock.patch("covey.app.assist.ask", side_effect=fake_long):
            out_long = reply_polish.polish_text(raw, owner_request="讲清楚", topics=self.topics,
                                                state_dir=self.state, log=self.logs.append)
        self.assertFalse(out_long.applied)
        self.assertEqual(out_long.text, raw)
        self.assertEqual(out_long.reason, "fact_check:too_long")
        self.assertEqual(len(calls_long), 2)
        self.assertIn("超过上限 520 字（目标 400 字以内）", calls_long[1])
        self.assertIn("正文不超过 400 字", calls_long[1])
        self.assertTrue(any("after_retry=1 retry_error=assist:timeout" in line for line in self.logs))

        # 3. If the first pass already exhausts the total safety cap, skip retry and revert immediately.
        self.logs.clear()
        with mock.patch("covey.app.assist.route", return_value=_route_ready()), \
                mock.patch("covey.app.assist.ask", return_value=_envelope(bloated)) as ask_mock, \
                mock.patch("covey.app.turns.reply_polish.time.monotonic", side_effect=[0.0, 132.0, 132.0]):
            out_cap = reply_polish.polish_text(raw, owner_request="讲清楚", topics=self.topics,
                                               state_dir=self.state, log=self.logs.append)
        self.assertFalse(out_cap.applied)
        self.assertEqual(out_cap.text, raw)
        self.assertEqual(out_cap.reason, "fact_check:too_long")
        self.assertEqual(ask_mock.call_count, 1)
        self.assertTrue(any("retry_skipped=budget_exhausted" in line for line in self.logs))

    def test_applies_polish_with_compact_input_and_bounded_timeout(self):
        raw = _dense_reply()
        captured = {}

        def fake_ask(feature, system, data, **kw):
            captured["feature"] = feature
            captured["system"] = system
            captured["data"] = data
            captured["limit"] = kw["limit"]
            return _envelope("好的，以下是改写后的正文：\n\n" + _clean_polished())

        with mock.patch("covey.app.assist.route", return_value=_route_ready()), \
                mock.patch("covey.app.assist.ask", side_effect=fake_ask):
            out = reply_polish.polish_text(raw, owner_request="为什么通过率变了", topics=self.topics,
                                           state_dir=self.state, log=self.logs.append)
        self.assertTrue(out.applied)
        self.assertEqual(captured["feature"], assist.REPLY_POLISH)
        self.assertEqual(reply_polish.POLISH_TIMEOUT_SECONDS, 90.0)
        self.assertEqual(reply_polish.POLISH_RETRY_TIMEOUT_SECONDS, 45.0)
        self.assertEqual(captured["limit"], 90.0)
        self.assertIn("为什么通过率变了", captured["data"])
        self.assertIn("【简版要求】", captured["data"])
        self.assertIn("简版正文压到 400 字以内", captured["data"])
        self.assertFalse(out.text.startswith("好的"))
        self.assertIn("55.6%", out.text)

    def test_polish_logs_three_stage_timings_without_reply_content(self):
        raw = _dense_reply()
        secret_marker = "SECRET_REPLY_MARKER_NEVER_IN_LOG"
        raw_with_marker = raw + "\n" + secret_marker

        def fake_ask(_f, _s, _d, **_kw):
            from covey.app.butler import track_judge
            track_judge._record_timing("prep_ms", 17)
            track_judge._record_timing("popen_ms", 9)
            track_judge._record_timing("run_ms", 64200)
            return _envelope(_clean_polished())

        self.logs.clear()
        with mock.patch("covey.app.assist.route", return_value=_route_ready()), \
                mock.patch("covey.app.assist.ask", side_effect=fake_ask):
            out = reply_polish.polish_text(raw_with_marker, owner_request="讲清楚", topics=self.topics,
                                           state_dir=self.state, log=self.logs.append)
        self.assertTrue(out.applied)
        self.assertEqual(dict(out.timings), {"prep_ms": 17, "popen_ms": 9, "run_ms": 64200})

        def fake_timeout(_f, _s, _d, **_kw):
            from covey.app.butler import track_judge
            track_judge._record_timing("prep_ms", 23)
            track_judge._record_timing("popen_ms", 11)
            track_judge._record_timing("run_ms", 90012)
            raise Failed("timeout")

        self.logs.clear()
        with mock.patch("covey.app.assist.route", return_value=_route_ready()), \
                mock.patch("covey.app.assist.ask", side_effect=fake_timeout):
            out_to = reply_polish.polish_text(raw_with_marker, owner_request="讲清楚", topics=self.topics,
                                              state_dir=self.state, log=self.logs.append)
        self.assertFalse(out_to.applied)
        self.assertEqual(out_to.reason, "assist:timeout")
        fallback_line = next(line for line in self.logs if line.startswith("reply polish fallback "))
        self.assertIn("prep_ms=23 popen_ms=11 run_ms=90012", fallback_line)
        self.assertNotIn(secret_marker, fallback_line)

    def test_the_request_names_what_the_check_counts_and_a_retry_hears_every_loss(self):
        """A model told only not to invent drops commit ids and case numbers first: the request names what the check
        will count (reply_check.digest_keep), and a retry is told every loss at once."""
        raw = _dense_reply()
        keep = reply_polish.reply_check.digest_keep(raw)
        self.assertEqual((keep.need, keep.lead_need), (2, 3))
        payload = reply_polish.build_polish_payload("讲清楚", raw, reply_polish.reply_check.triage_reply(raw))
        self.assertIn("2. 这些要原样带上：至少一个提交短号（如 ea0e3433）；至少一个题号（如 case027）；"
                      "开头结论里的 55.6%、60%、4.4pp、14/18 等数字至少带 3 个\n", payload)

        many = raw + "\n\n见 T2182。\n" + "".join(f"- 第 {i} 组 {i}.5%。\n" for i in range(10, 30))
        self.assertEqual(reply_polish.reply_check.digest_keep(many).need, 5)
        many_payload = reply_polish.build_polish_payload("讲清楚", many, reply_polish.reply_check.triage_reply(many))
        self.assertIn("至少一个题号（如 T2182）", many_payload)  # A topic over a case number.
        self.assertIn("原稿的百分比、分数和提交短号合计至少留 5 个", many_payload)

        # Asked for once: one commit id covers the one figure it is, an opening with one figure asks nothing of it.
        lone = "**结论：已合入，提交 ea0e3433。**\n\n" + "\n".join(f"- 第 {i} 项核对完成，结果和预期一致。" for i in range(1, 80))
        lone_payload = reply_polish.build_polish_payload("讲清楚", lone, reply_polish.reply_check.triage_reply(lone))
        self.assertIn("2. 这些要原样带上：至少一个提交短号（如 ea0e3433）\n", lone_payload)

        no_ids = (_clean_polished().replace("改动在提交 `ea0e3433` 里，压测", "压测")
                  .replace("case027（仿真缺行人）和 case036（配置缺失）", "两道代表题"))
        calls: list[str] = []

        def fake_ask(_f, _s, data, **_kw):
            calls.append(data)
            return _envelope(no_ids if len(calls) == 1 else _clean_polished())

        with mock.patch("covey.app.assist.route", return_value=_route_ready()), \
                mock.patch("covey.app.assist.ask", side_effect=fake_ask):
            out = reply_polish.polish_text(raw, owner_request="讲清楚", topics=self.topics,
                                           state_dir=self.state, log=self.logs.append)
        self.assertTrue(out.applied, out.reason)
        self.assertEqual(len(calls), 2)
        for told in ("提交短号全部丢失", "原稿关键题号/标识全部丢失", "一并修正"):
            self.assertIn(told, calls[1])
        self.assertTrue(any("reply polish retry reason=commits_loss" in line and "题号/标识全部丢失" in line
                            for line in self.logs))

    def test_build_polish_payload_names_the_digests_length_and_only_the_words_to_say_plainly(self):
        """The digest is one screen whatever the draft: the payload names how long it may be by the draft's length
        (core/reply_check.py plain_budget) and passes on only the words triage found; a wide table or a long block is
        left in the full draft, not fixed in the digest."""
        mid_raw = (
            "**结论：这一轮核验 0 报错。**\n\n"
            "详细记录见 [report.md](file:///abs/runs/demo/report.md)。\n\n"
            + ("\n".join(f"- 第 {i} 条补充事实说明，交代范围和来源，方便继续追踪核对。" for i in range(1, 48)))
        )
        mid_payload = reply_polish.build_polish_payload("讲清楚结论", mid_raw, reply_polish.reply_check.triage_reply(mid_raw))
        self.assertIn(f"原稿约 {reply_polish.reply_check.plain_zi(mid_raw)} 字，简版正文压到 400 字以内", mid_payload)
        self.assertIn("“0/零+故障词”", mid_payload)
        self.assertIn("本地文件链接", mid_payload)
        self.assertNotIn("这些要原样带上", mid_payload)  # Nothing to carry over, nothing asked.

        long_raw = mid_raw + "\n- " + "这一条把好几件事挤在一起说，" * 9 + "\n\n" + ("附表细账记录行内容。" * 150)
        long_triage = reply_polish.reply_check.triage_reply(long_raw)
        self.assertIn("long_block", {sig.kind for sig in long_triage.signals})
        long_payload = reply_polish.build_polish_payload("讲清楚结论", long_raw, long_triage)
        self.assertIn("简版正文压到 550 字以内", long_payload)
        self.assertNotIn("长段落", long_payload)
        self.assertNotIn("超长位置", long_payload)

        huge_raw = mid_raw + "\n\n" + ("附表细账记录行内容。" * 420)
        huge_payload = reply_polish.build_polish_payload("讲清楚结论", huge_raw, reply_polish.reply_check.triage_reply(huge_raw),
                                                         retry_note="修正错号 case250")
        self.assertIn("简版正文压到 700 字以内", huge_payload)
        self.assertIn("本次重试请重点修正", huge_payload)
        self.assertIn("修正错号 case250", huge_payload)
        self.assertTrue(huge_payload.rstrip().endswith(huge_raw.rstrip()))

        for payload in (mid_payload, long_payload, huge_payload, reply_polish.POLISH_SYSTEM):
            self.assertNotIn("raw-reply.md", payload)  # The model never names the archived file; the line under it is the code's.

        img_only = mid_raw.replace("[report.md](file:///abs/runs/demo/report.md)", "![chart](/abs/runs/demo/chart.png)")
        img_payload = reply_polish.build_polish_payload("讲清楚结论", img_only, reply_polish.reply_check.triage_reply(img_only))
        self.assertNotIn("本地文件链接", img_payload)
        # The shape is spelled out, whichever Harness writes the digest.
        for kept in ("一屏扫完", "第一行单独一行、加粗", "3 到 5 条短列表", "下一步", "待你定", "表格、文件清单、逐项细节",
                     "<details> 折叠块也不带", "不编造、不重算", "不改否定和主语", "```figure", "本机文件链接", "不用感叹号"):
            self.assertIn(kept, reply_polish.POLISH_SYSTEM)

    def test_a_clean_long_reply_is_condensed_too_and_a_short_one_never_asks(self):
        """A long reply that reads cleanly used to go out whole: the digest is for every reply past one screen."""
        clean = "**结论：这一轮核验通过。**\n\n" + "\n".join(f"- 第 {i} 项核对完成，结果和预期一致。" for i in range(1, 80))
        triaged = reply_polish.reply_check.triage_reply(clean)
        self.assertFalse(triaged.signals)
        self.assertEqual(triaged.skipped_reason, "")
        digest = "**结论：这一轮核验通过。**\n\n" + "- 每一项核对完成，结果和预期一致，没有要你处理的。\n" * 5
        with mock.patch("covey.app.assist.route", return_value=_route_ready()), \
                mock.patch("covey.app.assist.ask", return_value=_envelope(digest)) as ask_mock:
            out = reply_polish.polish_text(clean, owner_request="核验完了吗", topics=self.topics,
                                           state_dir=self.state, log=self.logs.append)
            short = reply_polish.polish_text(clean[:1000], owner_request="核验完了吗", topics=self.topics,
                                             state_dir=self.state, log=self.logs.append)
        self.assertTrue(out.applied, out.reason)
        self.assertEqual(ask_mock.call_count, 1)
        self.assertEqual(short.reason, "skipped:short")

    def test_a_rewrite_that_turns_a_negation_or_who_acts_round_is_not_taken(self):
        head = "**结论：改动已合入主干。**\n\n" + "- 背景说明一句话，交代这次为什么要改。\n" * 6
        for raw, polished in (
                (head + "- 还没部署到线上，等你确认后再发。", head + "- 已部署到线上，等你确认后再发。"),
                (head + "- 这次没跑全量测试，只跑了相关模块。", head + "- 这次跑了全量测试和相关模块。"),
                (head + "- 部署要你来定，我不自己发。", head + "- 部署我来定，你不用管。")):
            with self.subTest(polished=polished[-20:]):
                found = reply_polish.reply_check.check_fact_preservation(raw, polished)
                self.assertEqual(found.reason, "polarity_flip")
                self.assertIn("改反", found.detail)
        for raw, polished in ((head + "- 还没部署到线上。", head + "- 部署还没做。"),
                              (head + "- 已部署到本机，测试 32 项通过。", head + "- 部署到本机了，32 项测试都通过。")):
            with self.subTest(polished=polished[-20:]):
                self.assertTrue(reply_polish.reply_check.check_fact_preservation(raw, polished).ok)
        self.assertIn("polarity_flip", reply_polish._RETRYABLE_FACT_REASONS)


class DeliveryIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name)
        self.workdir = self.state / "work"
        self.workdir.mkdir()
        self.logs: list[str] = []
        self.prev_butler_state = butler.configure_state(self.state)
        for target in ("covey.core.butler.enabled", "covey.core.projects.enabled"):
            p = mock.patch(target, return_value=True)
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        butler.configure_state(self.prev_butler_state)
        self.tmp.cleanup()

    def _make_delivery(self, *, topic_id: str, raw_text: str, message_id: str = "om_user_1",
                       proxy: bool = False, source: dict | None = None,
                       project_id: str = "", silent_lead: bool = False):
        chat_id = "oc_owner_chat"
        topic_dir = self.state / "topics" / topic_id
        topic_dir.mkdir(parents=True, exist_ok=True)
        topic_meta = {
            "topic_id": topic_id, "chat_id": chat_id, "harness_id": "agy",
            "title": "深度分析", "number": 88,
        }
        if proxy:
            topic_meta["proxy"] = {"contact": "c1"}
        if project_id:
            topic_meta["project"] = {"id": project_id, "role": projects.LEAD}
        write_json(topic_dir / "topic.json", topic_meta)
        cp_path = self.state / "checkpoints" / f"{message_id}.json"
        write_json(cp_path, {"phase": "done", "artifacts": [], "requires_user": False})
        job = BridgeReplyJob(
            job_id=42, user_text="为什么这批通过率变了？", chat_id=chat_id,
            message_id=message_id, timeout=120, topic_id=topic_id,
            reply_to_message_id=message_id, checkpoint_path=str(cp_path),
            workdir=self.workdir, history_path=topic_dir / "history.jsonl",
        )
        job.bridge_run_id = str(uuid.uuid4())
        if source is not None:
            job.turn_source = source
        if silent_lead:
            job.turn_source = turn_source.make(turn_source.WAKE, asserted_by=turn_source.PARTY_BRIDGE)

        verified = VerifiedRootReply(
            backend="agy", run_id=job.bridge_run_id, session_id="sid-1",
            boundary=("b1",), message_ids=("m1",), text=raw_text,
        )
        outcome = ExecutionOutcome(
            status="completed", identity_confirmed=True, cleanup_confirmed=True,
            protection_confirmed=True, resume_allowed=True, reply_fingerprint=verified.fingerprint,
        )
        turn = TurnResult(status="done", status_message="任务完成", final_text=raw_text,
                          allow_resume=True, verified_delivery=verified, verified_outcome=outcome)

        ctx = BridgeContext(
            backend_cmd=("agy",), model="gemini-4-neon", timeout=120, skip_permissions=True,
            state_dir=self.state, workdir=self.workdir, default_workdir=self.workdir,
            profile="default", topic_id=topic_id, reply_to_message_id=message_id,
            history_path=topic_dir / "history.jsonl", session_path=topic_dir / "session.json",
            sessions_dir=self.state / "sessions", workspace_name="work", effort="", device="",
        )
        runtime = SimpleNamespace(state_dir=self.state, log=self.logs.append, access=SimpleNamespace(
            owner_chat=lambda: chat_id, agent_chat=lambda _c: False,
        ))
        topics = SimpleNamespace(apps={}, runtime=runtime)
        voice = SimpleNamespace(safe_key=lambda s: s, key=lambda a, b: f"{a}-{b}")
        harness = SimpleNamespace(spec=SimpleNamespace(name="agy", title="Antigravity", idempotency_prefix="agy"), voice=voice)
        cards = SimpleNamespace(
            topics=topics, harness=harness,
            render_stream_final=lambda j, t, status="done", answer_elsewhere=False: {"body": t},
            exceeds_stream_card_limit=lambda _c: False, body_cut=lambda _j: False,
            update_job_streaming_reply=lambda *a, **kw: True,
            finalize_trace=lambda *a, **kw: True, finish_result_controls=lambda *a, **kw: True,
            close_streaming_reply=lambda *a, **kw: None, set_lead_summary=lambda *a, **kw: None,
            lead_first=lambda *a, **kw: None,
        )
        artifacts = SimpleNamespace(voice=voice, send_result_file=mock.Mock(return_value=True))
        steering = SimpleNamespace(close_task_controls=lambda *a, **kw: None)
        questions = SimpleNamespace(deliver_checkpoint_questions=lambda *a, **kw: True)

        def record_state(c, j, st, msg="", **fields):
            record_bridge_job_state(
                state_dir=c.state_dir, backend="agy", job=j, status=st, status_message=msg,
                workspace_name=c.workspace_name, workdir=c.workdir, history_path=c.history_path,
                session_path=c.session_path, sessions_dir=c.sessions_dir, **fields,
            )

        sent_calls = []

        def send_text(c, chat, text, key, card=None, on_card=None):
            sent_calls.append({"text": text, "key": key, "card": card})
            if on_card is not None:
                on_card("om_answer_card_1")
            return True

        relayed_texts = []

        def fake_relay(delivery_obj, delivered, exec_status):
            facts = butler_relay._facts(delivery_obj.ctx.state_dir, delivery_obj.job, delivery_obj.turn,
                                        butler_relay.DONE, text=getattr(delivery_obj, "polished_text", None))
            relayed_texts.append(facts["text"])

        delivery = TurnDelivery(
            job, ctx, turn, prefix="agy", cards=cards, runtime=runtime, artifacts=artifacts,
            questions=questions, steering=steering, record_job_state=record_state,
            send_text=send_text, relay=fake_relay,
        )
        return delivery, job, ctx, turn, sent_calls, relayed_texts, artifacts

    def test_ordinary_topic_polishes_archives_raw_keeps_rule5_digest_and_relays_polished(self):
        # Build a >20KB raw reply (exceeding FILE_BYTES) that condenses cleanly onto a card after polishing.
        raw = _dense_reply(extra_padding=800)
        self.assertGreater(len(raw.encode("utf-8")), 20_000)
        delivery, job, ctx, turn, sent_calls, relayed_texts, artifacts = self._make_delivery(
            topic_id="a" * 32, raw_text=raw,
        )
        with mock.patch("covey.core.web_sync.page_url", return_value=""), \
                mock.patch("covey.app.assist.route", return_value=_route_ready()), \
                mock.patch("covey.app.assist.ask", return_value=_envelope(_clean_polished())):
            delivery.deliver(snapshot=None)

        # 1. Polished text went out as a card (not forced to file), and raw reply was archived.
        artifacts.send_result_file.assert_not_called()
        self.assertEqual(len(sent_calls), 1)
        self.assertIn("涨了 4.4 个百分点", sent_calls[0]["text"])
        # Without the web page the grey line under it says the full draft stays with the turn's files, naming no file:
        # Feishu drew raw-reply.md as a link to http://raw-reply.md.
        self.assertTrue(sent_calls[0]["text"].endswith(reply_polish.FULL_DRAFT_KEPT))
        self.assertNotIn("raw-reply.md", sent_calls[0]["text"])

        # 2. Relay received the same polished text.
        self.assertEqual(len(relayed_texts), 1)
        self.assertIn("涨了 4.4 个百分点", relayed_texts[0])

        # 3. Raw reply is archived cleanly as a task artifact and does not collide with result-files/<key>.md.
        record = find_job_record(self.state, job.message_id)
        self.assertIsNotNone(record)
        self.assertEqual(record["final_text"], raw)
        self.assertTrue(record.get("polished_reply"))
        # The next turn's reminder of a long reply goes by what was shown (the polished one), measured as it went out.
        from covey.core import reply_check
        self.assertEqual(record["shown_shape"], reply_check.shape_record(delivery.shown_text))
        self.assertIn("涨了 4.4 个百分点", delivery.shown_text)
        self.assertTrue(reply_check.format_reminder(reply_check.reply_shape(raw)))
        self.assertEqual(reply_check.format_reminder(reply_check.shown_shape(record)), "")
        raw_path = Path(record["raw_reply_artifact_path"])
        self.assertTrue(raw_path.is_file())
        self.assertEqual(raw_path.read_text(encoding="utf-8"), raw)
        self.assertIn(str(raw_path), checkpoint.artifact_paths(record))
        self.assertIn(str(raw_path), artifact_policy.drive_paths(record))

        # Writing project result-files/<key>.md later does not overwrite or collide with raw-reply.md.
        kept_path = write_result_file(self.state, job_key(job.message_id, job.job_id), raw)
        self.assertNotEqual(kept_path.resolve(), raw_path.resolve())
        self.assertTrue(raw_path.is_file())

        # 4. Outgoing digest is signed against the authorized reply text so redelivery passes Rule 5 without re-running models.
        send_key = saved_delivery_key("agy", job_key(job.message_id, job.job_id), turn.verified_delivery)
        authorized_text = display_saved_reply(turn.verified_delivery, turn.verified_outcome)
        kept_out = saved_send.kept(self.state, job_key(job.message_id, job.job_id), send_key, authorized_text)
        self.assertIsNotNone(kept_out)
        self.assertFalse(kept_out.file)
        self.assertTrue(kept_out.files)

    def history(self, ctx) -> list[dict]:
        return [json.loads(line) for line in ctx.history_path.read_text(encoding="utf-8").splitlines()]

    def test_feishu_gets_the_plain_reply_with_a_web_link_and_the_history_keeps_both_for_the_page(self):
        """The web page shows a polished turn's full draft first and its plain one beside it (data contract v97); Feishu got
        the plain one, its last line a link to the topic on the page, never written into what the page shows."""
        raw = _dense_reply()
        topic_id = "c" * 32
        delivery, job, ctx, turn, sent_calls, _, _ = self._make_delivery(topic_id=topic_id, raw_text=raw, message_id="om_two_1")
        with mock.patch("covey.core.web_sync.page_url", return_value="https://covey.example.invalid/"), \
                mock.patch("covey.app.assist.route", return_value=_route_ready()), \
                mock.patch("covey.app.assist.ask", return_value=_envelope(_clean_polished())):
            delivery.deliver(snapshot=None)

        sent = sent_calls[0]["text"]
        self.assertIn("涨了 4.4 个百分点", sent)
        self.assertTrue(sent.rstrip().endswith(f"[网页工作台](https://covey.example.invalid/topics/{topic_id})"
                                               + reply_polish.FULL_DRAFT_WEB[2]))
        self.assertNotIn("raw-reply.md", sent)
        answer = self.history(ctx)[-1]
        self.assertEqual((answer["role"], answer["content"], answer["job_id"]), ("assistant", raw, job.job_id))
        self.assertEqual(answer["plain_body"], _clean_polished().strip())
        for shown in (answer["content"], answer["plain_body"]):
            self.assertNotIn("<font", shown)
            self.assertNotIn("网页工作台", shown)
        # Redelivery sends what Feishu got, the link line with it (rule 5: the saved reply, not a model run).
        record = find_job_record(self.state, job.message_id)
        self.assertEqual(record["polished_final_text"], delivery.polished_text)
        self.assertTrue(record["polished_final_text"].startswith(answer["plain_body"]))

    def test_a_leads_link_opens_its_project_page(self):
        raw = _dense_reply()
        pid = "a1b2c3d4e5f3"
        lead_tid = projects.lead_topic_id("oc_owner_chat", pid)
        delivery, _, _, _, sent_calls, _, _ = self._make_delivery(topic_id=lead_tid, raw_text=raw, message_id="om_lead_2",
                                                                  project_id=pid)
        with mock.patch("covey.core.web_sync.page_url", return_value="https://covey.example.invalid"), \
                mock.patch("covey.app.assist.route", return_value=_route_ready()), \
                mock.patch("covey.app.assist.ask", return_value=_envelope(_clean_polished())):
            delivery.deliver(snapshot=None)
        self.assertIn(f"[网页工作台](https://covey.example.invalid/projects/{pid})", sent_calls[0]["text"])

    def test_skips_proxy_butler_and_silent_lead_wake_but_polishes_owner_present_lead(self):
        raw = _dense_reply()
        # Proxy topic skipped.
        d_proxy, _, proxy_ctx, *_ = self._make_delivery(topic_id="b" * 32, raw_text=raw, message_id="om_proxy_1", proxy=True)
        with mock.patch("covey.app.assist.ask") as ask_mock:
            d_proxy.deliver(snapshot=None)
            ask_mock.assert_not_called()
        self.assertEqual(self.history(proxy_ctx)[-1]["content"], raw)  # Not polished: the line as before, nothing beside it.
        self.assertNotIn("plain_body", self.history(proxy_ctx)[-1])

        # Butler topic skipped.
        butler_tid = butler.butler_topic_id("oc_owner_chat")
        d_butler, *_ = self._make_delivery(topic_id=butler_tid, raw_text=raw, message_id="om_butler_1")
        with mock.patch("covey.app.assist.ask") as ask_mock:
            d_butler.deliver(snapshot=None)
            ask_mock.assert_not_called()

        # Silent project lead wake-up skipped.
        p1, p2 = "a1b2c3d4e5f1", "a1b2c3d4e5f2"
        wake_tid = projects.lead_topic_id("oc_owner_chat", p1)
        d_wake, *_ = self._make_delivery(topic_id=wake_tid, raw_text=raw, message_id="om_wake_1",
                                         project_id=p1, silent_lead=True)
        with mock.patch("covey.app.assist.ask") as ask_mock:
            d_wake.deliver(snapshot=None)
            ask_mock.assert_not_called()

        # Owner-present lead direct reply IS eligible and gets polished.
        lead_tid = projects.lead_topic_id("oc_owner_chat", p2)
        d_lead, job_lead, _, _, sent_lead, _, _ = self._make_delivery(
            topic_id=lead_tid, raw_text=raw, message_id="om_lead_1", project_id=p2,
        )
        self.assertTrue(projects.is_lead_topic(self.state, lead_tid, "oc_owner_chat"))
        with mock.patch("covey.app.assist.route", return_value=_route_ready()), \
                mock.patch("covey.app.assist.ask", return_value=_envelope(_clean_polished())):
            d_lead.deliver(snapshot=None)
        self.assertTrue(job_lead.polished_reply)
        self.assertEqual(len(sent_lead), 1)
        self.assertIn("涨了 4.4 个百分点", sent_lead[0]["text"])

    def test_reply_polish_caps_heavy_assist_effort_to_low_without_changing_other_features(self):
        choice = assist.Choice(
            name="agy",
            backend=SimpleNamespace(capabilities=lambda _ctx: SimpleNamespace(ask_once=True, provides=frozenset())),
            ctx=SimpleNamespace(),
            follow="flux/gemini-4-neon-261118",
            effort="xhigh",
        )
        self.assertEqual(assist.effort_of(choice, "", assist.REPLY_POLISH), "low")
        self.assertEqual(assist.effort_of(choice, "", assist.TIDY), "xhigh")
        self.assertEqual(assist.effort_of(choice, "", assist.LEARN), "xhigh")
        self.assertEqual(assist.effort_of(choice, "", assist.TRACK), "xhigh")


if __name__ == "__main__":
    unittest.main()
