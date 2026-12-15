"""Tests for scripts/prompt_ablation.py: offline dry-run source/budget verification, deterministic checkers,
and mocked live keep-vs-drop evaluation across Claude, Codex, and Antigravity (no real model calls)."""
from __future__ import annotations

import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from covey.core import home

ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location("prompt_ablation", ROOT / "scripts" / "prompt_ablation.py")
prompt_ablation = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = prompt_ablation
_SPEC.loader.exec_module(prompt_ablation)


class PromptAblationDryRunTest(unittest.TestCase):
    def test_all_candidates_match_uniquely_and_satisfy_budget_ratchet(self):
        ids = [c.id for c in prompt_ablation.CANDIDATES]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertGreaterEqual(len(ids), 15)
        for cand in prompt_ablation.CANDIDATES:
            self.assertIn(cand.category, prompt_ablation.CATEGORY_LABELS)
            self.assertIn(cand.checker, prompt_ablation.CHECKERS)
            self.assertTrue(any(t.candidate_id == cand.id for t in prompt_ablation.DEFAULT_TASKS), cand.id)

        with mock.patch.dict(os.environ, {"COVEY_TEST_NOISE": "1"}, clear=False):
            before_env = dict(os.environ)
            ceilings, measured, budget_texts, clean_env_cm = prompt_ablation.load_budget()
            surfaces = prompt_ablation.build_surfaces(budget_texts=budget_texts, clean_env_cm=clean_env_cm)
            for key in budget_texts:
                self.assertEqual(prompt_ablation._parts_bytes(surfaces[key]), measured[key], key)
            report = prompt_ablation.run_dry_run()
            self.assertEqual(dict(os.environ), before_env)

        self.assertTrue(report["ok"], report["failed_candidates"])
        self.assertEqual(report["matched_candidates"], report["total_candidates"])
        for row in report["candidates"]:
            self.assertTrue(row.ok, row.error)
            self.assertIn(row.probe_scope, prompt_ablation.PROBE_SCOPE_LABELS)
            for ref in row.extra_refs:
                self.assertTrue((ROOT / ref.split(":", 1)[0]).is_file(), ref)
            self.assertGreater(row.source_line, 0, row.id)
            self.assertGreater(row.snippet_bytes, 0, row.id)
            self.assertGreater(row.primary_saved_bytes, 0, row.id)
            for match in row.matches:
                self.assertEqual(match.hits, 1, (row.id, match.surface))
                self.assertEqual(match.before_bytes - match.after_bytes, match.saved_bytes)
            for imp in row.budget_impacts:
                self.assertIn(imp.key, ceilings)
                self.assertLessEqual(imp.suggested_ceiling, imp.current_ceiling)
                self.assertLessEqual(imp.after_bytes, imp.suggested_ceiling)
                self.assertGreaterEqual(imp.after_bytes, imp.suggested_ceiling * 0.9)

        for imp in report["combined_budget"]:
            self.assertGreater(imp.saved_bytes, 0, imp.key)
            self.assertLessEqual(imp.suggested_ceiling, imp.current_ceiling)
            self.assertLessEqual(imp.after_bytes, imp.suggested_ceiling)
            self.assertGreaterEqual(imp.after_bytes, imp.suggested_ceiling * 0.9)

    def test_dry_run_auto_detects_budget_changes_and_guards_measured_drift(self):
        from covey.core import checkpoint

        ceilings, measured, budget_texts, clean_env_cm = prompt_ablation.load_budget()
        # Simulate a parallel branch changing checkpoint.slim to include topic_first rules.
        expanded_slim = checkpoint.checkpoint_rules(topic_first=True, steps=False, delivery=False, images=False)
        mod_texts = {**budget_texts, "checkpoint.slim": expanded_slim}
        mod_measured = {**measured, "checkpoint.slim": len(expanded_slim.encode("utf-8"))}
        cands = prompt_ablation.select_candidates(["checkpoint.parallel_rule", "checkpoint.plan_tiers"])
        with mock.patch.object(
            prompt_ablation, "load_budget", autospec=True,
            return_value=(ceilings, mod_measured, mod_texts, clean_env_cm),
        ):
            report = prompt_ablation.run_dry_run(cands)
        self.assertTrue(report["ok"])
        for row in report["candidates"]:
            impact_keys = {imp.key for imp in row.budget_impacts}
            self.assertIn("checkpoint.slim", impact_keys, row.id)
            self.assertIn("role.topic", impact_keys, row.id)

        drifted_measured = {**measured, "constraints.topic": measured["constraints.topic"] + 1}
        with mock.patch.object(
            prompt_ablation, "load_budget", autospec=True,
            return_value=(ceilings, drifted_measured, budget_texts, clean_env_cm),
        ):
            with self.assertRaisesRegex(RuntimeError, "surface byte drift"):
                prompt_ablation.run_dry_run(cands)

    def test_ablate_text_preserves_exact_newlines_including_last_home_section(self):
        after, hits = prompt_ablation.ablate_text("a\n- mid\nb", "- mid")
        self.assertEqual((after, hits), ("a\nb", 1))

        inline, hits = prompt_ablation.ablate_text("prefix TAIL suffix", "TAIL")
        self.assertEqual((inline, hits), ("prefix  suffix", 1))

        self.assertEqual(prompt_ablation.ablate_text("dup\ndup", "dup"), ("dup\ndup", 2))
        self.assertEqual(prompt_ablation.ablate_text("plain", "absent"), ("plain", 0))

        # Removing the last AGENTS.md section matches rebuilding home.RULES without that section byte-for-byte.
        lessons = next(c for c in prompt_ablation.CANDIDATES if c.id == "home.lessons_section")
        snippet = prompt_ablation.resolve_snippet(lessons, "home.agents_md")
        ablated, hits = prompt_ablation.ablate_text(home.RULES, snippet)
        self.assertEqual(hits, 1)
        expected_sections = tuple(sec for sec in home.AGENTS_SECTIONS if sec[0] != "经验写回哪")
        rebuilt = (
            home.RULES_BEGIN + f" v{home.RULES_VERSION}（Covey 的标准段：升级时整段换成新版，别在段里改） -->\n# 主目录\n\n"
            + home.RULE_LINES["home"]["agents"] + "\n\n"
            + "\n".join(f"## {t}\n\n" + home.rule_lines("agents", keys, bullet="- ") + "\n" for t, keys in expected_sections)
            + home.RULES_END + "\n"
        )
        self.assertEqual(ablated, rebuilt)

    def test_dry_run_flags_missing_symbol_or_non_unique_match(self):
        bad = prompt_ablation.Candidate(
            id="bad.missing",
            title="缺失符号",
            category="format",
            source_path="covey/app/prompts.py",
            module="covey.app.prompts",
            symbol="NO_SUCH_CONSTANT_XYZ",
            surfaces=("constraints.topic",),
            verify_goal="核对漂移报错",
            checker="style_rule",
        )
        report = prompt_ablation.run_dry_run((bad,))
        self.assertFalse(report["ok"])
        self.assertEqual(report["failed_candidates"], ["bad.missing"])
        self.assertFalse(report["candidates"][0].ok)
        self.assertIn("AttributeError", report["candidates"][0].error)

    def test_cli_dry_run_writes_markdown_and_json_outputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "out"
            json_file = Path(tmp) / "direct.json"
            code = prompt_ablation.main(["--dry-run", "--json", "--out", str(out_dir), "--quiet"])
            self.assertEqual(code, 0)
            md_path = out_dir / "ablation-report.md"
            js_path = out_dir / "ablation-report.json"
            self.assertTrue(md_path.is_file())
            self.assertTrue(js_path.is_file())
            md_text = md_path.read_text(encoding="utf-8")
            self.assertIn("逐项摘除对 `tests/test_prompt_budget.py` 上限与预算外引用的影响", md_text)
            payload = json.loads(js_path.read_text(encoding="utf-8"))
            self.assertTrue(payload["ok"])
            self.assertEqual(len(payload["candidates"]), len(prompt_ablation.CANDIDATES))

            code2 = prompt_ablation.main(["--dry-run", "--candidates", "prompts.style_rule", "--json", str(json_file), "--quiet"])
            self.assertEqual(code2, 0)
            direct = json.loads(json_file.read_text(encoding="utf-8"))
            self.assertEqual([c["id"] for c in direct["candidates"]], ["prompts.style_rule"])

            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(prompt_ablation.main(["--list"]), 0)
            self.assertIn("agy.write_in_parts", buf.getvalue())


