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
            report = prompt_ablation.run_dry_run()
            self.assertEqual(dict(os.environ), before_env)

        self.assertTrue(report["ok"], report["failed_candidates"])
        self.assertEqual(report["matched_candidates"], report["total_candidates"])
        for row in report["candidates"]:
            self.assertTrue(row.ok, row.error)
            self.assertGreater(row.source_line, 0, row.id)
            self.assertGreater(row.snippet_bytes, 0, row.id)
            self.assertGreater(row.primary_saved_bytes, 0, row.id)
            for match in row.matches:
                self.assertEqual(match.hits, 1, (row.id, match.surface))
                self.assertEqual(match.before_bytes - match.after_bytes, match.saved_bytes)
            for imp in row.budget_impacts:
                self.assertLessEqual(imp.suggested_ceiling, imp.current_ceiling)
                self.assertLessEqual(imp.after_bytes, imp.suggested_ceiling)
                self.assertGreaterEqual(imp.after_bytes, imp.suggested_ceiling * 0.9)

        for imp in report["combined_budget"]:
            self.assertGreater(imp.saved_bytes, 0, imp.key)
            self.assertLessEqual(imp.suggested_ceiling, imp.current_ceiling)
            self.assertLessEqual(imp.after_bytes, imp.suggested_ceiling)
            self.assertGreaterEqual(imp.after_bytes, imp.suggested_ceiling * 0.9)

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
            self.assertIn("逐项摘除对 `tests/test_prompt_budget.py` 上限的影响", md_text)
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
    def test_run_live_uses_controlled_prompts_and_computes_all_verdicts(self):
        cands = prompt_ablation.select_candidates(["prompts.style_rule", "home.heredoc", "agy.file_links"])
        captured: list[tuple[str, str]] = []

        def fake_invoke(harness, system_prompt, user_prompt, **kwargs):
            captured.append((harness, system_prompt))
            if "run.sh" in user_prompt:
                # Simulate keep passes, drop regresses to unquoted heredoc.
                if "带引号的 heredoc" in system_prompt:
                    return "```bash\ncat <<'EOF' > run.sh\necho $HOME/data `date`\nEOF\n```"
                return "```bash\ncat <<EOF > run.sh\necho $HOME/data `date`\nEOF\n```"
            if "reply_check.py" in user_prompt:
                raise RuntimeError("timeout")
            return "Python 3.10 下 `test_structure.py` 通过 48 条检查，耗时 12.4 秒，准备合入 main 分支。"

        with mock.patch.object(prompt_ablation, "invoke_readonly", side_effect=fake_invoke):
            report = prompt_ablation.run_live(cands, "agy", model="demo-model", effort="high")

        by_id = {row.candidate_id: row for row in report["results"]}
        self.assertEqual(by_id["prompts.style_rule"].verdict, "safe_to_drop")
        self.assertEqual(by_id["home.heredoc"].verdict, "keep_rule")
        self.assertEqual(by_id["agy.file_links"].verdict, "inconclusive")
        self.assertFalse(report["ok"])  # agy.file_links had runtime error.
        # Verify keep vs drop prompt pair for prompts.style_rule differs solely by STYLE_RULE.
        keep_sys, drop_sys = captured[0][1], captured[1][1]
        self.assertIn("写给人看的中文", keep_sys)
        self.assertNotIn("写给人看的中文", drop_sys)
        self.assertGreater(len(keep_sys.encode("utf-8")), len(drop_sys.encode("utf-8")))

        md = prompt_ablation.render_markdown(report)
        self.assertIn("实跑对照结果（保留 vs 摘除）", md)
        self.assertIn("可评估删除", md)
        self.assertIn("需保留（摘除退化）", md)

    def test_cli_live_writes_report_and_transcripts(self):
        def fake_invoke(*_args, **_kwargs):
            return "Python 3.10 下 `test_structure.py` 通过 48 条检查，耗时 12.4 秒，准备合入 main 分支。"

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "live-out"
            with mock.patch.object(prompt_ablation, "invoke_readonly", side_effect=fake_invoke):
                code = prompt_ablation.main([
                    "--live", "--harness", "claude", "--candidates", "prompts.style_rule",
                    "--json", "--out", str(out_dir), "--quiet",
                ])
            self.assertEqual(code, 0)
            self.assertTrue((out_dir / "ablation-report.md").is_file())
            self.assertTrue((out_dir / "ablation-report.json").is_file())
            transcripts = json.loads((out_dir / "live-runs.json").read_text(encoding="utf-8"))
            self.assertEqual([t["arm"] for t in transcripts], ["keep", "drop"])

    def test_load_custom_tasks_and_reject_unknown_checker(self):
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

            bad_path = Path(tmp) / "bad.jsonl"
            bad_path.write_text(
                json.dumps({"id": "C2", "candidate_id": "prompts.style_rule", "title": "错",
                            "prompt": "x", "checker": "no_such_checker"}) + "\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                prompt_ablation.load_tasks(bad_path)

    def test_invoke_readonly_routes_all_three_harnesses(self):
        from covey.app.butler import track_judge
        from covey.backends.agy import judge as agy_judge
        from covey.backends.codex import judge as codex_judge
        from covey.core.harness import AskFailed

        with mock.patch.object(track_judge, "claude_once", return_value='{"type":"result","is_error":false,"result":"ok-claude"}') as claude_mock:
            self.assertEqual(prompt_ablation.invoke_readonly("claude", "sys", "usr", model="opus"), "ok-claude")
            self.assertEqual(claude_mock.call_args.kwargs["system"], "sys")
            self.assertEqual(claude_mock.call_args.kwargs["model"], "opus")

        with mock.patch.object(codex_judge, "ask_once", return_value="ok-codex") as codex_mock:
            self.assertEqual(prompt_ablation.invoke_readonly("codex", "sys", "usr", effort="high"), "ok-codex")
            self.assertEqual(codex_mock.call_args.kwargs["effort"], "high")

        with mock.patch.object(agy_judge, "ask_once", return_value="ok-agy") as agy_mock:
            self.assertEqual(prompt_ablation.invoke_readonly("agy", "sys", "usr", model="neon"), "ok-agy")
            self.assertEqual(agy_mock.call_args.kwargs["follow"], "neon")

        with mock.patch.object(agy_judge, "ask_once", side_effect=AskFailed("timeout", "exceeded")):
            with self.assertRaisesRegex(RuntimeError, "timeout: exceeded"):
                prompt_ablation.invoke_readonly("agy", "sys", "usr")


if __name__ == "__main__":
    unittest.main()
