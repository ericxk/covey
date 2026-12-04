"""图解 (docs/configuration.md 图解): ``covey figure`` (core/figure.py, core/figure_shot.py) makes the pictures, the
pictures of a reply's figure go up before its card (feishu/outgoing_images.py figure_images), the card draws the picture
with a button for each state (cards/rich_body.py) and a click shows that state's picture (app/clicks/figure_flip.py)
on the card kept by its message (app/kept_cards.py); COVEY_FIGURES only tells the model (app/prompts.py)."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app import kept_cards, prompts
from covey.app.clicks import figure_flip
from covey.app.turns import answer_cards
from covey.cards import rich_body
from covey.cards.review import answer_card
from covey.core import browser_env, figure, rich_md
from covey.feishu import outgoing_images

FENCE = "```"
SHOT_PYTHON = browser_env.playwright_python()
BROWSERS = browser_env.browsers_dir().is_dir()  # Chromium where Playwright looks for it.


def figure_text(*rows, caption="batch size 和算术强度"):
    return "讲一句。\n\n" + "\n".join([FENCE + "figure", caption, *rows, FENCE]) + "\n\n后面一句。"


def walk(node):
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from walk(value)


class RenderArgsTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.dir, ignore_errors=True))
        self.fragment = self.dir / "batch.html"
        self.fragment.write_text('<div class="fig">x</div>', encoding="utf-8")

    def test_states_are_the_values_each_its_png_beside_the_fragment(self):
        states, pick = figure.states_of(self.fragment, "b=1,32,128", "32")
        self.assertEqual([s.label for s in states], ["1", "32", "128"])
        self.assertEqual([s.png.name for s in states], ["batch-1.png", "batch-2.png", "batch-3.png"])
        self.assertEqual(pick, 1)
        one, pick = figure.states_of(self.fragment)
        self.assertEqual((one[0].label, one[0].png.name, pick), ("", "batch.png", 0))

    def test_bad_states_are_refused_with_what_to_write(self):
        for vary, default in (("b=1", ""), ("b=" + ",".join(map(str, range(7))), ""), ("b=1,1", ""), ("1b=1,2", ""),
                              ("b=1,", ""), ("b=1,2", "3"), ("b=一二三四五六七八九,2", ""), ("b=a|b,c", "")):
            with self.subTest(vary=vary), self.assertRaises(figure.FigureError) as caught:
                figure.states_of(self.fragment, vary, default)
            self.assertEqual(caught.exception.code, 2)
        with self.assertRaises(figure.FigureError):
            figure.states_of(self.fragment, "", "1")  # --default without --vary.

    def test_the_block_is_the_one_rich_md_reads(self):
        states, pick = figure.states_of(self.fragment, "b=1,128", "128")
        text = figure.block("说明 | 带竖线", states, pick)
        found = [b for b in rich_md.blocks(text) if b.kind == rich_md.FIGURE][0]
        self.assertEqual(found.caption, "说明 | 带竖线")
        self.assertEqual(found.states, (("1", str(states[0].png)), ("128", str(states[1].png))))
        self.assertEqual(found.pick, 1)
        single, _ = figure.states_of(self.fragment)
        self.assertEqual(rich_md.blocks(figure.block("一张", single, 0))[0].states, (("", str(single[0].png)),))

    def test_what_stops_a_render_says_so_before_any_browser(self):
        whole = self.dir / "page.html"
        whole.write_text("<html><body>x</body></html>", encoding="utf-8")
        cases = [(whole, "说明", {}, "片段只写"), (self.fragment, " ", {}, "--caption"),
                 (self.fragment, "说明", {"python": None}, "Playwright"),
                 (self.fragment, "说明", {"python": "/bin/true", "chinese": False}, "中文字体")]
        for path, caption, env, words in cases:
            with self.subTest(words=words), \
                    mock.patch.object(browser_env, "playwright_python", return_value=env.get("python", "/bin/true")), \
                    mock.patch.object(figure, "system_has_chinese", return_value=env.get("chinese", True)), \
                    mock.patch.object(figure, "shoot") as shoot, self.assertRaises(figure.FigureError) as caught:
                figure.render(path, caption, data_root=self.dir)
            self.assertIn(words, str(caught.exception))
            self.assertEqual(caught.exception.code, 2)
            shoot.assert_not_called()

    def test_each_state_is_a_page_with_its_value_and_a_shot_error_fails_the_render(self):
        pages = []

        def shoot(found, conf, python, timeout):
            pages.extend(found)
            return [{"png": page["png"], "ok": True, "warnings": ["1 处文字小于 11px"] if n == 0 else []}
                    for n, page in enumerate(found)]

        (self.dir / "fonts").mkdir()
        (self.dir / "fonts" / "Sans.ttf").write_bytes(b"font")
        with mock.patch.object(browser_env, "playwright_python", return_value="/bin/true"), \
                mock.patch.object(figure, "shoot", side_effect=shoot) as called:
            shown, warnings = figure.render(self.fragment, "说明", "b=1,2", "2", data_root=self.dir)
        self.assertIn('window.FIG = {"b": "1", "theme": "light"}', pages[0]["html"])
        self.assertIn('window.FIG = {"b": "2", "theme": "light"}', pages[1]["html"])
        self.assertIn("--hl:", pages[0]["html"])  # The stylesheet first.
        conf = called.call_args.args[1]
        self.assertIn(str(self.dir / "fonts"), conf.read_text())  # The data root's fonts through fontconfig.
        self.assertEqual(warnings, ["1：1 处文字小于 11px"])
        self.assertTrue(shown.startswith(FENCE + "figure\n说明\n1 | "))
        self.assertIn(" | 默认", shown.splitlines()[3])
        with mock.patch.object(browser_env, "playwright_python", return_value="/bin/true"), \
                mock.patch.object(figure, "shoot", return_value=[{"png": "x", "ok": False, "error": "图里的脚本报错：boom"}]), \
                self.assertRaises(figure.FigureError) as caught:
            figure.render(self.fragment, "说明", data_root=self.dir)
        self.assertEqual((caught.exception.code, str(caught.exception)), (1, "图里的脚本报错：boom"))

    def test_guide_and_help_run_from_the_entry(self):
        with mock.patch("sys.stdout") as out:
            self.assertEqual(figure.main(["guide"]), 0)
        self.assertIn("covey figure render", "".join(call.args[0] for call in out.write.call_args_list))


@unittest.skipUnless(SHOT_PYTHON and BROWSERS and Path("/etc/fonts/fonts.conf").exists(), "no Playwright with its browser here")
class ShotTest(unittest.TestCase):
    """The real browser: a figure draws, reads no file and reaches no network, and a page that never loads is stopped."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.dir, ignore_errors=True))

    def shoot(self, body, **kw):
        path = self.dir / "probe.html"
        path.write_text(body, encoding="utf-8")
        with mock.patch.object(figure, "system_has_chinese", return_value=True), \
                mock.patch.dict(os.environ, {"FONTCONFIG_FILE": "/etc/fonts/fonts.conf"}):
            return figure.render(path, "探测", data_root=self.dir, **kw)

    def test_a_figure_is_drawn_without_files_or_network(self):
        body = ('<div class="fig"><div id="o">start</div><img id="im" src="file:///etc/hostname"></div><script>'
                "const o = document.getElementById('o'); const say = s => o.dataset.seen = (o.dataset.seen || '') + s;"
                "fetch('file:///etc/hostname').then(() => say('F')).catch(() => say('f'));"
                "fetch('https://example.com/').then(() => say('N')).catch(() => say('n'));"
                "document.getElementById('im').onload = () => say('I'); document.getElementById('im').onerror = () => say('i');"
                "</script>")
        shown, _ = self.shoot(body)
        png = self.dir / "probe.png"
        self.assertTrue(png.read_bytes().startswith(b"\x89PNG"))
        self.assertIn(str(png), shown)

    def test_a_script_that_never_ends_is_stopped(self):
        with mock.patch.object(figure, "PAGE_MS", 2000), self.assertRaises(figure.FigureError) as caught:
            self.shoot('<div class="fig">x</div><script>while (true) {}</script>')
        self.assertIn("出图失败", str(caught.exception))

    def test_a_script_error_fails_the_render(self):
        with self.assertRaises(figure.FigureError) as caught:
            self.shoot('<div class="fig">x</div><script>nope();</script>')
        self.assertIn("脚本报错", str(caught.exception))


