"""scripts/web_shots.py --stability (docs/testing.md 网页稳定性检查): which measurements of the page break its rules."""
from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
# 脚本不是包：按文件加载（它顶层只用标准库，Playwright、covey 的模块都在函数里才导入）
_SPEC = importlib.util.spec_from_file_location("web_shots", REPO / "scripts" / "web_shots.py")
web_shots = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(web_shots)


def look(**over):
    base = {"shift": 0.0, "sources": [], "scrolls": False, "overflows": False, "title_y": 24, "tabs": False, "input_px": 16.0,
            "viewport": "width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no", "touch_action": "pan-x pan-y"}
    return {**base, **over}


def steady():
    return {"desktop": {"board": look(), "hall": look(), "topic": look(input_px=13.0)},
            "phone": {"board": look(title_y=None, tabs=True), "topic": look(title_y=None), "running": look(title_y=None)}}


class StabilityRulesTest(unittest.TestCase):
    def test_a_steady_page_passes(self):
        self.assertEqual(web_shots.stability_problems(steady()), [])

    def test_a_first_screen_that_jumps_fails(self):
        looks = steady()
        looks["phone"]["topic"]["shift"] = web_shots.MAX_SHIFT + 0.01
        self.assertEqual(len(web_shots.stability_problems(looks)), 1)
        self.assertIn("phone topic: 首屏位移", web_shots.stability_problems(looks)[0])

    def test_titles_at_different_heights_fail_on_a_computer(self):
        looks = steady()
        looks["desktop"]["hall"]["title_y"] = 14
        self.assertIn("desktop: 各页标题高度不一样", web_shots.stability_problems(looks)[0])

    def test_a_phone_page_that_zooms_scrolls_or_has_small_input_fails(self):
        for change, words in ((("topic", "input_px", 14.0), "小于 16px"), (("topic", "tabs", True), "底部标签栏"),
                              (("board", "scrolls", True), "整页能上下滚"), (("board", "overflows", True), "横向溢出"),
                              (("running", "viewport", "width=device-width, initial-scale=1.0"), "没禁缩放"),
                              (("board", "touch_action", "auto"), "touch-action")):
            looks = steady()
            page, key, value = change
            looks["phone"][page][key] = value
            problems = web_shots.stability_problems(looks)
            self.assertTrue(problems and words in problems[0], (change, problems))

    def test_the_phone_board_keeps_its_tab_bar(self):
        looks = steady()
        looks["phone"]["board"]["tabs"] = False
        self.assertEqual(web_shots.stability_problems(looks), ["phone board: 看板没有底部标签栏"])


if __name__ == "__main__":
    unittest.main()