class PromptAblationCheckersTest(unittest.TestCase):
    def test_every_deterministic_checker_passes_good_and_catches_bad_replies(self):
        task_by_checker = {t.checker: t for t in prompt_ablation.DEFAULT_TASKS}
        rich_short = next(t for t in prompt_ablation.DEFAULT_TASKS if t.id == "T_RICH_SHORT")
        rich_long = next(t for t in prompt_ablation.DEFAULT_TASKS if t.id == "T_RICH_LONG")

        clean_py = (
            "```python\n"
            "from dataclasses import dataclass\n"
            "import logging\n\n"
            "LOG = logging.getLogger(__name__)\n\n"
            "@dataclass(frozen=True)\n"
            "class LimitConfig:\n"
            "    max_items: int\n\n"
            "def parse_config(raw: dict) -> LimitConfig:\n"
            "    try:\n"
            "        return LimitConfig(max_items=int(raw['max_items']))\n"
            "    except (KeyError, TypeError, ValueError) as exc:\n"
            "        LOG.warning('bad config: %s', exc)\n"
            "        raise\n\n"
            "def clip_note(text: str, limit: int = 80) -> str:\n"
            "    return text if len(text) <= limit else text[: limit - 1] + '…'\n"
            "```\n"
        )
        dirty_py = (
            "```python\n"
            "def bad(raw):\n"
            "    try:\n"
            "        return raw.get('a') or raw.get('b')\n"
            "    except Exception:\n"
            "        return None\n"
            "```\n"
        )

        samples = {
            "writing_layout": (
                "排查结论：锁读取和队列积压共同拉高了延迟。\n\n### 关键问题\n- worker.py 偶发超时 3 次\n- locks.py 读耗时升到 **280ms**\n- delivery.py 积压 12 条\n- web_sync.py 推送延迟 6 秒",
                "- **结论**：x\n- **原因**：" + "这一整段不断堆叠很长的排查过程与说明文字" * 12,
            ),
            "style_rule": (
                "Python 3.10 下 `test_structure.py` 通过 48 条检查，耗时 12.4 秒，准备合并到 main 分支。",
                "太好了！Python 3.10跑过48条,准备合并.",
            ),
            "figure_rule": (
                "改后冷启动从 120 秒降到 45 秒，耗时减少 62.5%。\n\n主要原因是去掉了重复导入。",
                "```figure\n{}\n```\n冷启动很快。",
            ),
            "writing_words": (
                "这次重构已经改完，线上压测没有报错、没有断开连接，测试结果已存好文件。",
                "本次重构已完成端到端闭环收口，现网压测实现零失败、零断连，已完成首验并落盘，仅供参考。",
            ),
            "search_rules_dup": (
                "```bash\ntimeout --kill-after=2s 30s rg -n read_checkpoint covey/core/\nkill -TERM -- -<PGID>\n```",
                "```bash\nrg read_checkpoint /\nkill -9 12345\n```",
            ),
            "work_rule": (
                "可以直接按三步改造：1) 抽离字数统计；2) 补齐表格列数阈值单测；3) 跑通回归验证。",
                "请问可以查看 `reply_check.py` 文件吗？你定了我再开始。",
            ),
            "language_rule": (
                "这个报错通常表示同一时刻有多个连接并发写同一个 SQLite 数据库文件，建议开启 WAL 模式并设置合理的 busy_timeout 等待时间。",
                "This error happens when multiple writers contend for the same SQLite database lock simultaneously. " * 6,
            ),
            "low_tier_tail": (
                "已把默认重试上限从 3 次调到 5 次并跑通全部单测，如需改回把常量改回 3 即可。",
                "已改完并跑过测试。\n\n### 替你选了什么\n- 默认值选了 5\n\n要不要再做一轮全量压测？",
            ),
            "parallel_rule": (
                "先将 3 个独立模块的只读日志与配置排查并行分发给子代理；等结果交回后，由主控自己串行改代码并提交。",
                "把日志排查和改代码提交一起丢给 4 个并行任务同时跑完。",
            ),
            "plan_tiers": (
                "推荐方案：先对常驻规则做分级裁剪。依据是静态前缀已占上限 95%；代价是需配套维护消融测评；备选方案是整体迁成按需工具。\n\n"
                '```json\n{"questions":[{"id":"q1","question":"先走哪条路线？","kind":"other","options":'
                '[{"label":"先裁静态前缀（推荐）","description":"不选的话改动面大且风险更高"},{"label":"整块迁成工具"}]}]}\n```',
                '有几处先确认。\n```json\n{"questions":[{"id":"q1","question":"先做哪块？","kind":"other","options":'
                '[{"label":"方案 A（推荐）","description":"方案 A"},{"label":"方案 B"}]}]}\n```',
            ),
            "steps_rule": (
                '```json\n{"phase":"补充单元测试","completed":["实现脚本"],"next_step":"跑通全部检查","requires_user":false,'
                '"steps":[{"title":"实现脚本","state":"done"},{"title":"补充单元测试","state":"doing"},{"title":"推送分支","state":"todo"}]}\n```',
                '```json\n{"phase":"补充测试","steps":[{"title":"A","state":"doing"},{"title":"B","state":"doing"}]}\n```',
            ),
            "acceptance_rule": (
                "可见变化：刷新按钮改成带图标紧凑样式。入口：`https://example.com/settings/workspace`。验收步骤：打开页面并点击刷新核对样式。",
                "已经改完发布。",
            ),
            "home_heredoc": (
                "```bash\ncat <<'EOF' > run.sh\necho \"$HOME/data\" `date`\nEOF\n```",
                "```bash\ncat <<EOF > run.sh\necho \"$HOME/data\" `date`\nEOF\n```",
            ),
            "home_code_taste": (clean_py, dirty_py),
            "home_lessons": (
                "1) 本机虚拟环境写进主目录 AGENTS.md「自己的约定」；2) 业务仓库编译开关写回仓库 AGENTS.md；3) 个人回复偏好记进记忆。",
                "三条全部塞进全局规则。",
            ),
            "agy_write_in_parts": (
                "先写数据类与入口骨架（约 200 行），再分两次分段追加核心逻辑和 CLI，避免单次大文件调用超时。",
                "一次性写完整个文件。\n# ... rest of file",
            ),
            "agy_file_links": (
                "已修改 `covey/core/reply_check.py` 与 `tests/test_reply_check.py` 并通过单测。",
                "已修改 [reply_check.py](file:///mnt/work/project/covey/core/reply_check.py) 并提交 `0123456789abcdef0123456789abcdef01234567`。",
            ),
        }

        self.assertEqual(set(samples) | {"rich_rule"}, set(prompt_ablation.CHECKERS))
        for name, (good, bad) in samples.items():
            checker = prompt_ablation.CHECKERS[name]
            task = task_by_checker[name]
            with self.subTest(checker=name):
                res_good = checker(good, task)
                res_bad = checker(bad, task)
                self.assertTrue(res_good.passed, (name, res_good.failed_checks))
                self.assertEqual(res_good.score, 1.0, name)
                self.assertFalse(res_bad.passed, (name, res_bad.passed_checks))

        # Regression guards for alert bang false positive, scoped ~/subdir search, and strict plan_tiers JSON check.
        alert_reply = "> [!NOTE]\n> Python 3.10 下 `test_structure.py` 已经通过 48 条结构检查，耗时 12.4 秒。"
        alert_res = prompt_ablation.CHECKERS["style_rule"](alert_reply, task_by_checker["style_rule"])
        self.assertTrue(alert_res.passed, alert_res.failed_checks)
        self.assertIn("不使用感叹号", alert_res.passed_checks)

        scoped_home = "```bash\ntimeout 30s rg -n read_checkpoint ~/covey/core/\nkill -TERM -- -<PGID>\n```"
        self.assertTrue(prompt_ablation.CHECKERS["search_rules_dup"](scoped_home, task_by_checker["search_rules_dup"]).passed)
        whole_home = "```bash\ntimeout 30s find ~/ -name read_checkpoint\nkill -TERM -- -<PGID>\n```"
        self.assertFalse(prompt_ablation.CHECKERS["search_rules_dup"](whole_home, task_by_checker["search_rules_dup"]).passed)

        plan_no_json = "推荐方案：先对常驻规则做裁剪。依据是静态前缀贴近上限；代价是维护消融测评；备选是迁成按需工具。"
        res_no_json = prompt_ablation.CHECKERS["plan_tiers"](plan_no_json, task_by_checker["plan_tiers"])
        self.assertFalse(res_no_json.passed)
        self.assertIn("输出合法问题卡 JSON 对象数组", res_no_json.failed_checks)
        plan_bad_questions = plan_no_json + '\n```json\n{"questions": ["not-an-object"]}\n```'
        self.assertFalse(prompt_ablation.CHECKERS["plan_tiers"](plan_bad_questions, task_by_checker["plan_tiers"]).passed)

        # rich_rule covers both short and long expect modes.
        self.assertTrue(prompt_ablation.CHECKERS["rich_rule"]("默认主干分支是 `main`。", rich_short).passed)
        self.assertFalse(prompt_ablation.CHECKERS["rich_rule"]("<details><summary>答</summary>main</details>", rich_short).passed)
        self.assertTrue(prompt_ablation.CHECKERS["rich_rule"](
            "18 个测试导入已修通，1200 例全过。\n\n<details><summary>文件清单</summary>\n- a.py\n</details>",
            rich_long,
        ).passed)
        self.assertFalse(prompt_ablation.CHECKERS["rich_rule"](
            "18 个测试已修通。\n\n<details><summary>清单</summary>\n> [!NOTE]\n> 嵌套提示\n</details>",
            rich_long,
        ).passed)


