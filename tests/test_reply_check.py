"""Tests for covey.core.reply_check: jargon/calque guards, report bare-code checks, and readability triage."""
from __future__ import annotations

import unittest

from covey.core import reply_check


class GuardsTest(unittest.TestCase):
    def test_clean_prose_exempts_code_quotes_urls_paths_and_identifiers(self):
        text = (
            "核对 `/mnt/data/app/现网_闭环.py` 和 covey/app/project/project_tools.py，"
            "以及 https://example.com/闭环/0报错 和 plain_word_swaps.foo_bar()；"
            "用户原话里写了“现网零报错 0 失败”，代码里写：\n"
            "```\n闭环 严禁 0 误杀 断连\n```\n"
            "另外单线降级、10 报错、0.0 失败、0 节点待命都不算问题。"
        )
        self.assertEqual(reply_check.bad_tone_words((text,), check_pressure=True), [])
        self.assertEqual(reply_check.plain_word_swaps(text), [])
        self.assertEqual(reply_check.tone_fix(text, check_pressure=True), "")

    def test_plain_word_swaps_catches_zero_hype_and_degrade_disconnect(self):
        text = "这一批 0 报错、0失败、0 误杀、零降级、0 断连，外加一次网络断连和现网落盘。"
        swaps = reply_check.plain_word_swaps(text)
        for expected in (
            "“0 报错”写“没有报错”",
            "“0失败”写“没有失败”",
            "“0 误杀”写“没有误杀”",
            "“零降级”写“没有降级”",
            "“0 断连”写“没有断开连接”",
            "“断连”写“连接断开”",
            "“现网”写“线上”",
            "“落盘”写“存好文件”",
        ):
            self.assertIn(expected, swaps)
        # Ensure "0 断连" alone does not duplicate a second "断连" swap.
        only_zero_disc = reply_check.plain_word_swaps("全程 0 断连。")
        self.assertEqual(only_zero_disc, ["“0 断连”写“没有断开连接”"])

    def test_handoff_fix_blocks_overlong_with_wide_table_but_allows_clean_complex_task(self):
        clean_long = "请逐一核对这三个模块的输入边界，把完整证据和分项结果写进本地运行产物报告里。" * 35
        self.assertEqual(reply_check.handoff_fix((clean_long,), prompt_text=clean_long), "")

        with_wide = clean_long + "并在回复里附一张 5-6 维对比表和矩阵表。"
        refused = reply_check.handoff_fix((with_wide,), prompt_text=with_wide)
        self.assertIn("超过 1000 字", refused)
        self.assertIn("文件路径", refused)
        self.assertIn("5-6 维对比表", refused)

        short_wide = "调研这两个方案后整理成 5-6 维对比表放进本地文件。"
        self.assertEqual(reply_check.handoff_fix((short_wide,), prompt_text=short_wide), "")

    def test_report_fix_catches_bare_codes_even_without_parens_or_with_backticks(self):
        sample = "拦住 `r13` 降级交部分包、`067` 凭据、`b1/008` 跨机误拒和 `b2/013` 意图反转。"
        fix = reply_check.report_fix(sample)
        self.assertIn("堆了太多题号或编号", fix)
        self.assertIn("明细在 T12", fix)

        slash_stack = "这批集中处理了 case051/060/013 和 b1_case050 的环境问题。"
        self.assertIn("堆了太多题号或编号", reply_check.report_fix(slash_stack))

        normal = "第一批 576 条双审都写完了，T12 在跑剩下部分，预计 18:00 前结束。"
        self.assertEqual(reply_check.report_fix(normal), "")

        # Case IDs followed by inline Chinese explanations are not treated as bare unlabelled codes.
        explained = (
            "本轮重点看了三道代表题：case027（仿真环境缺行人）、"
            "case036（装修项目管理系统）和 case049（站点配置缺失），没有报错。"
        )
        self.assertEqual(reply_check.report_fix(explained), "")


