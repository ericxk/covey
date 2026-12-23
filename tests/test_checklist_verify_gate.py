"""Independent verification gate on ``project_checklist.apply`` (``deployed -> done``) and universal safety/stability fixes.

Covers:
- Refusal when ``deployed -> done`` self-verifies with the main delivery topic, omits an independent verification topic,
  attempts to bypass by clearing ``stage`` or swapping ``topic`` in the same call, or cites a topic outside the project.
- Refusal when the cited independent verification topic's latest checkpoint lacks ``acceptance.passed is True`` (missing,
  False, non-boolean, or stale pass superseded by a newer turn).
- Acceptance when an independent verification topic (referenced via ``topics`` or ``evidence`` T-number) records
  ``acceptance.passed = True`` in its latest checkpoint, across both file mode and SQLite DB mode (with DiskGuard).
- ``checkpoint_write`` boolean ``acceptance.passed`` validation and ``checkpoint_cli`` help.
- Universal safety/stability regressions: ``repomap.use --write`` read-only turn enforcement, Codex ``CONSULT`` native
  device isolation, ``statuses.retry_pending`` Mapping support + ``board_read.lead_attention`` active-retry skipping,
  and ``project_topic_send`` pre-``take_in`` paused/approval guard.
"""
from __future__ import annotations

import copy
import os
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support.records import write_topic
from support.state_db import db_home, file_home
from test_project_lead import CHAT, LEAD, NOW, PID, ToolsCase

from covey.app.project import project_approvals, project_tools
from covey.backends.codex.bridge import CodexBackend
from covey.core import (
    board_read,
    checkpoint as checkpoint_mod,
    checkpoint_cli,
    checkpoint_write,
    device_access,
    project_checklist,
    projects,
    repomap,
    statuses,
    turn_source,
)
from covey.core.harness import BridgeContext, CONSULT, RunRequest, TOOL_LIMIT
from covey.core.jobs import checkpoint_file, job_key, upsert_job_record
from covey.core.state import write_json

DELIVERY = "a" * 32
VERIFIER = "b" * 32
OUTSIDE = "c" * 32
COLLAB = {turn_source.SWITCH: "1"}


def _seed_topic(state: Path, topic_id: str, number: int, title: str) -> str:
    write_topic(
        state,
        topic_id=topic_id,
        chat_id=CHAT,
        harness_id="claude",
        topic_number=number,
        title=title,
        root_id=f"om_root_{number}",
        workspace_name="project",
        workdir=str(state),
    )
    return f"T{number}"


def _seed_turn(
    state: Path,
    topic_id: str,
    job_id: int,
    *,
    acceptance=None,
    status: str = "done",
    write_cp: bool = True,
) -> Path:
    mid = f"om_{topic_id[:6]}_{job_id}"
    key = job_key(mid, str(job_id))
    cp_path = checkpoint_file(state, key)
    if write_cp:
        payload = {"phase": "核验结束", "next_step": "交回负责人"}
        if acceptance is not None:
            payload["acceptance"] = acceptance
        checkpoint_write.write(cp_path, payload)
    upsert_job_record(
        state,
        key,
        job_id=job_id,
        message_id=mid,
        topic_id=topic_id,
        chat_id=CHAT,
        status=status,
        checkpoint_path=str(cp_path),
    )
    return cp_path


class CheckpointAcceptancePassedTest(unittest.TestCase):
    def test_checkpoint_write_accepts_bool_passed_and_rejects_non_bool(self):
        ok = checkpoint_write.merged({}, {"acceptance": {"passed": True}}, "2026-12-23T00:00:00Z")
        self.assertEqual(ok.errors, ())
        self.assertEqual(ok.notes, ())
        self.assertTrue(checkpoint_mod.checkpoint_acceptance_passed(ok.data))
        self.assertEqual(checkpoint_mod.checkpoint_acceptance(ok.data), {})

        both = checkpoint_write.merged(
            {},
            {"acceptance": {"what": "按钮改色", "how": "点开看", "passed": True}},
            "2026-12-23T00:00:00Z",
        )
        self.assertEqual(both.errors, ())
        self.assertEqual(both.notes, ())
        self.assertTrue(checkpoint_mod.checkpoint_acceptance_passed(both.data))
        self.assertEqual(checkpoint_mod.checkpoint_acceptance(both.data)["what"], "按钮改色")

        bad = checkpoint_write.merged({}, {"acceptance": {"passed": "true"}}, "2026-12-23T00:00:00Z")
        self.assertTrue(bad.errors)
        self.assertIn("布尔值", bad.errors[0])
        self.assertFalse(checkpoint_mod.checkpoint_acceptance_passed({"acceptance": {"passed": "true"}}))
        self.assertFalse(checkpoint_mod.checkpoint_acceptance_passed({"acceptance": {"passed": 1}}))
        self.assertFalse(checkpoint_mod.checkpoint_acceptance_passed({"acceptance": {"passed": False}}))
        self.assertIn("passed", checkpoint_cli.help_text("acceptance"))


