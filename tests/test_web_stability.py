"""scripts/web_shots.py --stability (docs/testing.md 网页稳定性检查): which measurements of the page break its rules."""
from __future__ import annotations

import importlib.util
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
# 脚本不是包：按文件加载（它顶层只用标准库，Playwright、covey 的模块都在函数里才导入）
_SPEC = importlib.util.spec_from_file_location("web_shots", REPO / "scripts" / "web_shots.py")
web_shots = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(web_shots)


def look(**over):
    base = {"feed_gap": None, "shift": 0.0, "sources": [], "scrolls": False, "overflows": False, "title_y": 24, "tabs": False, "input_px": 16.0,
            "viewport": "width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no", "touch_action": "pan-x pan-y"}
    return {**base, **over}


def steady():
    return {"desktop": {"board": look(), "hall": look(), "topic": look(input_px=13.0)},
            "phone": {"board": look(title_y=None, tabs=True), "topic": look(title_y=None), "running": look(title_y=None),
                      "topics": look(title_y=None, tabs=True), "settings": look(title_y=None, tabs=True)}}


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

    def test_a_page_whose_own_scroller_overflows_sideways_fails(self):
        # T1093：html、body 不滚，横向越界的是看板自己的滚动区（代发草稿撑宽了一行），手指能把整页左右拖
        looks = steady()
        looks["phone"]["board"]["wide"] = [".a-scroll.nb-scroll 840/390"]
        self.assertEqual(web_shots.stability_problems(looks), ["phone board: 页的滚动区横向溢出（.a-scroll.nb-scroll 840/390）"])
        looks["phone"]["board"]["wide"] = []
        self.assertEqual(web_shots.stability_problems(looks), [])

    def test_the_stability_data_has_drafts_wider_than_a_phone(self):
        self.assertIn("drafts", web_shots.STABLE_DATA)
        for box in ("nb-scroll", "tl-page", "feed", "st-wrap"):
            self.assertIn(box, web_shots.PAGE_SCROLLERS)

    def test_a_settings_control_cut_off_or_without_width_fails(self):
        # T1237：扩展一节的几行套在量成 0 宽的盒子（container-type:inline-size）里，控件全被裁掉，那一节只剩大片空白
        looks = steady()
        looks["desktop"]["config"] = look(cut=["input「触发词」 186px", "select「Harness」 260px"])
        self.assertEqual(web_shots.stability_problems(looks),
                         ["desktop config: 设置里的控件被裁掉或没有宽度（input「触发词」 186px；select「Harness」 260px）"])
        looks["desktop"]["config"]["cut"] = []
        self.assertEqual(web_shots.stability_problems(looks), [])
        self.assertIn("config", web_shots.STABLE_PAGES)
        self.assertIn(".st-wrap", web_shots.SETTINGS_CONTROLS)

    def test_the_stability_data_has_an_extension_section_in_config(self):
        # 量设置页控件的那份演示数据里要有扩展自己的一节（文字框和下拉都有），不然这条规矩量不到它
        self.assertIn("assist", web_shots.STABLE_DATA)
        with tempfile.TemporaryDirectory() as tmp:
            settings = web_shots.demo_assist(Path(tmp), 1_796_000_000.0)[0]["data"]
        sections = settings["config"]["extensions"]
        self.assertEqual(len(sections), 1)
        self.assertEqual({row["kind"] for row in sections[0]["rows"]}, {"text", "select"})

    def test_a_phone_first_level_page_keeps_its_tab_bar(self):
        for name in ("board", "topics", "settings"):
            looks = steady()
            looks["phone"][name] = look(title_y=None, tabs=False)
            self.assertEqual(web_shots.stability_problems(looks), [f"phone {name}: 一级页没有底部标签栏"])

    def test_a_short_conversation_starts_at_the_top(self):
        # T1070：消息少时对话贴底排，内容压在输入框上面、顶上空一大块
        looks = steady()
        looks["desktop"]["topic"]["feed_gap"] = 16
        looks["phone"]["running"]["feed_gap"] = None  # 对话满了一屏：不量
        self.assertEqual(web_shots.stability_problems(looks), [])
        looks["desktop"]["hall"]["feed_gap"] = 520
        self.assertEqual(web_shots.stability_problems(looks), ["desktop hall: 对话不满一屏却没从顶上排，上面空了 520px"])

    def test_every_route_of_the_page_is_measured(self):
        self.assertTrue({"topics", "settings", "projects", "search", "new", "schedules"} <= set(web_shots.STABLE_PAGES))
        self.assertTrue({"topic", "running", "hall", "lead", "brief"} <= set(web_shots.STABLE_PAGES))
        # 专项简报自己竖着滚（.bo-page）：手机上它横向越界过，整页能左右拖
        self.assertIn(".bo-page", web_shots.PAGE_SCROLLERS)
        self.assertTrue(set(web_shots.PHONE_FIRST) <= set(web_shots.STABLE_PAGES))

    def test_console_errors_and_narrow_viewport_fail_stability(self):
        looks = steady()
        looks["narrow"] = {"board": look(), "hall": look()}
        self.assertEqual(web_shots.stability_problems(looks), [])
        looks["narrow"]["hall"]["console_errors"] = ["TypeError: demo boom"]
        problems = web_shots.stability_problems(looks)
        self.assertEqual(len(problems), 1)
        self.assertIn("控制台有 1 条报错", problems[0])

    def test_scale_fixture_matches_target_cardinality(self):
        items = web_shots.demo_scale_items(1_796_000_000.0)
        projects = [it for it in items if it["type"] == "project"]
        topics = [it for it in items if it["type"] == "topic" and it["data"].get("kind") == "topic"]
        butler_turns = [it for it in items if it["type"] == "turn" and it["data"].get("topic_key") != web_shots.SCALE_RUNNING_ID
                        and not it["data"].get("topic_key", "").startswith("sc")]
        running_turns = [it for it in items if it["type"] == "turn" and it["data"].get("topic_key") == web_shots.SCALE_RUNNING_ID
                         and it["data"].get("role") == "agent"]
        self.assertEqual(len(projects), web_shots.SCALE_COUNTS["projects"] - 1)
        self.assertEqual(len(topics), web_shots.SCALE_COUNTS["topics"] - 6)
        self.assertEqual(len(butler_turns), web_shots.SCALE_COUNTS["butler_turns"])
        self.assertEqual(len(running_turns), 1)
        self.assertEqual(running_turns[0]["data"]["total_steps"], web_shots.SCALE_COUNTS["running_steps"])
        self.assertEqual(set(web_shots.SCALE_SIZES), {"desktop", "narrow", "phone"})
        self.assertEqual(set(web_shots.SCALE_SWITCHES), {"desktop", "narrow", "phone"})


