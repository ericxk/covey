"""scripts/daily_ui_patrol.py without a browser: what the looks of the heavy scenes come to (one hard defect per check
and scene, one candidate fix per check ranked by the looks it showed in), cleaned, in the shape core/health_scan.py
``ui_patrol`` reads; old screenshot folders go, nothing else; a run whose page did not start says so with nothing
checked and no screenshots' folder; the arguments it refuses. The page itself is opened by the patrol's own run
(docs/testing.md 每日 UI 巡检)."""
from __future__ import annotations

import contextlib
import datetime as dt
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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
        places = ["dup", "dup", *[f"li.row{i} " + "长" * 200 for i in range(6)]]
        hard = patrol.defects([look("topics", "1440x900", "dark", long_list=places)])
        samples = hard[0]["samples"]
        self.assertEqual(len(samples), patrol.SAMPLES + 1)
        self.assertEqual(samples[0], "dup")
        self.assertNotEqual(samples[1], "dup")
        self.assertEqual(samples[-1], f"…另 {7 - patrol.SAMPLES} 种")
        self.assertTrue(all(len(sample) <= patrol.SAMPLE_CHARS for sample in samples))
        self.assertTrue(samples[1].endswith("…"))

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

    def test_what_it_touches_is_the_looks_that_found_it_not_every_size_by_every_theme(self):
        looks = [look("question", "390x844", "light", button_text=["y"]),
                 look("question", "375x844", "dark", button_text=["y"])]
        hard = patrol.defects(looks)
        self.assertEqual((hard[0]["sizes"], hard[0]["themes"], hard[0]["cells"]), (["390x844", "375x844"],
                                                                                  ["light", "dark"], 2))
        row = patrol.candidates(hard)[0]
        self.assertEqual(row["weight"], 2 * 2)
        self.assertIn("实测到 2 处", row["why"])


class CrowdTest(unittest.TestCase):
    def test_the_long_project_gets_past_a_long_list(self):
        stress, _ = patrol.ws.demo_stress(1797000000.0)
        crowded = patrol.crowd(stress, 1797000000.0)
        project = next(each["data"] for each in crowded if each["type"] == "project"
                       and each["key"] == patrol.ws.STRESS_PID)
        members = [each for each in crowded if each["type"] == "topic"
                   and each["data"].get("project_key") == patrol.ws.STRESS_PID and each["data"].get("kind") == "topic"]
        self.assertGreater(len(project["topic_keys"]), patrol.LONG_LIST)
        self.assertEqual(sorted(project["topic_keys"]), sorted(each["key"] for each in members))
        self.assertEqual(len({each["key"] for each in crowded if each["type"] == "topic"}),
                         sum(each["type"] == "topic" for each in crowded))

    def test_enrich_stress_adds_stalled_mainlines_and_cross_project_ask(self):
        now = 1797000000.0
        stress, _ = patrol.ws.demo_stress(now)
        enriched = patrol.enrich_stress(patrol.crowd(stress, now), now)
        project = next(each["data"] for each in enriched if each["type"] == "project"
                       and each["key"] == patrol.ws.STRESS_PID)
        mainlines = [a for a in project["actions"] if a.get("track") == "mainline"]
        self.assertEqual(len(mainlines), 3)
        self.assertTrue(any((a.get("mainline") or {}).get("stall_at", 0) > 0 for a in mainlines))
        cross_turns = [each["data"] for each in enriched if each["type"] == "turn"
                       and each["data"].get("topic_key") == "f" * 32 and each["data"].get("cross_project")]
        self.assertEqual(len(cross_turns), 2)
        self.assertEqual(cross_turns[1]["cross_project"]["kind"], "ask")
        self.assertTrue(cross_turns[1]["cross_project"]["returned"])
        self.assertTrue(cross_turns[1]["cross_project"]["internal"])

    def test_enrich_plugin_forms_adds_enum_field_to_demo_browser(self):
        items = patrol.enrich_plugin_forms(patrol.ws.demo_plugins(1797000000.0))
        detail = next(each["data"] for each in items if each["key"] == "plugin:item:demo-browser")
        self.assertIn("render_mode", detail["config_schema"]["properties"])
        self.assertEqual(detail["config_values"]["render_mode"], "auto")


