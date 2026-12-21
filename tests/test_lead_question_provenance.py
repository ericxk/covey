"""Regression tests for project lead question-card background, provenance and Feishu display:
1. PROJECT_ASK schema exposes summary, source_topics and decision_pack fields while keeping tool budget under ceiling.
2. Checkpoint summary & source_topics survive normalization and deferred question registration.
3. Lead silent-wake turns enforce CONTEXT and PROVENANCE bounce across all kinds with single-source auto-link fallback.
4. web_pairing resolves 5-level source_topics (max 6 + omitted count) and retains provenance on closed questions.
5. question_display and question_cards render top provenance + summary + multi-line decision_pack within Feishu limits.
"""
from __future__ import annotations

import dataclasses
import json
import os
import re
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support.records import write_job, write_topic

from covey.app.project import project_lead
from covey.app.questions import question_display
from covey.app.web import web_pairing
from covey.backends.agy.home import EAGER_BYTES, tool_size
from covey.cards import question_cards
from covey.core import butler_tool_specs, card_limits, checkpoint, desk_state, projects, question_gate, ui_samples
from covey.core.jobs import checkpoint_file, find_job_record
from test_project_lead import CHAT, LEAD, PID, ToolsCase

GREY_LINK_RE = re.compile(r"<font\s+color=['\"]grey['\"][^>]*>[^<]*\[[^\]]+\]\([^)]+\)[^<]*</font>")


def _walk_markdowns(node) -> list[str]:
    found = []
    if isinstance(node, dict):
        if node.get("tag") == "markdown" and isinstance(node.get("content"), str):
            found.append(node["content"])
        for val in node.values():
            found.extend(_walk_markdowns(val))
    elif isinstance(node, list):
        for item in node:
            found.extend(_walk_markdowns(item))
    return found


class ProjectAskSchemaAndBudgetTest(unittest.TestCase):
    def test_project_ask_exposes_summary_source_topics_and_decision_pack_within_budget(self):
        props = butler_tool_specs.PROJECT_ASK["input_schema"]["properties"]
        self.assertIn("summary", props)
        self.assertIn("source_topics", props)
        q_props = props["questions"]["items"]["properties"]
        for field in ("background", "evidence", "cost", "plan_title", "plan_url"):
            self.assertIn(field, q_props, f"missing {field} on PROJECT_ASK question schema")

        from covey.core import device_tools
        for autowake in ("1", "0"):
            env = {"COVEY_PROJECT_LEAD": "p1", "COVEY_COLLAB": "1", "COVEY_PROJECT_AUTOWAKE": autowake}
            lead = butler_tool_specs.listed(env)
            lead_bytes = sum(tool_size({"description": t["description"], "inputSchema": t["input_schema"]}) for t in lead)
            dev_bytes = sum(tool_size({"description": t["description"], "inputSchema": t.get("input_schema", t.get("inputSchema"))}) for t in device_tools.TOOLS)
            self.assertLessEqual(lead_bytes, 14000)
            self.assertLessEqual(lead_bytes + dev_bytes, EAGER_BYTES - 50)


class CheckpointSummaryPersistenceTest(unittest.TestCase):
    def test_card_summary_and_source_topics_preserved_when_questions_non_empty(self):
        cp = {
            "requires_user": True,
            "origin": "project_ask",
            "summary": "T2594 已完成冷启动定位，当前有两个上线选项需要拍板。",
            "source_topics": ["topic_a", "topic_b", "topic_a"],
            "question": "T2594 已完成冷启动定位，当前有两个上线选项需要拍板。",
            "questions": [{"id": "q1", "question": "今天先上第一批吗？", "kind": "decision"}],
        }
        qs = checkpoint.normalize_questions(cp["questions"], checkpoint.question_summary(cp))
        self.assertEqual(checkpoint.card_summary(cp, qs), cp["summary"])
        self.assertEqual(checkpoint.card_source_topics(cp), ["topic_a", "topic_b"])

        # Fallback question text equal to questions[0]["question"] must not fabricate a bogus card summary.
        bare_cp = {
            "requires_user": True,
            "question": "今天先上第一批吗？",
            "questions": [{"id": "q1", "question": "今天先上第一批吗？", "kind": "decision"}],
        }
        self.assertEqual(checkpoint.card_summary(bare_cp, qs), "")