class UploadTest(unittest.TestCase):
    def test_local_pictures_go_up_once_a_failed_state_is_left_out_none_left_is_the_caption(self):
        with tempfile.TemporaryDirectory() as directory:
            a, b = Path(directory) / "a.png", Path(directory) / "b.png"
            a.write_bytes(b"a")
            b.write_bytes(b"b")
            text = figure_text(f"1 | {a}", f"2 | {b} | 默认", f"3 | {a}", f"4 | {directory}/gone.png")
            with mock.patch.object(outgoing_images, "upload_image", side_effect=lambda p, _: "img_a" if p == a else None) as up:
                out = outgoing_images.figure_images(text, "p")
            self.assertEqual(up.call_count, 2)  # a once, b once; gone.png is no file.
            found = [x for x in rich_md.blocks(out) if x.kind == rich_md.FIGURE][0]
            self.assertEqual(found.states, (("1", "img_a"), ("3", "img_a")))
            self.assertEqual(found.pick, 0)  # The one shown first did not go up: the first left.
            self.assertTrue(out.startswith("讲一句。") and out.endswith("后面一句。"))
            with mock.patch.object(outgoing_images, "upload_image", return_value=None):
                self.assertEqual(outgoing_images.figure_images(text, "p"), "讲一句。\n\nbatch size 和算术强度\n\n后面一句。")
        self.assertEqual(outgoing_images.figure_images("没有图解", "p"), "没有图解")

    def test_the_task_card_path_uploads_figures_too(self):
        with mock.patch.object(outgoing_images, "figure_images", return_value="改过") as done:
            self.assertEqual(outgoing_images.prepare_outgoing_markdown_images("原文", "p"), "改过")
        done.assert_called_once_with("原文", "p")


