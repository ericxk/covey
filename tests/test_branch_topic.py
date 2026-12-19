"""Web branch-with-context launch (app/web/web_launch.py, app/launch/switch_handoff.py, app/turns/runs.py,
app/web/web_collect.py): opening an independent topic from an existing topic's read-only transcript snapshot
without native Harness session cloning, across Claude Code, Codex and Antigravity, while the source topic is
idle or running, downgrading inherited repositories to read-only and never waking a project's lead."""
from __future__ import annotations

import os
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support.world import LaunchCase

from covey.app.launch import switch_handoff
from covey.app.project import project_lead
from covey.app.web import web_collect, web_launch
from covey.core import projects
from covey.core.butler import butler_topic_id
from covey.core.history_storage import append_history, history_lines
from covey.core.jobs import BridgeReplyJob, topic_job_records, upsert_job_record
from covey.core.state import read_object, write_json
from covey.core.topics import load_topic, topic_file, topic_key


CHAT = "chat"


class BranchTopicTests(LaunchCase):
    """End-to-end backend tests for web launch with ``from_topic`` / ``from_seq`` / ``excerpt``."""

    def setUp(self):
        super().setUp()
        self.env = SimpleNamespace(
            topics=self.app.topics,
            runtime=self.app.runtime,
            state_dir=self.ctx.state_dir,
            profile=self.ctx.profile,
        )
        self.web_ctx = SimpleNamespace(
            state_dir=self.ctx.state_dir,
            profile=self.ctx.profile,
            default_workdir=self.work,
        )
        self.app.runtime.access.allows_device = lambda chat, alias: True
        self.app.runtime.access.feishu_deliverable = lambda chat: False
        self.src_root = "om_src_root"
        self.src_id = topic_key(CHAT, self.src_root)
        self._seed_source_topic(rounds=5)

    def _seed_source_topic(self, rounds: int = 5, repos: list[dict] | None = None, running: bool = False):
        state = Path(self.ctx.state_dir)
        tfile = topic_file(state, self.src_id)
        tdir = tfile.parent
        tdir.mkdir(parents=True, exist_ok=True)
        write_json(tfile, {
            "topic_id": self.src_id,
            "topic_number": 42,
            "chat_id": CHAT,
            "root_id": self.src_root,
            "harness_id": "claude",
            "model": "claude-sonnet",
            "effort": "high",
            "binding_revision": 1,
            "workspace_name": "home",
            "workdir": str(self.work),
            "workspace_locked": True,
            "harness_locked": True,
            "model_settings_snapshot": True,
            "origin": {"kind": "web", "title": "数据合成策略讨论"},
            "run_dir": str(self.root / "runs" / "src-run"),
            "repos": repos if repos is not None else [
                {
                    "name": "covey",
                    "path": str(self.work),
                    "mode": "write",
                    "worktree": str(self.root / "wt" / "covey"),
                    "branch": "topic/T42-src",
                    "base": "origin/main@abc1234",
                    "base_oid": "a" * 40,
                    "source": "cli",
                },
            ],
        }, ensure_ascii=False, indent=2)
        hpath = tdir / "history.jsonl"
        if hpath.exists():
            hpath.unlink()
        for n in range(1, rounds + 1):
            append_history(hpath, "user", f"原话题第 {n} 轮提问：排查细节 {n}", {"message_id": f"m-u-{n}"})
            append_history(hpath, "assistant", f"原话题第 {n} 轮回答：阶段结论 {n}", {"message_id": f"m-a-{n}"})
        if running:
            append_history(hpath, "user", "原话题运行中最新追问：继续压测", {"message_id": "m-u-live"})
            upsert_job_record(
                state,
                "m-u-live",
                topic_id=self.src_id,
                chat_id=CHAT,
                job_id=99,
                status="running",
                backend="claude",
                kind="chat",
            )

    def _model_menu(self):
        return {
            "claude:claude-sonnet": {
                "harness": "claude",
                "model": "claude-sonnet",
                "label": "Claude Sonnet",
                "levels": ["low", "medium", "high"],
                "recommended": "high",
                "work_modes": [],
            },
            "codex:gpt-5": {
                "harness": "codex",
                "model": "gpt-5",
                "label": "GPT-5",
                "levels": ["low", "medium", "high"],
                "recommended": "high",
                "work_modes": [],
            },
            "agy:gemini-pro": {
                "harness": "agy",
                "model": "gemini-pro",
                "label": "Gemini Pro",
                "levels": ["low", "medium", "high"],
                "recommended": "high",
                "work_modes": [],
            },
        }

    def _launch_branch(self, op_id: str, model_key: str, text: str = "单独验证这个子问题", **extra):
        payload = {
            "text": text,
            "model": model_key,
            "effort": "high",
            "work_mode": "",
            "from_topic": self.src_id,
            **extra,
        }
        with mock.patch("covey.app.launch_models.available_models", return_value=self._model_menu()), \
                mock.patch("covey.app.card_lanes.after_ack"):
            answer = web_launch.launch(self.env, op_id, CHAT, payload)
        rec = read_object(web_launch.record_path(self.ctx.state_dir, op_id))
        return answer, rec

    def test_cross_three_harnesses_inject_readonly_transcript_without_native_fork(self):
        state = Path(self.ctx.state_dir)
        for harness_name, model_key in (
            ("claude", "claude:claude-sonnet"),
            ("codex", "codex:gpt-5"),
            ("agy", "agy:gemini-pro"),
        ):
            with self.subTest(harness=harness_name):
                op_id = f"op-branch-{harness_name}"
                answer, rec = self._launch_branch(
                    op_id,
                    model_key,
                    text=f"在 {harness_name} 里继续深挖缓存方案",
                    from_seq=4,
                    excerpt="重点检查缓存失效边界与重放幂等",
                )
                self.assertIn("直接开工", answer)
                new_tid = rec["topic_id"]
                new_data = load_topic(state, new_tid)
                # Lightweight metadata stored in topic.json without native forked_from.
                self.assertNotIn("forked_from", new_data)
                self.assertEqual(new_data["branched_from"]["key"], self.src_id)
                self.assertEqual(new_data["branched_from"]["number"], 42)
                self.assertEqual(new_data["branched_from"]["title"], "数据合成策略讨论")
                self.assertEqual(new_data["branched_from"]["from_seq"], 4)

                # Read-only transcript file exported with full history including rounds 1-5.
                tpath = state / "topics" / new_tid / "handoff" / "from-T42.md"
                self.assertTrue(tpath.is_file())
                transcript_text = tpath.read_text(encoding="utf-8")
                self.assertIn("原话题第 1 轮提问：排查细节 1", transcript_text)
                self.assertIn("原话题第 5 轮回答：阶段结论 5", transcript_text)
                self.assertIn("仅供只读查阅", transcript_text)

                # User's own Turn 1 history stays clean without boilerplate.
                hrows = [line for line in history_lines(state / "topics" / new_tid / "history.jsonl") if line.strip()]
                self.assertEqual(len(hrows), 1)
                self.assertIn(f"在 {harness_name} 里继续深挖缓存方案", hrows[0])
                self.assertNotIn("完整会话记录：", hrows[0])

                # Turn 1 prompt via Runs._turn_message injects origin, excerpt, recent 1-3 rounds & transcript path.
                app = self.app.topics.apps[harness_name]
                event = {"chat_id": CHAT, "message_id": rec["root_message_id"], "root_id": rec["root_message_id"]}
                tctx = app.submission.event_context(app.harness.context, event)
                job = BridgeReplyJob(
                    job_id=101,
                    chat_id=CHAT,
                    message_id=f"web-{op_id}",
                    user_text=f"在 {harness_name} 里继续深挖缓存方案",
                    prompt_text=f"在 {harness_name} 里继续深挖缓存方案",
                    timeout=60,
                    topic_id=new_tid,
                )
                out_ctx, prompt = app.runs._turn_message(tctx, job, session_id=None)
                self.assertNotIn("fork_session", out_ctx.options)
                self.assertIn("本话题是从原话题 T42「数据合成策略讨论」带上下文另开的独立话题", prompt)
                self.assertIn("重点承接内容（原话题第 4 轮）", prompt)
                self.assertIn("重点检查缓存失效边界与重放幂等", prompt)
                self.assertIn(f"完整会话记录：{tpath}", prompt)
                self.assertEqual(switch_handoff.transcript_path_of(prompt), tpath)
                # Recent 3 rounds present in prompt; round 1 stays in transcript file only.
                self.assertIn("原话题第 3 轮提问：排查细节 3", prompt)
                self.assertIn("原话题第 5 轮回答：阶段结论 5", prompt)
                self.assertNotIn("原话题第 1 轮提问：排查细节 1", prompt)

                # Turn 2 resumed session does not re-inject branch context.
                job2 = BridgeReplyJob(
                    job_id=102,
                    chat_id=CHAT,
                    message_id=f"web-{op_id}-t2",
                    user_text="继续第二步",
                    prompt_text="继续第二步",
                    timeout=60,
                    topic_id=new_tid,
                )
                _, resumed_prompt = app.runs._turn_message(tctx, job2, session_id="sess-existing")
                self.assertNotIn("带上下文另开的独立话题", resumed_prompt)
                self.assertIn("继续第二步", resumed_prompt)

    def test_branch_while_source_topic_is_running_and_repos_downgraded_to_readonly(self):
        state = Path(self.ctx.state_dir)
        self._seed_source_topic(rounds=2, running=True)
        # Even if payload requests a write repo, branching forces every inherited/requested repo to read-only.
        with mock.patch(
            "covey.app.butler.butler_topics.declared_repos",
            return_value=[{"name": "docs-repo", "mode": "write", "path": "/tmp/docs-repo"}],
        ):
            _, rec = self._launch_branch(
                "op-branch-running",
                "codex:gpt-5",
                text="主线还在跑，我先单独核对日志格式",
                repos=[{"name": "docs-repo", "mode": "write"}],
            )
        new_tid = rec["topic_id"]
        new_data = load_topic(state, new_tid)
        repos = new_data.get("repos") or []
        self.assertEqual([r["name"] for r in repos], ["covey", "docs-repo"])
        for repo in repos:
            self.assertEqual(repo["mode"], "read")
            for forbidden in ("worktree", "branch", "base", "base_oid"):
                self.assertNotIn(forbidden, repo)

        tpath = state / "topics" / new_tid / "handoff" / "from-T42.md"
        transcript = tpath.read_text(encoding="utf-8")
        self.assertIn("另开时刻原话题有一轮正在运行中", transcript)
        self.assertIn("原话题运行中最新追问：继续压测", transcript)

        app = self.app.topics.apps["codex"]
        event = {"chat_id": CHAT, "message_id": rec["root_message_id"], "root_id": rec["root_message_id"]}
        tctx = app.submission.event_context(app.harness.context, event)
        job = BridgeReplyJob(
            job_id=201,
            chat_id=CHAT,
            message_id="web-op-branch-running",
            user_text="主线还在跑，我先单独核对日志格式",
            prompt_text="主线还在跑，我先单独核对日志格式",
            timeout=60,
            topic_id=new_tid,
        )
        _, prompt = app.runs._turn_message(tctx, job, session_id=None)
        self.assertIn("原话题在另开时刻有一轮仍在运行中", prompt)
        self.assertIn("引用仓库（一律只读参考）：covey、docs-repo", prompt)

    def test_branch_into_project_never_wakes_lead_and_group_works_with_projects_off(self):
        state = Path(self.ctx.state_dir)
        pid = "proj112233aa"
        gid = "grp112233bb"
        projects.create(state, projects.new_record(chat_id=CHAT, name="专项甲", project_id=pid))
        projects.create(state, projects.new_record(chat_id=CHAT, name="日常分组", project_id=gid, mode=projects.MODE_GROUP))

        # Branching into a managed project even with autowake on and topic_first off writes zero lead receipts.
        with mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_PROJECT_AUTOWAKE": "1", "COVEY_TOPIC_FIRST": "0"}):
            ans_proj, rec_proj = self._launch_branch("op-branch-proj", "claude:claude-sonnet", project_key=pid)
        self.assertIn("归入专项「专项甲」", ans_proj)
        self.assertIn(rec_proj["topic_id"], projects.read_record(state, pid).get("threads") or [])
        self.assertEqual(project_lead.inbox_items(state, pid), [])

        # Branching into a group works even when COVEY_PROJECTS=0.
        with mock.patch.dict(os.environ, {"COVEY_PROJECTS": "0"}):
            ans_grp, rec_grp = self._launch_branch("op-branch-grp", "agy:gemini-pro", project_key=gid)
        self.assertIn("归入分组「日常分组」", ans_grp)
        self.assertIn(rec_grp["topic_id"], projects.read_record(state, gid).get("threads") or [])

    def test_branch_validation_and_idempotency(self):
        state = Path(self.ctx.state_dir)
        base_payload = {"text": "检查参数", "model": "claude:claude-sonnet", "effort": "high", "work_mode": ""}
        with mock.patch("covey.app.launch_models.available_models", return_value=self._model_menu()), \
                mock.patch("covey.app.card_lanes.after_ack"):
            with self.assertRaisesRegex(ValueError, "必须指定原话题"):
                web_launch.launch(self.env, "op-bad-seq-only", CHAT, {**base_payload, "from_seq": 2})
            with self.assertRaisesRegex(ValueError, "必须指定原话题"):
                web_launch.launch(self.env, "op-bad-exc-only", CHAT, {**base_payload, "excerpt": "片段"})
            with self.assertRaisesRegex(ValueError, "格式不对"):
                web_launch.launch(self.env, "op-bad-id", CHAT, {**base_payload, "from_topic": "../etc/passwd"})
            with self.assertRaisesRegex(ValueError, "不存在"):
                web_launch.launch(self.env, "op-missing", CHAT, {**base_payload, "from_topic": "f" * 32})
            with self.assertRaisesRegex(ValueError, "正整数"):
                web_launch.launch(self.env, "op-bad-seq", CHAT, {**base_payload, "from_topic": self.src_id, "from_seq": 0})
            with self.assertRaisesRegex(ValueError, "正整数"):
                web_launch.launch(self.env, "op-bool-seq", CHAT, {**base_payload, "from_topic": self.src_id, "from_seq": True})
            with self.assertRaisesRegex(ValueError, "最多 4000 字"):
                web_launch.launch(self.env, "op-long-exc", CHAT, {**base_payload, "from_topic": self.src_id, "excerpt": "字" * 4001})
            with self.assertRaisesRegex(ValueError, "管家对话"):
                web_launch.launch(self.env, "op-butler", CHAT, {**base_payload, "from_topic": butler_topic_id(CHAT)})

            # Topic belonging to another chat is refused.
            other_id = topic_key("other_chat", "om_other")
            write_json(topic_file(state, other_id), {"topic_id": other_id, "chat_id": "other_chat"}, ensure_ascii=False)
            with self.assertRaisesRegex(ValueError, "不在你的私聊里"):
                web_launch.launch(self.env, "op-other-chat", CHAT, {**base_payload, "from_topic": other_id})

        # Idempotent replay with the same op_id returns the same receipt without creating a second topic.
        ans1, rec1 = self._launch_branch("op-idem", "claude:claude-sonnet", text="幂等验证")
        ans2, rec2 = self._launch_branch("op-idem", "claude:claude-sonnet", text="幂等验证")
        self.assertEqual(ans1, ans2)
        self.assertEqual(rec1["topic_id"], rec2["topic_id"])

    def test_web_collect_exposes_lightweight_branched_from_only_for_branched_topics(self):
        state = Path(self.ctx.state_dir)
        _, rec = self._launch_branch("op-collect", "claude:claude-sonnet", text="验证快照透出")
        new_tid = rec["topic_id"]
        # Seed a finished job record so Collector builds both topics.
        now = time.time()
        upsert_job_record(state, "m-src", topic_id=self.src_id, chat_id=CHAT, job_id=1, status="done", backend="claude", kind="chat")
        upsert_job_record(state, "web-op-collect", topic_id=new_tid, chat_id=CHAT, job_id=2, status="done", backend="claude", kind="chat")

        collector = web_collect.Collector(self.env, shared=web_collect.Shared(), log=lambda _: None)
        branched_items = collector.topic_items(state, CHAT, new_tid, topic_job_records(state, new_tid), now)
        branched_topic = next(it["data"] for it in branched_items if it["type"] == "topic")
        self.assertEqual(
            branched_topic.get("branched_from"),
            {"key": self.src_id, "number": 42, "title": "数据合成策略讨论"},
        )
        # No internal disk paths or timestamps leaked on the wire.
        self.assertEqual(set(branched_topic["branched_from"].keys()), {"key", "number", "title"})

        normal_items = collector.topic_items(state, CHAT, self.src_id, topic_job_records(state, self.src_id), now)
        normal_topic = next(it["data"] for it in normal_items if it["type"] == "topic")
        self.assertNotIn("branched_from", normal_topic)


if __name__ == "__main__":
    unittest.main()
