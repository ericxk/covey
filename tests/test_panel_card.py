"""A plugin panel's light link card in Feishu (cards/panel_card.py, data contract v110) and its address on the web page
(cards/web_links.py panel_url): the summary as written, one button to the panel, within CardKit's limits."""
from __future__ import annotations

import json
import unittest
from unittest import mock

from covey.cards import web_links
from covey.cards.elements import element_count
from covey.cards.panel_card import NO_PAGE, OPEN, ON_PAGE, panel_link_card
from covey.core import card_limits, web_sync

TOPIC = "c" * 32
SUMMARY = {"text": "分支相对 main 改了 6 个文件，单测已过，可以逐行审阅。",
           "kpis": [{"k": "改动文件", "v": "6"}, {"k": "待看批注", "v": "3 条"}, {"k": "单测", "v": "全过", "tone": "ok"}]}
URL = f"https://covey.example/app/topics/{TOPIC}?panel=covey-diff-review:diff-canvas"


def texts(card) -> str:
    return json.dumps(card, ensure_ascii=False)


def buttons(card) -> list:
    return [each for each in card["body"]["elements"] if each.get("tag") == "button"]


class PanelUrlTest(unittest.TestCase):
    def test_the_panel_beside_its_topic(self):
        with mock.patch.object(web_sync, "page_url", return_value="https://covey.example/app/"):
            self.assertEqual(web_links.panel_url(TOPIC, "covey-diff-review", "diff-canvas"), URL)
            self.assertEqual(web_links.panel_url(TOPIC, "covey-diff-review", "diff-canvas", "t 1&x"), URL + "&turn=t+1%26x")
            self.assertEqual(web_links.panel_url("", "covey-diff-review", "diff-canvas"), "")
            self.assertEqual(web_links.panel_url(TOPIC, "", "diff-canvas"), "")
            self.assertEqual(web_links.panel_url(TOPIC, "covey-diff-review", "   "), "")
        for page in ("", "https://covey.example/app/?tenant=1", "https://covey.example/app/#x"):
            with self.subTest(page=page), mock.patch.object(web_sync, "page_url", return_value=page):
                self.assertEqual(web_links.panel_url(TOPIC, "covey-diff-review", "diff-canvas"), "")
        for bad_url in ("https://covey.example/app\x00", "https://covey.example/app\x07", "https://covey.example/app\x7f"):
            self.assertFalse(web_sync.page_url_ok(bad_url))


class PanelCardTest(unittest.TestCase):
    def test_summary_and_one_button_to_the_panel(self):
        card = panel_link_card("改动审阅画布", "T70 · 落地前核验", SUMMARY, URL)
        self.assertEqual(card["header"]["title"]["content"], "改动审阅画布 · 有新进展")
        self.assertEqual(card["header"]["subtitle"]["content"], "T70 · 落地前核验")
        self.assertEqual(card["header"]["icon"]["color"], "blue")
        [button] = buttons(card)
        self.assertEqual((button["text"]["content"], button["type"]), (OPEN, "primary"))
        self.assertEqual(button["behaviors"], [{"type": "open_url", "default_url": URL}])
        self.assertIn(ON_PAGE, texts(card))
        self.assertTrue(card["config"]["summary"]["content"].startswith("改动审阅画布 · 分支相对 main"))
        self.assertIn("改动文件", texts(card))

    def test_attention_is_orange_and_no_page_means_no_button(self):
        card = panel_link_card("改动审阅画布", "T70 · 落地前核验", {**SUMMARY, "attention": True}, "")
        self.assertEqual(card["header"]["title"]["content"], "改动审阅画布 · 需要你看")
        self.assertEqual(card["header"]["icon"]["color"], "orange")
        self.assertEqual(buttons(card), [])
        self.assertIn(NO_PAGE, texts(card))
        empty = panel_link_card("实验看板", "T71 · 训练", {}, URL)
        self.assertIn("面板还没有摘要", texts(empty))

    def test_the_plugins_words_are_shown_as_written(self):
        card = panel_link_card("看板", "T72", {"text": "[点我](https://evil.example) <at id=all></at> **粗**",
                                             "kpis": [{"k": "[k](https://x)", "v": "<font color='red'>v</font>"}]}, URL)
        body = texts(card["body"])
        for raw in ("](https://evil.example)", "<at id=all>", "**粗**", "](https://x)", "<font color='red'>"):
            self.assertNotIn(raw, body)

    def test_the_largest_card_is_well_within_cardkits_limits(self):
        widest = {"text": "长" * 200, "kpis": [{"k": "键" * 24, "v": "值" * 40}] * 3, "attention": True}
        card = panel_link_card("标" * 64, "T9999 · " + "题" * 60, widest, URL)
        self.assertIsNone(card_limits.check(card, nodes=card_limits.TARGET_NODES, size=card_limits.TARGET_BYTES))
        self.assertLessEqual(element_count(card), 25)  # The design's budget for this card: 25 nodes, 4 KiB as sent at most.
        self.assertLessEqual(len(json.dumps(card, ensure_ascii=False).encode()), 4 * 1024)

    def test_none_summary_zero_kpi_blank_kpi_and_multiline_clip(self):
        none_card = panel_link_card("看板", "T80", None, URL)
        self.assertIn("面板还没有摘要", texts(none_card))
        zero_card = panel_link_card(
            "看\n板" + "长" * 80,
            "T81\n标题",
            {"text": "第一行\n第二行" + "字" * 220, "kpis": [{"k": "失败数", "v": 0}, {"k": "  ", "v": "x"}, {"k": "空值", "v": "  "}]},
            URL,
        )
        body = texts(zero_card["body"])
        self.assertIn("失败数", body)
        self.assertIn("**0**", body)
        self.assertNotIn("空值", body)
        self.assertNotIn("\n", zero_card["config"]["summary"]["content"])
        self.assertLessEqual(len(zero_card["header"]["title"]["content"]), 64 + 10)
        # Non-list kpis must not raise TypeError.
        int_kpis = panel_link_card("看板", "T82", {"text": "正常摘要", "kpis": 123}, URL)
        self.assertIn("正常摘要", texts(int_kpis["body"]))
        str_kpis = panel_link_card("看板", "T83", {"kpis": "not-a-list"}, URL)
        self.assertIn("面板还没有摘要", texts(str_kpis["body"]))


if __name__ == "__main__":
    unittest.main()