class CardTest(unittest.TestCase):
    def test_a_figure_is_its_picture_its_state_buttons_and_its_caption(self):
        text = figure_text("1 | img_a", "32 | img_b", "一二三四五六七八九 | img_c | 默认", "4 | /local/d.png")
        elements = rich_body.reply_elements(text, "ans")
        picture = next(e for e in walk(elements) if e.get("tag") == "img")
        self.assertEqual((picture["element_id"], picture["img_key"], picture["scale_type"]), ("ans_g0", "img_c", "fit_horizontal"))
        buttons = rich_body.figure_buttons(elements)
        self.assertEqual([b["text"]["content"] for b in buttons], ["1", "32", "一二三四五六七…"])  # Not uploaded: no button.
        self.assertEqual([b["type"] for b in buttons], ["text", "text", "primary"])
        self.assertEqual(buttons[0]["behaviors"][0]["value"], {"kind": "bridge_figure", "fig": "ans_g0", "key": "img_a"})
        self.assertIn("batch size 和算术强度", elements[-2]["content"])
        self.assertEqual(sum(1 for e in walk(elements) if e.get("tag") == "button" and e.get("type") == "primary"), 1)

    def test_one_picture_has_no_button_and_none_uploaded_is_its_caption(self):
        one = rich_body.reply_elements(figure_text("img_a"), "ans")
        self.assertEqual(rich_body.figure_buttons(one), [])
        self.assertTrue(any(e.get("tag") == "img" for e in walk(one)))
        none = rich_body.reply_elements(figure_text("1 | /local/a.png", "2 | /local/b.png"), "ans")
        self.assertFalse(any(e.get("tag") == "img" for e in walk(none)))
        self.assertIn("batch size 和算术强度", json.dumps(none, ensure_ascii=False))

    def test_one_text_cards_show_the_first_picture_and_words_show_the_caption(self):
        text = figure_text("1 | img_a", "2 | img_b | 默认")
        self.assertIn("![图解](img_b)", rich_md.card_markdown(text))
        self.assertNotIn("/local", rich_md.card_markdown(figure_text("1 | /local/a.png", "2 | img_b")).split("![")[0])
        self.assertIn("batch size 和算术强度（图解）", rich_md.plain(text))

    def test_an_answer_card_with_state_buttons_can_be_written_again(self):
        built = answer_card(figure_text("1 | img_a", "2 | img_b"), "摘要")
        self.assertTrue(built["config"]["update_multi"])
        plain = answer_card("只有字", "摘要")
        self.assertFalse(plain.get("config", {}).get("update_multi", False))


