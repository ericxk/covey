"""scripts/daily_ui_patrol.py without a browser: what the looks of the heavy scenes come to (one hard defect per check
and scene, one candidate fix per check ranked by what it touches), cleaned, in the shape core/health_scan.py
``ui_patrol`` reads; old screenshot folders go, nothing else; the arguments it refuses. The page itself is opened by the
patrol's own run (docs/testing.md 每日 UI 巡检)."""
from __future__ import annotations

import contextlib
import datetime as dt
import importlib.util
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from covey.core import health_scan as hs

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("daily_ui_patrol_script", REPO / "scripts" / "daily_ui_patrol.py")
patrol = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = patrol  # Its dataclass looks its module up by name.
_spec.loader.exec_module(patrol)

OPEN_ID = "ou_" + "0123456789abcdef" * 2
DATE = "2026-12-18"


def look(scene, size, theme, shot="", **found):
    return patrol.Look(scene, size, theme, tuple((kind, tuple(places)) for kind, places in found.items()), shot)


class DefectsTest(unittest.TestCase):
    def test_one_defect_per_check_and_scene_with_where_it_showed(self):
        looks = [look("brief", "390x844", "light", "brief-390x844-light.png", overflow=["div.a 伸出屏幕 20px"]),
                 look("brief", "375x844", "dark", "brief-375x844-dark.png",
                      overflow=["div.a 伸出屏幕 35px", "div.b 伸出屏幕 4px"]),
                 look("brief", "375x844", "light", overflow=["div.a 伸出屏幕 35px"]),
                 look("brief", "1440x900", "light"),
                 look("question", "390x844", "dark", button_text=[f"button.opt「{OPEN_ID}」 字伸出 300px"])]
        hard = patrol.defects(looks)
        self.assertEqual([row["key"] for row in hard], ["ui-overflow-brief", "ui-button-text-question"])
        brief = hard[0]
        self.assertEqual((brief["sizes"], brief["themes"], brief["count"]), (["390x844", "375x844"], ["light", "dark"], 2))
        self.assertEqual(brief["title"], "专项简报：横向溢出（手机 390、手机 375）")
        self.assertEqual(brief["shot"], "brief-390x844-light.png")
        self.assertEqual(hard[1]["title"], "长选项问题卡：按钮文字溢出（手机 390，深色）")
        self.assertNotIn(OPEN_ID, json.dumps(hard, ensure_ascii=False))

    def test_samples_are_few_distinct_and_cut_saying_so(self):
        places = [f"li.row{i} " + "长" * 200 for i in range(6)]
        hard = patrol.defects([look("topics", "1440x900", "dark", long_list=places)])
        samples = hard[0]["samples"]
        self.assertEqual(len(samples), patrol.SAMPLES + 1)
        self.assertEqual(samples[-1], f"…另 {6 - patrol.SAMPLES} 种")
        self.assertTrue(all(len(sample) <= patrol.SAMPLE_CHARS for sample in samples))
        self.assertTrue(samples[0].endswith("…"))

    def test_a_scene_that_found_nothing_has_no_defect(self):
        self.assertEqual(patrol.defects([look("board", "1440x900", "light", overflow=[], page_error=[])]), [])


class CandidatesTest(unittest.TestCase):
    def test_one_fix_per_check_ranked_by_what_it_touches(self):
        looks = [look(scene, size, theme, overflow=["x"]) for scene in ("brief", "timeline", "answer")
                 for size in ("390x844", "375x844") for theme in patrol.THEMES]
        looks += [look("hall", "1440x900", "dark", page_error=["控制台报错：boom"]),
                  look("question", "390x844", "dark", button_text=["y"])]
        rows = patrol.candidates(patrol.defects(looks))
        self.assertEqual([row["key"] for row in rows], ["ui-fix-overflow", "ui-fix-page-error", "ui-fix-button-text"])
        self.assertEqual(rows[0]["weight"], 3 * 12)
        self.assertEqual(rows[0]["title"], "一次修掉横向溢出：专项简报、简报脉络图 等 3 个页面")
        self.assertIn("手机 390、手机 375 上实测到 12 处", rows[0]["why"])
        self.assertTrue(all(len(row["title"]) <= patrol.TITLE_CHARS and len(row["why"]) <= patrol.WHY_CHARS
                            for row in rows))


class ReportTest(unittest.TestCase):
    def setUp(self):
        self.state = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.state)

    def test_the_health_scan_reads_what_it_writes(self):
        looks = [look("question", "390x844", "dark", button_text=["button.opt 字伸出 300px"]),
                 look("timeline", "375x844", "dark", contrast=["b 对比度 2.57"])]
        found = patrol.report(looks, date=DATE, generated_at=f"{DATE}T06:02:00+08:00", checked=len(looks),
                              shots=f"ui-patrol/{DATE}", notes=[f"brief 没打开：{OPEN_ID}"], took_ms=5)
        folder = self.state / patrol.FOLDER
        folder.mkdir(parents=True)
        (folder / DATE).mkdir()
        (folder / f"{DATE}.json").write_text(json.dumps(found, ensure_ascii=False))
        taken, wrong = hs.ui_patrol(self.state, DATE)
        self.assertEqual(wrong, [])
        self.assertEqual((taken["section"]["hard_total"], taken["section"]["at"], taken["section"]["pages"]),
                         (2, "06:02", len(patrol.SCENES)))
        self.assertEqual([row["key"] for row in taken["candidates"]], ["ui-fix-button-text", "ui-fix-contrast"])
        self.assertNotIn(OPEN_ID, json.dumps(found, ensure_ascii=False))

    def test_old_screenshot_folders_go_and_nothing_else(self):
        folder = self.state / patrol.FOLDER
        today = dt.date.fromisoformat(DATE)
        for days in (0, patrol.KEEP_DAYS, patrol.KEEP_DAYS + 1, 40):
            (folder / (today - dt.timedelta(days=days)).isoformat()).mkdir(parents=True)
        (folder / "notes").mkdir()
        (folder / "2026-11-01.json").write_text("{}")
        self.assertEqual(patrol.prune(folder, today), 2)
        self.assertEqual(sorted(path.name for path in folder.iterdir()),
                         ["2026-11-01.json", (today - dt.timedelta(days=patrol.KEEP_DAYS)).isoformat(), DATE, "notes"])
        self.assertEqual(patrol.prune(self.state / "nothing-here", today), 0)

    def test_it_takes_one_place_to_write_and_a_build_that_is_there(self):
        for args in ([], ["--state-dir", str(self.state), "--out", str(self.state / "x.json")]):
            with self.subTest(args), self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                patrol.main(["--build", str(self.state), *args])
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()) as err:
            patrol.main(["--build", str(self.state), "--state-dir", str(self.state)])
        self.assertIn("build it first", err.getvalue())


if __name__ == "__main__":
    unittest.main()
