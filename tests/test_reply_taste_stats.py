"""Tests for scripts/reply_taste_stats.py."""
from __future__ import annotations

import contextlib
import datetime as dt
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("reply_taste_stats_script", REPO / "scripts" / "reply_taste_stats.py")
stats = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(stats)


class ReplyTasteStatsTest(unittest.TestCase):
    def setUp(self):
        self.state = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.state)
        (self.state / "jobs").mkdir()

    def write_job(self, name: str, **fields):
        now_iso = dt.datetime.now(dt.timezone.utc).isoformat()
        row = {"job_id": 1, "status": "done", "created_at": now_iso, "model": "claude-opus", "topic_id": "t1", **fields}
        (self.state / "jobs" / f"{name}.json").write_text(json.dumps(row, ensure_ascii=False), encoding="utf-8")

    def test_aggregates_roles_models_and_ai_taste_patterns(self):
        self.write_job("j1", topic_id="butler-1", user_text="帮我看下报错",
                       final_text="已经查完，接口返回 500 是因为配置缺了 timeout。")
        self.write_job("j2", topic_id="lead-1", message_id="lead-p1-2", model="gemini-neon",
                       user_text="汇报一下进展",
                       final_text="- **核心结论**：本轮已收口闭环（原因一）（原因二）（原因三）（原因四）。请主人确认，已按规则执行。")
        long_en = ("This patch introduces structured validation across every worker ingress point "
                   "so malformed configuration entries are rejected immediately before dispatch "
                   "instead of failing silently deep inside the task runner loop, and adds full "
                   "regression coverage for boundary parsing across all supported adapters.")
        self.write_job("j3", topic_id="t3", model="gpt-5", user_text="这次改动做了什么？", final_text=long_en)

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = stats.main(["--state", str(self.state), "--days", "7", "--json"])
        self.assertEqual(code, 0)
        data = json.loads(out.getvalue())
        ov = data["overall"]
        self.assertEqual(ov["replies"], 3)
        self.assertEqual(ov["jargon_pct"], 33.3)
        self.assertEqual(ov["bold_list_pct"], 33.3)
        self.assertEqual(ov["bookkeeping_pct"], 33.3)
        self.assertEqual(ov["multi_paren_pct"], 33.3)
        self.assertEqual(ov["old_address_pct"], 33.3)
        self.assertEqual(ov["english_drift_pct"], 33.3)
        self.assertEqual(ov["long_para_pct"], 33.3)
        self.assertEqual(ov["long_item_pct"], 0.0)
        self.assertEqual(ov["details_pct"], 0.0)
        self.assertEqual(ov["raw_path_sha_pct"], 0.0)
        self.assertIn("butler", data["by_role"])
        self.assertIn("lead_wake", data["by_role"])
        self.assertIn("topic", data["by_role"])
        self.assertEqual(data["by_role"]["butler"]["jargon_pct"], 0.0)
        self.assertEqual(data["by_role"]["lead_wake"]["jargon_pct"], 100.0)

        text_out = io.StringIO()
        with contextlib.redirect_stdout(text_out):
            code = stats.main(["--state", str(self.state), "--days", "7"])
        self.assertEqual(code, 0)
        self.assertIn("近 7 天回复 AI 味观测基线", text_out.getvalue())
        self.assertIn("硬译=", text_out.getvalue())
        self.assertIn("长段=", text_out.getvalue())
        self.assertIn("折叠=", text_out.getvalue())

    def test_detects_calque_and_stiff_two_char_jargon_without_false_positives(self):
        stiff = ("阶段 1 快闸已推进到 123 / 180，整体运行平稳。\n"
                 "- 网关累计 9,707 次 HTTP 200 零报错；此前 2 次网络闪断已重跑，另有 1 路纯重构臂超时。\n"
                 "- 按已落盘快照看，三臂的召回阻断分别为 3/17、5/17、2/17；到点还没完我会 20:06 兜底回来看。")
        plain = ("第一轮快测已经跑到 123 / 180，剩下的还在正常跑。\n\n"
                 "- 网关 9,707 次请求都没有报错；中途沙箱网络断了 2 次，已经自动重跑，另外纯重构那组有 1 条超时。\n"
                 "- 从已经存好的 123 条结果看，三组方案被拦下来的情况分别是 3/17、5/17、2/17；到 20:06 如果还没结束我会再回来看一次。\n"
                 "- 机械臂测试和 `gate1.done.json` 文件里的 `arm` 参数不算问题。")
        m_stiff = stats.measure_reply({"user_text": "看下进度", "final_text": stiff})
        m_plain = stats.measure_reply({"user_text": "看下进度", "final_text": plain})
        self.assertTrue(m_stiff["calque"])
        self.assertFalse(m_plain["calque"])
        self.assertFalse(m_plain["jargon"])
        self.assertFalse(m_plain["bold_list"])
        self.assertFalse(m_plain["long_para"])

    def test_measures_readability_indicators(self):
        self.write_job(
            "r1",
            user_text="汇报一下预检结果",
            final_text=(
                "预检通过。\n\n"
                "- " + "这是一条超过八十个字符的很长列表项用来验证列表项长度统计是否按预期工作。" * 3 + "\n\n"
                "输出在 `/data/workspace/misc/runs/20261204-demo-9532bac7/r1-ff-precheck/`，"
                "提交号 d7b8355352062ae8df3b66f042a5facd7d97d325。\n\n"
                "<details><summary>明细</summary>\nok\n</details>"
            ),
        )
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = stats.main(["--state", str(self.state), "--days", "7", "--json"])
        self.assertEqual(code, 0)
        ov = json.loads(out.getvalue())["overall"]
        self.assertEqual(ov["long_item_pct"], 100.0)
        self.assertEqual(ov["details_pct"], 100.0)
        self.assertEqual(ov["raw_path_sha_pct"], 100.0)


if __name__ == "__main__":
    unittest.main()