class NewChecksAndMatrixTest(unittest.TestCase):
    def test_15_scenes_and_9_checks_produce_valid_defects_and_candidates(self):
        self.assertEqual(len(patrol.SCENES), 15)
        self.assertEqual(len(patrol.SCENES) * len(patrol.SIZES) * len(patrol.THEMES), 90)
        for key in ("projects", "search", "config", "autonomy", "quota", "plugins"):
            self.assertIn(key, patrol.SCENES)
        for check in ("italic_ui", "bad_wrap", "dup_or_crowd", "raw_model_id"):
            self.assertIn(check, patrol.CHECKS)
        looks = [
            look("plugins", "1440x900", "dark", "plugins-1440x900-dark.png", italic_ui=["em.a-badge.wait「1」 意外斜体（italic）"]),
            look("config", "375x844", "dark", "config-375x844-dark.png",
                 bad_wrap=["div.st-run-v 行尾悬空标点「Antigravity ·」"],
                 raw_model_id=["div.st-run-v 裸露模型原名「gpt-6-astra」"]),
            look("lead", "375x844", "dark", "lead-375x844-dark.png",
                 dup_or_crowd=["button.cross-turn-toggle 与展开首行重复「来自「…」征询 → 已交回」"]),
        ]
        hard = patrol.defects(looks)
        self.assertEqual([h["key"] for h in hard], [
            "ui-italic-ui-plugins",
            "ui-bad-wrap-config",
            "ui-dup-or-crowd-lead",
            "ui-raw-model-id-config",
        ])
        cands = patrol.candidates(hard)
        self.assertEqual({c["key"] for c in cands}, {
            "ui-fix-italic-ui", "ui-fix-bad-wrap", "ui-fix-dup-or-crowd", "ui-fix-raw-model-id",
        })

    def test_main_triggers_taste_distill_after_successful_run(self):
        state = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, state)
        main_js = state / "build" / "dist-selfhost" / "server" / "selfhost" / "main.js"
        main_js.parent.mkdir(parents=True)
        main_js.write_text("")
        key_file = state / "key.txt"
        key_file.write_text("demo-key")

        @contextlib.contextmanager
        def fake_selfhost(*_):
            yield ("http://127.0.0.1:18080", key_file)

        fake_looks = [look("plugins", "1440x900", "dark", "plugins-1440x900-dark.png",
                           italic_ui=["em.a-badge.wait「1」 意外斜体（italic）"])]
        with mock.patch.object(patrol.ws, "selfhost", fake_selfhost), \
                mock.patch.object(patrol.ws, "demo_state"), \
                mock.patch.object(patrol.ws, "demo_stress", return_value=([], {})), \
                mock.patch.object(patrol.ws, "demo_extra", return_value=[]), \
                mock.patch.object(patrol.ws, "push"), \
                mock.patch.object(patrol.ws, "login", return_value=("sid", "tok")), \
                mock.patch.object(patrol, "demo_long_question"), \
                mock.patch.object(patrol, "crowd", return_value=[]), \
                mock.patch.object(patrol, "enrich_stress", return_value=[]), \
                mock.patch.object(patrol, "patrol", return_value=(fake_looks, [])), \
                mock.patch.object(patrol.browser_env, "apply"), \
                contextlib.redirect_stderr(io.StringIO()):
            code = patrol.main(["--build", str(main_js.parents[2]), "--state-dir", str(state)])
        self.assertEqual(code, 0)
        taste_dir = state / patrol.td.TASTE_FOLDER
        ledger = taste_dir / patrol.td.LEDGER_FILE
        self.assertTrue(ledger.is_file())
        rows = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["defect_key"], "ui-italic-ui-plugins")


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
        (folder / "20261101").mkdir()  # Not of YYYY-MM-DD, though Python reads it as a date.
        (folder / "2026-11-01.json").write_text("{}")
        kept = self.state / "kept"
        kept.mkdir()
        (kept / "a.png").write_text("x")
        (folder / "2026-10-01").symlink_to(kept)  # Old by its name, but a link: not followed, not removed.
        self.assertEqual(patrol.prune(folder, today), 2)
        self.assertEqual(sorted(path.name for path in folder.iterdir()),
                         sorted(["2026-10-01", "2026-11-01.json", "20261101",
                                 (today - dt.timedelta(days=patrol.KEEP_DAYS)).isoformat(), DATE, "notes"]))
        self.assertTrue((kept / "a.png").exists())
        self.assertEqual(patrol.prune(self.state / "nothing-here", today), 0)

    def test_the_json_is_its_owner_s_alone(self):
        path = self.state / "out" / "patrol.json"
        patrol.write(path, {"a": 1})
        self.assertEqual((json.loads(path.read_text()), path.stat().st_mode & 0o777), ({"a": 1}, 0o600))

    def test_a_page_that_did_not_start_is_said_with_nothing_checked_and_no_screenshots_folder(self):
        main_js = self.state / "build" / "dist-selfhost" / "server" / "selfhost" / "main.js"
        main_js.parent.mkdir(parents=True)
        main_js.write_text("")

        @contextlib.contextmanager
        def broken(*_):
            raise SystemExit("the page exited with 1: Error: listen EADDRINUSE")
            yield  # Never reached: it makes this a generator, as contextmanager wants.

        with mock.patch.object(patrol.ws, "selfhost", broken), mock.patch.object(patrol.browser_env, "apply"), \
                contextlib.redirect_stderr(io.StringIO()):
            code = patrol.main(["--build", str(main_js.parents[2]), "--state-dir", str(self.state)])
        folder = self.state / patrol.FOLDER
        day = sorted(path for path in folder.iterdir())
        self.assertEqual(code, 1)
        self.assertEqual([path.suffix for path in day], [".json"])  # No screenshots' folder.
        found = json.loads(day[0].read_text())
        self.assertEqual((found["checked"], found["shots"], found["hard"]), (0, "", []))
        self.assertIn("自托管网页没起来：the page exited with 1", found["notes"][0])
        section = hs.ui_patrol(self.state, found["date"])[0]["section"]
        self.assertEqual((section["checked"], section["shots"]), (0, ""))


    def test_it_takes_one_place_to_write_and_a_build_that_is_there(self):
        for args in ([], ["--state-dir", str(self.state), "--out", str(self.state / "x.json")]):
            with self.subTest(args), self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                patrol.main(["--build", str(self.state), *args])
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()) as err:
            patrol.main(["--build", str(self.state), "--state-dir", str(self.state)])
        self.assertIn("build it first", err.getvalue())


class SelfhostTest(unittest.TestCase):
    def test_a_page_that_exits_is_said_at_once_with_its_log(self):
        scratch = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, scratch)
        server = mock.Mock(pid=os.getpid() + 10**6, returncode=1)
        server.poll.return_value = 1

        def popen(*_, stdout, **__):
            stdout.write(b"Error: listen EADDRINUSE 127.0.0.1:1\n")
            return server
        with mock.patch.object(patrol.ws.subprocess, "Popen", popen), \
                mock.patch.object(patrol.ws.os, "killpg", side_effect=ProcessLookupError), \
                mock.patch.object(patrol.ws.time, "sleep") as slept, self.assertRaises(SystemExit) as stop:
            with patrol.ws.selfhost(scratch / "main.js", 1, scratch):
                self.fail("the page never answered")
        self.assertIn("exited with 1", str(stop.exception))
        self.assertIn("EADDRINUSE", str(stop.exception))
        slept.assert_not_called()


if __name__ == "__main__":
    unittest.main()