class ChecklistDeployedVerifyGateTest(unittest.TestCase):
    def _setup_mode(self, mode: str) -> Path:
        home = db_home(self) if mode == "db" else file_home(self)
        return home.state

    def _base_record(self, state: Path) -> tuple[dict, str, str, str]:
        delivery_label = _seed_topic(state, DELIVERY, 10, "主交付话题")
        verify_label = _seed_topic(state, VERIFIER, 11, "独立验收话题")
        outside_label = _seed_topic(state, OUTSIDE, 12, "外部话题")
        record = {
            "id": PID,
            "chat_id": CHAT,
            "lead_topic_id": LEAD,
            "threads": [DELIVERY, VERIFIER],
            "checklist": {
                "items": [
                    {
                        "id": "c1",
                        "title": "线上校验",
                        "criterion": "线上接口无回退",
                        "topic": DELIVERY,
                        "needs": [],
                        "evidence": "提交 abc1234 已部署",
                        "gap": "",
                        "state": "open",
                        "stage": "deployed",
                        "at": NOW,
                        "job": "lead-1",
                    }
                ],
                "closed": {},
                "next": "c2",
                "at": NOW,
                "job": "lead-1",
            },
        }
        return record, delivery_label, verify_label, outside_label

    def _assert_deployed_to_done_rules(self, mode: str) -> None:
        state = self._setup_mode(mode)
        record, delivery_label, verify_label, outside_label = self._base_record(state)
        _seed_turn(state, DELIVERY, 1, acceptance={"passed": True})

        # 1. Self-verification via same topic (in topics or evidence) is refused.
        before = copy.deepcopy(record)
        with self.assertRaisesRegex(ValueError, "主交付话题"):
            project_checklist.apply(
                record,
                [{"id": "c1", "state": "done", "topics": [DELIVERY], "evidence": f"{delivery_label} 自验通过 18/18"}],
                state_dir=state,
                now=NOW + 1,
            )
        self.assertEqual(record, before)

        # 2. Bypass attempt: clearing stage=none or clearing/swapping topic in same call is still refused.
        with self.assertRaisesRegex(ValueError, "独立验收话题|主交付话题"):
            project_checklist.apply(
                record,
                [{"id": "c1", "stage": "none", "topic": "", "state": "done", "evidence": f"{delivery_label} 通过 18/18"}],
                state_dir=state,
                now=NOW + 1,
            )
        self.assertEqual(record, before)

        # 3. Missing independent verification topic is refused.
        with self.assertRaisesRegex(ValueError, "独立验收话题"):
            project_checklist.apply(
                record,
                [{"id": "c1", "state": "done", "evidence": "线上实盘抽检 18/18 通过"}],
                state_dir=state,
                now=NOW + 1,
            )
        self.assertEqual(record, before)

        # 4. Citing a topic outside the project (even with acceptance.passed=True) is refused.
        _seed_turn(state, OUTSIDE, 1, acceptance={"passed": True})
        with self.assertRaisesRegex(ValueError, "不在本专项|不是本专项|独立验收话题"):
            project_checklist.apply(
                record,
                [{"id": "c1", "state": "done", "evidence": f"{outside_label} 验收通过 18/18"}],
                state_dir=state,
                now=NOW + 1,
            )
        self.assertEqual(record, before)

        # 5. Independent verification topic without checkpoint / without acceptance.passed is refused.
        with self.assertRaisesRegex(ValueError, "尚无任务记录"):
            project_checklist.apply(
                record,
                [{"id": "c1", "state": "done", "topics": [VERIFIER], "evidence": f"{verify_label} 抽检 18/18"}],
                state_dir=state,
                now=NOW + 1,
            )
        self.assertEqual(record, before)

        _seed_turn(state, VERIFIER, 1, acceptance={"what": "界面核对", "how": "点开看"})
        with self.assertRaisesRegex(ValueError, r"acceptance\.passed"):
            project_checklist.apply(
                record,
                [{"id": "c1", "state": "done", "evidence": f"{verify_label} 核对完成 18/18"}],
                state_dir=state,
                now=NOW + 1,
            )
        self.assertEqual(record, before)

        # 6. Older turn passed=True superseded by newer turn passed=False is refused.
        _seed_turn(state, VERIFIER, 2, acceptance={"passed": True})
        _seed_turn(state, VERIFIER, 3, acceptance={"passed": False})
        with self.assertRaisesRegex(ValueError, r"acceptance\.passed"):
            project_checklist.apply(
                record,
                [{"id": "c1", "state": "done", "topics": [VERIFIER], "evidence": f"{verify_label} 复验 18/18"}],
                state_dir=state,
                now=NOW + 1,
            )
        self.assertEqual(record, before)

        # 7. Latest turn has acceptance.passed=True -> passes via evidence T-number AND clears stage.
        _seed_turn(state, VERIFIER, 4, acceptance={"passed": True})
        via_evidence = copy.deepcopy(record)
        project_checklist.apply(
            via_evidence,
            [{"id": "c1", "state": "done", "evidence": f"{verify_label} 独立线上实测通过 18/18"}],
            state_dir=state,
            now=NOW + 2,
        )
        done_item = project_checklist.items(via_evidence)[0]
        self.assertEqual(done_item["state"], project_checklist.DONE)
        self.assertEqual(done_item["stage"], "")

        # 8. Latest turn has acceptance.passed=True -> passes via topics=[VERIFIER].
        via_topics = copy.deepcopy(record)
        project_checklist.apply(
            via_topics,
            [{"id": "c1", "state": "done", "topics": [VERIFIER], "evidence": "线上实测通过 18/18"}],
            state_dir=state,
            now=NOW + 2,
        )
        done_item2 = project_checklist.items(via_topics)[0]
        self.assertEqual(done_item2["state"], project_checklist.DONE)
        self.assertEqual(done_item2["stage"], "")

        # 9. Empty main delivery topic (e.g. opened via item= which populates topics only) MUST be refused.
        no_main = copy.deepcopy(record)
        no_main["checklist"]["items"][0]["topic"] = ""
        no_main["checklist"]["items"][0]["topics"] = [DELIVERY]
        with self.assertRaises(ValueError) as ctx_no_main:
            project_checklist.apply(
                no_main,
                [{"id": "c1", "state": "done", "evidence": f"{delivery_label} 自验通过 18/18"}],
                state_dir=state,
                now=NOW + 2,
            )
        self.assertIn("主交付话题", str(ctx_no_main.exception))
        self.assertNotIn("readonly=true", str(ctx_no_main.exception))

        # 10. Pre-existing topics on the item are NOT inherited as verifier refs unless passed in THIS call.
        pre_attached = copy.deepcopy(record)
        pre_attached["checklist"]["items"][0]["topics"] = [VERIFIER]
        with self.assertRaises(ValueError) as ctx_inherit:
            project_checklist.apply(
                pre_attached,
                [{"id": "c1", "state": "done", "evidence": "线上实测抽检 18/18 通过"}],
                state_dir=state,
                now=NOW + 2,
            )
        self.assertIn("独立验收话题", str(ctx_inherit.exception))
        self.assertNotIn("readonly=true", str(ctx_inherit.exception))

        # 11. Empty project threads refuses any cited verifier topic as outside the project.
        empty_threads = copy.deepcopy(record)
        empty_threads["threads"] = []
        with self.assertRaisesRegex(ValueError, "不在本专项"):
            project_checklist.apply(
                empty_threads,
                [{"id": "c1", "state": "done", "evidence": f"{verify_label} 验收通过 18/18"}],
                state_dir=state,
                now=NOW + 2,
            )

        # 12. Verifier latest turn must have status == 'done' (running or failed turn with passed=True is refused).
        for bad_status, jid in (("running", 5), ("failed", 6)):
            _seed_turn(state, VERIFIER, jid, status=bad_status, acceptance={"passed": True})
            with self.assertRaisesRegex(ValueError, "尚未正常完成|未正常完成"):
                project_checklist.apply(
                    copy.deepcopy(record),
                    [{"id": "c1", "state": "done", "evidence": f"{verify_label} 验收通过 18/18"}],
                    state_dir=state,
                    now=NOW + 2,
                )
        _seed_turn(state, VERIFIER, 7, status="done", acceptance={"passed": True})

        # 13. Two-call bypass: clearing stage=none in call 1 leaves verify_pending so call 2 still requires verification.
        two_step = copy.deepcopy(record)
        project_checklist.apply(two_step, [{"id": "c1", "stage": "none"}], state_dir=state, now=NOW + 2)
        self.assertEqual(project_checklist.items(two_step)[0]["stage"], "")
        with self.assertRaisesRegex(ValueError, "独立验收话题"):
            project_checklist.apply(
                two_step,
                [{"id": "c1", "state": "done", "evidence": "线上抽检 18/18 通过"}],
                state_dir=state,
                now=NOW + 3,
            )
        # Satisfying with real independent verifier clears verify_pending and succeeds.
        project_checklist.apply(
            two_step,
            [{"id": "c1", "state": "done", "evidence": f"{verify_label} 独立实测通过 18/18"}],
            state_dir=state,
            now=NOW + 4,
        )
        self.assertEqual(project_checklist.items(two_step)[0]["state"], project_checklist.DONE)
        self.assertNotIn("verify_pending", two_step["checklist"]["items"][0])

        # 14. Two-call bypass: swapping topic in call 1 does NOT allow citing original delivery topic in call 2.
        swap_two = copy.deepcopy(record)
        other_in_proj = "d" * 32
        _seed_topic(state, other_in_proj, 13, "另一成员话题")
        swap_two["threads"] = [DELIVERY, VERIFIER, other_in_proj]
        project_checklist.apply(swap_two, [{"id": "c1", "topic": other_in_proj}], state_dir=state, now=NOW + 2)
        with self.assertRaisesRegex(ValueError, "主交付话题"):
            project_checklist.apply(
                swap_two,
                [{"id": "c1", "state": "done", "evidence": f"{delivery_label} 自验通过 18/18"}],
                state_dir=state,
                now=NOW + 3,
            )

        # 15. Concurrent in-lock mutation: topic rewritten to verifier after pre-check is caught inside apply().
        raced = copy.deepcopy(record)
        rows = [{"id": "c1", "state": "done", "evidence": f"{verify_label} 验收通过 18/18"}]
        prechecked = project_checklist.deployed_verifications(state, raced, rows)
        raced["checklist"]["items"][0]["topic"] = VERIFIER
        with self.assertRaisesRegex(ValueError, "主交付话题"):
            project_checklist.apply(raced, rows, verifications=prechecked, now=NOW + 3)

        # 16. Refusal wording never advertises removed readonly=true parameter.
        for bad_row in (
            {"id": "c1", "state": "done", "evidence": "线上抽检 18/18"},
            {"id": "c1", "state": "done", "evidence": f"{delivery_label} 自验 18/18"},
            {"id": "c1", "state": "done", "evidence": f"{outside_label} 外专项 18/18"},
            {"id": "c1", "state": "done", "evidence": "T9999 不存在 18/18"},
        ):
            with self.assertRaises(ValueError) as caught:
                project_checklist.apply(copy.deepcopy(record), [bad_row], state_dir=state, now=NOW + 2)
            self.assertNotIn("readonly=true", str(caught.exception))

    def test_deployed_to_done_rules_in_file_mode(self):
        self._assert_deployed_to_done_rules("file")

    def test_deployed_to_done_rules_in_db_mode(self):
        self._assert_deployed_to_done_rules("db")