class RouteSpy:
    """A Playwright route as static_router sees it: the request's URL, and what was done with it."""
    def __init__(self, url):
        self.request = type("Request", (), {"url": url})()
        self.done = None

    def continue_(self):
        self.done = ("server",)

    def fulfill(self, **how):
        self.done = ("file", Path(how["path"]).name) if "path" in how else ("status", how["status"])


class CompareTest(unittest.TestCase):
    """--against (docs/testing.md 改样式不改样子): the older build's files, the same server's API, and what counts as a change."""

    def test_the_older_build_answers_for_the_page_and_the_server_for_the_api(self):
        import tempfile
        with tempfile.TemporaryDirectory() as older:
            older = Path(older).resolve()
            (older / "assets").mkdir()
            (older / "index.html").write_text("<!doctype html>")
            (older / "assets" / "index-old.css").write_text("")
            (older / "manifest.webmanifest").write_text("{}")
            serve = web_shots.static_router(older)
            for url, done in (("http://127.0.0.1:1/api/snapshot", ("server",)), ("http://127.0.0.1:1/openapi/sync/upsert", ("server",)),
                              ("http://127.0.0.1:1/healthz", ("server",)), ("http://127.0.0.1:1/assets/index-old.css", ("file", "index-old.css")),
                              ("http://127.0.0.1:1/manifest.webmanifest", ("file", "manifest.webmanifest")),
                              ("http://127.0.0.1:1/topics/abc?x=1", ("file", "index.html")), ("http://127.0.0.1:1/", ("file", "index.html")),
                              ("http://127.0.0.1:1/assets/index-new.js", ("status", 404)),
                              ("http://127.0.0.1:1/../../etc/passwd", ("file", "index.html"))):
                route = RouteSpy(url)
                serve(route)
                self.assertEqual(route.done, done, url)

    def test_the_same_styles_are_no_change_and_a_different_one_says_which_property(self):
        prints = [["div.cv", "a1"], ["i.dot", "b2"]]
        self.assertEqual(web_shots.style_changes(prints, [list(p) for p in prints], None, None), {})
        changed = web_shots.style_changes(prints, [["div.cv", "a1"], ["i.dot", "c3"]],
                                          lambda at: [{"color": "red", "width": "4px"}] * len(at),
                                          lambda at: [{"color": "blue", "width": "4px"}] * len(at))
        self.assertEqual(changed, {"elements": 1, "first": [{"element": "i.dot", "props": {"color": ["red", "blue"]}}]})

    @unittest.skipUnless(importlib.util.find_spec("PIL"), "needs Pillow")
    def test_an_antialiased_edge_a_step_off_is_no_change_and_more_is(self):
        import tempfile
        from PIL import Image
        with tempfile.TemporaryDirectory() as scratch:
            old, new = Path(scratch) / "old.png", Path(scratch) / "new.png"
            Image.new("RGB", (8, 6), (40, 80, 120)).save(old)
            for color, changed in (((40, 80, 120), None), ((42, 79, 120), None), ((40, 80, 123), 1)):
                image = Image.new("RGB", (8, 6), (40, 80, 120))
                image.putpixel((5, 2), color)
                image.save(new)
                seen = web_shots.picture_change(old, new)
                self.assertEqual(None if seen is None else seen[0], changed, color)
            self.assertEqual(seen[1], (5, 2, 6, 3))

    def test_words_that_moved_say_where(self):
        self.assertIsNone(web_shots.text_change("看板\n刚刚", "看板\n刚刚"))
        self.assertEqual(web_shots.text_change("看板\n最近使用 05:52", "看板\n最近使用 05:53"), ["最近使用 05:52", "最近使用 05:53"])
        self.assertEqual(web_shots.text_change("看板", "看板\n多一行"), ["1 行", "2 行"])

    def test_different_elements_are_a_change_of_the_page_not_of_its_styles(self):
        changed = web_shots.style_changes([["div.cv", "a1"]], [["div.cv", "a1"], ["i.dot", "b2"]], None, None)
        self.assertIn("元素不一样", changed["dom"])
        self.assertEqual(changed["where"], [])


if __name__ == "__main__":
    unittest.main()
