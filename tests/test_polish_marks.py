"""One look across the cards (docs/ui.md 1 第 5 条, 反例清单第 2 条): no frame inside a frame, one body padding at the
sides, and a state said by its word or its coloured dot, never by a coloured emoji."""
from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from support import REPO  # noqa: E402

from covey.cards import answer_card, app_setup, dispatch_card, elements, node_cards, project_card  # noqa: E402

# The status marks the card templates drew as colour emoji (the 2026-12 audit's list); a model's answer keeps its own.
STATUS_EMOJI = "✅⏳📌🟠🔴🟢📁📂📦❌📡⏹💤▶🏁🔗"
# node_cards keeps the marker of ``machine_lines``' data line (app/web/web_panels.py reads it); the card draws a dot.
MARKER_FILES = {"node_cards.py"}


def framed(element):
    return element.get("tag") == "collapsible_panel" and bool(element.get("border"))


class NoFrameInFrameTest(unittest.TestCase):
    def test_the_answer_cards_parts_have_no_frame_inside_the_details_fold(self):
        files = elements.markdown_panel(answer_card.ARTIFACTS_ID, "产物 2 个 · a.md 等", "- a\n- b", quiet=True)
        change = {"commit": "a6bc148d38ce8c230e96e", "deployed": "第 322 代", "verified": "全量测试通过"}
        parts = answer_card.tail(files, change=change)
        outer = next(part for part in parts if part.get("element_id") == answer_card.DETAILS_ID)
        self.assertTrue(framed(outer))
        inner = outer["elements"]
        self.assertEqual({part.get("element_id") for part in inner}, {answer_card.ARTIFACTS_ID, answer_card.CHANGE_ID})
        self.assertFalse([part for part in inner if framed(part)])
        self.assertTrue(all(part.get("padding") for part in inner))  # The indent stays.

    def test_a_fold_alone_keeps_its_frame(self):
        files = elements.markdown_panel(answer_card.ARTIFACTS_ID, "产物 1 个", "- a", quiet=True)
        self.assertTrue(framed(answer_card.tail(files)[0]))

    def test_unframed_copies_and_reaches_nested_folds(self):
        inner = elements.collapsible("b", "b", [elements.md("x")])
        outer = [elements.collapsible("a", "a", [inner])]
        shown = elements.unframed(outer)
        self.assertFalse(framed(shown[0]) or framed(shown[0]["elements"][0]))
        self.assertTrue(framed(outer[0]) and framed(inner))  # The input is not changed.

    def test_the_settings_more_fold_holds_unframed_rows(self):
        from covey.cards import butler_panel
        row = elements.collapsible("set_provider_r1", "供应商", [elements.md("x")])
        fold = butler_panel.more_fold("butler", [type("S", (), {"label": "供应商"})()], lambda settings: [row], stamp="r1")
        self.assertTrue(framed(fold))
        self.assertFalse(framed(fold["elements"][0]))

    def test_a_sub_task_panel_in_the_trace_has_no_frame(self):
        source = (REPO / "covey" / "cards" / "trace_view.py").read_text(encoding="utf-8")
        self.assertRegex(source, r'markdown_panel\("sub_".*border=False\)')


class BodyPaddingTest(unittest.TestCase):
    def test_a_panel_and_its_title_bar_have_the_same_sides(self):
        head = elements.panel_header("usage", "用量")
        built = elements.styled_panel(head, [elements.md("x")], "用量")
        self.assertEqual(built["header"]["padding"], "10px 12px 0px 12px")
        self.assertEqual(built["body"]["padding"], "6px 12px 12px 12px")

    def test_no_card_pads_its_sides_by_14px(self):
        found = []
        for path in sorted((REPO / "covey" / "cards").glob("*.py")):
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if re.search(r"padding\W+\d+px \d+px \d+px \d+px", line) and re.search(r"\d+px 14px", line):
                    found.append(f"{path.name}:{number}")
        self.assertEqual(found, [])


class StatusMarksTest(unittest.TestCase):
    def test_no_card_template_draws_a_status_emoji(self):
        found = []
        for path in sorted((REPO / "covey" / "cards").glob("*.py")):
            if path.name in MARKER_FILES:
                continue
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if line.lstrip().startswith("#"):
                    continue
                if any(mark in line for mark in STATUS_EMOJI):
                    found.append(f"{path.name}:{number}")
        self.assertEqual(found, [])

    def test_a_settled_line_leads_with_its_state_word(self):
        done = dispatch_card.settled_card(dispatch_card.DONE, "请求", url="https://example.invalid/x")
        stopped = dispatch_card.settled_card(dispatch_card.STOPPED, "请求")
        failed = dispatch_card.settled_card(dispatch_card.FAILED, "请求", reason="后端退出")
        text = json.dumps([done, stopped, failed], ensure_ascii=False)
        self.assertIn("做完 · 结论在下方", text)
        self.assertIn("**已停止**", text)
        self.assertIn("**停住了 · 后端退出**", text)
        self.assertFalse([mark for mark in STATUS_EMOJI + "⚠" if mark in text])
        self.assertEqual(project_card.settled_card("专项")["config"]["summary"]["content"].split(" · ")[0], "做完")

    def test_the_setup_steps_are_coloured_dots(self):
        lines = app_setup.step_lines({"login": "done", "read": "doing", "manifest": "failed", "menu": "skipped"}).split("\n")
        self.assertIn("color='green'", lines[0])
        self.assertIn("color='blue'", lines[1])
        self.assertIn("color='red'", lines[2])
        self.assertTrue(lines[3].endswith("（跳过）"))
        self.assertFalse([mark for line in lines for mark in "✅⏳❌▫️➖" if mark in line])

    def test_a_machine_line_becomes_the_dot_of_its_state(self):
        for mark, color in (("🟢", "green"), ("🟠", "orange"), ("🔴", "red"), ("⚪", "grey")):
            shown = node_cards.dotted(f"{mark} gpu1 · CPU 12%")
            self.assertIn(f"color='{color}'", shown)
            self.assertTrue(shown.endswith(" gpu1 · CPU 12%"))
        self.assertEqual(node_cards.dotted("gpu1 · 没有标记"), "gpu1 · 没有标记")

    def test_the_stream_status_has_no_emoji_and_the_slim_start_still_reads_it(self):
        from covey.cards.review import render_stream_status
        from covey.cards.task_status import slim_start
        text = render_stream_status(None, "已入队", ["a"])
        self.assertFalse([mark for mark in STATUS_EMOJI if mark in text])
        self.assertEqual(slim_start(text), ("已入队\na", ""))


if __name__ == "__main__":
    unittest.main()
