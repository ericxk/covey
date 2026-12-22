"""scripts/ui_taste_distill.py 的确定性单测：从巡检硬缺陷提炼「现象 → 规则条款 → 机检用例」候选，
连续试跑幂等去重、全量脱敏、0600 权限、外边界校验与 docs/ui.md 拍板编号顺延。
"""
from __future__ import annotations

import importlib.util
import io
import json
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("ui_taste_distill_script", REPO / "scripts" / "ui_taste_distill.py")
distill_mod = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = distill_mod
_spec.loader.exec_module(distill_mod)

OPEN_ID = "ou_" + "0123456789abcdef" * 2


def sample_patrol(date: str, hard: list[dict], checked: int = 90) -> dict:
    return {
        "version": 1,
        "date": date,
        "generated_at": f"{date}T06:12:00+08:00",
        "matrix": {"sizes": ["1440x900", "390x844", "375x844"], "themes": ["light", "dark"], "scenes": ["config", "plugins"]},
        "checked": checked,
        "hard": hard,
        "candidates": [],
        "shots": f"ui-patrol/{date}",
        "took_ms": 120000,
        "notes": [],
    }


class UiTasteDistillTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.ui_doc = self.tmp / "ui.md"
        self.ui_doc.write_text(
            "# UI\n\n## 13. 拍板记录\n\n| 编号 | 规则 | 为什么 | 管哪些入口 | 谁核对 |\n"
            "| --- | --- | --- | --- | --- |\n"
            "| U1 | a | b | c | `test_ui_rules.BandTest` |\n"
            "| U61 | x | y | z | `test_ui_rules.AgyAccountSwitchTest` |\n",
            encoding="utf-8",
        )

    def test_distill_generates_structured_candidates_and_is_idempotent_on_rerun(self):
        patrol_path = self.tmp / "2026-12-22.json"
        hard = [
            {
                "key": "ui-italic-ui-plugins",
                "kind": "italic_ui",
                "scene": "plugins",
                "title": f"插件中心：意外斜体文字（电脑、手机 390，{OPEN_ID}）",
                "sizes": ["1440x900", "390x844"],
                "themes": ["light", "dark"],
                "cells": 4,
                "count": 2,
                "samples": [f"em.a-badge.wait「1」 意外斜体（italic） {OPEN_ID}"],
                "shot": "plugins-1440x900-dark.png",
            },
            {
                "key": "ui-raw-model-id-config",
                "kind": "raw_model_id",
                "scene": "config",
                "title": "模型配置：裸露模型原名（电脑、手机 375）",
                "sizes": ["1440x900", "375x844"],
                "themes": ["light", "dark"],
                "cells": 4,
                "count": 2,
                "samples": ["div.st-run-v 裸露模型原名「gpt-6-astra」"],
                "shot": "config-375x844-dark.png",
            },
        ]
        patrol_path.write_text(json.dumps(sample_patrol("2026-12-22", hard), ensure_ascii=False), encoding="utf-8")
        out_dir = self.tmp / "ui-taste"

        first = distill_mod.distill(patrol_path, out_dir, ui_doc=self.ui_doc, now=1797900000.0)
        self.assertEqual((first["total_hard"], first["added"], first["reseen"], first["ledger_entries"]), (2, 2, 0, 2))
        json_file = Path(first["candidates_json"])
        md_file = Path(first["candidates_md"])
        ledger_file = Path(first["ledger"])
        self.assertEqual(json_file.stat().st_mode & 0o777, 0o600)
        self.assertEqual(md_file.stat().st_mode & 0o777, 0o600)
        self.assertEqual(ledger_file.stat().st_mode & 0o777, 0o600)

        payload = json.loads(json_file.read_text(encoding="utf-8"))
        self.assertNotIn(OPEN_ID, json_file.read_text(encoding="utf-8"))
        self.assertNotIn(OPEN_ID, md_file.read_text(encoding="utf-8"))
        self.assertEqual([c["rule_clause"]["suggested_id"] for c in payload["candidates"]], ["U62", "U63"])
        self.assertIn("italic-ui", payload["candidates"][0]["gate_cases"]["static_guard"])
        self.assertIn("U62", md_file.read_text(encoding="utf-8"))

        # 连续第二次试跑同一份巡检：幂等去重，不再追加 ledger 行
        second = distill_mod.distill(patrol_path, out_dir, ui_doc=self.ui_doc, now=1797900600.0)
        self.assertEqual((second["total_hard"], second["added"], second["reseen"], second["ledger_entries"]), (2, 0, 2, 2))
        self.assertEqual(len(ledger_file.read_text(encoding="utf-8").splitlines()), 2)

        # 第三次跨日试跑含 1 条旧缺陷 + 1 条新缺陷：只增量追加 1 条，编号顺延到 U64
        day2 = self.tmp / "2026-12-23.json"
        hard2 = [
            hard[0],
            {
                "key": "ui-dup-or-crowd-timeline",
                "kind": "dup_or_crowd",
                "scene": "timeline",
                "title": "简报脉络图：重复首行或标签挤压（手机 375）",
                "sizes": ["375x844"],
                "themes": ["dark"],
                "cells": 1,
                "count": 2,
                "samples": ["span.nowt 与 span 重叠 18×4px"],
                "shot": "timeline-375x844-dark.png",
            },
        ]
        day2.write_text(json.dumps(sample_patrol("2026-12-23", hard2), ensure_ascii=False), encoding="utf-8")
        third = distill_mod.distill(day2, out_dir, ui_doc=self.ui_doc, now=1797986400.0)
        self.assertEqual((third["total_hard"], third["added"], third["reseen"], third["ledger_entries"]), (2, 1, 1, 3))
        payload2 = json.loads(Path(third["candidates_json"]).read_text(encoding="utf-8"))
        self.assertEqual([c["rule_clause"]["suggested_id"] for c in payload2["candidates"]], ["U62", "U64"])
        self.assertEqual(len(ledger_file.read_text(encoding="utf-8").splitlines()), 3)

    def test_visual_layout_manual_defects_map_to_probes(self):
        cases = [
            ("visual_layout", "设置导航：待处理徽标丢失底色变成斜体数字", ("em.a-badge 斜体",), "italic_ui"),
            ("visual_layout", "模型配置：辅助模型明细混用模型原名", ("原始模型 ID gpt-6-astra",), "raw_model_id"),
            ("visual_layout", "简报脉络图：手机时间轴泳道丢失话题标题且刻度贴边挤压", ("nowt 触边",), "dup_or_crowd"),
            ("visual_layout", "专项简报：手机核心主线长胶囊挤窄标题折行", ("孤字折行",), "bad_wrap"),
            ("visual_layout", "负责人对话：跨专项征询展开后重复显示来源", ("逐字重复",), "dup_or_crowd"),
        ]
        for kind, title, samples, expected in cases:
            with self.subTest(title=title):
                self.assertEqual(distill_mod.infer_probe_kind(kind, title, samples), expected)

    def test_cli_state_dir_and_bad_inputs(self):
        state = self.tmp / "state"
        pdir = state / distill_mod.PATROL_FOLDER
        pdir.mkdir(parents=True)
        (pdir / "2026-12-22.json").write_text(json.dumps(sample_patrol("2026-12-22", []), ensure_ascii=False), encoding="utf-8")
        out = io.StringIO()
        with redirect_stdout(out):
            code = distill_mod.main(["--state-dir", str(state), "--date", "2026-12-22", "--ui-doc", str(self.ui_doc)])
        self.assertEqual(code, 0)
        summary = json.loads(out.getvalue())
        self.assertEqual((summary["total_hard"], summary["added"]), (0, 0))
        self.assertTrue(Path(summary["candidates_md"]).is_file())

        bad = self.tmp / "bad.json"
        bad.write_text(json.dumps({"version": 99, "date": "2026-12-22", "hard": []}), encoding="utf-8")
        err = io.StringIO()
        with redirect_stderr(err):
            code = distill_mod.main(["--patrol", str(bad), "--out-dir", str(self.tmp / "out")])
        self.assertEqual(code, 1)
        self.assertIn("版本不受支持", err.getvalue())


if __name__ == "__main__":
    unittest.main()