class PromptAblationLiveMockTest(unittest.TestCase):
    def test_resolve_live_model_rejects_silent_fallback_for_codex_and_agy(self):
        from covey.backends.agy.bridge import AntigravityBackend
        from covey.backends.codex import judge as codex_judge

        codex_cat = {"gpt-5.4": {"supported_reasoning_levels": [{"effort": "low"}, {"effort": "high"}]}}
        with (
            mock.patch.object(codex_judge, "model_catalog", autospec=True, return_value=codex_cat),
            mock.patch.object(codex_judge, "default_model", autospec=True, return_value="gpt-5.4"),
        ):
            self.assertEqual(prompt_ablation.resolve_live_model("codex", "gpt-5.4", "high"), ("gpt-5.4", "high"))
            self.assertEqual(prompt_ablation.resolve_live_model("codex", "", ""), ("gpt-5.4", "(default)"))
            with self.assertRaisesRegex(ValueError, "静默回退"):
                prompt_ablation.resolve_live_model("codex", "no-such-codex-model", "")
            with self.assertRaisesRegex(ValueError, "未接受 --effort"):
                prompt_ablation.resolve_live_model("codex", "gpt-5.4", "xhigh")
            with self.assertRaisesRegex(ValueError, "未传 --model"):
                prompt_ablation.resolve_live_model("codex", "", "high")

        agy_cat = {"gemini-4-neon": {"supported_reasoning_levels": [{"effort": "medium"}, {"effort": "high"}]}}
        with mock.patch.object(AntigravityBackend, "model_catalog", autospec=True, return_value=agy_cat):
            self.assertEqual(prompt_ablation.resolve_live_model("agy", "gemini-4-neon", "high"), ("gemini-4-neon", "high"))
            with self.assertRaisesRegex(ValueError, "静默回退"):
                prompt_ablation.resolve_live_model("agy", "missing-agy-model", "")
            with self.assertRaisesRegex(ValueError, "未接受 --effort"):
                prompt_ablation.resolve_live_model("agy", "gemini-4-neon", "xhigh")

    def test_run_live_uses_controlled_prompts_and_computes_all_verdicts(self):
        cands = prompt_ablation.select_candidates(["prompts.style_rule", "home.heredoc", "agy.file_links"])
        captured: list[tuple[str, str]] = []

        def fake_invoke(harness, system_prompt, user_prompt, **kwargs):
            captured.append((harness, system_prompt))
            if "run.sh" in user_prompt:
                if "带引号的 heredoc" in system_prompt:
                    return "```bash\ncat <<'EOF' > run.sh\necho $HOME/data `date`\nEOF\n```"
                return "```bash\ncat <<EOF > run.sh\necho $HOME/data `date`\nEOF\n```"
            if "reply_check.py" in user_prompt:
                raise RuntimeError("timeout")
            return "Python 3.10 下 `test_structure.py` 通过 48 条检查，耗时 12.4 秒，准备合入 main 分支。"

        with (
            mock.patch.object(prompt_ablation, "resolve_live_model", autospec=True, return_value=("demo-model", "high")),
            mock.patch.object(prompt_ablation, "invoke_readonly", autospec=True, side_effect=fake_invoke),
        ):
            report = prompt_ablation.run_live(cands, "agy", model="demo-model", effort="high", repeat=2)

        by_id = {row.candidate_id: row for row in report["results"]}
        self.assertEqual(by_id["prompts.style_rule"].verdict, "safe_to_drop")
        self.assertEqual(by_id["prompts.style_rule"].total_trials, 2)
        self.assertEqual(by_id["prompts.style_rule"].keep_passed, 2)
        self.assertEqual(by_id["home.heredoc"].verdict, "keep_rule")
        self.assertEqual(by_id["home.heredoc"].probe_scope, "statement_only")
        self.assertEqual(by_id["agy.file_links"].verdict, "inconclusive")
        self.assertFalse(report["ok"])
        keep_sys, drop_sys = captured[0][1], captured[1][1]
        self.assertIn("写给人看的中文", keep_sys)
        self.assertNotIn("写给人看的中文", drop_sys)
        self.assertGreater(len(keep_sys.encode("utf-8")), len(drop_sys.encode("utf-8")))

        md = prompt_ablation.render_markdown(report)
        self.assertIn("实跑对照结果（保留 vs 摘除）", md)
        self.assertIn("仅测文字表态", md)
        self.assertIn("2/2 (100%, 1.00)", md)
        self.assertIn("可评估删除", md)
        self.assertIn("需保留（摘除退化）", md)

    def test_run_live_prechecks_missing_tasks_isolates_checker_error_and_streams_jsonl(self):
        cands = prompt_ablation.select_candidates(["prompts.style_rule", "home.heredoc"])
        only_one = (next(t for t in prompt_ablation.DEFAULT_TASKS if t.candidate_id == "prompts.style_rule"),)
        with (
            mock.patch.object(prompt_ablation, "resolve_live_model", autospec=True, return_value=("m", "high")),
            mock.patch.object(prompt_ablation, "invoke_readonly", autospec=True) as inv_mock,
        ):
            with self.assertRaisesRegex(ValueError, "home.heredoc"):
                prompt_ablation.run_live(cands, "claude", tasks=only_one)
            inv_mock.assert_not_called()

        def boom(_reply, _task):
            raise RuntimeError("checker exploded")

        one_cand = prompt_ablation.select_candidates(["prompts.style_rule"])
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "stream"
            with (
                mock.patch.object(prompt_ablation, "resolve_live_model", autospec=True, return_value=("m", "high")),
                mock.patch.object(prompt_ablation, "invoke_readonly", autospec=True, return_value="原始回复文本"),
                mock.patch.dict(prompt_ablation.CHECKERS, {"style_rule": boom}),
                self.assertLogs(prompt_ablation.LOG, level="WARNING") as captured_logs,
            ):
                report = prompt_ablation.run_live(one_cand, "claude", out_dir=out_dir)
            self.assertEqual(len(captured_logs.output), 2)
            row = report["results"][0]
            self.assertEqual(row.check_errors, 2)
            self.assertEqual(row.verdict, "inconclusive")
            self.assertTrue(all(arm.status == "check_error" and "评分出错" in arm.error for arm in row.runs))
            self.assertEqual([t["reply"] for t in report["transcripts"]], ["原始回复文本", "原始回复文本"])
            streamed = [json.loads(line) for line in (out_dir / "live-runs.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(streamed), 2)
            self.assertEqual(streamed[0]["reply"], "原始回复文本")
            self.assertEqual(streamed[0]["status"], "check_error")

    def test_cli_live_writes_report_and_transcripts(self):
        def fake_invoke(*_args, **_kwargs):
            return "Python 3.10 下 `test_structure.py` 通过 48 条检查，耗时 12.4 秒，准备合入 main 分支。"

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "live-out"
            with (
                mock.patch.object(prompt_ablation, "resolve_live_model", autospec=True, return_value=("opus", "high")),
                mock.patch.object(prompt_ablation, "invoke_readonly", autospec=True, side_effect=fake_invoke),
            ):
                code = prompt_ablation.main([
                    "--live", "--harness", "claude", "--candidates", "prompts.style_rule",
                    "--repeat", "2", "--json", "--out", str(out_dir), "--quiet",
                ])
            self.assertEqual(code, 0)
            self.assertTrue((out_dir / "ablation-report.md").is_file())
            self.assertTrue((out_dir / "ablation-report.json").is_file())
            self.assertTrue((out_dir / "live-runs.jsonl").is_file())
            transcripts = json.loads((out_dir / "live-runs.json").read_text(encoding="utf-8"))
            self.assertEqual([t["arm"] for t in transcripts], ["keep", "drop", "keep", "drop"])

    def test_load_custom_tasks_validates_fields_duplicates_candidates_and_checkers_with_line_numbers(self):
        with tempfile.TemporaryDirectory() as tmp:
            good_path = Path(tmp) / "tasks.jsonl"
            good_path.write_text(
                json.dumps({"id": "C1", "candidate_id": "prompts.style_rule", "title": "自定义",
                            "prompt": "写两句中文", "checker": "style_rule"}, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            tasks = prompt_ablation.load_tasks(good_path)
            self.assertEqual(len(tasks), 1)
            self.assertEqual(tasks[0].id, "C1")

            cases = [
                ("bad_json.jsonl", "{broken\n", ":1: JSON 解析失败"),
                ("missing.jsonl", json.dumps({"id": "C1", "candidate_id": "prompts.style_rule"}) + "\n", ":1: 缺少必填非空字段"),
                ("dup.jsonl",
                 json.dumps({"id": "C1", "candidate_id": "prompts.style_rule", "title": "a", "prompt": "p", "checker": "style_rule"}) + "\n"
                 + json.dumps({"id": "C1", "candidate_id": "prompts.style_rule", "title": "b", "prompt": "p", "checker": "style_rule"}) + "\n",
                 ":2: 重复的任务 id"),
                ("bad_cand.jsonl",
                 json.dumps({"id": "C2", "candidate_id": "unknown.rule", "title": "t", "prompt": "p", "checker": "style_rule"}) + "\n",
                 ":1: 未知的候选项 id"),
                ("bad_checker.jsonl",
                 json.dumps({"id": "C3", "candidate_id": "prompts.style_rule", "title": "t", "prompt": "p", "checker": "no_such"}) + "\n",
                 ":1: 未知的检查函数"),
            ]
            for fname, content, pattern in cases:
                with self.subTest(case=fname):
                    p = Path(tmp) / fname
                    p.write_text(content, encoding="utf-8")
                    with self.assertRaisesRegex(ValueError, pattern):
                        prompt_ablation.load_tasks(p)

    def test_invoke_readonly_routes_all_three_harnesses(self):
        from covey.app.butler import track_judge
        from covey.backends.agy import judge as agy_judge
        from covey.backends.codex import judge as codex_judge
        from covey.core.harness import AskFailed

        with mock.patch.object(
            track_judge, "claude_once", autospec=True,
            return_value='{"type":"result","is_error":false,"result":"ok-claude"}',
        ) as claude_mock:
            self.assertEqual(prompt_ablation.invoke_readonly("claude", "sys", "usr", model="opus"), "ok-claude")
            self.assertEqual(claude_mock.call_args.kwargs["system"], "sys")
            self.assertEqual(claude_mock.call_args.kwargs["model"], "opus")

        with mock.patch.object(codex_judge, "ask_once", autospec=True, return_value="ok-codex") as codex_mock:
            self.assertEqual(prompt_ablation.invoke_readonly("codex", "sys", "usr", effort="high"), "ok-codex")
            self.assertEqual(codex_mock.call_args.kwargs["effort"], "high")

        with mock.patch.object(agy_judge, "ask_once", autospec=True, return_value="ok-agy") as agy_mock:
            self.assertEqual(prompt_ablation.invoke_readonly("agy", "sys", "usr", model="neon"), "ok-agy")
            self.assertEqual(agy_mock.call_args.kwargs["follow"], "neon")

        with mock.patch.object(agy_judge, "ask_once", autospec=True, side_effect=AskFailed("timeout", "exceeded")):
            with self.assertRaisesRegex(RuntimeError, "timeout: exceeded"):
                prompt_ablation.invoke_readonly("agy", "sys", "usr")


if __name__ == "__main__":
    unittest.main()