class LeadContextAndProvenanceGateTest(ToolsCase):
    def _add_member(self, tid: str, number: int, title: str) -> str:
        write_topic(self.state, topic_id=tid, chat_id=CHAT, harness_id="claude", topic_number=number,
                    title=title, project=projects.project_field(PID, projects.MEMBER))
        projects.update(self.state, PID, lambda data: data.setdefault("threads", []).append(tid))
        return tid

    def test_question_gate_bounces_missing_context_even_for_high_risk_owner_asked_and_blocked(self):
        for q in (
            {"id": "dep", "question": "现在部署到用户本机吗？", "kind": "deploy",
             "options": [{"label": "部署", "grants_approval": True}, {"label": "先不部署"}],
             "deploy": {"commits": ["abc1234"], "topics": ["T2594"], "target": "用户本机"}},
            {"id": "own", "question": "你来定这次是否开放给全员？", "kind": "owner_asked",
             "options": [{"label": "开放"}, {"label": "先试点"}]},
            {"id": "blk", "question": "缺少现网表名，请告知后继续？", "kind": "blocked"},
        ):
            with self.subTest(kind=q["kind"]):
                bounce = question_gate.check([q], require_context=True)
                self.assertIsNotNone(bounce)
                self.assertIn(question_gate.CONTEXT, bounce.reasons)
                # Restating the question itself does not count as effective background.
                restated = question_gate.check([q], summary=q["question"], require_context=True)
                self.assertIsNotNone(restated)
                self.assertIn(question_gate.CONTEXT, restated.reasons)
                # Providing real background (>= 15 chars, not restating) clears CONTEXT.
                ok = question_gate.check(
                    [q],
                    summary="T2594 已完成压测并验证主路径无回退，只差你拍板上线时机。",
                    require_context=True,
                )
                self.assertIsNone(ok)

    def test_lead_silent_wake_bounces_missing_provenance_with_woken_labels_and_auto_links_single_source(self):
        m1 = self._add_member("member_t2594_" + "a" * 19, 2594, "冷启排查")
        # Write a receipt taken by lead-job.
        item = project_lead.add_receipt(self.state, PID, "thread_end", "T2594 已完成冷启定位", thread=m1)
        inbox_path = project_lead.inbox_dir(self.state, PID) / f"{item['id']}.json"
        saved = json.loads(inbox_path.read_text())
        saved["taken_by"] = "lead-job"
        inbox_path.write_text(json.dumps(saved, ensure_ascii=False))

        q = {
            "id": "route", "header": "上线方式", "question": "先灰度还是直接全量？", "kind": "decision",
            "background": "冷启耗时从 4.2s 降到 0.9s，但缓存预热会多占 180MB 内存，需要决定发布策略。",
            "options": [
                {"label": "先灰度（推荐）", "description": "不选的话全量若遇峰值抖动需紧急回滚"},
                {"label": "直接全量", "description": "立刻全员生效但风险更高"},
            ],
        }
        first = self.tool("project_ask", questions=[q])
        self.assertFalse(first["ok"], first)
        self.assertIn("T2594", first["text"])
        self.assertIn("source_topics", first["text"])
        self.assertEqual(find_job_record(self.state, "lead-job")[question_gate.FIELD]["reasons"], [question_gate.PROVENANCE])

        # Second call still omits source_topics -> must not get stuck, and auto-links the unique waking topic.
        second = self.tool("project_ask", questions=[q])
        self.assertTrue(second["ok"], second)
        cp = checkpoint.read_checkpoint(checkpoint_file(self.state, "lead-job"))
        self.assertEqual(cp.get("source_topics"), [m1])
        self.assertTrue(cp.get("source_topics_auto"))

    def test_project_ask_validates_source_topics_and_passes_pure_owner_turn_without_members(self):
        # Owner-direct turn (not wake) with no member topics passes cleanly without provenance bounce.
        write_job(self.state, "owner-turn", topic_id=LEAD, chat_id=CHAT, job_id=2, status="running",
                  message_id="om_owner_direct_1", user_text="这个专项怎么分批推进？")
        q = {
            "id": "plan", "question": "先做哪一块？", "kind": "decision",
            "options": [
                {"label": "先做后端（推荐）", "description": "不选的话前端没有接口可联调"},
                {"label": "先做前端", "description": "需要先写假数据"},
            ],
        }
        ok = self.tool("project_ask", job="owner-turn", questions=[q])
        self.assertTrue(ok["ok"], ok)

        # Unknown or path-traversal source_topic is refused at boundary.
        bad = self.refused("project_ask", source_topics=["T99999"], summary="已有完整背景说明，足够十五个字以上。", questions=[q])
        self.assertIn("T99999", bad)
        traversal = self.refused("project_ask", source_topics=["../outside"], summary="已有完整背景说明，足够十五个字以上。", questions=[q])
        self.assertIn("找不到话题", traversal)

        # Existing member passed as T-number is resolved to topic_id and persisted in checkpoint.
        m2 = self._add_member("member_t2899_" + "b" * 19, 2899, "工作台后端")
        good = self.tool(
            "project_ask",
            source_topics=["T2899"],
            summary="T2899 工作台一期后端已过五轮复审，现需决定合入顺序。",
            questions=[q],
        )
        self.assertTrue(good["ok"], good)
        cp = checkpoint.read_checkpoint(checkpoint_file(self.state, "lead-job"))
        self.assertEqual(cp.get("summary"), "T2899 工作台一期后端已过五轮复审，现需决定合入顺序。")
        self.assertEqual(cp.get("source_topics"), [m2])
        self.assertFalse(cp.get("source_topics_auto", False))

    def test_defer_checkpoint_question_persists_summary_source_topics_and_auto_linked(self):
        m1 = self._add_member("member_t2594_" + "e" * 19, 2594, "冷启排查")
        cp_path = checkpoint_file(self.state, "lead-job")
        cp_path.parent.mkdir(parents=True, exist_ok=True)
        cp_path.write_text(json.dumps({
            "requires_user": True,
            "origin": "project_ask",
            "summary": "T2594 已完成压测并确认方案，请拍板是否立即上线。",
            "source_topics": [m1],
            "source_topics_auto": True,
            "question": "T2594 已完成压测并确认方案，请拍板是否立即上线。",
            "questions": [{"id": "q1", "question": "今天上线吗？", "kind": "decision"}],
        }, ensure_ascii=False))
        claude = self.app.topics.apps["claude"]
        ctx = dataclasses.replace(claude.harness.context, topic_id=LEAD)
        job = SimpleNamespace(
            checkpoint_path=str(cp_path), job_id=1, message_id="lead-job",
            topic_id=LEAD, chat_id=CHAT, trace_lock=self.app.runtime.jobs.lock,
            progress=None, checkpoint_question_deferred=False,
            checkpoint_question_registration_pending=False, checkpoint_question_error="",
            native_question_deferred=False, native_question_active=False,
            bridge_run_id="run-1", web_reply="",
        )
        claude.runs._leave_checkpoint_question(ctx, job, mock.Mock(outcome=None, is_error=False, text="好"))
        q_files = list((self.state / "questions").glob("*.json"))
        self.assertEqual(len(q_files), 1)
        saved = json.loads(q_files[0].read_text())
        self.assertEqual(saved.get("summary"), "T2594 已完成压测并确认方案，请拍板是否立即上线。")
        self.assertEqual(saved.get("source_topics"), [m1])
        self.assertTrue(saved.get("auto_linked"))


class WebPairingFiveLevelProvenanceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)
        patcher = mock.patch.dict(os.environ, {projects.ENV: "1"})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.chat = "oc_owner_1"
        self.pid = "projprov0001"
        self.lead = projects.lead_topic_id(self.chat, self.pid)
        projects.create(self.state, projects.new_record(chat_id=self.chat, name="产品体验", goal="体验升级",
                                                        project_id=self.pid, now=time.time()))
        write_topic(self.state, topic_id=self.lead, chat_id=self.chat, harness_id="claude",
                    project=projects.project_field(self.pid, projects.LEAD))

    def _member(self, num: int, title: str, custody: str = desk_state.CUSTODY_DELEGATED) -> str:
        tid = f"mem_{num:04d}_" + "a" * 23
        write_topic(self.state, topic_id=tid, chat_id=self.chat, harness_id="claude",
                    topic_number=num, custom_title=title, project=projects.project_field(self.pid, projects.MEMBER))
        projects.update(self.state, self.pid, lambda data: data.setdefault("threads", []).append(tid))
        if custody == desk_state.CUSTODY_OWNER:
            desk_state.set_custody(self.state, tid, desk_state.CUSTODY_OWNER, by=desk_state.CUSTODY_SOURCES[0])
        return tid

    def test_five_level_resolution_priority_cap_and_closed_retention(self):
        t1 = self._member(1001, "显式来源一")
        t2 = self._member(1002, "审批来源二")
        t3 = self._member(1003, "交回来源三")
        t4 = self._member(1004, "收件箱来源四")
        t5 = self._member(1005, "正文推断五", custody=desk_state.CUSTODY_OWNER)
        t6 = self._member(1006, "正文推断六")
        self._member(1007, "超出上限七")

        write_job(self.state, "lead-job-1", topic_id=self.lead, chat_id=self.chat, job_id=10, status="waiting_user",
                  message_id="lead-job-1",
                  handoff_ref={"from_room": f"topic:{t3}", "kind": "ask_lead", "to_room": f"lead:{self.pid}"})
        item = project_lead.add_receipt(self.state, self.pid, "thread_end", "T1004 完成", thread=t4)
        inbox_path = project_lead.inbox_dir(self.state, self.pid) / f"{item['id']}.json"
        saved = json.loads(inbox_path.read_text())
        saved["taken_by"] = "lead-job-1"
        inbox_path.write_text(json.dumps(saved, ensure_ascii=False))

        row = {
            "token": "tok_five_1",
            "topic_id": self.lead,
            "chat_id": self.chat,
            "job_id": 10,
            "job_key": "lead-job-1",
            "origin": "project_ask",
            "status": "pending",
            "question_message_id": "om_q_five",
            "created_at": time.time(),
            "summary": "汇总 T1005、T1006、T1007 与不存在的 T99999 的结论。",
            "source_topics": [t1],
            "questions": [
                {
                    "id": "dep",
                    "question": "部署这批吗？",
                    "kind": "deploy",
                    "deploy": {"commits": ["abc1234"], "topics": ["T1002", t1], "target": "本机"},
                    "options": [{"label": "部署", "grants_approval": True}, {"label": "先不"}],
                }
            ],
        }
        job_records = [find_job_record(self.state, "lead-job-1")]
        open_view = web_pairing.question(row, self.lead, 3, project=self.pid, number=0, records=job_records, state=self.state)
        self.assertEqual(open_view["summary"], "汇总 T1005、T1006、T1007 与不存在的 T99999 的结论。")
        self.assertEqual(open_view["source_topic_key"], t1)
        got = open_view["source_topics"]
        self.assertEqual([x["topic_key"] for x in got], [t1, t2, t3, t4, t5, t6])
        self.assertEqual(open_view.get("source_topics_omitted"), 1)
        self.assertFalse(got[0].get("inferred", False))
        self.assertTrue(got[4].get("inferred"))
        self.assertEqual(got[4]["custody"], desk_state.CUSTODY_OWNER)
        self.assertEqual(got[0]["number"], 1001)
        self.assertEqual(got[0]["title"], "显式来源一")

        # Closed question retains source_topic_key, source_topics, summary AND stays identical without records (push_question path).
        closed_row = {**row, "status": "answered", "answers": {"dep": {"answers": ["部署"]}}}
        closed_full = web_pairing.question(closed_row, self.lead, 3, project=self.pid, number=0, records=job_records, state=self.state)
        closed_push = web_pairing.question(closed_row, self.lead, 3, project=self.pid, number=0, records=(), state=self.state)
        self.assertEqual(closed_full["source_topic_key"], t1)
        self.assertEqual(closed_full["source_topics"], open_view["source_topics"])
        self.assertEqual(closed_full["summary"], open_view["summary"])
        self.assertEqual(closed_push["source_topic_key"], closed_full["source_topic_key"])
        self.assertEqual(closed_push["source_topics"], closed_full["source_topics"])


