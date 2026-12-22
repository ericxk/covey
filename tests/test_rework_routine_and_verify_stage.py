"""A lead's ``reuse=routine`` sends (a standing patrol or routine report going on as planned) are logged but kept out of the
rework counts, and a checklist item can say ``stage=deployed`` (已上线待核实: live, not yet checked on the live service)."""
from __future__ import annotations

import datetime as dt
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import test_project_lead as lead_tests
from test_project_lead import CHAT, PID

from covey.app.panels import digest as digest_panel
from covey.app.project import project_lead
from covey.app.web import web_collect
from covey.cards import digest as digest_cards
from covey.core import butler_tool_specs, project_checklist, projects, topic_first, turn_source
from covey.core.jobs import job_key, upsert_job_record


def _iso(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc).isoformat()


class RoutineReuseTest(lead_tests.ToolsCase):
    def _running_topic(self, req="open"):
        data = self.tool("project_topic_start", request_id=req, title="整点巡检通道", prompt="开始整点巡检",
                         readonly=True, why="常驻巡检")["data"]
        job = self.job(req)
        job.execution_started = True
        job.backend_control = SimpleNamespace(steer=mock.Mock(return_value=None), remote=False)
        started = _iso(time.time() - 180)
        upsert_job_record(self.state, job_key(job.message_id, job.job_id), job_id=job.job_id, message_id=job.message_id,
                          chat_id=CHAT, topic_id=data["topic_id"], status="running", created_at=started,
                          updated_at=started)
        return data, job

    def test_routine_passes_the_heavy_topic_guard_and_is_logged_but_not_counted_as_rework(self):
        data, _ = self._running_topic()
        topic = data["topic_id"]
        projects.update(self.state, PID, lambda record: record.update(checklist={"items": [
            {"id": "c1", "criterion": "每小时巡检正常跑通", "topic": topic, "title": "整点巡检"}]}))
        now = time.time()
        for idx in range(project_lead.HEAVY_TURNS):  # Enough ended turns for the topic to count as heavy.
            msg_id, jid = f"om_hist_{idx}", str(100 + idx)
            upsert_job_record(self.state, job_key(msg_id, jid), job_id=jid, message_id=msg_id, chat_id=CHAT,
                              topic_id=topic, status="done", created_at=_iso(now - 3600 + idx * 60),
                              updated_at=_iso(now - 3590 + idx * 60))

        refused = self.tool("project_topic_send", request_id="r0", thread=data["label"], text="执行本小时巡检")
        self.assertFalse(refused["ok"])
        self.assertEqual(refused["data"].get("refused"), "reuse")
        self.assertIn("routine 巡检", refused["text"])

        sent = self.tool("project_topic_send", request_id="r1", thread=data["label"], text="执行本小时巡检", reuse="routine")
        self.assertTrue(sent["ok"], sent)
        self.assertEqual(project_checklist.reworks(self.state, PID), [])
        logged = project_checklist.reworks(self.state, PID, include_routine=True)
        self.assertEqual([(row.reuse, row.items) for row in logged], [(project_checklist.ROUTINE_REUSE, ("c1",))])
        self.assertEqual(project_checklist.rework_counts(logged), {})

        # A real fix still counts, and a line from before with no reuse still reads as rework.
        fixed = self.tool("project_topic_send", request_id="r2", thread=data["label"], text="修复漏报逻辑", reuse="fix", reason="漏边界",
                           entry="派活说明")
        self.assertTrue(fixed["ok"], fixed)
        with open(project_checklist.rework_path(self.state, PID), "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"at": time.time(), "topic": topic, "items": ["c1"], "reuse": "", "job": "old"}) + "\n")
        real = project_checklist.reworks(self.state, PID)
        self.assertEqual([row.reuse for row in real], ["fix", ""])
        self.assertEqual(project_checklist.rework_counts(real), {"c1": 2})
        self.assertEqual(project_checklist.rework_counts(project_checklist.reworks(self.state, PID, include_routine=True)),
                         {"c1": 2})

    def test_steer_on_a_running_topic_still_takes_only_fix_and_an_unknown_reuse_is_refused(self):
        data, job = self._running_topic()
        refused = self.tool("project_topic_send", request_id="s1", thread=data["label"], text="中途插入例行巡检",
                            delivery="steer", reuse="routine")
        self.assertFalse(refused["ok"])
        self.assertEqual(refused["data"].get("refused"), "reuse")
        self.assertIn("reuse=fix", refused["text"])
        job.backend_control.steer.assert_not_called()
        self.assertEqual(project_checklist.reworks(self.state, PID, include_routine=True), [])  # Not sent, not logged.

        bad = self.tool("project_topic_send", request_id="s2", thread=data["label"], text="测试非法值", reuse="patrol")
        self.assertFalse(bad["ok"])
        self.assertIn("routine", bad["text"])

    def test_the_tools_offer_routine_and_the_stage(self):
        send = next(spec for spec in butler_tool_specs.PROJECT_TOOLS if spec["name"] == "project_topic_send")
        self.assertEqual(send["input_schema"]["properties"]["reuse"]["enum"], ["rework", "fix", "same_change", "review", "routine"])
        self.assertEqual(butler_tool_specs.CHECKLIST_ITEM["properties"]["stage"]["enum"], ["deployed", "none"])


class DigestRoutineTest(unittest.TestCase):
    def test_the_rework_line_says_routine_apart_and_routine_alone_shows_nothing(self):
        self.assertEqual(digest_cards.rework_line({"progress_routine": 12}), "")
        self.assertEqual(digest_cards.rework_line({"progress_rework": 3}),
                         "本周返工 3 次（负责人把同一件事派回原话题的次数，另开话题重做的不算）")
        self.assertEqual(digest_cards.rework_line({"progress_rework": 3, "progress_routine": 8}),
                         "本周返工 3 次（负责人把同一件事派回原话题的次数，另开话题重做的不算；按周期接着跑的巡检、汇报 8 次不算在内）")
        self.assertEqual(digest_cards.rework_line({"progress_rework": 3, "progress_routine": True}),
                         "本周返工 3 次（负责人把同一件事派回原话题的次数，另开话题重做的不算）")

    def test_the_progress_view_counts_rework_and_routine_apart(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            pid = "a" * 12
            now = time.time()
            for at, topic, item, reuse in ((now - 60, "t1", "c1", "routine"), (now - 50, "t1", "c1", "routine"),
                                           (now - 40, "t2", "c2", "fix"), (now - 8 * 86400, "t2", "c2", "rework")):
                project_checklist.note_rework(state, pid, project_checklist.Rework(
                    at=at, topic=topic, items=(item,), reuse=reuse, job="j"))
            record = {"id": pid, "name": "集成Agent", "state": projects.ACTIVE, "updated_at": now}
            panel = digest_panel.Digest.__new__(digest_panel.Digest)
            panel.runtime = SimpleNamespace(log=lambda *_args, **_kwargs: None)
            panel.urls = lambda _ctx, _pairs: {}
            with mock.patch.object(projects, "enabled", return_value=True), \
                    mock.patch.object(topic_first, "enabled", return_value=True), \
                    mock.patch.object(projects, "records", return_value=[record]), \
                    mock.patch.object(digest_panel.project_facts, "progress_line",
                                      return_value={"state": "doing", "now": "巡检中", "next": "验真"}):
                view = panel.progress_view(SimpleNamespace(state_dir=state), CHAT, now)
            self.assertEqual((view.get("progress_rework"), view.get("progress_routine")), (1, 2))


class DeployedStageTest(unittest.TestCase):
    def test_deployed_keeps_the_item_unmet_none_clears_it_and_done_clears_it(self):
        record = {"checklist": {"items": [{"id": "c1", "criterion": "旧条目无 stage 字段", "title": "旧条目", "state": "open"}]}}
        loaded = project_checklist.items(record)
        self.assertEqual(loaded[0]["stage"], "")
        self.assertNotIn("stage", project_checklist.stored(loaded[0]))

        touched = project_checklist.apply(record, [
            {"id": "c1", "stage": "deployed", "evidence": "提交 abc1234 已重载"},
            {"title": "新指令验真", "criterion": "上线 30 分钟后无回弹", "stage": "deployed", "topic": "a" * 32},
        ], titled=True)
        self.assertEqual(touched, ["c1", "c2"])
        by_id = {item["id"]: item for item in project_checklist.items(record)}
        self.assertEqual((by_id["c1"]["stage"], by_id["c2"]["stage"]), ("deployed", "deployed"))
        self.assertEqual([item["id"] for item in project_checklist.unmet(record, ())[0]], ["c1", "c2"])
        self.assertEqual(project_checklist.column(by_id["c2"], by_id), project_checklist.DOING_COL)

        project_checklist.apply(record, [{"id": "c1", "stage": "none"}], titled=True)
        self.assertNotIn("stage", record["checklist"]["items"][0])
        project_checklist.apply(record, [{"id": "c1", "stage": "deployed"}], titled=True)
        project_checklist.apply(record, [{"id": "c1", "stage": None}], titled=True)  # null clears it too.
        self.assertNotIn("stage", record["checklist"]["items"][0])

        before = json.dumps(record, sort_keys=True)
        for bad in ("bogus", 1, ["deployed"]):
            with self.assertRaises(ValueError):
                project_checklist.apply(record, [{"id": "c2", "stage": bad}], titled=True)
        self.assertEqual(json.dumps(record, sort_keys=True), before)  # A refusal writes nothing.

        project_checklist.apply(record, [{"id": "c2", "state": "done", "evidence": "线上实盘抽检 30 分钟，18/18 通过"}], titled=True)
        self.assertEqual(record["checklist"]["items"][1]["state"], project_checklist.DONE)
        self.assertNotIn("stage", record["checklist"]["items"][1])

    def test_a_stage_written_with_done_or_dropped_in_the_same_call_is_not_kept(self):
        record = {"checklist": {"items": [{"id": "c1", "criterion": "a", "title": "甲", "state": "open"},
                                          {"id": "c2", "criterion": "b", "title": "乙", "state": "open", "stage": "deployed"}]}}
        project_checklist.apply(record, [
            {"id": "c1", "state": "done", "stage": "deployed", "evidence": "提交 abc1234，全量 5380 项过"},
            {"id": "c2", "state": "dropped", "gap": "用户说不做了", "evidence": "msg:om_x"}], titled=True)
        self.assertEqual([item.get("stage") for item in record["checklist"]["items"]], [None, None])

    def test_the_web_page_reads_a_deployed_item_as_before(self):
        item = project_checklist.items({"checklist": {"items": [
            {"id": "c1", "criterion": "a", "title": "甲", "state": "open", "stage": "deployed"}]}})[0]
        self.assertNotIn("stage", web_collect.optional_fields(item))

    def test_the_pack_says_deployed_and_asks_for_a_live_check_once_its_topic_ended(self):
        with tempfile.TemporaryDirectory() as tmp:
            topic = "b" * 32
            record = {"id": "a" * 12, "checklist": {"items": [
                {"id": "c1", "criterion": "自动结算发信生效", "title": "结算发信", "state": "open", "stage": "deployed",
                 "topic": topic, "evidence": "已合入并重载"},
                {"id": "c2", "criterion": "对账单生成", "title": "对账单", "state": "open", "topic": topic}]}}
            rows = [{"topic_id": topic, "label": "T1922", "status": "已完成", "ended": True}]
            block = project_lead.checklist_block(Path(tmp), record, rows)
        self.assertIn("c1 · 没满足（已上线待核实）", block)
        self.assertIn("它交付的 c1 处于「已上线待核实」：安排一次线上实盘抽检", block)
        self.assertIn("c2 · 没满足 ·", block)
        self.assertIn("它交付的 c2 还没满足", block)

    def test_the_lead_rules_keep_the_proof_wording_and_add_the_stage(self):
        with mock.patch.object(turn_source, "enabled", return_value=True):
            rules = project_lead.lead_rules()
        self.assertIn("写提交号、产物路径、T 号或实测结果，空话会被拒", rules)
        self.assertIn("stage=deployed（已上线待核实", rules)


if __name__ == "__main__":
    unittest.main()
