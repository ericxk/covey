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

    def test_partial_patrol_never_claims_no_rules_needed_and_keeps_notes(self):
        # 仅量了 1/90 格、硬缺陷为空且带失败备注时，候选文稿不能写“无需补录”，候选 JSON 必须带 notes 与覆盖格数
        partial_path = self.tmp / "partial.json"
        partial = {
            "version": 1,
            "date": "2026-12-22",
            "matrix": {},
            "checked": 1,
            "hard": [],
            "notes": [f"lead 在 375x844 dark 没打开：Timeout {OPEN_ID}"],
        }
        partial_path.write_text(json.dumps(partial, ensure_ascii=False), encoding="utf-8")
        summary = distill_mod.distill(partial_path, self.tmp / "out-partial", ui_doc=self.ui_doc, now=1797900000.0)
        md = Path(summary["candidates_md"]).read_text(encoding="utf-8")
        payload = json.loads(Path(summary["candidates_json"]).read_text(encoding="utf-8"))
        self.assertIn("1 / 90", md)
        self.assertIn("未量全", md)
        self.assertNotIn("无需补录", md)
        self.assertNotIn(OPEN_ID, md)
        self.assertEqual(payload["expected_cells"], 90)
        self.assertFalse(payload["complete"])
        self.assertEqual(len(payload["notes"]), 1)
        self.assertIn("Timeout", payload["notes"][0])
        self.assertNotIn(OPEN_ID, payload["notes"][0])

        # 量满格数但仍有异常备注时，同样不下“无需补录”结论
        warn_path = self.tmp / "warn.json"
        warn_data = sample_patrol("2026-12-22", [], checked=12)
        warn_data["notes"] = ["plugins(插件详情) 在 375x844 light 没打开：Timeout"]
        warn_path.write_text(json.dumps(warn_data, ensure_ascii=False), encoding="utf-8")
        warn_sum = distill_mod.distill(warn_path, self.tmp / "out-warn", ui_doc=self.ui_doc, now=1797900000.0)
        warn_md = Path(warn_sum["candidates_md"]).read_text(encoding="utf-8")
        self.assertIn("12 / 12", warn_md)
        self.assertNotIn("无需补录", warn_md)

        # 量满格数且无备注、无硬缺陷时，才允许给出“无需补录”
        clean_path = self.tmp / "clean.json"
        clean_path.write_text(json.dumps(sample_patrol("2026-12-22", [], checked=12), ensure_ascii=False), encoding="utf-8")
        clean_sum = distill_mod.distill(clean_path, self.tmp / "out-clean", ui_doc=self.ui_doc, now=1797900000.0)
        clean_md = Path(clean_sum["candidates_md"]).read_text(encoding="utf-8")
        self.assertIn("12 / 12", clean_md)
        self.assertIn("无需补录", clean_md)

    def test_corrupted_ledger_lines_are_skipped_with_warnings(self):
        out_dir = self.tmp / "corrupt-out"
        p1 = self.tmp / "d1.json"
        row = {
            "key": "ui-italic-ui-plugins", "kind": "italic_ui", "scene": "plugins",
            "title": "插件中心：意外斜体文字", "sizes": ["375x844"], "themes": ["dark"],
            "cells": 1, "samples": ["em.a-badge 意外斜体"], "shot": "p.png",
        }
        p1.write_text(json.dumps(sample_patrol("2026-12-22", [row], checked=12), ensure_ascii=False), encoding="utf-8")
        s1 = distill_mod.distill(p1, out_dir, ui_doc=self.ui_doc, now=1797900000.0)
        ledger = Path(s1["ledger"])
        ledger.write_text(ledger.read_text(encoding="utf-8") + '{"version": 1, "date"\n123\n', encoding="utf-8")

        p2 = self.tmp / "d2.json"
        p2.write_text(json.dumps(sample_patrol("2026-12-23", [row], checked=12), ensure_ascii=False), encoding="utf-8")
        s2 = distill_mod.distill(p2, out_dir, ui_doc=self.ui_doc, now=1797986400.0)
        self.assertEqual((s2["added"], s2["reseen"]), (0, 1))
        self.assertEqual(len(s2["warnings"]), 2)
        payload2 = json.loads(Path(s2["candidates_json"]).read_text(encoding="utf-8"))
        self.assertEqual(len(payload2["warnings"]), 2)
        self.assertIn("损坏", Path(s2["candidates_md"]).read_text(encoding="utf-8"))

    def test_same_probe_defects_across_scenes_merge_into_single_rule_candidate(self):
        hard = [
            {
                "key": f"ui-italic-ui-{scene}", "kind": "italic_ui", "scene": scene,
                "title": f"{scene}：意外斜体文字", "sizes": ["375x844"], "themes": ["dark"],
                "cells": 2, "samples": [f"em.a-badge-{scene}"], "shot": f"{scene}.png",
            }
            for scene in ("plugins", "config", "board")
        ] + [
            {
                "key": "ui-bad-wrap-brief", "kind": "bad_wrap", "scene": "brief",
                "title": "brief：窄屏断词", "sizes": ["375x844"], "themes": ["light"],
                "cells": 2, "samples": ["div.b1", "div.b2", "div.b3"], "shot": "brief.png",
            },
            {
                "key": "ui-bad-wrap-lead", "kind": "bad_wrap", "scene": "lead",
                "title": "lead：窄屏断词", "sizes": ["375x844"], "themes": ["light"],
                "cells": 2, "samples": ["div.l1", "div.l2", "div.l3"], "shot": "lead.png",
            },
            {
                "key": "ui-bad-wrap-config", "kind": "bad_wrap", "scene": "config",
                "title": "config：窄屏断词", "sizes": ["375x844"], "themes": ["light"],
                "cells": 1, "samples": ["div.c1"], "shot": "config.png",
            },
            {
                "key": "ui-bad-wrap-quota", "kind": "bad_wrap", "scene": "quota",
                "title": "quota：窄屏断词", "sizes": ["375x844"], "themes": ["light"],
                "cells": 1, "samples": ["div.q1"], "shot": "quota.png",
            },
        ]
        p = self.tmp / "merge.json"
        p.write_text(json.dumps(sample_patrol("2026-12-22", hard, checked=12), ensure_ascii=False), encoding="utf-8")
        out_dir = self.tmp / "merge-out"
        s = distill_mod.distill(p, out_dir, ui_doc=self.ui_doc, now=1797900000.0)
        self.assertEqual((s["raw_hard"], s["total_hard"], s["added"], s["expanded"], s["ledger_entries"]), (7, 2, 2, 0, 2))
        payload = json.loads(Path(s["candidates_json"]).read_text(encoding="utf-8"))
        self.assertEqual([c["rule_clause"]["suggested_id"] for c in payload["candidates"]], ["U62", "U63"])
        self.assertEqual(payload["candidates"][0]["scenes"], ["plugins", "config", "board"])
        self.assertEqual(payload["candidates"][0]["phenomenon"]["cells"], 6)

        # 合并后的断词候选必须给 4 个场景各留至少 1 条带场景名的样本，不能让前两个场景把 config/quota 挤掉
        wrap_samples = payload["candidates"][1]["phenomenon"]["samples"]
        self.assertEqual(payload["candidates"][1]["scenes"], ["brief", "lead", "config", "quota"])
        for scene in ("brief", "lead", "config", "quota"):
            self.assertTrue(any(item.startswith(f"[{scene}] ") for item in wrap_samples), wrap_samples)

        # 次日新场景 quota 出现同探针 italic_ui：复用 U62 编号，账本补记新场景，文稿标明“同类规则，新场景”
        p_next = self.tmp / "merge2.json"
        p_next.write_text(json.dumps(sample_patrol("2026-12-23", [{
            "key": "ui-italic-ui-quota", "kind": "italic_ui", "scene": "quota",
            "title": "账号额度：意外斜体文字", "sizes": ["390x844"], "themes": ["dark"],
            "cells": 1, "samples": ["em.q"], "shot": "q.png",
        }], checked=12), ensure_ascii=False), encoding="utf-8")
        s_next = distill_mod.distill(p_next, out_dir, ui_doc=self.ui_doc, now=1797986400.0)
        self.assertEqual((s_next["added"], s_next["expanded"], s_next["reseen"]), (0, 1, 0))
        payload_next = json.loads(Path(s_next["candidates_json"]).read_text(encoding="utf-8"))
        cand_next = payload_next["candidates"][0]
        self.assertEqual(cand_next["rule_clause"]["suggested_id"], "U62")
        self.assertEqual(cand_next["status"], "new_scene")
        self.assertEqual(cand_next["new_scenes"], ["quota"])
        self.assertIn("同类规则，新场景（quota）", Path(s_next["candidates_md"]).read_text(encoding="utf-8"))
        ledger_rows = [json.loads(line) for line in Path(s_next["ledger"]).read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual(len(ledger_rows), 3)
        self.assertEqual(ledger_rows[-1]["event"], "new_scene")
        self.assertEqual(ledger_rows[-1]["added_scenes"], ["quota"])
        self.assertEqual(ledger_rows[-1]["scenes"], ["plugins", "config", "board", "quota"])

        # 同日重跑同一份新场景巡检：保持幂等，不再重复追加账本行
        s_again = distill_mod.distill(p_next, out_dir, ui_doc=self.ui_doc, now=1797986500.0)
        self.assertEqual((s_again["added"], s_again["expanded"], s_again["reseen"]), (0, 0, 1))
        self.assertEqual(len(Path(s_again["ledger"]).read_text(encoding="utf-8").splitlines()), 3)


if __name__ == "__main__":
    unittest.main()