class FeishuQuestionCardProvenanceAndDecisionPackTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)
        patcher = mock.patch.dict(os.environ, {projects.ENV: "1"})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.chat = "oc_owner_feishu"
        self.pid = "projcard0001"
        self.lead = projects.lead_topic_id(self.chat, self.pid)
        projects.create(self.state, projects.new_record(chat_id=self.chat, name="体验升级", goal="体验",
                                                        project_id=self.pid, now=time.time()))
        write_topic(self.state, topic_id=self.lead, chat_id=self.chat, harness_id="claude",
                    project=projects.project_field(self.pid, projects.LEAD))

    def _member_with_link(self, num: int, title: str, thread_id: str) -> str:
        tid = f"card_m_{num}_" + "c" * 20
        write_topic(self.state, topic_id=tid, chat_id=self.chat, harness_id="claude",
                    topic_number=num, custom_title=title, root_id=f"om_root_{num}", thread_id=thread_id,
                    project=projects.project_field(self.pid, projects.MEMBER))
        projects.update(self.state, self.pid, lambda data: data.setdefault("threads", []).append(tid))
        links_path = self.state / "topic-links.json"
        existing = json.loads(links_path.read_text()) if links_path.exists() else {}
        existing[tid] = {"messages": {f"om_root_{num}": {"thread_id": thread_id, "position": str(num), "at": time.time()}}}
        links_path.write_text(json.dumps(existing, ensure_ascii=False))
        return tid

    def test_owner_view_and_feishu_card_render_provenance_summary_and_multiline_decision_pack(self):
        t1 = self._member_with_link(2594, "冷启排查", "omt_2594")
        t2 = self._member_with_link(2899, "工作台一期后端", "omt_2899")
        t3 = self._member_with_link(2956, "第三条来源", "omt_2956")

        long_bg = "第一段：冷启动在 64 并发下从 4.2s 降到 0.9s，已覆盖 T2594 与 T2899 全部主路径。\n第二段：预热会多占 180MB 内存，仍在容器预算内。"
        record = {
            "token": "tok_card_prov",
            "topic_id": self.lead,
            "chat_id": self.chat,
            "job_id": 42,
            "job_key": "lead-42",
            "origin": "project_ask",
            "at_top": True,
            "status": "pending",
            "blocking": True,
            "created_at": time.time(),
            "summary": "结合 T2594 冷启排查和 T2899 后端改造结果，需要你拍板上线策略。",
            "source_topics": [t1, t2, t3],
            "questions": [
                {
                    "id": "rollout",
                    "header": "发布策略",
                    "question": "这一批先灰度还是直接全量？",
                    "kind": "decision",
                    "background": long_bg,
                    "evidence": "压测 p99 降低 78%，零错误日志",
                    "cost": "不选灰度若遇极端流量需整包回滚",
                    "plan_title": "T2963 设计方案",
                    "plan_url": "https://docs.example.com/docx/plan2963",
                    "options": [
                        {"label": "先灰度（推荐）", "description": "不选灰度若遇极端流量需整包回滚"},
                        {"label": "直接全量", "description": "立刻全员生效"},
                    ],
                },
                {
                    "id": "dep",
                    "header": "部署确认",
                    "question": "是否同步部署到本机现网？",
                    "kind": "deploy",
                    "context": "已完成全量回归与跨仓检查。\n涉及两条子线的交付提交。",
                    "deploy": {"commits": ["abc1234"], "topics": ["T2594", "T2899"], "target": "本机现网"},
                    "options": [
                        {"label": "同意部署", "grants_approval": True},
                        {"label": "暂不部署", "grants_approval": False},
                    ],
                },
            ],
        }
        ctx = SimpleNamespace(state_dir=self.state, profile=None)
        with mock.patch("covey.core.web_sync.page_url", return_value="https://web.example.com"):
            view = question_display.owner_view(ctx, record)
            card = question_display.standalone_card(ctx, record)

        # Deep web link points to project conversation rather than bare root URL.
        self.assertEqual(view[question_cards.WEB_URL], f"https://web.example.com/projects/{self.pid}")
        self.assertEqual(len(view[question_cards.SOURCE_LINKS]), 3)
        self.assertIn("omt_2594", view[question_cards.SOURCE_LINKS][0]["thread_url"])
        self.assertEqual(view[question_cards.SOURCE_LINKS][0]["web_url"], f"https://web.example.com/topics/{t1}")

        # Card obeys Feishu limits and never nests Markdown links inside grey font tags.
        self.assertLessEqual(ui_samples.nodes(card), card_limits.TARGET_NODES)
        self.assertLessEqual(ui_samples.size(card), card_limits.TARGET_BYTES)
        markdowns = _walk_markdowns(card)
        joined = "\n---\n".join(markdowns)
        for text in markdowns:
            self.assertIsNone(GREY_LINK_RE.search(text), f"link nested inside grey font: {text}")

        # Top provenance + summary block is right above form with <= 2 links + '等 3 个' + web deep link.
        elements = card["body"]["elements"]
        form_idx = next(i for i, el in enumerate(elements) if el.get("tag") == "form")
        self.assertGreaterEqual(form_idx, 2)
        top_prov = elements[form_idx - 1]
        self.assertEqual(top_prov.get("tag"), "markdown")
        self.assertIn("依据来自：", top_prov["content"])
        self.assertIn("T2594", top_prov["content"])
        self.assertIn("T2899", top_prov["content"])
        self.assertIn("等 3 个", top_prov["content"])
        self.assertIn(f"[网页看上下文](https://web.example.com/projects/{self.pid})", top_prov["content"])
        self.assertIn("结合", top_prov["content"])

        # Decision pack renders multi-line background, evidence, cost, plan link without 120-char truncation or literal \n.
        self.assertNotIn("&#92;n", joined)
        self.assertIn("背景：", joined)
        self.assertIn("\n第二段：预热会多占 180MB 内存", joined)
        self.assertIn("<font color='grey'>实测依据：</font>压测 p99 降低 78%", joined)
        self.assertIn("<font color='grey'>不选代价：</font>不选灰度若遇极端流量需整包回滚", joined)
        self.assertIn("[T2963 设计方案](https://docs.example.com/docx/plan2963)", joined)
        # deploy.topics rendered as clickable Feishu links.
        self.assertIn("涉及话题：", joined)
        self.assertIn("omt_2594", joined)

    def test_provenance_summary_degrades_on_compact_levels_and_blocked_renders_background(self):
        long_summary = "这是一段用于测试飞书问题卡紧凑模式降级的超长总背景说明，" + ("含多个话题上下文与实测结论数据；" * 20)
        rec = {
            "token": "tok_compact_1",
            "topic_id": self.lead,
            "chat_id": self.chat,
            "job_id": 43,
            "origin": "project_ask",
            "status": "pending",
            "blocking": True,
            "created_at": time.time(),
            "summary": long_summary,
            question_cards.SOURCE_LINKS: [
                {"number": 2594, "title": "冷启排查", "thread_url": "https://applink.feishu.cn/client/thread/open?open_chat_id=oc_x&open_thread_id=omt_1", "web_url": "https://web.example.com/topics/t1"},
            ],
            question_cards.SOURCE_TOTAL: 1,
            question_cards.WEB_URL: f"https://web.example.com/projects/{self.pid}",
            "questions": [
                {
                    "id": "blk",
                    "header": "环境阻塞",
                    "question": "请确认测试集群名称？",
                    "kind": "blocked",
                    "background": "T2594 排查阶段发现预发与线上集群配置不一致，需要核对目标集群。\n第二行补充：目前仅剩一个阻塞项待确认。",
                }
            ],
        }
        el_normal = question_cards.provenance_element(rec, compact=0)
        el_compact2 = question_cards.provenance_element(rec, compact=2)
        el_brief = question_cards.provenance_element(rec, compact=question_cards.BRIEF)
        self.assertIsNotNone(el_normal)
        self.assertIsNotNone(el_compact2)
        self.assertIsNone(el_brief)
        self.assertLess(len(el_compact2["content"]), len(el_normal["content"]))
        card = question_cards.question_card(rec, "", "体验升级")
        joined = "\n".join(_walk_markdowns(card))
        self.assertIn("第二行补充：目前仅剩一个阻塞项待确认", joined)

    def test_source_topic_resolution_rejects_path_traversal_and_caches_missing_numbers(self):
        t1 = self._member_with_link(2901, "性能压测", "omt_2901")
        # Path traversal strings are ignored by web_pairing and never produce bogus source items.
        row = {
            "token": "tok_sec_1",
            "topic_id": self.lead,
            "chat_id": self.chat,
            "job_id": 50,
            "status": "pending",
            "source_topics": ["../secrets", "a/b", ".hidden", t1],
            "summary": "排查 T99999 与 T2901 的回归结果，确认是否放行。",
            "questions": [{"id": "q1", "question": "继续？", "options": []}],
        }
        # First call populates the directory-mtime index (including T2901 and missing T99999).
        items, omitted = web_pairing.resolve_question_sources(row, self.lead, project=self.pid, state=self.state)
        self.assertEqual(omitted, 0)
        self.assertEqual([it["topic_key"] for it in items], [t1])

        # Mark the topics folder as settled (>2s old) and verify repeated missing-number lookups do zero topic.json reads.
        topics_dir = self.state / "topics"
        old = time.time() - 10.0
        os.utime(topics_dir, (old, old))
        web_pairing.resolve_question_sources(row, self.lead, project=self.pid, state=self.state)
        with mock.patch.object(web_pairing, "read_object", wraps=web_pairing.read_object) as read_spy:
            items2, _ = web_pairing.resolve_question_sources(row, self.lead, project=self.pid, state=self.state)
        self.assertEqual([it["topic_key"] for it in items2], [t1])
        self.assertEqual(read_spy.call_count, 0)

    def test_settled_owner_view_skips_source_and_link_scans(self):
        from covey.app import topic_links
        from covey.core import topics as core_topics

        t1 = self._member_with_link(2911, "来源甲", "omt_2911")
        t2 = self._member_with_link(2912, "来源乙", "omt_2912")
        base_record = {
            "token": "tok_settled_skip",
            "topic_id": self.lead,
            "chat_id": self.chat,
            "job_id": 61,
            "job_key": "lead-61",
            "origin": "project_ask",
            "at_top": True,
            "blocking": True,
            "created_at": time.time(),
            "summary": "汇总 T2911 和 T2912 的进展。",
            "source_topics": [t1, t2],
            "questions": [
                {
                    "id": "q1",
                    "header": "部署确认",
                    "question": "是否部署？",
                    "kind": "deploy",
                    "background": "涉及 T2911 和 T2912。",
                    "deploy": {"commits": ["abc1234"], "topics": ["T2911", "T2912"], "target": "本机"},
                    "options": [{"label": "部署", "grants_approval": True}, {"label": "暂不"}],
                }
            ],
            "answers": {"q1": {"answers": ["部署"]}},
        }
        ctx = SimpleNamespace(state_dir=self.state, profile=None, topic_id=self.lead)
        for status in ("submitting", "answered", "cancelled", "superseded", "set_aside", "uncertain"):
            rec = {**base_record, "status": status}
            with (
                self.subTest(status=status),
                mock.patch.object(web_pairing, "resolve_question_sources", side_effect=AssertionError("should not scan sources")),
                mock.patch.object(topic_links, "linkify_many", side_effect=AssertionError("should not linkify")),
                mock.patch.object(topic_links, "linkify", side_effect=AssertionError("should not linkify")),
                mock.patch.object(core_topics, "find_topic_by_number", side_effect=AssertionError("should not lookup T number")),
            ):
                view = question_display.owner_view(ctx, rec)
                self.assertNotIn(question_cards.SOURCE_LINKS, view)
                self.assertNotIn(question_cards.SUMMARY_LINKED, view)
                self.assertNotIn(question_cards.LINKED_FIELDS, view["questions"][0])
                self.assertNotIn(question_cards.SCOPE_TOPIC_LINKS, view["questions"][0])

    def test_at_top_standalone_card_calls_owner_view_once(self):
        t1 = self._member_with_link(2921, "顶卡来源", "omt_2921")
        ctx = SimpleNamespace(state_dir=self.state, profile=None, topic_id=self.lead)
        for status in ("pending", "answered"):
            rec = {
                "token": f"tok_at_top_{status}",
                "topic_id": self.lead,
                "chat_id": self.chat,
                "job_id": 62,
                "at_top": True,
                "status": status,
                "blocking": True,
                "created_at": time.time(),
                "summary": "汇总 T2921 的结果。",
                "source_topics": [t1],
                "questions": [{"id": "q1", "question": "继续？", "options": [{"label": "是"}]}],
                **({"answers": {"q1": {"answers": ["是"]}}} if status == "answered" else {}),
            }
            with (
                self.subTest(status=status),
                mock.patch.object(question_display, "owner_view", wraps=question_display.owner_view) as view_spy,
            ):
                card = question_display.standalone_card(ctx, rec)
                self.assertIsInstance(card, dict)
                self.assertEqual(view_spy.call_count, 1)

    def test_resolve_question_sources_early_exits_before_inbox_scan_when_cap_reached(self):
        members = [self._member_with_link(2930 + i, f"来源{i}", f"omt_293{i}") for i in range(6)]
        item = project_lead.add_receipt(self.state, self.pid, "thread_end", "额外收件箱", thread=members[0])
        inbox_path = project_lead.inbox_dir(self.state, self.pid) / f"{item['id']}.json"
        saved = json.loads(inbox_path.read_text())
        saved["taken_by"] = "lead-job-cap"
        inbox_path.write_text(json.dumps(saved, ensure_ascii=False))

        row = {
            "token": "tok_cap_early",
            "topic_id": self.lead,
            "chat_id": self.chat,
            "job_id": 63,
            "job_key": "lead-job-cap",
            "origin": "project_ask",
            "status": "pending",
            "source_topics": members,
            "questions": [{"id": "q1", "question": "继续？", "options": []}],
        }
        with mock.patch.object(project_lead, "taken_receipts", side_effect=AssertionError("should stop before inbox scan")):
            items, omitted = web_pairing.resolve_question_sources(row, self.lead, project=self.pid, state=self.state)
            self.assertEqual(len(items), web_pairing.MAX_SOURCE_TOPICS)
            self.assertEqual(omitted, 0)

            short_row = {**row, "source_topics": members[:3]}
            items3, omitted3 = web_pairing.resolve_question_sources(
                short_row, self.lead, project=self.pid, state=self.state, limit=3,
            )
            self.assertEqual(len(items3), 3)
            self.assertEqual(omitted3, 0)

    def test_paint_standalone_and_paint_mirror_build_cards_outside_card_lock(self):
        from covey.feishu.messenger import CardWriteOp, CardWriteResult

        browse_dir = self.state / "browse-cards"
        browse_dir.mkdir(parents=True, exist_ok=True)
        (browse_dir / "om_standalone.json").write_text(json.dumps({
            "card_id": "card_standalone", "topic_id": self.lead, "chat_id": self.chat,
            "question_token": "0123456789abcdef", "sequence": 1,
        }))
        (browse_dir / "om_mirror.json").write_text(json.dumps({
            "card_id": "card_mirror", "topic_id": self.lead, "chat_id": self.chat,
            "question_token": "0123456789abcdef", "sequence": 1,
        }))
        voice = SimpleNamespace(safe_key=lambda mid: mid)
        harness = SimpleNamespace(voice=voice)
        runtime = SimpleNamespace(log=lambda _msg: None)
        display = question_display.QuestionDisplay(
            harness, runtime=runtime, messenger=mock.Mock(), cards=mock.Mock(), questions=mock.Mock(),
        )
        ctx = SimpleNamespace(state_dir=self.state, profile=None, topic_id=self.lead)
        rec = {
            "token": "0123456789abcdef",
            "topic_id": self.lead,
            "chat_id": self.chat,
            "job_id": 64,
            "at_top": True,
            "status": "answered",
            "question_message_id": "om_standalone",
            "card_id": "card_standalone",
            "mirror_message_id": "om_mirror",
            "mirror_card_id": "card_mirror",
            "questions": [{"id": "q1", "question": "继续？", "options": [{"label": "是"}]}],
            "answers": {"q1": {"answers": ["是"]}},
        }

        events: list[str] = []
        real_lock = question_display.resource_lock

        class TrackedLock:
            def __init__(self, kind, key):
                self._ctx = real_lock(kind, key)
                self._kind = kind

            def __enter__(self):
                events.append(f"lock_enter:{self._kind}")
                return self._ctx.__enter__()

            def __exit__(self, *exc):
                events.append(f"lock_exit:{self._kind}")
                return self._ctx.__exit__(*exc)

        real_standalone = question_display.standalone_card
        real_owner_view = question_display.owner_view

        with (
            mock.patch.object(question_display, "resource_lock", side_effect=TrackedLock),
            mock.patch.object(question_display, "deliver_card", return_value=CardWriteResult(ok=True, op=CardWriteOp.PUT)),
            mock.patch.object(question_display, "standalone_card",
                              side_effect=lambda *a, **kw: (events.append("build_standalone"), real_standalone(*a, **kw))[1]),
            mock.patch.object(question_display, "owner_view",
                              side_effect=lambda *a, **kw: (events.append("build_owner_view"), real_owner_view(*a, **kw))[1]),
        ):
            display.paint_standalone(ctx, rec)
            self.assertLess(events.index("build_standalone"), events.index("lock_enter:card"))

            events.clear()
            self.assertTrue(display.paint_mirror(ctx, rec))
            self.assertLess(events.index("build_owner_view"), events.index("lock_enter:card"))

    def test_settled_card_repaint_scale_io_and_latency_budget(self):
        from covey.app import topic_links
        from covey.core import topics as core_topics

        topics_dir = self.state / "topics"
        links_data: dict = {}
        sample_members: list[str] = []
        for idx in range(1, 301):
            tid = f"scale_{idx:04d}_" + "d" * 20
            folder = topics_dir / tid
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "topic.json").write_text(json.dumps({
                "topic_id": tid, "chat_id": self.chat, "harness_id": "claude",
                "topic_number": 5000 + idx, "custom_title": f"规模测试 {idx}", "root_id": f"om_r_{idx}",
            }, ensure_ascii=False))
            links_data[tid] = {"messages": {f"om_r_{idx}": {"thread_id": f"omt_{idx}", "position": str(idx), "at": 1700000000.0}}}
            if idx >= 297:
                sample_members.append(tid)
        (self.state / "topic-links.json").write_text(json.dumps(links_data, ensure_ascii=False))
        old = time.time() - 10.0
        os.utime(topics_dir, (old, old))
        core_topics.clear_topic_number_index(self.state)

        ctx = SimpleNamespace(state_dir=self.state, profile=None, topic_id=self.lead)
        base = {
            "token": "tok_scale_perf",
            "topic_id": self.lead,
            "chat_id": self.chat,
            "job_id": 65,
            "job_key": "lead-65",
            "origin": "project_ask",
            "at_top": True,
            "blocking": True,
            "created_at": time.time(),
            "summary": "汇总 T5300、T5299、T5298、T5297。",
            "source_topics": sample_members,
            "questions": [{
                "id": "q1", "header": "发布", "question": "是否发布？", "kind": "deploy",
                "deploy": {"commits": ["abc1234"], "topics": ["T5300", "T5299", "T5298", "T5297"], "target": "本机"},
                "options": [{"label": "发布", "grants_approval": True}, {"label": "暂不"}],
            }],
            "answers": {"q1": {"answers": ["发布"]}},
        }
        states = [
            {**base, "status": "submitting"},
            {**base, "status": "answered", "delivery_state": "queued", "continuation_job_id": 99},
            {**base, "status": "answered", "delivery_state": "running", "continuation_job_id": 99},
            {**base, "status": "answered", "delivery_state": "done", "continuation_job_id": 99},
        ]
        with (
            mock.patch.object(core_topics, "read_object", side_effect=AssertionError("settled paint must not scan topic.json")),
            mock.patch.object(topic_links, "_read_links_data", side_effect=AssertionError("settled paint must not read topic-links.json")),
            mock.patch.object(project_lead, "taken_receipts", side_effect=AssertionError("settled paint must not scan inbox")),
        ):
            started = time.perf_counter()
            for st in states:
                card = question_display.standalone_card(ctx, st)
                self.assertIsInstance(card, dict)
            elapsed = time.perf_counter() - started
        self.assertLess(elapsed, 0.5)

    def test_paint_standalone_and_paint_mirror_recheck_disk_revision_under_card_lock(self):
        from covey.feishu.messenger import CardWriteOp, CardWriteResult

        token = "1122334455667788"
        browse_dir = self.state / "browse-cards"
        browse_dir.mkdir(parents=True, exist_ok=True)
        (browse_dir / "om_st_rev.json").write_text(json.dumps({
            "card_id": "card_st_rev", "topic_id": self.lead, "chat_id": self.chat,
            "question_token": token, "sequence": 1,
        }))
        (browse_dir / "om_mr_rev.json").write_text(json.dumps({
            "card_id": "card_mr_rev", "topic_id": self.lead, "chat_id": self.chat,
            "question_token": token, "sequence": 1,
        }))
        qdir = self.state / "questions"
        qdir.mkdir(parents=True, exist_ok=True)
        qpath = qdir / f"{token}.json"
        base = {
            "token": token,
            "topic_id": self.lead,
            "chat_id": self.chat,
            "job_id": 66,
            "at_top": True,
            "question_message_id": "om_st_rev",
            "card_id": "card_st_rev",
            "mirror_message_id": "om_mr_rev",
            "mirror_card_id": "card_mr_rev",
            "questions": [{"id": "q1", "question": "继续？", "options": [{"label": "是"}]}],
            "answers": {"q1": {"answers": ["是"]}},
        }
        stale = {**base, "revision": 1, "status": "submitting"}
        newer = {**base, "revision": 3, "status": "answered", "delivery_state": "done", "continuation_job_id": 77}
        qpath.write_text(json.dumps(stale, ensure_ascii=False))

        voice = SimpleNamespace(safe_key=lambda mid: mid)
        display = question_display.QuestionDisplay(
            SimpleNamespace(voice=voice), runtime=SimpleNamespace(log=lambda _msg: None),
            messenger=mock.Mock(), cards=mock.Mock(), questions=mock.Mock(),
        )
        ctx = SimpleNamespace(state_dir=self.state, profile=None, topic_id=self.lead)
        locks_taken: list[str] = []
        delivered: list[dict] = []
        real_lock = question_display.resource_lock
        real_standalone = question_display.standalone_card
        real_owner_view = question_display.owner_view

        class TrackedLock:
            def __init__(self, kind, key):
                self._ctx = real_lock(kind, key)
                self._kind = kind

            def __enter__(self):
                locks_taken.append(self._kind)
                return self._ctx.__enter__()

            def __exit__(self, *exc):
                return self._ctx.__exit__(*exc)

        def fake_deliver(_messenger, _op, _profile, **kw):
            delivered.append(kw["card"])
            return CardWriteResult(ok=True, op=CardWriteOp.PUT)

        # Simulate another process advancing disk from rev 1 (submitting) to rev 3 (answered/done) while card is built.
        def build_then_advance_standalone(c, r):
            built = real_standalone(c, r)
            if r.get("revision") == 1:
                qpath.write_text(json.dumps(newer, ensure_ascii=False))
            return built

        def build_then_advance_view(c, r):
            built = real_owner_view(c, r)
            if r.get("revision") == 1:
                qpath.write_text(json.dumps(newer, ensure_ascii=False))
            return built

        with (
            mock.patch.object(question_display, "resource_lock", side_effect=TrackedLock),
            mock.patch.object(question_display, "deliver_card", side_effect=fake_deliver),
            mock.patch.object(question_display, "standalone_card", side_effect=build_then_advance_standalone),
        ):
            display.paint_standalone(ctx, stale)
        self.assertEqual(locks_taken, ["card"])
        self.assertIn("#77", json.dumps(delivered[-1], ensure_ascii=False))
        self.assertNotIn("正在发送", json.dumps(delivered[-1], ensure_ascii=False))

        # Repeat for paint_mirror starting from rev 1 again.
        qpath.write_text(json.dumps(stale, ensure_ascii=False))
        locks_taken.clear()
        with (
            mock.patch.object(question_display, "resource_lock", side_effect=TrackedLock),
            mock.patch.object(question_display, "deliver_card", side_effect=fake_deliver),
            mock.patch.object(question_display, "owner_view", side_effect=build_then_advance_view),
        ):
            self.assertTrue(display.paint_mirror(ctx, stale))
        self.assertEqual(locks_taken, ["card"])
        self.assertIn("#77", json.dumps(delivered[-1], ensure_ascii=False))
        self.assertNotIn("正在发送", json.dumps(delivered[-1], ensure_ascii=False))

    def test_paint_mirror_redraws_when_copy_files_panel_changes_with_same_status(self):
        from covey.feishu.messenger import CardWriteOp, CardWriteResult

        token = "8877665544332211"
        browse_dir = self.state / "browse-cards"
        browse_dir.mkdir(parents=True, exist_ok=True)
        (browse_dir / "om_mr_files.json").write_text(json.dumps({
            "card_id": "card_mr_files", "topic_id": self.lead, "chat_id": self.chat,
            "question_token": token, "sequence": 1,
        }))
        voice = SimpleNamespace(safe_key=lambda mid: mid)
        display = question_display.QuestionDisplay(
            SimpleNamespace(voice=voice), runtime=SimpleNamespace(log=lambda _msg: None),
            messenger=mock.Mock(), cards=mock.Mock(), questions=mock.Mock(),
        )
        ctx = SimpleNamespace(state_dir=self.state, profile=None, topic_id=self.lead)
        rec = {
            "token": token,
            "topic_id": self.lead,
            "chat_id": self.chat,
            "job_id": 67,
            "revision": 2,
            "status": "answered",
            "mirror_message_id": "om_mr_files",
            "mirror_card_id": "card_mr_files",
            "questions": [{"id": "q1", "question": "继续？", "options": [{"label": "是"}]}],
            "answers": {"q1": {"answers": ["是"]}},
        }
        old_panel = [{"tag": "markdown", "content": "旧产物列表"}]
        new_panel = [{"tag": "markdown", "content": "新产物列表"}]
        delivered: list[dict] = []

        def fake_deliver(_messenger, _op, _profile, **kw):
            delivered.append(kw["card"])
            return CardWriteResult(ok=True, op=CardWriteOp.PUT)

        with (
            mock.patch.object(display, "copy_files", side_effect=[(old_panel, "done"), (new_panel, "done")]),
            mock.patch.object(display, "listed_copy"),
            mock.patch.object(question_display, "deliver_card", side_effect=fake_deliver),
        ):
            self.assertTrue(display.paint_mirror(ctx, rec))
        rendered = json.dumps(delivered[-1], ensure_ascii=False)
        self.assertIn("新产物列表", rendered)
        self.assertNotIn("旧产物列表", rendered)

    def test_resolve_question_sources_level4_counts_all_omitted_and_provenance_skips_settled(self):
        from covey.cards import question_cards

        members = [self._member_with_link(400 + i, f"子话题 {i}", f"omt_lv4_{i}") for i in range(1, 6)]
        row = {
            "token": "tok_lv4_omitted",
            "topic_id": self.lead,
            "chat_id": self.chat,
            "job_id": 68,
            "job_key": "lead-68",
            "origin": "project_ask",
            "status": "pending",
            "questions": [{"id": "q1", "question": "继续？", "options": []}],
        }
        receipts = [{"thread": tid} for tid in members]
        with mock.patch.object(project_lead, "taken_receipts", return_value=receipts):
            items, omitted = web_pairing.resolve_question_sources(
                row, self.lead, project=self.pid, state=self.state, limit=3,
            )
        self.assertEqual(len(items), 3)
        self.assertEqual(omitted, 2)

        settled = {
            "status": "answered",
            "summary": "应被跳过",
            question_cards.SOURCE_LINKS: [{"number": 401, "title": "子话题 1", "thread_url": "https://example.invalid/1"}],
            question_cards.SOURCE_TOTAL: 1,
        }
        self.assertIsNone(question_cards.provenance_element(settled))


if __name__ == "__main__":
    unittest.main()