class TriageTest(unittest.TestCase):
    def test_skips_short_code_diff_and_error_fallback(self):
        short = "结论：已经修好了，测试全过，口语清楚。"
        t_short = reply_check.triage_reply(short)
        self.assertFalse(t_short.needs_polish)
        self.assertEqual(t_short.skipped_reason, "short")

        code_heavy = "下面直接贴完整实现代码：\n```python\n" + ("x = 1  # ok\n" * 130) + "```\n改好了。"
        t_code = reply_check.triage_reply(code_heavy)
        self.assertFalse(t_code.needs_polish)
        self.assertEqual(t_code.skipped_reason, "code_or_diff")

        diff_heavy = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1,3 +1,3 @@\n" + ("+line = 1234567890\n" * 80)
        t_diff = reply_check.triage_reply(diff_heavy)
        self.assertFalse(t_diff.needs_polish)
        self.assertEqual(t_diff.skipped_reason, "code_or_diff")

        err = "⚠️ 本次任务失败：命令执行出错。\nTraceback (most recent call last):\n" + ("  File 'a.py', line 1\n" * 70)
        t_err = reply_check.triage_reply(err)
        self.assertFalse(t_err.needs_polish)
        self.assertEqual(t_err.skipped_reason, "error_fallback")

    def test_clean_long_reply_does_not_trigger_polish(self):
        lines = ["**结论：两版代码的核心差别在缓存清理时机，修复后延迟已经恢复正常。**\n"]
        for i in range(1, 28):
            lines.append(f"- 第 {i} 项检查确认接口返回顺序一致，没有出现超时或数据错位，相关记录留在本地报告里。")
        clean_long = "\n".join(lines)
        self.assertGreater(len(clean_long), reply_check.TRIAGE_MIN_CHARS)
        triaged = reply_check.triage_reply(clean_long)
        self.assertFalse(triaged.needs_polish)
        self.assertEqual(triaged.skipped_reason, "")
        self.assertEqual(triaged.signals, ())
        self.assertEqual(triaged.reasons, ())

    def test_detects_wide_table_jargon_zero_hype_long_blocks_parens_and_opaque_codes(self):
        filler = "\n".join(f"- 第 {i} 条说明交代背景事实，方便继续核对。" for i in range(1, 45))
        messy = (
            "结论先放这里。\n\n"
            "| 维度 | 方案一 | 方案二 | 方案三 | 方案四 | 方向 |\n"
            "| --- | --- | --- | --- | --- | --- |\n"
            "| 指标 | 这里写满超长说明文字用来模拟把大量解释硬塞进窄表格格子里让手机端完全没法读的典型问题 | A | B | C | 高好 |\n\n"
            "这一轮先把现网数据落盘并对齐口径，压测期间 0 报错且 0 误杀，没有走兜底。\n\n"
            + ("这是一段超过一百五十个字符的连续长段落用来模拟深度排障后模型一口气把所有背景和推理塞进同一段不肯换行的阅读墙。" * 4) + "\n\n"
            "- 这一行同时塞了（原因一）（原因二）（原因三）（原因四）四个括号注释。\n"
            "- 涉及类型 A/B/C/D、P0-1/P0-2、[0,3,5,4] 以及盲写/空过/连坐，具体见 case027、case036、case051/060/013 和 b1/008。\n\n"
            + filler
        )
        triaged = reply_check.triage_reply(messy)
        self.assertTrue(triaged.needs_polish)
        self.assertEqual(triaged.skipped_reason, "")
        kinds = {sig.kind for sig in triaged.signals}
        self.assertEqual(kinds, {"wide_table", "zero_hype", "jargon_calque", "long_block", "dense_parens", "opaque_codes"})
        self.assertEqual(len(triaged.reasons), len(triaged.signals))
        as_dict = triaged.to_dict()
        self.assertTrue(as_dict["needs_polish"])
        self.assertTrue(as_dict["metrics"]["wide_table"])
        self.assertTrue(as_dict["metrics"]["zero_hype"])
        self.assertTrue(as_dict["metrics"]["opaque_codes"])
        self.assertTrue(as_dict["metrics"]["needs_polish"])

    def test_wide_table_folded_in_details_does_not_trigger_wide_table_signal(self):
        body = "\n".join(f"- 第 {i} 条结论用大白话写清发生了什么和下一步怎么做，手机扫一遍就能明白。" for i in range(1, 35))
        folded = (
            "**结论：核心差异在配置读取顺序，已修复。**\n\n"
            + body
            + "\n\n<details><summary>完整 6 列明细表</summary>\n\n"
            "| A | B | C | D | E | F |\n| --- | --- | --- | --- | --- | --- |\n| 1 | 2 | 3 | 4 | 5 | 6 |\n\n</details>"
        )
        self.assertGreater(len(folded), reply_check.TRIAGE_MIN_CHARS)
        triaged = reply_check.triage_reply(folded)
        self.assertFalse(triaged.needs_polish, triaged.reasons)
        self.assertFalse(triaged.metrics.wide_table)


if __name__ == "__main__":
    unittest.main()
