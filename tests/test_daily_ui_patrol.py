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
import re
import shutil
import signal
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
        leftover_kinds = {item["kind"] for a in mainlines for item in (a.get("mainline") or {}).get("leftovers") or ()}
        self.assertEqual(leftover_kinds, {"undeployed", "ended"})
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

    def test_measure_page_fails_when_prepare_does_not_open_target(self):
        empty_patrol = {k: [] for k in patrol.CHECKS if k not in ("overflow", "page_error")}

        # 场景 1：点击始终返回 False（按钮选择器失效），只按原有签名调用也必须判未完成检查而不是静默算已查
        page_miss = mock.Mock()
        page_miss.evaluate.side_effect = (
            lambda js, *_: False if js == patrol.SCENE_PREPARE["lead"]
            else ({"lists": {"overflow": []}} if js == patrol.ws.PROBE
                  else (empty_patrol if js == patrol.PATROL else None))
        )
        with mock.patch.object(patrol.ws, "visit", return_value=""), \
                mock.patch.object(patrol.ws, "settle", return_value=True):
            found, note = patrol._measure_page(
                page_miss, [], path="/projects/p/chat", base="http://127.0.0.1:1", talk=True, theme="light",
                prepare=patrol.SCENE_PREPARE["lead"],
            )
        self.assertIsNone(found)
        self.assertIn("准备动作未生效", note)

        self.assertEqual(set(patrol.SCENE_PREPARE), set(patrol.SCENE_PREPARE_CHECK))
        self.assertIn("cross-project-toggle", patrol.SCENE_PREPARE["lead"])

        # 场景 2：点击返回 True 但目标展开区 DOM 没出现，同样不能算查过
        page_unopened = mock.Mock()
        page_unopened.evaluate.side_effect = [True, False, False, False]
        with mock.patch.object(patrol.ws, "visit", return_value=""), \
                mock.patch.object(patrol.ws, "settle", return_value=True):
            found2, note2 = patrol._measure_page(
                page_unopened, [], path="/settings/quota", base="http://127.0.0.1:1", talk=False, theme="dark",
                prepare=patrol.SCENE_PREPARE["quota"], prepare_check=patrol.SCENE_PREPARE_CHECK["quota"],
            )
        self.assertIsNone(found2)
        self.assertIn("Claude 网关明细未展开", note2)

        # 场景 3：点击成功且展开区已出现，照常返回量测结果
        page_ok = mock.Mock()
        page_ok.evaluate.side_effect = [True, True, None, {"lists": {"overflow": []}}, empty_patrol]
        with mock.patch.object(patrol.ws, "visit", return_value=""), \
                mock.patch.object(patrol.ws, "settle", return_value=True):
            found3, note3 = patrol._measure_page(
                page_ok, [], path="/projects/p/chat", base="http://127.0.0.1:1", talk=True, theme="light",
                prepare=patrol.SCENE_PREPARE["lead"], prepare_check=patrol.SCENE_PREPARE_CHECK["lead"],
            )
        self.assertIsNotNone(found3)
        self.assertEqual(note3, "")

    def test_raw_model_pattern_covers_known_families_without_readable_false_positives(self):
        rx = re.compile(patrol.RAW_MODEL_RE)
        raw_models = [
            "claude-opus-5-5", "claude-opus-5", "claude-fable-5", "claude-fable-5-2",
            "claude-sonnet-5-6", "claude-haiku-5-5", "gpt-6-astra", "gpt-5.5", "gpt-6",
            "gemini-4-neon", "gemini-4-hydrogen", "gemini-2.5-pro", "grok-4.7", "glm-5.2",
            "deepseek-v4.1-flash", "ali-deepseek-v4.1-flash", "kimi-k3.1-pro", "qwen4-max",
            "minimax-m3", "seed-2.1", "doubao-seed-2.0", "o3-mini",
            "anthropic/claude-fable-5-2", "agy/gemini-4-neon",
        ]
        for model_id in raw_models:
            with self.subTest(raw=model_id):
                matched = rx.search(f"{model_id} 可用")
                self.assertIsNotNone(matched)
                self.assertEqual(matched.group(0), model_id)
        for readable in ("Claude Fable 5.2", "GPT-6 Astra", "Gemini 4 Neon", "DeepSeek V4.1 Flash"):
            with self.subTest(readable=readable):
                self.assertIsNone(rx.search(f"{readable} 可用"))

    def test_patrol_cleans_up_workers_and_main_exits_on_sigterm(self):
        started = []

        class FakeProc:
            def __init__(self, target, args):
                self.pid = 70000 + len(started)
                self.sentinel = object()
                self.exitcode = None
                self.joined = False
                self._alive = True
                started.append(self)

            def start(self):
                pass

            def is_alive(self):
                return self._alive

            def join(self, timeout=None):
                self.joined = True
                self._alive = False

        fake_ctx = mock.Mock()
        fake_ctx.Process.side_effect = lambda target, args: FakeProc(target, args)
        signaled = []

        with mock.patch.object(patrol.multiprocessing, "get_context", return_value=fake_ctx), \
                mock.patch.object(patrol.multiprocessing.connection, "wait",
                                  side_effect=patrol._Terminated(signal.SIGTERM)), \
                mock.patch.object(patrol, "_signal_worker_group",
                                  side_effect=lambda proc, sig: signaled.append((proc.pid, sig))):
            with self.assertRaises(patrol._Terminated):
                patrol.patrol("http://127.0.0.1:1", ("sid", "tok"), None, "", 1797000000.0)
        self.assertEqual(len(started), patrol.PATROL_WORKERS)
        self.assertTrue(all(p.joined for p in started))
        for p in started:
            self.assertIn((p.pid, signal.SIGTERM), signaled)
            self.assertIn((p.pid, signal.SIGKILL), signaled)

        # main() 收到 _Terminated 时走完整 finally（含 selfhost 退出）并按 128 + signum 退出
        state = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, state)
        main_js = state / "build" / "dist-selfhost" / "server" / "selfhost" / "main.js"
        main_js.parent.mkdir(parents=True)
        main_js.write_text("")
        key_file = state / "key.txt"
        key_file.write_text("demo-key")
        selfhost_closed = []

        @contextlib.contextmanager
        def tracking_selfhost(*_):
            try:
                yield ("http://127.0.0.1:18080", key_file)
            finally:
                selfhost_closed.append(True)

        prev_term = signal.getsignal(signal.SIGTERM)
        with mock.patch.object(patrol.ws, "selfhost", tracking_selfhost), \
                mock.patch.object(patrol.ws, "demo_state"), \
                mock.patch.object(patrol.ws, "demo_stress", return_value=([], {})), \
                mock.patch.object(patrol.ws, "demo_extra", return_value=[]), \
                mock.patch.object(patrol.ws, "push"), \
                mock.patch.object(patrol.ws, "login", return_value=("sid", "tok")), \
                mock.patch.object(patrol, "demo_long_question"), \
                mock.patch.object(patrol, "crowd", return_value=[]), \
                mock.patch.object(patrol, "enrich_stress", return_value=[]), \
                mock.patch.object(patrol, "patrol", side_effect=patrol._Terminated(signal.SIGTERM)), \
                mock.patch.object(patrol.browser_env, "apply"), \
                contextlib.redirect_stderr(io.StringIO()):
            code = patrol.main(["--build", str(main_js.parents[2]), "--state-dir", str(state)])
        self.assertEqual(code, 128 + signal.SIGTERM)
        self.assertEqual(selfhost_closed, [True])
        self.assertEqual(signal.getsignal(signal.SIGTERM), prev_term)

    def test_main_records_distill_warnings_and_failures_in_patrol_notes(self):
        for label, side_effect, expect in (
            ("warning", {"added": 0, "reseen": 1, "candidates_json": "x.json",
                         "warnings": ["ledger.jsonl 第 2 行 JSON 损坏，已跳过"]},
             "品味日炼警告：ledger.jsonl 第 2 行 JSON 损坏，已跳过"),
            ("failure", ValueError("broken ledger"), "品味日炼失败：broken ledger"),
        ):
            with self.subTest(label):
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

                distill_patch = (mock.patch.object(patrol.td, "distill", side_effect=side_effect)
                                 if isinstance(side_effect, Exception)
                                 else mock.patch.object(patrol.td, "distill", return_value=side_effect))
                fake_looks = [look("plugins", "1440x900", "dark", "plugins-1440x900-dark.png")]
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
                        distill_patch, contextlib.redirect_stderr(io.StringIO()):
                    code = patrol.main(["--build", str(main_js.parents[2]), "--state-dir", str(state)])
                self.assertEqual(code, 0)
                day = next((state / patrol.FOLDER).glob("*.json"))
                saved = json.loads(day.read_text(encoding="utf-8"))
                self.assertTrue(any(expect in note for note in saved["notes"]), saved["notes"])

    def test_every_scene_and_subpage_has_ready_selector_and_timeout_skips_cell(self):
        # 页面内容未渲染（骨架屏超时）时，必须判未完成检查且不跑 PROBE/PATROL，也不能算查过
        empty_patrol = {k: [] for k in patrol.CHECKS if k not in ("overflow", "page_error")}
        page = mock.Mock()
        page.wait_for_function.side_effect = TimeoutError("Timeout 20000ms exceeded.")
        page.evaluate.side_effect = [None, {"lists": {"overflow": []}}, empty_patrol]
        with mock.patch.object(patrol.ws, "visit", return_value=""), \
                mock.patch.object(patrol.ws, "settle", return_value=True):
            found, note = patrol._measure_page(
                page, [], path="/settings/config", base="http://127.0.0.1:1", talk=False, theme="dark",
            )
        self.assertIsNone(found)
        self.assertIn("没加载出页面内容", note)
        page.evaluate.assert_not_called()

        # 全部 15 个主场景与所有紧耦合子页都必须配置非空就绪选择器
        self.assertEqual(set(patrol.SCENE_READY), set(patrol.SCENES))
        self.assertTrue(all(isinstance(v, str) and v.strip() for v in patrol.SCENE_READY.values()))
        sub_labels = {label for rows in patrol.SCENE_SUBPAGES.values() for _, label, _, _ in rows}
        self.assertTrue(sub_labels <= set(patrol.SUBPAGE_READY))

        # 回归：额度页重构已移除 .mq-fold，daily_ui_patrol.py 与 web_shots.py 均须使用新版 [data-testid=quota-source] / .mq-fold-btn 选择器
        self.assertNotIn(".mq-fold'", patrol.SCENE_READY["quota"])
        self.assertNotIn(".mq-fold\"", patrol.SCENE_READY["quota"])
        self.assertIn("quota-source", patrol.SCENE_READY["quota"])
        self.assertIn("mq-fold-btn", patrol.SCENE_PREPARE["quota"])
        self.assertIn("mq-fold-btn", patrol.SCENE_PREPARE_CHECK["quota"][0])
        self.assertNotIn("'.mq-fold'", patrol.SCENE_PREPARE["quota"])
        self.assertNotIn("'.mq-fold'", patrol.ws.PREPARE["quota"])
        self.assertIn("mq-fold-btn", patrol.ws.PREPARE["quota"])

    def test_build_raw_model_pattern_falls_back_with_note_on_read_error(self):
        bad_repo = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, bad_repo)
        ts_file = bad_repo / "web" / "client" / "src" / "cv" / "modelName.ts"
        ts_file.parent.mkdir(parents=True)
        ts_file.write_bytes(b"\xff\xfe\x00invalid-utf8")
        rep_file = bad_repo / "covey" / "app" / "panels" / "report_data.py"
        rep_file.parent.mkdir(parents=True)
        rep_file.write_bytes(b"\xff\xfe\x00invalid-utf8")

        pattern, notes = patrol.build_raw_model_pattern(bad_repo)
        rx = re.compile(pattern)
        self.assertIsNotNone(rx.search("claude-fable-5 可用"))
        self.assertIsNotNone(rx.search("doubao-seed-2.0 可用"))
        self.assertEqual(len(notes), 2)
        self.assertTrue(any("modelName.ts" in n and "退回内置名单" in n for n in notes))
        self.assertTrue(any("report_data.py" in n and "退回内置名单" in n for n in notes))

        # main() 也会把模块级模型表读取失败备注写入巡检 JSON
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

        with mock.patch.object(patrol, "_MODEL_PATTERN_NOTES", [notes[0]]), \
                mock.patch.object(patrol.ws, "selfhost", fake_selfhost), \
                mock.patch.object(patrol.ws, "demo_state"), \
                mock.patch.object(patrol.ws, "demo_stress", return_value=([], {})), \
                mock.patch.object(patrol.ws, "demo_extra", return_value=[]), \
                mock.patch.object(patrol.ws, "push"), \
                mock.patch.object(patrol.ws, "login", return_value=("sid", "tok")), \
                mock.patch.object(patrol, "demo_long_question"), \
                mock.patch.object(patrol, "crowd", return_value=[]), \
                mock.patch.object(patrol, "enrich_stress", return_value=[]), \
                mock.patch.object(patrol, "patrol", return_value=([], [])), \
                mock.patch.object(patrol.browser_env, "apply"), \
                contextlib.redirect_stderr(io.StringIO()):
            code = patrol.main(["--build", str(main_js.parents[2]), "--state-dir", str(state)])
        self.assertEqual(code, 0)
        saved = json.loads(next((state / patrol.FOLDER).glob("*.json")).read_text(encoding="utf-8"))
        self.assertTrue(any("modelName.ts" in n for n in saved["notes"]), saved["notes"])

    def test_run_slot_worker_uses_default_sigterm_and_parent_watchdog(self):
        out_dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, out_dir)
        res_file = out_dir / "slot.json"
        captured_threads = []
        sig_calls = []

        class FakeThread:
            def __init__(self, target, name="", daemon=False):
                self.target = target
                self.daemon = daemon
                self.started = False
                captured_threads.append(self)

            def start(self):
                self.started = True

        fake_parent = mock.Mock(pid=43210)
        with mock.patch.object(patrol.os, "setpgrp") as setpgrp, \
                mock.patch.object(patrol.signal, "signal", side_effect=lambda s, h: sig_calls.append((s, h))), \
                mock.patch.object(patrol.multiprocessing, "parent_process", return_value=fake_parent), \
                mock.patch.object(patrol.threading, "Thread", FakeThread), \
                mock.patch.object(patrol, "_patrol_slot", return_value=([], ["note1"])):
            patrol._run_slot_worker(("http://127.0.0.1:1", ("s", "t"), "", "", "375x844", "light", 1.0), str(res_file))
        setpgrp.assert_called_once()
        self.assertIn((signal.SIGTERM, signal.SIG_DFL), sig_calls)
        self.assertIn((signal.SIGINT, signal.SIG_DFL), sig_calls)
        self.assertEqual(len(captured_threads), 1)
        self.assertTrue(captured_threads[0].daemon and captured_threads[0].started)
        # 父进程消失（ppid 变成 1）时看门狗直接按本进程组 SIGKILL 自退
        with mock.patch.object(patrol.os, "getppid", return_value=1), \
                mock.patch.object(patrol.os, "killpg") as killpg:
            captured_threads[0].target()
        killpg.assert_called_once_with(0, signal.SIGKILL)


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