class ChecklistToolDeployedGateTest(ToolsCase):
    def setUp(self):
        super().setUp()
        mock.patch.dict(os.environ, COLLAB).start()
        self.addCleanup(mock.patch.stopall)

    def _member(self, req: str, title: str, **extra) -> tuple[str, str]:
        ans = self.tool(
            "project_topic_start",
            request_id=req,
            title=title,
            prompt=title,
            workspace="project",
            why="验证",
            **extra,
        )
        self.assertTrue(ans["ok"], ans)
        return ans["data"]["topic_id"], ans["data"]["label"]

    def test_project_checklist_tool_enforces_independent_verification_end_to_end(self):
        delivery_id, delivery_label = self._member("dev1", "交付代码")
        verify_id, verify_label = self._member("ver1", "独立验收")
        _seed_turn(self.state, delivery_id, 10, acceptance={"passed": True})

        opened = self.tool(
            "project_checklist",
            items=[
                {
                    "title": "接口上线",
                    "criterion": "线上接口无回退",
                    "topic": delivery_label,
                    "stage": "deployed",
                    "evidence": "提交 abc1234 已部署",
                }
            ],
        )
        self.assertTrue(opened["ok"], opened)

        # Self-verification refused through tool, nothing written.
        bad_self = self.tool(
            "project_checklist",
            items=[{"id": "c1", "state": "done", "evidence": f"{delivery_label} 自验通过 18/18"}],
        )
        self.assertFalse(bad_self["ok"])
        self.assertIn("主交付话题", bad_self["text"])
        self.assertEqual(project_checklist.items(self.reload())[0]["state"], "open")

        # Independent topic missing acceptance.passed=True refused through tool.
        _seed_turn(self.state, verify_id, 11, acceptance={"what": "界面检查", "how": "点开看"})
        bad_cp = self.tool(
            "project_checklist",
            items=[{"id": "c1", "state": "done", "topics": [verify_label], "evidence": f"{verify_label} 实测 18/18"}],
        )
        self.assertFalse(bad_cp["ok"])
        self.assertIn("acceptance.passed", bad_cp["text"])
        self.assertEqual(project_checklist.items(self.reload())[0]["state"], "open")

        # Independent topic sets acceptance.passed=True -> passes!
        _seed_turn(self.state, verify_id, 12, acceptance={"passed": True})
        good = self.tool(
            "project_checklist",
            items=[{"id": "c1", "state": "done", "topics": [verify_label], "evidence": f"{verify_label} 独立验收通过 18/18"}],
        )
        self.assertTrue(good["ok"], good)
        item = project_checklist.items(self.reload())[0]
        self.assertEqual((item["state"], item["stage"]), ("done", ""))

    def test_project_topic_send_checks_paused_before_take_in(self):
        # An external topic currently paused on a live question must NOT be absorbed into record["threads"] on refusal.
        external = "e" * 32
        ext_label = _seed_topic(self.state, external, 77, "外部暂停话题")
        fake_live = SimpleNamespace(job_id="99", message_id="om_live")
        claude_app = self.app.topics.apps["claude"]
        with mock.patch.object(claude_app.steering, "steer_stage", return_value="paused"), \
                mock.patch.object(project_tools.butler_topics, "live_turn", return_value=fake_live):
            refused = self.tool("project_topic_send", request_id="p1", thread=ext_label, text="补充说明")
        self.assertFalse(refused["ok"])
        self.assertTrue(refused["data"].get("waiting"))
        self.assertNotIn(external, self.reload().get("threads") or ())

    def test_item_dispatched_topic_cannot_self_verify_when_main_topic_empty(self):
        opened = self.tool(
            "project_checklist",
            items=[{"title": "接口上线", "criterion": "线上接口无回退"}],
        )
        self.assertTrue(opened["ok"], opened)
        delivery_id, delivery_label = self._member("dev_item", "交付实现", item="c1")
        _seed_turn(self.state, delivery_id, 20, status="done", acceptance={"passed": True})
        dep = self.tool("project_checklist", items=[{"id": "c1", "stage": "deployed", "evidence": "提交 abc1234 已部署"}])
        self.assertTrue(dep["ok"], dep)
        bad = self.tool("project_checklist", items=[{"id": "c1", "state": "done", "evidence": f"{delivery_label} 自验通过 18/18"}])
        self.assertFalse(bad["ok"])
        self.assertIn("主交付话题", bad["text"])
        self.assertNotIn("readonly=true", bad["text"])
        self.assertEqual(project_checklist.items(self.reload())[0]["state"], "open")

    def test_project_topic_send_releases_approval_when_take_in_raises(self):
        external = "f" * 32
        ext_label = _seed_topic(self.state, external, 78, "外部待收话题")

        def add_approval(data):
            data["approvals"] = [{
                "id": "A1",
                "kind": "deploy",
                "token": "tok_a1",
                "item": "deploy_it",
                "answer": "部署吧",
                "commits": ["abc1234"],
                "topics": [external],
                "target": "本机服务",
                "asked_at": NOW - 60,
                "approved_at": NOW - 30,
                "by": {"party": "owner", "channel": "card"},
                "expires_at": NOW + 3600,
                "revoked_at": 0,
                "state": project_approvals.ACTIVE,
                "used_by": None,
            }]
        projects.update(self.state, PID, add_approval)

        with mock.patch.object(project_tools, "take_in", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.tool(
                    "project_topic_send",
                    request_id="ap_err_1",
                    thread=ext_label,
                    text="把提交 abc1234 部署到本机服务",
                    approval="A1",
                )
        row = project_approvals.rows(self.reload())[0]
        self.assertEqual(project_approvals.state_of(row, now=NOW), project_approvals.ACTIVE)


class UniversalSafetyAndStabilityFixesTest(unittest.TestCase):
    def test_statuses_mapping_and_board_read_lead_attention_active_retry(self):
        proxy = types.MappingProxyType({"auto_retry_state": "pending"})
        self.assertTrue(statuses.retry_pending(proxy))
        self.assertFalse(statuses.retry_queued(proxy))
        queued_proxy = types.MappingProxyType({"policy_retry_state": "queued"})
        self.assertTrue(statuses.retry_pending(queued_proxy, include_queued=True))
        self.assertTrue(statuses.retry_queued(queued_proxy))

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            record = {"id": PID, "chat_id": CHAT, "lead_topic_id": LEAD, "state": projects.ACTIVE, "threads": []}
            failed_retrying = types.MappingProxyType({
                "key": "k-fail-1",
                "job_id": 1,
                "topic_id": LEAD,
                "status": "failed",
                "auto_retry_state": "pending",
                "timings": {"execution_finished": NOW - 10},
            })
            self.assertIsNone(board_read.lead_attention(state, record, [failed_retrying]))
            failed_policy_queued = types.MappingProxyType({
                "key": "k-fail-2",
                "job_id": 2,
                "topic_id": LEAD,
                "status": "failed",
                "policy_retry_state": "queued",
                "timings": {"execution_finished": NOW - 10},
            })
            self.assertIsNone(board_read.lead_attention(state, record, [failed_policy_queued]))

    def test_repomap_use_write_refuses_read_only_turn_and_topic_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state, task_dir = root / "state", root / "task"
            repo_dir = root / "demo"
            (repo_dir / ".git").mkdir(parents=True)
            state.mkdir(parents=True)
            task_dir.mkdir(parents=True)
            write_json(state / "repos.json", {"version": 1, "repos": [{"name": "demo", "path": str(repo_dir), "status": "active"}]})

            # CONSULT turn cannot run covey repo use --write.
            device_access.note_turn(task_dir, topic=DELIVERY, limit=CONSULT, space="owner")
            with self.assertRaises(repomap.RepoError) as ctx:
                repomap.use({"state": str(state), "topic": DELIVERY, "task_dir": str(task_dir)}, "demo", write=True)
            self.assertEqual(ctx.exception.code, 3)
            self.assertIn("只读", str(ctx.exception))

            # Spoofed COVEY_TOPIC mismatch against device-turn.json is refused.
            device_access.note_turn(task_dir, topic=DELIVERY, limit="", space="owner")
            with self.assertRaises(repomap.RepoError) as ctx:
                repomap.use({"state": str(state), "topic": VERIFIER, "task_dir": str(task_dir)}, "demo", write=True)
            self.assertEqual(ctx.exception.code, 3)
            self.assertIn("不一致", str(ctx.exception))

    def test_codex_consult_skips_native_device_environments_and_keep_devices(self):
        backend = CodexBackend()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ctx = BridgeContext(
                profile="prof",
                workspace_name="project",
                default_workdir=root,
                workdir=root,
                state_dir=root,
                history_path=root / "history.jsonl",
                session_path=root / "session.json",
                sessions_dir=root / "sessions",
                model="gpt-5.4",
                effort="medium",
                timeout=60,
                backend_cmd=["codex"],
                skip_permissions=True,
                options={TOOL_LIMIT: CONSULT},
                topic_id=DELIVERY,
            )
            req = RunRequest(
                prompt="只读咨询",
                context=ctx,
                session_id="",
            )
            with mock.patch.object(backend, "native", return_value={"environments": ["dev1"], "entries": [], "turn": None}) as m_native, \
                    mock.patch.object(backend, "keep_devices") as m_keep, \
                    mock.patch.object(backend, "_run", return_value="ok"), \
                    mock.patch("covey.backends.codex.bridge.ConsultHome") as m_consult:
                m_consult.return_value.__enter__.return_value = {}
                self.assertEqual(backend.run(req), "ok")
            m_native.assert_not_called()
            m_keep.assert_not_called()


if __name__ == "__main__":
    unittest.main()
