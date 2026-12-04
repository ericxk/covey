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


if __name__ == "__main__":
    unittest.main()