class FlipTest(unittest.TestCase):
    def card(self):
        return answer_card(figure_text("1 | img_a", "2 | img_b | 默认", "3 | img_c"), "摘要")

    def test_flipped_shows_the_picture_and_chooses_its_button(self):
        card = self.card()
        picture_id = next(e for e in walk(card) if e.get("tag") == "img")["element_id"]
        done = figure_flip.flipped(card, picture_id, "img_c")
        self.assertEqual(next(e for e in walk(done) if e.get("tag") == "img")["img_key"], "img_c")
        self.assertEqual([b["type"] for b in rich_body.figure_buttons(done)], ["text", "text", "primary"])
        self.assertEqual(next(e for e in walk(card) if e.get("tag") == "img")["img_key"], "img_b")  # Its input untouched.
        self.assertIsNone(figure_flip.flipped(card, picture_id, "img_other"))
        self.assertIsNone(figure_flip.flipped(card, "nope_g0", "img_c"))

    def test_a_click_writes_the_kept_card_again_and_keeps_it(self):
        card = self.card()
        picture_id = next(e for e in walk(card) if e.get("tag") == "img")["element_id"]
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            messenger = mock.Mock()
            messenger.patch_card.return_value = True
            feature = figure_flip.FigureFlip(SimpleNamespace(log=lambda *_: None), messenger)
            ctx = SimpleNamespace(state_dir=state, profile="p")
            raw = {"kind": "bridge_figure", "fig": picture_id, "key": "img_a"}
            self.assertIsNone(feature.claim(ctx, {}, {"kind": "other"}, True))
            self.assertEqual(feature.claim(ctx, {"message_id": "om_1"}, raw, False), "owner_only")
            self.assertEqual(feature.claim(ctx, {}, raw, True), "figure_stale")
            with mock.patch("covey.app.clicks.figure_flip.after_ack", lambda call: call()):
                self.assertEqual(feature.claim(ctx, {"message_id": "om_1"}, raw, True), "figure_flip")  # Not kept.
                messenger.patch_card.assert_not_called()
                kept_cards.remember(state, "om_0", {"body": {"elements": []}}, "job-1")  # Nothing a click changes.
                self.assertFalse(kept_cards.path_of(state, "om_0").exists())
                kept_cards.remember(state, "om_1", card, "job-1")
                answer_cards.register(state, "job-1", "answer", "om_1", {**card, "marker": "产物"}, "done")
                feature.claim(ctx, {"message_id": "om_1"}, raw, True)
            sent = messenger.patch_card.call_args.args[2]
            self.assertEqual(sent["marker"], "产物")  # The copy its 产物 are kept in is the one written.
            self.assertEqual(next(e for e in walk(sent) if e.get("tag") == "img")["img_key"], "img_a")
            self.assertEqual(next(e for e in walk(answer_cards.kept_card(state, "job-1", "om_1"))
                                  if e.get("tag") == "img")["img_key"], "img_a")


class WebTest(unittest.TestCase):
    """What the page gets of a figure (app/web/web_collect.py figure_words, data contract v65)."""

    def words(self, text, page_figures, images):
        from covey.app.web.web_collect import Collector

        me = SimpleNamespace(shared=SimpleNamespace(page_figures=page_figures), images=images, now=100.0)
        return Collector.figure_words(me, text, "topic-1", 50)

    def test_a_page_that_draws_figures_gets_each_picture_by_its_id_and_no_path(self):
        with tempfile.TemporaryDirectory() as directory:
            a, b = Path(directory) / "a.png", Path(directory) / "b.png"
            a.write_bytes(b"a")
            b.write_bytes(b"b")
            images = mock.Mock(bad={})
            images.known.side_effect = lambda path: {a: "aa" * 16, b: "bb" * 16}.get(path)
            text = figure_text(f"1 | {a}", f"2 | {b} | 默认", "3 | img_feishu")
            out = self.words(text, True, images)
            self.assertNotIn(directory, out)
            found = [x for x in rich_md.blocks(out) if x.kind == rich_md.FIGURE][0]
            self.assertEqual(found.states, (("1", "img:" + "aa" * 16), ("2", "img:" + "bb" * 16)))  # A Feishu key: left out.
            self.assertEqual(found.pick, 1)
            self.assertEqual([call.args[1] for call in images.refs.call_args_list], ["figure", "figure"])  # Sent as images.

    def test_an_older_page_gets_the_caption_and_where_to_see_it(self):
        with tempfile.TemporaryDirectory() as directory:
            text = figure_text(f"1 | {directory}/a.png", f"2 | {directory}/b.png")
            for page_figures, images in ((False, mock.Mock(bad={})), (True, None)):
                out = self.words(text, page_figures, images)
                self.assertNotIn(directory, out)
                self.assertIn("batch size 和算术强度\n\n（这里有一张图解，在飞书里看）", out)
        self.assertEqual(self.words("没有图解", True, None), "没有图解")


class PromptTest(unittest.TestCase):
    def test_the_rule_is_there_only_when_figures_are_on(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("COVEY_FIGURES", None)
            self.assertNotIn("covey figure guide", prompts.constraints("Claude Code"))
            os.environ["COVEY_FIGURES"] = "1"
            self.assertIn(prompts.FIGURE_RULE, prompts.constraints("Claude Code"))
            self.assertNotIn("covey figure guide", prompts.constraints("Claude Code", butler=True))
            os.environ.pop("COVEY_FIGURES")


if __name__ == "__main__":
    unittest.main()
